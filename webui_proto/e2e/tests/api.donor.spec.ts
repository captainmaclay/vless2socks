import { expect, test, type APIRequestContext } from "@playwright/test";
import { TID } from "./helpers";

// «Донор прокси вне очереди» over the SANDBOX backend (webui_proto/docs/RESERVE2_DONOR_CONTRACT.md §2.4): settings
// "donor_nodes" (GET / PUT /api/settings/donor_nodes, default true, 422 not-bool, /api/state donor_nodes);
// POST /api/sandbox/donor {cid, hop, dead} marks a level of the mock dead and asks chains_model.donor_pick - on the main
// node / Р1 / Р2 -> {donor: DonorRow, problem: null}, on an ordinary chain -> {donor: null, problem}; the donor shows in
// Hop.donor / Chain.donors of the recipient and Chain.lent of the donor chain, /api/donors, /api/reserve?n=k donors;
// dead:false takes it off, /api/sandbox/reset clears it. Plus the switch in ⚙ of the mods. Own chains only.
test.describe.configure({ mode: "serial" });

const DONOR_NOT_RECIPIENT = "донор - только для Главного и Резервных узлов";
const DONOR_KEYS = ["key", "hop", "unit", "sid", "label", "type", "country", "flag", "from_chain", "from_name", "from_hop",
  "mode", "since", "status", "ping_ms", "in_use"];

type N = { id: string; name: string; proto: string; problem?: string | null };
type Row = { key: string; hop: number; unit: string | null; sid: string; label: string; type: string | null;
  from_chain: string; from_name: string; from_hop: number; mode: string; status: string; in_use: boolean | null };
type H = { index: number; ref: string; status: string; donor?: Row | null; parallel: { sid: string }[]; par_carrier?: number | null };
type Lent = { hop: number; sid: string; to_chain: string; to_name: string; to_hop: number; to_unit: string | null; in_use: boolean | null };
type C = { id: string; name: string; system_tun: boolean; reserve_node: boolean; state: string; hops: H[];
  donors?: Row[]; lent?: Lent[]; par_reserve?: { sid: string; donor?: boolean }[];
  units?: { id: string; main?: boolean; parallel?: { sid: string }[] }[] };
type S = { chains: C[]; nodes: N[]; reserve_chain: string | null; reserve_chain2?: string | null; donor_nodes?: boolean;
  meta: { sandbox: boolean; mode?: string } };

const state = async (r: APIRequestContext) => (await (await r.get("/api/state")).json()) as S;
const chainOf = (s: S, cid: string) => s.chains.find((c) => c.id === cid)!;
const donor = (r: APIRequestContext, cid: string, hop: number, dead: boolean, unit?: string) =>
  r.post("/api/sandbox/donor", { data: { cid, hop, dead, ...(unit ? { unit } : {}) } });

/** The recipient ids: the main node (made when missing), Р1, Р2 (on), each with a hop. */
let MAIN: string | null = null, R1 = "", R2 = "";
/** The donor chain: 2 running VLESS hops nobody else uses. */
let D = "";

async function ensureHop(request: APIRequestContext, rid: string, avoid: string[]): Promise<string> {
  const c = chainOf(await state(request), rid);
  if (c.hops.length) return c.hops[0].ref;
  const ins: N[] = await (await request.get(`/api/chains/${rid}/candidates?index=0&mode=insert`)).json();
  const pick = ins.find((n) => n.proto === "vless" && !n.problem && !avoid.includes(n.id));
  if (!pick) throw new Error(`no VLESS node fits as hop 1 of ${rid}`);
  const r = await request.post(`/api/chains/${rid}/hops`, { data: { index: 0, kind: "proxy", ref: pick.id } });
  expect(r.status(), await r.text()).toBe(200);
  return pick.id;
}

/** A donor for (cid, hop): the mock pings are random (5 % dead) - ask again until donor_pick finds one. */
async function lend(request: APIRequestContext, cid: string, hop: number): Promise<Row> {
  let row: Row | null = null;
  await expect(async () => {
    const r = await donor(request, cid, hop, true);
    expect(r.status(), await r.text()).toBe(200);
    const j = await r.json();
    expect(j.problem, JSON.stringify(j)).toBeNull();
    expect(j.donor).toBeTruthy();
    row = j.donor;
  }).toPass({ timeout: 20_000 });
  return row!;
}

test.beforeAll(async ({ request }) => {
  test.setTimeout(60_000);
  const s0 = await state(request);
  if (s0.meta.sandbox !== true || (s0.meta.mode && s0.meta.mode !== "sandbox"))
    throw new Error(`backend is not in sandbox mode: ${JSON.stringify(s0.meta)}`);
  await request.post("/api/sandbox/reset");
  await request.put("/api/settings/parallel_nodes", { data: { enabled: true } });
  await request.put("/api/settings/parallel_main_default", { data: { enabled: false } });
  await request.put("/api/reserve", { data: { default_all: false } });
  await request.put("/api/settings/reserve2", { data: { enabled: true } });
  await request.put("/api/reserve?n=2", { data: { default_all: false } });
  await request.put("/api/settings/donor_nodes", { data: { enabled: true } });
  MAIN = (await (await request.get("/api/settings/system_tun")).json()).chain ?? null;
  if (!MAIN) MAIN = (await (await request.put("/api/settings/system_tun", { data: { enabled: true } })).json()).chain ?? null;
  const s = await state(request);
  R1 = s.reserve_chain ?? "";
  R2 = s.reserve_chain2 ?? "";
  const used: string[] = [];
  if (MAIN) used.push(...chainOf(s, MAIN).hops.map((h) => h.ref));
  if (R1) used.push(await ensureHop(request, R1, used));
  if (R2) used.push(await ensureHop(request, R2, used));
  const v = s.nodes.filter((n) => n.proto === "vless" && !used.includes(n.id));
  if (v.length < 2) throw new Error(`sandbox: fewer than 2 free VLESS nodes for the donor chain (${v.length})`);
  const ch = await (await request.post("/api/chains", {
    data: { name: "E2E донор", hops: [{ kind: "proxy", ref: v[0].id }, { kind: "proxy", ref: v[1].id }] },
  })).json();
  D = ch.id;
  for (const cid of [D, MAIN, R1, R2].filter(Boolean) as string[]) await request.post(`/api/chains/${cid}/start`);
  await expect(async () => {
    const st = await state(request);
    for (const cid of [D, MAIN, R1, R2].filter(Boolean) as string[]) expect(chainOf(st, cid).state, cid).toBe("up");
  }).toPass({ timeout: 20_000 });
});

test.afterAll(async ({ request }) => {
  await request.put("/api/settings/donor_nodes", { data: { enabled: true } });
  await request.post("/api/sandbox/reset");
});

test("settings donor_nodes: default true, PUT stores, 422 not-bool, /api/state donor_nodes, GET /api/donors", async ({ request }) => {
  expect(await (await request.get("/api/settings/donor_nodes")).json()).toEqual({ enabled: true });
  expect((await state(request)).donor_nodes).toBe(true);
  for (const bad of [{ enabled: "yes" }, { enabled: 1 }, {}]) {
    const r = await request.put("/api/settings/donor_nodes", { data: bad });
    expect(r.status(), JSON.stringify(bad)).toBe(422);
  }
  try {
    const off = await request.put("/api/settings/donor_nodes", { data: { enabled: false } });
    expect(off.status()).toBe(200);
    expect(await off.json()).toEqual({ enabled: false });
    expect(await (await request.get("/api/settings/donor_nodes")).json()).toEqual({ enabled: false });
    expect((await state(request)).donor_nodes).toBe(false);
    expect((await (await request.get("/api/donors")).json()).enabled).toBe(false);
  } finally {
    await request.put("/api/settings/donor_nodes", { data: { enabled: true } });
  }
  const g = await (await request.get("/api/donors")).json();
  expect(g).toMatchObject({ enabled: true, hold_s: 6, release_s: 60 });
  expect(g.rows).toEqual([]);
});

test("the main node: dead level -> DonorRow (the last member), Hop.donor / Chain.donors / Chain.lent / /api/donors; dead:false takes it off", async ({ request }) => {
  test.skip(!MAIN, "the sandbox has no main node chain");
  const st0 = await state(request);
  const dRefs = chainOf(st0, D).hops.map((h) => h.ref);
  const row = await lend(request, MAIN!, 0);
  for (const k of DONOR_KEYS) expect(row, `DonorRow.${k}`).toHaveProperty(k);
  expect(row.hop).toBe(0);
  expect(row.unit).toBeNull();
  expect(row.key).toBe("0");
  expect(["member", "via"]).toContain(row.mode);
  expect(["ok", "dead", "unknown"]).toContain(row.status);
  expect(row.from_chain).not.toBe(MAIN);
  expect(row.sid).not.toBe(chainOf(st0, MAIN!).hops[0].ref);           // never its own proxy
  expect(row.sid.startsWith("@reserve")).toBe(false);                  // a proxy, not a reserve chain
  if (row.from_chain === D) expect(dRefs).toContain(row.sid);
  // the recipient
  let st = await state(request);
  const m = chainOf(st, MAIN!);
  expect(m.hops[0].donor).toMatchObject({ sid: row.sid, from_chain: row.from_chain, hop: 0 });
  expect(m.donors!.map((x) => x.sid)).toEqual([row.sid]);
  for (const h of m.hops.slice(1)) expect(h.donor ?? null).toBeNull();
  // not stored as a reserve: the hop's list unchanged
  expect(m.hops[0].parallel.map((p) => p.sid)).not.toContain(row.sid);
  // the donor chain
  const from = chainOf(st, row.from_chain);
  expect(from.lent).toContainEqual(expect.objectContaining({ hop: row.from_hop, sid: row.sid, to_chain: MAIN, to_hop: 0, to_unit: null }));
  expect(from.donors ?? []).toEqual([]);                                // not a recipient
  // /api/donors
  const g = await (await request.get("/api/donors")).json();
  expect(g.rows.map((x: Row & { cid: string }) => [x.cid, x.sid, x.hop])).toEqual([[MAIN, row.sid, 0]]);
  expect(typeof g.rows[0].name).toBe("string");
  // the dead level carried by the donor (the last member): par_carrier = stored + 1, par_reserve donor: true
  // (level 1 of a chain with failover sub-chains: the ladder also holds the sub-chains' own reserve lists - the
  // sandbox copies the live main node, it may have them)
  if (row.status === "ok" && m.hops[0].par_carrier != null) {
    const ladder = new Set(m.hops[0].parallel.map((p) => p.sid));
    for (const u of m.units ?? []) for (const p of u.parallel ?? []) ladder.add(p.sid);
    expect(m.hops[0].par_carrier).toBe(ladder.size + 1);
    expect(m.par_reserve).toContainEqual(expect.objectContaining({ sid: row.sid, donor: true }));
  }
  // dead:false takes it off
  const off = await donor(request, MAIN!, 0, false);
  expect(off.status()).toBe(200);
  expect((await off.json()).donor).toBeNull();
  st = await state(request);
  expect(chainOf(st, MAIN!).hops[0].donor ?? null).toBeNull();
  expect(chainOf(st, MAIN!).donors).toEqual([]);
  expect(chainOf(st, row.from_chain).lent ?? []).toEqual([]);
  expect((await (await request.get("/api/donors")).json()).rows).toEqual([]);
});

test("Р1 and Р2: dead hop 1 -> DonorRow; /api/reserve?n=k donors; not each other's proxies", async ({ request }) => {
  for (const [rid, n] of [[R1, 1], [R2, 2]] as [string, number][]) {
    test.skip(!rid, `the sandbox has no reserve chain ${n}`);
    const row = await lend(request, rid, 0);
    try {
      expect(row.hop).toBe(0);
      expect(row.from_chain).not.toBe(rid);
      if (MAIN) expect(row.from_chain).not.toBe(MAIN);
      expect(row.sid.startsWith("@reserve")).toBe(false);
      const st = await state(request);
      expect(chainOf(st, rid).hops[0].donor).toMatchObject({ sid: row.sid, from_chain: row.from_chain });
      expect(chainOf(st, rid).donors!.map((x) => x.sid)).toEqual([row.sid]);
      expect(chainOf(st, row.from_chain).lent).toContainEqual(expect.objectContaining({ sid: row.sid, to_chain: rid }));
      if (MAIN) expect(chainOf(st, MAIN).lent ?? []).toEqual([]);
      const g = await (await request.get(`/api/reserve?n=${n}`)).json();
      expect(g.donors.map((x: Row) => [x.sid, x.hop])).toEqual([[row.sid, 0]]);
      const other = await (await request.get(`/api/reserve?n=${3 - n}`)).json();
      expect(other.donors).toEqual([]);
    } finally {
      await donor(request, rid, 0, false);
    }
    expect(chainOf(await state(request), rid).donors).toEqual([]);
  }
});

test("Main preempts Reserve donor in sandbox and Reserve never takes Main's proxies", async ({ request }) => {
  test.skip(!MAIN || !R1, "the sandbox has no main node or reserve chain 1");
  try {
    const rRow = await lend(request, R1, 0);
    expect(rRow.from_chain).not.toBe(MAIN);
    expect(chainOf(await state(request), MAIN!).lent ?? []).toEqual([]);
    // Main requests a donor while R1 holds rRow.sid: Main always succeeds (preempting R1 if same sid)
    const mRow = await lend(request, MAIN!, 0);
    expect(mRow.sid).toBeTruthy();
    const st = await state(request);
    expect(chainOf(st, MAIN!).donors!.map((x) => x.sid)).toEqual([mRow.sid]);
    if (mRow.sid === rRow.sid) {
      expect(chainOf(st, R1).donors ?? []).toEqual([]);
    }
    expect(chainOf(st, MAIN!).lent ?? []).toEqual([]);
  } finally {
    await donor(request, MAIN!, 0, false);
    await donor(request, R1, 0, false);
  }
});

test("an ordinary chain: {donor: null, problem: DONOR_NOT_RECIPIENT}; bad requests", async ({ request }) => {
  const r = await donor(request, D, 0, true);
  expect(r.status(), await r.text()).toBe(200);
  expect(await r.json()).toEqual({ donor: null, problem: DONOR_NOT_RECIPIENT });
  const st = await state(request);
  expect(chainOf(st, D).donors ?? []).toEqual([]);
  expect(chainOf(st, D).hops.every((h) => (h.donor ?? null) === null)).toBe(true);
  expect((await donor(request, "no-such-chain", 0, true)).status()).toBe(404);
  if (MAIN) expect((await donor(request, MAIN, 9, true)).status()).toBe(404);
  expect((await request.post("/api/sandbox/donor", { data: { cid: D, hop: 0, dead: "yes" } })).status()).toBe(422);
});

test("donor_nodes off -> every donor taken off, none given; on again - given", async ({ request }) => {
  test.skip(!MAIN, "the sandbox has no main node chain");
  await lend(request, MAIN!, 0);
  try {
    await request.put("/api/settings/donor_nodes", { data: { enabled: false } });
    const st = await state(request);
    expect(chainOf(st, MAIN!).donors).toEqual([]);
    expect(chainOf(st, MAIN!).hops[0].donor ?? null).toBeNull();
    const r = await (await donor(request, MAIN!, 0, true)).json();
    expect(r.donor).toBeNull();
    expect(typeof r.problem).toBe("string");
    await request.put("/api/settings/donor_nodes", { data: { enabled: true } });
    await lend(request, MAIN!, 0);
  } finally {
    await request.put("/api/settings/donor_nodes", { data: { enabled: true } });
    await donor(request, MAIN!, 0, false);
  }
});

test("mods ⚙ «Цепочки»: «Донор прокси вне очереди» switch -> PUT /api/settings/donor_nodes", async ({ page, request }) => {
  await request.put("/api/settings/donor_nodes", { data: { enabled: true } });
  try {
    await page.goto("/main#/mods/apps");
    await page.getByTestId("mods-menu-btn").click();
    const row = page.getByTestId("mods-menu").getByTestId(TID.modsDonorRow);
    await expect(row).toBeVisible();
    await expect(row).toContainText("Донор прокси вне очереди");
    const sw = row.getByTestId(TID.modsDonor);
    await expect(sw).toHaveAttribute("data-state", "checked");
    const put = page.waitForResponse((r) => r.url().endsWith("/api/settings/donor_nodes") && r.request().method() === "PUT");
    await sw.click();
    expect(JSON.parse((await put).request().postData() ?? "{}")).toEqual({ enabled: false });
    await expect(sw).toHaveAttribute("data-state", "unchecked");
    expect(await (await request.get("/api/settings/donor_nodes")).json()).toEqual({ enabled: false });
  } finally {
    await request.put("/api/settings/donor_nodes", { data: { enabled: true } });
  }
});

test("/api/sandbox/reset clears the donors (last: it drops the chains of this spec too)", async ({ request }) => {
  test.skip(!MAIN, "the sandbox has no main node chain");
  await lend(request, MAIN!, 0);
  expect((await (await request.get("/api/donors")).json()).rows).toHaveLength(1);
  expect((await request.post("/api/sandbox/reset")).ok()).toBe(true);
  expect((await (await request.get("/api/donors")).json()).rows).toEqual([]);
  const st = await state(request);
  for (const c of st.chains) {
    expect(c.donors ?? [], c.id).toEqual([]);
    expect(c.lent ?? [], c.id).toEqual([]);
  }
});
