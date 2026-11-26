import { expect, test, type APIRequestContext } from "@playwright/test";

// Dual Main Node ("Главный узел" + "Главный узел 2") and independent role selection
// (`tun_slot`: 1 | 2 for system TUN, `chains_slot`: 1 | 2 for chains) over the SANDBOX backend
// in the embedded Chains UI (/main#/mods/chains):
// - Toggle `systun-main2-switch` ON in ⚙ Settings -> "Главный узел 2" appears in chain list right under "Главный узел".
// - Switch `systun-tun-slot-2` and `systun-chains-slot-2` -> API reflects tun_slot: 2, chains_slot: 2,
//   and `via_main` on a chain with Through Главный TUN points to `chain2` (`port2`).
// - Select "Главный узел" (slot 1), click quick button `btn-main-set-tun` -> tun_slot switches back to 1.
// - Toggle `systun-main2-switch` OFF -> "Главный узел 2" hides and tun_slot / chains_slot reset to 1.
test.describe.configure({ mode: "serial" });

type SysTunState = {
  enabled: boolean;
  port: number;
  tun_name: string;
  chain: string | null;
  main2_enabled?: boolean;
  port2?: number;
  tun_slot?: 1 | 2;
  chains_slot?: 1 | 2;
  chain2?: string | null;
  tun_chain?: string | null;
  chains_chain?: string | null;
  direct_set?: { nodes: { sid: string }[] };
  direct_candidates?: { sid: string }[];
};

type ChainSummary = {
  id: string;
  name: string;
  system_tun?: boolean;
  main_slot?: 1 | 2 | null;
  reserve_node?: boolean;
  bridgeless?: boolean;
  through_main?: boolean;
  via_main?: { chain: string; name: string; port: number } | null;
  hops: { index: number; ref: string }[];
};

type AppStateSummary = {
  chains: ChainSummary[];
  system_tun?: SysTunState;
  meta?: { sandbox?: boolean; mode?: string };
};

const getState = async (r: APIRequestContext) => (await (await r.get("/api/state")).json()) as AppStateSummary;
const getSysTun = async (r: APIRequestContext) => (await (await r.get("/api/settings/system_tun")).json()) as SysTunState;

async function resetSandbox(request: APIRequestContext) {
  await request.post("/api/sandbox/reset");
  await request.post("/api/main/sandbox/reset");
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

test("Dual Main Node UI + role selectors in ⚙ Settings and Main Node card quick buttons", async ({ page, request }) => {
  test.setTimeout(60_000);
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));

  // Ensure direct set has at least one node and System TUN is enabled so Main 1 exists and via_main can activate
  let st0 = await getSysTun(request);
  if (!(st0.direct_set?.nodes?.length) && st0.direct_candidates?.length) {
    await request.post("/api/settings/system_tun/direct", { data: { sid: st0.direct_candidates[0].sid } });
  }
  if (!st0.enabled) {
    const enRes = await request.put("/api/settings/system_tun", { data: { enabled: true } });
    expect(enRes.status()).toBe(200);
  }
  await request.put("/api/settings/parallel_main_default", { data: { enabled: false } });

  await page.goto("/main#/mods/chains");
  await expect(page.getByTestId("mods-section-chains")).toBeVisible();

  // 1. Open ⚙ Settings and toggle Главный узел 2 ON
  await page.getByTestId("btn-settings").click();
  await expect(page.getByTestId("dlg-settings")).toBeVisible();
  const main2Switch = page.getByTestId("systun-main2-switch");
  await expect(main2Switch).toBeVisible();

  const onWait = page.waitForResponse(
    (r) => r.url().includes("/api/settings/system_tun") && r.request().method() === "PUT",
  );
  await main2Switch.click();
  expect((await onWait).status()).toBe(200);
  await expect(page.getByTestId("systun-main2-section")).toHaveAttribute("data-enabled", "1");
  await expect(page.getByTestId("systun-port2")).toBeVisible();

  // Verify "Главный узел 2" appears in chain list right under "Главный узел"
  const rows = page.getByTestId("chain-row");
  await expect(rows.nth(0)).toHaveAttribute("data-main-slot", "1");
  await expect(rows.nth(1)).toHaveAttribute("data-main-slot", "2");
  await expect(rows.nth(1)).toContainText("Главный узел 2");

  // 2. Switch systun-tun-slot-2 and systun-chains-slot-2
  const tun2Wait = page.waitForResponse(
    (r) => r.url().includes("/api/settings/system_tun") && r.request().method() === "PUT",
  );
  await page.getByTestId("systun-tun-slot-2").click();
  expect((await tun2Wait).status()).toBe(200);
  await expect(page.getByTestId("systun-tun-slot-2")).toHaveAttribute("data-active", "1");

  const ch2Wait = page.waitForResponse(
    (r) => r.url().includes("/api/settings/system_tun") && r.request().method() === "PUT",
  );
  await page.getByTestId("systun-chains-slot-2").click();
  expect((await ch2Wait).status()).toBe(200);
  await expect(page.getByTestId("systun-chains-slot-2")).toHaveAttribute("data-active", "1");

  const st2 = await getSysTun(request);
  expect(st2.main2_enabled).toBe(true);
  expect(st2.tun_slot).toBe(2);
  expect(st2.chains_slot).toBe(2);
  expect(st2.chain2).toBeTruthy();

  // Verify via_main on a chain with Through Главный TUN points to chain2 (port2)
  const appState = await getState(request);
  const target = appState.chains.find(
    (c) => !c.system_tun && !c.reserve_node && !c.bridgeless && c.hops.length >= 1,
  );
  if (target) {
    const tmRes = await request.patch(`/api/chains/${encodeURIComponent(target.id)}`, {
      data: { through_main: true },
    });
    expect(tmRes.status()).toBe(200);
    const updated = (await tmRes.json()) as ChainSummary;
    if (updated.via_main) {
      expect(updated.via_main.chain).toBe(st2.chain2);
      expect(updated.via_main.port).toBe(st2.port2);
    }
  }

  // Close ⚙ Settings
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("dlg-settings")).toHaveCount(0);

  // 3. Select "Главный узел" (slot 1) in chain list and click quick button btn-main-set-tun
  const main1Row = page.locator('[data-testid="chain-row"][data-main-slot="1"]').first();
  await main1Row.click();
  const btnSetTun = page.getByTestId("btn-main-set-tun");
  await expect(btnSetTun).toBeVisible();
  await expect(btnSetTun).toHaveAttribute("data-active", "0");

  const tun1Wait = page.waitForResponse(
    (r) => r.url().includes("/api/settings/system_tun") && r.request().method() === "PUT",
  );
  await btnSetTun.click();
  expect((await tun1Wait).status()).toBe(200);
  await expect(btnSetTun).toHaveAttribute("data-active", "1");

  const stAfterQuick = await getSysTun(request);
  expect(stAfterQuick.tun_slot).toBe(1);
  expect(stAfterQuick.chains_slot).toBe(2);

  // 4. Turn systun-main2-switch OFF -> verify "Главный узел 2" hides and tun_slot/chains_slot reset to 1
  await page.getByTestId("btn-settings").click();
  await expect(page.getByTestId("dlg-settings")).toBeVisible();
  const offWait = page.waitForResponse(
    (r) => r.url().includes("/api/settings/system_tun") && r.request().method() === "PUT",
  );
  await page.getByTestId("systun-main2-switch").click();
  expect((await offWait).status()).toBe(200);
  await expect(page.getByTestId("systun-main2-section")).toHaveAttribute("data-enabled", "0");

  await page.keyboard.press("Escape");
  await expect(page.locator('[data-testid="chain-row"][data-main-slot="2"]')).toHaveCount(0);

  const stOff = await getSysTun(request);
  expect(stOff.main2_enabled).toBe(false);
  expect(stOff.tun_slot).toBe(1);
  expect(stOff.chains_slot).toBe(1);

  expect(errs).toEqual([]);
});
