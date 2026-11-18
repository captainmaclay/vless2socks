import { expect, test, type Page } from "@playwright/test";

/** Tab "Моды", more scenarios (req_mods.md 8.2, 8.6, 8.7; api_mods.md SSE) over the SANDBOX backend.
 * Independent: the whole sandbox is reset before each test. */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

const chipIds = async (page: Page) =>
  page.locator('[data-testid^="mods-tab-"]').evaluateAll((els) => els.map((e) => e.getAttribute("data-testid")!.slice(9)));

test("mods: the mod page follows the app language (Локализация en -> English title / about, ru back)", async ({ page }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  await page.goto("/main#/mods/apps");
  const p = page.getByTestId("mod-page-apps");
  await expect(p.getByTestId("mod-title")).toHaveText("Приложения");
  await page.getByTestId("nav-localization").click();
  await page.getByTestId("lang-en").click();
  await expect(page.getByTestId("lang-en")).toHaveAttribute("data-state", "checked");
  await page.getByTestId("nav-mods").click();
  await page.getByTestId("mods-tab-apps").click();
  await expect(p.getByTestId("mod-title")).toHaveText("Applications");             // no reload: the cache is refreshed
  await expect(p.getByTestId("mod-about")).toContainText("TUN for applications");
  await expect(page.getByTestId("mods-tab-profiles")).toContainText("Profile");
  await page.getByTestId("nav-localization").click();
  await page.getByTestId("lang-ru").click();
  await expect(page.getByTestId("lang-ru")).toHaveAttribute("data-state", "checked");
  await page.getByTestId("nav-mods").click();
  await page.getByTestId("mods-tab-apps").click();
  await expect(p.getByTestId("mod-title")).toHaveText("Приложения");
  expect(errs).toEqual([]);
});

test("mods: an order changed elsewhere (Tk / API) reorders the chips of an open tab via SSE mods.changed", async ({ page, request }) => {
  await page.goto("/main#/mods/apps");
  await expect.poll(() => chipIds(page)).toEqual(["chains", "apps", "profiles"]);
  await page.waitForTimeout(3500);                                  // the mods poller took its first look
  await request.put("/api/main/mods/order", { data: { order: ["profiles", "apps", "chains"] } });
  await expect.poll(() => chipIds(page), { timeout: 12_000 }).toEqual(["profiles", "apps", "chains"]);
});

test("mods: autostart changed elsewhere -> the switch of an open page follows (SSE)", async ({ page, request }) => {
  await page.goto("/main#/mods/profiles");
  const sw = page.getByTestId("prof-gear-autostart");             // the web section: the autostart item of ⚙
  await page.getByTestId("prof-gear").click();
  await expect(sw).toHaveAttribute("data-state", "checked");
  await page.keyboard.press("Escape");
  await page.waitForTimeout(3500);
  await request.put("/api/main/mods/profiles/autostart", { data: { on: false } });
  await expect(async () => {
    if (!(await sw.isVisible())) await page.getByTestId("prof-gear").click();
    await expect(sw).toHaveAttribute("data-state", "unchecked", { timeout: 1_000 });
  }).toPass({ timeout: 12_000 });
});

test("mods: Alt+ArrowLeft moves a chip left and saves (PUT order)", async ({ page, request }) => {
  await page.goto("/main#/mods/apps");
  await expect(page.getByTestId("mods-tab-apps")).toBeVisible();
  await page.getByTestId("mods-tab-apps").focus();
  const put = page.waitForResponse((r) => r.url().endsWith("/api/main/mods/order"));
  await page.keyboard.press("Alt+ArrowLeft");
  expect((await put).ok()).toBe(true);
  await expect.poll(() => chipIds(page)).toEqual(["apps", "chains", "profiles"]);
  expect((await (await request.get("/api/main/mods")).json()).order).toEqual(["apps", "chains", "profiles"]);
});

test("mods: status badges - not running / waiting for update / running (SSE), «Открыть окно» off for a disabled mod", async ({ page, request }) => {
  await page.goto("/main#/mods/chains");
  await expect(page.getByTestId("mods-section-chains")).toBeVisible();
  await page.goto("/main#/mods/profiles");
  const st = page.getByTestId("mods-section-profiles").getByTestId("mod-status-profiles");
  await expect(st).toHaveAttribute("data-status", "stopped");
  await request.post("/api/main/mods/_sandbox", { data: { id: "profiles", running: true, code_stale: true } });
  await expect(st).toHaveAttribute("data-status", "stale", { timeout: 12_000 });
  await request.post("/api/main/mods/_sandbox", { data: { id: "profiles", code_stale: false } });
  await expect(st).toHaveAttribute("data-status", "running", { timeout: 12_000 });
  // turned off while the page is open: the chip goes away after the settings change (SSE), the page moves on
  await request.post("/api/main/mods/_sandbox", { data: { id: "profiles", enabled: false } });
  await expect(page.getByTestId("mods-tab-profiles")).toHaveCount(0, { timeout: 12_000 });
  await expect(page.getByTestId("mods-disabled")).toContainText("Профиль");
});

test("mods: a deep link to an unknown mod opens the first one; reload keeps #/mods/<id>", async ({ page }) => {
  await page.goto("/main#/mods/nope");
  await expect(page).toHaveURL(/#\/mods\/chains$/);
  await page.goto("/main#/mods/profiles");
  await page.reload();
  await expect(page.getByTestId("mods-section-profiles")).toBeVisible();
  await expect(page.getByTestId("mods-tab-profiles")).toHaveAttribute("aria-selected", /true/);
});
