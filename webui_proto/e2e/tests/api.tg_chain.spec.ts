import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

// Marking a Chain as a Telegram Proxy via right-click in Chains GUI + read-only chain card in Overview -> TelegramProxy:
// - Right-click a hop card -> check "✈ Telegram Proxy (для цепочки)" -> badges appear on chain row & detail
// - Overview -> sys:telegram (TelegramProxy) shows read-only ov-chain-card-<cid> with ONLY "Открыть цепочку"
//   and ZERO node interaction controls (no toggle/groups/sid/chrome/view/rename/check/globe/order, no ov-ctx on right-click)
// - Clicking "Открыть цепочку" navigates back to Chains on that chain
// - Right-click chain-row -> uncheck "✈ Telegram Proxy" -> badges disappear & card disappears from Overview sys:telegram
test.describe.configure({ mode: "serial" });

type ChainSummary = {
  id: string;
  name: string;
  hops: { index: number }[];
  system_tun?: boolean;
  reserve_node?: boolean;
  telegram_proxy?: boolean;
};
type ChainsState = { chains: ChainSummary[] };

const getChainsState = async (r: APIRequestContext) => (await (await r.get("/api/state")).json()) as ChainsState;

async function resetAll(request: APIRequestContext) {
  await request.post("/api/sandbox/reset");
  await request.post("/api/main/sandbox/reset");
}

async function openTelegramTab(page: Page) {
  await page.goto("/main#/overview");
  await expect(page.getByTestId("ov-page")).toBeVisible();
  const tgTab = page.getByTestId("ov-tab-sys:telegram");
  if ((await tgTab.count()) > 0) {
    await tgTab.click();
  } else {
    await page.getByTestId("ov-add-tab").click();
    await expect(page.getByTestId("ov-picker")).toBeVisible();
    await page.getByTestId("ov-picker-row-sys:telegram").click();
    await page.getByTestId("ov-picker-open").click();
  }
  await expect(page.getByTestId("ov-tab-sys:telegram")).toHaveAttribute("data-active", "true");
  await expect(page.getByTestId("ov-page")).toHaveAttribute("data-mode", "group:sys:telegram");
}

test.beforeAll(async ({ request }) => {
  await resetAll(request);
});

test.afterAll(async ({ request }) => {
  await resetAll(request);
});

test("right-click hop marks chain as Telegram Proxy, shows read-only card in Overview sys:telegram, and unmarks via chain-row context menu", async ({ page, request }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));

  const s0 = await getChainsState(request);
  const target = s0.chains.find((c) => !c.system_tun && !c.reserve_node && c.hops.length > 0) ?? s0.chains.find((c) => c.hops.length > 0);
  expect(target).toBeTruthy();
  const cid = target!.id;
  const cname = target!.name;

  // 1. Open embedded Chains view inside main app
  await page.goto("/main#/mods/chains");
  await expect(page.getByTestId("mods-section-chains")).toBeVisible();
  const row = page.locator(`[data-testid="chain-row"][data-chain="${cid}"]`).first();
  await expect(row).toBeVisible();
  await row.click();
  await expect(page.getByTestId("chain-title")).toHaveText(cname);

  // Initially not marked
  await expect(row.getByTestId("chain-tg-badge")).toHaveCount(0);
  await expect(page.getByTestId("chain-detail-tg")).toHaveCount(0);

  // 2. Right-click a hop card on the chain graph -> mark as Telegram Proxy
  const hopCard = page.getByTestId("hop-card").first();
  await expect(hopCard).toBeVisible();
  await hopCard.click({ button: "right" });
  const hopTgItem = page.getByTestId("hop-ctx-telegram-proxy");
  await expect(hopTgItem).toBeVisible();
  await expect(hopTgItem).toHaveAttribute("aria-checked", "false");
  await hopTgItem.click();

  // Badges appear in chain list and chain detail subheader
  await expect(row.getByTestId("chain-tg-badge")).toBeVisible();
  await expect(page.getByTestId("chain-detail-tg")).toBeVisible();

  // Backend state persisted
  const s1 = await getChainsState(request);
  expect(s1.chains.find((c) => c.id === cid)?.telegram_proxy).toBe(true);

  // 3. Switch to Overview -> TelegramProxy service group tab
  await openTelegramTab(page);

  const chainCard = page.getByTestId(`ov-chain-card-${cid}`);
  await expect(chainCard).toBeVisible();
  await expect(chainCard).toHaveAttribute("data-is-chain", "1");
  await expect(chainCard).toHaveAttribute("data-chain", cid);
  await expect(chainCard).toContainText(cname);

  const openBtn = page.getByTestId(`ov-chain-open-${cid}`);
  await expect(openBtn).toBeVisible();
  await expect(openBtn).toContainText("Открыть цепочку");

  // Verify ZERO node interaction controls exist for the chain card
  const nodePrefix = `ov-card-chain:${cid}`;
  for (const suffix of ["-toggle", "-groups", "-sid", "-chrome", "-view", "-rename", "-check", "-globe", "-order"]) {
    await expect(page.getByTestId(`${nodePrefix}${suffix}`)).toHaveCount(0);
  }
  await expect(chainCard.locator('input[type="checkbox"]')).toHaveCount(0);

  // Right-click on the chain card MUST NOT open the node context menu (ov-ctx)
  await chainCard.click({ button: "right" });
  await expect(page.getByTestId("ov-ctx")).toHaveCount(0);

  // 4. Click "Открыть цепочку" -> navigates back to Chains on that chain
  await openBtn.click();
  await expect(page.getByTestId("mods-section-chains")).toBeVisible();
  await expect(page.getByTestId("chain-title")).toHaveText(cname);
  await expect(page.getByTestId("chain-detail-tg")).toBeVisible();
  await expect.poll(() => page.evaluate(() => location.hash)).toContain(`#/mods/chains/${encodeURIComponent(cid)}`);

  // 5. Right-click chain-row in left list -> uncheck Telegram Proxy
  const rowAgain = page.locator(`[data-testid="chain-row"][data-chain="${cid}"]`).first();
  await expect(rowAgain).toBeVisible();
  await rowAgain.click({ button: "right" });
  await expect(page.getByTestId("chain-row-ctx")).toBeVisible();
  const rowTgItem = page.getByTestId("chain-ctx-telegram-proxy");
  await expect(rowTgItem).toBeVisible();
  await expect(rowTgItem).toHaveAttribute("aria-checked", "true");
  await rowTgItem.click();

  // Badges disappear
  await expect(rowAgain.getByTestId("chain-tg-badge")).toHaveCount(0);
  await expect(page.getByTestId("chain-detail-tg")).toHaveCount(0);

  // Backend state cleared
  const s2 = await getChainsState(request);
  expect(s2.chains.find((c) => c.id === cid)?.telegram_proxy).toBeFalsy();

  // 6. Overview sys:telegram no longer shows the chain card
  await openTelegramTab(page);
  await expect(page.getByTestId(`ov-chain-card-${cid}`)).toHaveCount(0);

  expect(errs).toEqual([]);
});
