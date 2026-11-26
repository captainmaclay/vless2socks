import { expect, test, type APIRequestContext } from "@playwright/test";

// Parallel reserve with Favorites Sets + inline `+` intermediate hop insertion over the SANDBOX backend:
// a) On a service On-Bridge chain (bridgeless @main -> exit): click `+` under hop 0 -> picker-kind-sets ->
//    select favorites set -> btn-picker-sets-ok -> parallel reserve card appears with `rsv-sets` badge ->
//    deleting it works cleanly.
// b) Click `btn-insert-between[data-index="1"]` between hop 0 and exit -> picker-kind-sets ->
//    select favorites set -> btn-picker-sets-ok -> chain now has 3 hops (hop 0 -> intermediate hop 1 with ⭐ sets ->
//    exit hop 2), then deleting intermediate hop 1 via hop-panel returns chain to 2 hops.
test.describe.configure({ mode: "serial" });

type ParallelSummary = {
  sid: string;
  label?: string;
  sets?: string[];
  set_names?: string[];
};

type HopSummary = {
  index: number;
  ref: string;
  label?: string;
  node_hop?: boolean;
  carrier?: string | null;
  sets?: string[];
  parallel?: ParallelSummary[];
};

type ChainSummary = {
  id: string;
  name: string;
  service?: boolean;
  system_tun?: boolean;
  reserve_node?: boolean;
  bridgeless?: boolean;
  hops: HopSummary[];
};

type CandSummary = {
  id?: string;
  sid?: string;
  name: string;
  proto: string;
  reserve?: boolean;
  problem?: string | null;
};

type SetSummary = {
  id: string;
  name: string;
  type: string;
  size: number;
  builtin?: boolean;
  proxies?: string[];
};

type ChainsState = {
  chains: ChainSummary[];
  sets: SetSummary[];
  meta?: { sandbox?: boolean; mode?: string };
};

const getState = async (r: APIRequestContext) => (await (await r.get("/api/state")).json()) as ChainsState;

async function resetSandbox(request: APIRequestContext) {
  await request.post("/api/sandbox/reset");
  await request.post("/api/main/sandbox/reset");
}

function findServiceOnBridge(st: ChainsState): ChainSummary | undefined {
  return st.chains.find((c) => c.service && !c.system_tun && !c.reserve_node && c.hops.length >= 2);
}

test.beforeAll(async ({ request }) => {
  test.setTimeout(60_000);
  const s0 = await getState(request);
  if (s0.meta?.sandbox !== true || (s0.meta?.mode && s0.meta.mode !== "sandbox")) {
    throw new Error(`backend is not in sandbox mode: ${JSON.stringify(s0.meta)}`);
  }
  await resetSandbox(request);
});

test.afterAll(async ({ request }) => {
  await resetSandbox(request);
});

test("UI: parallel reserve from Favorites Sets (rsv-sets) and inline `+` mid-hop insert/delete on service On-Bridge chain", async ({ page, request }) => {
  test.setTimeout(60_000);
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));

  const s0 = await getState(request);
  const svc = findServiceOnBridge(s0);
  test.skip(!svc, "no service On-Bridge chain in the sandbox");
  const cid = svc!.id;
  const cname = svc!.name;

  // Prepare clean sandbox state: parallel_nodes ON, parallel_main_default OFF, Through Главный TUN ON, bridgeless @main -> exit
  await request.put("/api/settings/parallel_nodes", { data: { enabled: true } });
  await request.put("/api/settings/parallel_main_default", { data: { enabled: false } });
  const tmRes = await request.patch(`/api/chains/${encodeURIComponent(cid)}`, { data: { through_main: true } });
  expect(tmRes.status()).toBe(200);

  // Switch service On-Bridge chain to bridgeless (@main -> exit) if not already
  const cur0 = (await getState(request)).chains.find((c) => c.id === cid)!;
  if (!cur0.bridgeless) {
    const rmBr = await request.delete(`/api/chains/${encodeURIComponent(cid)}/hops/0`);
    expect(rmBr.status(), await rmBr.text()).toBe(200);
  }
  // Clear any existing parallel reserves on hop 0 so we test cleanly
  const cur1 = (await getState(request)).chains.find((c) => c.id === cid)!;
  for (const p of cur1.hops[0]?.parallel ?? []) {
    await request.delete(`/api/chains/${encodeURIComponent(cid)}/hops/0/parallel/${encodeURIComponent(p.sid)}`);
  }

  // Pick VLESS candidates valid for both hop 0 parallel reserve and index 1 intermediate hop insertion
  const parCands = (await (await request.get(`/api/chains/${encodeURIComponent(cid)}/candidates?index=0&mode=parallel`)).json()) as CandSummary[];
  const insCands = (await (await request.get(`/api/chains/${encodeURIComponent(cid)}/candidates?index=1&mode=insert`)).json()) as CandSummary[];
  const insOkIds = new Set(insCands.filter((n) => !n.problem && n.proto === "vless").map((n) => n.id ?? n.sid ?? ""));
  const commonVless = parCands
    .filter((n) => !n.problem && !n.reserve && n.proto === "vless" && insOkIds.has(n.id ?? n.sid ?? ""))
    .map((n) => n.id ?? n.sid ?? "")
    .filter(Boolean);
  test.skip(commonVless.length < 1, "no VLESS candidate fits both parallel hop 0 and mid-hop insert in sandbox");

  // Create a dedicated favorites set in sandbox so we have a deterministic set name & valid proxies
  const setName = "E2E Параллель и Мост";
  const createSetRes = await request.post("/api/sets", {
    data: { name: setName, types: ["vless"], proxies: commonVless.slice(0, 3) },
  });
  expect(createSetRes.status(), await createSetRes.text()).toBe(200);
  const createdSet = (await createSetRes.json()) as SetSummary;

  // Open embedded Chains view inside main app and select the service On-Bridge chain
  await page.goto("/main#/mods/chains");
  await expect(page.getByTestId("mods-section-chains")).toBeVisible();
  const row = page.locator(`[data-testid="chain-row"][data-chain="${cid}"]`).first();
  await expect(row).toBeVisible();
  await row.click();
  await expect(page.getByTestId("chain-title")).toHaveText(cname);
  await expect(page.locator('[data-testid="hop-card"]')).toHaveCount(2);
  await expect(page.locator('[data-testid="hop-card"][data-hop="0"]')).toHaveAttribute("data-carrier", "@main");

  // ── (a) Parallel reserve from Favorites Sets under hop 0 ──
  const addPar0 = page.locator('[data-testid="btn-add-par"][data-hop="0"]').first();
  await expect(addPar0).toBeVisible();
  await expect(addPar0).toBeEnabled();
  await addPar0.click();

  const dlg = page.getByTestId("dlg-picker");
  await expect(dlg).toBeVisible();
  await expect(dlg.getByTestId("picker-kind-sets")).toBeVisible();
  await dlg.getByTestId("picker-kind-sets").click();

  const setLabel = dlg.locator("label").filter({ hasText: setName }).first();
  await expect(setLabel).toBeVisible();
  await setLabel.getByTestId("picker-set").check();

  const addParWait = page.waitForResponse(
    (r) => r.url().includes(`/api/chains/${encodeURIComponent(cid)}/hops/0/parallel`) && r.request().method() === "POST",
  );
  await dlg.getByTestId("btn-picker-sets-ok").click();
  const addParRes = await addParWait;
  expect(addParRes.status()).toBe(200);
  await expect(dlg).toBeHidden();

  // Parallel reserve card appears under hop 0 with `rsv-sets` badge
  const rsvCard = page.locator('[data-testid="rsv-node"][data-hop="0"]').first();
  await expect(rsvCard).toBeVisible();
  const rsvSetsBadge = rsvCard.getByTestId("rsv-sets");
  await expect(rsvSetsBadge).toBeVisible();
  await expect(rsvSetsBadge).toContainText(setName);

  // Verify API state stores sets & set_names on the parallel reserve
  const stAfterPar = await getState(request);
  const parChain = stAfterPar.chains.find((c) => c.id === cid)!;
  expect(parChain.hops[0].parallel?.length).toBeGreaterThanOrEqual(1);
  const addedPar = parChain.hops[0].parallel!.find((p) => (p.sets ?? []).includes(createdSet.id));
  expect(addedPar).toBeTruthy();
  expect(addedPar?.set_names).toContain(setName);

  // Delete parallel reserve via `rsv-remove`
  const delParWait = page.waitForResponse(
    (r) => r.url().includes(`/api/chains/${encodeURIComponent(cid)}/hops/0/parallel/`) && r.request().method() === "DELETE",
  );
  await rsvCard.getByTestId("rsv-remove").click();
  const delParRes = await delParWait;
  expect(delParRes.status()).toBe(200);
  await expect(page.locator('[data-testid="rsv-node"][data-hop="0"]')).toHaveCount(0);

  // ── (b) Inline `+` insert between hop 0 (@main) and exit node using Favorites Sets ──
  const betweenBtn = page.locator('[data-testid="btn-insert-between"][data-index="1"]').first();
  await expect(betweenBtn).toBeVisible();
  await betweenBtn.click();

  await expect(dlg).toBeVisible();
  await dlg.getByTestId("picker-kind-sets").click();
  const setLabel2 = dlg.locator("label").filter({ hasText: setName }).first();
  await expect(setLabel2).toBeVisible();
  await setLabel2.getByTestId("picker-set").check();

  const insWait = page.waitForResponse(
    (r) => r.url().endsWith(`/api/chains/${encodeURIComponent(cid)}/hops`) && r.request().method() === "POST",
  );
  const bindWait = page.waitForResponse(
    (r) => r.url().includes(`/api/chains/${encodeURIComponent(cid)}/hops/1/sets`) && r.request().method() === "POST",
  );
  await dlg.getByTestId("btn-picker-sets-ok").click();
  expect((await insWait).status()).toBe(200);
  expect((await bindWait).status()).toBe(200);
  await expect(dlg).toBeHidden();

  // Chain now has 3 hops: hop 0 (@main) -> intermediate hop 1 (with ⭐ sets) -> exit hop 2
  await expect(page.locator('[data-testid="hop-card"]')).toHaveCount(3);
  const hop1 = page.locator('[data-testid="hop-card"][data-hop="1"]').first();
  await expect(hop1).toBeVisible();
  await expect(hop1).toContainText("⭐ наборы");

  const stAfterIns = await getState(request);
  const insChain = stAfterIns.chains.find((c) => c.id === cid)!;
  expect(insChain.hops.length).toBe(3);
  expect(insChain.hops[1].sets).toContain(createdSet.id);
  expect(insChain.hops[2].node_hop).toBe(true);

  // Delete intermediate hop 1 via hop-panel -> chain returns to 2 hops
  await hop1.click();
  const hopPanel = page.getByTestId("hop-panel");
  await expect(hopPanel).toBeVisible();
  const delHopBtn = hopPanel.getByTestId("btn-hop-delete");
  await expect(delHopBtn).toBeEnabled();
  await delHopBtn.click();

  const confirmDlg = page.getByTestId("dlg-confirm-hop-delete");
  await expect(confirmDlg).toBeVisible();
  const delHopWait = page.waitForResponse(
    (r) => r.url().endsWith(`/api/chains/${encodeURIComponent(cid)}/hops/1`) && r.request().method() === "DELETE",
  );
  await confirmDlg.getByTestId("btn-confirm-ok").click();
  expect((await delHopWait).status()).toBe(200);

  await expect(page.locator('[data-testid="hop-card"]')).toHaveCount(2);
  const stAfterDel = await getState(request);
  const delChain = stAfterDel.chains.find((c) => c.id === cid)!;
  expect(delChain.hops.length).toBe(2);
  expect(delChain.hops[1].node_hop).toBe(true);

  expect(errs).toEqual([]);
});
