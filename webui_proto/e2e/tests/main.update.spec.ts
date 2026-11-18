import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

/** Tab "Обновление" over the SANDBOX backend (main_ui/sandbox/update.py: a check takes 1 s, scenario set by
 * POST /api/main/update/sandbox; no GitHub, no download, no exit). */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  // only this tab's demo state: specs of other tabs share the sandbox and run in parallel
  expect((await request.post("/api/main/update/sandbox", { data: { reset: true } })).ok()).toBe(true);
});

const sandbox = async (request: APIRequestContext, data: Record<string, unknown>) =>
  expect((await request.post("/api/main/update/sandbox", { data })).ok()).toBe(true);

async function open(page: Page) {
  await page.goto("/main#/update");
  await expect(page.getByTestId("upd-tab")).toBeVisible();
  await expect(page.getByTestId("upd-phase")).toHaveAttribute("data-phase", "not_checked");
}

test("update: not checked yet -> check -> «Вышла версия 9.9.9», release link, notes; no errors", async ({ page }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  await open(page);
  await expect(page.getByTestId("upd-current")).toHaveText("Установлена версия: 1.4.2");
  await expect(page.getByTestId("upd-latest")).toContainText("Последний релиз: — (проверено в —)");
  await expect(page.getByTestId("upd-status")).toHaveText("Ещё не проверялось.");
  await expect(page.getByTestId("upd-mock")).toBeVisible();
  await expect(page.getByTestId("upd-start")).toHaveCount(0);
  await page.getByTestId("upd-check").click();
  await expect(page.getByTestId("upd-phase")).toHaveAttribute("data-phase", "checking");
  await expect(page.getByTestId("upd-status")).toHaveText("Проверяю GitHub…");
  await expect(page.getByTestId("upd-phase")).toHaveAttribute("data-phase", "available", { timeout: 10_000 });
  await expect(page.getByTestId("upd-status")).toHaveText("Вышла версия 9.9.9.");
  await expect(page.getByTestId("upd-latest")).toContainText("Последний релиз: 9.9.9");
  await expect(page.getByTestId("upd-latest")).not.toContainText("проверено в —");
  await expect(page.getByTestId("upd-start")).toBeVisible();
  await expect(page.getByTestId("upd-page")).toHaveAttribute("href", /releases\/tag\/v9\.9\.9$/);
  await page.getByTestId("upd-notes-toggle").click();
  await expect(page.getByTestId("upd-notes")).toContainText("Демо-релиз песочницы.");
  expect(errs).toEqual([]);
});

test("update: from the source tree «Обновить версию» confirms, then shows the release link (nothing opened)", async ({ page, request }) => {
  await open(page);
  await request.post("/api/main/update/check");
  await expect(page.getByTestId("upd-start")).toBeVisible({ timeout: 10_000 });
  await page.getByTestId("upd-start").click();
  const dlg = page.getByTestId("upd-confirm-dialog");
  await expect(dlg).toContainText("Обновить до версии 9.9.9?");
  await expect(dlg).toContainText("запущена из исходного кода");
  await dlg.getByRole("button", { name: "Отмена" }).click();
  await expect(dlg).toBeHidden();
  await expect(page.getByTestId("upd-open-url")).toHaveCount(0);
  await page.getByTestId("upd-start").click();
  const st = page.waitForRequest((r) => r.url().endsWith("/api/main/update/start"));
  await dlg.getByTestId("upd-confirm").click();
  expect((await st).postDataJSON()).toEqual({ confirm: true });
  await expect(page.getByTestId("upd-open-url")).toContainText("releases/tag/v9.9.9");
  expect(page.context().pages()).toHaveLength(1);
});

test("update: frozen .exe -> download progress, then «Перезапускаю»", async ({ page, request }) => {
  await sandbox(request, { frozen: true });
  await open(page);
  await page.getByTestId("upd-check").click();
  await expect(page.getByTestId("upd-start")).toBeVisible({ timeout: 10_000 });
  await page.getByTestId("upd-start").click();
  const dlg = page.getByTestId("upd-confirm-dialog");
  await expect(dlg).toContainText("vless2socks.exe.old");
  await dlg.getByTestId("upd-confirm").click();
  await expect(page.getByText("Скачиваю версию 9.9.9")).toBeVisible();
  await expect(page.getByTestId("upd-phase")).toHaveAttribute("data-phase", /downloading|restarting/);
  await expect(page.getByTestId("upd-progress")).toBeVisible();
  await expect(page.getByTestId("upd-check")).toBeDisabled();
  await expect(page.getByTestId("upd-phase")).toHaveAttribute("data-phase", "restarting", { timeout: 10_000 });
  await expect(page.getByTestId("upd-status")).toHaveText("Скачано. Перезапускаю в новой версии…");
  const r = await request.post("/api/main/update/start", { data: { confirm: true } });
  expect(r.status()).toBe(409);
  expect(JSON.stringify(await r.json())).toContain("обновление уже скачивается");
});

test("update: scenarios up_to_date and error", async ({ page, request }) => {
  await sandbox(request, { scenario: "up_to_date" });
  await open(page);
  await page.getByTestId("upd-check").click();
  await expect(page.getByTestId("upd-phase")).toHaveAttribute("data-phase", "up_to_date", { timeout: 10_000 });
  await expect(page.getByTestId("upd-status")).toHaveText("У вас последняя версия.");
  await expect(page.getByTestId("upd-start")).toHaveCount(0);
  await sandbox(request, { scenario: "error" });
  await page.getByTestId("upd-check").click();
  await expect(page.getByTestId("upd-phase")).toHaveAttribute("data-phase", "error", { timeout: 10_000 });
  await expect(page.getByTestId("upd-status")).toContainText("Проверка не удалась: GitHub недоступен");
  await expect(page.getByTestId("upd-check")).toBeEnabled();
});

test("update: SSE «update» brings a check started elsewhere into an open tab", async ({ page, request }) => {
  await open(page);
  await request.post("/api/main/update/check");
  await expect(page.getByTestId("upd-phase")).toHaveAttribute("data-phase", "available", { timeout: 10_000 });
});

test("update API: confirm required, no update before a check, sandbox controls", async ({ request }) => {
  expect((await request.post("/api/main/update/start", { data: {} })).status()).toBe(422);
  const r = await request.post("/api/main/update/start", { data: { confirm: true } });
  expect(r.status()).toBe(409);
  expect(JSON.stringify(await r.json())).toContain("обновления нет");
  expect((await request.post("/api/main/update/sandbox", { data: { scenario: "nope" } })).status()).toBe(422);
  const c = await (await request.post("/api/main/update/check")).json();
  expect(c).toMatchObject({ started: true, phase: "checking", checking: true, mock: true });
  const again = await (await request.post("/api/main/update/check")).json();
  expect(again.started).toBe(false);
  const st = await (await request.get("/api/main/update")).json();
  expect(st).toMatchObject({ current: "1.4.2", frozen: false });
});
