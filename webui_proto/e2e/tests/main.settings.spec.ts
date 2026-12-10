import { expect, test, type Page } from "@playwright/test";

/** Tabs "Настройки" + "Локализация", the header and the tray of the main window shell over the SANDBOX backend
 * (main_ui/sandbox/settings.py, sandbox/app.py). Scenarios: req_settings_misc.md 8.1 (2-10, 14, 16). */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

const opts = async (page: Page) => (await (await page.request.get("/api/main/options")).json());
const sw = (page: Page, id: string) => page.getByTestId(id);

async function openSettings(page: Page) {
  await page.goto("/main#/settings");
  await expect(page.getByTestId("settings-page")).toBeVisible();
  await expect(page.getByTestId("opt-start-port")).toBeVisible();
}

test("settings: every card O2-O10 + tray, applied badges, no errors", async ({ page }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  await openSettings(page);
  for (const id of ["opt-sp-pin-top", "opt-onbridge-migrate", "opt-geo-block", "opt-start-port",
    "opt-start-port-save", "opt-force-port", "opt-launch-startup", "opt-start-tray", "opt-reconnect", "opt-reconnect-reset",
    "opt-rot-vless", "opt-rot-awg", "opt-tg-port", "opt-tg-port-reset", "opt-tg-link", "tray-panel", "opt-footer"])
    await expect(page.getByTestId(id), id).toBeVisible();
  await expect(page.getByTestId("opt-aspect-lock")).toHaveCount(0);
  await expect(page.getByTestId("opt-webui-default")).toHaveCount(0);
  await expect(page.getByTestId("opt-start-tray").locator("xpath=ancestor::label").getByTestId("opt-applied")).toHaveAttribute("data-applied", "restart");
  await expect(page.getByTestId("tray-item-show")).toHaveCount(0);
  for (const id of ["mods", "launch_at_startup", "start_minimized_tray", "restart_services", "restart_telegram",
    "wsl_watchdog", "rs_wsl", "rs_work", "rs_system", "rs_telegram", "exit"])
    await expect(page.getByTestId(`tray-item-${id}`), id).toBeVisible();
  await expect(page.getByTestId("tray-icon")).toHaveAttribute("data-icon", /green|yellow|red/);
  await page.setViewportSize({ width: 390, height: 800 });
  const sc = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(sc).toBeLessThanOrEqual(1);
  expect(errs).toEqual([]);
});

test("settings: start port 1023 / abc -> error, 2000 -> saved and read back", async ({ page }) => {
  await openSettings(page);
  const inp = page.getByTestId("opt-start-port");
  const st = page.getByTestId("opt-start-port-status");
  for (const bad of ["1023", "abc"]) {
    await inp.fill(bad);
    await page.getByTestId("opt-start-port-save").click();
    await expect(st).toHaveText("Введите число 1024–55535");
    await expect(st).toHaveAttribute("data-tone", "err");
  }
  await inp.fill("2000");
  await inp.press("Enter");
  await expect(st).toHaveText("✅ Сохранено: 2000");
  expect((await opts(page)).values.proxy_start_port).toBe(2000);
});

test("settings: Telegram port 80 / busy / 9911 applying -> applied, reset, copy link", async ({ page }) => {
  await openSettings(page);
  const inp = page.getByTestId("opt-tg-port");
  const st = page.getByTestId("opt-tg-port-status");
  await inp.fill("80");
  await inp.press("Enter");
  await expect(st).toContainText("Введите порт 1024–65535");
  await inp.fill("9050");
  await inp.press("Enter");
  await expect(st).toContainText("Порт 9050 занят");
  await inp.fill("9911");
  await inp.press("Enter");
  await expect(st).toHaveText(/⏳ Применяю 9911|✅ Применено: 9911/);
  await expect(st).toHaveText("✅ Применено: 9911", { timeout: 8_000 });
  await expect(page.getByTestId("opt-tg-listen")).toContainText("127.0.0.1:9911");
  await page.getByTestId("opt-tg-port-reset").click();
  await expect(inp).toHaveValue("9910");
  await expect(st).toHaveText("✅ Применено: 9910", { timeout: 8_000 });
  await page.getByTestId("opt-tg-link").click();
  await expect(page.getByText("Ссылка для Telegram скопирована: tg://socks?server=127.0.0.1&port=9910")).toBeVisible();
});

test("settings: reconnect intervals kept as text, parsed [5,7]; reset -> default", async ({ page }) => {
  await openSettings(page);
  const inp = page.getByTestId("opt-reconnect");
  await inp.fill("5, x, 7");
  await inp.press("Enter");
  await expect(page.getByTestId("opt-reconnect-parsed")).toHaveAttribute("data-parsed", "5,7");
  const o = await opts(page);
  expect(o.values.reconnect_intervals).toBe("5, x, 7");
  expect(o.parsed.reconnect_intervals).toEqual([5, 7]);
  await page.getByTestId("opt-reconnect-reset").click();
  await expect(inp).toHaveValue("10, 15, 30, 60, 120, 180, 30");
  await expect(page.getByTestId("opt-reconnect-parsed")).toHaveAttribute("data-parsed", "10,15,30,60,120,180,30");
});

test("settings: rotation 250 -> 200 (clamp), empty is not written", async ({ page }) => {
  await openSettings(page);
  const v = page.getByTestId("opt-rot-vless");
  await v.fill("250");
  await v.press("Enter");
  await expect(v).toHaveValue("200");
  expect((await opts(page)).values.auto_rotation_vless_count).toBe(200);
  const a = page.getByTestId("opt-rot-awg");
  await a.fill("");
  await a.press("Enter");
  await expect(a).toHaveValue("5");
  expect((await opts(page)).values.auto_rotation_awg_count).toBe(5);
});

test("settings: geo block off asks first (No keeps it, Yes turns it off); API without confirm -> 409", async ({ page }) => {
  await openSettings(page);
  const g = sw(page, "opt-geo-block");
  await expect(g).toHaveAttribute("data-state", "checked");
  await g.click();
  await expect(page.getByTestId("confirm-dialog")).toBeVisible();
  await page.getByTestId("confirm-no").click();
  await expect(page.getByTestId("confirm-dialog")).toHaveCount(0);
  await expect(g).toHaveAttribute("data-state", "checked");
  expect((await opts(page)).values.sp_chain_geo_block).toBe(true);
  const r = await page.request.patch("/api/main/options", { data: { sp_chain_geo_block: false } });
  expect(r.status()).toBe(409);
  await g.click();
  await page.getByTestId("confirm-yes").click();
  await expect(g).toHaveAttribute("data-state", "unchecked");
  expect((await opts(page)).values.sp_chain_geo_block).toBe(false);
});

test("settings: On-Bridge move - plan from the mock, confirm -> done / skip", async ({ page }) => {
  await openSettings(page);
  await page.getByTestId("opt-onbridge-migrate").click();
  await expect(page.getByTestId("onb-plan-row")).toHaveCount(2);
  await expect(page.locator('[data-testid="onb-plan-row"][data-action="chain"]')).toHaveCount(1);
  await page.getByTestId("onb-confirm").click();
  await expect(page.getByText(/On-Bridge: перенесено 1, пропущено 1, ошибок 0/)).toBeVisible();
  await page.getByTestId("opt-onbridge-migrate").click();
  await expect(page.getByTestId("onb-empty")).toBeVisible();
  await page.getByTestId("onb-cancel").click();
});

test("settings: launch_at_startup / start_minimized_tray in sync with the tray (both ways); header tray menu", async ({ page }) => {
  await openSettings(page);
  await sw(page, "opt-launch-startup").click();
  await expect(page.getByTestId("tray-item-launch_at_startup")).toHaveAttribute("data-checked", "true");
  await sw(page, "tray-switch-start_minimized_tray").click();
  await expect(sw(page, "opt-start-tray")).toHaveAttribute("data-state", "checked");
  const t = await (await page.request.get("/api/main/tray")).json();
  expect(t.values).toMatchObject({ launch_at_startup: true, start_minimized_tray: true });
  await expect(page.getByTestId("tray-item-rs_wsl")).toHaveAttribute("data-checked", "false");
  await sw(page, "tray-switch-rs_wsl").click();
  await expect(page.getByTestId("tray-item-rs_wsl")).toHaveAttribute("data-checked", "true");
  expect((await (await page.request.get("/api/main/app/services/flags")).json()).flags.wsl).toBe(true);
  await sw(page, "tray-switch-rs_wsl").click();
  await expect(page.getByTestId("tray-item-rs_wsl")).toHaveAttribute("data-checked", "false");
  expect((await (await page.request.get("/api/main/app/services/flags")).json()).flags.wsl).toBe(false);
  // the same menu in the header
  await page.getByTestId("hdr-tray").click();
  await expect(page.getByTestId("hdr-tray-menu")).toBeVisible();
  await expect(page.getByTestId("trm-launch_at_startup")).toHaveAttribute("data-state", "checked");
  await page.getByTestId("trm-launch_at_startup").click();
  await expect(page.getByTestId("trm-launch_at_startup")).toHaveAttribute("data-state", "unchecked");
  await page.keyboard.press("Escape");
  await expect(sw(page, "opt-launch-startup")).toHaveAttribute("data-state", "unchecked");
});

test("tray: exit needs a confirmation (No sends nothing, Yes -> POST confirm), API refuses without it", async ({ page }) => {
  await openSettings(page);
  let posted = 0;
  page.on("request", (r) => { if (r.url().endsWith("/api/main/app/exit")) posted++; });
  await page.getByTestId("tray-run-exit").click();
  await expect(page.getByTestId("confirm-dialog")).toContainText("Выйти из vless2socks?");
  await page.getByTestId("confirm-no").click();
  await page.waitForTimeout(300);
  expect(posted).toBe(0);
  await page.getByTestId("tray-run-exit").click();
  const req = page.waitForRequest((r) => r.url().endsWith("/api/main/app/exit") && r.method() === "POST");
  await page.getByTestId("confirm-yes").click();
  expect((await req).postDataJSON()).toEqual({ confirm: true });
  await expect(page.getByText("vless2socks завершается")).toBeVisible();
  expect((await page.request.post("/api/main/app/exit", { data: {} })).status()).toBe(422);
  expect((await page.request.post("/api/main/tray/action", { data: { id: "exit" } })).status()).toBe(422);
  const show = await (await page.request.post("/api/main/tray/action", { data: { id: "show" } })).json();
  expect(show).toMatchObject({ opened: "webui", mock: true });
});

test("localization: ru -> en via the host, toast, kept after reload; unknown -> 422", async ({ page }) => {
  await page.goto("/main#/localization");
  const en = page.getByTestId("lang-en");
  const ru = page.getByTestId("lang-ru");
  await expect(ru).toHaveAttribute("data-state", "checked");
  await expect(en).toContainText("English");
  const put = page.waitForRequest((r) => r.url().endsWith("/api/main/localization") && r.method() === "PUT");
  await en.click();
  expect((await put).postDataJSON()).toEqual({ lang: "en" });
  await expect(page.getByText("Язык приложения: 🇬🇧 English (По умолчанию)")).toBeVisible();
  await expect(en).toHaveAttribute("data-state", "checked");
  await expect(ru).toHaveAttribute("aria-checked", "false");
  expect((await (await page.request.get("/api/main/app/state")).json()).lang).toBe("en");
  await page.reload();
  await expect(page.getByTestId("lang-en")).toHaveAttribute("data-state", "checked");
  await page.getByTestId("lang-ru").click();
  await expect(page.getByTestId("lang-ru")).toHaveAttribute("data-state", "checked");
  expect((await (await page.request.get("/api/main/localization")).json()).lang).toBe("ru");
  expect((await page.request.put("/api/main/localization", { data: { lang: "xx" } })).status()).toBe(422);
});

test("header: count = sandbox nodes, update button, RestartServices (nothing chosen / only wsl), log panel", async ({ page }) => {
  await page.goto("/main#/settings");
  const st = await (await page.request.get("/api/main/app/state")).json();
  const cnt = page.getByTestId("hdr-count");
  await expect(cnt).toHaveAttribute("data-total", String(st.counts.total));
  await expect(cnt).toHaveAttribute("data-running", String(st.counts.running));
  await expect.poll(() => cnt.innerText()).toBe(`Вкладок: ${st.counts.total} | Активных: ${st.counts.running}`); // visible text (the " / " of phones hidden)
  await expect(page.getByTestId("hdr-update")).toHaveCount(st.update.available ? 1 : 0);
  // all flags off -> "choose at least one" (wsl is off by default)
  await page.getByTestId("hdr-restart-menu").click();
  await expect(page.getByTestId("rs-flag-wsl")).toHaveAttribute("data-state", "unchecked");
  for (const k of ["work", "system", "telegram"]) {
    await page.getByTestId(`rs-flag-${k}`).click();
    await expect(page.getByTestId(`rs-flag-${k}`)).toHaveAttribute("data-state", "unchecked");
  }
  await page.keyboard.press("Escape");
  await page.getByTestId("hdr-restart").click();
  await expect(page.getByText("Выберите хотя бы один сервис для перезапуска.")).toBeVisible();
  // click on the name -> only this service
  await page.getByTestId("hdr-restart-menu").click();
  const req = page.waitForRequest((r) => r.url().endsWith("/api/main/app/services/restart"));
  await page.getByTestId("rs-run-wsl").click();
  expect((await req).postDataJSON()).toEqual({ only: "wsl" });
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("hdr-restart")).toHaveAttribute("data-busy", "true");
  await expect(page.getByTestId("hdr-restart")).not.toHaveAttribute("data-busy", "true", { timeout: 10_000 });
  await expect(page.getByText("RestartServices: готово")).toBeVisible();
  // the host log
  await page.getByTestId("hdr-log").click();
  await expect(page.getByTestId("log-panel")).toHaveAttribute("data-open", "true");
  await expect(page.getByTestId("log-line").filter({ hasText: "[RestartServices]" }).first()).toBeVisible({ timeout: 5_000 });
});
