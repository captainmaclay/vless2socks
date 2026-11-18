import { expect, test, type Page } from "@playwright/test";

/** "Напрямую, мимо TUN" of a node (build/system_tun_brief.md, addendum 16.11.2026) in the main window over the SANDBOX:
 * the Overview card menu + ↗ mark, the Proxies panel switch + note, the whitelist of the main node settings. */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
  expect((await request.put("/api/settings/system_tun", { data: { enabled: false } })).ok()).toBe(true);
});

test.afterAll(async ({ request }) => {
  await request.post("/api/main/sandbox/reset");
  await request.post("/api/sandbox/reset");
});

const card = (page: Page, sid: string) => page.getByTestId(`ov-card-${sid}`).first();
const direct = async (request: import("@playwright/test").APIRequestContext) =>
  ((await (await request.get("/api/settings/system_tun")).json()).direct ?? []) as { kind: string; id: string; socket: number | null }[];

test("overview: card menu «Напрямую, мимо TUN» -> ↗ mark, note while the main node is off, whitelist", async ({ page, request }) => {
  await page.goto("/main#/overview");
  await expect(card(page, "Proxy-6")).toBeVisible();
  await expect(page.getByTestId("ov-card-Proxy-6-direct")).toHaveCount(0);
  const ctx = async () => {
    await card(page, "Proxy-6").click({ button: "right", position: { x: 200, y: 10 } });
    await expect(page.getByTestId("ov-ctx-tun-bypass")).toBeVisible();
  };
  await ctx();
  await expect(page.getByTestId("ov-ctx-tun-bypass")).toContainText("Напрямую, мимо TUN");
  await expect(page.getByTestId("ov-ctx-tun-bypass-note")).toHaveText("действует при включённом главном узле TUN");
  await expect(page.getByTestId("ov-ctx-tun-bypass")).toHaveAttribute("data-state", "unchecked");
  await page.getByTestId("ov-ctx-tun-bypass").click();
  await expect(page.getByTestId("ov-card-Proxy-6-direct")).toBeVisible();
  expect((await direct(request)).some((d) => d.kind === "node" && d.id === "Proxy-6")).toBe(true);
  await ctx();
  await expect(page.getByTestId("ov-ctx-tun-bypass")).toHaveAttribute("data-state", "checked");
  await page.getByTestId("ov-ctx-tun-bypass").click();
  await expect(page.getByTestId("ov-card-Proxy-6-direct")).toHaveCount(0);
  expect((await direct(request)).some((d) => d.kind === "node" && d.id === "Proxy-6")).toBe(false);
});

test("proxies: panel switch «Напрямую, мимо TUN» -> ↗ in the list; no note while the main node is on", async ({ page, request }) => {
  await page.goto("/main#/proxies/Proxy-3");
  const sw = page.getByTestId("node-tun-bypass");
  await expect(sw).toBeVisible();
  await expect(sw).toHaveAttribute("data-state", "unchecked");
  await expect(page.getByTestId("node-tun-bypass-note")).toHaveText("действует при включённом главном узле TUN");
  await sw.click();
  await expect(sw).toHaveAttribute("data-state", "checked");
  await expect(page.getByTestId("node-tun-bypass-mark")).toBeVisible();
  await expect(page.getByTestId("proxies-direct-Proxy-3")).toBeVisible();
  const d = (await direct(request)).find((x) => x.kind === "node" && x.id === "Proxy-3");
  expect(d?.socket).toBeTruthy();
  // the main node on: the note goes away (after a reload: the setting is cached for a few seconds)
  expect((await request.put("/api/settings/system_tun", { data: { enabled: true } })).ok()).toBe(true);
  await page.reload();
  await expect(page.getByTestId("node-tun-bypass")).toHaveAttribute("data-state", "checked");
  await expect(page.getByTestId("node-tun-bypass-note")).toHaveCount(0);
  await page.getByTestId("node-tun-bypass").click();
  await expect(page.getByTestId("node-tun-bypass")).toHaveAttribute("data-state", "unchecked");
  await expect(page.getByTestId("proxies-direct-Proxy-3")).toHaveCount(0);
});
