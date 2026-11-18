import { expect, test } from "@playwright/test";
import { clickDelete, L, noHorizontalScroll, open, pingTexts, watchConsole } from "./helpers";

// Mock mode (?mock=1): in-memory state per page, so tests are independent and fully parallel.

test("chain list renders", async ({ page }) => {
  await open(page);
  expect(await L(page).rows().count()).toBeGreaterThanOrEqual(2);
  await expect(L(page).list()).toContainText("Рабочая NL");
});

test("select chain updates detail", async ({ page }) => {
  await open(page);
  // the first ordinary chain (the main node and «Резервный узел» carry a plaque over the name)
  const second = page.locator('[data-testid="chain-row"]:not([data-systun]):not([data-reserve])').nth(1);
  const name = (await second.innerText()).split("\n")[0].trim();
  await second.click();
  await expect(L(page).detailName()).toHaveText(name);
});

test("graph shows hops", async ({ page }) => {
  await open(page);
  await L(page).rows().filter({ hasText: "Стрим DE" }).first().click();
  await expect(L(page).graph()).toBeVisible();
  await expect(L(page).hops()).toHaveCount(4);
  await expect(L(page).hops().first()).toContainText("bridge1");
  await expect(L(page).hops().last()).toContainText("выход");
});

test("hop popover toggles", async ({ page }) => {
  await open(page);
  const hop = L(page).hops().first();
  await hop.click();
  await expect(L(page).hopPopover()).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(L(page).hopPopover()).toBeHidden();
  await hop.click();
  await expect(L(page).hopPopover()).toBeVisible();
  await hop.click();
  await expect(L(page).hopPopover()).toBeHidden();
});

test("picker dialog search filters", async ({ page }) => {
  await open(page);
  await L(page).newChain().click();
  await expect(L(page).picker()).toBeVisible();
  const items = L(page).pickerItems();
  expect(await items.count()).toBeGreaterThan(3);
  await L(page).pickerSearch().fill("Tokyo");
  await expect(items).toHaveCount(1);
  await expect(items.first()).toContainText("Tokyo");
  await L(page).pickerSearch().fill("zzzz-no-such");
  await expect(items).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(L(page).picker()).toBeHidden();
});

test("rename chain", async ({ page }) => {
  await open(page);
  await L(page).detailName().dblclick();
  await expect(L(page).renameDialog()).toBeVisible();
  await L(page).renameInput().fill("E2E переименована");
  await L(page).renameSave().click();
  await expect(L(page).detailName()).toHaveText("E2E переименована");
  await expect(L(page).list()).toContainText("E2E переименована");
});

test("clone chain", async ({ page }) => {
  await open(page);
  const n = await L(page).rows().count();
  await L(page).clone().click();
  await expect(L(page).rows()).toHaveCount(n + 1);
});

test("delete confirm: cancel keeps, ok removes", async ({ page }) => {
  await open(page);
  const n = await L(page).rows().count();
  const name = (await L(page).detailName().innerText()).trim();
  await clickDelete(page);
  await expect(L(page).confirm("dlg-confirm-chain-delete")).toBeVisible();
  await expect(L(page).confirm()).toContainText(name);
  await L(page).confirmCancel().click();
  await expect(L(page).confirm()).toBeHidden();
  await expect(L(page).rows()).toHaveCount(n);
  await clickDelete(page);
  await L(page).confirmOk().click();
  await expect(L(page).rows()).toHaveCount(n - 1);
  await expect(L(page).list()).not.toContainText(name);
});

test("theme toggle", async ({ page }) => {
  await open(page);
  const html = page.locator("html");
  const wasDark = await html.evaluate((e) => e.classList.contains("dark"));
  const bg0 = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  await L(page).theme().click();
  await expect.poll(() => html.evaluate((e) => e.classList.contains("dark"))).toBe(!wasDark);
  await expect.poll(() => page.evaluate(() => getComputedStyle(document.body).backgroundColor)).not.toBe(bg0);
  await L(page).theme().click();
  await expect.poll(() => html.evaluate((e) => e.classList.contains("dark"))).toBe(wasDark);
});

for (const [w, h] of [[1400, 900], [390, 844]] as const) {
  test(`no horizontal scroll at ${w}`, async ({ page }) => {
    await page.setViewportSize({ width: w, height: h });
    await open(page);
    await noHorizontalScroll(page);
  });
}

test("no console errors", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await L(page).rows().nth(1).click();
  await L(page).hops().first().click();
  await page.keyboard.press("Escape");
  await L(page).newChain().click();
  await page.keyboard.press("Escape");
  await page.waitForTimeout(500);
  expect(errs).toEqual([]);
});

test("live status updates change ping text (mock ticker)", async ({ page }) => {
  test.setTimeout(45_000);
  await open(page);
  await L(page).rows().filter({ hasText: "Рабочая NL" }).first().click();
  const t0 = await pingTexts(page);
  await expect.poll(() => pingTexts(page), { timeout: 35_000, intervals: [500] }).not.toBe(t0);
});
