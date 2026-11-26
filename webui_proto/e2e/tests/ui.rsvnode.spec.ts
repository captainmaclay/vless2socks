import { expect, test, type Locator } from "@playwright/test";
import { L, open, selectChain, watchConsole } from "./helpers";

// "Резервный узел" in parallel with a hop (decision of the user 18.11.2026): every hop card of the scheme has a "＋"
// under it (btn-add-par) - the picker (mode "parallel") adds a proxy that runs AT THE SAME TIME at that level; it is
// drawn as its own card (rsv-node) stacked under the hop, wired to the levels before and after, with its own health
// and an "×". ANY hop of the row (second round, 18.11.2026: node hop, socket hop, reserved hop, hop 1 of a front chain
// too); the switch "Резервный узел" (settings "parallel_nodes": header after "Главный ∥ мост", ⚙, the main node plaque)
// off hides every "＋". At most 3 per hop. Mock backend (?mock=1); persistence over the sandbox API - api.rsvnode.spec.ts.

const box = async (l: Locator) => {
  const b = await l.boundingBox();
  expect(b).toBeTruthy();
  return b!;
};

test("＋ параллельно: add a reserve node at a hop, stacked under it with edges, own health, × removes it", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await selectChain(page, "chain-1");
  const d = L(page).detail();
  const plus = d.getByTestId("btn-add-par");
  await expect(plus).toHaveCount(3);                                     // one per hop
  await expect(d.getByTestId("rsv-node")).toHaveCount(0);
  const p2 = d.locator('[data-testid="btn-add-par"][data-hop="2"]');
  await expect(p2).toBeEnabled();
  // the scheme's fitView animation may move the "＋" from under the pointer under load: hover again until the tip shows
  await expect(async () => {
    await page.mouse.move(0, 0);
    await p2.hover();
    await expect(page.getByRole("tooltip").first()).toContainText("Добавить резервный узел к звену выход", { timeout: 1_500 });
  }).toPass({ timeout: 12_000 });

  await p2.click();
  const dlg = page.getByTestId("dlg-picker");
  await expect(dlg).toContainText("Резервный узел параллельно: выход");
  await expect(page.getByTestId("picker-kind-sets")).toBeVisible();     // favorites sets allowed in parallel reserve picker
  // the hop's own proxy and an AmneziaWG (own process) are refused with the reason
  await expect(dlg.getByTestId("picker-node").filter({ hasText: "NL Amsterdam · Aeza" })).toContainText("это сам узел звена");
  await expect(dlg.getByTestId("picker-node").filter({ hasText: "SE Stockholm · AmneziaWG 2" })).toContainText("работает в своём процессе");
  await dlg.getByTestId("picker-node").filter({ hasText: "DE Frankfurt · Hetzner" }).click();
  await expect(dlg).toBeHidden();

  const rsv = d.getByTestId("rsv-node");
  await expect(rsv).toHaveCount(1);
  await expect(rsv).toHaveAttribute("data-hop", "2");
  await expect(rsv).toHaveAttribute("data-sid", "n-de-fra");
  await expect(rsv).toContainText("∥ резерв");
  await expect(rsv).toContainText("DE Frankfurt · Hetzner");
  await expect(rsv).toHaveAttribute("data-status", "ok");               // its own probe (chain-1 is up)
  await expect(d.getByTestId("chain-graph")).toHaveAttribute("data-rsv", "1");
  // stacked: the same column as the exit hop, under it
  const hop = d.locator('[data-testid="hop-card"][data-hop="2"]');
  await expect(async () => {
    const [h, r] = await Promise.all([box(hop), box(rsv)]);
    expect(Math.abs(h.x - r.x)).toBeLessThan(2);
    expect(r.y).toBeGreaterThanOrEqual(h.y + h.height - 0.5);
  }).toPass({ timeout: 5_000 });
  // wired to the level before (hop 2) and after (the "+" on the right / Интернет)
  await expect(d.getByTestId("rf__edge-r-h1-r2-n-de-fra")).toHaveCount(1);
  await expect(d.getByTestId("rf__edge-r-r2-n-de-fra-addR")).toHaveCount(1);

  // a second one, then the "×" of the first
  await p2.click();
  await page.getByTestId("dlg-picker").getByTestId("picker-node").filter({ hasText: "NL Amsterdam 2 · Reality" }).click();
  await expect(rsv).toHaveCount(2);
  await expect(d.getByTestId("chain-graph")).toHaveAttribute("data-rsv", "2");
  await d.locator('[data-testid="rsv-node"][data-sid="n-de-fra"]').getByTestId("rsv-remove").click();
  await expect(rsv).toHaveCount(1);
  await expect(rsv).toHaveAttribute("data-sid", "n-nl-ams2");
  await expect(page.getByText("Резервный узел «DE Frankfurt · Hetzner» убран")).toBeVisible();
  expect(errs).toEqual([]);
});

test("＋ параллельно on ANY hop: reserved / socket / node hop, hop 1 of a chain with sub-chains (second round)", async ({ page }) => {
  await open(page);
  await selectChain(page, "chain-2");
  const d = L(page).detail();
  await expect(d.getByTestId("btn-add-par")).toHaveCount(4);
  for (const i of [0, 1, 2, 3]) await expect(d.locator(`[data-testid="btn-add-par"][data-hop="${i}"]`)).toBeEnabled();
  // the socket hop: a node of its own process (AmneziaWG) fits through its socket, next to an ordinary hop - no
  await d.locator('[data-testid="btn-add-par"][data-hop="2"]').click();
  let dlg = page.getByTestId("dlg-picker");
  await expect(dlg.getByTestId("picker-node").filter({ hasText: "SE Stockholm · AmneziaWG 2" })).not.toContainText("своём процессе");
  await dlg.getByTestId("picker-node").filter({ hasText: "SE Stockholm · AmneziaWG 2" }).click();
  await expect(dlg).toBeHidden();
  await expect(d.locator('[data-testid="rsv-node"][data-hop="2"][data-sid="n-se-sto2"]')).toHaveAttribute("data-active", "1");
  await d.locator('[data-testid="btn-add-par"][data-hop="3"]').click();
  dlg = page.getByTestId("dlg-picker");
  await expect(dlg.getByTestId("picker-node").filter({ hasText: "SE Stockholm · AmneziaWG 3" })).toContainText("своём процессе");
  await page.keyboard.press("Escape");

  await selectChain(page, "chain-4");                                    // On-Bridge: [bridge, node hop]
  const node = d.locator('[data-testid="btn-add-par"][data-hop="1"]');
  await expect(node).toBeEnabled();
  await expect(node).not.toHaveAttribute("data-why", /.+/);
  await node.click();
  await page.getByTestId("dlg-picker").getByTestId("picker-node").filter({ hasText: "NL Amsterdam 2 · Reality" }).click();
  await expect(d.locator('[data-testid="rsv-node"][data-hop="1"]')).toHaveCount(1);
  await expect(d.locator('[data-testid="btn-add-par"][data-hop="0"]')).toBeEnabled();

  await selectChain(page, "chain-1");                                    // sub-chains: hop 1 too, never a unit's bridge
  const h0 = d.locator('[data-testid="btn-add-par"][data-hop="0"]');
  await expect(h0).toBeEnabled();
  await h0.click();
  dlg = page.getByTestId("dlg-picker");
  await expect(dlg.getByTestId("picker-node").filter({ hasText: "LV Riga" }).first()).toContainText("уже мост сабцепочки");
  await page.keyboard.press("Escape");
});

test("Резервный узел switch: header (right after Главный ∥ мост), ⚙ and the main node plaque; off hides ＋, keeps cards inactive", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await selectChain(page, "chain-2");
  const d = L(page).detail();
  const sw = d.getByTestId("switch-rsv-mode");
  await expect(sw).toBeChecked();
  // the header order: ... "Through Главный TUN" -> "Параллельный Главный узел" -> "Резервный узел"
  const order = await d.locator('[data-testid="through-main"], [data-testid="parallel-main"], [data-testid="rsv-mode"]')
    .evaluateAll((els) => els.map((e) => e.getAttribute("data-testid")));
  const it = order.indexOf("through-main"), ip = order.indexOf("parallel-main"), ir = order.indexOf("rsv-mode");
  expect(it).toBe(0);
  expect(ip).toBe(1);
  expect(ir).toBe(2);
  // the main node plaque in the list: "∥ Резерв · вкл"
  await expect(L(page).row("chain-0").getByTestId("rsv-plaque")).toHaveAttribute("data-on", "1");

  // a reserve node first, then off
  await d.locator('[data-testid="btn-add-par"][data-hop="3"]').click();
  await page.getByTestId("dlg-picker").getByTestId("picker-node").filter({ hasText: "NL Amsterdam 2 · Reality" }).click();
  await expect(d.getByTestId("rsv-node")).toHaveCount(1);
  await expect(d.getByTestId("rsv-mode-count")).toContainText("1");
  await sw.click();
  await expect(sw).not.toBeChecked();
  await expect(d.getByTestId("btn-add-par")).toHaveCount(0);
  await expect(d.getByTestId("btn-rsv-pick")).toHaveCount(0);
  await expect(d.getByTestId("rsv-node")).toHaveAttribute("data-active", "0");
  await expect(L(page).row("chain-0").getByTestId("rsv-plaque")).toHaveAttribute("data-on", "0");
  // ⚙ shows the same switch; turning it on there brings the "＋" back
  await L(page).row("chain-0").getByTestId("rsv-plaque").click();
  const set = page.getByTestId("dlg-settings");
  await expect(set.getByTestId("rsvnodes-section")).toHaveAttribute("data-on", "0");
  await set.getByTestId("rsvnodes-switch").click();
  await expect(set.getByTestId("rsvnodes-section")).toHaveAttribute("data-on", "1");
  await page.keyboard.press("Escape");
  await expect(d.getByTestId("btn-add-par")).toHaveCount(4);
  await expect(d.getByTestId("rsv-node")).toHaveAttribute("data-active", "1");
  expect(errs).toEqual([]);
});

test("Резервный узел add mode: the header switch / «＋ резерв» lights every ＋, the first reserve node ends it", async ({ page }) => {
  await open(page, "?mock=1&rsvoff=1");
  await selectChain(page, "chain-3");
  const d = L(page).detail();
  await expect(d.getByTestId("btn-add-par")).toHaveCount(0);
  await d.getByTestId("switch-rsv-mode").click();                       // on -> the add mode at once
  await expect(page.getByTestId("rsv-pick-banner")).toBeVisible();
  await expect(d.locator('[data-testid="btn-add-par"][data-pick="1"]')).toHaveCount(3);
  await expect(d.getByTestId("btn-rsv-pick")).toHaveAttribute("aria-pressed", "true");
  await page.getByTestId("rsv-pick-done").click();
  await expect(page.getByTestId("rsv-pick-banner")).toHaveCount(0);
  await expect(d.locator('[data-testid="btn-add-par"][data-pick="1"]')).toHaveCount(0);
  await d.getByTestId("btn-rsv-pick").click();                          // the button starts it again
  await expect(d.locator('[data-testid="btn-add-par"][data-pick="1"]')).toHaveCount(3);
  await d.locator('[data-testid="btn-add-par"][data-hop="1"]').click();
  await page.getByTestId("dlg-picker").getByTestId("picker-node").filter({ hasText: "DE Frankfurt · Hetzner" }).click();
  await expect(d.locator('[data-testid="rsv-node"][data-hop="1"]')).toHaveCount(1);
  await expect(page.getByTestId("rsv-pick-banner")).toHaveCount(0);
  await expect(d.locator('[data-testid="btn-add-par"][data-pick="1"]')).toHaveCount(0);
});

test("at most 3 reserve nodes per hop; a dead one is shown dead (?rsvdead)", async ({ page }) => {
  await open(page, "?mock=1&rsvdead=n-nl-ams2");
  await selectChain(page, "chain-1");
  const d = L(page).detail();
  const p2 = d.locator('[data-testid="btn-add-par"][data-hop="2"]');
  for (const name of ["DE Frankfurt · Hetzner", "NL Amsterdam 2 · Reality", "TR Istanbul · SOCKS"]) {
    await p2.click();
    await page.getByTestId("dlg-picker").getByTestId("picker-node").filter({ hasText: name }).click();
    await expect(page.getByTestId("dlg-picker")).toBeHidden();
  }
  await expect(d.getByTestId("rsv-node")).toHaveCount(3);
  await expect(p2).toBeDisabled();
  await expect(p2).toHaveAttribute("data-why", "у звена уже 3 резервных узла - больше нельзя");
  await expect(d.locator('[data-testid="rsv-node"][data-sid="n-nl-ams2"]')).toHaveAttribute("data-status", "dead", { timeout: 10_000 });
});

test("hop 1 with sub-chains: every unit has its OWN reserve list - «＋ резерв» under each unit's bridge (third round)", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await selectChain(page, "chain-1");
  const d = L(page).detail();
  const unitRsv = (uid: string) => page.locator(`[data-testid="unit-rsv"][data-unit="${uid}"]`);
  for (const uid of ["u-main", "u-1", "u-2"]) {
    await expect(unitRsv(uid)).toHaveAttribute("data-n", "0");
    await expect(unitRsv(uid).getByTestId("btn-unit-rsv-add")).toBeEnabled();
  }
  const mainBridge = ((await page.locator('[data-testid="unit-row"][data-unit="u-main"]').getByText(/^мост: /).first().textContent()) ?? "")
    .replace(/^мост: /, "").trim();

  // ＋ under the bridge of sub-chain 1: the picker of ITS list (the main unit's bridge is refused)
  await unitRsv("u-1").getByTestId("btn-unit-rsv-add").click();
  let dlg = page.getByTestId("dlg-picker");
  await expect(dlg).toContainText("Резервный узел параллельно мосту: сабцепочка 1");
  await expect(dlg.getByTestId("picker-node").filter({ hasText: mainBridge }).first()).toContainText("уже мост основной единицы");
  await dlg.getByTestId("picker-node").filter({ hasText: "NL Amsterdam 2 · Reality" }).click();     // ?unit=u-1 (mock)
  await expect(unitRsv("u-1")).toHaveAttribute("data-n", "1");
  await expect(unitRsv("u-1").locator('[data-testid="unit-rsv-chip"][data-sid="n-nl-ams2"]')).toBeVisible();
  await expect(unitRsv("u-main")).toHaveAttribute("data-n", "0");          // the other units keep their own lists
  await expect(unitRsv("u-2")).toHaveAttribute("data-n", "0");
  await expect(d.locator('[data-testid="rsv-node"][data-hop="0"]')).toHaveCount(0);   // the main scheme: the main unit

  // the same proxy in the main unit's list too (lists are independent)
  await unitRsv("u-main").getByTestId("btn-unit-rsv-add").click();
  dlg = page.getByTestId("dlg-picker");
  await expect(dlg).toContainText("Резервный узел параллельно мосту: ★ основная");
  await dlg.getByTestId("picker-node").filter({ hasText: "NL Amsterdam 2 · Reality" }).click();
  await expect(unitRsv("u-main")).toHaveAttribute("data-n", "1");
  await expect(d.locator('[data-testid="rsv-node"][data-hop="0"][data-sid="n-nl-ams2"]')).toBeVisible();

  // sub-chain 1 on the screen: its scheme stacks ITS reserve under its bridge, its "＋" adds to ITS list
  await page.locator('[data-testid="unit-row"][data-unit="u-1"]').getByTestId("unit-open").click();
  await expect(page.getByTestId("unit-banner")).toBeVisible();
  await expect(d.locator('[data-testid="rsv-node"][data-hop="0"][data-sid="n-nl-ams2"]')).toBeVisible();
  await expect(async () => {
    await page.mouse.move(0, 0);
    await d.locator('[data-testid="btn-add-par"][data-hop="0"]').hover();
    await expect(page.getByRole("tooltip").first()).toContainText("мосту сабцепочки 1", { timeout: 1_500 });
  }).toPass({ timeout: 12_000 });
  await d.locator('[data-testid="rsv-node"][data-hop="0"]').getByTestId("rsv-remove").click();       // ?unit=u-1
  await expect(unitRsv("u-1")).toHaveAttribute("data-n", "0");
  await expect(unitRsv("u-main")).toHaveAttribute("data-n", "1");          // the main unit's one stays
  await page.getByTestId("unit-back").click();
  await expect(unitRsv("u-main").locator('[data-testid="unit-rsv-chip"][data-sid="n-nl-ams2"]')).toBeVisible();
  await unitRsv("u-main").getByTestId("unit-rsv-remove").click();
  await expect(unitRsv("u-main")).toHaveAttribute("data-n", "0");
  expect(errs).toEqual([]);
});

test("the Watcher's stop-list: a user-set hop / reserve node on it is marked «⛔ Watcher» in the scheme (?hold)", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page, "?mock=1&hold=n-fi-hel,n-nl-ams2");
  await selectChain(page, "chain-1");
  const d = L(page).detail();
  const h1 = d.locator('[data-testid="hop-card"][data-hop="1"]');
  await expect(h1.getByTestId("hop-hold")).toHaveText("⛔ Watcher");
  await expect(h1.getByTestId("hop-hold")).toHaveAttribute("data-hold", "узел в стоп-листе Watcher");
  await expect(d.locator('[data-testid="hop-card"][data-hop="0"]').getByTestId("hop-hold")).toHaveCount(0);
  await expect(async () => {
    await page.mouse.move(0, 0);
    await h1.getByTestId("hop-hold").hover();
    await expect(page.getByRole("tooltip").first()).toContainText("автоподбор цепочек этот узел не берёт", { timeout: 1_500 });
  }).toPass({ timeout: 12_000 });
  // a reserve node on the list: its card is marked too
  await page.mouse.move(0, 0);
  await d.locator('[data-testid="btn-add-par"][data-hop="2"]').click();
  await page.getByTestId("dlg-picker").getByTestId("picker-node").filter({ hasText: "NL Amsterdam 2 · Reality" }).click();
  await expect(d.locator('[data-testid="rsv-node"][data-sid="n-nl-ams2"]').getByTestId("rsv-hold")).toBeVisible();
  expect(errs).toEqual([]);
});

test("priority failover: the reserve waits while the hop answers («ожидание»), carries the level when it is dead («активен», Итог, ?rsvfail)", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await selectChain(page, "chain-1");
  const d = L(page).detail();
  const p2 = d.locator('[data-testid="btn-add-par"][data-hop="2"]');
  await p2.click();
  await page.getByTestId("dlg-picker").getByTestId("picker-node").filter({ hasText: "DE Frankfurt · Hetzner" }).click();
  const rsv = d.locator('[data-testid="rsv-node"][data-sid="n-de-fra"]');
  // the exit hop answers (the mock may report it dead now and then - then the reserve carries it, as the runtime)
  const hop = d.locator('[data-testid="hop-card"][data-hop="2"]');
  await expect(async () => {
    const dead = (await hop.getAttribute("data-status")) === "dead";
    await expect(rsv).toHaveAttribute("data-in-use", dead ? "1" : "0", { timeout: 500 });
    await expect(rsv.getByTestId("rsv-in-use")).toHaveText(dead ? "активен" : "ожидание", { timeout: 500 });
    await expect(d.getByTestId("chain-total-rsv")).toHaveCount(dead ? 1 : 0, { timeout: 500 });
    await expect(hop.getByTestId("hop-rsv-carrier")).toHaveCount(dead ? 1 : 0, { timeout: 500 });
  }).toPass({ timeout: 10_000 });

  await open(page, "?mock=1&rsvfail=2");
  await selectChain(page, "chain-1");
  await d.locator('[data-testid="btn-add-par"][data-hop="2"]').click();
  await page.getByTestId("dlg-picker").getByTestId("picker-node").filter({ hasText: "DE Frankfurt · Hetzner" }).click();
  await page.getByTestId("dlg-picker").waitFor({ state: "hidden" });
  await d.locator('[data-testid="btn-add-par"][data-hop="2"]').click();
  await page.getByTestId("dlg-picker").getByTestId("picker-node").filter({ hasText: "NL Amsterdam 2 · Reality" }).click();
  const first = d.locator('[data-testid="rsv-node"][data-sid="n-de-fra"]');
  const second = d.locator('[data-testid="rsv-node"][data-sid="n-nl-ams2"]');
  await expect(first).toHaveAttribute("data-in-use", "1", { timeout: 10_000 });   // reserve 1 first - never by speed
  await expect(first.getByTestId("rsv-in-use")).toHaveText("активен");
  await expect(second).toHaveAttribute("data-in-use", "0");
  await expect(d.locator('[data-testid="hop-card"][data-hop="2"]').getByTestId("hop-rsv-carrier")).toHaveAttribute("data-carrier", "1");
  const tot = d.getByTestId("chain-total-rsv");
  await expect(tot).toHaveCount(1);
  await expect(tot).toHaveAttribute("data-sid", "n-de-fra");
  await expect(tot).toContainText("через резерв «DE Frankfurt · Hetzner» (выход)");
  expect(errs).toEqual([]);
});

// «Резервный узел» as the reserve service chain (its card, detail, "@reserve" at a level): ui.reservechain.spec.ts
