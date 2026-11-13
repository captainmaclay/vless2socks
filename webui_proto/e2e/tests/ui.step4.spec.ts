import { expect, test } from "@playwright/test";
import { L, open, selectChain, TID, watchConsole } from "./helpers";

// Step-4 features, mock mode (?mock=1). Mock data: see frontend/TESTIDS.md.

test("sets CRUD: create, edit, delete with confirm", async ({ page }) => {
  await open(page);
  const t = L(page).t;
  await t(TID.sets).click();
  await expect(t(TID.setsDlg)).toBeVisible();
  const n0 = await t(TID.setRow).count();
  expect(n0).toBeGreaterThan(0);
  // create
  await t(TID.setNew).click();
  await expect(t(TID.setEditDlg)).toBeVisible();
  await t(TID.setName).fill("E2E набор");
  await t("set-type-wireguard").click();
  await t(TID.setSave).click();
  await expect(t(TID.setEditDlg)).toBeHidden();
  await expect(t(TID.setsDlg)).toBeVisible();
  await expect(t(TID.setRow)).toHaveCount(n0 + 1);
  const row = t(TID.setRow).filter({ hasText: "E2E набор" });
  await expect(row).toHaveCount(1);
  // edit
  await row.getByTestId(TID.setEditBtn).click();
  await expect(t(TID.setEditDlg)).toBeVisible();
  await expect(t(TID.setName)).toHaveValue("E2E набор");
  await t(TID.setName).fill("E2E набор 2");
  await t(TID.setSave).click();
  await expect(t(TID.setRow).filter({ hasText: "E2E набор 2" })).toHaveCount(1);
  // delete: cancel keeps, ok removes
  const row2 = t(TID.setRow).filter({ hasText: "E2E набор 2" });
  await row2.getByTestId(TID.setDelete).click();
  await expect(t("dlg-confirm-set-delete")).toBeVisible();
  await t(TID.confirmCancel).click();
  await expect(t("dlg-confirm-set-delete")).toBeHidden();
  await expect(t(TID.setRow)).toHaveCount(n0 + 1);
  await row2.getByTestId(TID.setDelete).click();
  await t(TID.confirmOk).click();
  await expect(t(TID.setRow)).toHaveCount(n0);
});

test("picker tabs: one proxy / sets", async ({ page }) => {
  await open(page);
  const t = L(page).t;
  await t(TID.newChain).click();
  await expect(t(TID.picker)).toBeVisible();
  await expect(t(TID.pickerKindProxy)).toBeVisible();
  await expect(t(TID.pickerKindSets)).toBeVisible();
  expect(await t(TID.pickerNode).count()).toBeGreaterThan(3);
  await t(TID.pickerKindSets).click();
  await expect(t(TID.pickerNode)).toHaveCount(0);
  expect(await t(TID.pickerSet).count()).toBeGreaterThan(0);
  await expect(t(TID.pickerSetsOk)).toBeDisabled();
  await t(TID.pickerSet).first().check();
  await expect(t(TID.pickerSetsOk)).toBeEnabled();
  await t(TID.pickerKindProxy).click();
  expect(await t(TID.pickerNode).count()).toBeGreaterThan(3);
  // pick a proxy -> new chain created and selected
  const n = await L(page).rows().count();
  await page.locator(`[data-testid="${TID.pickerNode}"]:not([data-disabled="true"])`).first().click();
  await expect(t(TID.picker)).toBeHidden();
  await expect(L(page).rows()).toHaveCount(n + 1);
});

test("sub-chain units panel: rows, remove with confirm", async ({ page }) => {
  await open(page);
  const t = L(page).t;
  await selectChain(page, "chain-1");
  await expect(t(TID.unitsPanel)).toBeVisible();
  await expect(t(TID.unitRow)).toHaveCount(3);
  const sub = page.locator(`[data-testid="${TID.unitRow}"][data-unit="u-1"]`);
  await sub.getByTestId(TID.unitRemove).click();
  await expect(t("dlg-confirm-sub-delete")).toBeVisible();
  await t(TID.confirmOk).click();
  await expect(t(TID.unitRow)).toHaveCount(2);
  await expect(sub).toHaveCount(0);
});

test("select mode: checkboxes, select bar, SystemProfile / standard", async ({ page }) => {
  await open(page);
  const t = L(page).t;
  await expect(t(TID.chainCheck)).toHaveCount(0);
  await t(TID.selectMode).click();
  await expect(t(TID.selectBar)).toBeVisible();
  const rows = await L(page).rows().count();
  await expect(t(TID.chainCheck)).toHaveCount(rows);
  await expect(t(TID.selectStd)).toBeDisabled();
  await L(page).row("chain-2").getByTestId(TID.chainCheck).check();
  await expect(t(TID.selectBar)).toContainText("Выбрано: 1");
  await expect(t(TID.selectStd)).toBeEnabled();
  await t(TID.selectSp).click(); // must not throw; selection may change
  await t(TID.selectMode).click();
  await expect(t(TID.selectBar)).toBeHidden();
  await expect(t(TID.chainCheck)).toHaveCount(0);
});

test("reserve confirm dialog lists nodes, ok turns reserve on", async ({ page }) => {
  await open(page);
  const t = L(page).t;
  await selectChain(page, "chain-3");      // hop 2 = WireGuard, no reserve yet
  await L(page).hop(1).click();
  await expect(t(TID.hopPanel)).toBeVisible();
  const sw = t(TID.hopPanel).getByTestId("hop-flag-reserve");
  await expect(sw).toBeEnabled();
  await expect(sw).toHaveAttribute("aria-checked", "false");
  await sw.click();
  await expect(t(TID.reserveDlg)).toBeVisible();
  await expect(t(TID.reserveOk)).toBeEnabled();
  await t(TID.reserveOk).click();
  await expect(t(TID.reserveDlg)).toBeHidden();
  if (!(await t(TID.hopPanel).isVisible())) await L(page).hop(1).click();
  await expect(t(TID.hopPanel).getByTestId("hop-flag-reserve")).toHaveAttribute("aria-checked", "true");
});

test("App.exe page: list, add by name, detach with confirm, back", async ({ page }) => {
  await open(page);
  const t = L(page).t;
  await selectChain(page, "chain-1");
  await expect(t(TID.apps)).toContainText("2");
  await t(TID.apps).click();
  await expect(t(TID.appsPage)).toBeVisible();
  await expect(t(TID.appRow)).toHaveCount(2);
  await t(TID.appsAdd).click();
  await t(TID.appsAddName).click();
  await expect(t(TID.appNameDlg)).toBeVisible();
  await expect(t(TID.appNameOk)).toBeDisabled();
  await t(TID.appNameInput).fill("E2eTest.exe");
  await t(TID.appNameOk).click();
  await expect(t(TID.appRow)).toHaveCount(3);
  await expect(t(TID.appsPage)).toContainText(/E2eTest/i);
  await t(TID.appRow).filter({ hasText: /E2eTest/i }).getByTestId(TID.appDetach).click();
  await expect(t("dlg-confirm-app-detach")).toBeVisible();
  await t(TID.confirmOk).click();
  await expect(t(TID.appRow)).toHaveCount(2);
  await t(TID.appsBack).click();
  await expect(t(TID.appsPage)).toBeHidden();
  await expect(L(page).detail()).toBeVisible();
});

test("mode badge: sandbox by default, live via &mode=live", async ({ page }) => {
  await open(page);
  await expect(L(page).t(TID.modeBadge)).toHaveAttribute("data-mode", "sandbox");
  await expect(L(page).t(TID.bannerModDown)).toHaveCount(0);
  await open(page, "?mock=1&mode=live");
  await expect(L(page).t(TID.modeBadge)).toHaveAttribute("data-mode", "live");
  await expect(L(page).t(TID.modeBadge)).toContainText("живые данные");
  await expect(L(page).t(TID.bannerModDown)).toHaveCount(0);
});

test("mod-down banner via &mode=live&moddown=1", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page, "?mock=1&mode=live&moddown=1");
  await expect(L(page).t(TID.bannerModDown)).toBeVisible();
  await expect(L(page).t(TID.bannerModDown)).toContainText("не запущена");
  await selectChain(page, "chain-1");                    // null runtime fields must not crash the UI
  await expect(L(page).hops().first()).toBeVisible();
  await page.waitForTimeout(300);
  expect(errs).toEqual([]);
});

test("nullrt=1: runtime fields null, no banner, no crash", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page, "?mock=1&nullrt=1");
  await expect(L(page).t(TID.bannerModDown)).toHaveCount(0);
  for (const cid of ["chain-1", "chain-2", "chain-3", "chain-4"]) await selectChain(page, cid);
  await page.waitForTimeout(300);
  expect(errs).toEqual([]);
});

test("AmneziaWG dedupe confirm (settings)", async ({ page }) => {
  await open(page);
  const t = L(page).t;
  await t(TID.settings).click();
  await expect(t(TID.settingsDlg)).toBeVisible();
  await t(TID.awgDedupe).click();
  const dlg = t("dlg-confirm-awg");
  await expect(dlg).toBeVisible();
  await expect(dlg).toHaveAttribute("data-dialog", "confirm");
  await expect(dlg).toContainText(/AmneziaWG|AWG|копи/i);
  await t(TID.confirmCancel).click();
  await expect(dlg).toBeHidden();
  await t(TID.awgDedupe).click();
  await expect(dlg).toBeVisible();
  await t(TID.confirmOk).click();
  await expect(dlg).toBeHidden();
  // second run: nothing left to delete -> no confirm
  await t(TID.awgDedupe).click();
  await page.waitForTimeout(800);
  await expect(dlg).toBeHidden();
});
