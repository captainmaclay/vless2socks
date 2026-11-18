import { expect, test, type Page } from "@playwright/test";

/** Настройки: «Открывать новый интерфейс по умолчанию» (settings.json webui_default, 15.11.2026: windows of the host
 * and of the mods open the web view by default, off - the old Tk view) over the SANDBOX backend: the switch next to
 * «Запускать в Трее», PATCH /options, SSE «options» (another open window follows without a reload), 422 for a non-bool;
 * the explicit way to Tk (header «Старый вид», tray menu item). The sandbox is reset before each test. */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

const options = async (page: Page) => (await (await page.request.get("/api/main/options")).json());

async function openSettings(page: Page) {
  await page.goto("/main#/settings");
  await expect(page.getByTestId("settings-page")).toBeVisible();
  await expect(page.getByTestId("opt-start-port")).toBeVisible();
}

const row = (page: Page) => page.locator("label", { has: page.getByTestId("opt-webui-default") });

test("webui_default: the switch next to «Запускать в Трее» - on by default, text, badge «сразу»", async ({ page }) => {
  const o = await options(page);
  expect(o.values.webui_default).toBe(true);
  expect(o.meta.applied.webui_default).toBe("now");
  await openSettings(page);
  const sw = page.getByTestId("opt-webui-default");
  await expect(sw).toBeVisible();
  await expect(sw).toHaveAttribute("data-state", "checked");
  await expect(sw).toBeEnabled();
  const r = row(page);
  await expect(r).toContainText("Открывать новый интерфейс по умолчанию");
  await expect(r).toContainText("Выкл - окна открываются в старом виде (Tk)");
  await expect(r.getByTestId("opt-applied")).toHaveAttribute("data-applied", "now");
  // right after «Запускать в Трее» in the same card
  const order = await page.locator('[data-testid="opt-start-tray"], [data-testid="opt-webui-default"]')
    .evaluateAll((els) => els.map((e) => e.getAttribute("data-testid")));
  expect(order).toEqual(["opt-start-tray", "opt-webui-default"]);
  const tray = page.locator("section", { has: page.getByTestId("opt-start-tray") });
  await expect(tray.getByTestId("opt-webui-default")).toBeVisible();
});

test("webui_default: a click sends PATCH /options {webui_default:false}, the API and the log follow; back on", async ({ page }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  await openSettings(page);
  const sw = page.getByTestId("opt-webui-default");
  const patch = page.waitForRequest((r) => r.url().endsWith("/api/main/options") && r.method() === "PATCH");
  await sw.click();
  expect((await patch).postDataJSON()).toEqual({ webui_default: false });
  await expect(sw).toHaveAttribute("data-state", "unchecked");
  expect((await options(page)).values.webui_default).toBe(false);
  const log = await (await page.request.get("/api/main/app/log?after=0&limit=500")).json();
  expect(log.lines.some((l: { text: string }) => l.text.includes("new interface by default: off"))).toBe(true);
  // the other options did not move
  const o = await options(page);
  expect(o.values.start_minimized_tray).toBe(false);
  await page.reload();
  await expect(page.getByTestId("opt-webui-default")).toHaveAttribute("data-state", "unchecked");
  await page.getByTestId("opt-webui-default").click();
  await expect(page.getByTestId("opt-webui-default")).toHaveAttribute("data-state", "checked");
  expect((await options(page)).values.webui_default).toBe(true);
  expect(errs).toEqual([]);
});

test("webui_default: SSE «options» after PATCH - another open window follows without a reload", async ({ browser, page }) => {
  await openSettings(page);
  await expect(page.getByTestId("opt-webui-default")).toHaveAttribute("data-state", "checked");
  // a listener of the raw stream
  const ctx = await browser.newContext();
  const l = await ctx.newPage();
  await l.goto(page.url().replace(/\/main#.*$/, "/api/main/meta"));
  await l.evaluate(() => {
    const w = window as unknown as { __ev: unknown[]; __es: EventSource; __host: number };
    w.__ev = []; w.__host = 0;
    w.__es = new EventSource("/api/main/events");
    w.__es.addEventListener("host", () => { w.__host++; });
    w.__es.addEventListener("options", (e) => w.__ev.push(JSON.parse((e as MessageEvent).data)));
  });
  await expect.poll(() => l.evaluate(() => (window as unknown as { __host: number }).__host)).toBeGreaterThan(0);
  // the change comes from elsewhere (another window / the tray menu)
  const r = await page.request.patch("/api/main/options", { data: { webui_default: false } });
  expect(r.status()).toBe(200);
  expect((await r.json()).applied).toEqual({ webui_default: "now" });
  await expect.poll(() => l.evaluate(() => (window as unknown as { __ev: unknown[] }).__ev)).toContainEqual({ keys: ["webui_default"] });
  await expect(page.getByTestId("opt-webui-default")).toHaveAttribute("data-state", "unchecked", { timeout: 8_000 });
  await page.request.patch("/api/main/options", { data: { webui_default: true } });
  await expect(page.getByTestId("opt-webui-default")).toHaveAttribute("data-state", "checked", { timeout: 8_000 });
  // the tray PATCH emits it too
  const n = (await l.evaluate(() => (window as unknown as { __ev: unknown[] }).__ev)).length;
  await page.request.patch("/api/main/tray", { data: { start_minimized_tray: true } });
  await expect.poll(async () => (await l.evaluate(() => (window as unknown as { __ev: unknown[] }).__ev)).length).toBeGreaterThan(n);
  await expect(page.getByTestId("opt-start-tray")).toHaveAttribute("data-state", "checked", { timeout: 8_000 });
  await ctx.close();
});

test("webui_default: API - a non-bool is 422 (atomic), not a tray key", async ({ request }) => {
  for (const bad of ["yes", 1, null, "false"]) {
    const r = await request.patch("/api/main/options", { data: { webui_default: bad, force_port_takeover: false } });
    expect(r.status(), JSON.stringify(bad)).toBe(422);
  }
  const o = await (await request.get("/api/main/options")).json();
  expect(o.values.webui_default).toBe(true);
  expect(o.values.force_port_takeover).toBe(true);
  expect((await request.patch("/api/main/tray", { data: { webui_default: false } })).status()).toBe(422);
  expect((await (await request.get("/api/main/tray")).json()).values).not.toHaveProperty("webui_default");
});

test("old view: header «Старый вид» and the tray menu item say Tk and call app.show", async ({ page }) => {
  await openSettings(page);
  const old = page.getByTestId("hdr-oldview");
  await expect(old).toHaveAttribute("aria-label", "Старый вид");
  const show = page.waitForRequest((r) => r.url().endsWith("/api/main/app/show") && r.method() === "POST");
  await old.click();
  await show;
  await expect(page.getByText("Окно Tk (старый вид) показано").first()).toBeVisible();
  await expect(page.getByTestId("tray-item-show")).toContainText("Старый вид (Tk): показать окно");
});
