import { expect, test, type Locator, type Page } from "@playwright/test";
import { L, open, selectChain, watchConsole } from "./helpers";

const box = async (l: Locator) => {
  const b = await l.boundingBox();
  expect(b).toBeTruthy();
  return b!;
};
const edge = (page: Page, id: string) => L(page).detail().getByTestId(`rf__edge-${id}`);

async function expectStackedColumn(page: Page, hasHop1: boolean) {
  const d = L(page).detail();
  const graph = d.getByTestId("chain-graph");
  await expect(graph).toHaveAttribute("data-parallel", "1");
  const via = d.getByTestId("via-main");
  const hop0 = d.locator('[data-testid="hop-card"][data-hop="0"]');
  const badge = d.getByTestId("par-badge");
  await expect(via).toHaveAttribute("data-parallel", "1");
  await expect(badge).toHaveText("∥ параллельно");
  await expect(async () => {
    const [g, a, b, k] = await Promise.all([box(graph), box(via), box(hop0), box(badge)]);
    expect(Math.abs(a.x - b.x)).toBeLessThan(2);
    expect(a.y + a.height).toBeLessThanOrEqual(k.y + 0.5);
    expect(k.y + k.height).toBeLessThanOrEqual(b.y + 0.5);
    for (const r of [a, b, k]) {
      expect(r.x).toBeGreaterThanOrEqual(g.x - 1);
      expect(r.y).toBeGreaterThanOrEqual(g.y - 1);
      expect(r.x + r.width).toBeLessThanOrEqual(g.x + g.width + 1);
      expect(r.y + r.height).toBeLessThanOrEqual(g.y + g.height + 1);
    }
    if (hasHop1) {
      const h1 = await box(d.locator('[data-testid="hop-card"][data-hop="1"]'));
      expect(h1.x).toBeGreaterThan(a.x + a.width);
    }
  }).toPass({ timeout: 5_000 });
}

test("Through Главный TUN ON when System TUN is OFF: auto-enables TUN, starts chain, shows via-main first; OFF -> direct", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page, "?mock=1&systun=off");
  await expect(L(page).row("chain-0")).toHaveAttribute("data-systun", "off");

  // chain-3 starts stopped with tun_bypass=true
  await selectChain(page, "chain-3");
  const d = L(page).detail();
  const tm = page.getByTestId("through-main");
  const pm = page.getByTestId("parallel-main");
  await expect(tm).toHaveAttribute("data-on", "0");
  await expect(pm).toHaveAttribute("data-on", "0");
  await expect(d.getByTestId("via-main")).toHaveCount(0);

  // Turning ON auto-enables System TUN, clears tun_bypass, starts chain-3, shows via-main before hop 0
  await page.getByTestId("switch-through-main").click();
  await expect(tm).toHaveAttribute("data-on", "1");
  await expect(pm).toHaveAttribute("data-on", "0");
  await expect(L(page).row("chain-0")).toHaveAttribute("data-systun", "on");
  await expect(L(page).row("chain-3")).toHaveAttribute("data-state", "up");
  await expect(L(page).row("chain-3").getByTestId("chain-direct")).toHaveCount(0);
  await expect(page.getByText(/Through Главный TUN включён/)).toBeVisible();

  const via = d.getByTestId("via-main");
  const hop0 = d.locator('[data-testid="hop-card"][data-hop="0"]');
  await expect(via).toBeVisible();
  await expect(d.getByTestId("chain-graph")).toHaveAttribute("data-parallel", "0");
  await expect(async () => {
    const [a, b] = await Promise.all([box(via), box(hop0)]);
    expect(a.x + a.width).toBeLessThan(b.x);
  }).toPass({ timeout: 5_000 });

  // Turning OFF removes via-main and marks chain as direct (↗ прямой)
  await page.getByTestId("switch-through-main").click();
  await expect(tm).toHaveAttribute("data-on", "0");
  await expect(via).toHaveCount(0);
  await expect(L(page).row("chain-3").getByTestId("chain-direct")).toContainText("прямой");
  await expect(page.getByTestId("chain-detail-direct")).toBeVisible();
  expect(errs).toEqual([]);
});

test("Through Главный TUN and Параллельный Главный узел are mutually exclusive; parallel works on 1-hop and multi-hop ordinary chains", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);

  // Create a 1-hop ordinary chain (pick a node not used by the Main Node chain-0)
  await page.getByTestId("btn-new-chain").click();
  await page.getByTestId("dlg-picker").getByText("KZ Almaty · мост").click();
  await expect(page.getByTestId("dlg-picker")).toBeHidden();
  const d = L(page).detail();
  await expect(d.getByTestId("hop-card")).toHaveCount(1);

  const tm = page.getByTestId("through-main");
  const pm = page.getByTestId("parallel-main");
  await expect(tm).toHaveAttribute("data-on", "1");
  await expect(pm).toHaveAttribute("data-on", "0");

  // Switch to Параллельный Главный узел -> mutually exclusive, stacked 1-hop parallel column
  await page.getByTestId("switch-parallel-main").click();
  await expect(pm).toHaveAttribute("data-on", "1");
  await expect(tm).toHaveAttribute("data-on", "0");
  await expectStackedColumn(page, false);
  for (const id of ["p-pc-main", "p-pc-bridge", "p-main-end", "p-bridge-next"]) {
    await expect(edge(page, id)).toHaveClass(/par-live/);
  }

  // Switch back to Through Главный TUN -> mutually exclusive, sequential via-main before hop 0
  await page.getByTestId("switch-through-main").click();
  await expect(tm).toHaveAttribute("data-on", "1");
  await expect(pm).toHaveAttribute("data-on", "0");
  await expect(d.getByTestId("chain-graph")).toHaveAttribute("data-parallel", "0");
  await expect(d.getByTestId("par-badge")).toHaveCount(0);
  await expect(d.getByTestId("via-main")).toBeVisible();

  // Ordinary multi-hop chain (chain-2): parallel mode draws stacked column feeding hop 1
  await selectChain(page, "chain-2");
  await expect(tm).toHaveAttribute("data-on", "1");
  await page.getByTestId("switch-parallel-main").click();
  await expect(pm).toHaveAttribute("data-on", "1");
  await expect(tm).toHaveAttribute("data-on", "0");
  await expectStackedColumn(page, true);
  expect(errs).toEqual([]);
});

test("Параллельный Главный узел ON when System TUN is OFF: auto-enables System TUN and shows parallel column", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page, "?mock=1&systun=off");
  await expect(L(page).row("chain-0")).toHaveAttribute("data-systun", "off");

  await selectChain(page, "chain-2");
  const tm = page.getByTestId("through-main");
  const pm = page.getByTestId("parallel-main");
  await expect(tm).toHaveAttribute("data-on", "0");
  await expect(pm).toHaveAttribute("data-on", "0");
  await expect(L(page).detail().getByTestId("via-main")).toHaveCount(0);

  await page.getByTestId("switch-parallel-main").click();
  await expect(pm).toHaveAttribute("data-on", "1");
  await expect(tm).toHaveAttribute("data-on", "0");
  await expect(L(page).row("chain-0")).toHaveAttribute("data-systun", "on");
  await expectStackedColumn(page, true);
  expect(errs).toEqual([]);
});
