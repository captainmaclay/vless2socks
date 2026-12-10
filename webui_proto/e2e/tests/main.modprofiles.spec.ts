import { expect, test, type Page } from "@playwright/test";

/** "Моды -> Профиль" (#/mods/profiles): the web view of the Пульт профилей over the SANDBOX backend
 * (main_ui/sandbox/mod_profiles.py: Profile-1 pinned :1081 (agy), Profile-2 :1101 On-Bridge, Profile-3 not pinned,
 * Profile-4 :1102 stopped with a running set; free SystemProxy :1103 / :1104 running, :1105 stopped). */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

const cardIds = (page: Page) =>
  page.locator('[data-testid^="prof-card-"][data-id]').evaluateAll((els) => els.map((e) => Number(e.getAttribute("data-id"))));
const launched = async (page: Page) => (await (await page.request.get("/api/main/mod/profiles/_sandbox")).json()).launched;
const open = async (page: Page) => {
  await page.goto("/main#/mods/profiles");
  await expect(page.getByTestId("mods-section-profiles")).toBeVisible();
  await expect(page.getByTestId("prof-card-1")).toBeVisible();
};
const menu = async (page: Page, id: number, item: string) => {
  await page.getByTestId(`prof-card-${id}-menu`).click();
  await page.getByTestId(`prof-dd-${item}`).click();
};

test("profiles: cards, link, dots, buttons by installed set, no secrets, no errors", async ({ page }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  await open(page);
  expect(await cardIds(page)).toEqual([1, 2, 3, 4]);
  await expect(page.getByTestId("prof-link")).toHaveAttribute("data-live", "true");
  await expect(page.getByTestId("prof-status")).toContainText("подключено");
  await expect(page.getByTestId("prof-card-1-dot")).toHaveAttribute("data-state", "up");
  await expect(page.getByTestId("prof-card-4-dot")).toHaveAttribute("data-state", "down");
  await expect(page.getByTestId("prof-card-1-name")).toHaveText("Основной");
  await expect(page.getByTestId("prof-card-2-name")).toHaveText("Profile-2");
  await expect(page.getByTestId("prof-card-1-email")).toHaveText("alpha@example.com");
  await expect(page.getByTestId("prof-card-1-geo")).toContainText(":1081 · NL · 203.0.113.11");
  await expect(page.getByTestId("prof-card-1-globe")).toHaveAttribute("data-state", "green");
  await expect(page.getByTestId("prof-card-2-bridge")).toContainText("мост Proxy-3");
  await expect(page.getByTestId("prof-card-3-geo")).toContainText("не закреплён");
  await expect(page.getByTestId("prof-card-2-btn-gui")).toBeDisabled();
  await expect(page.getByTestId("prof-card-3-btn-chrome")).toBeDisabled();
  await expect(page.getByTestId("prof-card-1-btn-agy")).toBeVisible();
  await expect(page.getByTestId("prof-card-2-btn-agy")).toHaveCount(0);
  const order = await page.locator('[data-testid^="prof-card-1-btn-"]').evaluateAll((els) => els.map((e) => e.getAttribute("data-testid")!.split("-btn-")[1]));
  expect(order).toEqual(["wslcli", "cli", "gui", "chrome", "agy"]);
  const html = await page.content();
  for (const bad of ["vless://", "password", "private_key", "PrivateKey", "uuid="]) expect(html).not.toContain(bad);
  expect(errs).toEqual([]);
});

test("profiles: CLI / Chrome / agy start through the mod (sandbox records), a missing shortcut is a toast", async ({ page }) => {
  await open(page);
  await page.getByTestId("prof-card-1-btn-cli").click();
  await expect(page.getByText("▶ 1_CLI")).toBeVisible();
  await page.getByTestId("prof-card-1-btn-chrome").click();
  await page.getByTestId("prof-card-1-btn-agy").click();
  await expect.poll(() => launched(page)).toEqual([{ id: 1, kind: "cli" }, { id: 1, kind: "chrome" }, { id: 1, kind: "agy" }]);
  const r = await page.request.post("/api/main/mod/profiles/3/launch", { data: { kind: "cli" } });
  expect(r.status()).toBe(409);
  expect((await r.json()).detail.detail).toContain("Ярлык 3_CLI не найден");
});

test("profiles: rename inline (double click / ✎, Escape keeps), {L} with retry on a bad number and swap", async ({ page }) => {
  await open(page);
  await page.getByTestId("prof-card-2-name").dblclick();
  await page.getByTestId("prof-card-2-name-input").fill("Рабочий");
  await page.getByTestId("prof-card-2-name-input").press("Enter");
  await expect(page.getByTestId("prof-card-2-name")).toHaveText("Рабочий");
  await page.getByTestId("prof-card-2-rename").click();
  await page.getByTestId("prof-card-2-name-input").fill("zzz");
  await page.getByTestId("prof-card-2-name-input").press("Escape");
  await expect(page.getByTestId("prof-card-2-name")).toHaveText("Рабочий");
  await page.getByTestId("prof-card-3-logical").click();
  await page.getByTestId("prof-logical-input").fill("x");
  await page.getByTestId("prof-logical-ok").click();
  await expect(page.getByTestId("prof-logical-error")).toHaveText("Номер - целое число от 1.");
  await page.getByTestId("prof-logical-input").fill("1");
  await page.getByTestId("prof-logical-ok").click();
  await expect(page.getByTestId("prof-logical")).toHaveCount(0);
  await expect(page.getByTestId("prof-card-3-logical")).toHaveText("{1}");
  await expect(page.getByTestId("prof-card-1-logical")).toHaveText("{3}");
  expect(await cardIds(page)).toEqual([3, 2, 1, 4]);            // the drag order is not set: by {L}
});

test("profiles: email label and manual IP from the menu (bad IP stays in the dialog)", async ({ page }) => {
  await open(page);
  await menu(page, 3, "email");
  await page.getByTestId("prof-email-input").fill("own@example.com");
  await page.getByTestId("prof-email-ok").click();
  await expect(page.getByTestId("prof-card-3-email")).toHaveText("own@example.com");
  await page.getByTestId("prof-card-3-email").click();                 // a click on the email edits it too
  await page.getByTestId("prof-email-input").fill("");
  await page.getByTestId("prof-email-ok").click();
  await expect(page.getByTestId("prof-card-3-email")).toHaveCount(0);
  await menu(page, 3, "manual-ip");
  await page.getByTestId("prof-ip-input").fill("999.1.1.1");
  await page.getByTestId("prof-ip-ok").click();
  await expect(page.getByTestId("prof-ip-error")).toHaveText("Это не IP-адрес.");
  await page.getByTestId("prof-ip-input").fill("192.0.2.99");
  await page.getByTestId("prof-ip-ok").click();
  await expect(page.getByTestId("prof-card-3-geo")).toContainText("192.0.2.99");
});

test("profiles: right-click menu - node items, On-Bridge, Check IP, agy toggle, open node -> Прокси", async ({ page }) => {
  await open(page);
  await page.getByTestId("prof-card-2").click({ button: "right", position: { x: 300, y: 10 } });
  const ctx = page.getByTestId("prof-ctx");
  await expect(ctx).toBeVisible();
  await expect(ctx.getByTestId("prof-ctx-onbridge")).toHaveAttribute("data-state", "checked");
  await expect(ctx.getByTestId("prof-ctx-check-ip-bridge")).toBeVisible();
  await expect(ctx.getByTestId("prof-ctx-wsl-gui")).toHaveAttribute("data-disabled", "");
  await ctx.getByTestId("prof-ctx-check-ip").click();
  await expect(page.getByText("🌐 Check IP запущен (узел :1101)")).toBeVisible();
  await page.getByTestId("prof-card-2").click({ button: "right", position: { x: 300, y: 10 } });
  await page.getByTestId("prof-ctx-onbridge").click();
  await expect(page.getByText("⛓ On-Bridge Proxy-21: выключен")).toBeVisible();
  await menu(page, 2, "agy");
  await expect(page.getByTestId("prof-card-2-btn-agy")).toBeVisible();
  await page.getByTestId("prof-card-3-menu").click();
  await expect(page.getByTestId("prof-dd-open-node")).toHaveCount(0);       // not pinned: no node items
  await expect(page.getByTestId("prof-dd-check-ip")).toHaveCount(0);
  await expect(page.getByTestId("prof-dd-pin")).toBeVisible();
  await page.keyboard.press("Escape");
  await menu(page, 1, "open-node");
  await expect(page).toHaveURL(/#\/proxies\/Proxy-1$/);
});

test("profiles: unpin - a running set refuses, confirm unpins; pin a free running SystemProxy from the picker", async ({ page }) => {
  await open(page);
  await menu(page, 4, "unpin");
  await expect(page.getByTestId("prof-running")).toContainText("claude-desktop (WSL, Profile-4)");
  await page.getByTestId("prof-running-ok").click();
  await menu(page, 1, "unpin");
  await expect(page.getByTestId("prof-unpin")).toContainText("Открепить Profile-1 от :1081?");
  await page.getByTestId("prof-unpin-yes").click();
  await expect(page.getByTestId("prof-card-1-geo")).toContainText("не закреплён");
  await expect(page.getByTestId("prof-card-1-btn-chrome")).toBeDisabled();
  await menu(page, 1, "pin");
  const pk = page.getByTestId("prof-picker");
  await expect(pk.getByTestId("prof-picker-1105")).not.toHaveAttribute("data-running", "true");
  await expect(pk.getByTestId("prof-picker-ok")).toBeDisabled();
  await pk.getByTestId("prof-picker-1081").click();
  await pk.getByTestId("prof-picker-ok").click();
  await expect(page.getByTestId("prof-card-1-geo")).toContainText(":1081");
});

test("profiles: Смена SystemProxy - placeholder until a pick, then the target and copy", async ({ page }) => {
  await open(page);
  await menu(page, 1, "repin");
  const d = page.getByTestId("prof-repin");
  await expect(d.getByTestId("prof-repin-title")).toHaveText("Смена SystemProxy - {1} · Основной");
  await expect(d.getByTestId("prof-repin-prompt-todo")).toBeVisible();
  await expect(d.getByTestId("prof-repin-copy")).toBeDisabled();
  await expect(d.getByTestId("prof-repin-copy-hint")).toBeVisible();
  await expect(d.getByTestId("prof-repin-install-copy")).toBeEnabled();
  await d.getByTestId("prof-repin-pick").click();
  await page.getByTestId("prof-picker-1103").dblclick();
  await expect(d.getByTestId("prof-repin-choice")).toContainText("Proxy-23");
  await expect(d.getByTestId("prof-repin-prompt-todo")).toHaveCount(0);
  await expect(d.getByTestId("prof-repin-prompt")).toContainText("Новый SystemProxy: Proxy-23");
  await d.getByTestId("prof-repin-copy").click();
  await expect(d.getByTestId("prof-repin-copy")).toHaveText("✓ Промпт смены SystemProxy скопирован");
  await d.getByTestId("prof-repin-close").click();
  await menu(page, 3, "repin");
  await expect(page.getByTestId("prof-repin-install-copy")).toBeDisabled();       // not pinned: no install prompt
});

test("profiles: ⚙ env builder on each card - checkboxes, Apply -> prompt, Back to Builder preserves state, unpinned picker", async ({ page }) => {
  await open(page);
  // Profile-2: cli=true, gui=false, wslcli=true, agy=false, chrome=true -> missing pre-checked (gui + agy)
  await page.getByTestId("prof-card-2-gear").click();
  const m = page.getByTestId("prof-env-modal");
  await expect(m).toHaveAttribute("data-step", "builder");
  await expect(m.getByTestId("prof-env-chk-claude_gui_wsl")).toBeChecked();
  await expect(m.getByTestId("prof-env-chk-agy")).toBeChecked();
  await expect(m.getByTestId("prof-env-chk-claude_win")).not.toBeChecked();

  // Uncheck all disables Apply
  await m.getByTestId("prof-env-none").click();
  await expect(m.getByTestId("prof-env-apply")).toBeDisabled();
  await expect(m.getByTestId("prof-env-empty-hint")).toBeVisible();

  // Pick Claude-Win, agy, Chrome -> Apply -> Prompt view
  await m.getByTestId("prof-env-chk-claude_win").check();
  await m.getByTestId("prof-env-chk-agy").check();
  await m.getByTestId("prof-env-chk-chrome").check();
  await expect(m.getByTestId("prof-env-apply")).toBeEnabled();
  await m.getByTestId("prof-env-apply").click();
  await expect(m).toHaveAttribute("data-step", "prompt");
  await expect(m.getByTestId("prof-env-badges")).toContainText("Claude-Win");
  await expect(m.getByTestId("prof-env-badges")).toContainText("agy");
  await expect(m.getByTestId("prof-env-badges")).toContainText("Chrome");
  await expect(m.getByTestId("prof-env-prompt")).toContainText("Claude-Win");
  await expect(m.getByTestId("prof-env-prompt")).not.toContainText("Claude-Gui-wsl");
  await m.getByTestId("prof-env-copy").click();
  await expect(m.getByTestId("prof-env-copy")).toHaveText("✓ Промпт скопирован");

  // Back to Builder keeps checked state and allows editing + re-applying
  await m.getByTestId("prof-env-back").click();
  await expect(m).toHaveAttribute("data-step", "builder");
  await expect(m.getByTestId("prof-env-chk-claude_win")).toBeChecked();
  await expect(m.getByTestId("prof-env-chk-agy")).toBeChecked();
  await expect(m.getByTestId("prof-env-chk-chrome")).toBeChecked();
  await expect(m.getByTestId("prof-env-chk-claude_gui_wsl")).not.toBeChecked();
  await m.getByTestId("prof-env-chk-claude_gui_wsl").check();
  await m.getByTestId("prof-env-apply").click();
  await expect(m).toHaveAttribute("data-step", "prompt");
  await expect(m.getByTestId("prof-env-prompt")).toContainText("Claude-Gui-wsl");
  await m.getByTestId("prof-env-close").click();
  await expect(m).toHaveCount(0);

  // Unpinned Profile-3: Apply without proxy -> hint + disabled copy -> Back -> pick proxy -> ready
  await page.getByTestId("prof-card-3-gear").click();
  await expect(m).toHaveAttribute("data-step", "builder");
  await m.getByTestId("prof-env-apply").click();
  await expect(m).toHaveAttribute("data-step", "prompt");
  await expect(m.getByTestId("prof-env-copy")).toBeDisabled();
  await expect(m.getByTestId("prof-env-unpinned-hint")).toBeVisible();
  await m.getByTestId("prof-env-back").click();
  await m.getByTestId("prof-env-pick").click();
  await page.getByTestId("prof-picker-1103").dblclick();
  await expect(m.getByTestId("prof-env-choice")).toContainText("Proxy-23");
  await m.getByTestId("prof-env-apply").click();
  await expect(m.getByTestId("prof-env-copy")).toBeEnabled();
  await expect(m.getByTestId("prof-env-prompt")).toContainText("Proxy-23");
  await m.getByTestId("prof-env-close").click();
});

test("profiles: ☑ select - count with GUI, bulk 🗑 prompt (2+), bulk ⬆ GUI_WSL job, card menu for the selected", async ({ page }) => {
  await open(page);
  await page.getByTestId("prof-select").click();
  await expect(page.getByTestId("prof-selbar")).toBeVisible();
  await page.getByTestId("prof-card-1-check").check();
  await expect(page.getByTestId("prof-sel-count")).toHaveText("✓ 1 · GUI 1");
  await expect(page.getByTestId("prof-bulk-delete")).toHaveCount(0);
  await page.getByTestId("prof-sel-all").click();
  await expect(page.getByTestId("prof-sel-count")).toHaveText("✓ 4 · GUI 2");
  await page.getByTestId("prof-bulk-delete").click();
  await expect(page.getByTestId("prof-delete-head")).toHaveText("🗑 Удалить 4 профиля(ей) со всеми наборами");
  await expect(page.getByTestId("prof-delete-prompt")).toContainText("Profile-3");
  await page.getByTestId("prof-delete-copy").click();
  await expect(page.getByTestId("prof-delete-copy")).toHaveText("✓ Промпт скопирован");
  await page.getByTestId("prof-delete-close").click();
  await page.getByTestId("prof-card-2-menu").click();
  await expect(page.getByTestId("prof-dd-delete-many")).toHaveText("🗑 Удалить выбранные (4)…");
  await page.getByTestId("prof-dd-wsl-gui-many").click();
  await expect(page.getByTestId("prof-wslgui")).toContainText("Основной");
  await page.getByTestId("prof-wslgui-yes").click();
  await expect(page.getByTestId("prof-job")).toHaveAttribute("data-done", "true");
  await expect(page.getByTestId("prof-job-title")).toContainText("готово");
  await page.getByTestId("prof-job-close").click();
  await page.getByTestId("prof-sel-none").click();
  await page.getByTestId("prof-bulk-wslgui").click();
  await expect(page.getByTestId("prof-wslgui-none")).toBeVisible();
  await page.getByTestId("prof-wslgui-none-ok").click();
  await page.getByTestId("prof-select").click();
  await expect(page.getByTestId("prof-selbar")).toHaveCount(0);
});

test("profiles: order - ⬇ Ниже / drag a card save the order and turn ⇅ off; ⇅ on sorts by {L}", async ({ page, request }) => {
  await request.put("/api/main/mod/profiles/view", { data: { sort_default: true } });
  await open(page);
  await expect(page.getByTestId("prof-sort")).toHaveAttribute("data-on", "true");
  await menu(page, 1, "down");
  await expect.poll(() => cardIds(page)).toEqual([2, 1, 3, 4]);
  await expect(page.getByTestId("prof-sort")).not.toHaveAttribute("data-on", "true");
  await page.getByTestId("prof-card-4").dragTo(page.getByTestId("prof-card-2"), { targetPosition: { x: 200, y: 5 } });
  await expect.poll(() => cardIds(page)).toEqual([4, 2, 1, 3]);
  await page.reload();
  await expect.poll(() => cardIds(page)).toEqual([4, 2, 1, 3]);
  await page.getByTestId("prof-sort").click();
  await expect.poll(() => cardIds(page)).toEqual([1, 2, 3, 4]);
  expect((await (await request.get("/api/main/mod/profiles/state")).json()).sort_default).toBe(true);
});

test("profiles: drag GUI onto WSL-CLI -> one button order for every card (saved)", async ({ page, request }) => {
  await open(page);
  const put = page.waitForResponse((r) => r.url().endsWith("/api/main/mod/profiles/view") && r.request().method() === "PUT");
  await page.getByTestId("prof-card-1-btn-gui").dragTo(page.getByTestId("prof-card-1-btn-wslcli"));
  expect((await put).ok()).toBe(true);
  const order = (id: number) => page.locator(`[data-testid^="prof-card-${id}-btn-"]`).evaluateAll((els) => els.map((e) => e.getAttribute("data-testid")!.split("-btn-")[1]));
  await expect.poll(() => order(2)).toEqual(["gui", "wslcli", "cli", "chrome"]);
  expect((await (await request.get("/api/main/mod/profiles/state")).json()).buttons).toEqual(["gui", "wslcli", "cli"]);
});

test("profiles: ⚙ - Desktop shortcuts, tails window, + new and pin; + Профиль; WSL-Restart job", async ({ page, request }) => {
  await open(page);
  await page.getByTestId("prof-gear").click();
  await expect(page.getByTestId("prof-gear-desktop")).toHaveAttribute("data-state", "checked");
  await page.getByTestId("prof-gear-desktop").click();
  await expect.poll(async () => (await (await request.get("/api/main/mod/profiles/state")).json()).desktop_shortcuts).toBe(false);
  await expect(page.getByTestId("prof-gear-menu")).toBeHidden();
  await page.getByTestId("prof-gear").click();
  await expect(page.getByTestId("prof-gear-desktop")).toHaveAttribute("data-state", "unchecked");
  await page.getByTestId("prof-gear-tails").click();
  await expect(page.getByTestId("prof-tails-status")).toContainText("Profile-7: остались хвосты, хвостов: 1");
  await expect(page.getByTestId("prof-tails-log")).toContainText("Profile-7");
  await page.getByTestId("prof-tails-recheck").click();
  await expect(page.getByTestId("prof-tails-log")).toContainText("повторная проверка");
  await page.getByTestId("prof-tails-copy").click();
  await expect(page.getByTestId("prof-tails-copy")).toHaveText("Скопировано ✓");
  await page.getByTestId("prof-tails-close").click();
  await page.getByTestId("prof-create").click();
  await expect(page.getByTestId("prof-card-5")).toBeVisible();
  await expect(page.getByTestId("prof-card-5-logical")).toHaveText("{5}");
  await expect(page.getByTestId("prof-gear-menu")).toBeHidden();
  await page.getByTestId("prof-gear").click();
  await page.getByTestId("prof-gear-create-pin").click();
  await page.getByTestId("prof-picker-1104").click();
  await page.getByTestId("prof-picker-ok").click();
  await expect(page.getByTestId("prof-card-6-geo")).toContainText(":1104");
  await page.getByTestId("prof-wsl-restart").click();
  await expect(page.getByTestId("prof-wsl")).toContainText("Перезапустить WSL?");
  await page.getByTestId("prof-wsl-yes").click();
  await expect(page.getByTestId("prof-job-log")).toContainText("WSL перезапущен (песочница)");
});

test("profiles: S / M / L density (kept after reload); 390 px - no horizontal scroll, ⋮ menu and dialogs fit", async ({ page }) => {
  await open(page);
  await page.getByTestId("prof-density-S").click();
  await expect(page.getByTestId("prof-card-1-btn-wslcli")).toHaveText("WSL");
  await expect(page.getByTestId("prof-card-1-geo")).toHaveCount(0);
  await page.reload();
  await expect(page.getByTestId("prof-density-S")).toHaveAttribute("aria-checked", "true");
  await page.getByTestId("prof-density-L").click();
  await expect(page.getByTestId("prof-card-1-node")).toHaveText("SystemProxy: NL Amsterdam VLESS :1081");
  await page.getByTestId("prof-density-M").click();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByTestId("prof-card-1")).toBeVisible();
  const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(over).toBeLessThanOrEqual(0);
  const box = await page.getByTestId("prof-card-1").boundingBox();
  expect(box!.x + box!.width).toBeLessThanOrEqual(390);
  await page.getByTestId("prof-card-2-menu").click();
  const m = await page.getByTestId("prof-dd").boundingBox();
  expect(m!.x).toBeGreaterThanOrEqual(0);
  expect(m!.x + m!.width).toBeLessThanOrEqual(390);
  await page.getByTestId("prof-dd-repin").click();
  const d = await page.getByTestId("prof-repin").boundingBox();
  expect(d!.x).toBeGreaterThanOrEqual(0);
  expect(d!.x + d!.width).toBeLessThanOrEqual(390);
});

test("profiles: mod status in the header, ⚙ autostart of the mod (settings profiles_console_autostart)", async ({ page, request }) => {
  await open(page);
  await expect(page.getByTestId("mods-section-profiles").getByTestId("mod-status-profiles")).toHaveAttribute("data-status", "stopped");
  await page.getByTestId("prof-gear").click();
  await expect(page.getByTestId("prof-gear-autostart")).toHaveAttribute("data-state", "checked");
  await page.getByTestId("prof-gear-autostart").click();
  await expect.poll(async () => (await (await request.get("/api/main/mods")).json()).mods.find((m: { id: string }) => m.id === "profiles").autostart.value).toBe(false);
  await expect(page.getByTestId("prof-gear-menu")).toBeHidden();
  await page.getByTestId("prof-gear").click();
  await expect(page.getByTestId("prof-gear-autostart")).toHaveAttribute("data-state", "unchecked");
});
