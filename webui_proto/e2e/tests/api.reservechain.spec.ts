import { expect, test, type APIRequestContext } from "@playwright/test";

// «Резервный узел» as a SERVICE CHAIN over the SANDBOX backend (webui_proto/docs/RESERVE_CHAIN_CONTRACT.md):
// the chain with "reserve_node": true is made while settings "parallel_nodes" is on (GET /api/state "reserve_chain"),
// second after the main node, own port 1900-1999, hidden (not removed) while off, DELETE 409; the member "@reserve"
// heads the parallel picker, stands at any level, GET /api/reserve names where it is applied, POST / DELETE
// /api/reserve/apply add / remove it, PUT /api/reserve {default_all} gives it to every level without its own list;
// the mock carries the level through it only while the reserve chain is up. API only (the UI is the front's specs).
test.describe.configure({ mode: "serial" });

const RSV = "@reserve";
type N = { id: string; name: string; proto: string; problem?: string | null; reserve?: boolean; chain?: string };
type P = { sid: string; status: string; type: string; chain: string | null; reserve?: boolean; pool: boolean };
type H = { index: number; parallel: P[] };
type C = { id: string; name: string; reserve_node: boolean; reserve_slot?: number | null; system_tun: boolean; local_socks: number | null;
  enabled: boolean; state: string; hops: H[]; tun_bypass: boolean };

let defaultAll = false;

async function state(request: APIRequestContext) {
  return (await (await request.get("/api/state")).json()) as { chains: C[]; reserve_chain: string | null;
    parallel_nodes: boolean; nodes: N[]; meta: { sandbox: boolean; mode?: string } };
}

test.beforeAll(async ({ request }) => {
  const s = await state(request);
  if (s.meta.sandbox !== true || (s.meta.mode && s.meta.mode !== "sandbox"))
    throw new Error(`backend is not in sandbox mode: ${JSON.stringify(s.meta)}`);
  // the sandbox copies the live settings: their switch / default must not decide the tests
  await request.put("/api/settings/parallel_nodes", { data: { enabled: true } });
  defaultAll = (await (await request.get("/api/reserve")).json()).default_all === true;
  await request.put("/api/reserve", { data: { default_all: false } });
});

test.afterAll(async ({ request }) => {
  await request.put("/api/settings/parallel_nodes", { data: { enabled: true } });
  await request.put("/api/reserve", { data: { default_all: defaultAll } });
});

test("the reserve chain: made while on, second after the main node, own port, hidden while off, never deleted", async ({ request }) => {
  const s = await state(request);
  expect(s.parallel_nodes).toBe(true);
  const rid = s.reserve_chain;
  expect(rid).toBeTruthy();
  const order = s.chains.filter((c) => !c.system_tun);
  expect(order[0].id).toBe(rid);
  const rc = order[0];
  expect(rc.reserve_node).toBe(true);
  expect(rc.enabled).toBe(true);
  expect(rc.local_socks).toBeGreaterThanOrEqual(1900);
  expect(rc.local_socks).toBeLessThan(2000);
  expect(s.chains.filter((c) => c.reserve_node && c.reserve_slot !== 2)).toHaveLength(1);   // Резервный узел 2 (slot 2) - отдельно
  const del = await request.delete(`/api/chains/${rid}`);
  expect(del.status()).toBe(409);
  // off: hidden from the list, "reserve_chain" null, the chain itself still answers; PATCH {enabled} = the setting
  const off = await request.patch(`/api/chains/${rid}`, { data: { enabled: false } });
  expect(off.status()).toBe(200);
  expect((await off.json()).enabled).toBe(false);
  expect(await (await request.get("/api/settings/parallel_nodes")).json()).toEqual({ enabled: false });
  const s2 = await state(request);
  expect(s2.reserve_chain).toBeNull();
  expect(s2.chains.map((c) => c.id)).not.toContain(rid);
  expect((await request.get(`/api/chains/${rid}/subs`)).status()).toBe(200);
  await request.put("/api/settings/parallel_nodes", { data: { enabled: true } });
  const s3 = await state(request);
  expect(s3.reserve_chain).toBe(rid);
});

test("@reserve: first in the picker, any level, applied / removed through /api/reserve/apply, default_all", async ({ request }) => {
  const s = await state(request);
  const rid = s.reserve_chain!;
  const v = s.nodes.filter((n) => n.proto === "vless");
  test.skip(v.length < 3, "sandbox has fewer than 3 VLESS nodes");
  const ch = await (await request.post("/api/chains", {
    data: { name: "E2E резерв-цепочка", hops: [{ kind: "proxy", ref: v[0].id }, { kind: "proxy", ref: v[1].id }] },
  })).json();
  try {
    const cands: N[] = await (await request.get(`/api/chains/${ch.id}/candidates?index=1&mode=parallel`)).json();
    expect(cands[0].id).toBe(RSV);
    expect(cands[0].reserve).toBe(true);
    expect(cands[0].chain).toBe(rid);
    expect(cands[0].problem).toBeNull();
    const add = await request.post(`/api/chains/${ch.id}/hops/1/parallel`, { data: { sid: RSV } });
    expect(add.status(), await add.text()).toBe(200);
    const row: P = (await add.json()).hops[1].parallel[0];
    expect([row.sid, row.type, row.chain, row.reserve]).toEqual([RSV, "chain", rid, true]);
    const twice = await request.post(`/api/chains/${ch.id}/hops/1/parallel`, { data: { sid: RSV } });
    expect(twice.status()).toBe(409);
    let g = await (await request.get("/api/reserve")).json();
    expect(g.chain).toBe(rid);
    expect(g.mode).toBe("failover");
    const mine = g.applied.filter((a: { cid: string }) => a.cid === ch.id);
    expect(mine.map((a: { hop: number; via: string }) => [a.hop, a.via])).toEqual([[1, "reserve"]]);
    expect(["standby", "active", "dead"]).toContain(mine[0].state);
    // apply to the whole chain: hop 1 gets it, hop 2 has it
    const ap = await (await request.post("/api/reserve/apply", { data: { cid: ch.id } })).json();
    expect(ap.applied).toEqual([{ hop: 0, unit: null }]);
    expect(ap.skipped.map((x: { hop: number }) => x.hop)).toEqual([1]);
    const rm = await (await request.delete("/api/reserve/apply", { data: { cid: ch.id, hop: 0 } })).json();
    expect(rm.applied).toEqual([{ hop: 0, unit: null }]);
    expect((await request.post("/api/reserve/apply", { data: { cid: rid } })).status()).toBe(409);
    expect((await request.post("/api/reserve/apply", { data: { cid: ch.id, hop: 9 } })).status()).toBe(404);
    // remove by the hop endpoint
    expect((await request.delete(`/api/chains/${ch.id}/hops/1/parallel/${encodeURIComponent(RSV)}`)).status()).toBe(200);
    // default_all: the levels without their own list take "@reserve" (pool: true), nothing stored
    expect((await request.put("/api/reserve", { data: { nodes: [v[2].id] } })).status()).toBe(422);
    g = await (await request.put("/api/reserve", { data: { default_all: true } })).json();
    expect(g.default_all).toBe(true);
    const c = (await state(request)).chains.find((x) => x.id === ch.id)!;
    expect(c.hops.map((h) => h.parallel.map((p) => [p.sid, p.pool]))).toEqual([[[RSV, true]], [[RSV, true]]]);
    const rc = (await state(request)).chains.find((x) => x.id === rid)!;
    expect(rc.hops.flatMap((h) => h.parallel.map((p) => p.sid))).not.toContain(RSV);
    await request.put("/api/reserve", { data: { default_all: false } });
  } finally {
    await request.put("/api/reserve", { data: { default_all: false } });
    await request.delete(`/api/chains/${ch.id}`);
  }
});

test("the mock: @reserve answers only while the reserve chain is up; off - inactive", async ({ request }) => {
  let s = await state(request);
  const rid = s.reserve_chain!;
  let rc = s.chains.find((c) => c.id === rid)!;
  const v = s.nodes.filter((n) => n.proto === "vless");
  test.skip(v.length < 3, "sandbox has fewer than 3 VLESS nodes");
  if (!rc.hops.length) {                       // the reserve chain needs a hop to run: one fitting VLESS node
    const ins: N[] = await (await request.get(`/api/chains/${rid}/candidates?index=0&mode=insert`)).json();
    const pick = ins.find((n) => n.proto === "vless" && !n.problem);
    test.skip(!pick, "no VLESS node fits as the reserve chain's hop");
    const r = await request.post(`/api/chains/${rid}/hops`, { data: { index: 0, kind: "proxy", ref: pick!.id } });
    expect(r.status(), await r.text()).toBe(200);
  }
  await request.post(`/api/chains/${rid}/start`);
  const ch = await (await request.post("/api/chains", {
    data: { name: "E2E резерв-цепочка mock", hops: [{ kind: "proxy", ref: v[0].id }, { kind: "proxy", ref: v[1].id }] },
  })).json();
  try {
    expect((await request.post(`/api/chains/${ch.id}/hops/1/parallel`, { data: { sid: RSV } })).status()).toBe(200);
    await request.post(`/api/chains/${ch.id}/start`);
    await expect(async () => {
      s = await state(request);
      rc = s.chains.find((c) => c.id === rid)!;
      expect(rc.state).toBe("up");
      const c = s.chains.find((x) => x.id === ch.id)!;
      expect(c.state).toBe("up");
      expect(c.hops[1].parallel[0].status).toBe("ok");
    }).toPass({ timeout: 15_000 });
    await request.post(`/api/chains/${rid}/stop`);
    await expect(async () => {
      const c = (await state(request)).chains.find((x) => x.id === ch.id)!;
      expect(c.hops[1].parallel[0].status).toBe("dead");
    }).toPass({ timeout: 10_000 });
    await request.put("/api/settings/parallel_nodes", { data: { enabled: false } });
    const off = (await state(request)).chains.find((x) => x.id === ch.id)!;
    expect(off.hops[1].parallel[0]).toMatchObject({ sid: RSV, status: "dead" });
    expect((off.hops[1] as H & { parallel_problem: string | null }).parallel_problem).toMatch(/выключен в настройках/);
  } finally {
    await request.put("/api/settings/parallel_nodes", { data: { enabled: true } });
    await request.delete(`/api/chains/${ch.id}`);
  }
});
