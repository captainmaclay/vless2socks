import { expect, test, type APIRequestContext } from "@playwright/test";
import { TID } from "./helpers";

// «Резервный узел 2» (Р2) over the SANDBOX backend (webui_proto/docs/RESERVE2_DONOR_CONTRACT.md §1.2): settings
// "reserve2" {enabled, default_all} (PUT /api/settings/reserve2 makes the chain: own port 1900-1999, «Прямой режим»,
// order Главный, Р1, Р2), Chain.reserve_slot, /api/state reserve_chain2 / reserve2, off - hidden, DELETE 409
// RESERVE2_LOCKED; the member "@reserve2" at any level (candidates: row 0 "@reserve", row 1 "@reserve2"), 409 SELF /
// TWICE / OFF / the loop Р1 <-> Р2 (RESERVE_LOOP), at most 3 per level (the special ids count); /api/reserve?n=2
// (applied / default_all), /api/reserve/apply?n=2, n=3 -> 422; /api/reserve without n - slot 1 as before. Plus the
// switch «Резервный узел 2» in ⚙ of the mods (main window over the same sandbox). The specs make their own chains.
test.describe.configure({ mode: "serial" });

const R1 = "@reserve";
const R2 = "@reserve2";
const RESERVE2_LOCKED = "Резервный узел 2 нельзя удалить - выключите «Резервный узел 2» в настройках (⚙)";
const RESERVE2_SELF = "Резервный узел 2 не может быть резервом самого себя";
const RESERVE2_OFF = "«Резервный узел 2» выключен - включите его (⚙)";
const RESERVE2_TWICE = "Резервный узел 2 уже стоит резервом этого звена";
const RESERVE_TWICE = "Резервный узел уже стоит резервом этого звена";
const RESERVE_SELF = "Резервный узел не может быть резервом самого себя";
const PAR_FULL = "у звена уже 3 резервных узла - больше нельзя";
const LOOP = /^цикл резервов: .+ - такой резерв никогда не поднимется$/;

type N = { id: string; name: string; proto: string; problem?: string | null; reserve?: boolean; chain?: string | null; slot?: number };
type P = { sid: string; status: string; type: string | null; chain?: string | null; reserve?: boolean; pool: boolean; slot?: number };
type H = { index: number; ref: string; parallel: P[] };
type C = { id: string; name: string; reserve_node: boolean; reserve_slot?: number | null; system_tun: boolean;
  local_socks: number | null; enabled: boolean; state: string; hops: H[]; tun_bypass: boolean };
type S = { chains: C[]; reserve_chain: string | null; reserve_chain2?: string | null;
  reserve2?: { enabled: boolean; default_all: boolean }; parallel_nodes: boolean; nodes: N[];
  meta: { sandbox: boolean; mode?: string } };

async function state(request: APIRequestContext): Promise<S> {
  return (await (await request.get("/api/state")).json()) as S;
}
const chainOf = (s: S, cid: string) => s.chains.find((c) => c.id === cid)!;
const sids = (h: H) => h.parallel.map((p) => p.sid);

async function r2On(request: APIRequestContext, on: boolean) {
  const r = await request.put("/api/settings/reserve2", { data: { enabled: on } });
  expect(r.status(), await r.text()).toBe(200);
  expect(await r.json()).toEqual({ enabled: on });
}

/** The reserve chain `rid` gets one hop (a fitting VLESS node, not in `avoid`) when it has none; returns its ref. */
async function ensureHop(request: APIRequestContext, rid: string, avoid: string[] = []): Promise<string> {
  const c = chainOf(await state(request), rid);
  if (c.hops.length) return c.hops[0].ref;
  const ins: N[] = await (await request.get(`/api/chains/${rid}/candidates?index=0&mode=insert`)).json();
  const pick = ins.find((n) => n.proto === "vless" && !n.problem && !avoid.includes(n.id));
  test.skip(!pick, `no VLESS node fits as hop 1 of ${rid}`);
  const r = await request.post(`/api/chains/${rid}/hops`, { data: { index: 0, kind: "proxy", ref: pick!.id } });
  expect(r.status(), await r.text()).toBe(200);
  return pick!.id;
}

async function newChain(request: APIRequestContext, name: string, n = 2): Promise<C> {
  const s = await state(request);
  const v = s.nodes.filter((x) => x.proto === "vless");
  test.skip(v.length < n + 1, `sandbox has fewer than ${n + 1} VLESS nodes`);
  const r = await request.post("/api/chains", { data: { name, hops: v.slice(0, n).map((x) => ({ kind: "proxy", ref: x.id })) } });
  expect(r.status(), await r.text()).toBe(200);
  return r.json();
}

test.beforeAll(async ({ request }) => {
  const s = await state(request);
  if (s.meta.sandbox !== true || (s.meta.mode && s.meta.mode !== "sandbox"))
    throw new Error(`backend is not in sandbox mode: ${JSON.stringify(s.meta)}`);
  await request.post("/api/sandbox/reset");
  // the sandbox copies the live settings: their switches / defaults must not decide the tests
  await request.put("/api/settings/parallel_nodes", { data: { enabled: true } });
  await request.put("/api/reserve", { data: { default_all: false } });
  await request.put("/api/settings/reserve2", { data: { enabled: false } });
  await request.put("/api/reserve?n=2", { data: { default_all: false } });
  // the live copy may already hold "@reserve"/"@reserve2" in the reserve chains' own lists (e.g. Р1 hop 1 -> Р2):
  // the specs below assume clean reserve chains
  await request.put("/api/settings/reserve2", { data: { enabled: true } });
  const s2 = await state(request);
  for (const rid of [s2.reserve_chain, s2.reserve_chain2]) {
    const c = rid ? chainOf(s2, rid) : undefined;
    for (const h of c?.hops ?? [])
      for (const p of h.parallel)
        if ((p.sid === R1 || p.sid === R2) && !p.pool)
          await request.delete(`/api/chains/${rid}/hops/${h.index}/parallel/${encodeURIComponent(p.sid)}`);
  }
  await request.put("/api/settings/reserve2", { data: { enabled: false } });
});

test.afterAll(async ({ request }) => {
  await request.put("/api/settings/reserve2", { data: { enabled: false } });
  await request.put("/api/settings/parallel_nodes", { data: { enabled: true } });
  await request.post("/api/sandbox/reset");
});

test("Р2 off by default; PUT /api/settings/reserve2 makes it: slot 2, own port, «Прямой режим», order Главный, Р1, Р2", async ({ request }) => {
  let s = await state(request);
  expect(s.reserve_chain).toBeTruthy();
  expect(s.reserve_chain2 ?? null).toBeNull();
  expect(s.reserve2).toEqual({ enabled: false, default_all: false });
  expect(await (await request.get("/api/settings/reserve2")).json()).toEqual({ enabled: false });
  expect(s.chains.filter((c) => c.reserve_node).map((c) => c.id)).toEqual([s.reserve_chain]);
  for (const bad of [{ enabled: "yes" }, { enabled: 1 }, {}]) {
    const r = await request.put("/api/settings/reserve2", { data: bad });
    expect(r.status(), JSON.stringify(bad)).toBe(422);
  }

  await r2On(request, true);
  s = await state(request);
  const r1 = s.reserve_chain!;
  const r2 = s.reserve_chain2!;
  expect(r2).toBeTruthy();
  expect(r2).not.toBe(r1);
  expect(s.reserve2).toEqual({ enabled: true, default_all: false });
  // order: Главный (when there is one), Р1, Р2, the rest
  const ids = s.chains.map((c) => c.id);
  const head = s.chains[0].system_tun ? ids.slice(1, 3) : ids.slice(0, 2);
  expect(head).toEqual([r1, r2]);
  const c1 = chainOf(s, r1), c2 = chainOf(s, r2);
  expect([c1.reserve_node, c1.reserve_slot]).toEqual([true, 1]);
  expect([c2.reserve_node, c2.reserve_slot]).toEqual([true, 2]);
  for (const c of s.chains.filter((x) => !x.reserve_node)) expect(c.reserve_slot ?? null).toBeNull();
  expect(c2.name).toBe("Резервный узел 2");
  expect(c2.enabled).toBe(true);
  expect(c2.tun_bypass).toBe(true);                                      // made with «Прямой режим»
  expect(c2.local_socks).toBeGreaterThanOrEqual(1900);
  expect(c2.local_socks).toBeLessThan(2000);
  expect(c2.local_socks).not.toBe(c1.local_socks);
  // on again: the same chain, no second one
  await r2On(request, true);
  s = await state(request);
  expect(s.reserve_chain2).toBe(r2);
  expect(s.chains.filter((c) => c.reserve_slot === 2)).toHaveLength(1);
});

test("Р2: DELETE 409 RESERVE2_LOCKED; off (PATCH {enabled} = the setting) hides it, the chain answers; on - back", async ({ request }) => {
  await r2On(request, true);
  const r2 = (await state(request)).reserve_chain2!;
  const del = await request.delete(`/api/chains/${r2}`);
  expect(del.status()).toBe(409);
  expect((await del.json()).detail).toBe(RESERVE2_LOCKED);
  const off = await request.patch(`/api/chains/${r2}`, { data: { enabled: false } });
  expect(off.status(), await off.text()).toBe(200);
  expect((await off.json()).enabled).toBe(false);
  expect(await (await request.get("/api/settings/reserve2")).json()).toEqual({ enabled: false });
  const s = await state(request);
  expect(s.reserve_chain2 ?? null).toBeNull();
  expect(s.chains.map((c) => c.id)).not.toContain(r2);
  expect(s.reserve_chain).toBeTruthy();                                  // Р1 untouched
  expect((await request.get(`/api/chains/${r2}/subs`)).status()).toBe(200);
  expect((await request.delete(`/api/chains/${r2}`)).status()).toBe(409);
  await r2On(request, true);
  expect((await state(request)).reserve_chain2).toBe(r2);
  // parallel_nodes off = the common switch: Р2 hidden too (stored "reserve2" kept)
  await request.put("/api/settings/parallel_nodes", { data: { enabled: false } });
  try {
    const s2 = await state(request);
    expect(s2.reserve_chain2 ?? null).toBeNull();
    expect(s2.chains.map((c) => c.id)).not.toContain(r2);
    expect(await (await request.get("/api/settings/reserve2")).json()).toEqual({ enabled: true });
  } finally {
    await request.put("/api/settings/parallel_nodes", { data: { enabled: true } });
  }
  expect((await state(request)).reserve_chain2).toBe(r2);
});

test("candidates: row 0 \"@reserve\", row 1 \"@reserve2\" (only while Р2 is on), slot on both", async ({ request }) => {
  await r2On(request, true);
  const s = await state(request);
  const ch = await newChain(request, "E2E Р2 кандидаты");
  try {
    let cands: N[] = await (await request.get(`/api/chains/${ch.id}/candidates?index=1&mode=parallel`)).json();
    expect(cands.slice(0, 2).map((n) => [n.id, n.reserve, n.chain, n.slot])).toEqual([
      [R1, true, s.reserve_chain, 1], [R2, true, s.reserve_chain2, 2]]);
    expect(cands[1].problem ?? null).toBeNull();
    expect(cands.filter((n) => n.id === R2)).toHaveLength(1);
    await r2On(request, false);
    cands = await (await request.get(`/api/chains/${ch.id}/candidates?index=1&mode=parallel`)).json();
    expect(cands[0].id).toBe(R1);
    expect(cands.map((n) => n.id)).not.toContain(R2);
  } finally {
    await request.put("/api/settings/reserve2", { data: { enabled: true } });
    await request.delete(`/api/chains/${ch.id}`);
  }
});

test("TWO reserve nodes on one hop: \"@reserve\" then \"@reserve2\" -> both stored, a repeat of either - 409 TWICE, a proxy third, the 4th - PAR_FULL", async ({ request }) => {
  await r2On(request, true);
  const s = await state(request);
  const ch = await newChain(request, "E2E Р1+Р2 на звене");
  try {
    let r = await request.post(`/api/chains/${ch.id}/hops/1/parallel`, { data: { sid: R1 } });
    expect(r.status(), await r.text()).toBe(200);
    r = await request.post(`/api/chains/${ch.id}/hops/1/parallel`, { data: { sid: R2 } });
    expect(r.status(), await r.text()).toBe(200);
    const hop: H = (await r.json()).hops[1];
    expect(sids(hop)).toEqual([R1, R2]);
    const [p1, p2] = hop.parallel;
    expect([p1.type, p1.chain, p1.reserve, p1.slot]).toEqual(["chain", s.reserve_chain, true, 1]);
    expect([p2.type, p2.chain, p2.reserve, p2.slot]).toEqual(["chain", s.reserve_chain2, true, 2]);
    expect(p2.pool).toBe(false);
    // the picker after both: both refused with TWICE
    const cands: N[] = await (await request.get(`/api/chains/${ch.id}/candidates?index=1&mode=parallel`)).json();
    expect(cands[0].problem).toBe(RESERVE_TWICE);
    expect(cands[1].problem).toBe(RESERVE2_TWICE);
    // a repeat of either
    const t1 = await request.post(`/api/chains/${ch.id}/hops/1/parallel`, { data: { sid: R1 } });
    expect(t1.status()).toBe(409);
    expect((await t1.json()).detail).toBe(RESERVE_TWICE);
    const t2 = await request.post(`/api/chains/${ch.id}/hops/1/parallel`, { data: { sid: R2 } });
    expect(t2.status()).toBe(409);
    expect((await t2.json()).detail).toBe(RESERVE2_TWICE);
    // a third (an ordinary proxy) fits, the 4th - PAR_FULL (the special ids count)
    const ok = cands.filter((n) => !n.problem && !n.reserve).map((n) => n.id);
    test.skip(ok.length < 2, "fewer than 2 proxies fit as reserve nodes");
    r = await request.post(`/api/chains/${ch.id}/hops/1/parallel`, { data: { sid: ok[0] } });
    expect(r.status(), await r.text()).toBe(200);
    expect(sids((await r.json()).hops[1])).toEqual([R1, R2, ok[0]]);
    const full = await request.post(`/api/chains/${ch.id}/hops/1/parallel`, { data: { sid: ok[1] } });
    expect(full.status()).toBe(409);
    expect((await full.json()).detail).toBe(PAR_FULL);
    // the order the other way round on hop 0 (Р2 first) - also fine; PATCH {parallel} keeps them
    r = await request.patch(`/api/chains/${ch.id}/hops/0`, { data: { parallel: [R2, R1] } });
    expect(r.status(), await r.text()).toBe(200);
    expect(sids((await r.json()).hops[0])).toEqual([R2, R1]);
    const st = chainOf(await state(request), ch.id);
    expect(sids(st.hops[0])).toEqual([R2, R1]);
    expect(sids(st.hops[1])).toEqual([R1, R2, ok[0]]);
    // remove "@reserve2" by the hop endpoint: "@reserve" stays
    expect((await request.delete(`/api/chains/${ch.id}/hops/1/parallel/${encodeURIComponent(R2)}`)).status()).toBe(200);
    expect(sids(chainOf(await state(request), ch.id).hops[1])).toEqual([R1, ok[0]]);
  } finally {
    await request.delete(`/api/chains/${ch.id}`);
  }
});

test("TWO reserve nodes on the bridge of a failover sub-chain (?unit=): \"@reserve\" + \"@reserve2\" in its own list", async ({ request }) => {
  await r2On(request, true);
  const ch = await newChain(request, "E2E Р1+Р2 единица");
  try {
    const sub = await request.post(`/api/chains/${ch.id}/subs`);
    test.skip(!sub.ok(), `no free bridge for a sub-chain in the sandbox: ${await sub.text()}`);
    const u = (await sub.json()).units.find((x: { main: boolean }) => !x.main);
    for (const sid of [R1, R2]) {
      const r = await request.post(`/api/chains/${ch.id}/hops/0/parallel?unit=${u.id}`, { data: { sid } });
      expect(r.status(), `${sid}: ${await r.text()}`).toBe(200);
    }
    const st = chainOf(await state(request), ch.id) as C & { units: { id: string; parallel: P[] }[] };
    expect(st.units.find((x) => x.id === u.id)!.parallel.map((p) => p.sid)).toEqual([R1, R2]);
    expect(st.hops[0].parallel).toEqual([]);                             // the main unit untouched
    const t2 = await request.post(`/api/chains/${ch.id}/hops/0/parallel?unit=${u.id}`, { data: { sid: R2 } });
    expect(t2.status()).toBe(409);
    expect((await t2.json()).detail).toBe(RESERVE2_TWICE);
  } finally {
    await request.delete(`/api/chains/${ch.id}`);
  }
});

test("409: Р2 of itself (SELF), Р2 off (OFF), the loop Р1 <-> Р2 (RESERVE_LOOP)", async ({ request }) => {
  await r2On(request, true);
  const s = await state(request);
  const r1 = s.reserve_chain!, r2 = s.reserve_chain2!;
  const ref1 = await ensureHop(request, r1);
  await ensureHop(request, r2, [ref1]);
  // self
  const self2 = await request.post(`/api/chains/${r2}/hops/0/parallel`, { data: { sid: R2 } });
  expect(self2.status()).toBe(409);
  expect((await self2.json()).detail).toBe(RESERVE2_SELF);
  const self1 = await request.post(`/api/chains/${r1}/hops/0/parallel`, { data: { sid: R1 } });
  expect(self1.status()).toBe(409);
  expect((await self1.json()).detail).toBe(RESERVE_SELF);
  // Р1 -> Р2: allowed (explicitly, one way), Р2 -> Р1 then closes a loop
  const a = await request.post(`/api/chains/${r1}/hops/0/parallel`, { data: { sid: R2 } });
  expect(a.status(), await a.text()).toBe(200);
  try {
    const loop = await request.post(`/api/chains/${r2}/hops/0/parallel`, { data: { sid: R1 } });
    expect(loop.status()).toBe(409);
    const why = (await loop.json()).detail as string;
    expect(why).toMatch(LOOP);
    expect(why).toContain("Резервный узел 2 → Резервный узел");
    const cands: N[] = await (await request.get(`/api/chains/${r2}/candidates?index=0&mode=parallel`)).json();
    expect(cands[0].id).toBe(R1);
    expect(cands[0].problem ?? "").toMatch(LOOP);
    expect(cands[1].problem).toBe(RESERVE2_SELF);
  } finally {
    await request.delete(`/api/chains/${r1}/hops/0/parallel/${encodeURIComponent(R2)}`);
  }
  // with Р1 -> Р2 gone, Р2 -> Р1 is fine (and then Р1 -> Р2 is the loop)
  const b = await request.post(`/api/chains/${r2}/hops/0/parallel`, { data: { sid: R1 } });
  expect(b.status(), await b.text()).toBe(200);
  try {
    const loop = await request.post(`/api/chains/${r1}/hops/0/parallel`, { data: { sid: R2 } });
    expect(loop.status()).toBe(409);
    expect((await loop.json()).detail).toMatch(LOOP);
  } finally {
    await request.delete(`/api/chains/${r2}/hops/0/parallel/${encodeURIComponent(R1)}`);
  }
  // off: "@reserve2" refused with OFF
  const ch = await newChain(request, "E2E Р2 выкл");
  try {
    await r2On(request, false);
    const off = await request.post(`/api/chains/${ch.id}/hops/1/parallel`, { data: { sid: R2 } });
    expect(off.status()).toBe(409);
    expect((await off.json()).detail).toBe(RESERVE2_OFF);
    expect((await request.post(`/api/chains/${ch.id}/hops/1/parallel`, { data: { sid: R1 } })).status()).toBe(200);
  } finally {
    await request.put("/api/settings/reserve2", { data: { enabled: true } });
    await request.delete(`/api/chains/${ch.id}`);
  }
});

test("the main node takes \"@reserve2\": Р2 «Прямой режим» off -> 409 (a cycle through the main node)", async ({ request }) => {
  await request.put("/api/settings/parallel_main_default", { data: { enabled: false } });
  const sys = await (await request.get("/api/settings/system_tun")).json();
  let main = sys.chain as string | null;
  if (!main) main = (await (await request.put("/api/settings/system_tun", { data: { enabled: true } })).json()).chain ?? null;
  test.skip(!main, "the sandbox has no main node chain");
  await r2On(request, true);
  const r2 = (await state(request)).reserve_chain2!;
  await ensureHop(request, r2);
  // the sandbox copies the live settings: the main node may already hold "@reserve2" - then keep it as it is
  const had = (chainOf(await state(request), main!).hops?.[0]?.parallel ?? []).some((x: any) => (x?.sid ?? x) === R2);
  if (!had) {
    const add = await request.post(`/api/chains/${main}/hops/0/parallel`, { data: { sid: R2 } });
    expect(add.status(), await add.text()).toBe(200);
  }
  try {
    const r = await request.patch(`/api/chains/${r2}`, { data: { tun_bypass: false } });
    expect(r.status()).toBe(409);
    expect((await r.json()).detail).toMatch(/Резервн\S* узл\S* 2|цикл резервов/);
    const p = await request.patch(`/api/chains/${r2}`, { data: { parallel_main: true } });
    expect(p.status()).toBe(409);
    expect(chainOf(await state(request), r2).tun_bypass).toBe(true);
  } finally {
    if (!had) await request.delete(`/api/chains/${main}/hops/0/parallel/${encodeURIComponent(R2)}`);
  }
});

test("/api/reserve?n=2: applied (reserve / own incl. the other slot / pool), default_all; n=3 -> 422; without n - slot 1 as before", async ({ request }) => {
  await r2On(request, true);
  const s = await state(request);
  const r1 = s.reserve_chain!, r2 = s.reserve_chain2!;
  const ch = await newChain(request, "E2E Р2 applied");
  try {
    expect((await request.post(`/api/chains/${ch.id}/hops/0/parallel`, { data: { sid: R1 } })).status()).toBe(200);
    expect((await request.post(`/api/chains/${ch.id}/hops/1/parallel`, { data: { sid: R2 } })).status()).toBe(200);
    const g2 = await (await request.get("/api/reserve?n=2")).json();
    expect([g2.n, g2.sid, g2.chain, g2.default_all, g2.mode]).toEqual([2, R2, r2, false, "failover"]);
    expect(Array.isArray(g2.donors)).toBe(true);
    const mine2 = g2.applied.filter((a: { cid: string }) => a.cid === ch.id).map((a: { hop: number; via: string }) => [a.hop, a.via]);
    expect(mine2).toEqual([[0, "own"], [1, "reserve"]]);
    expect(g2.applied.map((a: { cid: string }) => a.cid)).not.toContain(r2);
    // without n = n=1: the same shape as before + n / sid
    const g1 = await (await request.get("/api/reserve")).json();
    expect([g1.n, g1.sid, g1.chain]).toEqual([1, R1, r1]);
    expect(await (await request.get("/api/reserve?n=1")).json()).toEqual(g1);
    const mine1 = g1.applied.filter((a: { cid: string }) => a.cid === ch.id).map((a: { hop: number; via: string }) => [a.hop, a.via]);
    expect(mine1).toEqual([[0, "reserve"], [1, "own"]]);
    expect(g1.applied.map((a: { cid: string }) => a.cid)).not.toContain(r1);
    // n outside {1,2}
    for (const n of ["3", "0", "x"]) {
      const r = await request.get(`/api/reserve?n=${n}`);
      expect(r.status(), n).toBe(422);
    }
    const bad = await request.get("/api/reserve?n=3");
    expect(JSON.stringify(await bad.json())).toContain("n: 1 или 2");
    expect((await request.put("/api/reserve?n=3", { data: { default_all: true } })).status()).toBe(422);
    expect((await request.post("/api/reserve/apply?n=3", { data: { cid: ch.id } })).status()).toBe(422);
    // PUT ?n=2: only default_all
    expect((await request.put("/api/reserve?n=2", { data: { nodes: [] } })).status()).toBe(422);
    expect((await request.put("/api/reserve?n=2", { data: { auto: true } })).status()).toBe(422);
    expect((await request.put("/api/reserve?n=2", { data: { default_all: "yes" } })).status()).toBe(422);
    // default_all of slot 2: the levels without their own list take "@reserve2" (pool), slot 1 untouched
    expect((await request.delete(`/api/chains/${ch.id}/hops/1/parallel/${encodeURIComponent(R2)}`)).status()).toBe(200);
    const d = await (await request.put("/api/reserve?n=2", { data: { default_all: true } })).json();
    expect([d.n, d.default_all]).toEqual([2, true]);
    let st = await state(request);
    expect(st.reserve2).toEqual({ enabled: true, default_all: true });
    expect((await (await request.get("/api/reserve")).json()).default_all).toBe(false);
    const c = chainOf(st, ch.id);
    expect(c.hops[0].parallel.map((p) => [p.sid, p.pool])).toEqual([[R1, false]]);    // own list - no default
    expect(c.hops[1].parallel.map((p) => [p.sid, p.pool])).toEqual([[R2, true]]);
    const g2b = await (await request.get("/api/reserve?n=2")).json();
    expect(g2b.applied.filter((a: { cid: string }) => a.cid === ch.id).map((a: { hop: number; via: string }) => [a.hop, a.via]))
      .toEqual([[0, "own"], [1, "pool"]]);
    // default_all gives no reserve to the reserve chains themselves
    for (const rid of [r1, r2])
      expect(chainOf(st, rid).hops.flatMap((h) => sids(h))).not.toContain(R2);
    // both slots by default: one level without a list -> ["@reserve", "@reserve2"] in slot order
    await request.put("/api/reserve", { data: { default_all: true } });
    st = await state(request);
    expect(chainOf(st, ch.id).hops[1].parallel.map((p) => [p.sid, p.pool])).toEqual([[R1, true], [R2, true]]);
  } finally {
    await request.put("/api/reserve", { data: { default_all: false } });
    await request.put("/api/reserve?n=2", { data: { default_all: false } });
    await request.delete(`/api/chains/${ch.id}`);
  }
});

test("/api/reserve/apply?n=2: whole chain / one hop, n in the body, 409 SELF / OFF; apply without n - \"@reserve\"", async ({ request }) => {
  await r2On(request, true);
  const r2 = (await state(request)).reserve_chain2!;
  const ch = await newChain(request, "E2E Р2 apply");
  try {
    const ap = await request.post("/api/reserve/apply?n=2", { data: { cid: ch.id } });
    expect(ap.status(), await ap.text()).toBe(200);
    expect((await ap.json()).applied).toEqual([{ hop: 0, unit: null }, { hop: 1, unit: null }]);
    let c = chainOf(await state(request), ch.id);
    expect(c.hops.map(sids)).toEqual([[R2], [R2]]);
    const rm = await (await request.delete("/api/reserve/apply?n=2", { data: { cid: ch.id, hop: 0 } })).json();
    expect(rm.applied).toEqual([{ hop: 0, unit: null }]);
    // n in the body (no query)
    const body = await (await request.post("/api/reserve/apply", { data: { cid: ch.id, hop: 0, n: 2 } })).json();
    expect(body.applied).toEqual([{ hop: 0, unit: null }]);
    // the query wins over the body
    const q = await (await request.delete("/api/reserve/apply?n=2", { data: { cid: ch.id, hop: 0, n: 1 } })).json();
    expect(q.applied).toEqual([{ hop: 0, unit: null }]);
    c = chainOf(await state(request), ch.id);
    expect(c.hops.map(sids)).toEqual([[], [R2]]);
    // slot 1 as before: "@reserve" next to "@reserve2"
    const a1 = await (await request.post("/api/reserve/apply", { data: { cid: ch.id } })).json();
    expect(a1.applied).toEqual([{ hop: 0, unit: null }, { hop: 1, unit: null }]);
    expect(chainOf(await state(request), ch.id).hops.map(sids)).toEqual([[R1], [R2, R1]]);
    // 409
    const self = await request.post("/api/reserve/apply?n=2", { data: { cid: r2 } });
    expect(self.status()).toBe(409);
    expect((await self.json()).detail).toBe(RESERVE2_SELF);
    await r2On(request, false);
    const off = await request.post("/api/reserve/apply?n=2", { data: { cid: ch.id } });
    expect(off.status()).toBe(409);
    expect((await off.json()).detail).toBe(RESERVE2_OFF);
  } finally {
    await request.put("/api/settings/reserve2", { data: { enabled: true } });
    await request.delete(`/api/chains/${ch.id}`);
  }
});

test("the mock: \"@reserve2\" answers only while Р2 is up", async ({ request }) => {
  await r2On(request, true);
  const s = await state(request);
  const r2 = s.reserve_chain2!;
  await ensureHop(request, r2);
  await request.post(`/api/chains/${r2}/start`);
  const ch = await newChain(request, "E2E Р2 mock");
  try {
    expect((await request.post(`/api/chains/${ch.id}/hops/1/parallel`, { data: { sid: R2 } })).status()).toBe(200);
    await request.post(`/api/chains/${ch.id}/start`);
    await expect(async () => {
      const st = await state(request);
      expect(chainOf(st, r2).state).toBe("up");
      const c = chainOf(st, ch.id);
      expect(c.state).toBe("up");
      expect(c.hops[1].parallel[0]).toMatchObject({ sid: R2, status: "ok", chain: r2 });
    }).toPass({ timeout: 15_000 });
    await request.post(`/api/chains/${r2}/stop`);
    await expect(async () => {
      expect(chainOf(await state(request), ch.id).hops[1].parallel[0].status).toBe("dead");
    }).toPass({ timeout: 10_000 });
  } finally {
    await request.delete(`/api/chains/${ch.id}`);
  }
});

test("mods ⚙ «Цепочки»: «Резервный узел 2» right after «Резервный узел», PUT /api/settings/reserve2, «открыть» -> the block of slot 2", async ({ page, request }) => {
  await request.put("/api/settings/parallel_nodes", { data: { enabled: true } });
  await request.put("/api/settings/reserve2", { data: { enabled: false } });
  try {
    await page.goto("/main#/mods/apps");
    await page.getByTestId("mods-menu-btn").click();
    const block = page.getByTestId("mods-menu").getByTestId("mods-chains-block");
    await expect(block).toBeVisible();
    const rows = await block.locator('[data-testid="mods-systun-row"], [data-testid="mods-rsv-row"], [data-testid="mods-rsv2-row"]')
      .evaluateAll((els) => els.map((e) => e.getAttribute("data-testid")));
    expect(rows).toEqual(["mods-systun-row", "mods-rsv-row", TID.modsRsv2Row]);
    await expect(block.getByTestId(TID.modsRsv2Hint)).toBeVisible();
    const sw = block.getByTestId(TID.modsRsv2);
    await expect(sw).toHaveAttribute("data-state", "unchecked");
    await expect(block.getByTestId(TID.modsRsv2Open)).toHaveCount(0);
    const put = page.waitForResponse((r) => r.url().endsWith("/api/settings/reserve2") && r.request().method() === "PUT");
    await sw.click();
    expect(JSON.parse((await put).request().postData() ?? "{}")).toEqual({ enabled: true });
    await expect(sw).toHaveAttribute("data-state", "checked");
    expect(await (await request.get("/api/settings/reserve2")).json()).toEqual({ enabled: true });
    await block.getByTestId(TID.modsRsv2Open).click();
    await expect(page.locator(`[data-testid="${TID.rsvchainBlock}"][data-slot="2"]`)).toBeVisible({ timeout: 10_000 });
    await expect(page.getByTestId("chain-title")).toHaveText("Резервный узел 2");
    const order = await page.getByTestId("chain-row").evaluateAll((els) => els.map((e) => e.getAttribute("data-reserve") ?? (e.hasAttribute("data-systun") ? "sys" : "")));
    const i1 = order.indexOf("1");
    expect(i1).toBeGreaterThanOrEqual(0);
    expect(order[i1 + 1]).toBe("2");
  } finally {
    await request.put("/api/settings/parallel_nodes", { data: { enabled: true } });
    await request.put("/api/settings/reserve2", { data: { enabled: false } });
  }
});
