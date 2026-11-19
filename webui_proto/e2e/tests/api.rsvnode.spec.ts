import { expect, type Page, test } from "@playwright/test";
import { L, open, selectChain } from "./helpers";

// "Резервный узел" in parallel with a hop over the SANDBOX backend: "＋" under the hop -> picker (GET .../candidates?
// mode=parallel) -> POST /api/chains/{cid}/hops/{i}/parallel; stored per hop in the sandbox settings ("parallel": [sid])
// and drawn again after a page reload; "×" -> DELETE .../parallel/{sid}, gone after a reload too. The test makes its own
// chain from the sandbox nodes (never the user's chains) and deletes it.
test.describe.configure({ mode: "serial" });

test.beforeAll(async ({ request }) => {
  const meta = (await (await request.get("/api/state")).json()).meta ?? {};
  if (meta.sandbox !== true || (meta.mode && meta.mode !== "sandbox"))
    throw new Error(`backend is not in sandbox mode: ${JSON.stringify(meta)}`);
  // the sandbox copies the live settings: their "parallel_nodes" (the user's ⚙ switch) must not decide the tests
  await request.put("/api/settings/parallel_nodes", { data: { enabled: true } });
});

test.afterAll(async ({ request }) => {
  await request.put("/api/settings/parallel_nodes", { data: { enabled: true } });
});

type N = { id: string; name: string; proto: string; problem?: string | null };
// the member "@reserve" (the chain «Резервный узел», RESERVE_CHAIN_CONTRACT.md) heads every parallel picker list -
// these tests pick proxies; api.reservechain.spec.ts covers "@reserve" itself
const RSV = "@reserve";

// The sandbox copies the live settings: the default chain (the first ordinary one) may have a taller scheme (an
// On-Bridge "Главный ∥ мост" with "@reserve" in its stack); switching to the test chain shrinks the scheme, and the
// fitView of the switch can run on the old height (React Flow learns the new one later) - the "＋" under the hops then
// sit below the clipped scheme. Re-fit through the page's own window "resize" handler until every card is inside.
async function showChain(page: Page, cid: string) {
  await selectChain(page, cid);
  await expect(async () => {
    expect(await page.evaluate(() => {
      window.dispatchEvent(new Event("resize"));
      const g = document.querySelector('[data-testid="chain-graph"]')?.getBoundingClientRect();
      return !!g && [...document.querySelectorAll('[data-testid="chain-graph"] .react-flow__node')]
        .every((n) => { const b = n.getBoundingClientRect(); return b.top >= g.top - 1 && b.bottom <= g.bottom + 1; });
    })).toBe(true);
  }).toPass({ timeout: 5_000 });
}

test("reserve node in parallel: add from the scheme, persists after reload, × removes it (also after reload)", async ({ page, request }) => {
  const s = await (await request.get("/api/state")).json();
  expect(s.meta.max_parallel).toBe(3);
  const v: N[] = s.nodes.filter((n: N) => n.proto === "vless");
  test.skip(v.length < 4, "sandbox has fewer than 4 VLESS nodes");
  const ch = await (await request.post("/api/chains", {
    data: { name: "E2E резерв ∥", hops: [{ kind: "proxy", ref: v[0].id }, { kind: "proxy", ref: v[1].id }] },
  })).json();
  try {
    const cands: N[] = await (await request.get(`/api/chains/${ch.id}/candidates?index=1&mode=parallel`)).json();
    expect(cands.find((n) => n.id === v[1].id)?.problem).toBe("это сам узел звена");
    const pick = cands.find((n) => n.proto === "vless" && !n.problem && n.id !== v[0].id);
    test.skip(!pick, "no VLESS node fits as a reserve node");

    await open(page, "");
    await showChain(page, ch.id);
    const d = L(page).detail();
    await expect(d.getByTestId("btn-add-par")).toHaveCount(2);
    const [req] = await Promise.all([
      page.waitForRequest((q) => q.method() === "POST" && q.url().endsWith(`/api/chains/${ch.id}/hops/1/parallel`)),
      (async () => {
        await d.locator('[data-testid="btn-add-par"][data-hop="1"]').click();
        const dlg = page.getByTestId("dlg-picker");
        await dlg.getByRole("combobox").fill(pick!.name);
        await dlg.getByTestId("picker-node").filter({ hasText: pick!.name }).first().click();
      })(),
    ]);
    expect(req.postDataJSON()).toEqual({ sid: pick!.id });
    const rsv = d.locator(`[data-testid="rsv-node"][data-sid="${pick!.id}"]`);
    await expect(rsv).toBeVisible();
    await expect(rsv).toHaveAttribute("data-hop", "1");

    // stored per hop: the API and the page after a reload show it
    const st = await (await request.get("/api/state")).json();
    const hop = st.chains.find((c: { id: string }) => c.id === ch.id).hops[1];
    expect(hop.parallel.map((p: { sid: string }) => p.sid)).toEqual([pick!.id]);
    await page.reload();
    await showChain(page, ch.id);
    await expect(rsv).toBeVisible();
    await expect(d.getByTestId("chain-graph")).toHaveAttribute("data-rsv", "1");

    // × -> DELETE, gone (also after a reload)
    const [del] = await Promise.all([
      page.waitForRequest((q) => q.method() === "DELETE" && q.url().includes(`/api/chains/${ch.id}/hops/1/parallel/`)),
      rsv.getByTestId("rsv-remove").click(),
    ]);
    expect(decodeURIComponent(del.url())).toContain(`/parallel/${pick!.id}`);
    await expect(d.getByTestId("rsv-node")).toHaveCount(0);
    await page.reload();
    await showChain(page, ch.id);
    await expect(d.getByTestId("rsv-node")).toHaveCount(0);
    const st2 = await (await request.get("/api/state")).json();
    expect(st2.chains.find((c: { id: string }) => c.id === ch.id).hops[1].parallel).toEqual([]);
  } finally {
    await request.delete(`/api/chains/${ch.id}`);
  }
});

test("reserve node API: refusals (409 with the reason), PATCH list, 404 on a missing one", async ({ request }) => {
  const s = await (await request.get("/api/state")).json();
  const v: N[] = s.nodes.filter((n: N) => n.proto === "vless");
  test.skip(v.length < 4, "sandbox has fewer than 4 VLESS nodes");
  const ch = await (await request.post("/api/chains", {
    data: { name: "E2E резерв ∥ api", hops: [{ kind: "proxy", ref: v[0].id }, { kind: "proxy", ref: v[1].id }] },
  })).json();
  try {
    const own = await request.post(`/api/chains/${ch.id}/hops/1/parallel`, { data: { sid: v[1].id } });
    expect(own.status()).toBe(409);
    expect((await own.json()).detail).toBe("это сам узел звена");
    const cands: N[] = await (await request.get(`/api/chains/${ch.id}/candidates?index=1&mode=parallel`)).json();
    const ok = cands.filter((n) => !n.problem && n.id !== RSV).map((n) => n.id);
    test.skip(ok.length < 2, "fewer than 2 nodes fit as reserve nodes");
    const r = await request.patch(`/api/chains/${ch.id}/hops/1`, { data: { parallel: ok.slice(0, 2) } });
    expect(r.status()).toBe(200);
    expect((await r.json()).hops[1].parallel.map((p: { sid: string }) => p.sid)).toEqual(ok.slice(0, 2));
    expect((await request.delete(`/api/chains/${ch.id}/hops/1/parallel/no-such-node`)).status()).toBe(404);
  } finally {
    await request.delete(`/api/chains/${ch.id}`);
  }
});

test("Резервный узел switch over the sandbox: off - 409 + no ＋ + inactive cards (stored), on - back; a socket hop takes one", async ({ page, request }) => {
  const s = await (await request.get("/api/state")).json();
  const v: N[] = s.nodes.filter((n: N) => n.proto === "vless");
  test.skip(v.length < 4, "sandbox has fewer than 4 VLESS nodes");
  expect(s.parallel_nodes).toBe(true);
  expect((await request.put("/api/settings/parallel_nodes", { data: { enabled: "no" } })).status()).toBe(422);
  const ch = await (await request.post("/api/chains", {
    data: { name: "E2E резерв ∥ switch", hops: [{ kind: "proxy", ref: v[0].id }, { kind: "proxy", ref: v[1].id }, { kind: "proxy", ref: v[2].id }] },
  })).json();
  try {
    // a socket hop (second round): allowed
    await request.patch(`/api/chains/${ch.id}/hops/1`, { data: { socket: true } });
    const cands: N[] = await (await request.get(`/api/chains/${ch.id}/candidates?index=1&mode=parallel`)).json();
    const pick = cands.find((n) => n.proto === "vless" && !n.problem);
    test.skip(!pick, "no VLESS node fits as a reserve node");
    const r = await request.post(`/api/chains/${ch.id}/hops/1/parallel`, { data: { sid: pick!.id } });
    expect(r.status()).toBe(200);
    expect((await r.json()).hops[1].parallel_problem).toBeNull();

    expect((await (await request.put("/api/settings/parallel_nodes", { data: { enabled: false } })).json())).toEqual({ enabled: false });
    const off = (await (await request.get("/api/state")).json()).chains.find((c: { id: string }) => c.id === ch.id);
    expect(off.hops[1].parallel_problem).toMatch(/выключен в настройках/);
    expect(off.hops[1].parallel[0].active).toBe(false);
    const refused = await request.post(`/api/chains/${ch.id}/hops/2/parallel`, { data: { sid: v[3].id } });
    expect(refused.status()).toBe(409);
    await open(page, "");
    await selectChain(page, ch.id);
    const d = L(page).detail();
    await expect(d.getByTestId("switch-rsv-mode")).not.toBeChecked();
    await expect(d.getByTestId("btn-add-par")).toHaveCount(0);
    await expect(d.getByTestId("rsv-node")).toHaveAttribute("data-active", "0");
    // on from the chain header: the "＋" back, the add mode lit
    await d.getByTestId("switch-rsv-mode").click();
    await expect(d.getByTestId("switch-rsv-mode")).toBeChecked();
    await expect(d.locator('[data-testid="btn-add-par"][data-pick="1"]')).toHaveCount(3);
    await expect(d.getByTestId("rsv-node")).toHaveAttribute("data-active", "1");
    expect((await (await request.get("/api/settings/parallel_nodes")).json())).toEqual({ enabled: true });
  } finally {
    await request.put("/api/settings/parallel_nodes", { data: { enabled: true } });
    await request.delete(`/api/chains/${ch.id}`);
  }
});

test("reserve node per failover unit over the sandbox: ?unit=<sub> keeps ITS own list, the main unit's list apart", async ({ page, request }) => {
  const s = await (await request.get("/api/state")).json();
  const v: N[] = s.nodes.filter((n: N) => n.proto === "vless");
  test.skip(v.length < 4, "sandbox has fewer than 4 VLESS nodes");
  const ch = await (await request.post("/api/chains", {
    data: { name: "E2E резерв единиц", hops: [{ kind: "proxy", ref: v[0].id }, { kind: "proxy", ref: v[1].id }] },
  })).json();
  try {
    const sub = await request.post(`/api/chains/${ch.id}/subs`);
    test.skip(!sub.ok(), `no free bridge for a sub-chain in the sandbox: ${await sub.text()}`);
    const after = await sub.json();
    const u = after.units.find((x: { main: boolean }) => !x.main);
    const mainU = after.units.find((x: { main: boolean }) => x.main);
    expect(u.parallel).toEqual([]);
    expect(mainU.parallel).toEqual([]);
    const cands: N[] = await (await request.get(`/api/chains/${ch.id}/candidates?index=0&mode=parallel&unit=${u.id}`)).json();
    expect(cands.find((n) => n.id === mainU.ref)?.problem).toBe("уже мост основной единицы этой цепочки");
    expect(cands.find((n) => n.id === u.ref)?.problem).toBe("это сам узел звена");
    const pick = cands.find((n) => !n.problem && n.id !== v[1].id && n.id !== RSV);
    test.skip(!pick, "no node fits as a reserve of the sub-chain's bridge");
    const r = await request.post(`/api/chains/${ch.id}/hops/0/parallel?unit=${u.id}`, { data: { sid: pick!.id } });
    expect(r.status(), await r.text()).toBe(200);
    const view = await r.json();
    expect(view.unit).toBe(u.id);
    expect(view.hops[0].parallel.map((p: { sid: string }) => p.sid)).toEqual([pick!.id]);
    const st = await (await request.get("/api/state")).json();
    const c = st.chains.find((x: { id: string }) => x.id === ch.id);
    expect(c.hops[0].parallel).toEqual([]);                                       // the main unit: untouched
    const units = Object.fromEntries(c.units.map((x: { id: string }) => [x.id, x]));
    expect(units[u.id].parallel.map((p: { sid: string }) => p.sid)).toEqual([pick!.id]);
    expect(units[mainU.id].parallel).toEqual([]);
    // the UI: the unit's row shows the chip, the main row none (also after a reload)
    await open(page, "");
    await selectChain(page, ch.id);
    const row = (uid: string) => page.locator(`[data-testid="unit-rsv"][data-unit="${uid}"]`);
    await expect(row(u.id)).toHaveAttribute("data-n", "1");
    await expect(row(mainU.id)).toHaveAttribute("data-n", "0");
    await page.reload();
    await selectChain(page, ch.id);
    await expect(row(u.id).locator(`[data-testid="unit-rsv-chip"][data-sid="${pick!.id}"]`)).toBeVisible();
    // × of the unit's chip -> DELETE ...?unit=<uid>
    const [del] = await Promise.all([
      page.waitForRequest((q) => q.method() === "DELETE" && q.url().includes("/hops/0/parallel/") && q.url().includes(`unit=${u.id}`)),
      row(u.id).getByTestId("unit-rsv-remove").click(),
    ]);
    expect(decodeURIComponent(del.url())).toContain(`/parallel/${pick!.id}`);
    await expect(row(u.id)).toHaveAttribute("data-n", "0");
    expect((await request.delete(`/api/chains/${ch.id}/hops/0/parallel/${pick!.id}?unit=${u.id}`)).status()).toBe(404);
  } finally {
    await request.delete(`/api/chains/${ch.id}`);
  }
});

test("priority failover over the sandbox: Hop.par_carrier / ParallelNode.in_use / Chain.par_reserve agree (the hop first)", async ({ request }) => {
  const s = await (await request.get("/api/state")).json();
  const v: N[] = s.nodes.filter((n: N) => n.proto === "vless");
  test.skip(v.length < 4, "sandbox has fewer than 4 VLESS nodes");
  const ch = await (await request.post("/api/chains", {
    data: { name: "E2E резерв приоритет", hops: [{ kind: "proxy", ref: v[0].id }, { kind: "proxy", ref: v[1].id }] },
  })).json();
  try {
    const cands: N[] = await (await request.get(`/api/chains/${ch.id}/candidates?index=1&mode=parallel`)).json();
    const picks = cands.filter((n) => n.proto === "vless" && !n.problem && n.id !== v[0].id).slice(0, 2);
    test.skip(picks.length < 2, "not enough VLESS nodes fit as reserve nodes");
    for (const p of picks) expect((await request.post(`/api/chains/${ch.id}/hops/1/parallel`, { data: { sid: p.id } })).ok()).toBeTruthy();
    await request.post(`/api/chains/${ch.id}/start`);
    await expect(async () => {
      const st = await (await request.get("/api/state")).json();
      const c = st.chains.find((x: { id: string }) => x.id === ch.id);
      expect(c.state).toBe("up");
      const hop = c.hops[1];
      expect("par_reserve" in c).toBe(true);
      expect(hop.parallel.map((p: { sid: string }) => p.sid)).toEqual(picks.map((p) => p.id));
      const want = hop.status === "dead" ? 1 : 0;                       // the mock: every reserve alive
      expect(hop.par_carrier).toBe(want);
      expect(hop.parallel.map((p: { in_use: boolean }) => p.in_use)).toEqual([want === 1, false]);
      expect(c.par_reserve.map((r: { sid: string }) => r.sid)).toEqual(want ? [picks[0].id] : []);
    }).toPass({ timeout: 15_000 });
  } finally {
    await request.delete(`/api/chains/${ch.id}`);
  }
});
