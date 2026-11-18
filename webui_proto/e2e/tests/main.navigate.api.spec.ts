import { expect, test, type Page } from "@playwright/test";

/** POST /api/main/navigate (15.11.2026, app_window --app main --route <r> of a second start; docs/main/API_MAIN.md):
 * every open shell gets SSE «navigate» {tab, sub} and goes to #/<route> (Моды sections get their sub: profiles / apps /
 * chains/<cid>). Codes 422 for a bad route. SANDBOX backend, the sandbox is reset before each test. */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

/** In-page EventSource on /api/main/events collecting the named events into window.__ev. */
async function sse(page: Page, names: string[]) {
  await page.goto("/api/main/meta");
  await page.evaluate((ns) => {
    const w = window as unknown as { __ev: [string, unknown][]; __es: EventSource };
    w.__ev = [];
    w.__es = new EventSource("/api/main/events");
    for (const n of ["host", ...ns]) w.__es.addEventListener(n, (e) => w.__ev.push([n, JSON.parse((e as MessageEvent).data)]));
  }, names);
  await expect.poll(() => events(page, "host")).not.toHaveLength(0);
}
const events = (page: Page, name: string) =>
  page.evaluate((n) => (window as unknown as { __ev: [string, unknown][] }).__ev.filter((e) => e[0] === n).map((e) => e[1]), name);

async function openShell(page: Page, hash = "#/overview") {
  await page.goto(`/main${hash}`);
  await expect(page.getByTestId("main-shell")).toBeVisible();
  await expect(page.getByTestId("main-mode")).toBeVisible();
  // the shell's own SSE stream is open once «host» arrived: the mode badge renders after /meta; give the stream a beat
  await page.waitForTimeout(300);
}

test("navigate API: {route} variants -> SSE «navigate» {tab, sub}, reply {ok, tab, sub, route, shells}", async ({ page, request }) => {
  await sse(page, ["navigate"]);
  const cases: [unknown, string, string[]][] = [
    [{ route: "mods/profiles" }, "mods", ["profiles"]],
    [{ route: "#/mods/apps/discord/" }, "mods", ["apps", "discord"]],
    [{ route: "/main#/mods/chains/chain-8" }, "mods", ["chains", "chain-8"]],
    [{ route: "mods/apps/my%20app" }, "mods", ["apps", "my app"]],
    [{ route: "overview" }, "overview", []],
    [{ tab: "settings" }, "settings", []],
    [{ tab: "mods", sub: ["chains", "c-1"] }, "mods", ["chains", "c-1"]],
  ];
  for (const [body, tab, sub] of cases) {
    const r = await request.post("/api/main/navigate", { data: body });
    expect(r.status(), JSON.stringify(body)).toBe(200);
    const d = await r.json();
    expect(d).toMatchObject({ ok: true, tab, sub, route: [tab, ...sub].join("/") });
    expect(d.shells).toBeGreaterThan(0);
    await expect.poll(() => events(page, "navigate")).toContainEqual({ tab, sub });
  }
});

test("navigate API: bad routes -> 422, nothing emitted", async ({ page, request }) => {
  await sse(page, ["navigate"]);
  for (const body of [{ route: "" }, { route: "nosuch/tab" }, { route: "///" }, {}, { tab: "mods", sub: "profiles" },
    { route: "mods/" + "x".repeat(300) }, { route: "mods/a/b/c/d/e/f/g" }]) {
    const r = await request.post("/api/main/navigate", { data: body });
    expect(r.status(), JSON.stringify(body)).toBe(422);
  }
  await page.waitForTimeout(500);
  expect(await events(page, "navigate")).toHaveLength(0);
});

test("navigate API: an open shell goes to #/mods/profiles, #/mods/apps, #/mods/chains/<cid>, #/settings", async ({ page, request }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  await openShell(page);
  await expect(page.getByTestId("main-tab-overview")).toBeVisible();

  const go = async (route: string) => {
    await expect(async () => {   // the shell's stream may still be connecting right after the load
      const d = await (await request.post("/api/main/navigate", { data: { route } })).json();
      expect(d.shells).toBeGreaterThan(0);
    }).toPass({ timeout: 8_000 });
  };

  await go("mods/profiles");
  await expect(page).toHaveURL(/#\/mods\/profiles$/);
  await expect(page.getByTestId("main-tab-mods")).toBeVisible();
  await expect(page.getByTestId("mods-tab-profiles")).toHaveAttribute("data-active", "true");
  await expect(page.getByTestId("nav-mods")).toHaveAttribute("data-active", "true");

  await go("mods/apps");
  await expect(page).toHaveURL(/#\/mods\/apps$/);
  await expect(page.getByTestId("mods-tab-apps")).toHaveAttribute("data-active", "true");

  await go("mods/chains/c-1");
  await expect(page).toHaveURL(/#\/mods\/chains\/c-1$/);
  await expect(page.getByTestId("mods-tab-chains")).toHaveAttribute("data-active", "true");

  await go("settings");
  await expect(page).toHaveURL(/#\/settings$/);
  await expect(page.getByTestId("main-tab-settings")).toBeVisible();

  await go("overview");
  await expect(page).toHaveURL(/#\/overview$/);
  await expect(page.getByTestId("main-tab-overview")).toBeVisible();
  expect(errs).toEqual([]);
});

test("navigate API: two open shells both follow; the start page /main#/<route> opens on the section", async ({ browser, request }) => {
  const ctx = await browser.newContext();
  const a = await ctx.newPage();
  const b = await ctx.newPage();
  // app_window's first start opens the window right on /main#/<route>
  await openShell(a, "#/mods/profiles");
  await expect(a.getByTestId("mods-tab-profiles")).toHaveAttribute("data-active", "true");
  await openShell(b, "#/proxies");
  await expect(async () => {
    const d = await (await request.post("/api/main/navigate", { data: { route: "mods/apps" } })).json();
    expect(d.shells).toBeGreaterThanOrEqual(2);
  }).toPass({ timeout: 8_000 });
  for (const p of [a, b]) {
    await expect(p).toHaveURL(/#\/mods\/apps$/);
    await expect(p.getByTestId("mods-tab-apps")).toHaveAttribute("data-active", "true");
  }
  await ctx.close();
});
