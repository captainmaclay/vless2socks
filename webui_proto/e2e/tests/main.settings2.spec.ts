import { expect, test, type Page } from "@playwright/test";

/** Настройки / шапка / трей, more scenarios (req_settings_misc.md 8.1; api_settings.md) over the SANDBOX backend:
 * WorkSpace selector, the simple switches (Tk window, Вид, port takeover), RestartServices flags in sync between the
 * header, the tray panel and the API (SSE «app»), ⟳ / «Старый вид», the log panel (unseen badge, clear, close), the
 * header tray menu actions, the «Обновить» button following an update check. Independent: the whole sandbox is reset. */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

const api = async (page: Page, path: string) => (await (await page.request.get(`/api/main${path}`)).json());

/** Open the header tray menu; a Radix menu just closed may still be animating out - retry the click until it shows. */
async function openTray(page: Page) {
  // a menu still closing after the previous item would be "visible" and then detach under the click
  await expect(page.getByTestId("hdr-tray-menu")).toBeHidden({ timeout: 3_000 }).catch(() => {});
  await page.waitForTimeout(150);
  await expect(async () => {
    if (!(await page.getByTestId("hdr-tray-menu").isVisible())) await page.getByTestId("hdr-tray").click();
    await expect(page.getByTestId("hdr-tray-menu")).toBeVisible({ timeout: 1_000 });
  }).toPass({ timeout: 8_000 });
}

async function openSettings(page: Page) {
  await page.goto("/main#/settings");
  await expect(page.getByTestId("settings-page")).toBeVisible();
  await expect(page.getByTestId("opt-start-port")).toBeVisible();
}

test("header: WorkSpace menu - pick «Работа» (name, count by scope), back to «Все прокси»; API follows", async ({ page }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  await openSettings(page);
  const ws = await api(page, "/app/workspaces");
  const btn = page.getByTestId("hdr-workspace");
  await expect(btn).toHaveAttribute("data-ws", "");
  await expect(btn).toContainText("Все прокси");
  await btn.click();
  const menu = page.getByTestId("hdr-ws-menu");
  await expect(menu).toBeVisible();
  await expect(page.getByTestId("hdr-ws-all")).toHaveAttribute("data-state", "checked");
  await expect(page.getByTestId("hdr-ws-ws1")).toContainText("Работа");
  await expect(page.getByTestId("hdr-ws-ws2")).toContainText("Дом");
  const put = page.waitForRequest((r) => r.url().endsWith("/api/main/app/workspace") && r.method() === "PUT");
  await page.getByTestId("hdr-ws-ws1").click();
  expect((await put).postDataJSON()).toEqual({ id: "ws1" });
  await expect(menu).toBeHidden();
  await expect(btn).toHaveAttribute("data-ws", "ws1");
  await expect(btn).toContainText("Работа");
  const w1 = ws.items.find((w: { id: string }) => w.id === "ws1");
  await expect(page.getByTestId("hdr-count")).toHaveAttribute("data-total", String(w1.count));
  expect((await api(page, "/app/workspaces")).current).toBe("ws1");
  await btn.click();
  await expect(menu).toBeVisible();
  await expect(page.getByTestId("hdr-ws-ws1")).toHaveAttribute("data-state", "checked");
  await page.getByTestId("hdr-ws-all").click();
  await expect(btn).toHaveAttribute("data-ws", "");
  await expect(page.getByTestId("hdr-count")).toHaveAttribute("data-total", String(ws.all));
  expect(errs).toEqual([]);
});

test("header: a WorkSpace / flags change made elsewhere (Tk / API) reaches an open page via SSE «app»", async ({ page }) => {
  await openSettings(page);
  await expect(page.getByTestId("hdr-workspace")).toHaveAttribute("data-ws", "");
  await page.waitForTimeout(1500);                                 // the app poller (1 s) took its first look
  await page.request.put("/api/main/app/workspace", { data: { id: "ws2" } });
  await expect(page.getByTestId("hdr-workspace")).toHaveAttribute("data-ws", "ws2", { timeout: 8_000 });
  await expect(page.getByTestId("hdr-workspace")).toContainText("Дом");
  await page.request.put("/api/main/app/services/flags", { data: { system: false } });
  await expect.poll(async () => {
    await page.getByTestId("hdr-restart-menu").click();
    const s = await page.getByTestId("rs-flag-system").getAttribute("data-state");
    await page.keyboard.press("Escape");
    return s;
  }, { timeout: 8_000 }).toBe("unchecked");
});

test("settings: Tk window / Вид / port takeover switches - PATCH one key, applied badge, kept after reload", async ({ page }) => {
  await openSettings(page);
  const cases = [
    { id: "opt-aspect-lock", key: "window_aspect_lock", applied: "host" },
    { id: "opt-sp-pin-top", key: "sp_pin_top", applied: "host" },
    { id: "opt-force-port", key: "force_port_takeover", applied: "now" },
  ];
  const before = (await api(page, "/options")).values;
  for (const c of cases) {
    const sw = page.getByTestId(c.id);
    await expect(sw).toHaveAttribute("data-state", before[c.key] ? "checked" : "unchecked");
    const req = page.waitForRequest((r) => r.url().endsWith("/api/main/options") && r.method() === "PATCH");
    await sw.click();
    expect((await req).postDataJSON(), c.key).toEqual({ [c.key]: !before[c.key] });
    await expect(sw).toHaveAttribute("data-state", before[c.key] ? "unchecked" : "checked");
    expect((await api(page, "/options")).meta.applied[c.key], c.key).toBe(c.applied);
  }
  await expect(page.getByTestId("opt-force-port").locator("xpath=ancestor::label").getByTestId("opt-applied"))
    .toHaveAttribute("data-applied", "now");
  const after = (await api(page, "/options")).values;
  for (const c of cases) expect(after[c.key], c.key).toBe(!before[c.key]);
  await page.reload();
  for (const c of cases)
    await expect(page.getByTestId(c.id)).toHaveAttribute("data-state", before[c.key] ? "unchecked" : "checked");
});

test("RestartServices flags: header switch -> tray panel + options; tray panel switch -> header; WSL watchdog -> app state", async ({ page }) => {
  await openSettings(page);
  await page.getByTestId("hdr-restart-menu").click();
  await expect(page.getByTestId("rs-menu")).toBeVisible();
  await expect(page.getByTestId("rs-hint")).toContainText("клик по названию");
  await page.getByTestId("rs-flag-work").click();
  await expect(page.getByTestId("rs-flag-work")).toHaveAttribute("data-state", "unchecked");
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("tray-item-rs_work")).toHaveAttribute("data-checked", "false");
  expect((await api(page, "/options")).values.restart_work_proxy).toBe(false);
  await page.getByTestId("tray-switch-rs_telegram").click();
  await expect(page.getByTestId("tray-item-rs_telegram")).toHaveAttribute("data-checked", "false");
  await page.getByTestId("hdr-restart-menu").click();
  await expect(page.getByTestId("rs-flag-telegram")).toHaveAttribute("data-state", "unchecked", { timeout: 8_000 });
  await page.keyboard.press("Escape");
  expect((await api(page, "/app/services/flags")).flags).toEqual({ wsl: true, work: false, system: true, telegram: false });
  // the general restart takes only the checked ones
  const req = page.waitForRequest((r) => r.url().endsWith("/api/main/app/services/restart"));
  await page.getByTestId("hdr-restart").click();
  expect((await req).postDataJSON()).toEqual({});
  await expect(page.getByText("RestartServices: wsl, system")).toBeVisible();
  // the WSL watchdog switch of the tray panel
  await expect(page.getByTestId("tray-item-wsl_watchdog")).toHaveAttribute("data-checked", "true");
  await page.getByTestId("tray-switch-wsl_watchdog").click();
  await expect(page.getByTestId("tray-item-wsl_watchdog")).toHaveAttribute("data-checked", "false");
  expect((await api(page, "/app/state")).watchdog).toMatchObject({ enabled: false, text: "off" });
  expect((await api(page, "/options")).values.wsl_watchdog_enabled).toBe(false);
});

test("header: ⟳ refreshes (toast, host log line), «Старый вид» shows the Tk window (hidden -> false)", async ({ page }) => {
  await openSettings(page);
  expect((await api(page, "/app/state")).hidden).toBe(true);
  const r = page.waitForRequest((q) => q.url().endsWith("/api/main/app/refresh") && q.method() === "POST");
  await page.getByTestId("hdr-refresh").click();
  await r;
  await expect(page.getByText("Интерфейс обновлён")).toBeVisible();
  await expect.poll(async () => ((await api(page, "/app/log")).lines as { text: string }[]).some((l) => l.text.includes("[UI] refreshed"))).toBe(true);
  await page.getByTestId("hdr-oldview").click();
  await expect(page.getByText("Окно Tk (старый вид) показано")).toBeVisible();
  expect((await api(page, "/app/state")).hidden).toBe(false);
});

test("log panel: history is not «new»; lines while closed -> unseen badge; open clears it; clear -> empty; close / Escape", async ({ page }) => {
  await openSettings(page);
  const btn = page.getByTestId("hdr-log");
  const panel = page.getByTestId("log-panel");
  await expect(panel).not.toHaveAttribute("data-open", "true");
  await page.waitForTimeout(1500);                                 // history loaded, the log poller took its look
  await expect(page.getByTestId("hdr-log-unseen")).toHaveCount(0);
  await page.request.post("/api/main/app/refresh");
  await page.request.post("/api/main/app/show");
  await expect(page.getByTestId("hdr-log-unseen")).toHaveText(/^[1-9]\d*$/, { timeout: 8_000 });
  await btn.click();
  await expect(panel).toHaveAttribute("data-open", "true");
  await expect(btn).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByTestId("hdr-log-unseen")).toHaveCount(0);
  await expect(page.getByTestId("log-line").filter({ hasText: "[UI] refreshed" })).toHaveCount(1);
  await expect(page.getByTestId("log-line").filter({ hasText: "▶️ [Start] vless2socks (sandbox)" })).toHaveCount(1);
  await page.getByTestId("log-clear").click();
  await expect(page.getByTestId("log-line")).toHaveCount(0);
  await expect(page.getByTestId("log-empty")).toBeVisible();
  // cleared lines do not come back, new ones do
  await page.request.post("/api/main/app/refresh");
  await expect(page.getByTestId("log-line")).toHaveCount(1, { timeout: 8_000 });
  await page.getByTestId("log-close").click();
  await expect(panel).not.toHaveAttribute("data-open", "true");
  await btn.click();
  await expect(panel).toHaveAttribute("data-open", "true");
  await page.keyboard.press("Escape");
  await expect(panel).not.toHaveAttribute("data-open", "true");
});

test("header tray menu: «Показать окно», the «Моды» items (enabled mods in order), exit asks (No sends nothing)", async ({ page }) => {
  await openSettings(page);
  await openTray(page);
  const menu = page.getByTestId("hdr-tray-menu");
  const modIds = await menu.locator('[data-testid^="trm-mod:"]').evaluateAll((els) => els.map((e) => e.getAttribute("data-testid")));
  expect(modIds).toEqual(["trm-mod:chains", "trm-mod:apps", "trm-mod:profiles"]);
  const act = page.waitForRequest((r) => r.url().endsWith("/api/main/tray/action"));
  await page.getByTestId("trm-mod:profiles").click();
  expect((await act).postDataJSON()).toEqual({ id: "mod:profiles" });
  await expect(page.getByText("Мод profiles открыт")).toBeVisible();
  await openTray(page);
  await page.getByTestId("trm-show").click();
  await expect(page.getByText("Окно Tk (старый вид) показано", { exact: true })).toBeVisible();
  await openTray(page);
  await expect(page.getByTestId("trm-show")).toHaveText("🪟 Старый вид (Tk): показать окно");
  await page.keyboard.press("Escape");
  let posted = 0;
  page.on("request", (r) => { if (r.url().endsWith("/api/main/tray/action") || r.url().endsWith("/api/main/app/exit")) posted++; });
  await openTray(page);
  await page.getByTestId("trm-exit").click();
  await expect(page.getByTestId("confirm-dialog")).toContainText("Выйти из vless2socks?");
  await page.getByTestId("confirm-no").click();
  await page.waitForTimeout(300);
  expect(posted).toBe(0);
  // a mod turned off goes away from the menu
  await page.request.post("/api/main/mods/_sandbox", { data: { id: "apps", enabled: false } });
  await page.reload();
  await openTray(page);
  await expect(page.getByTestId("trm-mod:apps")).toHaveCount(0);
  await expect(page.getByTestId("trm-mod:chains")).toBeVisible();
});

test("header: «Обновить» appears only after a check found a version (SSE «app»), click opens the Обновление tab", async ({ page }) => {
  expect((await page.request.post("/api/main/update/sandbox", { data: { reset: true } })).ok()).toBe(true);
  await openSettings(page);
  await expect(page.getByTestId("hdr-restart")).toBeVisible();
  await expect(page.getByTestId("hdr-update")).toHaveCount(0);
  await page.waitForTimeout(1200);
  await page.request.post("/api/main/update/check");
  await expect(page.getByTestId("hdr-update")).toBeVisible({ timeout: 8_000 });
  await expect(page.getByTestId("hdr-update")).toContainText("Обновить 9.9.9");
  await page.getByTestId("hdr-update").click();
  await expect(page).toHaveURL(/#\/update/);
  await expect(page.getByTestId("upd-tab")).toBeVisible();
  await expect(page.getByTestId("upd-phase")).toHaveAttribute("data-phase", "available");
});
