import { expect, test, type Page } from "@playwright/test";

/** Настройки, карточка «Watcher: авто-ротация» (16.11.2026, SYSTEM_PROFILE_SPEC.md 27.6): «Экономный старт цепочек»
 * (lean_startup), «Запасных мостов на цепочку» (chains_bridge_reserve), «Модель запуска» N+M (auto_rotation counts)
 * и «Резерв сверх модели» (startup_extra_reserve, from the next start) over the SANDBOX backend: defaults, PATCH
 * /options, clamping, 422, the model badge following the counts, the log. The sandbox is reset before each test. */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

const options = async (page: Page) => (await (await page.request.get("/api/main/options")).json());
const logText = async (page: Page) =>
  ((await (await page.request.get("/api/main/app/log?after=0&limit=500")).json()).lines as { text: string }[]).map((l) => l.text);

async function openSettings(page: Page) {
  await page.goto("/main#/settings");
  await expect(page.getByTestId("settings-page")).toBeVisible();
  await expect(page.getByTestId("opt-lean")).toBeVisible();
}

test("lean startup: defaults in the API and on the page, the model 15+5 next to the extra reserve", async ({ page }) => {
  const o = await options(page);
  expect(o.values.lean_startup).toBe(true);
  expect(o.values.chains_bridge_reserve).toBe(1);
  expect(o.values.startup_extra_reserve).toBe(0);
  expect(o.meta.applied).toMatchObject({ lean_startup: "now", chains_bridge_reserve: "now", startup_extra_reserve: "restart" });
  expect(o.meta.chains_reserve).toEqual({ min: 0, max: 10, default: 1 });
  expect(o.meta.extra_reserve).toEqual({ min: 0, max: 50, default: 0 });
  await openSettings(page);
  const card = page.locator("section", { has: page.getByTestId("opt-lean") });
  await expect(card).toContainText("Watcher: авто-ротация");
  await expect(page.getByTestId("opt-lean-startup")).toHaveAttribute("data-state", "checked");
  await expect(page.getByTestId("opt-lean-reserve")).toHaveValue("1");
  await expect(page.getByTestId("opt-model")).toHaveText("15+5");
  await expect(page.getByTestId("opt-model")).toHaveAttribute("title", "15 VLESS + 5 AmneziaWG");
  await expect(page.getByTestId("opt-extra-reserve")).toHaveValue("0");
  await expect(page.getByTestId("opt-extra-desc")).toContainText("запускается модель 15+5 и ещё столько прокси");
  await expect(page.getByTestId("opt-lean").locator('[data-applied="restart"]')).toBeVisible();
});

test("lean startup: the switch sends {lean_startup:false}, the reserve field is disabled, the log follows", async ({ page }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  await openSettings(page);
  const patch = page.waitForRequest((r) => r.url().endsWith("/api/main/options") && r.method() === "PATCH");
  await page.getByTestId("opt-lean-startup").click();
  expect((await patch).postDataJSON()).toEqual({ lean_startup: false });
  await expect(page.getByTestId("opt-lean-startup")).toHaveAttribute("data-state", "unchecked");
  await expect(page.getByTestId("opt-lean-reserve")).toBeDisabled();
  expect((await options(page)).values.lean_startup).toBe(false);
  expect((await logText(page)).some((t) => t.includes("lean startup: off"))).toBe(true);
  await page.getByTestId("opt-lean-startup").click();
  await expect(page.getByTestId("opt-lean-reserve")).toBeEnabled();
  expect(errs).toEqual([]);
});

test("extra reserve and spare bridges: saved on Enter / blur, clamped, the model badge follows the counts", async ({ page }) => {
  await openSettings(page);
  const extra = page.getByTestId("opt-extra-reserve");
  await extra.fill("7");
  const patch = page.waitForRequest((r) => r.url().endsWith("/api/main/options") && r.method() === "PATCH");
  await extra.press("Enter");
  expect((await patch).postDataJSON()).toEqual({ startup_extra_reserve: 7 });
  await expect.poll(async () => (await options(page)).values.startup_extra_reserve).toBe(7);
  expect((await logText(page)).some((t) => t.includes("startup reserve beyond the model 15+5: 7"))).toBe(true);
  await extra.fill("500");
  await extra.press("Enter");
  await expect(extra).toHaveValue("50");
  const spare = page.getByTestId("opt-lean-reserve");
  await spare.fill("3");
  await spare.blur();
  await expect.poll(async () => (await options(page)).values.chains_bridge_reserve).toBe(3);
  // the model shown follows the rotation counts
  await page.getByTestId("opt-rot-awg").fill("8");
  await page.getByTestId("opt-rot-awg").press("Enter");
  await expect(page.getByTestId("opt-model")).toHaveText("15+8");
  await expect(page.getByTestId("opt-extra-desc")).toContainText("модель 15+8");
});

test("lean startup API: 422 for bad values (atomic), clamping of the numbers", async ({ request }) => {
  for (const bad of [{ lean_startup: "yes" }, { chains_bridge_reserve: "many" }, { startup_extra_reserve: true },
    { startup_extra_reserve: "x" }]) {
    const r = await request.patch("/api/main/options", { data: { ...bad, force_port_takeover: false } });
    expect(r.status(), JSON.stringify(bad)).toBe(422);
  }
  let o = await (await request.get("/api/main/options")).json();
  expect(o.values.force_port_takeover).toBe(true);
  const r = await request.patch("/api/main/options", { data: { chains_bridge_reserve: 99, startup_extra_reserve: -4 } });
  expect(r.status()).toBe(200);
  o = await r.json();
  expect(o.values.chains_bridge_reserve).toBe(10);
  expect(o.values.startup_extra_reserve).toBe(0);
  expect(o.applied).toEqual({ chains_bridge_reserve: "now", startup_extra_reserve: "restart" });
});
