import { expect, test } from "@playwright/test";
import { L, TID, open, selectChain, watchConsole } from "./helpers";

// «Резервный узел 2» (RESERVE2_DONOR_CONTRACT.md §1.4, 18.11.2026): the same components as «Резервный узел» with the
// prop slot - its card right after Р1 (chain-row[data-reserve="2"], the plaque rsvchain-plaque[data-slot="2"]), its
// detail = ChainDetail + rsvchain-block[data-slot="2"], "@reserve2" at a level = rsv-node[data-reserve-chain="2"], the
// picker «＋ резерв» offers it second (picker-node[data-reserve-chain="2"] in the same picker-rsv-group), ⚙ of the
// chains: rsv2-section / rsv2-switch / rsv2-hint (disabled while «Резервный узел» is off). Mock backend (?mock=1):
// Р2 = chain-91, off by default; ?rsv2=1 - on with one hop; ?rsv2at=<cid>:<hop> - where "@reserve2" stands.
// The mods ⚙ (mods-rsv2) is the main window over the sandbox: api.reserve2.spec.ts.

const RC1 = "chain-90";
const RC2 = "chain-91";
const ON = "?mock=1&rsv2=1";
const TWICE = /уже (стоит )?резерв(ом)? этого звена/;
const rowOrder = (page: import("@playwright/test").Page) =>
  L(page).rows().evaluateAll((els) => els.map((e) => e.getAttribute("data-chain")));

test("list: no Р2 by default; ?rsv2=1 - its card right after Р1, the same look (plaque data-slot=2), cannot be deleted", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await expect(page.locator(`[data-testid="${TID.chainRow}"][data-reserve="2"]`)).toHaveCount(0);
  await expect(L(page).row("chain-0").getByTestId(TID.rsv2Plaque)).toHaveCount(0);

  await open(page, ON);
  expect((await rowOrder(page)).slice(0, 3)).toEqual(["chain-0", RC1, RC2]);
  const r1 = L(page).row(RC1), r2 = L(page).row(RC2);
  await expect(r2).toHaveAttribute("data-reserve", "2");
  await expect(r1).toHaveAttribute("data-reserve", "1");
  const plaque = r2.getByTestId(TID.rsvchainPlaque);
  await expect(plaque).toHaveAttribute("data-slot", "2");
  await expect(plaque).toContainText("‖ Резервный узел 2");
  await expect(plaque).toContainText(/· :19\d\d/);
  await expect(plaque.getByTestId(TID.rsvchainOnoff)).toHaveText("вкл");
  await expect(plaque.getByTestId("rsvchain-current")).toBeVisible();
  await expect(r1.getByTestId(TID.rsvchainPlaque)).not.toHaveAttribute("data-slot", "2");
  await expect(r2).toContainText("1 звено");
  await expect(r2).toContainText("служебная · резерв");
  // the main node: the plaque «‖ Резерв 2» next to «Резервный узел»
  const p2 = L(page).row("chain-0").getByTestId(TID.rsv2Plaque);
  await expect(p2).toHaveAttribute("data-on", "1");
  await expect(p2).toHaveAttribute("data-chain", RC2);
  await expect(p2).toContainText("‖ Резерв 2");
  await r2.click();
  await expect(page.getByTestId("btn-list-delete")).toBeDisabled();
  await L(page).detail().getByTestId("btn-chain-menu").click();
  await expect(page.getByTestId("menu-delete")).toHaveAttribute("data-disabled", "");
  await expect(page.getByTestId("menu-delete")).toContainText("Резервный узел 2");
  await page.keyboard.press("Escape");
  expect(errs).toEqual([]);
});

test("detail of Р2: the full ChainDetail + rsvchain-block[data-slot=2]; its switch hides the card", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page, ON);
  await selectChain(page, RC2);
  const d = L(page).detail();
  await expect(d.getByTestId("chain-title")).toHaveText("Резервный узел 2");
  await expect(d.locator(`[data-testid="${TID.rsvchainPlaque}"][data-slot="2"]`)).toBeVisible();
  await expect(d.getByTestId("chain-graph")).toBeVisible();
  await expect(d.getByTestId("hop-row")).toHaveCount(1);
  const blk = d.getByTestId(TID.rsvchainBlock);
  await expect(blk).toHaveCount(1);
  await expect(blk).toHaveAttribute("data-slot", "2");
  await expect(blk).toHaveAttribute("data-on", "1");
  await expect(blk.getByTestId("rsvchain-mode")).toBeVisible();
  await expect(blk.getByTestId("rsvchain-default")).not.toBeChecked();
  await expect(blk.locator(`[data-testid="rsvchain-apply-row"][data-chain="${RC2}"]`)).toHaveCount(0);
  // Р1's block stays slot 1 (no data-slot="2")
  await selectChain(page, RC1);
  await expect(d.getByTestId(TID.rsvchainBlock)).not.toHaveAttribute("data-slot", "2");
  // off from the block of Р2: its card gone, Р1 stays
  await selectChain(page, RC2);
  await d.getByTestId(TID.rsvchainBlock).getByTestId(TID.rsvchainEnabledSwitch).click();
  await expect(L(page).row(RC2)).toHaveCount(0);
  await expect(L(page).row(RC1)).toHaveCount(1);
  await expect(L(page).row("chain-0").getByTestId(TID.rsv2Plaque)).toHaveCount(0);
  expect(errs).toEqual([]);
});

test("⚙ of the chains: rsv2-switch on -> Р2 right after Р1; off; disabled with the hint while «Резервный узел» is off", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await page.getByTestId(TID.settings).click();
  const set = page.getByTestId(TID.settingsDlg);
  const sec = set.getByTestId(TID.rsv2Section);
  await expect(sec).toHaveAttribute("data-on", "0");
  await expect(set.getByTestId(TID.rsv2Hint)).toBeVisible();
  await set.getByTestId(TID.rsv2Switch).click();
  await expect(sec).toHaveAttribute("data-on", "1");
  await page.keyboard.press("Escape");
  expect((await rowOrder(page)).slice(0, 3)).toEqual(["chain-0", RC1, RC2]);
  await page.getByTestId(TID.settings).click();
  await set.getByTestId(TID.rsv2Switch).click();
  await expect(sec).toHaveAttribute("data-on", "0");
  await page.keyboard.press("Escape");
  await expect(L(page).row(RC2)).toHaveCount(0);

  // «Резервный узел» off: the switch of Р2 disabled, the hint names the common switch
  await open(page, "?mock=1&rsvoff=1");
  await page.getByTestId(TID.settings).click();
  await expect(set.getByTestId(TID.rsv2Switch)).toBeDisabled();
  await expect(set.getByTestId(TID.rsv2Section)).toContainText("Сначала включите «Резервный узел» - общий выключатель резервов");
  await page.keyboard.press("Escape");
  expect(errs).toEqual([]);
});

test("\"@reserve2\" in the scheme: rsv-node[data-reserve-chain=2] «‖ Резервный узел 2», a click opens Р2", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page, `${ON}&rsv2at=chain-2:3`);
  await selectChain(page, "chain-2");
  const d = L(page).detail();
  const card = d.locator(`[data-testid="${TID.rsvNode}"][data-reserve-chain="2"]`);
  await expect(card).toHaveCount(1);
  await expect(card).toHaveAttribute("data-hop", "3");
  await expect(card).toContainText("Резервный узел 2");
  await expect(card).toHaveAttribute("data-in-use", /^[01]$/, { timeout: 10_000 });
  await card.click();
  await expect(d.getByTestId("chain-title")).toHaveText("Резервный узел 2");
  expect(errs).toEqual([]);
});

test("＋ резерв: Р1 first, Р2 second in the same group; TWO reserve chains on one hop - both cards in the level's ladder", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page, ON);
  await selectChain(page, "chain-1");
  const d = L(page).detail();
  const plus = d.locator('[data-testid="btn-add-par"][data-hop="2"]');
  await plus.click();
  const dlg = page.getByTestId("dlg-picker");
  const items = dlg.getByTestId("picker-node");
  await expect(items.nth(0)).toHaveAttribute("data-reserve-chain", "1");
  await expect(items.nth(1)).toHaveAttribute("data-reserve-chain", "2");
  await expect(items.nth(1)).toContainText("Резервный узел 2");
  const grp = dlg.getByTestId("picker-rsv-group");
  await expect(grp.locator('[data-testid="picker-node"][data-reserve-chain="1"]')).toHaveCount(1);
  await expect(grp.locator('[data-testid="picker-node"][data-reserve-chain="2"]')).toHaveCount(1);
  await items.nth(0).click();                                            // Р1 first
  await expect(dlg).toBeHidden();
  const c1 = d.locator(`[data-testid="${TID.rsvNode}"][data-reserve-chain="1"][data-hop="2"]`);
  const c2 = d.locator(`[data-testid="${TID.rsvNode}"][data-reserve-chain="2"][data-hop="2"]`);
  await expect(c1).toBeVisible();
  // after Р1 the picker still offers Р2 (and refuses Р1 twice)
  await plus.click();
  const p1 = dlg.locator('[data-testid="picker-node"][data-reserve-chain="1"]');
  const p2 = dlg.locator('[data-testid="picker-node"][data-reserve-chain="2"]');
  // the mock and the backend word it differently: «уже резерв этого звена» / «…уже стоит резервом этого звена»
  await expect(p1).toContainText(TWICE);
  await expect(p1).toHaveAttribute("aria-disabled", "true");
  await expect(p2).toHaveAttribute("aria-disabled", "false");
  await p2.click();
  await expect(dlg).toBeHidden();
  await expect(c1).toBeVisible();
  await expect(c2).toBeVisible();
  await expect(d.getByTestId("chain-graph")).toHaveAttribute("data-rsv", "2");
  // both stacked under the hop in the stored order: Р1 above Р2
  await expect(async () => {
    const [b1, b2] = [await c1.boundingBox(), await c2.boundingBox()];
    expect(b1 && b2).toBeTruthy();
    expect(b2!.y).toBeGreaterThan(b1!.y);
  }).toPass({ timeout: 5_000 });
  // now both refused as twice; × of Р2 leaves Р1
  await plus.click();
  await expect(p2).toContainText(TWICE);
  await expect(p2).toHaveAttribute("aria-disabled", "true");
  await page.keyboard.press("Escape");
  await c2.getByTestId("rsv-remove").click();
  await expect(c2).toHaveCount(0);
  await expect(c1).toBeVisible();
  // Р2 off: no Р2 in the picker
  await open(page);
  await selectChain(page, "chain-1");
  await d.locator('[data-testid="btn-add-par"][data-hop="2"]').click();
  await expect(dlg.locator('[data-testid="picker-node"][data-reserve-chain="1"]')).toHaveCount(1);
  await expect(dlg.locator('[data-testid="picker-node"][data-reserve-chain="2"]')).toHaveCount(0);
  await page.keyboard.press("Escape");
  expect(errs).toEqual([]);
});

test("＋ резерв of a sub-chain's bridge: Р1 and Р2 both in the unit's own list", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page, ON);
  await selectChain(page, "chain-1");
  const u1 = page.locator('[data-testid="unit-rsv"][data-unit="u-1"]');
  const add = u1.getByTestId("btn-unit-rsv-add");
  await expect(add).toBeVisible();
  const dlg = page.getByTestId("dlg-picker");
  await add.click();
  await dlg.locator('[data-testid="picker-node"][data-reserve-chain="1"]').click();
  await expect(dlg).toBeHidden();
  await add.click();
  const p2 = dlg.locator('[data-testid="picker-node"][data-reserve-chain="2"]');
  await expect(p2).toHaveAttribute("aria-disabled", "false");
  await p2.click();
  await expect(dlg).toBeHidden();
  await expect(u1.locator('[data-testid="unit-rsv-chip"][data-reserve-chain="1"]')).toBeVisible();
  const chip2 = u1.locator('[data-testid="unit-rsv-chip"][data-reserve-chain="2"]');
  await expect(chip2).toBeVisible();
  await expect(u1).toHaveAttribute("data-n", "2");
  await chip2.getByTestId("unit-rsv-goto").click();
  await expect(L(page).detail().getByTestId("chain-title")).toHaveText("Резервный узел 2");
  await expect(page.locator('[data-testid="rsvchain-where"][data-chain="chain-1"][data-unit="u-1"]')).toBeVisible();
  expect(errs).toEqual([]);
});

test("the own hop of Р2: \"@reserve2\" refused in its picker (no reserve of itself), \"@reserve\" offered", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page, ON);
  await selectChain(page, RC2);
  const d = L(page).detail();
  await d.locator('[data-testid="btn-add-par"][data-hop="0"]').click();
  const dlg = page.getByTestId("dlg-picker");
  await expect(dlg.locator('[data-testid="picker-node"][data-reserve-chain="2"]')).toHaveAttribute("aria-disabled", "true");
  // «…не может резервировать сам себя» (mock) / «…не может быть резервом самого себя» (backend)
  await expect(dlg.locator('[data-testid="picker-node"][data-reserve-chain="2"]')).toContainText(/сам\S* себя/);
  await expect(dlg.locator('[data-testid="picker-node"][data-reserve-chain="1"]')).toHaveCount(1);
  await page.keyboard.press("Escape");
  expect(errs).toEqual([]);
});
