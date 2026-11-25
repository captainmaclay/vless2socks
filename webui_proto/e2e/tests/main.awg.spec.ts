import { expect, test, type Page } from "@playwright/test";

/** AmneziaWG multi-engine selector, bind interface, honest probe & error states across Settings, Proxies and Overview
 * over the SANDBOX backend. Serial (one shared sandbox per shard). */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

test.afterAll(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

const openProxy = async (page: Page, sid: string) => {
  await page.goto(`/main#/proxies/${sid}`);
  await expect(page.getByTestId(`proxies-tabpanel-${sid}`)).toBeVisible();
  return page.getByTestId(`proxies-tabpanel-${sid}`);
};

test("awg: Settings shows engine selector (default auto), engine badges, persists engine and bind interface on reload", async ({ page }) => {
  await page.goto("/main#/settings");
  await expect(page.getByTestId("settings-page")).toBeVisible();

  const sel = page.getByTestId("opt-awg-engine");
  await expect(sel).toBeVisible();
  await expect(sel).toHaveValue("auto");

  const list = page.getByTestId("opt-awg-engines-list");
  await expect(list).toBeVisible();
  await expect(page.getByTestId("opt-awg-engine-badge-mihomo")).toHaveAttribute("data-installed", "1");
  await expect(page.getByTestId("opt-awg-engine-badge-xray-native")).toHaveAttribute("data-installed", "1");
  await expect(page.getByTestId("opt-awg-engine-badge-awg-wireproxy")).toHaveAttribute("data-installed", "0");

  const patchReq = page.waitForRequest((r) => r.url().endsWith("/api/main/options") && r.method() === "PATCH");
  await sel.selectOption("xray-native");
  expect((await patchReq).postDataJSON()).toMatchObject({ awg_engine: "xray-native" });
  await expect(sel).toHaveValue("xray-native");

  const bind = page.getByTestId("opt-awg-bind");
  await bind.fill("Ethernet 2");
  await page.getByTestId("opt-awg-bind-save").click();
  await expect(page.getByTestId("opt-awg-bind-status")).toHaveAttribute("data-tone", "ok");

  await page.reload();
  await expect(page.getByTestId("opt-awg-engine")).toHaveValue("xray-native");
  await expect(page.getByTestId("opt-awg-bind")).toHaveValue("Ethernet 2");
});

test("awg: Proxies Proxy-5 shows AWG block, running probe on mihomo, and updates active engine on xray-native", async ({ page }) => {
  const p = await openProxy(page, "Proxy-5");
  await expect(p.getByTestId("node-awg-block")).toBeVisible();
  const sel = p.getByTestId("node-awg-engine");
  await expect(sel).toBeVisible();
  await expect(sel).toHaveValue("");

  // Start on default/auto -> mihomo with healthy HTTP/TLS/UDP probe
  await p.getByTestId("node-toggle").click();
  await expect(p.getByTestId("node-status-dot")).toHaveAttribute("data-state", "running");
  await expect(p.getByTestId("node-status-text")).toHaveText(/Работает/);
  await expect(p.getByTestId("node-awg-active-engine")).toContainText("mihomo");

  const probe = p.getByTestId("node-awg-probe");
  await expect(probe).toBeVisible();
  await expect(probe.getByTestId("node-awg-probe-http")).toHaveAttribute("data-ok", "1");
  await expect(probe.getByTestId("node-awg-probe-tls")).toHaveAttribute("data-ok", "1");
  await expect(probe.getByTestId("node-awg-probe-udp")).toHaveAttribute("data-ok", "1");

  // Switch engine to xray-native and restart -> active engine updates to xray-native
  const patchReq = page.waitForRequest((r) => r.url().endsWith("/api/main/proxies/Proxy-5") && r.method() === "PATCH");
  await sel.selectOption("xray-native");
  expect((await patchReq).postDataJSON()).toMatchObject({ awg_engine: "xray-native" });

  await p.getByTestId("node-apply").click();
  await expect(p.getByTestId("node-awg-active-engine")).toContainText("xray-native");
  await expect(p.getByTestId("node-status-dot")).toHaveAttribute("data-state", "running");
});

test("awg: Proxy-5 on awg-wireproxy shows honest error state (not stuck in starting) and Overview shows unhealthy dot", async ({ page }) => {
  const p = await openProxy(page, "Proxy-5");
  const sel = p.getByTestId("node-awg-engine");
  await sel.selectOption("awg-wireproxy");
  await expect(sel).toHaveValue("awg-wireproxy");

  await p.getByTestId("node-toggle").click();
  await expect(p.getByTestId("node-status-dot")).toHaveAttribute("data-state", "error");
  await expect(p.getByTestId("node-status-text")).toHaveText("Нет подключения");
  await expect(p.getByTestId("node-status-text")).not.toContainText("Запуск");
  await expect(p.getByTestId("node-awg-error")).toContainText("TLS timeout");

  const probe = p.getByTestId("node-awg-probe");
  await expect(probe).toBeVisible();
  await expect(probe.getByTestId("node-awg-probe-http")).toHaveAttribute("data-ok", "1");
  await expect(probe.getByTestId("node-awg-probe-tls")).toHaveAttribute("data-ok", "0");
  await expect(probe.getByTestId("node-awg-probe-udp")).toHaveAttribute("data-ok", "na");

  // Overview reflects unhealthy dot on Proxy-5
  await page.goto("/main#/overview");
  await expect(page.getByTestId("ov-page")).toBeVisible();
  const dot = page.getByTestId("ov-card-Proxy-5-dot").first();
  await expect(dot).toBeVisible();
  await expect(dot).toHaveAttribute("data-state", "unhealthy");
  await expect(page.getByTestId("ov-card-Proxy-5-unhealthy").first()).toContainText("TLS timeout");
});
