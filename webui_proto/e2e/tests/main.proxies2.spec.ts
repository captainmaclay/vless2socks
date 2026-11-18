import { expect, test, type Page } from "@playwright/test";
import { noHorizontalScroll } from "./helpers";

/** Tab "Прокси", part 2 (what main.proxies.spec.ts does not cover): route actions (#/proxies/_add, _add_<kind>,
 * _batch, _sub, _migrate), an unknown sid, search by port / #number / protocol / sid, "Освободить порт" (confirm),
 * Killswitch check on a running node, inline-edit edges, 📋 copy without showing, API errors shown to the user
 * (route-mocked), the 390px layout. SANDBOX backend, serial (one sandbox per shard). */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

const open = async (page: Page, sid: string) => {
  await page.goto(`/main#/proxies/${sid}`);
  await expect(page.getByTestId(`proxies-tabpanel-${sid}`)).toBeVisible();
  return page.getByTestId(`proxies-tabpanel-${sid}`);
};
const tabIds = (page: Page) =>
  page.locator('[data-testid^="proxies-tab-"]').evaluateAll((els) => els.map((e) => e.getAttribute("data-testid")!.slice(12)));

test("proxies2: route actions - _add creates and opens a node; _add_wireguard Cancel creates nothing; _batch / _sub / _migrate open their dialogs", async ({ page, request }) => {
  await open(page, "Proxy-4");
  await page.goto("/main#/proxies/_add");
  await expect(page).toHaveURL(/#\/proxies\/Proxy-9$/);
  await expect(page.getByTestId("proxies-tabpanel-Proxy-9")).toBeVisible();
  await expect(page.getByText(/Добавлен Proxy 9 :\d+/).first()).toBeVisible();
  await page.goto("/main#/proxies/_add_wireguard");
  await expect(page.getByTestId("wg-dialog")).toHaveAttribute("data-kind", "wireguard");
  await expect(page).toHaveURL(/#\/proxies\/Proxy-9$/);                               // the route action is not kept
  await page.getByTestId("wg-dialog").getByRole("button", { name: "Отмена" }).click();
  await expect(page.getByTestId("wg-dialog")).toHaveCount(0);
  expect((await (await request.get("/api/main/proxies")).json()).items).toHaveLength(9);
  await page.goto("/main#/proxies/_add_amneziawg");
  await expect(page.getByTestId("wg-dialog")).toHaveAttribute("data-kind", "amneziawg");
  await page.keyboard.press("Escape");
  await page.goto("/main#/proxies/_add_socks5");
  await expect(page.getByTestId("socks-dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await page.goto("/main#/proxies/_batch");
  await expect(page.getByTestId("cb-dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await page.goto("/main#/proxies/_sub");
  await expect(page.getByTestId("sub-dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await page.goto("/main#/proxies/_migrate");
  await expect(page.getByTestId("ob-migrate-dialog")).toBeVisible();
  await expect(page.getByTestId("ob-migrate-row-Proxy-8")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("ob-migrate-dialog")).toHaveCount(0);
  expect((await (await request.get("/api/main/proxies")).json()).items).toHaveLength(9);
});

test("proxies2: an unknown sid shows the first node; the deleted node -> the neighbour", async ({ page }) => {
  await page.goto("/main#/proxies/Proxy-99");
  await expect(page.getByTestId("proxies-page")).toBeVisible();
  await expect(page.getByTestId("proxies-tabpanel-Proxy-1")).toBeVisible();
  await expect(page.getByTestId("proxies-tab-Proxy-1")).toHaveAttribute("aria-selected", "true");
  const p = await open(page, "Proxy-6");
  await p.getByTestId("node-delete").click();
  await expect(page.getByTestId("del-dialog")).toBeVisible();
  await page.getByTestId("del-confirm").click();
  await expect(page.getByTestId("proxies-tab-Proxy-6")).toHaveCount(0);
  await expect(page).toHaveURL(/#\/proxies\/Proxy-5$/);                               // the one above it
  await expect(page.getByTestId("proxies-tabpanel-Proxy-5")).toBeVisible();
});

test("proxies2: search by port, #number, protocol, sid and country; case-insensitive; cleared -> all", async ({ page }) => {
  await open(page, "Proxy-1");
  const s = page.getByTestId("proxies-search");
  await s.fill("1086");
  expect(await tabIds(page)).toEqual(["Proxy-6"]);
  await s.fill("#7");
  expect(await tabIds(page)).toEqual(["Proxy-7"]);
  await s.fill("OPENVPN");
  expect(await tabIds(page)).toEqual(["Proxy-7"]);
  await s.fill("amneziawg");
  expect(await tabIds(page)).toEqual(["Proxy-5"]);
  await s.fill("proxy-8");
  expect(await tabIds(page)).toEqual(["Proxy-8"]);
  await s.fill("de");                                                                  // DE Frankfurt, DE On-Bridge (names / country)
  expect(await tabIds(page)).toEqual(["Proxy-2", "Proxy-8"]);
  await expect(page.getByTestId("proxies-count")).toHaveText(/2 из 8/);
  // the panel of the open node stays while it is filtered out
  await expect(page.getByTestId("proxies-tabpanel-Proxy-1")).toBeVisible();
  await s.fill("   ");
  expect(await tabIds(page)).toHaveLength(8);
  await expect(page.getByTestId("proxies-count")).toHaveText(/Прокси: 8/);
});

test("proxies2: «Освободить порт» asks (danger), Cancel keeps the node running, OK stops it and says what was freed", async ({ page, request }) => {
  const p = await open(page, "Proxy-4");
  await expect(p.getByTestId("node-status-dot")).toHaveAttribute("data-state", "running");
  await p.getByTestId("node-free-port").click();
  await expect(page.getByTestId("confirm-text")).toContainText("1084 и 11084, узел будет остановлен");
  await page.getByTestId("confirm-cancel").click();
  await expect(page.getByTestId("confirm-dialog")).toHaveCount(0);
  expect((await (await request.get("/api/main/proxies/Proxy-4")).json()).node.running).toBe(true);
  await p.getByTestId("node-free-port").click();
  await page.getByTestId("confirm-ok").click();
  await expect(page.getByText("Порты 1084 и 11084 свободны").first()).toBeVisible();
  await expect(p.getByTestId("node-status-text")).toHaveText("SOCKS5 — остановлен");
  // a stopped node: no "will be stopped" in the question
  await p.getByTestId("node-free-port").click();
  await expect(page.getByTestId("confirm-text")).not.toContainText("будет остановлен");
  await page.getByTestId("confirm-cancel").click();
});

test("proxies2: Killswitch on a running node - the switch starts the leak check, verify shows running -> ok", async ({ page }) => {
  const p = await open(page, "Proxy-2");
  await p.getByTestId("node-killswitch").click();
  await expect(p.getByTestId("node-ks-badge")).toHaveText("АКТИВЕН");
  await expect(p.getByTestId("node-ks-result")).toHaveAttribute("data-state", "ok", { timeout: 10_000 });
  await expect(p.getByTestId("node-ks-result")).toContainText("Утечек нет");
  await p.getByTestId("node-verify-ks").click();
  await expect(page.getByText("Проверка защиты от утечек запущена").first()).toBeVisible();
  await expect(p.getByTestId("node-ks-result")).toHaveAttribute("data-state", "running");
  await expect(p.getByTestId("node-ks-result")).toHaveAttribute("data-state", "ok", { timeout: 10_000 });
  await p.getByTestId("node-killswitch").click();
  await expect(p.getByTestId("node-ks-badge")).toHaveText("ВЫКЛ");
});

test("proxies2: inline edits - Esc cancels, empty name -> the service name, port edge values and the HTTP hint", async ({ page }) => {
  const p = await open(page, "Proxy-6");
  await p.getByTestId("node-name-edit").click();
  await p.getByTestId("node-name-input").fill("Не сохранится");
  await p.getByTestId("node-name-input").press("Escape");
  await expect(p.getByTestId("node-name")).toHaveText("SOCKS local");
  await p.getByTestId("node-name-edit").click();
  await p.getByTestId("node-name-input").fill("   ");
  await p.getByTestId("node-name-input").press("Enter");
  await expect(p.getByTestId("node-name")).toHaveText("Proxy-6");
  await expect(page.getByTestId("proxies-tab-Proxy-6")).toContainText("Proxy-6");
  for (const bad of ["0", "55536", "12a", "-5"]) {
    await p.getByTestId("node-port").fill(bad);
    await expect(p.getByTestId("node-listen-error")).toContainText("1..55535");
    await expect(p.getByTestId("node-listen-save")).toBeDisabled();
  }
  await p.getByTestId("node-port").fill("55535");
  await expect(p.getByText("HTTP-порт: 65535")).toBeVisible();
  await expect(p.getByTestId("node-listen-error")).toHaveCount(0);
  await p.getByTestId("node-listen-save").click();
  await expect(page.getByText("Адрес сохранён - заработает после перезапуска").first()).toBeVisible();
  await expect(page.getByTestId("proxies-tab-Proxy-6")).toContainText(":55535");
  // the port of another node's HTTP listener is taken (server check)
  await p.getByTestId("node-port").fill("11084");
  await p.getByTestId("node-listen-save").click();
  await expect(p.getByTestId("node-listen-error")).toContainText("занят узлом US WireGuard");
});

test("proxies2: 📋 copies the link of a non-VLESS node without putting it on the page", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const p = await open(page, "Proxy-6");
  await expect(p.getByTestId("node-upstream-summary")).toContainText("198.51.100.77:1080");
  const reqP = page.waitForRequest((r) => r.url().endsWith("/api/main/proxies/Proxy-6/secret"));
  await p.getByTestId("node-url-copy").click();
  await reqP;
  await expect(page.getByText("Ссылка скопирована").first()).toBeVisible();
  const clip = await page.evaluate(() => navigator.clipboard.readText());
  expect(clip).toMatch(/^socks5:\/\//);
  expect(clip).toContain("sandbox-pass-07");
  expect(await page.content()).not.toContain("sandbox-pass-07");
  // OpenVPN: no 📋 (the profile is not a link)
  const p7 = await open(page, "Proxy-7");
  await expect(p7.getByTestId("node-upstream-summary")).toBeVisible();
  await expect(p7.getByTestId("node-url-copy")).toHaveCount(0);
});

test("proxies2: API errors - list 503, node 503, start refused (reserved) marks the node, a flag refusal reverts the switch", async ({ page }) => {
  await page.route("**/api/main/proxies", (r) => r.request().method() === "GET"
    ? r.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: { detail: "Хост vless2socks не отвечает", code: "host_down" } }) })
    : r.continue());
  await page.goto("/main#/proxies/Proxy-1");
  await expect(page.getByTestId("proxies-error")).toHaveText("Хост vless2socks не отвечает", { timeout: 15_000 });
  await page.unroute("**/api/main/proxies");
  await page.route("**/api/main/proxies/Proxy-3", (r) => r.request().method() === "GET"
    ? r.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: "хост не отвечает" }) })
    : r.continue());
  await page.goto("/main#/proxies/Proxy-3");
  await page.reload();
  await expect(page.getByTestId("proxies-node-error")).toHaveText("хост не отвечает", { timeout: 15_000 });
  await page.unroute("**/api/main/proxies/Proxy-3");
  const p = await open(page, "Proxy-5");
  await page.route("**/api/main/proxies/Proxy-5/toggle", (r) => r.fulfill({ status: 409, contentType: "application/json",
    body: JSON.stringify({ detail: { detail: "KZ AmneziaWG: зарезервирован цепочкой Офис", code: "reserved" } }) }));
  await p.getByTestId("node-toggle").click();
  await expect(page.getByText("KZ AmneziaWG: зарезервирован цепочкой Офис").first()).toBeVisible();
  await expect(p.getByTestId("node-status-dot")).toHaveAttribute("data-state", "reserved");
  await page.route("**/api/main/proxies/Proxy-5", (r) => r.request().method() === "PATCH"
    ? r.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ detail: { detail: "отказ хоста", code: "refused" } }) })
    : r.continue());
  await expect(p.getByTestId("node-flag-work")).toHaveAttribute("data-state", "unchecked");
  await p.getByTestId("node-flag-work").click();
  await expect(page.getByText("отказ хоста").first()).toBeVisible();
  await expect(p.getByTestId("node-flag-work")).toHaveAttribute("data-state", "unchecked");
});

test("proxies2: 390px - list above the panel, no horizontal scroll, dialogs inside the viewport", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const p = await open(page, "Proxy-4");
  await noHorizontalScroll(page);
  const aside = await page.getByTestId("proxies-search").boundingBox();
  const head = await p.getByTestId("node-status-text").boundingBox();
  expect(aside!.y).toBeLessThan(head!.y);                                              // stacked: the list on top
  await page.getByTestId("proxies-tab-Proxy-6").click();
  const p6 = page.getByTestId("proxies-tabpanel-Proxy-6");
  await expect(p6).toBeVisible();
  await noHorizontalScroll(page);
  await p6.getByTestId("node-free-port").scrollIntoViewIfNeeded();
  await p6.getByTestId("node-free-port").click();
  const d = await page.getByTestId("confirm-dialog").boundingBox();
  expect(d!.x).toBeGreaterThanOrEqual(0);
  expect(d!.x + d!.width).toBeLessThanOrEqual(390);
  await page.getByTestId("confirm-cancel").click();
  await p6.getByTestId("node-upstream-edit").scrollIntoViewIfNeeded();
  await p6.getByTestId("node-upstream-edit").click();
  const s = await page.getByTestId("socks-dialog").boundingBox();
  expect(s!.x).toBeGreaterThanOrEqual(0);
  expect(s!.x + s!.width).toBeLessThanOrEqual(390);
  await page.keyboard.press("Escape");
  await page.getByTestId("proxies-add").click();
  const m = await page.getByTestId("proxies-add-menu").boundingBox();
  expect(m!.x + m!.width).toBeLessThanOrEqual(390);
  await page.keyboard.press("Escape");
  await noHorizontalScroll(page);
});
