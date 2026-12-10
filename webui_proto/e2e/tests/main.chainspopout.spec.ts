import { expect, test } from "@playwright/test";

/** The chains pop-out (16.11.2026, "поп-аут в отдельном окне цепочек"): the ⧉ button of #/mods/chains asks the host
 * to open the Цепочки view alone in its own native window (POST /api/window/chains -> app_window --app chains;
 * route-fulfilled here - no real window), and the page of that window ("/?view=chains&popout=1") shows only the
 * chains view with live data, no shell. Over the SANDBOX backend. */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

test("chains popout: the ⧉ button in #/mods/chains posts /api/window/chains", async ({ page }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  let posted = 0;
  await page.route("**/api/window/chains", async (r) => {
    expect(r.request().method()).toBe("POST");
    posted += 1;
    await r.fulfill({ json: { ok: true } });
  });
  await page.goto("/main#/mods/chains");
  const sec = page.getByTestId("mods-section-chains");
  await expect(sec).toBeVisible();
  const btn = sec.getByTestId("btn-popout");
  await expect(btn).toBeVisible();
  await expect(btn).toHaveAttribute("aria-label", "Открыть в отдельном окне");
  await btn.hover();
  await expect(page.getByRole("tooltip").first()).toContainText("в отдельном окне");
  await btn.click();
  await expect.poll(() => posted).toBe(1);
  expect(errs).toEqual([]);
});

test("chains popout: a host error shows a toast", async ({ page }) => {
  await page.route("**/api/window/chains", (r) => r.fulfill({ status: 503, json: { detail: "нет окна" } }));
  await page.goto("/main#/mods/chains");
  await page.getByTestId("mods-section-chains").getByTestId("btn-popout").click();
  await expect(page.getByText(/Отдельное окно не открылось/)).toBeVisible();
});

test("chains popout: the sandbox endpoint never starts a window", async ({ request }) => {
  const r = await request.post("/api/window/chains");
  expect(r.ok()).toBe(true);
  expect(await r.json()).toEqual({ ok: true, mock: true });
});

test("chains popout: /?view=chains&popout=1 renders only the chains view, title, live data", async ({ page }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  await page.goto("/?view=chains&popout=1");
  await expect(page.getByTestId("chains-popout")).toBeVisible();
  await expect(page).toHaveTitle("vless2socks — Цепочки");
  await expect(page.getByTestId("mode-badge")).toBeVisible();
  await expect(page.getByTestId("btn-check-all")).toBeVisible();
  await expect(page.getByTestId("btn-sets")).toBeVisible();
  await expect(page.getByTestId("btn-old-view")).toHaveCount(0);
  await expect(page.getByTestId("btn-popout")).toHaveCount(0);        // already the pop-out
  await expect(page.getByTestId("main-shell")).toHaveCount(0);        // no sidebar / top tabs
  await expect(page.getByTestId("nav-overview")).toHaveCount(0);
  await expect(page.getByTestId("mods-section-chains")).toHaveCount(0);
  expect(errs).toEqual([]);
});
