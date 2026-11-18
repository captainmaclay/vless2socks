import { expect, test, type Page } from "@playwright/test";

/** Tab "Обзор" of the main window shell over the SANDBOX backend (main_ui/sandbox/overview.py + the shared demo nodes). */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

const card = (page: Page, sid: string) => page.getByTestId(`ov-card-${sid}`).first();
const cardIds = async (page: Page) =>
  page.locator('[data-testid^="ov-card-Proxy-"][data-section]').evaluateAll((els) => els.map((e) => e.getAttribute("data-testid")!.slice(8)));

async function pickFilter(page: Page, tid: string) {
  await expect(page.getByTestId("ov-filter-menu")).toHaveCount(0);
  await page.getByTestId("ov-filter-btn").click();
  await expect(page.getByTestId("ov-filter-menu")).toBeVisible();
  await page.getByTestId(tid).click();
  await expect(page.getByTestId("ov-filter-menu")).toHaveCount(0);
}

async function open(page: Page) {
  await page.goto("/main#/overview");
  await expect(page.getByTestId("ov-page")).toBeVisible();
  await expect(card(page, "Proxy-1")).toBeVisible();
}

test("overview: list render, topology mask + eye, mods section, no errors", async ({ page }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  await open(page);
  await expect(page.getByTestId("ov-title")).toHaveText("Активные SOCKS5 туннели и гео-обзор");
  expect(await cardIds(page)).toHaveLength(8);
  // running first: the 4 running ones on top
  expect((await cardIds(page)).slice(0, 4)).toEqual(["Proxy-1", "Proxy-2", "Proxy-4", "Proxy-8"]);
  await expect(card(page, "Proxy-1").getByTestId("ov-card-Proxy-1-dot")).toHaveAttribute("data-state", "up");
  await expect(card(page, "Proxy-3").getByTestId("ov-card-Proxy-3-dot")).toHaveAttribute("data-state", "down");
  await expect(card(page, "Proxy-1").getByTestId("ov-card-Proxy-1-badge-group")).toHaveText("📁 Работа");
  await expect(card(page, "Proxy-2").getByTestId("ov-card-Proxy-2-badge-work")).toBeVisible();
  await expect(page.getByTestId("ov-topo-stage-0")).toContainText("***.***.***.***");
  await page.getByTestId("ov-topo-eye").click();
  await expect(page.getByTestId("ov-topo-stage-0")).toContainText("198.51.100.23");
  await expect(page.getByTestId("ov-mod-profiles-sys:profile")).toBeVisible();
  await expect(page.getByTestId("ov-hint").first()).toContainText("Профили не запущен");
  await expect(page.getByTestId("ov-pill-flag:telegram")).toHaveAttribute("data-state", "ok");
  expect(errs).toEqual([]);
});

test("overview: «По группам» - sections, Unsorted; view kept after reload", async ({ page }) => {
  await open(page);
  await page.getByTestId("ov-view-groups").click();
  await expect(page.getByTestId("ov-sec-g1")).toBeVisible();
  await expect(page.getByTestId("ov-sec-g2")).toBeVisible();
  await expect(page.getByTestId("ov-sec-__unsorted__")).toBeVisible();
  await expect(page.locator('[data-testid="ov-card-Proxy-1"][data-section="sec:g1"]')).toBeVisible();
  await expect(page.locator('[data-testid="ov-card-Proxy-1"][data-section="sec:apps:app-discord"]')).toBeVisible();
  await page.reload();
  await expect(page.getByTestId("ov-page")).toHaveAttribute("data-mode", "groups");
  await expect(page.getByTestId("ov-view-groups")).toHaveAttribute("data-active", "true");
});

test("overview: filter by type / group, sort by type, running first", async ({ page, request }) => {
  await open(page);
  await pickFilter(page, "ov-filter-item-type:vless");
  await expect(page.getByTestId("ov-filter-btn")).toContainText("VLESS · 4");
  await expect.poll(() => cardIds(page)).toEqual(["Proxy-1", "Proxy-2", "Proxy-8", "Proxy-3"]);
  await pickFilter(page, "ov-filter-item-group:g2");
  await expect.poll(() => cardIds(page)).toEqual(["Proxy-3", "Proxy-5"]);
  await pickFilter(page, "ov-filter-item-all");
  await pickFilter(page, "ov-filter-running-first");
  await expect.poll(async () => (await cardIds(page))[2]).toBe("Proxy-3");
  const st = await (await request.get("/api/main/overview/state")).json();
  expect(st.view.running_first).toBe(false);
  await pickFilter(page, "ov-filter-by-type");
  await expect(page.getByTestId("ov-filter-btn")).toContainText("⇣");
  await expect.poll(async () => (await cardIds(page)).at(-1)).toBe("Proxy-7");  // openvpn last
});

test("overview: ⇅ toggles; drag a card -> reorder saved, ⇅ off", async ({ page, request }) => {
  await open(page);
  const sort = page.getByTestId("ov-sort-default");
  await sort.click();
  await expect(sort).toHaveAttribute("data-on", "true");
  const reqP = page.waitForResponse((r) => r.url().endsWith("/api/main/overview/nodes/reorder"));
  await card(page, "Proxy-4").dragTo(card(page, "Proxy-1"));
  expect((await reqP).ok()).toBe(true);
  await expect(sort).not.toHaveAttribute("data-on", "true");
  await expect.poll(async () => (await cardIds(page))[0]).toBe("Proxy-4");
  const st = await (await request.get("/api/main/overview/state")).json();
  expect(st.view.sort_default).toBe(false);
});

test("overview: tabs - open via picker, switch, close the active one -> «По группам»", async ({ page }) => {
  await open(page);
  await page.getByTestId("ov-add-tab").click();
  await page.getByTestId("ov-picker-row-g2").click();
  await page.getByTestId("ov-picker-row-sys:telegram").click();
  await page.getByTestId("ov-picker-open").click();
  await expect(page.getByTestId("ov-tab-sys:telegram")).toHaveAttribute("data-active", "true");
  await expect.poll(() => cardIds(page)).toEqual(["Proxy-4"]);
  await page.getByTestId("ov-tab-g2").click();
  await expect(page.getByTestId("ov-tab-g2")).toHaveAttribute("data-active", "true");
  await expect.poll(() => cardIds(page)).toEqual(["Proxy-3", "Proxy-5"]);
  await page.getByTestId("ov-tab-close-g2").click();
  await expect(page.getByTestId("ov-tab-g2")).toHaveCount(0);
  await expect(page.getByTestId("ov-page")).toHaveAttribute("data-mode", "groups");
});

test("overview: card start / stop, rename (✎ and double click), order validation", async ({ page }) => {
  await open(page);
  const t = page.getByTestId("ov-card-Proxy-3-toggle").first();
  await expect(t).toHaveAttribute("data-state", "start");
  await t.click();
  await expect(t).toHaveAttribute("data-state", "stop");
  await expect(page.getByTestId("ov-card-Proxy-3-dot").first()).toHaveAttribute("data-state", "up");
  await t.click();
  await expect(t).toHaveAttribute("data-state", "start");
  await page.getByTestId("ov-card-Proxy-3-rename").first().click();
  await page.getByTestId("ov-rename-input").fill("Хельсинки");
  await page.getByTestId("ov-rename-ok").click();
  await expect(page.getByTestId("ov-card-Proxy-3-name").first()).toHaveText("Хельсинки");
  await page.getByTestId("ov-card-Proxy-3-name").first().dblclick();
  await page.getByTestId("ov-rename-input").fill("FI 2");
  await page.getByTestId("ov-rename-input").press("Enter");
  await expect(page.getByTestId("ov-card-Proxy-3-name").first()).toHaveText("FI 2");
  await page.getByTestId("ov-card-Proxy-3-order").first().click();
  await page.getByTestId("ov-order-input").fill("-1");
  await page.getByTestId("ov-order-ok").click();
  await expect(page.getByTestId("ov-order-error")).toContainText("не может быть отрицательным");
  await page.getByTestId("ov-order-input").fill("abc");
  await page.getByTestId("ov-order-ok").click();
  await expect(page.getByTestId("ov-order-error")).toContainText("корректное число");
  await page.getByTestId("ov-order-input").fill("2,5");
  await page.getByTestId("ov-order-ok").click();
  await expect(page.getByTestId("ov-card-Proxy-3-order").first()).toHaveText("#2.5");
});

test("overview: globe checking -> green; stopped -> red; geo click copies the IP", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await open(page);
  const g = page.getByTestId("ov-card-Proxy-2-globe").first();
  await g.click();
  await expect(g).toHaveAttribute("data-state", "green", { timeout: 10_000 });
  const g3 = page.getByTestId("ov-card-Proxy-3-globe").first();
  await g3.click();
  await expect(g3).toHaveAttribute("data-state", "red", { timeout: 10_000 });
  await expect(g3).toHaveAttribute("data-state", "gray", { timeout: 10_000 });
  await page.getByTestId("ov-card-Proxy-2-geo").first().click();
  await expect(page.getByText("📋 203.0.113.12 - Скопировано!").first()).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe("203.0.113.12");
});

test("overview: context menu - Killswitch, flag, group, new group, Check IP, delete", async ({ page }) => {
  await open(page);
  const ctx = async () => { await card(page, "Proxy-6").click({ button: "right", position: { x: 200, y: 10 } }); await expect(page.getByTestId("ov-ctx-killswitch")).toBeVisible(); };
  await ctx();
  await page.getByTestId("ov-ctx-killswitch").click();
  await expect(page.getByTestId("ov-card-Proxy-6-badge-ks").first()).toBeVisible();
  await ctx();
  await page.getByTestId("ov-ctx-flag-telegram").click();
  await expect(page.getByTestId("ov-card-Proxy-6-badge-tg").first()).toBeVisible();
  await expect(page.getByTestId("ov-pill-flag:telegram")).toContainText("1/2");
  await ctx();
  await page.getByTestId("ov-ctx-group-g2").click();
  await expect(page.getByTestId("ov-card-Proxy-6-badge-group").first()).toHaveText("📁 Финляндия");
  await ctx();
  await page.getByTestId("ov-ctx-new-group").click();
  await page.getByTestId("ov-new-group-input").fill("Работа");
  await page.getByTestId("ov-new-group-ok").click();
  await expect(page.getByTestId("ov-new-group-error")).toContainText("уже существует");
  await page.getByTestId("ov-new-group-input").fill("Новая");
  await page.getByTestId("ov-new-group-ok").click();
  await expect(page.getByTestId("ov-card-Proxy-6-badge-group").first()).toHaveText("📁 Финляндия, Новая");
  await ctx();
  await page.getByTestId("ov-ctx-check-ip").click();
  await expect(page.getByText("Прокси остановлен - проверка пропущена").first()).toBeVisible();
  await ctx();
  await page.getByTestId("ov-ctx-delete").click();
  await page.getByTestId("ov-del-confirm-yes").click();
  await expect(card(page, "Proxy-6")).toHaveCount(0);
});

test("overview: selection - all, IP today, add to group (added/already), delete selected", async ({ page }) => {
  await open(page);
  await page.getByTestId("ov-select-mode").click();
  await page.getByTestId("ov-sel-all").click();
  await expect(page.getByTestId("ov-sel-count")).toHaveText("Выбрано: 10");     // 8 proxies + 2 mod cards
  await page.getByTestId("ov-sel-filter").click();
  await page.getByTestId("ov-sel-today").click();
  await expect(page.getByTestId("ov-sel-count")).toHaveText("Выбрано: 6");       // 4 running + mod cards kept
  await page.getByTestId("ov-sel-to-group").click();
  await page.getByTestId("ov-bulk-group-g1").click();
  await expect(page.getByTestId("ov-sel-count")).toHaveText("Добавлено в «Работа»: 2, уже были там: 2");
  await page.getByTestId("ov-sel-clear").click();
  await page.getByTestId("ov-card-Proxy-7-check").first().check();
  await page.getByTestId("ov-card-Proxy-6-check").first().check();
  await page.getByTestId("ov-sel-delete").click();
  await page.getByTestId("ov-del-confirm-yes").click();
  await expect(card(page, "Proxy-7")).toHaveCount(0);
  await expect(card(page, "Proxy-6")).toHaveCount(0);
  await expect(page.getByTestId("ov-sel-count")).toHaveText("Выбрано: 0");
});

test("overview: groups - create (taken / empty), inline rename (Enter error stays, Esc), delete only / with proxies", async ({ page }) => {
  await open(page);
  await page.getByTestId("ov-groups-btn").click();
  await page.getByTestId("ov-gm-new").click();
  await page.getByTestId("ov-new-group-input").fill("  ");
  await page.getByTestId("ov-new-group-ok").click();
  await expect(page.getByTestId("ov-new-group-error")).toContainText("не может быть пустым");
  await page.getByTestId("ov-new-group-input").fill("Третья");
  await page.getByTestId("ov-new-group-ok").click();
  await expect(page.getByTestId("ov-gm-row-g3")).toContainText("Третья");
  await page.keyboard.press("Escape");
  await page.getByTestId("ov-view-groups").click();
  await expect(page.getByTestId("ov-sec-g3")).toBeVisible();
  await page.getByTestId("ov-sec-g3-rename").click();
  await page.getByTestId("ov-sec-g3-input").fill("Работа");
  await page.getByTestId("ov-sec-g3-input").press("Enter");
  await expect(page.getByText("Группа «Работа» уже существует.").first()).toBeVisible();
  await expect(page.getByTestId("ov-sec-g3-input")).toBeVisible();
  await page.getByTestId("ov-sec-g3-input").press("Escape");
  await expect(page.getByTestId("ov-sec-g3-input")).toHaveCount(0);
  await page.getByTestId("ov-sec-g3-rename").click();
  await page.getByTestId("ov-sec-g3-input").fill("Пустая");
  await page.getByTestId("ov-sec-g3-input").press("Enter");
  await expect(page.getByTestId("ov-sec-g3")).toContainText("Пустая");
  // delete the empty one: confirm only
  await page.getByTestId("ov-sec-g3").click({ button: "right" });
  await page.getByTestId("ov-gctx-delete").click();
  await page.getByTestId("ov-del-group-yes").click();
  await expect(page.getByTestId("ov-sec-g3")).toHaveCount(0);
  // g2 (Proxy-3, Proxy-5 only there) with proxies
  await page.getByTestId("ov-sec-g2").click({ button: "right" });
  await page.getByTestId("ov-gctx-delete").click();
  await page.getByTestId("ov-del-group-yes").click();
  await page.getByTestId("ov-del-group-with").click();
  await page.getByTestId("ov-del-group-proxies-yes").click();
  await expect(page.getByTestId("ov-sec-g2")).toHaveCount(0);
  await expect(card(page, "Proxy-5")).toHaveCount(0);
  // g1 only the section -> proxies to Unsorted
  await page.getByTestId("ov-sec-g1").click({ button: "right" });
  await page.getByTestId("ov-gctx-delete").click();
  await page.getByTestId("ov-del-group-yes").click();
  await page.getByTestId("ov-del-group-only").click();
  await expect(page.getByTestId("ov-sec-g1")).toHaveCount(0);
  await expect(page.locator('[data-testid="ov-card-Proxy-1"][data-section="sec:__unsorted__"]')).toBeVisible();
});

test("overview: Watcher - on/off, a group target drops All, Auto-rotation asks to stop outside the pool", async ({ page, request }) => {
  await open(page);
  const btn = page.getByTestId("ov-watcher-btn");
  await expect(btn).toHaveAttribute("data-on", "true");
  await btn.click();
  await expect(btn).not.toHaveAttribute("data-on", "true");
  await btn.click();
  await expect(btn).toHaveAttribute("data-on", "true");
  await page.getByTestId("ov-watcher-menu-btn").click();
  await expect(page.getByTestId("ov-wm-target-all")).toHaveAttribute("data-checked", "true");
  await page.getByTestId("ov-wm-target-group-g1").click();
  await expect(page.getByTestId("ov-wm-target-group-g1")).toHaveAttribute("data-checked", "true");
  await expect(page.getByTestId("ov-wm-target-all")).not.toHaveAttribute("data-checked", "true");
  await expect(page.getByTestId("ov-pill-group:g1")).toContainText("Работа 2/2");
  await page.getByTestId("ov-wm-auto-rotation").click();
  await expect(page.getByTestId("ov-ar-stop")).toContainText("Остановить 1 прокси вне пула");
  await page.getByTestId("ov-ar-stop-yes").click();
  await expect(card(page, "Proxy-8").getByTestId("ov-card-Proxy-8-toggle")).toHaveAttribute("data-state", "start");
  await expect(page.getByTestId("ov-pill-auto_rotation")).toBeVisible();
  const w = await (await request.get("/api/main/watcher")).json();
  expect(w.auto_rotation.enabled).toBe(true);
});

test("overview: mod section - «▶ Запустить», a card button (host) and a bulk action", async ({ page }) => {
  await open(page);
  await page.getByTestId("ov-mod-start-profiles").click();
  await expect(page.getByTestId("ov-mod-profiles-sys:profile")).toHaveAttribute("data-live", "true");
  await expect(page.getByTestId("ov-mod-start-profiles")).toHaveCount(0);
  await page.getByTestId("ov-mod-profiles-p1-btn-open").click();
  await expect(page.getByText("Отправлено моду").first()).toBeVisible();
  await page.getByTestId("ov-mod-profiles-p1-btn-node").click();
  await expect(page).toHaveURL(/#\/proxies\/Proxy-1$/);
  await open(page);
  await page.getByTestId("ov-select-mode").click();
  const bulk = page.getByTestId("ov-sel-mod-profiles-check");
  await expect(bulk).toBeDisabled();
  await page.getByTestId("ov-mod-profiles-p1-check").check();
  await expect(bulk).toBeEnabled();
  const reqP = page.waitForRequest((r) => r.url().endsWith("/api/main/overview/mods/profiles/action"));
  await bulk.click();
  expect((await reqP).postDataJSON()).toMatchObject({ ref: "bulk:check", keys: ["p1"] });
});

test("overview: SSE - a change from outside shows without reload; «Остановить все» asks first", async ({ page, request }) => {
  await open(page);
  await request.post("/api/main/nodes/Proxy-5/start");
  await expect(page.getByTestId("ov-card-Proxy-5-dot").first()).toHaveAttribute("data-state", "up", { timeout: 10_000 });
  await request.post("/api/main/groups", { data: { name: "Извне" } });
  await page.getByTestId("ov-filter-btn").click();
  await expect(page.getByTestId("ov-filter-item-group:g3")).toBeVisible({ timeout: 10_000 });
  await page.keyboard.press("Escape");
  await page.getByTestId("ov-stop-all").click();
  await page.getByTestId("ov-stop-all-confirm-no").click();
  await expect(page.getByTestId("ov-card-Proxy-1-toggle").first()).toHaveAttribute("data-state", "stop");
  await page.getByTestId("ov-stop-all").click();
  await page.getByTestId("ov-stop-all-confirm-yes").click();
  await expect(page.getByTestId("ov-card-Proxy-1-toggle").first()).toHaveAttribute("data-state", "start");
  await expect(page.getByTestId("ov-card-Proxy-5-toggle").first()).toHaveAttribute("data-state", "start");
  await page.getByTestId("ov-start-all").click();
  await expect(page.getByTestId("ov-card-Proxy-1-toggle").first()).toHaveAttribute("data-state", "stop");
});

test("overview: protected proxy - delete refused as a whole, SystemProxy off refused (route lock)", async ({ page }) => {
  await open(page);
  await card(page, "Proxy-1").click({ button: "right", position: { x: 200, y: 10 } });
  await page.getByTestId("ov-ctx-flag-system").click();
  await expect(page.getByText("закреплён за SystemProfile Profile-1").first()).toBeVisible();
  await page.getByTestId("ov-select-mode").click();
  await page.getByTestId("ov-card-Proxy-1-check").first().check();
  await page.getByTestId("ov-card-Proxy-6-check").first().check();
  await page.getByTestId("ov-sel-delete").click();
  await expect(page.getByTestId("ov-del-refused")).toContainText("NL Amsterdam VLESS (:1081) - закреплён за SystemProfile Profile-1");
  await page.getByTestId("ov-del-refused-ok").click();
  await expect(card(page, "Proxy-6")).toBeVisible();
  await expect(card(page, "Proxy-1")).toBeVisible();
});
