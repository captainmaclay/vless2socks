import { expect, test, type Page } from "@playwright/test";
import { noHorizontalScroll } from "./helpers";

/** Tab "Обзор", part 2 (what main.overview.spec.ts does not cover): the rest of the card context menu (On-Bridge,
 * bridge items, apps, mod item, WorkSpace, migrate), the 📁 and «…» card menus, Chrome / Настроить, API errors
 * shown to the user (route-mocked refusals), the 390px layout. SANDBOX backend, serial (one sandbox per shard). */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

const card = (page: Page, sid: string) => page.getByTestId(`ov-card-${sid}`).first();

async function open(page: Page) {
  await page.goto("/main#/overview");
  await expect(page.getByTestId("ov-page")).toBeVisible();
  await expect(card(page, "Proxy-1")).toBeVisible();
}

/** Right click on the card body (not on a button) and wait for the menu with its data loaded. */
async function ctx(page: Page, sid: string) {
  await card(page, sid).click({ button: "right", position: { x: 200, y: 10 } });
  await expect(page.getByTestId("ov-ctx")).toBeVisible();
  await expect(page.getByTestId("ov-ctx-killswitch")).toBeVisible();
}

test("overview2: context menu - On-Bridge on / off, disabled with the reason (OpenVPN) and for a bridge", async ({ page, request }) => {
  await open(page);
  await ctx(page, "Proxy-2");
  await expect(page.getByTestId("ov-ctx-onbridge")).toHaveAttribute("data-state", "unchecked");
  await page.getByTestId("ov-ctx-onbridge").click();
  await expect(page.getByTestId("ov-card-Proxy-2-badge-chain").first()).toBeVisible();
  expect((await (await request.get("/api/main/proxies/Proxy-2")).json()).node.onbridge).toBe(true);
  await ctx(page, "Proxy-2");
  await expect(page.getByTestId("ov-ctx-onbridge")).toHaveAttribute("data-state", "checked");
  // a node with the service chain shows the bridge items
  await expect(page.getByTestId("ov-ctx-check-ip-bridge")).toBeVisible();
  await page.getByTestId("ov-ctx-onbridge").click();
  await expect(page.getByTestId("ov-card-Proxy-2-badge-chain")).toHaveCount(0);
  // OpenVPN: disabled, the reason in the item text
  await ctx(page, "Proxy-7");
  const ob7 = page.getByTestId("ov-ctx-onbridge");
  await expect(ob7).toHaveAttribute("data-disabled", "");
  await expect(ob7).toContainText("OpenVPN");
  await page.keyboard.press("Escape");
  // the bridge itself: disabled, no reason text
  await ctx(page, "Proxy-3");
  await expect(page.getByTestId("ov-ctx-onbridge")).toHaveAttribute("data-disabled", "");
  await expect(page.getByTestId("ov-ctx-onbridge")).toHaveText("⛓ On-Bridge через цепочку");
  await expect(page.getByTestId("ov-ctx-check-ip-bridge")).toHaveCount(0);
});

test("overview2: classic On-Bridge - Check IP + Bridge, bridge setup -> Прокси, migrate from the menu (cancel, run)", async ({ page, request }) => {
  await open(page);
  await ctx(page, "Proxy-8");
  await page.getByTestId("ov-ctx-check-ip-bridge").click();
  await expect(page.getByText("🌐🌉 Проверка IP + Bridge запущена").first()).toBeVisible();
  await ctx(page, "Proxy-8");
  await expect(page.getByTestId("ov-ctx-migrate")).toContainText("(1)");
  await page.getByTestId("ov-ctx-migrate").click();
  await expect(page.getByTestId("ov-migrate")).toContainText("DE On-Bridge → On-Bridge · DE On-Bridge");
  await page.getByTestId("ov-migrate-no").click();
  expect((await (await request.get("/api/main/overview/state")).json()).classic_onbridge).toBe(1);
  await ctx(page, "Proxy-8");
  await page.getByTestId("ov-ctx-migrate").click();
  await page.getByTestId("ov-migrate-yes").click();
  await expect(page.getByText(/Перенесено: 1 · бэкап/).first()).toBeVisible();
  await expect(page.getByTestId("ov-card-Proxy-8-badge-chain").first()).toBeVisible();
  await ctx(page, "Proxy-8");
  await expect(page.getByTestId("ov-ctx-migrate")).toHaveCount(0);
  await page.getByTestId("ov-ctx-bridge-setup").click();
  await expect(page).toHaveURL(/#\/proxies\/Proxy-8$/);
  await expect(page.getByTestId("proxies-tabpanel-Proxy-8")).toBeVisible();
});

test("overview2: context menu - apps (-> mod «Приложения»), mod item, WorkSpace tick and «+ Новый WorkSpace с этим»", async ({ page, request }) => {
  await open(page);
  await ctx(page, "Proxy-1");
  await expect(page.getByTestId("ov-ctx-app-app-discord")).toHaveText("Приложение1 › Discord (#2)");
  await page.getByTestId("ov-ctx-mod-0").click();
  await expect(page.getByText("Отправлено моду").first()).toBeVisible();
  // a proxy outside every app: the disabled line
  await ctx(page, "Proxy-6");
  await expect(page.getByText("Не входит в приложения")).toBeVisible();
  await expect(page.locator('[data-testid^="ov-ctx-mod-"]')).toHaveCount(0);
  await expect(page.getByTestId("ov-ctx-ws-ws1")).toHaveAttribute("data-state", "unchecked");
  await page.getByTestId("ov-ctx-ws-ws1").click();
  await expect.poll(async () => (await (await request.get("/api/main/overview/nodes/Proxy-6/menu")).json())
    .workspaces.find((w: { id: string }) => w.id === "ws1").member).toBe(true);
  await ctx(page, "Proxy-6");
  await expect(page.getByTestId("ov-ctx-ws-ws1")).toHaveAttribute("data-state", "checked");
  await page.getByTestId("ov-ctx-ws-new").click();
  await expect(page.getByText(/🗂 WorkSpace «WorkSpace\d+» создан/).first()).toBeVisible();
  await ctx(page, "Proxy-6");
  await expect(page.locator('[data-testid^="ov-ctx-ws-"][data-state="checked"]')).toHaveCount(2);
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("ov-ctx")).toHaveCount(0);
  // the app item opens the mod on that application
  await ctx(page, "Proxy-1");
  await page.getByTestId("ov-ctx-app-app-discord").click();
  await expect(page).toHaveURL(/#\/mods\/apps\/app-discord$/);
});

test("overview2: 📁 card button - tick a group, clear all (Unsorted), new group from the card", async ({ page, request }) => {
  await open(page);
  const groupsMenu = async () => {
    await expect(page.getByTestId("ov-card-groups-menu")).toHaveCount(0);
    await page.getByTestId("ov-card-Proxy-6-groups").first().click();
    await expect(page.getByTestId("ov-card-groups-menu")).toBeVisible();
  };
  await groupsMenu();
  await page.getByTestId("ov-cg-g1").click();
  await expect(page.getByTestId("ov-card-Proxy-6-badge-group").first()).toHaveText("📁 Работа");
  await groupsMenu();
  await expect(page.getByTestId("ov-cg-g1")).toHaveAttribute("data-state", "checked");
  await page.getByTestId("ov-cg-g2").click();
  await expect(page.getByTestId("ov-card-Proxy-6-badge-group").first()).toHaveText("📁 Работа, Финляндия");
  await groupsMenu();
  await page.getByTestId("ov-cg-clear").click();
  await expect(page.getByTestId("ov-card-Proxy-6-badge-group")).toHaveCount(0);
  await groupsMenu();
  await page.getByTestId("ov-cg-new").click();
  await page.getByTestId("ov-new-group-input").fill("С карточки");
  await page.getByTestId("ov-new-group-ok").click();
  await expect(page.getByTestId("ov-card-Proxy-6-badge-group").first()).toHaveText("📁 С карточки");
  const gl = await (await request.get("/api/main/groups")).json();
  expect(gl.groups.find((g: { name: string }) => g.name === "С карточки")).toMatchObject({ count: 1 });
});

test("overview2: «…» service names - lines of the node, a click copies the value without the note", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await open(page);
  await page.getByTestId("ov-card-Proxy-1-sid").first().click();
  const m = page.getByTestId("ov-names-menu");
  await expect(m).toBeVisible();
  await expect(page.getByTestId("ov-names-0")).toContainText("Proxy-1");
  await expect(page.getByTestId("ov-names-2")).toContainText(":1081");
  await expect(page.getByTestId("ov-names-3")).toContainText("SystemProfile");
  await expect(m).toContainText("Клик по строке - копировать");
  await page.getByTestId("ov-names-0").click();
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe("Proxy-1");
  await expect(m).toHaveCount(0);
  // a plain node: no SystemProfile line
  await page.getByTestId("ov-card-Proxy-6-sid").first().click();
  await expect(m).toBeVisible();
  await expect(page.getByTestId("ov-names-2")).toContainText(":1086");
  await expect(page.getByTestId("ov-names-3")).toHaveCount(0);
});

test("overview2: Chrome toast, «Настроить» -> page of the node on Прокси, chain badge -> the proxy page", async ({ page, request }) => {
  await open(page);
  const reqP = page.waitForRequest((r) => r.url().endsWith("/api/main/overview/nodes/Proxy-6/chrome"));
  await page.getByTestId("ov-card-Proxy-6-chrome").first().click();
  await reqP;
  await expect(page.getByText("◎ Chrome для «SOCKS local» запускается").first()).toBeVisible();
  await page.getByTestId("ov-card-Proxy-6-view").first().click();
  await expect(page).toHaveURL(/#\/proxies\/Proxy-6$/);
  await expect(page.getByTestId("proxies-tabpanel-Proxy-6")).toBeVisible();
  // the service chain badge leads to the node page (OnBridge settings live there)
  await request.post("/api/main/overview/nodes/onbridge", { data: { sids: ["Proxy-2"], on: true } });
  await open(page);
  await page.getByTestId("ov-card-Proxy-2-badge-chain").first().click();
  await expect(page).toHaveURL(/#\/proxies\/Proxy-2$/);
});

test("overview2: API errors - reserved start shows the chain hint, other refusal plain, menu load error, rename error stays", async ({ page }) => {
  await open(page);
  await page.route("**/api/main/nodes/Proxy-3/start", (r) => r.fulfill({ status: 409, contentType: "application/json",
    body: JSON.stringify({ detail: { detail: "зарезервирован цепочкой Офис", code: "reserved" } }) }));
  await page.getByTestId("ov-card-Proxy-3-toggle").first().click();
  await expect(page.getByText(/FI Helsinki VLESS: зарезервирован цепочкой Офис\.\s*Пока цепочка держит этот выход/).first()).toBeVisible();
  await page.route("**/api/main/nodes/Proxy-5/start", (r) => r.fulfill({ status: 409, contentType: "application/json",
    body: JSON.stringify({ detail: { detail: "Введите ссылку VLESS", code: "no_url" } }) }));
  await page.getByTestId("ov-card-Proxy-5-toggle").first().click();
  await expect(page.getByText("KZ AmneziaWG: Введите ссылку VLESS").first()).toBeVisible();
  await expect(page.getByText(/KZ AmneziaWG: Введите ссылку VLESS\.\s*Пока цепочка/)).toHaveCount(0);
  // the card stays as it was
  await expect(page.getByTestId("ov-card-Proxy-3-toggle").first()).toHaveAttribute("data-state", "start");
  // the menu cannot load: the error is the one (disabled) item, nothing else
  await page.route("**/api/main/overview/nodes/Proxy-6/menu", (r) => r.fulfill({ status: 503, contentType: "application/json",
    body: JSON.stringify({ detail: "хост не отвечает" }) }));
  await card(page, "Proxy-6").click({ button: "right", position: { x: 200, y: 10 } });
  await expect(page.getByTestId("ov-ctx")).toContainText("хост не отвечает", { timeout: 10_000 });
  await expect(page.getByTestId("ov-ctx-killswitch")).toHaveCount(0);
  await page.keyboard.press("Escape");
  // rename refused by the host: the text stays in the dialog, the name unchanged
  await page.route("**/api/main/overview/nodes/set", (r) => r.fulfill({ status: 503, contentType: "application/json",
    body: JSON.stringify({ detail: { detail: "Хост vless2socks не отвечает", code: "host_down" } }) }));
  await page.getByTestId("ov-card-Proxy-6-rename").first().click();
  await page.getByTestId("ov-rename-input").fill("Новое");
  await page.getByTestId("ov-rename-ok").click();
  await expect(page.getByTestId("ov-rename-error")).toHaveText("Хост vless2socks не отвечает");
  await page.getByTestId("ov-rename-cancel").click();
  await expect(page.getByTestId("ov-rename")).toHaveCount(0);
  await expect(page.getByTestId("ov-card-Proxy-6-name").first()).toHaveText("SOCKS local");
});

test("overview2: order edge values - 0 and 1,5 accepted; an unchanged rename keeps the name", async ({ page, request }) => {
  await open(page);
  await page.getByTestId("ov-card-Proxy-6-order").first().click();
  await page.getByTestId("ov-order-input").fill("0");
  await page.getByTestId("ov-order-ok").click();
  await expect(page.getByTestId("ov-card-Proxy-6-order").first()).toHaveText("#0");
  await page.getByTestId("ov-card-Proxy-6-order").first().click();
  await page.getByTestId("ov-order-input").fill(" 1,5 ");
  await page.getByTestId("ov-order-input").press("Enter");
  await expect(page.getByTestId("ov-card-Proxy-6-order").first()).toHaveText("#1.5");
  await page.getByTestId("ov-card-Proxy-6-rename").first().click();
  await expect(page.getByTestId("ov-rename-input")).toHaveValue("SOCKS local");
  await page.getByTestId("ov-rename-input").press("Escape");
  await expect(page.getByTestId("ov-rename")).toHaveCount(0);
  const st = await (await request.get("/api/main/overview/state")).json();
  expect(st.rows.find((r: { kind: string; sid?: string }) => r.kind === "card" && r.sid === "Proxy-6").name).toBe("SOCKS local");
});

test("overview2: 390px - no horizontal scroll in list and groups views, menus inside the viewport, toggle works", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page);
  await noHorizontalScroll(page);
  const box = await card(page, "Proxy-1").boundingBox();
  expect(box!.x).toBeGreaterThanOrEqual(0);
  expect(box!.x + box!.width).toBeLessThanOrEqual(390);
  await ctx(page, "Proxy-6");
  const m = await page.getByTestId("ov-ctx").boundingBox();
  expect(m!.x).toBeGreaterThanOrEqual(0);
  expect(m!.x + m!.width).toBeLessThanOrEqual(390);
  await page.keyboard.press("Escape");
  await page.getByTestId("ov-card-Proxy-1-groups").first().click();
  const g = await page.getByTestId("ov-card-groups-menu").boundingBox();
  expect(g!.x + g!.width).toBeLessThanOrEqual(390);
  await page.keyboard.press("Escape");
  const t = page.getByTestId("ov-card-Proxy-3-toggle").first();
  await t.scrollIntoViewIfNeeded();
  await t.click();
  await expect(t).toHaveAttribute("data-state", "stop");
  await page.getByTestId("ov-view-groups").click();
  await expect(page.getByTestId("ov-sec-g1")).toBeVisible();
  await noHorizontalScroll(page);
});
