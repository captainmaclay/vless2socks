import { expect, test, type Page } from "@playwright/test";

/** Tab "Моды" of the main window shell over the SANDBOX backend (main_ui/sandbox/mods.py: chains, apps, profiles). */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

const chipIds = async (page: Page) =>
  page.locator('[data-testid^="mods-tab-"]').evaluateAll((els) => els.map((e) => e.getAttribute("data-testid")!.slice(9)));

test("mods: chips in mods_tab_order, mod page with texts / version / status, no errors", async ({ page }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  await page.goto("/main#/mods/apps");
  await expect(page.getByTestId("mods-tabs")).toBeVisible();
  expect(await chipIds(page)).toEqual(["chains", "apps", "profiles"]);
  const p = page.getByTestId("mod-page-apps");
  await expect(p.getByTestId("mod-title")).toHaveText("Приложения");
  await expect(p.getByTestId("mod-about")).toContainText("TUN для приложений");
  await expect(p.getByTestId("mod-version")).toHaveText("Версия 1.0.0");
  await expect(p.getByTestId("mod-status-apps")).toHaveAttribute("data-status", "stale");
  await expect(p.getByTestId("mod-autostart-apps")).toHaveCount(0);          // only profiles has autostart
  await page.getByTestId("mods-tab-profiles").click();
  await expect(page).toHaveURL(/#\/mods\/profiles$/);
  await expect(page.getByTestId("mods-section-profiles").getByTestId("mod-status-profiles")).toHaveAttribute("data-status", "stopped");
  expect(errs).toEqual([]);
});

test("mods: «Открыть окно» -> POST open (mock), the status becomes running", async ({ page, request }) => {
  await page.goto("/main#/mods/profiles");
  const reqP = page.waitForRequest((r) => r.url().endsWith("/api/main/mods/profiles/open") && r.method() === "POST");
  await page.getByTestId("prof-gear").click();                    // the web section: "Открыть окно мода (Tk)" in ⚙
  await page.getByTestId("prof-gear-window").click();
  await reqP;
  await expect(page.getByText("Профиль: окно открывается")).toBeVisible();
  await expect(page.getByTestId("mods-section-profiles").getByTestId("mod-status-profiles")).toHaveAttribute("data-status", "running", { timeout: 10_000 });
  const r = await (await request.post("/api/main/mods/apps/open", { data: { focus: "discord" } })).json();
  expect(r).toMatchObject({ started: true, mock: true });
  expect((await request.post("/api/main/mods/nope/open")).status()).toBe(404);
});

test("mods: autostart switch of profiles -> PUT, GET returns the new value", async ({ page, request }) => {
  await page.goto("/main#/mods/profiles");
  const sw = page.getByTestId("prof-gear-autostart");             // the web section: the autostart item of ⚙
  await page.getByTestId("prof-gear").click();
  await expect(sw).toHaveAttribute("data-state", "checked");
  const put = page.waitForResponse((r) => r.url().endsWith("/api/main/mods/profiles/autostart") && r.request().method() === "PUT");
  await sw.click();
  expect((await put).ok()).toBe(true);
  await expect.poll(async () => (await (await page.request.get("/api/main/mods")).json()).mods
    .find((m: { id: string }) => m.id === "profiles").autostart.value).toBe(false);
  await expect(async () => {                                      // the menu may still be closing after the click
    if (!(await sw.isVisible())) await page.getByTestId("prof-gear").click();
    await expect(sw).toHaveAttribute("data-state", "unchecked", { timeout: 1_000 });
  }).toPass({ timeout: 10_000 });
  const d = await (await request.get("/api/main/mods")).json();
  expect(d.mods.find((m: { id: string }) => m.id === "profiles").autostart).toEqual({ key: "profiles_console_autostart", value: false });
  expect((await request.put("/api/main/mods/chains/autostart", { data: { on: true } })).status()).toBe(404);
});

test("mods: ⚙ of the mods row -> «Автозапуск остановленных модов (watcher)»: read on open, PUT on toggle, on starts the stopped", async ({ page, request }) => {
  expect(await (await request.get("/api/main/mods/watchdog")).json()).toMatchObject({ on: true });   // default on
  await request.post("/api/main/mods/_sandbox", { data: { id: "profiles", running: false } });
  await page.goto("/main#/mods/apps");
  const sw = page.getByTestId("mods-watchdog");
  const menu = page.getByTestId("mods-menu");
  // Radix keeps the content mounted and visible while the fade-out runs (data-state="closed"), then unmounts it:
  // judge by data-state, wait for a closing menu to go away, only then click ⚙ (a click on the fading switch hits
  // a node that gets detached).
  const openMenu = async () => {
    await expect(async () => {
      if ((await menu.count()) && (await menu.getAttribute("data-state")) === "open") return;
      await expect(menu).toHaveCount(0, { timeout: 2_000 });
      await page.getByTestId("mods-menu-btn").click();
      await expect(menu).toHaveAttribute("data-state", "open", { timeout: 1_000 });
    }).toPass({ timeout: 10_000 });
    await expect(sw).toBeVisible();
  };
  const get = page.waitForResponse((r) => r.url().endsWith("/api/main/mods/watchdog") && r.request().method() === "GET");
  await openMenu();
  expect((await get).ok()).toBe(true);
  await expect(menu).toContainText("Автозапуск остановленных модов (watcher)");
  await expect(page.getByTestId("mods-watchdog-hint")).toHaveText("Следит за модами и запускает те, что не работают");
  await expect(sw).toHaveAttribute("data-state", "checked");
  let put = page.waitForResponse((r) => r.url().endsWith("/api/main/mods/watchdog") && r.request().method() === "PUT");
  await sw.click();
  const off = await put;
  expect(JSON.parse(off.request().postData() ?? "{}")).toEqual({ on: false });
  expect(await off.json()).toMatchObject({ on: false, kicked: false });
  await expect(sw).toHaveAttribute("data-state", "unchecked");
  expect(await (await request.get("/api/main/mods/watchdog")).json()).toMatchObject({ on: false });
  await page.keyboard.press("Escape");
  await expect(menu).toHaveCount(0);                              // fully closed (fade-out over), not just "closed"
  const reget = page.waitForResponse((r) => r.url().endsWith("/api/main/mods/watchdog") && r.request().method() === "GET");
  await openMenu();                                               // re-read on open: still off
  expect(await (await reget).json()).toMatchObject({ on: false });
  await expect(sw).toHaveAttribute("data-state", "unchecked");
  await expect(sw).toBeEnabled();
  put = page.waitForResponse((r) => r.url().endsWith("/api/main/mods/watchdog") && r.request().method() === "PUT");
  await sw.click();
  expect(await (await put).json()).toMatchObject({ on: true, kicked: true });
  await expect(sw).toHaveAttribute("data-state", "checked");
  await expect.poll(async () => (await (await request.get("/api/main/mods")).json()).mods
    .find((m: { id: string }) => m.id === "profiles").running).toBe(true);
  for (const on of ["yes", 1, null]) expect((await request.put("/api/main/mods/watchdog", { data: { on } })).status()).toBe(422);
});

test("mods: drag a chip -> PUT order, kept after reload; Alt+arrow moves too", async ({ page }) => {
  await page.goto("/main#/mods/apps");
  await expect(page.getByTestId("mods-tab-profiles")).toBeVisible();
  const put = page.waitForResponse((r) => r.url().endsWith("/api/main/mods/order"));
  await page.getByTestId("mods-tab-profiles").dragTo(page.getByTestId("mods-tab-chains"));
  expect((await put).ok()).toBe(true);
  await expect.poll(() => chipIds(page)).toEqual(["profiles", "chains", "apps"]);
  await page.reload();
  await expect.poll(() => chipIds(page)).toEqual(["profiles", "chains", "apps"]);
  await page.getByTestId("mods-tab-profiles").focus();
  await page.keyboard.press("Alt+ArrowRight");
  await expect.poll(() => chipIds(page)).toEqual(["chains", "profiles", "apps"]);
});

test("mods: SSE «mods» changes the status badge without reload", async ({ page, request }) => {
  await page.goto("/main#/mods/apps");
  const st = page.getByTestId("mod-page-apps").getByTestId("mod-status-apps");
  await expect(st).toHaveAttribute("data-status", "stale");
  await request.post("/api/main/mods/_sandbox", { data: { id: "apps", running: false, code_stale: false } });
  await expect(st).toHaveAttribute("data-status", "stopped", { timeout: 12_000 });
});

test("mods: a disabled mod has no chip; none enabled -> the placeholder with the folder", async ({ page, request }) => {
  await request.post("/api/main/mods/_sandbox", { data: { id: "apps", enabled: false } });
  await page.goto("/main#/mods/apps");
  await expect(page.getByTestId("mods-tab-apps")).toHaveCount(0);
  await expect(page.getByTestId("mods-disabled")).toContainText("Приложения");
  await expect(page).toHaveURL(/#\/mods\/chains$/);                     // an unknown / disabled id -> the first mod
  expect((await request.post("/api/main/mods/apps/open")).status()).toBe(409);
  for (const id of ["chains", "profiles"]) await request.post("/api/main/mods/_sandbox", { data: { id, enabled: false } });
  await page.reload();
  await expect(page.getByTestId("mods-empty")).toBeVisible();
  await expect(page.getByTestId("mods-folder")).not.toBeEmpty();
});

test("mods: Цепочки is the chains window built into the shell; focus via #/mods/chains/<cid>", async ({ page, request }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  const state = await (await request.get("/api/state")).json();
  await page.goto("/main#/mods/chains");
  const sec = page.getByTestId("mods-section-chains");
  await expect(sec).toBeVisible();
  await expect(page.getByTestId("main-shell")).toBeVisible();
  await expect(sec.getByTestId("mode-badge")).toBeVisible();
  await expect(sec.getByTestId("btn-main")).toHaveCount(0);                 // the shell is the main window
  await expect(sec.getByTestId("btn-theme")).toHaveCount(0);
  await expect(sec.getByTestId("btn-old-view")).toBeVisible();
  const chains = state.chains as { id: string; name: string }[];
  await expect(sec.getByTestId("chain-row")).toHaveCount(chains.length);
  // the section fills the tab area (no inner scroll of the shell)
  const box = await sec.boundingBox();
  const main = await page.getByTestId("main-tab-mods").boundingBox();
  expect(box!.height).toBeGreaterThan(main!.height - 80);
  if (chains.length > 1) {
    const c = chains[chains.length - 1];
    await page.goto(`/main#/mods/chains/${encodeURIComponent(c.id)}`);
    await page.reload();
    await expect(sec.getByTestId("chain-title")).toHaveText(c.name);
  }
  const r = await (await request.post("/api/mod/show_tk")).json();          // "Старый вид" in the sandbox
  expect(r.mock).toBe(true);
  // the chains SSE /api/events is open while the section is mounted; the shell stays functional after leaving
  await page.getByTestId("nav-overview").click();
  await expect(page.getByTestId("main-tab-overview")).toBeVisible();
  expect(errs).toEqual([]);
});

test("mods: POST /mods/chains/show -> SSE navigate opens the section in an open shell", async ({ page, request }) => {
  await page.goto("/main#/mods/profiles");
  await expect(page.getByTestId("mods-section-profiles")).toBeVisible();
  await expect.poll(async () => (await (await request.post("/api/main/mods/chains/show", { data: {} })).json()).shells,
    { timeout: 10_000 }).toBeGreaterThan(0);
  await expect(page.getByTestId("mods-section-chains")).toBeVisible();
});

test("mods API: card actions, memberships, sections", async ({ request }) => {
  const bad = await request.post("/api/main/mods/profiles/action",
    { data: { action: { kind: "mod", id: "set_ip", args: ["1"] }, text: "abc", validate: "ip" } });
  expect(bad.status()).toBe(422);
  expect(JSON.stringify(await bad.json())).toContain("Это не IP-адрес.");
  const ok = await (await request.post("/api/main/mods/profiles/action",
    { data: { action: { kind: "mod", id: "set_ip", args: ["1"] }, text: "1.2.3.4", validate: "ip" } })).json();
  expect(ok.delivered).toBe("queued");
  const nav = await (await request.post("/api/main/mods/profiles/action",
    { data: { action: { kind: "host", cmd: "view.section", args: ["sys:profile"] } } })).json();
  expect(nav.navigate).toEqual({ tab: "overview", section: "sys:profile" });
  const m = await (await request.get("/api/main/mods/apps/memberships?sid=Proxy-2")).json();
  expect(m.memberships.map((x: { title: string; position: number }) => `${x.title} #${x.position}`))
    .toEqual(["Приложение1 › Discord · VLESS #2", "Приложение1 › Telegram · VLESS #1"]);
  const s = await (await request.get("/api/main/mods/sections?key=sys:profile")).json();
  expect(s.sections[0].mod).toBe("profiles");
  const st = await (await request.get("/api/main/mods/chains/status")).json();
  expect(st).toMatchObject({ id: "chains", running: true });
});

test("mods ⚙: «Цепочки» - Главный узел, right after it Резервный узел (its service chain after the main node card; off hides it)", async ({ page, request }) => {
  await request.put("/api/settings/parallel_nodes", { data: { enabled: true } });
  try {
    await page.goto("/main#/mods/apps");
    await page.getByTestId("mods-menu-btn").click();
    const menu = page.getByTestId("mods-menu");
    const block = menu.getByTestId("mods-chains-block");
    await expect(block).toBeVisible();
    const rows = await block.locator('[data-testid="mods-systun-row"], [data-testid="mods-rsv-row"]')
      .evaluateAll((els) => els.map((e) => e.getAttribute("data-testid")));
    expect(rows).toEqual(["mods-systun-row", "mods-rsv-row"]);
    const sw = block.getByTestId("mods-rsv");
    await expect(sw).toHaveAttribute("data-state", "checked");
    const put = page.waitForResponse((r) => r.url().endsWith("/api/settings/parallel_nodes") && r.request().method() === "PUT");
    await sw.click();
    expect(JSON.parse((await put).request().postData() ?? "{}")).toEqual({ enabled: false });
    await expect(sw).toHaveAttribute("data-state", "unchecked");
    expect(await (await request.get("/api/settings/parallel_nodes")).json()).toEqual({ enabled: false });
    await page.keyboard.press("Escape");
    // the chains section: no card «Резервный узел» (its service chain is hidden, not deleted)
    await page.goto("/main#/mods/chains");
    await expect(page.getByTestId("chain-row").first()).toBeVisible({ timeout: 15_000 });
    await expect(page.locator('[data-testid="chain-row"][data-reserve="1"]')).toHaveCount(0);
    // on again from the same ⚙ -> the card right after the main node, «открыть» opens the chain (ChainDetail + the block)
    await page.getByTestId("mods-menu-btn").click();
    await page.getByTestId("mods-rsv").click();
    await expect(page.getByTestId("mods-rsv")).toHaveAttribute("data-state", "checked");
    await page.getByTestId("mods-rsv-open").click();
    await expect(page.getByTestId("rsvchain-block")).toBeVisible({ timeout: 10_000 });
    await expect(page.getByTestId("chain-title")).toBeVisible();
    const row = page.locator('[data-testid="chain-row"][data-reserve="1"]');
    await expect(row).toHaveCount(1);
    const order = await page.getByTestId("chain-row").evaluateAll((els) => els.map((e) => (e.hasAttribute("data-systun") ? "sys" : e.getAttribute("data-reserve") ? "rsv" : "chain")));
    const firstNonSys = order.findIndex((x) => x !== "sys");
    expect(firstNonSys).toBeGreaterThanOrEqual(0);
    expect(order[firstNonSys]).toBe("rsv");
  } finally {
    await request.put("/api/settings/parallel_nodes", { data: { enabled: true } });
  }
});
