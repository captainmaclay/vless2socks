import { expect, test, type Page } from "@playwright/test";

/** "Моды -> Приложения" (#/mods/apps): the web view of the mod «Приложения» over the SANDBOX backend
 * (main_ui/sandbox/mod_apps.py: Приложение1 - Discord (chain + VLESS + WireGuard), Telegram; Приложение2 - Steam). */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

async function open(page: Page, hash = "#/mods/apps") {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  await page.goto(`/main${hash}`);
  await expect(page.getByTestId("mods-section-apps")).toBeVisible();
  return errs;
}
const yes = (page: Page) => page.getByTestId("apps-dlg-yes").click();
const state = async (page: Page) => (await page.request.get("/api/main/mod/apps/state")).json();

test("apps: header (Watcher, TUN, rights), instances, programs, subgroups; no errors", async ({ page }) => {
  const errs = await open(page);
  await expect(page.getByTestId("mods-tab-apps")).toHaveAttribute("data-active", "true");
  await expect(page.getByTestId("apps-watcher")).toHaveText("Watcher: вкл");
  await expect(page.getByTestId("apps-tun")).toHaveText("TUN: работает");
  await expect(page.getByTestId("apps-tun-info")).toContainText("Приложение1 › Discord");
  await expect(page.getByTestId("apps-task")).toHaveAttribute("data-task", "ok");
  await expect(page.getByTestId("apps-inst-name-i1")).toHaveText("Приложение1");
  await expect(page.getByTestId("apps-app-sys-discord1")).toHaveText("discord1");
  await expect(page.getByTestId("apps-app-exe-discord1")).toHaveText("Discord.exe");
  await expect(page.getByTestId("apps-sub-key-discord1.vless")).toBeVisible();
  await expect(page.getByTestId("apps-item-discord1.vless-Proxy-1")).toContainText("NL Amsterdam VLESS");
  await expect(page.getByTestId("apps-item-discord1.chain-chain-1")).toContainText("discord.wireguard");
  await expect(page.getByTestId("apps-inst-auto-i2")).toHaveAttribute("data-state", "unchecked");
  await expect(page.getByTestId("apps-mode")).toHaveText("песочница");
  expect(errs).toEqual([]);
});

test("apps: Watcher off / on; without the task turning it on asks to install it", async ({ page, request }) => {
  await open(page);
  await page.getByTestId("apps-watcher").click();
  await expect(page.getByTestId("apps-watcher")).toHaveText("Watcher: выкл");
  await expect(page.getByTestId("apps-tun")).toHaveText("TUN: выключен");
  await expect(page.getByTestId("apps-tun-info")).toHaveText("Watcher выключен");
  expect((await state(page)).watcher).toBe(false);
  await request.post("/api/main/mod/apps/_sandbox", { data: { task: "missing" } });
  await page.getByTestId("apps-refresh").click();
  await expect(page.getByTestId("apps-task")).toHaveAttribute("data-task", "missing");
  await expect(page.getByTestId("apps-task-install")).toBeVisible();
  await page.getByTestId("apps-watcher").click();
  await expect(page.getByTestId("apps-dlg-confirm")).toContainText("Установить задачу");
  await yes(page);
  await expect(page.getByTestId("apps-watcher")).toHaveText("Watcher: вкл");
  await expect(page.getByTestId("apps-task")).toHaveAttribute("data-task", "ok");
  await expect(page.getByTestId("apps-tun")).toHaveText("TUN: работает");
});

test("apps: rights - remove (asked) and install the scheduler task", async ({ page }) => {
  await open(page);
  await page.getByTestId("apps-task-remove").click();
  await expect(page.getByTestId("apps-dlg-confirm")).toContainText("Удалить задачу планировщика?");
  await page.getByTestId("apps-dlg-no").click();
  await expect(page.getByTestId("apps-task")).toHaveAttribute("data-task", "ok");
  await page.getByTestId("apps-task-remove").click();
  await yes(page);
  await expect(page.getByTestId("apps-task")).toHaveAttribute("data-task", "missing");
  await expect(page.getByTestId("apps-task")).toContainText("каждый подъём TUN спросит UAC");
  await page.getByTestId("apps-task-install").click();
  await expect(page.getByTestId("apps-task")).toHaveAttribute("data-task", "ok");
  await expect(page.getByTestId("apps-status")).toHaveText("Задача планировщика установлена");
});

test("apps: instance add / rename inline / auto / delete (asked)", async ({ page }) => {
  await open(page);
  await page.getByTestId("apps-add-instance").click();
  await expect(page.locator('[data-testid^="apps-inst-name-"]:not([data-testid$="-edit"])')).toHaveCount(3);
  const st = await state(page);
  const iid = st.instances[2].id as string;
  await expect(page.getByTestId(`apps-inst-${iid}`)).toContainText("нет программ");
  await page.getByTestId(`apps-inst-name-${iid}`).dblclick();
  await page.getByTestId(`apps-inst-name-${iid}-input`).fill("Игры");
  await page.getByTestId(`apps-inst-name-${iid}-input`).press("Enter");
  await expect(page.getByTestId(`apps-inst-name-${iid}`)).toHaveText("Игры");
  await page.getByTestId(`apps-inst-name-${iid}-edit`).click();
  await page.getByTestId(`apps-inst-name-${iid}-input`).fill("Не то");
  await page.getByTestId(`apps-inst-name-${iid}-input`).press("Escape");
  await expect(page.getByTestId(`apps-inst-name-${iid}`)).toHaveText("Игры");
  await page.getByTestId("apps-inst-auto-i2").click();
  await expect(page.getByTestId("apps-inst-auto-i2")).toHaveAttribute("data-state", "checked");
  expect((await state(page)).instances[1].auto).toBe(true);
  await page.getByTestId(`apps-inst-del-${iid}`).click();
  await expect(page.getByTestId("apps-dlg-confirm")).toContainText("Удалить «Игры» со всеми программами?");
  await yes(page);
  await expect(page.getByTestId(`apps-inst-${iid}`)).toHaveCount(0);
});

test("apps: program typed / from a file, rename, duplicate .exe warning, delete (asked)", async ({ page }) => {
  await open(page);
  await page.getByTestId("apps-inst-add-i2").click();
  await page.getByTestId("apps-inst-add-i2-typed").click();
  await page.getByTestId("apps-prompt-input").fill("Firefox.exe");
  await page.getByTestId("apps-prompt-ok").click();
  await expect(page.getByTestId("apps-app-firefox1")).toBeVisible();
  await page.getByTestId("apps-inst-add-i2-file").setInputFiles({ name: "Discord.exe", mimeType: "application/octet-stream", buffer: Buffer.from("MZ") });
  await expect(page.getByTestId("apps-app-discord2")).toBeVisible();
  await expect(page.getByTestId("apps-app-dup-discord2")).toContainText("Discord.exe есть и в другом приложении (discord1)");
  await expect(page.getByTestId("apps-app-dup-discord1")).toContainText("discord2");
  await page.getByTestId("apps-app-name-firefox1").dblclick();
  await page.getByTestId("apps-app-name-firefox1-input").fill("Браузер");
  await page.getByTestId("apps-app-name-firefox1-input").press("Enter");
  await expect(page.getByTestId("apps-app-name-firefox1")).toHaveText("Браузер");
  await page.getByTestId("apps-app-del-discord2").click();
  await expect(page.getByTestId("apps-dlg-confirm")).toContainText("Удалить программу «Discord» (Discord.exe)?");
  await yes(page);
  await expect(page.getByTestId("apps-app-discord2")).toHaveCount(0);
  await expect(page.getByTestId("apps-app-dup-discord1")).toHaveCount(0);
});

test("apps: subgroup - type, picker (search, suggestions, filters, order), move, remove", async ({ page }) => {
  await open(page);
  await page.getByTestId("apps-addsub-steam1").click();
  await page.getByTestId("apps-addsub-steam1-vless").click();
  await expect(page.getByTestId("apps-pending-steam1")).toContainText("Тип: VLESS");
  await page.getByTestId("apps-pending-pick-steam1").click();
  const dlg = page.getByTestId("apps-dlg-proxies");
  await expect(dlg).toContainText("Выбор прокси: VLESS - Steam (steam1.vless)");
  await expect(dlg.locator('[data-testid^="apps-pick-row-"]')).toHaveCount(4);      // VLESS only
  await page.getByTestId("apps-pick-search").fill("ams");
  await expect(page.getByTestId("apps-suggest-item")).toHaveText(["NL Amsterdam VLESS"]);
  await page.getByTestId("apps-pick-search").press("Enter");
  await expect(page.getByTestId("apps-pick-search")).toHaveValue("NL Amsterdam VLESS");
  await expect(dlg.locator('[data-testid^="apps-pick-row-"]')).toHaveCount(1);
  await page.getByTestId("apps-pick-check-Proxy-1").check();
  await page.getByTestId("apps-pick-search").fill("");
  await page.getByTestId("apps-pick-group").selectOption("g2");
  await expect(dlg.locator('[data-testid^="apps-pick-row-"]')).toHaveCount(2);      // chosen + FI (g2)
  await page.getByTestId("apps-pick-check-Proxy-3").check();
  await page.getByTestId("apps-pick-group").selectOption("");
  await page.getByTestId("apps-pick-ws").selectOption("ws1");
  await expect(page.getByTestId("apps-pick-row-Proxy-2")).toHaveCount(0);
  await page.getByTestId("apps-pick-up-Proxy-3").click();
  await expect(page.getByTestId("apps-pick-count")).toHaveText("Выбрано: 2");
  await page.getByTestId("apps-pick-ok").click();
  await expect(page.getByTestId("apps-item-steam1.vless-Proxy-3")).toBeVisible();
  let app = (await state(page)).instances[1].apps[0];
  expect(app.subs[0].items.map((x: { id: string }) => x.id)).toEqual(["Proxy-3", "Proxy-1"]);
  // a second subgroup, then the order of the fallback
  await page.getByTestId("apps-addsub-steam1").click();
  await page.getByTestId("apps-addsub-steam1-socks5").click();
  await page.getByTestId("apps-pending-pick-steam1").click();
  await page.getByTestId("apps-pick-check-Proxy-6").check();
  await page.getByTestId("apps-pick-ok").click();
  await expect(page.getByTestId("apps-sub-steam1.socks5")).toBeVisible();
  await page.getByTestId("apps-sub-up-steam1.socks5").click();
  await expect.poll(async () => (await state(page)).instances[1].apps[0].subs.map((s: { proto: string }) => s.proto)).toEqual(["socks5", "vless"]);
  await page.getByTestId("apps-sub-rm-steam1.socks5").click();
  await expect(page.getByTestId("apps-dlg-confirm")).toContainText("Удалить подгруппу SOCKS5 у «Steam»?");
  await yes(page);
  await expect(page.getByTestId("apps-sub-steam1.socks5")).toHaveCount(0);
  app = (await state(page)).instances[1].apps[0];
  expect(app.subs.map((s: { proto: string }) => s.proto)).toEqual(["vless"]);
  // a pending type cancelled
  await page.getByTestId("apps-addsub-steam1").click();
  await page.getByTestId("apps-addsub-steam1-openvpn").click();
  await page.getByTestId("apps-pending-cancel-steam1").click();
  await expect(page.getByTestId("apps-pending-steam1")).toHaveCount(0);
});

test("apps: draft chain of Telegram - the exit on the right creates it; hop menu replace / move / remove", async ({ page }) => {
  await open(page);
  await page.getByTestId("apps-app-chain-telegram1").click();
  const ed = page.getByTestId("apps-chain-editor-telegram1");
  await expect(ed).toHaveAttribute("data-draft", "true");
  await expect(page.getByTestId("apps-chain-hint-telegram1")).toContainText("Выберите выход справа");
  await expect(ed.getByTestId("apps-hop-title")).toHaveText(["Telegram · VLESS"]);
  await ed.getByTestId("apps-chain-add-right").click();
  const hop = page.getByTestId("apps-dlg-hop");
  await expect(hop).toContainText("Звено цепочки: выход - Telegram");
  await expect(hop.locator('[data-blocked="true"]').first()).toBeVisible();          // grayed with the reason
  await page.getByTestId("apps-hop-proto").selectOption("amneziawg");
  await page.getByTestId("apps-hop-row-proxy:Proxy-5").click();
  await expect(page.getByTestId("apps-status")).toHaveText(/Цепочка .* создана, стоит первой в резерве "Telegram"/);
  await expect(ed).not.toHaveAttribute("data-draft", "true");
  await expect(page.getByTestId("apps-sub-telegram1.chain")).toBeVisible();
  const subs = (await state(page)).instances[0].apps[1].subs.map((s: { proto: string }) => s.proto);
  expect(subs[0]).toBe("chain");                                                       // first in the fallback
  // replace the exit through the hop menu
  await ed.getByTestId("apps-hop-menu-1").click();
  await page.getByTestId("apps-hop-menu-replace").click();
  await page.getByTestId("apps-hop-row-proxy:Proxy-4").click();
  await expect(ed.getByTestId("apps-hop-title")).toHaveText(["Telegram · VLESS", "US WireGuard"]);
  // a new hop on the right, moved left, removed
  await ed.getByTestId("apps-chain-add-right").click();
  await page.getByTestId("apps-hop-row-proxy:Proxy-6").click();
  await expect(ed.getByTestId("apps-hop-title")).toHaveCount(3);
  await ed.getByTestId("apps-hop-menu-2").click();
  await page.getByTestId("apps-hop-menu-left").click();
  await expect(ed.getByTestId("apps-hop-title")).toHaveText(["Telegram · VLESS", "SOCKS local", "US WireGuard"]);
  await ed.getByTestId("apps-hop-menu-1").click();
  await page.getByTestId("apps-hop-menu-remove").click();
  await expect(ed.getByTestId("apps-hop-title")).toHaveText(["Telegram · VLESS", "US WireGuard"]);
  // rename (shared with the mod chains), collapse
  await ed.getByTestId("apps-chain-name").dblclick();
  await page.getByTestId("apps-prompt-input").fill("TG выход");
  await page.getByTestId("apps-prompt-ok").click();
  await expect(ed.getByTestId("apps-chain-name")).toHaveText("⛓ TG выход");
  await page.getByTestId("apps-chain-hide-telegram1").click();
  await expect(ed).toHaveCount(0);
});

test("apps: chooser - an assembled chain, a service On-Bridge one gives a copy", async ({ page }) => {
  await open(page);
  await page.getByTestId("apps-app-chain-telegram1").click();
  await page.getByTestId("apps-chain-choose-telegram1").click();
  const dlg = page.getByTestId("apps-dlg-chooser");
  await expect(dlg.locator('[data-testid^="apps-chooser-card-"]')).toHaveCount(3);
  await expect(page.getByTestId("apps-chooser-count")).toContainText("Цепочек: 3 из 3");
  await expect(page.getByTestId("apps-chooser-card-chain-3")).toContainText("будет создана копия");
  await page.getByTestId("apps-chooser-search").fill("KZ");
  await expect(dlg.locator('[data-testid^="apps-chooser-card-"]')).toHaveCount(1);
  await page.getByTestId("apps-chooser-card-chain-2").click();
  await page.getByTestId("apps-chooser-ok").click();
  await expect(page.getByTestId("apps-status")).toHaveText('Цепочка DE → KZ стоит первой в резерве "Telegram"');
  await expect(page.getByTestId("apps-chain-editor-telegram1").getByTestId("apps-chain-name")).toHaveText("⛓ DE → KZ");
  // "Другая ▾": the service chain -> its copy for the application
  await page.getByTestId("apps-chain-choose-telegram1").click();
  await expect(page.getByTestId("apps-chooser-card-chain-2")).toContainText("✓ сейчас у приложения");
  await page.getByTestId("apps-chooser-card-chain-3").dblclick();
  await expect(page.getByTestId("apps-status")).toHaveText(/Создана копия служебной цепочки/);
  const app = (await state(page)).instances[0].apps[1];
  expect(app.chain.service).toBe(false);
  expect(app.chain.name).toContain("Telegram ·");
});

test("apps: hop menu - reserve asks about the running nodes, fast, favorites of a hop", async ({ page }) => {
  await open(page);
  await page.getByTestId("apps-app-chain-discord1").click();
  const ed = page.getByTestId("apps-chain-editor-discord1");
  await ed.getByTestId("apps-hop-menu-1").click();
  await expect(page.getByTestId("apps-hop-set-own")).toBeVisible();
  await page.getByTestId("apps-hop-reserve").click();
  await expect(page.getByTestId("apps-dlg-confirm")).toContainText("Резерв остановит запущенные узлы");
  await expect(page.getByTestId("apps-dlg-confirm")).toContainText("US WireGuard :1084");
  await yes(page);
  await expect(page.getByTestId("apps-status")).toHaveText("Звено держит резерв (узлы пула остановлены)");
  await expect(ed.getByTestId("apps-hop-1")).toContainText("🛡");
  await ed.getByTestId("apps-hop-menu-1").click();
  await page.getByTestId("apps-hop-fast").click();
  await expect(page.getByTestId("apps-status")).toHaveText("Звено берет самый быстрый по пингу");
  await expect(ed.getByTestId("apps-hop-1")).toContainText("⚡");
});

test("apps: «⚡ Из избранного…» wizard creates a chain (existing VLESS set + a new exit set)", async ({ page }) => {
  await open(page);
  await page.getByTestId("apps-app-chain-steam1").click();
  await expect(page.getByTestId("apps-chain-hint-steam1")).toContainText("Сначала bridge1 слева");
  await page.getByTestId("apps-chain-fav-steam1").click();
  const step = page.getByTestId("apps-dlg-step");
  await expect(step).toContainText("шаг 1 из 2");
  await page.getByTestId("apps-step-set-1").check();
  await page.getByTestId("apps-step-next").click();
  await expect(step).toContainText("шаг 2 из 2");
  await page.getByTestId("apps-step-new").click();
  const set = page.getByTestId("apps-dlg-set");
  await expect(page.getByTestId("apps-set-check-Proxy-4")).toBeDisabled();             // in a subgroup: not reserved
  await page.getByTestId("apps-set-name").fill("Мои выходы");
  await page.getByTestId("apps-set-check-Proxy-5").check();
  await page.getByTestId("apps-set-ok").click();
  await expect(set).toHaveCount(0);
  await expect(page.getByTestId("apps-status")).toHaveText(/создана из избранного, стоит первой в резерве "Steam"/);
  const app = (await state(page)).instances[1].apps[0];
  expect(app.chain.name).toBe("Steam · избранное");
  expect(app.chain.hops.map((h: { fast: boolean }) => h.fast)).toEqual([true, true]);
  expect(app.chain.hops[1].reserve).toBe(true);
  await expect(page.getByTestId("apps-chain-editor-steam1").getByTestId("apps-hop-1")).toContainText("★ Мои выходы");
});

test("apps: page «+ App.exe» of a chain - attach, detach (asked), back", async ({ page }) => {
  await open(page);
  await page.getByTestId("apps-app-chain-discord1").click();
  await page.getByTestId("apps-chain-capps-discord1").click();
  await expect(page).toHaveURL(/#\/mods\/apps\/chain\/chain-1$/);
  await expect(page.getByTestId("apps-capps-sub")).toContainText("порт 1900");
  await expect(page.getByTestId("apps-capps-row-discord1")).toContainText("Discord.exe");
  await page.getByTestId("apps-capps-add").click();
  await page.getByTestId("apps-capps-add-typed").click();
  await page.getByTestId("apps-prompt-input").fill("chrome.exe");
  await page.getByTestId("apps-prompt-ok").click();
  await expect(page.getByTestId("apps-capps-row-chrome1")).toBeVisible();
  await expect(page.getByTestId("apps-capps-sub")).toContainText("программ: 2");
  await page.getByTestId("apps-capps-detach-chrome1").click();
  await expect(page.getByTestId("apps-dlg-confirm")).toContainText("Отвязать «Chrome» от цепочки «discord.wireguard»?");
  await yes(page);
  await expect(page.getByTestId("apps-capps-row-chrome1")).toHaveCount(0);
  await page.getByTestId("apps-capps-reveal-discord1").click();
  await expect(page.getByText("песочница: проводник не открывается")).toBeVisible();
  await page.getByTestId("apps-capps-back").click();
  await expect(page.getByTestId("apps-header")).toBeVisible();
  await expect(page.getByTestId("apps-app-chrome1")).toBeVisible();                     // stays in Приложения
});

test("apps: traffic report, globes, journal, FOCUS route, update notice", async ({ page, request }) => {
  await open(page, "#/mods/apps/telegram1");
  await expect(page.getByTestId("apps-app-telegram1")).toHaveAttribute("data-lit", "true");
  await expect(page.getByTestId("apps-app-telegram1")).not.toHaveAttribute("data-lit", "true", { timeout: 8000 });
  await page.getByTestId("apps-app-traffic-discord1").click();
  await expect(page.getByTestId("apps-dlg-info")).toContainText("Трафик: Discord");
  await expect(page.getByTestId("apps-info-text")).toContainText("TCP: 3, UDP: 1");
  await page.getByTestId("apps-dlg-ok").click();
  const g = page.getByTestId("apps-item-globe-discord1.vless-Proxy-1");
  await g.click();
  await expect(g).toHaveAttribute("data-state", "ok");
  await expect(g).toHaveAttribute("data-state", "idle", { timeout: 5000 });
  await page.getByTestId("apps-task-remove").click();
  await yes(page);
  await page.getByTestId("apps-journal-open").click();
  await expect(page.getByTestId("apps-journal-line").first()).toContainText("Задача планировщика удалена");
  await page.getByTestId("apps-journal-close").click();
  await expect(page.getByTestId("apps-journal")).toHaveCount(0);
  await request.post("/api/main/mod/apps/_sandbox", { data: { code_stale: true } });
  await page.getByTestId("apps-refresh").click();
  await expect(page.getByTestId("apps-update")).toContainText("Код мода обновлён");
  await page.getByTestId("apps-update-now").click();
  await expect(page.getByTestId("apps-dlg-confirm")).toContainText("TUN приложений переподнимется");
  await yes(page);
  await expect(page.getByTestId("apps-update")).toHaveCount(0);
});

test("apps: 390 px - no horizontal scroll, header and the mini editor fit", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 860 });
  const errs = await open(page);
  await page.getByTestId("apps-app-chain-discord1").click();
  await expect(page.getByTestId("apps-chain-editor-discord1")).toBeVisible();
  const over = await page.getByTestId("mods-section-apps").evaluate((el) => el.scrollWidth - el.clientWidth);
  expect(over).toBeLessThanOrEqual(1);
  const box = await page.getByTestId("apps-watcher").boundingBox();
  expect(box && box.x + box.width).toBeLessThanOrEqual(390);
  expect(errs).toEqual([]);
});
