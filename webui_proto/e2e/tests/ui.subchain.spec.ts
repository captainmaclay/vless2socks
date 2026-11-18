import { expect, test, type Page } from "@playwright/test";
import { L, open, selectChain, watchConsole } from "./helpers";

// A failover sub-chain on the chain page (17.11.2026): a click on its row in "Единицы отказоустойчивости" shows ITS
// scheme (hop 1 - its own bridge, hops 2..N shared) and its hop 1 setup ("сабцепочка N · настройка", "← основная");
// "★ сделать основной" swaps it with the main unit (hop 1 settings go with the units, hops 2..N stay).

const row = (page: Page, uid: string) => page.locator(`[data-testid="unit-row"][data-unit="${uid}"]`);
const bridgeOf = async (page: Page, uid: string) =>
  ((await row(page, uid).getByText(/^мост: /).first().textContent()) ?? "").replace(/^мост: /, "").trim();
const fastSwitch = (page: Page) => L(page).hopPopover().getByTestId("hop-flag-fast");

async function hopFast(page: Page): Promise<string | null> {
  await L(page).hop(0).click();
  await expect(L(page).hopPopover()).toBeVisible();
  const v = await fastSwitch(page).getAttribute("data-state");
  await page.keyboard.press("Escape");
  await expect(L(page).hopPopover()).toBeHidden();
  return v;
}

test("sub-chain on the screen: its scheme and hop 1 setup, back to the main one (mock)", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await selectChain(page, "chain-1");
  await expect(page.getByTestId("units-panel")).toBeVisible();
  const mainBridge = await bridgeOf(page, "u-main");
  const sub1 = await bridgeOf(page, "u-1");
  const hop2 = (await L(page).t("hop-row").nth(1).locator("span[title]").first().getAttribute("title")) ?? "";
  await expect(L(page).hop(0)).toContainText(mainBridge);
  await expect(row(page, "u-main")).toHaveAttribute("data-shown", "1");
  await expect(page.getByTestId("unit-banner")).toHaveCount(0);

  // a click on the sub-chain row: its scheme, highlighted, the banner
  await row(page, "u-1").getByTestId("unit-open").click();
  await expect(page.getByTestId("unit-banner")).toBeVisible();
  await expect(page.getByTestId("unit-banner-title")).toHaveText("сабцепочка 1 · настройка");
  await expect(row(page, "u-1")).toHaveAttribute("data-shown", "1");
  await expect(row(page, "u-main")).toHaveAttribute("data-shown", "0");
  await expect(L(page).hop(0)).toContainText(sub1);
  await expect(L(page).hop(1)).toContainText(hop2);                       // hops 2..N shared
  await expect(L(page).t("hop-row").first()).toContainText(sub1);      // the hop table too
  // 🌐 of hop 1 checks the sub-chain's own hop-1 node (?unit=u-1: LV Riga 80.233.240.17), not the main one's
  const toast = page.locator("[data-sonner-toast]").filter({ hasText: "🌐" });
  await L(page).hop(0).getByTestId("hop-globe").click();
  await expect(toast).toContainText("80.233.240.17");
  await expect(toast).not.toContainText("5.188.33.20");

  // its hop 1 setup: ⚡ fast on the sub-chain's hop 1 only
  expect(await hopFast(page)).toBe("unchecked");
  await L(page).hop(0).click();
  await fastSwitch(page).click();
  await expect(fastSwitch(page)).toHaveAttribute("data-state", "checked");
  await page.keyboard.press("Escape");
  // its place does not move / go away
  await L(page).hop(0).click();
  await expect(L(page).hopPopover().getByTestId("btn-hop-delete")).toBeDisabled();
  await page.keyboard.press("Escape");

  // back to the main one: its own hop 1, untouched
  await page.getByTestId("unit-back").click();
  await expect(page.getByTestId("unit-banner")).toHaveCount(0);
  await expect(L(page).hop(0)).toContainText(mainBridge);
  expect(await hopFast(page)).toBe("unchecked");
  await L(page).hop(0).getByTestId("hop-globe").click();                // the main unit: its own hop-1 node
  await expect(toast).toContainText("5.188.33.20");
  // a click on the row itself (not on its buttons) opens it too; the setting is kept
  await row(page, "u-1").getByText(/^мост: /).click();
  await expect(page.getByTestId("unit-banner")).toBeVisible();
  expect(await hopFast(page)).toBe("checked");
  // "★ основная" - back
  await row(page, "u-main").getByTestId("unit-open").click();
  await expect(page.getByTestId("unit-banner")).toHaveCount(0);
  expect(errs).toEqual([]);
});

test("★ сделать основной swaps the sub-chain with the main unit (mock)", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await selectChain(page, "chain-1");
  const mainBridge = await bridgeOf(page, "u-main");
  const sub1 = await bridgeOf(page, "u-1");
  const hop2 = (await L(page).t("hop-row").nth(1).locator("span[title]").first().getAttribute("title")) ?? "";
  // a setting of the sub's hop 1 goes with it
  await row(page, "u-1").getByTestId("unit-open").click();
  await L(page).hop(0).click();
  await fastSwitch(page).click();
  await expect(fastSwitch(page)).toHaveAttribute("data-state", "checked");
  await page.keyboard.press("Escape");

  await expect(row(page, "u-1").getByTestId("btn-unit-promote")).toBeVisible();
  await expect(row(page, "u-main").getByTestId("btn-unit-promote")).toHaveCount(0);   // not on the main one
  await row(page, "u-1").getByTestId("btn-unit-promote").click();

  // u-1 is the main one now (first row, "★ основная"), the former main - sub-chain 1 at its place
  const rows = page.getByTestId("unit-row");
  await expect(rows.first()).toHaveAttribute("data-unit", "u-1");
  await expect(rows.first().getByTestId("unit-open")).toHaveText("★ основная");
  await expect(rows.nth(1)).toHaveAttribute("data-unit", "u-main");
  await expect(rows.nth(1).getByTestId("unit-open")).toHaveText("сабцепочка 1");
  await expect(page.getByTestId("unit-banner")).toHaveCount(0);
  await expect(L(page).hop(0)).toContainText(sub1);                     // the chain's hop 1 = the promoted one
  await expect(L(page).hop(1)).toContainText(hop2);
  expect(await hopFast(page)).toBe("checked");                          // its settings came along
  expect(await bridgeOf(page, "u-main")).toBe(mainBridge);

  // the former main one as a sub-chain: its scheme on the screen, promoted back from the banner
  await row(page, "u-main").getByTestId("unit-open").click();
  await expect(page.getByTestId("unit-banner-title")).toHaveText("сабцепочка 1 · настройка");
  await expect(L(page).hop(0)).toContainText(mainBridge);
  expect(await hopFast(page)).toBe("unchecked");
  await page.getByTestId("unit-banner-promote").click();
  await expect(rows.first()).toHaveAttribute("data-unit", "u-main");
  await expect(L(page).hop(0)).toContainText(mainBridge);
  expect(errs).toEqual([]);
});

test("a service On-Bridge chain gets a sub-chain too: the button is there and adds a unit (mock)", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await selectChain(page, "chain-4");                  // "On-Bridge: PL Warsaw · WG", service: true
  const add = page.getByTestId("btn-sub-add");
  await expect(add).toBeVisible();
  await expect(add).toBeEnabled();
  await expect(page.getByTestId("switch-standard")).toBeVisible();
  await add.click();
  await expect(page.getByTestId("units-panel")).toBeVisible();
  await expect(page.locator('[data-testid="unit-row"]')).toHaveCount(2);
  // the ⋯ menu item is on as well
  await page.getByTestId("btn-chain-menu").click();
  await expect(page.getByTestId("menu-sub-add")).not.toHaveAttribute("data-disabled", /.*/);
  await expect(page.getByTestId("menu-sub-add")).not.toContainText("нельзя");
  await page.keyboard.press("Escape");
  expect(errs).toEqual([]);
});

test("no limits: a one-hop chain (the main node) gets sub-chains, more than the standard count (mock)", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await selectChain(page, "chain-0");                  // "Главный узел": ONE hop
  await expect(L(page).t("hop-row")).toHaveCount(1);
  const add = page.getByTestId("btn-sub-add");
  for (let k = 1; k <= 3; k++) {                       // the standard failover adds 2: a 3rd goes in as well
    await expect(add).toBeEnabled();
    await add.click();
    await expect(page.locator('[data-testid="unit-row"]')).toHaveCount(k + 1);
  }
  await expect(add).toBeEnabled();
  await page.getByTestId("btn-chain-menu").click();
  await expect(page.getByTestId("menu-sub-add")).not.toHaveAttribute("data-disabled", /.*/);
  await expect(page.getByTestId("menu-sub-add")).not.toContainText("нельзя");
  await page.keyboard.press("Escape");
  expect(errs).toEqual([]);
});
