import { expect, test, type APIRequestContext } from "@playwright/test";

// Bridgeless On-Bridge chains over the SANDBOX backend:
// - On a service On-Bridge chain in /main#/mods/chains with Through Главный TUN ON and @reserve on hop 0:
//   right-click hop-card[data-hop="0"] -> hop-ctx-remove-bridge -> chain-detail-bridgeless appears,
//   hop-card[data-hop="0"] gets data-carrier="@main", via-main is NOT duplicated before hop 0,
//   and @reserve stays under hop 0.
// - Left-click hop-card[data-hop="0"] -> bridge-restore -> chain-detail-bridgeless disappears
//   and normal bridge proxy returns.
// - API refuses (409) DELETE /api/chains/{cid}/hops/0 when tun_bypass: true and no reserves on hop 0.
test.describe.configure({ mode: "serial" });

type HopSummary = {
  index: number;
  ref: string;
  label?: string;
  carrier?: string | null;
  parallel?: { sid: string }[];
};

type ChainSummary = {
  id: string;
  name: string;
  service?: boolean;
  system_tun?: boolean;
  reserve_node?: boolean;
  bridgeless?: boolean;
  tun_bypass?: boolean;
  parallel_main?: boolean;
  via_main?: unknown;
  hops: HopSummary[];
};

type ChainsState = {
  chains: ChainSummary[];
  meta?: { sandbox?: boolean; mode?: string };
};

const getState = async (r: APIRequestContext) => (await (await r.get("/api/state")).json()) as ChainsState;

async function resetSandbox(request: APIRequestContext) {
  await request.post("/api/sandbox/reset");
  await request.post("/api/main/sandbox/reset");
}

function findServiceOnBridge(st: ChainsState): ChainSummary | undefined {
  return st.chains.find((c) => c.service && !c.system_tun && !c.reserve_node && !c.bridgeless && c.hops.length >= 2);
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

test("UI: remove On-Bridge bridge1 via context menu (onto @main keeping @reserve) and restore via BridgePanel", async ({ page, request }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));

  const s0 = await getState(request);
  const svc = findServiceOnBridge(s0);
  test.skip(!svc, "no service On-Bridge chain in the sandbox");
  const cid = svc!.id;
  const cname = svc!.name;

  // Ensure parallel_nodes is ON, parallel_main_default is OFF, Through Главный TUN is ON, and @reserve is on hop 0
  await request.put("/api/settings/parallel_nodes", { data: { enabled: true } });
  await request.put("/api/settings/parallel_main_default", { data: { enabled: false } });
  const tmRes = await request.patch(`/api/chains/${encodeURIComponent(cid)}`, { data: { through_main: true } });
  expect(tmRes.status()).toBe(200);

  const cur = (await getState(request)).chains.find((c) => c.id === cid);
  const hasReserve = (cur?.hops[0]?.parallel ?? []).some((p) => p.sid === "@reserve");
  if (!hasReserve) {
    const addRsv = await request.post(`/api/chains/${encodeURIComponent(cid)}/hops/0/parallel`, { data: { sid: "@reserve" } });
    expect(addRsv.status()).toBe(200);
  }

  // Open embedded Chains view inside main app and select the service On-Bridge chain
  await page.goto("/main#/mods/chains");
  await expect(page.getByTestId("mods-section-chains")).toBeVisible();
  const row = page.locator(`[data-testid="chain-row"][data-chain="${cid}"]`).first();
  await expect(row).toBeVisible();
  await row.click();
  await expect(page.getByTestId("chain-title")).toHaveText(cname);
  await expect(page.getByTestId("chain-detail-bridgeless")).toHaveCount(0);

  // Right-click hop-card[data-hop="0"] -> click hop-ctx-remove-bridge
  const hop0 = page.locator('[data-testid="hop-card"][data-hop="0"]').first();
  await expect(hop0).toBeVisible();
  await hop0.click({ button: "right" });
  const removeItem = page.getByTestId("hop-ctx-remove-bridge");
  await expect(removeItem).toBeVisible();

  const delWait = page.waitForResponse(
    (r) => r.url().includes(`/api/chains/${encodeURIComponent(cid)}/hops/0`) && r.request().method() === "DELETE",
  );
  await removeItem.click();
  const delRes = await delWait;
  expect(delRes.status()).toBe(200);

  // Verify bridgeless badge, data-carrier="@main", no duplicate via-main, and @reserve remains under hop 0
  await expect(page.getByTestId("chain-detail-bridgeless")).toBeVisible();
  await expect(hop0).toHaveAttribute("data-carrier", "@main");
  await expect(page.getByTestId("via-main")).toHaveCount(0);
  await expect(page.locator('[data-testid="rsv-node"][data-hop="0"][data-sid="@reserve"]')).toBeVisible();

  // Left-click hop-card[data-hop="0"] -> click bridge-restore
  await hop0.click();
  await expect(page.getByTestId("bridge-panel")).toBeVisible();
  const restoreBtn = page.getByTestId("bridge-restore");
  await expect(restoreBtn).toBeVisible();

  const restoreWait = page.waitForResponse(
    (r) => r.url().includes(`/api/chains/${encodeURIComponent(cid)}/bridge/restore`) && r.request().method() === "POST",
  );
  await restoreBtn.click();
  const restoreRes = await restoreWait;
  expect(restoreRes.status()).toBe(200);

  // Verify bridgeless badge disappears and normal bridge proxy returns
  await expect(page.getByTestId("chain-detail-bridgeless")).toHaveCount(0);
  await expect(hop0).not.toHaveAttribute("data-carrier", /.+/);

  const sAfter = await getState(request);
  const restoredChain = sAfter.chains.find((c) => c.id === cid);
  expect(restoredChain?.bridgeless).toBeFalsy();
  expect(restoredChain?.hops[0]?.ref).not.toBe("@main");

  expect(errs).toEqual([]);
});

test("API: refuses DELETE /hops/0 with 409 when tun_bypass is true and hop 0 has no reserves", async ({ request }) => {
  const s0 = await getState(request);
  const svc = findServiceOnBridge(s0);
  test.skip(!svc, "no service On-Bridge chain in the sandbox");
  const cid = svc!.id;

  // Ensure normal bridge first if bridgeless
  if (svc!.bridgeless) {
    await request.post(`/api/chains/${encodeURIComponent(cid)}/bridge/restore`, { data: {} });
  }

  // Remove any reserves from hop 0 and disable parallel_main + enable tun_bypass
  const cur = (await getState(request)).chains.find((c) => c.id === cid);
  for (const p of cur?.hops[0]?.parallel ?? []) {
    await request.delete(`/api/chains/${encodeURIComponent(cid)}/hops/0/parallel/${encodeURIComponent(p.sid)}`);
  }
  await request.put("/api/settings/parallel_main_default", { data: { enabled: false } });
  const pmOff = await request.patch(`/api/chains/${encodeURIComponent(cid)}`, { data: { parallel_main: false } });
  expect(pmOff.status()).toBe(200);
  const tbOn = await request.patch(`/api/chains/${encodeURIComponent(cid)}`, { data: { tun_bypass: true } });
  expect(tbOn.status()).toBe(200);

  // Removing bridge1 without Main TUN and without reserves must fail with 409
  const del = await request.delete(`/api/chains/${encodeURIComponent(cid)}/hops/0`);
  expect(del.status()).toBe(409);
});
