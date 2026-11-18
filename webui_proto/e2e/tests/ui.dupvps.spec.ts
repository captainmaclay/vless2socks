import { expect, test } from "@playwright/test";
import { open, selectChain, watchConsole } from "./helpers";

// "Дублирование через VPS" (17.11.2026): a checkbox next to "Главный ∥ мост" of a service On-Bridge chain WITH
// sub-chains. Chain.dup_vps {enabled, ready, problems, running, stats} (PATCH {dup_vps}); the VPS settings live in
// dup_vps.json (CLI / file) - not ready: the checkbox is disabled, its tooltip names the problems.
// Mock: ?dup=1 - ready; ?dup=on - ready and chain-4 has the mode on; ?par / ?dup give chain-4 a sub-chain.

test("«Дублирование через VPS»: only on On-Bridge chains with sub-chains, on / off, live paths", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page, "?mock=1&dup=1");
  await selectChain(page, "chain-2");                                     // an ordinary chain: no checkbox
  await expect(page.getByTestId("dup-vps")).toHaveCount(0);
  await selectChain(page, "chain-0");                                     // the main node: no checkbox
  await expect(page.getByTestId("dup-vps")).toHaveCount(0);

  await selectChain(page, "chain-4");
  const box = page.getByTestId("dup-vps");
  const check = page.getByTestId("check-dup-vps");
  await expect(box).toContainText("Дублирование через VPS");
  await expect(box).toHaveAttribute("data-ready", "1");
  await expect(box).toHaveAttribute("data-on", "0");
  await expect(check).toBeEnabled();
  await expect(check).not.toBeChecked();
  await expect(page.getByTestId("parallel-main")).toBeVisible();           // next to "Главный ∥ мост"
  await box.hover();
  await expect(page.getByRole("tooltip").first()).toContainText("сразу по двум путям");

  await check.click();
  await expect(box).toHaveAttribute("data-on", "1");
  await expect(check).toBeChecked();
  await expect(page.getByTestId("dup-vps-paths")).toHaveText("пути 2/2");

  await check.click();
  await expect(box).toHaveAttribute("data-on", "0");
  await expect(page.getByTestId("dup-vps-paths")).toHaveCount(0);
  expect(errs).toEqual([]);
});

test("«Дублирование через VPS»: settings not ready - disabled, the tooltip names the problems", async ({ page }) => {
  await open(page);
  await selectChain(page, "chain-4");
  await expect(page.getByTestId("dup-vps")).toHaveCount(0);               // no sub-chains yet: nothing to duplicate
  await page.getByTestId("btn-sub-add").click();
  const box = page.getByTestId("dup-vps");
  await expect(box).toHaveAttribute("data-ready", "0");
  await expect(page.getByTestId("check-dup-vps")).toBeDisabled();
  await box.hover();
  const tip = page.getByRole("tooltip").first();
  await expect(tip).toContainText("Настройки VPS не готовы");
  await expect(tip).toContainText("не задан адрес VPS");
  await expect(tip).toContainText("dup_vps.json");
});

test("«Дублирование через VPS»: on from the start - checked, both paths shown", async ({ page }) => {
  await open(page, "?mock=1&dup=on");
  await selectChain(page, "chain-4");
  await expect(page.getByTestId("dup-vps")).toHaveAttribute("data-on", "1");
  await expect(page.getByTestId("check-dup-vps")).toBeChecked();
  await expect(page.getByTestId("dup-vps-paths")).toHaveText("пути 2/2");
});
