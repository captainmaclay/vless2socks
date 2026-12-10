import { expect, test, type Page } from "@playwright/test";

/** The separate "Пульт профилей" window (/profiles, app_window.py --app profiles) over the SANDBOX backend: the same
 * ProfilesSection as #/mods/profiles without the shell; the ⚙ "Отдельное окно" item of the embedded section asks the
 * host to open it (POST /api/main/mods/profiles/window, route-fulfilled - no real window). */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

const cardIds = (page: Page) =>
  page.locator('[data-testid^="prof-card-"][data-id]').evaluateAll((els) => els.map((e) => Number(e.getAttribute("data-id"))));

test("profiles window: /profiles shows the cards without the shell, title, no errors", async ({ page }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  await page.goto("/profiles");
  await expect(page.getByTestId("profiles-window")).toBeVisible();
  await expect(page.getByTestId("mods-section-profiles")).toBeVisible();
  await expect(page.getByTestId("prof-card-1")).toBeVisible();
  expect(await cardIds(page)).toEqual([1, 2, 3, 4]);
  await expect(page.getByTestId("prof-card-1-name")).toHaveText("Основной");
  await expect(page.getByTestId("prof-link")).toHaveAttribute("data-live", "true");
  await expect(page).toHaveTitle("Пульт профилей - vless2socks");
  await expect(page.getByTestId("main-shell")).toHaveCount(0);
  await expect(page.getByTestId("nav-overview")).toHaveCount(0);
  await page.getByTestId("prof-gear").click();
  await expect(page.getByTestId("prof-gear-menu")).toBeVisible();
  await expect(page.getByTestId("prof-gear-separate")).toHaveCount(0);
  await expect(page.getByTestId("prof-gear-window")).toHaveCount(0);
  await page.keyboard.press("Escape");
  expect(errs).toEqual([]);
});

test("profiles window: index.html is never cached (a stale one after a rebuild = a dark window)", async ({ request }) => {
  for (const p of ["/profiles", "/main", "/", "/index.html"]) {
    const r = await request.get(p);
    expect(r.ok(), p).toBe(true);
    expect(r.headers()["cache-control"] ?? "", p).toContain("no-store");
  }
});

test("profiles window: a failed lazy chunk (vite:preloadError) reloads once, not again within 30 s", async ({ page }) => {
  await page.goto("/profiles");
  await expect(page.getByTestId("prof-card-1")).toBeVisible();
  await page.evaluate(() => sessionStorage.removeItem("v2s-preload-reload"));
  const fire = () => page.evaluate(() => {
    const e = new Event("vite:preloadError", { cancelable: true });
    window.dispatchEvent(e);
    return e.defaultPrevented;
  });
  const nav = page.waitForEvent("framenavigated");
  expect(await fire()).toBe(true);                     // handled: reload instead of the error
  await nav;
  await expect(page.getByTestId("prof-card-1")).toBeVisible();
  expect(await fire()).toBe(false);                    // the second one within 30 s goes to the ErrorBoundary
  await expect(page.getByTestId("prof-card-1")).toBeVisible();
});

test("profiles window: ?app=profiles works too", async ({ page }) => {
  await page.goto("/?app=profiles");
  await expect(page.getByTestId("profiles-window")).toBeVisible();
  await expect(page.getByTestId("prof-card-1")).toBeVisible();
});

test("profiles window: narrow 560x900 - no horizontal scroll, header fits, cards scroll inside", async ({ page }) => {
  await page.setViewportSize({ width: 560, height: 900 });
  await page.goto("/profiles");
  await expect(page.getByTestId("prof-card-4")).toBeVisible();
  for (const v of ["S", "M", "L"]) {
    await page.getByTestId(`prof-density-${v}`).click();
    const m = await page.evaluate(() => ({
      doc: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      win: document.querySelector('[data-testid="profiles-window"]')!.scrollWidth - document.querySelector('[data-testid="profiles-window"]')!.clientWidth,
    }));
    expect(m.doc, `density ${v}`).toBeLessThanOrEqual(0);
    expect(m.win, `density ${v}`).toBeLessThanOrEqual(0);
  }
  for (const id of ["prof-create", "prof-gear", "prof-select", "prof-wsl-restart", "prof-sort"]) {
    const b = (await page.getByTestId(id).boundingBox())!;
    expect(b.x + b.width, id).toBeLessThanOrEqual(560);
  }
  // the page itself does not scroll - the cards list does
  expect(await page.evaluate(() => document.documentElement.scrollHeight <= window.innerHeight + 1)).toBe(true);
});

test("profiles window: ⚙ 'Отдельное окно' in #/mods/profiles posts /api/main/mods/profiles/window", async ({ page }) => {
  const posts: string[] = [];
  await page.route("**/api/main/mods/profiles/window", async (r) => {
    posts.push(r.request().method());
    await r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ started: true, mock: true }) });
  });
  await page.goto("/main#/mods/profiles");
  await expect(page.getByTestId("prof-card-1")).toBeVisible();
  await page.getByTestId("prof-gear").click();
  await expect(page.getByTestId("prof-gear-window")).toHaveCount(0);
  await page.getByTestId("prof-gear-separate").click();
  await expect(page.getByText("Пульт профилей: отдельное окно открывается")).toBeVisible();
  expect(posts).toEqual(["POST"]);
});

/** Card menus (⋮, ··· service names, right click) at a narrow window: the whole menu inside the viewport, nothing
 * clipped on the left/right (user bug 16.11: the context menu was wider than the window, its left part cut off). */
for (const vp of [{ width: 560, height: 900 }, { width: 420, height: 700 }]) {
  test(`profiles window: card menus fit the window ${vp.width}x${vp.height}`, async ({ page }) => {
    await page.setViewportSize(vp);
    await page.goto("/profiles");
    await expect(page.getByTestId("prof-card-4")).toBeVisible();
    const fits = async (testid: string, what: string) => {
      const menu = page.getByTestId(testid);
      await expect(menu).toBeVisible();
      await page.waitForTimeout(250);                          // zoom-in animation
      const m = await menu.evaluate((el) => {
        const b = el.getBoundingClientRect();
        const items = [...el.querySelectorAll<HTMLElement>('[role^="menuitem"],[role="group"] > div,div[class*="px-2"]')];
        return { x: b.left, r: b.right, top: b.top, bottom: b.bottom, sw: el.scrollWidth, cw: el.clientWidth,
          clipped: items.filter((i) => i.scrollWidth > i.clientWidth + 1).map((i) => i.textContent) };
      });
      expect(m.x, `${what}: left`).toBeGreaterThanOrEqual(0);
      expect(m.top, `${what}: top`).toBeGreaterThanOrEqual(0);
      expect(m.r, `${what}: right`).toBeLessThanOrEqual(vp.width);
      expect(m.bottom, `${what}: bottom`).toBeLessThanOrEqual(vp.height);
      expect(m.sw, `${what}: menu scrollWidth`).toBeLessThanOrEqual(m.cw);
      expect(m.clipped, `${what}: clipped items`).toEqual([]);
      await page.keyboard.press("Escape");
      await expect(menu).toHaveCount(0);
    };
    for (const id of [1, 4]) {
      const card = page.getByTestId(`prof-card-${id}`);
      await card.scrollIntoViewIfNeeded();
      await page.getByTestId(`prof-card-${id}-menu`).click();
      await fits("prof-dd", `card ${id} ⋮`);
      await page.getByTestId(`prof-card-${id}-sid`).click();
      await fits("prof-names-menu", `card ${id} ···`);
      const b = (await card.boundingBox())!;
      for (const fx of [0.03, 0.5, 0.97]) {
        await card.click({ button: "right", position: { x: b.width * fx, y: Math.min(b.height - 2, 10) } });
        await fits("prof-ctx", `card ${id} right click at ${fx}`);
      }
    }
  });
}
