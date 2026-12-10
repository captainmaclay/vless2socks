import { expect, test, type Page } from "@playwright/test";

/** Настройки: SSE «options» sync across open windows + verification that legacy Tk UI controls & routes are removed. */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

async function openSettings(page: Page) {
  await page.goto("/main#/settings");
  await expect(page.getByTestId("settings-page")).toBeVisible();
  await expect(page.getByTestId("opt-start-port")).toBeVisible();
}

test("options: SSE «options» after PATCH - another open window follows without a reload", async ({ browser, page }) => {
  await openSettings(page);
  await expect(page.getByTestId("opt-force-port")).toHaveAttribute("data-state", "checked");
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
  const r = await page.request.patch("/api/main/options", { data: { force_port_takeover: false } });
  expect(r.status()).toBe(200);
  expect((await r.json()).applied).toEqual({ force_port_takeover: "now" });
  await expect.poll(() => l.evaluate(() => (window as unknown as { __ev: unknown[] }).__ev)).toContainEqual({ keys: ["force_port_takeover"] });
  await expect(page.getByTestId("opt-force-port")).toHaveAttribute("data-state", "unchecked", { timeout: 8_000 });
  await page.request.patch("/api/main/options", { data: { force_port_takeover: true } });
  await expect(page.getByTestId("opt-force-port")).toHaveAttribute("data-state", "checked", { timeout: 8_000 });
  const n = (await l.evaluate(() => (window as unknown as { __ev: unknown[] }).__ev)).length;
  await page.request.patch("/api/main/tray", { data: { start_minimized_tray: true } });
  await expect.poll(async () => (await l.evaluate(() => (window as unknown as { __ev: unknown[] }).__ev)).length).toBeGreaterThan(n);
  await expect(page.getByTestId("opt-start-tray")).toHaveAttribute("data-state", "checked", { timeout: 8_000 });
  await ctx.close();
});

test("legacy Tk UI controls and endpoints are removed", async ({ page, request }) => {
  await openSettings(page);
  await expect(page.getByTestId("hdr-oldview")).toHaveCount(0);
  await expect(page.getByTestId("opt-webui-default")).toHaveCount(0);
  await expect(page.getByTestId("opt-aspect-lock")).toHaveCount(0);
  await expect(page.getByTestId("tray-item-show")).toHaveCount(0);
  const o = await (await request.get("/api/main/options")).json();
  expect(o.values).not.toHaveProperty("webui_default");
  expect(o.values).not.toHaveProperty("window_aspect_lock");
  expect((await request.patch("/api/main/options", { data: { webui_default: false } })).status()).toBe(422);
  expect([404, 405]).toContain((await request.post("/api/main/app/show")).status());
  expect([404, 405]).toContain((await request.post("/api/main/app/hide")).status());
});
