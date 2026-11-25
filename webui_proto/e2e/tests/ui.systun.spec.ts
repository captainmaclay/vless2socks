import { expect, test } from "@playwright/test";
import { L, open, selectChain, watchConsole } from "./helpers";

// The main node (System TUN, build/system_tun_brief.md) in mock mode: always first, a plaque "Главный узел · TUN · :<port>",
// cannot be deleted, ⚙ switch + service socket port with conflict errors, dim card with a link when switched off.

test("main node: first in the list, plaque, not selected by default", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  const first = L(page).rows().first();
  await expect(first).toHaveAttribute("data-chain", "chain-0");
  await expect(first).toHaveAttribute("data-systun", "on");
  await expect(first.getByTestId("systun-plaque")).toContainText("Главный узел · TUN · :1888");
  await expect(first.getByTestId("systun-onoff")).toHaveText("вкл");
  await expect(first.getByTestId("systun-current")).toContainText("сейчас: NL Amsterdam");
  await expect(L(page).detailName()).not.toHaveText("Главный узел");          // the default pick is an ordinary chain
  expect(errs).toEqual([]);
});

test("main node: opens and edits as a chain, delete is off", async ({ page }) => {
  await open(page);
  await selectChain(page, "chain-0");
  await expect(L(page).detailName()).toHaveText("Главный узел");
  await expect(L(page).detail().getByTestId("systun-plaque")).toBeVisible();
  await expect(page.getByTestId("btn-list-delete")).toBeDisabled();
  await page.getByTestId("btn-chain-menu").click();
  await expect(page.getByTestId("menu-delete")).toHaveAttribute("data-disabled", "");
  await expect(page.getByTestId("menu-delete")).toContainText("выключите его в настройках");
  await page.keyboard.press("Escape");
  // hops are editable as in any chain: rename works
  await L(page).detailName().dblclick();
  await L(page).renameInput().fill("Главный узел E2E");
  await L(page).renameSave().click();
  await expect(L(page).row("chain-0")).toContainText("Главный узел E2E");
});

test("⚙ main node: switch off -> dim card + link, port errors, port saved", async ({ page }) => {
  await open(page);
  await page.getByTestId("btn-settings").click();
  const sec = page.getByTestId("systun-section");
  await expect(sec).toBeVisible();
  await expect(sec).toContainText("Главный узел — TUN на всю систему");
  await expect(page.getByTestId("systun-hint")).toContainText("прав администратора");
  await expect(page.getByTestId("systun-hint")).toContainText("Весь трафик");
  await expect(page.getByTestId("systun-tun-name")).toHaveText("Адаптер TUN: v2s-system");
  // bad / taken ports
  const port = page.getByTestId("systun-port");
  await port.fill("80");
  await expect(page.getByTestId("systun-port-error")).toContainText("1024–55535");
  await expect(page.getByTestId("systun-port-save")).toBeDisabled();
  await port.fill("1081");
  await page.getByTestId("systun-port-save").click();
  await expect(page.getByTestId("systun-port-error")).toContainText("занят узлом");
  await port.fill("9910");
  await page.getByTestId("systun-port-save").click();
  await expect(page.getByTestId("systun-port-error")).toContainText("Telegram");
  await port.fill("1902");
  await page.getByTestId("systun-port-save").click();
  await expect(page.getByTestId("systun-port-error")).toContainText("занят цепочкой");
  await port.fill("1899");
  await page.getByTestId("systun-port-save").click();
  await expect(page.getByTestId("systun-port-error")).toHaveCount(0);
  await expect(L(page).row("chain-0").getByTestId("systun-plaque")).toContainText(":1899");
  // switch off
  await page.getByTestId("systun-switch").click();
  await expect(sec).toHaveAttribute("data-enabled", "0");
  await page.keyboard.press("Escape");
  const row = L(page).row("chain-0");
  await expect(row).toHaveAttribute("data-systun", "off");
  await expect(row.getByTestId("systun-onoff")).toHaveText("выкл");
  await expect(row).toHaveAttribute("data-state", "up");                     // off = no TUN: the chain stays warm
  await selectChain(page, "chain-0");
  await expect(page.getByTestId("systun-off-banner")).toBeVisible();
  await expect(page.getByTestId("systun-off-banner")).toContainText("держится наготове");
  await row.getByTestId("systun-open-settings").click();
  await expect(page.getByTestId("systun-section")).toBeVisible();
  await page.getByTestId("systun-switch").click();
  await expect(page.getByTestId("systun-section")).toHaveAttribute("data-enabled", "1");
  await page.keyboard.press("Escape");
  await expect(row).toHaveAttribute("data-systun", "on");
  await expect(row).toHaveAttribute("data-state", "up");                     // switched on over the running chain
});

// 17.11.2026: the main node is kept up (warm) while the option is off; its own switch on the card IS the setting -
// switching it on reuses the running chain (no restart, no "выключен в настройках" contradiction afterwards).
test("main node off: warm chain, its card switch turns the option on seamlessly", async ({ page }) => {
  await open(page, "?mock=1&systun=off");
  const row = L(page).row("chain-0");
  await expect(row).toHaveAttribute("data-systun", "off");
  await expect(row).toHaveAttribute("data-state", "up");
  await selectChain(page, "chain-0");
  await expect(page.getByTestId("systun-off-banner")).toContainText("держится наготове");
  const sw = page.getByTestId("switch-auto");
  await expect(sw).toHaveAttribute("data-state", "unchecked");
  await sw.click();
  await expect(page.getByTestId("systun-off-banner")).toHaveCount(0);
  await expect(row).toHaveAttribute("data-systun", "on");
  await expect(row).toHaveAttribute("data-state", "up");
  await page.getByTestId("btn-settings").click();
  await expect(page.getByTestId("systun-section")).toHaveAttribute("data-enabled", "1");
});

test("main node not created yet: placeholder card with a link to ⚙", async ({ page }) => {
  await open(page, "?mock=1&systun=none");
  const card = page.getByTestId("systun-card");
  await expect(card).toBeVisible();
  await expect(card).toContainText("ещё не создан");
  await expect(card.getByTestId("systun-onoff")).toHaveText("выкл");
  await expect(L(page).rows().first()).not.toHaveAttribute("data-chain", "chain-0");
  await card.getByTestId("systun-open-settings").click();
  await expect(page.getByTestId("systun-section")).toBeVisible();
});

test("chain «Напрямую, мимо TUN»: menu switch, ↗ mark, note while off, whitelist in ⚙", async ({ page }) => {
  await open(page, "?mock=1&systun=off");
  await selectChain(page, "chain-2");
  await expect(L(page).row("chain-2").getByTestId("chain-direct")).toHaveCount(0);
  await page.getByTestId("btn-chain-menu").click();
  await expect(page.getByTestId("menu-tun-bypass")).toContainText("Напрямую, мимо TUN");
  await expect(page.getByTestId("menu-tun-bypass-note")).toHaveText("действует при включённом главном узле TUN");
  await page.getByTestId("menu-tun-bypass").click();
  await expect(L(page).row("chain-2").getByTestId("chain-direct")).toBeVisible();
  await expect(page.getByTestId("chain-detail-direct")).toContainText("действует при включённом главном узле TUN");
  // the main node: the switch is off (always directly)
  await selectChain(page, "chain-0");
  await page.getByTestId("btn-chain-menu").click();
  await expect(page.getByTestId("menu-tun-bypass")).toHaveAttribute("data-disabled", "");
  await expect(page.getByTestId("menu-tun-bypass")).toContainText("главный узел всегда идёт напрямую");
  await page.keyboard.press("Escape");
  // ⚙: the whitelist - main node, chains, nodes with their sockets
  await page.getByTestId("btn-settings").click();
  await expect(page.getByTestId("systun-direct")).toContainText("Идут напрямую (белый список)");
  await expect(page.locator('[data-testid="systun-direct-row"][data-kind="main"]')).toContainText(":1888");
  await expect(page.locator('[data-testid="systun-direct-row"][data-id="chain-2"]')).toContainText(":1902");
  await expect(page.locator('[data-testid="systun-direct-row"][data-id="chain-3"]')).toBeVisible();
  await expect(page.locator('[data-testid="systun-direct-row"][data-kind="node"][data-id="n-tr-ist"]')).toContainText(":1091");
});

// The direct set of the main node ("Главный узел - прямые", build/system_tun_direct_api.md): hop 1 is picked only from it.
test("⚙ direct set: members with mode and probe result, «Обновить прямые» probes and refills", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await page.getByTestId("btn-settings").click();
  const set = page.getByTestId("systun-set");
  await expect(set).toContainText("Работают напрямую (набор главного узла)");
  const row = (sid: string) => page.locator(`[data-testid="systun-set-row"][data-sid="${sid}"]`);
  await expect(page.getByTestId("systun-set-row")).toHaveCount(3);
  await expect(row("n-nl-ams1")).toHaveAttribute("data-mode", "auto");
  await expect(row("n-nl-ams1")).toContainText("NL Amsterdam · Aeza");
  await expect(row("n-nl-ams1")).toContainText("185.184.195.70:443");
  await expect(row("n-nl-ams1").getByTestId("systun-set-mode")).toHaveText("авто");
  await expect(row("n-nl-ams1").getByTestId("systun-set-result")).toHaveText("ок · 44 мс");
  await expect(row("n-kz-ala")).toHaveAttribute("data-mode", "manual");
  await expect(row("n-kz-ala").getByTestId("systun-set-mode")).toHaveText("вручную");
  await expect(row("n-kz-ala").getByTestId("systun-set-result")).toHaveText("не проверялся");
  await expect(page.getByTestId("systun-set-checked")).toContainText("Последняя проверка: 16.11");
  await expect(page.getByTestId("systun-set-alive")).toHaveText("отвечают 2 из 3");
  await expect(page.getByTestId("systun-set-error")).toHaveCount(0);
  await expect(page.getByTestId("systun-set-warning")).toHaveCount(0);
  // the probe: the button is off with an indicator, then the set is refilled (GET polled every 2 s)
  const btn = page.getByTestId("systun-set-refresh");
  await expect(btn).toHaveText("Обновить прямые");
  await btn.click();
  await expect(set).toHaveAttribute("data-probing", "1");
  await expect(btn).toBeDisabled();
  await expect(page.getByTestId("systun-set-probing")).toContainText("Идёт проверка");
  await expect(set).toHaveAttribute("data-probing", "0", { timeout: 10_000 });
  await expect(btn).toBeEnabled();
  await expect(page.getByTestId("systun-set-row")).toHaveCount(5);
  await expect(row("n-nl-ams2")).toHaveAttribute("data-mode", "auto");
  await expect(row("n-nl-ams2").getByTestId("systun-set-result")).toHaveText("ок · 187 мс");
  // a manual member that failed the probe stays in the set
  await expect(row("n-kz-ala")).toHaveAttribute("data-ok", "fail");
  await expect(row("n-kz-ala").getByTestId("systun-set-result")).toHaveText("не отвечает");
  await expect(page.getByTestId("systun-set-alive")).toHaveText("отвечают 4 из 5");
  await expect(page.getByTestId("systun-set-checked")).toBeVisible();
  expect(errs).toEqual([]);
});

test("⚙ direct set: add a proxy by hand, remove members", async ({ page }) => {
  await open(page);
  await page.getByTestId("btn-settings").click();
  const row = (sid: string) => page.locator(`[data-testid="systun-set-row"][data-sid="${sid}"]`);
  const pick = page.getByTestId("systun-set-pick");
  await expect(page.getByTestId("systun-set-add")).toBeDisabled();
  // only VLESS proxies outside the set are offered
  await expect(pick.locator("option")).toHaveCount(1 + 4);
  await expect(pick.locator('option[value="n-fi-hel"]')).toHaveCount(0);
  await expect(pick.locator('option[value="n-nl-ams1"]')).toHaveCount(0);
  await pick.selectOption("n-ch-zrh");
  await page.getByTestId("systun-set-add").click();
  await expect(row("n-ch-zrh")).toHaveAttribute("data-mode", "manual");
  await expect(row("n-ch-zrh")).toHaveAttribute("data-ok", "unknown");
  await expect(pick.locator('option[value="n-ch-zrh"]')).toHaveCount(0);
  await expect(page.getByTestId("systun-set-row")).toHaveCount(4);
  await row("n-de-fra").getByTestId("systun-set-remove").click();
  await expect(row("n-de-fra")).toHaveCount(0);
  await expect(pick.locator('option[value="n-de-fra"]')).toHaveCount(1);
  await expect(page.getByTestId("systun-set-row")).toHaveCount(3);
});

test("⚙ direct set: one alive proxy -> warning; empty set -> error «нет узлов, работающих напрямую»", async ({ page }) => {
  await open(page, "?mock=1&direct=one");
  await page.getByTestId("btn-settings").click();
  await expect(page.getByTestId("systun-set-warning")).toHaveText("в наборе прямых только один рабочий узел - у главного узла нет резерва");
  await expect(page.getByTestId("systun-set-error")).toHaveCount(0);
  // the last member removed by the user: the error, no list
  for (const sid of ["n-nl-ams1", "n-kz-ala"]) {
    await page.locator(`[data-testid="systun-set-row"][data-sid="${sid}"]`).getByTestId("systun-set-remove").click();
    await expect(page.locator(`[data-testid="systun-set-row"][data-sid="${sid}"]`)).toHaveCount(0);
  }
  await expect(page.getByTestId("systun-set-error")).toHaveText("нет узлов, работающих напрямую");
  await expect(page.getByTestId("systun-set-warning")).toHaveCount(0);

  await open(page, "?mock=1&direct=empty");
  await page.getByTestId("btn-settings").click();
  await expect(page.getByTestId("systun-set")).toHaveAttribute("data-count", "0");
  await expect(page.getByTestId("systun-set-error")).toHaveText("нет узлов, работающих напрямую");
  await expect(page.getByTestId("systun-set-list")).toHaveCount(0);
  await expect(page.getByTestId("systun-set-checked")).toHaveText("Проверки ещё не было");
  // a probe finds the proxies working directly: the error goes away
  await page.getByTestId("systun-set-refresh").click();
  await expect(page.getByTestId("systun-set-row")).toHaveCount(4, { timeout: 10_000 });
  await expect(page.getByTestId("systun-set-error")).toHaveCount(0);
});

// "Главный узел" as the first link of a chain (Chain.via_main, 17.11.2026): shown only when hop 1 dials through the TUN.
test("topology: the main node before hop 1 when the chain goes through it; down -> warning; click opens it", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await selectChain(page, "chain-2");                                     // hop 1 LV Riga: not a direct node
  const via = L(page).detail().getByTestId("via-main");
  await expect(via).toBeVisible();
  await expect(via).toHaveAttribute("data-state", "up");
  await expect(via).toContainText("Главный узел");
  await expect(via).toContainText("TUN");
  await expect(via.getByTestId("via-main-current")).toContainText("выход: NL Amsterdam");
  await expect(via.getByTestId("via-main-down")).toHaveCount(0);
  const first = L(page).detail().locator('[data-testid="hop-card"][data-hop="0"]');
  const [a, b] = [await via.boundingBox(), await first.boundingBox()];
  expect(a && b && a.x < b.x).toBeTruthy();                                // first link, before hop 1
  // hop 1 KZ Almaty is only a member of the direct set, not a hop of the main node -> still through it (17.11.2026)
  await selectChain(page, "chain-1");
  await expect(L(page).detail().getByTestId("via-main")).toBeVisible();
  // "↗ мимо TUN" / the main node itself -> not shown
  await selectChain(page, "chain-3");
  await expect(L(page).detail().getByTestId("via-main")).toHaveCount(0);
  await selectChain(page, "chain-0");
  await expect(L(page).detail().getByTestId("via-main")).toHaveCount(0);
  // the main node stops -> the link shows that the chain may not work
  await page.getByTestId("btn-stop").click();
  await selectChain(page, "chain-2");
  await expect(via).toHaveAttribute("data-state", "down");
  await expect(via.getByTestId("via-main-down")).toContainText("главный узел не работает");
  // a click opens the main node
  await via.click();
  await expect(L(page).detailName()).toHaveText("Главный узел");
  // "↗ мимо TUN" on the chain -> the link goes away
  await selectChain(page, "chain-2");
  await page.getByTestId("btn-chain-menu").click();
  await page.getByTestId("menu-tun-bypass").click();
  await expect(L(page).detail().getByTestId("via-main")).toHaveCount(0);
  expect(errs).toEqual([]);
});

test("topology: the main node switched off -> no main node link", async ({ page }) => {
  await open(page, "?mock=1&systun=off");
  await selectChain(page, "chain-2");
  await expect(L(page).detail().locator('[data-testid="hop-card"]').first()).toBeVisible();
  await expect(L(page).detail().getByTestId("via-main")).toHaveCount(0);
});

// "Through Главный TUN": a service On-Bridge chain goes through the main node by default; turning the header switch
// off sends it straight to the bridge (tun_bypass) - the main node leaves its graph and comes back when switched on.
test("On-Bridge chain: main node on its graph; «Through Главный TUN» hides it and back; ↗ прямой in the list", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await selectChain(page, "chain-4");
  const via = L(page).detail().getByTestId("via-main");
  await expect(via).toBeVisible();
  await expect(via).toContainText("Главный узел");
  const tm = page.getByTestId("through-main");
  await expect(tm).toContainText("Through Главный TUN");
  await expect(tm).toHaveAttribute("data-on", "1");
  await tm.hover();
  await expect(page.getByRole("tooltip").first()).toContainText("Главный узел (System TUN) становится первым звеном перед цепочкой");
  await page.getByTestId("switch-through-main").click();
  await expect(tm).toHaveAttribute("data-on", "0");
  await expect(via).toHaveCount(0);
  await expect(L(page).row("chain-4").getByTestId("chain-direct")).toContainText("прямой");
  await expect(page.getByTestId("chain-detail-direct")).toBeVisible();
  // the same setting as the ⋯ menu item
  await page.getByTestId("btn-chain-menu").click();
  await expect(page.getByTestId("menu-tun-bypass")).toHaveAttribute("data-state", "checked");
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("menu-tun-bypass")).toBeHidden();
  await page.getByTestId("switch-through-main").click();
  await expect(tm).toHaveAttribute("data-on", "1");
  await expect(via).toBeVisible();
  await expect(L(page).row("chain-4").getByTestId("chain-direct")).toHaveCount(0);
  // the main node itself: neither through-main nor parallel-main is shown
  await selectChain(page, "chain-0");
  await expect(page.getByTestId("through-main")).toHaveCount(0);
  await expect(page.getByTestId("parallel-main")).toHaveCount(0);
  expect(errs).toEqual([]);
});

test("On-Bridge chain: main node switched off -> no main node on the graph, both toggles visible (off)", async ({ page }) => {
  await open(page, "?mock=1&systun=off");
  await selectChain(page, "chain-4");
  await expect(L(page).detail().locator('[data-testid="hop-card"]').first()).toBeVisible();
  await expect(L(page).detail().getByTestId("via-main")).toHaveCount(0);
  await expect(page.getByTestId("through-main")).toHaveAttribute("data-on", "0");
  await expect(page.getByTestId("parallel-main")).toHaveAttribute("data-on", "0");
});
