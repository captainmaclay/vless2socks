import { expect, test } from "@playwright/test";

// The main node (System TUN, build/system_tun_brief.md) over the SANDBOX backend: settings "system_tun"
// (GET/PUT /api/settings/system_tun), port checks, the main node chain first in /api/state and not deletable.
test.describe.configure({ mode: "serial" });

test.beforeAll(async ({ request }) => {
  const meta = (await (await request.get("/api/state")).json()).meta ?? {};
  if (meta.sandbox !== true) throw new Error(`backend is not in sandbox mode: ${JSON.stringify(meta)}`);
  await request.post("/api/sandbox/reset");
});

test.afterAll(async ({ request }) => {
  await request.post("/api/sandbox/reset");
});

test("GET: settings shape, /api/state carries system_tun", async ({ request }) => {
  const r = await request.get("/api/settings/system_tun");
  expect(r.status()).toBe(200);
  const s = await r.json();
  expect(typeof s.enabled).toBe("boolean");
  expect(s.port).toBeGreaterThanOrEqual(1024);
  expect(s.port).toBeLessThanOrEqual(65535);
  expect(typeof s.tun_name).toBe("string");
  expect(s.admin).toBe(true);
  const st = await (await request.get("/api/state")).json();
  expect(st.system_tun.port).toBe(s.port);
  expect(st.system_tun.chain).toBe(s.chain);
  if (s.chain) {
    expect(st.chains[0].id).toBe(s.chain);           // the main node is always first
    expect(st.chains[0].system_tun).toBe(true);
  }
  for (const c of st.chains.slice(1)) expect(c.system_tun).toBe(false);
});

test("PUT: bad values -> 422 with a text", async ({ request }) => {
  for (const data of [{}, { port: 80 }, { port: 60000 }, { port: "abc" }, { enabled: "yes" }]) {
    const r = await request.put("/api/settings/system_tun", { data });
    expect(r.status(), JSON.stringify(data)).toBe(422);
    expect(typeof (await r.json()).detail).toBe("string");
  }
});

test("PUT: a port taken by a chain / node -> 409 with a text", async ({ request }) => {
  const st = await (await request.get("/api/state")).json();
  expect(st.system_tun.port_max).toBe(55535);
  const ch = st.chains.find((c: { local_socks: number | null; system_tun: boolean }) => c.local_socks && !c.system_tun);
  if (ch) {
    const r = await request.put("/api/settings/system_tun", { data: { port: ch.local_socks } });
    expect(r.status()).toBe(409);
    expect((await r.json()).detail).toMatch(/занят|зарезервирован/);
  }
  const node = st.nodes.find((n: { port: number | null }) => (n.port ?? 0) >= 1024 && n.port !== st.system_tun.port);
  if (node) {
    const r = await request.put("/api/settings/system_tun", { data: { port: node.port } });
    expect(r.status()).toBe(409);
    expect((await r.json()).detail).toMatch(/узлом|прокси|занят/);
  }
});

test("PUT: enabled + a free port are stored (tun_name kept)", async ({ request }) => {
  const before = await (await request.get("/api/settings/system_tun")).json();
  const st = await (await request.get("/api/state")).json();
  const used = new Set<number>(st.nodes.map((n: { port: number | null }) => n.port ?? 0));
  const port = [47111, 47112, 47113].find((p) => !used.has(p))!;
  const r = await request.put("/api/settings/system_tun", { data: { enabled: !before.enabled, port } });
  expect(r.status()).toBe(200);
  const s = await r.json();
  expect(s.enabled).toBe(!before.enabled);
  expect(s.port).toBe(port);
  expect(s.tun_name).toBe(before.tun_name);
  const again = await (await request.get("/api/settings/system_tun")).json();
  expect(again.port).toBe(port);
  // the same port again is no conflict (own port)
  expect((await request.put("/api/settings/system_tun", { data: { port } })).status()).toBe(200);
});

test("PUT enabled: the main node chain is made (first, own port), kept when switched off", async ({ request }) => {
  const st0 = await (await request.get("/api/state")).json();
  test.skip(!st0.nodes.some((n: { proto: string }) => n.proto === "vless"), "the sandbox has no VLESS proxy");
  const on = await (await request.put("/api/settings/system_tun", { data: { enabled: true } })).json();
  expect(on.enabled).toBe(true);
  expect(on.chain).toBeTruthy();
  expect(on.current?.sid).toBeTruthy();
  const st = await (await request.get("/api/state")).json();
  expect(st.chains[0].id).toBe(on.chain);
  expect(st.chains[0].system_tun).toBe(true);
  expect(st.chains[0].local_socks).toBe(on.port);
  const off = await (await request.put("/api/settings/system_tun", { data: { enabled: false } })).json();
  expect(off.enabled).toBe(false);
  expect(off.chain).toBe(on.chain);
});

test("PATCH tun_bypass of a chain: stored, in the whitelist; the main node -> 409; bad value -> 422", async ({ request }) => {
  // the sandbox copies the live settings: their "parallel_main_default" would keep service chains direct (409 on off)
  await request.put("/api/settings/parallel_main_default", { data: { enabled: false } });
  const s = await (await request.get("/api/settings/system_tun")).json();
  const st = await (await request.get("/api/state")).json();
  // an ordinary chain: not a reserve node (the sandbox copies the live settings - a main node holding "@reserve"
  // refuses its reserve node "Прямой режим" off, 409) and not in its own "Главный ∥ мост" (always direct)
  const ch = st.chains.find((c: { system_tun: boolean; reserve_node?: boolean; parallel_main?: boolean }) =>
    !c.system_tun && !c.reserve_node && !c.parallel_main);
  test.skip(!ch, "no ordinary chain in the sandbox");
  const r = await request.patch(`/api/chains/${encodeURIComponent(ch.id)}`, { data: { tun_bypass: true } });
  expect(r.status()).toBe(200);
  expect((await r.json()).tun_bypass).toBe(true);
  let d = (await (await request.get("/api/settings/system_tun")).json()).direct as { kind: string; id: string }[];
  expect(d.some((x) => x.kind === "chain" && x.id === ch.id)).toBe(true);
  if (s.chain) {
    expect(d[0]).toMatchObject({ kind: "main", id: s.chain });
    const m = await request.patch(`/api/chains/${encodeURIComponent(s.chain)}`, { data: { tun_bypass: false } });
    expect(m.status()).toBe(409);
  }
  expect((await request.patch(`/api/chains/${encodeURIComponent(ch.id)}`, { data: { tun_bypass: "yes" } })).status()).toBe(422);
  expect((await request.patch(`/api/chains/${encodeURIComponent(ch.id)}`, { data: { tun_bypass: false } })).status()).toBe(200);
  d = (await (await request.get("/api/settings/system_tun")).json()).direct;
  expect(d.some((x) => x.kind === "chain" && x.id === ch.id)).toBe(false);
});

test("«Прямой режим» of a service On-Bridge chain: PATCH tun_bypass accepted, hops kept, via_main null", async ({ request }) => {
  // the sandbox copies the live settings: their "parallel_main_default" would keep service chains direct (409 on off)
  await request.put("/api/settings/parallel_main_default", { data: { enabled: false } });
  const st = await (await request.get("/api/state")).json();
  const ch = st.chains.find((c: { service?: boolean; system_tun?: boolean; parallel_main?: boolean }) => c.service && !c.system_tun && !c.parallel_main)
    ?? st.chains.find((c: { service?: boolean; system_tun?: boolean }) => c.service && !c.system_tun);
  test.skip(!ch, "no service On-Bridge chain in the sandbox");
  if (ch.parallel_main) {
    expect((await request.patch(`/api/chains/${encodeURIComponent(ch.id)}`, { data: { parallel_main: false } })).status()).toBe(200);
  }
  const refs = ch.hops.map((h: { ref: string }) => h.ref);
  const r = await request.patch(`/api/chains/${encodeURIComponent(ch.id)}`, { data: { tun_bypass: true } });
  expect(r.status()).toBe(200);
  const on = await r.json();
  expect(on).toMatchObject({ tun_bypass: true, service: true, via_main: null });
  expect(on.hops.map((h: { ref: string }) => h.ref)).toEqual(refs);
  const off = await request.patch(`/api/chains/${encodeURIComponent(ch.id)}`, { data: { tun_bypass: false } });
  expect(off.status()).toBe(200);
  expect(await off.json()).toMatchObject({ tun_bypass: false, service: true });
});

test("node tun_bypass through the main window sandbox shows up in the whitelist", async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
  const r = await request.post("/api/main/overview/nodes/set", { data: { sids: ["Proxy-1"], set: { tun_bypass: true } } });
  expect(r.status()).toBe(200);
  const d = (await (await request.get("/api/settings/system_tun")).json()).direct as { kind: string; id: string; socket: number }[];
  expect(d.find((x) => x.kind === "node" && x.id === "Proxy-1")?.socket).toBeTruthy();
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

test("DELETE of the main node chain -> 409 (switch it off in the settings)", async ({ request }) => {
  const s = await (await request.get("/api/settings/system_tun")).json();
  test.skip(!s.chain, "the sandbox has no main node chain (the core creates it at the first enabling)");
  const r = await request.delete(`/api/chains/${encodeURIComponent(s.chain)}`);
  expect(r.status()).toBe(409);
  expect((await r.json()).detail).toContain("выключите");
});

// The direct set of the main node ("Главный узел - прямые"): GET "direct_set" / "direct_candidates",
// POST …/direct/refresh (an imitated probe in the sandbox), POST …/direct {sid}, DELETE …/direct/{sid}.
type DNode = { sid: string; name: string; host: string; port: number; mode: string; ok: boolean | null; ms: number | null; checked: string | null };
type DSet = { nodes: DNode[]; probing: boolean; checked: string | null; alive: number; warning: string; error: string };
const NO_DIRECT = "нет узлов, работающих напрямую";
const D = "/api/settings/system_tun/direct";

test("direct set: empty -> error, no main node chain; add / remove by hand; bad requests", async ({ request }) => {
  await request.post("/api/sandbox/reset");
  await request.put("/api/settings/system_tun", { data: { mode: "manual" } });
  let s = await (await request.get("/api/settings/system_tun")).json();
  const had = s.chain as string | null;   // the sandbox is a copy: the main node chain may already be there (made live)
  for (const n of (s.direct_set as DSet).nodes) await request.delete(`${D}/${encodeURIComponent(n.sid)}`);   // a copied non-empty set
  s = await (await request.get("/api/settings/system_tun")).json();
  const ds = s.direct_set as DSet;
  expect(ds.nodes).toEqual([]);
  expect(ds.error).toBe(NO_DIRECT);
  expect(ds.probing).toBe(false);
  expect(ds.alive).toBe(0);
  const cands = s.direct_candidates as { sid: string; name: string; host: string; port: number }[];
  test.skip(!cands.length, "the sandbox has no VLESS proxy");
  const st = await (await request.get("/api/state")).json();
  for (const c of cands) expect(st.nodes.find((n: { id: string }) => n.id === c.sid)?.proto).toBe("vless");
  // bad requests
  expect((await request.post(D, { data: {} })).status()).toBe(400);
  const bad = await request.post(D, { data: { sid: "no-such-node" } });
  expect(bad.status()).toBe(400);
  expect((await bad.json()).detail).toContain("нет узла");
  const other = st.nodes.find((n: { proto: string }) => n.proto !== "vless");
  if (other) {
    const r = await request.post(D, { data: { sid: other.id } });
    expect(r.status()).toBe(400);
    expect((await r.json()).detail).toContain("VLESS");
  }
  expect((await request.delete(`${D}/no-such-node`)).status()).toBe(404);
  // add by hand: manual, not probed yet, one member - the warning; it leaves the candidates
  const sid = cands[0].sid;
  const add = await request.post(D, { data: { sid } });
  expect(add.status()).toBe(200);
  const a = await add.json();
  expect((a.direct_set as DSet).nodes).toHaveLength(1);
  expect((a.direct_set as DSet).nodes[0]).toMatchObject({ sid, mode: "manual", ok: null, ms: null, checked: null });
  expect((a.direct_set as DSet).error).toBe("");
  expect((a.direct_set as DSet).warning).toContain("только один рабочий узел");
  expect(a.direct_candidates.some((c: { sid: string }) => c.sid === sid)).toBe(false);
  // remove: the set is empty again; switched on with an empty set - no chain of the main node
  const del = await request.delete(`${D}/${encodeURIComponent(sid)}`);
  expect(del.status()).toBe(200);
  expect(((await del.json()).direct_set as DSet).error).toBe(NO_DIRECT);
  const on = await (await request.put("/api/settings/system_tun", { data: { enabled: true } })).json();
  expect(on.enabled).toBe(true);
  expect(on.chain).toBe(had);   // an empty set makes no chain (a chain copied into the sandbox stays)
  expect(on.direct_set.error).toBe(NO_DIRECT);
  expect((await (await request.get("/api/state")).json()).chains.some((c: { system_tun: boolean }) => c.system_tun)).toBe(had !== null);
});

test("direct set: refresh -> probing, then the set is filled (auto), the main node chain appears, a manual member stays", async ({ request }) => {
  let s = await (await request.get("/api/settings/system_tun")).json();
  test.skip(!s.direct_candidates.length, "the sandbox has no VLESS proxy");
  const probing = async () => ((await (await request.get("/api/settings/system_tun")).json()).direct_set as DSet).probing;
  const r = await request.post(`${D}/refresh`);
  expect(r.status()).toBe(200);
  expect(((await r.json()).direct_set as DSet).probing).toBe(true);
  // a second refresh while one runs: no second probe, still probing
  expect(((await (await request.post(`${D}/refresh`)).json()).direct_set as DSet).probing).toBe(true);
  await expect.poll(probing, { timeout: 15_000, intervals: [500] }).toBe(false);
  s = await (await request.get("/api/settings/system_tun")).json();
  const ds = s.direct_set as DSet;
  expect(ds.nodes.length).toBeGreaterThan(0);
  expect(ds.error).toBe("");
  expect(ds.checked).toMatch(/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$/);
  expect(ds.alive).toBe(ds.nodes.length);
  for (const n of ds.nodes) {
    expect(n).toMatchObject({ mode: "auto", ok: true });
    expect(n.ms).toBeGreaterThan(0);
    expect(n.checked).toBeTruthy();
  }
  // the option is on (the previous test): the chain of the main node is made from the set, hop 1 is a member -
  // unless hop 1 is on favorites sets the USER chose (decision 17.11.2026, chains_model.main_hop1_user_sets; the
  // sandbox is a copy of the live settings): then hop 1 is never rebound to the direct set, it is one of its pool
  expect(s.chain).toBeTruthy();
  const st = await (await request.get("/api/state")).json();
  expect(st.chains[0].id).toBe(s.chain);
  const dsetId = (st.sets as { id: string; name: string }[]).find((x) => x.name === "Главный узел - прямые")?.id;
  expect(dsetId).toBeTruthy();
  const hop1 = st.chains[0].hops[0] as { sets: string[]; pool: string[] };
  const ownSets = (hop1.sets ?? []).filter((id) => id !== dsetId);
  if (ownSets.length) expect(hop1.pool).toContain(s.current.sid);
  else expect(ds.nodes.map((n) => n.sid)).toContain(s.current.sid);
  // a proxy that fails the probe, added by hand: the next probe keeps it (ok: false)
  const dead = (s.direct_candidates as { sid: string }[])[0];
  if (dead) {
    expect((await request.post(D, { data: { sid: dead.sid } })).status()).toBe(200);
    await request.post(`${D}/refresh`);
    await expect.poll(probing, { timeout: 15_000, intervals: [500] }).toBe(false);
    const again = (await (await request.get("/api/settings/system_tun")).json()).direct_set as DSet;
    expect(again.nodes.find((n) => n.sid === dead.sid)).toMatchObject({ mode: "manual", ok: false, ms: null });
    expect(again.alive).toBe(again.nodes.length - 1);
  }
  await request.put("/api/settings/system_tun", { data: { enabled: false } });
});
