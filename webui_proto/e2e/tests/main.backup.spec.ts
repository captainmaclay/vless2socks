import { createHash } from "node:crypto";
import { expect, test, type Page } from "@playwright/test";

/** Tab "Бэкап" of the main window shell over the SANDBOX backend (main_ui/sandbox/backup.py: demo password "demo",
 * three demo snapshots, no files). */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  // only this tab's demo state: specs of other tabs share the sandbox and run in parallel
  expect((await request.post("/api/main/backup/sandbox", { data: { reset: true } })).ok()).toBe(true);
});

const fp = (p: string) => {
  const d = createHash("sha256").update(p, "utf8").digest("hex");
  return `${d.slice(0, 4)} ${d.slice(4, 8)} ${d.slice(8, 12)} ${d.slice(12, 16)}`.toUpperCase();
};
const DIR = "C:\\Users\\demo\\Documents\\VlessBackups";

async function open(page: Page) {
  await page.goto("/main#/backup");
  await expect(page.getByTestId("bk-tab")).toBeVisible();
  await expect(page.getByTestId("bk-list-row")).toHaveCount(3);
}

test("backup: password card shows has_password + fingerprint only; list, folder, last backup; no errors", async ({ page, request }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  await open(page);
  await expect(page.getByTestId("bk-has-password")).toHaveText("задан");
  await expect(page.getByTestId("bk-fingerprint")).toHaveText(fp("demo"));
  await expect(page.getByTestId("bk-pwd")).toHaveValue("");                       // the password never comes back
  await expect(page.getByTestId("bk-dir")).toHaveValue(DIR);
  await expect(page.getByTestId("bk-dir-default")).toHaveCount(0);
  await expect(page.getByTestId("bk-last")).toContainText("2026-11-14 09:00:00");
  await expect(page.getByTestId("bk-auto")).toHaveAttribute("data-state", "unchecked");
  await expect(page.getByTestId("bk-interval")).toHaveValue("24");
  await expect(page.getByTestId("bk-list-row").first()).toHaveAttribute("data-file", "vless2socks_backup_20261114_090000.hbak");
  const st = await (await request.get("/api/main/backup")).json();
  expect(st).toMatchObject({ has_password: true, fingerprint: fp("demo"), dir: DIR, mock: true });
  expect(JSON.stringify(st)).not.toContain("\"demo\"");
  expect(errs).toEqual([]);
});

test("backup: new password -> live fingerprint, PUT, the saved fingerprint changes; eye toggles the type", async ({ page, request }) => {
  await open(page);
  const inp = page.getByTestId("bk-pwd");
  await expect(inp).toHaveAttribute("type", "password");
  await page.getByTestId("bk-pwd-eye").click();
  await expect(inp).toHaveAttribute("type", "text");
  await inp.fill("s3cret pass");
  await expect(page.getByTestId("bk-pwd-fp")).toHaveText(fp("s3cret pass"));
  const put = page.waitForResponse((r) => r.url().endsWith("/api/main/backup/password") && r.request().method() === "PUT");
  await page.getByTestId("bk-pwd-save").click();
  const res = await put;
  expect(res.ok()).toBe(true);
  expect(JSON.stringify(await res.json())).not.toContain("s3cret");
  await expect(page.getByText("Мастер-пароль успешно сохранён!")).toBeVisible();
  await expect(page.getByTestId("bk-fingerprint")).toHaveText(fp("s3cret pass"));
  await expect(inp).toHaveValue("");
  expect((await request.put("/api/main/backup/password", { data: { password: "  " } })).status()).toBe(422);
  expect((await (await request.post("/api/main/backup/fingerprint", { data: { password: "abc" } })).json()).fingerprint).toBe(fp("abc"));
});

test("backup: export -> a new row on top, last backup time; restore it with the saved password", async ({ page }) => {
  await open(page);
  const exp = page.waitForResponse((r) => r.url().endsWith("/api/main/backup/export"));
  await page.getByTestId("bk-export").click();
  const r = await (await exp).json();
  await expect(page.getByText("Зашифрованный снимок успешно экспортирован")).toBeVisible();
  await expect(page.getByTestId("bk-list-row")).toHaveCount(4);
  await expect(page.getByTestId("bk-list-row").first()).toHaveAttribute("data-file", r.filename);
  await expect(page.getByTestId("bk-last")).toContainText(r.last_backup_time);
  await page.getByTestId("bk-list-row").first().getByTestId("bk-list-restore").click();
  const dlg = page.getByTestId("bk-restore-dialog");
  await expect(dlg.getByTestId("bk-restore-target")).toHaveText(r.path);
  await dlg.getByTestId("bk-restore-confirm").click();
  await expect(dlg).toBeHidden();
  await expect(page.getByText("Восстановление успешно завершено! Загружено 8 прокси-аккаунтов.")).toBeVisible();
});

test("backup: restore from a list row - wrong password shows the error, the right one restores", async ({ page }) => {
  await open(page);
  await page.getByTestId("bk-list-row").nth(1).getByTestId("bk-list-restore").click();
  const dlg = page.getByTestId("bk-restore-dialog");
  await dlg.getByTestId("bk-restore-pwd").fill("wrong");
  await dlg.getByTestId("bk-restore-confirm").click();
  await expect(dlg.getByTestId("bk-restore-err")).toContainText("Неверный мастер-пароль");
  await dlg.getByTestId("bk-restore-pwd").fill("demo");
  await dlg.getByTestId("bk-restore-confirm").click();
  await expect(dlg).toBeHidden();
  await expect(page.getByText("Загружено 8 прокси-аккаунтов")).toBeVisible();
});

test("backup: «Выбрать и восстановить» - path field (not found) and an uploaded .hbak (bad / good)", async ({ page }) => {
  await open(page);
  await page.getByTestId("bk-restore-file").click();
  const dlg = page.getByTestId("bk-restore-dialog");
  await expect(dlg.getByTestId("bk-restore-confirm")).toBeDisabled();
  await dlg.getByTestId("bk-restore-path").fill("C:\\nope\\x.hbak");
  await dlg.getByTestId("bk-restore-confirm").click();
  await expect(dlg.getByTestId("bk-restore-err")).toContainText("Файл не найден");
  await dlg.getByTestId("bk-restore-upload").setInputFiles({ name: "bad.hbak", mimeType: "application/octet-stream", buffer: Buffer.from("garbage") });
  await expect(dlg.getByTestId("bk-restore-file-name")).toContainText("bad.hbak");
  await expect(dlg.getByTestId("bk-restore-path")).toBeDisabled();
  await dlg.getByTestId("bk-restore-confirm").click();
  await expect(dlg.getByTestId("bk-restore-err")).toContainText("Invalid magic header");
  await dlg.getByTestId("bk-restore-upload").setInputFiles({
    name: "good.hbak", mimeType: "application/octet-stream", buffer: Buffer.concat([Buffer.from("HBAK\x01PWD:demo\n", "latin1"), Buffer.alloc(64)]),
  });
  const up = page.waitForRequest((r) => r.url().endsWith("/api/main/backup/restore_upload"));
  await dlg.getByTestId("bk-restore-confirm").click();
  expect((await up).postDataJSON()).toMatchObject({ filename: "good.hbak" });
  await expect(dlg).toBeHidden();
  await expect(page.getByText("Восстановление успешно завершено!")).toBeVisible();
});

test("backup: folder, auto-backup switch, interval (bad value -> error, good -> saved)", async ({ page, request }) => {
  await open(page);
  const iv = page.getByTestId("bk-interval");
  await iv.fill("abc");
  await iv.press("Enter");
  await expect(page.getByTestId("bk-interval-err")).toContainText("Интервал - число часов больше 0");
  await iv.fill("12");
  let patches = 0;
  page.on("request", (r) => { if (r.url().endsWith("/api/main/backup") && r.method() === "PATCH") patches++; });
  const p = page.waitForResponse((r) => r.url().endsWith("/api/main/backup") && r.request().method() === "PATCH");
  await iv.press("Enter");
  expect((await p).ok()).toBe(true);
  await iv.blur();                                                      // Enter then blur: one PATCH, not two
  await expect(page.getByText("Интервал: 12 ч")).toHaveCount(1);
  expect(patches).toBe(1);
  await expect(page.getByTestId("bk-interval-err")).toHaveCount(0);
  await page.getByTestId("bk-auto").click();
  await expect(page.getByTestId("bk-auto")).toHaveAttribute("data-state", "checked");
  await expect(page.getByTestId("bk-auto-nopwd")).toHaveCount(0);
  await expect.poll(async () => (await (await request.get("/api/main/backup")).json()))
    .toMatchObject({ interval_hours: 12, auto_enabled: true });
  // another folder: empty list, back to the default
  await page.getByTestId("bk-dir").fill("D:\\Other");
  await page.getByTestId("bk-dir-save").click();
  await expect(page.getByTestId("bk-list-empty")).toBeVisible();
  await expect(page.getByTestId("bk-list")).toContainText("D:\\Other");
  await page.getByTestId("bk-dir-default").click();
  await expect(page.getByTestId("bk-list-row")).toHaveCount(3);
  await expect(page.getByTestId("bk-dir")).toHaveValue(DIR);
  expect((await request.patch("/api/main/backup", { data: { interval_hours: 0 } })).status()).toBe(422);
  expect((await request.patch("/api/main/backup", { data: {} })).status()).toBe(422);
});

test("backup: factory reset needs DELETE; then no password - export asks for one", async ({ page, request }) => {
  await open(page);
  await page.getByTestId("bk-wipe").click();
  const dlg = page.getByTestId("wipe-dialog");
  await expect(dlg.getByTestId("wipe-confirm")).toBeDisabled();
  await dlg.getByTestId("wipe-input").fill("delete");
  await expect(dlg.getByTestId("wipe-confirm")).toBeDisabled();
  await dlg.getByTestId("wipe-input").fill("DELETE");
  await dlg.getByTestId("wipe-confirm").click();
  await expect(dlg).toBeHidden();
  await expect(page.getByText("Все аккаунты и конфиденциальные данные успешно стёрты")).toBeVisible();
  await expect(page.getByTestId("bk-has-password")).toHaveText("не задан");
  await expect(page.getByTestId("bk-fingerprint")).toHaveText("—");
  await page.getByTestId("bk-export").click();
  const pr = page.getByTestId("pwd-prompt");
  await expect(pr).toBeVisible();
  await pr.getByTestId("pwd-prompt-input").fill("onetime");
  const exp = page.waitForRequest((r) => r.url().endsWith("/api/main/backup/export"));
  await pr.getByTestId("pwd-prompt-ok").click();
  expect((await exp).postDataJSON()).toEqual({ password: "onetime" });
  await expect(page.getByTestId("bk-list-row")).toHaveCount(4);
  await expect(page.getByTestId("bk-has-password")).toHaveText("не задан");           // a one-off password is not saved
  // the API refuses without the word / without a password
  expect((await request.post("/api/main/backup/wipe", { data: { confirm: "yes" } })).status()).toBe(422);
  expect((await request.post("/api/main/backup/export", { data: {} })).status()).toBe(409);
});
