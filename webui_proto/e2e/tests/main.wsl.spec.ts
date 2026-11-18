import { expect, test, type Page } from "@playwright/test";

/** Tab "WSL-изоляция" over the SANDBOX backend (main_ui/sandbox/wsl.py: scripted jobs, distro Ubuntu-24.04,
 * never runs wsl.exe). Jobs: one line per 0.25 s; one job at a time. */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  // only this tab's demo state: specs of other tabs share the sandbox and run in parallel
  expect((await request.post("/api/main/wsl/sandbox", { data: { reset: true } })).ok()).toBe(true);
});

async function open(page: Page) {
  await page.goto("/main#/wsl");
  await expect(page.getByTestId("wsl-tab")).toBeVisible();
  // the first open checks the status once (as the Tk tab does when built)
  await expect(page.getByTestId("wsl-status")).toHaveText("OK (Ubuntu-24.04)", { timeout: 10_000 });
  await expect(page.getByTestId("wsl-busy")).toHaveCount(0, { timeout: 10_000 });
}

test("wsl: first open -> status job; WSL OK, jail off, socket 1015 open; no errors", async ({ page }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  await page.goto("/main#/wsl");
  await expect(page.getByTestId("wsl-status")).toHaveText("OK (Ubuntu-24.04)", { timeout: 10_000 });
  await expect(page.getByTestId("wsl-kernel")).toHaveText("⚪ Отключена (Direct IP)");
  await expect(page.getByTestId("wsl-port")).toHaveValue("1015");
  await expect(page.getByTestId("wsl-port-status")).toContainText("🟢 Доступен");
  await expect(page.getByTestId("wsl-dns")).toHaveText("—");
  await expect(page.getByTestId("wsl-leak")).toHaveText("—");
  await expect(page.getByTestId("wsl-log-empty")).toBeVisible();
  expect(errs).toEqual([]);
});

test("wsl: apply -> busy, buttons locked, journal lines, toast, jail on", async ({ page, request }) => {
  await open(page);
  await page.getByTestId("wsl-apply").click();
  await expect(page.getByTestId("wsl-busy")).toHaveAttribute("data-action", "apply");
  await expect(page.getByTestId("wsl-audit")).toBeDisabled();
  await expect(page.getByTestId("wsl-remove")).toBeDisabled();
  // a second job is refused by the host while one runs
  const busy = await request.post("/api/main/wsl/audit", { data: { port: 1015 } });
  expect(busy.status()).toBe(409);
  expect(JSON.stringify(await busy.json())).toContain("уже выполняется: apply");
  await expect(page.getByTestId("wsl-log")).toContainText("Сетевая тюрьма успешно активирована на порт 1015!", { timeout: 10_000 });
  await expect(page.getByText("Правила сетевой изоляции WSL2 успешно применены!")).toBeVisible({ timeout: 10_000 });
  await expect(page.getByTestId("wsl-busy")).toHaveCount(0);
  await expect(page.getByTestId("wsl-kernel")).toHaveText("🟢 Активна (nftables)");
  await expect(page.locator('[data-testid="wsl-log-line"][data-level="SUCCESS"]')).toHaveCount(2);
  await expect(page.getByTestId("wsl-apply")).toBeEnabled();
});

test("wsl: audit without the jail -> leak; after apply -> zero leaks", async ({ page }) => {
  await open(page);
  await page.getByTestId("wsl-audit").click();
  await expect(page.getByTestId("wsl-leak")).toHaveText("✕ ОБНАРУЖЕНА УТЕЧКА!", { timeout: 10_000 });
  await expect(page.getByTestId("wsl-dns")).toHaveText("⚠ Не защищен");
  await expect(page.getByText("Аудит завершён: DIRECT")).toBeVisible();
  await page.getByTestId("wsl-apply").click();
  await expect(page.getByTestId("wsl-kernel")).toHaveText("🟢 Активна (nftables)", { timeout: 10_000 });
  await expect(page.getByTestId("wsl-busy")).toHaveCount(0);
  await page.getByTestId("wsl-audit").click();
  await expect(page.getByTestId("wsl-leak")).toHaveText("🛡️ Заблокировано (Zero Leaks)", { timeout: 10_000 });
  await expect(page.getByTestId("wsl-dns")).toHaveText("🟢 Защищен (socks5h)");
  await expect(page.getByTestId("wsl-log")).toContainText("СТАТУС: ISOLATED");
});

test("wsl: remove asks; «полная очистка» goes to the host; cancel sends nothing", async ({ page }) => {
  await open(page);
  let sent = 0;
  page.on("request", (r) => { if (r.url().endsWith("/api/main/wsl/remove")) sent++; });
  await page.getByTestId("wsl-remove").click();
  const dlg = page.getByTestId("wsl-remove-dialog");
  await expect(dlg).toBeVisible();
  await dlg.getByRole("button", { name: "Отмена" }).click();
  await expect(dlg).toBeHidden();
  expect(sent).toBe(0);
  await page.getByTestId("wsl-remove").click();
  await expect(dlg.getByTestId("wsl-remove-full")).not.toBeChecked();
  await dlg.getByTestId("wsl-remove-full").check();
  const req = page.waitForRequest((r) => r.url().endsWith("/api/main/wsl/remove"));
  await dlg.getByTestId("wsl-remove-confirm").click();
  expect((await req).postDataJSON()).toEqual({ confirm: true, full_clean: true, port: 1015 });
  await expect(page.getByTestId("wsl-log")).toContainText("Полная очистка: /etc/nftables.conf", { timeout: 10_000 });
  await expect(page.getByText("Сетевая изоляция WSL2 снята.")).toBeVisible({ timeout: 10_000 });
  await expect(page.getByTestId("wsl-kernel")).toHaveText("⚪ Отключена (Direct IP)");
});

test("wsl: port - validation, «Взять активный порт», kept after reload, closed socket", async ({ page }) => {
  await open(page);
  const port = page.getByTestId("wsl-port");
  await port.fill("abc");
  await expect(page.getByTestId("wsl-apply")).toBeDisabled();
  await expect(page.getByTestId("wsl-audit")).toBeDisabled();
  await expect(page.getByTestId("wsl-port-status")).toHaveText("Некорректный порт");
  await port.fill("70000");
  await expect(page.getByTestId("wsl-apply")).toBeDisabled();
  await page.getByTestId("wsl-pick-port").click();
  await expect(port).toHaveValue("1081");
  await expect(page.getByText("Выбран активный порт SOCKS5 1081 (NL Amsterdam VLESS)")).toBeVisible();
  await expect(page.getByTestId("wsl-port-status")).toContainText("🟢 Доступен");
  await port.fill("1086");                                      // SOCKS local - not running
  await expect(page.getByTestId("wsl-port-status")).toHaveText("🔴 Закрыт (Offline)");
  await page.reload();
  await expect(page.getByTestId("wsl-port")).toHaveValue("1086");
});

test("wsl: journal survives reload (from the host), «Очистить журнал» empties it", async ({ page }) => {
  await open(page);
  await page.getByTestId("wsl-apply").click();
  await expect(page.getByTestId("wsl-busy")).toHaveCount(0, { timeout: 10_000 });
  await expect(page.getByTestId("wsl-log-line")).toHaveCount(5);
  await page.reload();
  await expect(page.getByTestId("wsl-log-line")).toHaveCount(5);
  await expect(page.getByText("Правила сетевой изоляции WSL2 успешно применены!")).toHaveCount(0);   // no toast for history
  await page.getByTestId("wsl-log-clear").click();
  await expect(page.getByTestId("wsl-log-empty")).toBeVisible();
  await page.reload();
  await expect(page.getByTestId("wsl-tab")).toBeVisible();
  await expect(page.getByTestId("wsl-log-empty")).toBeVisible();
});

test("wsl API: port checks, confirm for remove, status without refresh starts nothing", async ({ request }) => {
  expect((await request.post("/api/main/wsl/apply", { data: { port: 70000 } })).status()).toBe(422);
  expect((await request.post("/api/main/wsl/apply", { data: { port: "x" } })).status()).toBe(422);
  expect((await request.post("/api/main/wsl/remove", { data: {} })).status()).toBe(422);
  const st = await (await request.get("/api/main/wsl/status?port=1015")).json();
  expect(st).toMatchObject({ job: null, busy: null, checked_at: null, port: { port: 1015, ok: true }, mock: true });
  const ap = await (await request.get("/api/main/wsl/active_port")).json();
  expect(ap).toMatchObject({ port: 1081, sid: "Proxy-1", found: true });
  const job = await (await request.post("/api/main/wsl/apply", { data: { port: 1015 } })).json();
  expect(job).toMatchObject({ job: "w1", action: "apply" });
  await expect.poll(async () => (await (await request.get("/api/main/wsl/log")).json()).busy, { timeout: 10_000 }).toBeNull();
  const log = await (await request.get("/api/main/wsl/log?since=2")).json();
  expect(log.lines.map((l: { seq: number }) => l.seq)).toEqual([3, 4, 5]);
  expect(log.jobs[0]).toMatchObject({ id: "w1", state: "done", ok: true });
});
