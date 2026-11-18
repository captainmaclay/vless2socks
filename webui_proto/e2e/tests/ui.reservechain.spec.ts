import { expect, test } from "@playwright/test";
import { L, open, selectChain, watchConsole } from "./helpers";

// «Резервный узел» as the reserve service chain (RESERVE_CHAIN_CONTRACT.md, 18.11.2026): a chain with reserve_node -
// its card pinned right after the main node (the same look: the plaque «‖ Резервный узел · :порт · вкл», now, hops,
// +N sub-chains), its detail = the full ChainDetail (scheme, hops, sub-chains / units) + the block «Резервный узел»
// (mode, default for every node, where it stands, apply). "@reserve" at a level of another chain - the card
// «‖ Резервный узел» (активен / ожидание) that opens the chain; the picker offers it first. Mock backend (?mock=1):
// chain-90 = the reserve chain (1 hop + 2 sub-chains), "@reserve" at hop 3 (exit) of chain-3 (?rsvat=cid:hop).

const RC = "chain-90";

test("list: «Резервный узел» right after the main node, the same card look; cannot be deleted", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  const order = await L(page).rows().evaluateAll((els) => els.map((e) => e.getAttribute("data-chain")));
  expect(order.slice(0, 2)).toEqual(["chain-0", RC]);
  const row = L(page).row(RC);
  await expect(row).toHaveAttribute("data-reserve", "1");
  const plaque = row.getByTestId("rsvchain-plaque");
  await expect(plaque).toContainText("‖ Резервный узел · :1990");
  await expect(plaque.getByTestId("rsvchain-onoff")).toHaveText("вкл");
  await expect(plaque.getByTestId("rsvchain-current")).toContainText("сейчас: DE Frankfurt · Hetzner");
  await expect(row).toContainText("1 звено");
  await expect(row).toContainText("+2");                                   // two sub-chains
  await expect(row).toContainText("служебная · резерв");
  await row.click();
  await expect(page.getByTestId("btn-list-delete")).toBeDisabled();
  await L(page).detail().getByTestId("btn-chain-menu").click();
  await expect(page.getByTestId("menu-delete")).toHaveAttribute("data-disabled", "");
  await expect(page.getByTestId("menu-delete")).toContainText("Резервный узел удалить нельзя");
  await page.keyboard.press("Escape");
  expect(errs).toEqual([]);
});

test("detail: the full ChainDetail (scheme, hops, units with sub-chains) + the block «Резервный узел»", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await selectChain(page, RC);
  const d = L(page).detail();
  await expect(d.getByTestId("chain-title")).toHaveText("Резервный узел");
  await expect(d.getByTestId("rsvchain-plaque")).toBeVisible();
  await expect(d.getByTestId("chain-graph")).toBeVisible();
  await expect(d.getByTestId("hop-row")).toHaveCount(1);
  await expect(d.getByTestId("unit-row")).toHaveCount(3);                  // main + 2 sub-chains
  await expect(d.getByTestId("switch-auto")).toBeVisible();
  await expect(d.getByTestId("btn-sub-add")).toBeVisible();
  // the strip on top and the block below
  await expect(d.getByTestId("rsvchain-strip")).toHaveAttribute("data-applied", "1");
  const blk = d.getByTestId("rsvchain-block");
  await expect(blk).toHaveAttribute("data-on", "1");
  await expect(blk.getByTestId("rsvchain-mode")).toContainText("Резерв - только при отказе основного");
  await expect(blk.getByTestId("rsvchain-default")).not.toBeChecked();
  const where = blk.getByTestId("rsvchain-where");
  await expect(where).toHaveCount(1);
  await expect(where).toHaveAttribute("data-chain", "chain-3");
  await expect(where).toHaveAttribute("data-hop", "2");
  await expect(where).toHaveAttribute("data-via", "reserve");
  // another chain is not offered as a target of itself
  await expect(blk.locator(`[data-testid="rsvchain-apply-row"][data-chain="${RC}"]`)).toHaveCount(0);
  // a sub-chain of the reserve chain: as any chain
  await d.getByTestId("btn-sub-add").click();
  await expect(d.getByTestId("unit-row")).toHaveCount(4);
  await expect(L(page).row(RC)).toContainText("+3");
  // the picker of its own hop: "@reserve" first, refused (no reserve of itself)
  await d.locator('[data-testid="btn-add-par"][data-hop="0"]').click();
  const dlg = page.getByTestId("dlg-picker");
  const first = dlg.getByTestId("picker-node").first();
  await expect(first).toHaveAttribute("data-reserve-chain", "1");
  await expect(first).toContainText("не может резервировать сам себя");
  await page.keyboard.press("Escape");
  expect(errs).toEqual([]);
});

test("\"@reserve\" in the scheme of another chain: «‖ Резервный узел» card, ожидание / активен, a click opens the chain", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page, "?mock=1&rsvat=chain-2:3");
  await selectChain(page, "chain-2");
  const d = L(page).detail();
  const card = d.locator('[data-testid="rsv-node"][data-reserve-chain="1"]');
  await expect(card).toHaveAttribute("data-hop", "3");
  await expect(card).toContainText("‖ Резервный узел");
  await expect(card).toContainText(":1990");
  await expect(card).toHaveAttribute("data-in-use", "0", { timeout: 10_000 });     // the hop answers: waiting
  await expect(card.getByTestId("rsv-in-use")).toHaveText("ожидание");
  await card.click();
  await expect(d.getByTestId("chain-title")).toHaveText("Резервный узел");

  // the exit of chain-3 is dead (?rsvfail=2): the level goes through «Резервный узел» - активен, Итог
  await open(page, "?mock=1&rsvfail=2");
  await selectChain(page, "chain-3");
  const c3 = d.locator('[data-testid="rsv-node"][data-reserve-chain="1"]');
  await expect(c3).toHaveAttribute("data-hop", "2");
  await d.getByTestId("btn-start").click();
  await expect(c3).toHaveAttribute("data-in-use", "1", { timeout: 10_000 });
  await expect(c3.getByTestId("rsv-in-use")).toHaveText("активен");
  await expect(d.getByTestId("chain-total-rsv")).toContainText("через резерв «Резервный узел» (выход)");
  // and the block of the reserve chain says so
  await selectChain(page, RC);
  await expect(page.locator('[data-testid="rsvchain-where"][data-chain="chain-3"]')).toHaveAttribute("data-state", "active", { timeout: 10_000 });
  expect(errs).toEqual([]);
});

test("＋ резерв: «‖ Резервный узел» first in the picker, takes the level; × takes it off; a sub-chain's bridge too", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await selectChain(page, "chain-1");
  const d = L(page).detail();
  await d.locator('[data-testid="btn-add-par"][data-hop="2"]').click();
  const dlg = page.getByTestId("dlg-picker");
  const first = dlg.getByTestId("picker-node").first();
  await expect(first).toHaveAttribute("data-reserve-chain", "1");
  await expect(first).toContainText("‖ Резервный узел");
  await expect(first).toContainText(":1990");
  await first.click();
  await expect(dlg).toBeHidden();
  const card = d.locator('[data-testid="rsv-node"][data-reserve-chain="1"][data-hop="2"]');
  await expect(card).toBeVisible();
  // twice is refused
  await d.locator('[data-testid="btn-add-par"][data-hop="2"]').click();
  await expect(dlg.getByTestId("picker-node").first()).toContainText("уже резерв этого звена");
  await page.keyboard.press("Escape");
  await card.getByTestId("rsv-remove").click();
  await expect(card).toHaveCount(0);

  // the bridge of sub-chain 1: its own list - the chip «‖ Резервный узел» opens the chain
  const u1 = page.locator('[data-testid="unit-rsv"][data-unit="u-1"]');
  await u1.getByTestId("btn-unit-rsv-add").click();
  await expect(dlg).toContainText("Резервный узел параллельно мосту: сабцепочка 1");
  const rsvItem = dlg.locator('[data-testid="picker-node"][data-reserve-chain="1"]');
  await expect(rsvItem).toHaveAttribute("aria-disabled", "false");
  await rsvItem.click();
  const chip = u1.locator('[data-testid="unit-rsv-chip"][data-reserve-chain="1"]');
  await expect(chip).toBeVisible();
  await chip.getByTestId("unit-rsv-goto").click();
  await expect(d.getByTestId("chain-title")).toHaveText("Резервный узел");
  await expect(page.locator('[data-testid="rsvchain-where"][data-chain="chain-1"][data-unit="u-1"]')).toBeVisible();
  expect(errs).toEqual([]);
});

test("block: apply to every node of a chain / to one node, × in «Где применён», default for every node", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await selectChain(page, RC);
  const blk = L(page).detail().getByTestId("rsvchain-block");
  // ко всем узлам of chain-2 (4 hops)
  await blk.locator('[data-testid="rsvchain-apply-row"][data-chain="chain-2"]').getByTestId("rsvchain-apply-all").click();
  await expect(page.getByText("«Стрим DE»: «‖ Резервный узел» добавлен к звеньям: 4")).toBeVisible();
  const w2 = blk.locator('[data-testid="rsvchain-where"][data-chain="chain-2"]');
  await expect(w2).toHaveCount(4);
  await w2.nth(0).getByTestId("rsvchain-where-remove").click();
  await expect(w2).toHaveCount(3);
  // к узлу… of chain-1: the hop menu
  await blk.locator('[data-testid="rsvchain-apply-row"][data-chain="chain-1"]').getByTestId("rsvchain-apply-one").click();
  const menu = page.getByTestId("rsvchain-apply-menu");
  await menu.locator('[data-testid="rsvchain-apply-hop"][data-hop="1"]').click();
  await expect(blk.locator('[data-testid="rsvchain-where"][data-chain="chain-1"][data-hop="1"]')).toHaveAttribute("data-via", "reserve");
  // "на схеме…" opens the chain with every ＋ lit
  await blk.locator('[data-testid="rsvchain-apply-row"][data-chain="chain-4"]').getByTestId("rsvchain-apply-one").click();
  await page.getByTestId("rsvchain-apply-scheme").click();
  await expect(page.getByTestId("rsv-pick-banner")).toBeVisible();
  await expect(L(page).detail().getByTestId("chain-title")).toContainText("On-Bridge");

  // default for every node: the levels without their own reserves take "@reserve" (not stored, no ×)
  await selectChain(page, RC);
  await blk.getByTestId("rsvchain-default").click();
  await expect(blk.getByTestId("rsvchain-default")).toBeChecked();
  await expect(blk.locator('[data-testid="rsvchain-where"][data-chain="chain-4"][data-via="pool"]').first()).toBeVisible();
  await expect(blk.locator('[data-testid="rsvchain-where"][data-via="pool"]').first().getByTestId("rsvchain-where-remove")).toHaveCount(0);
  await selectChain(page, "chain-4");
  const dflt = L(page).detail().locator('[data-testid="rsv-node"][data-reserve-chain="1"][data-pool="1"]');
  await expect(dflt.first()).toBeVisible();
  await expect(dflt.first()).toContainText("∥ по умолчанию");
  await expect(dflt.first().getByTestId("rsv-remove")).toHaveCount(0);
  expect(errs).toEqual([]);
});

test("the main node plaque links to the chain; ⚙ off hides it (the \"@reserve\" cards stay, inactive), on shows it", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await L(page).row("chain-0").getByTestId("rsv-plaque").click();
  await expect(L(page).detail().getByTestId("chain-title")).toHaveText("Резервный узел");
  // off from the block itself
  const blk = L(page).detail().getByTestId("rsvchain-block");
  await blk.getByTestId("rsvchain-enabled-switch").click();
  await expect(L(page).row(RC)).toHaveCount(0);
  await expect(L(page).detail().getByTestId("chain-title")).not.toHaveText("Резервный узел");
  await selectChain(page, "chain-3");
  await expect(L(page).detail().locator('[data-testid="rsv-node"][data-reserve-chain="1"]')).toHaveAttribute("data-active", "0");
  // the plaque now opens ⚙; on there brings the card back right after the main node
  await L(page).row("chain-0").getByTestId("rsv-plaque").click();
  const set = page.getByTestId("dlg-settings");
  await set.getByTestId("rsvnodes-switch").click();
  await expect(set.getByTestId("rsvnodes-section")).toHaveAttribute("data-on", "1");
  await page.keyboard.press("Escape");
  const order = await L(page).rows().evaluateAll((els) => els.map((e) => e.getAttribute("data-chain")));
  expect(order.slice(0, 2)).toEqual(["chain-0", RC]);
  await expect(L(page).detail().locator('[data-testid="rsv-node"][data-reserve-chain="1"]')).toHaveAttribute("data-active", "1");
  expect(errs).toEqual([]);
});
