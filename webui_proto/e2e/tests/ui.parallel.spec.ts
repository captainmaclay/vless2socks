import { expect, test, type Locator, type Page } from "@playwright/test";
import { L, open, selectChain, watchConsole } from "./helpers";

// "Главный ∥ мост" (17.11.2026): On-Bridge chains with a locked exit node - the main node (TUN) and the current bridge
// work at once (active-active) up to the exit node. Chain.parallel_main (PATCH {parallel_main}, as tun_bypass) +
// Chain.parallel_paths {main, bridge}: alive / ms. The graph stacks the main node over the bridge in one column.
// 18.11.2026 (decision of the user): ANY chain but the main node may have "Прямой режим" + "Главный ∥ мост" - the
// switch is on every chain card (a chain without sub-chains runs as a front with one unit, chains_failover.solo_front);
// the mode keeps "Прямой режим" on (its switch disabled). The two paths need an exit node: an ordinary chain without
// one keeps the mode stored with a "нет конечного узла" note and a sequential graph. ?par=1 gives chain-4 a sub-chain.

const box = async (l: Locator) => {
  const b = await l.boundingBox();
  expect(b).toBeTruthy();
  return b!;
};
const edge = (page: Page, id: string) => L(page).detail().getByTestId(`rf__edge-${id}`);

/** main node over the bridge in one column, no overlap, everything inside the graph container; `bridgeSel` - the card of
 * the bridge path (a clone riding its node's On-Bridge chain: that chain's bridge, route-bridge) */
async function expectStacked(page: Page, bridgeSel = '[data-testid="hop-card"][data-hop="0"]') {
  const d = L(page).detail();
  const graph = d.getByTestId("chain-graph");
  await expect(graph).toHaveAttribute("data-parallel", "1");
  const via = d.getByTestId("via-main");
  const bridge = d.locator(bridgeSel);
  const exit = d.locator('[data-testid="hop-card"][data-hop="1"]');
  const badge = d.getByTestId("par-badge");
  await expect(via).toHaveAttribute("data-parallel", "1");
  await expect(badge).toHaveText("∥ параллельно");
  await expect(async () => {
    const [g, a, b, e, k] = await Promise.all([box(graph), box(via), box(bridge), box(exit), box(badge)]);
    expect(Math.abs(a.x - b.x)).toBeLessThan(2);                         // same column
    expect(a.y + a.height).toBeLessThanOrEqual(k.y + 0.5);                // main, badge, bridge - top to bottom
    expect(k.y + k.height).toBeLessThanOrEqual(b.y + 0.5);
    expect(e.x).toBeGreaterThan(a.x + a.width);                           // the exit node right of the column
    for (const r of [a, b, e, k]) {                                       // fits the container
      expect(r.x).toBeGreaterThanOrEqual(g.x - 1);
      expect(r.y).toBeGreaterThanOrEqual(g.y - 1);
      expect(r.x + r.width).toBeLessThanOrEqual(g.x + g.width + 1);
      expect(r.y + r.height).toBeLessThanOrEqual(g.y + g.height + 1);
    }
  }).toPass({ timeout: 5_000 });
}

test("«Главный ∥ мост»: switch on a chain with sub-chains, stacked column, both paths live, off -> sequential", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await selectChain(page, "chain-0");                                     // the main node itself: no switch
  await expect(page.getByTestId("parallel-main")).toHaveCount(0);

  await selectChain(page, "chain-4");
  await page.getByTestId("btn-sub-add").click();
  await expect(page.getByTestId("units-panel")).toBeVisible();
  const pm = page.getByTestId("parallel-main");
  await expect(pm).toContainText("Главный ∥ мост");
  await expect(pm).toHaveAttribute("data-on", "0");
  await pm.hover();
  await expect(page.getByRole("tooltip").first()).toContainText("главный узел и мост работают одновременно до конечного узла");
  const d = L(page).detail();
  await expect(d.getByTestId("chain-graph")).toHaveAttribute("data-parallel", "0");
  await expect(d.getByTestId("par-badge")).toHaveCount(0);

  await page.getByTestId("switch-parallel-main").click();
  await expect(pm).toHaveAttribute("data-on", "1");
  await expectStacked(page);
  // both active: every path edge live (animated), none dashed-dead
  for (const id of ["p-pc-main", "p-pc-bridge", "p-main-end", "p-bridge-next"]) {
    await expect(edge(page, id)).toHaveClass(/par-live/);
    await expect(edge(page, id)).toHaveClass(/animated/);
  }
  await expect(d.locator(".par-dead")).toHaveCount(0);
  await expect(d.getByTestId("via-main")).toHaveAttribute("data-alive", "1");

  // off -> back to the main node before the bridge (sequential)
  await page.getByTestId("switch-parallel-main").click();
  await expect(pm).toHaveAttribute("data-on", "0");
  await expect(d.getByTestId("chain-graph")).toHaveAttribute("data-parallel", "0");
  await expect(d.getByTestId("par-badge")).toHaveCount(0);
  await expect(d.getByTestId("via-main")).not.toHaveAttribute("data-parallel", "1");
  expect(errs).toEqual([]);
});

test("«Главный ∥ мост»: a dead path is red dashed, the other stays live", async ({ page }) => {
  await open(page, "?mock=1&par=1&pardead=main");
  await selectChain(page, "chain-4");
  await expect(page.getByTestId("parallel-main")).toHaveAttribute("data-on", "1");
  await expectStacked(page);
  await expect(L(page).detail().getByTestId("via-main")).toHaveAttribute("data-alive", "0");
  for (const id of ["p-pc-main", "p-main-end"]) {
    await expect(edge(page, id)).toHaveClass(/par-dead/);
    await expect(edge(page, id)).not.toHaveClass(/animated/);
    await expect(edge(page, id).locator("path.react-flow__edge-path")).toHaveAttribute("style", /stroke-dasharray: 6(px)?,? 4/);
  }
  for (const id of ["p-pc-bridge", "p-bridge-next"]) await expect(edge(page, id)).toHaveClass(/par-live/);

  await open(page, "?mock=1&par=1&pardead=bridge");
  await selectChain(page, "chain-4");
  await expect(edge(page, "p-bridge-next")).toHaveClass(/par-dead/);
  await expect(edge(page, "p-main-end")).toHaveClass(/par-live/);
});

test("«Главный ∥ мост»: the stacked column fits a narrow window", async ({ page }) => {
  await page.setViewportSize({ width: 760, height: 900 });
  await open(page, "?mock=1&par=1");
  await selectChain(page, "chain-4");
  await expectStacked(page);
});

test("«Главный ∥ мост»: the units panel notes the main node runs beside every unit", async ({ page }) => {
  await open(page, "?mock=1&par=1");
  await selectChain(page, "chain-4");
  await page.getByTestId("btn-sub-add").click();
  await expect(page.getByTestId("units-panel")).toBeVisible();
  await expect(page.getByTestId("units-parallel-note")).toContainText("главный узел работает параллельно со всеми единицами");
  await page.getByTestId("switch-parallel-main").click();
  await expect(page.getByTestId("parallel-main")).toHaveAttribute("data-on", "0");
  await expect(page.getByTestId("units-parallel-note")).toHaveCount(0);
});

test("«Главный ∥ мост» по умолчанию: ⚙ switch -> a chain without its own value follows it (\"по умолчанию\"), own value + reset", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await page.getByTestId("btn-settings").click();
  const sec = page.getByTestId("pardefault-section");
  await expect(sec).toContainText("Главный ∥ мост по умолчанию для служебных On-Bridge цепочек");
  await expect(sec).toContainText("у любой цепочки «Главный ∥ мост» включается в её карточке");
  await expect(sec).toHaveAttribute("data-on", "0");
  await page.getByTestId("pardefault-switch").click();
  await expect(sec).toHaveAttribute("data-on", "1");
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("dlg-settings")).toHaveCount(0);

  await selectChain(page, "chain-4");
  await page.getByTestId("btn-sub-add").click();
  await expect(page.getByTestId("units-panel")).toBeVisible();
  const pm = page.getByTestId("parallel-main");
  await expect(pm).toHaveAttribute("data-on", "1");                        // from the default
  await expect(page.getByTestId("parallel-main-default")).toHaveText("по умолчанию");
  await expect(page.getByTestId("btn-parallel-reset")).toHaveCount(0);
  await page.getByTestId("switch-parallel-main").click();                   // an own "off" beats the default
  await expect(pm).toHaveAttribute("data-on", "0");
  await expect(page.getByTestId("parallel-main-default")).toHaveCount(0);
  await page.getByTestId("btn-parallel-reset").click();                     // back to the default
  await expect(pm).toHaveAttribute("data-on", "1");
  await expect(page.getByTestId("parallel-main-default")).toBeVisible();
  await expect(page.getByTestId("btn-parallel-reset")).toHaveCount(0);
  await selectChain(page, "chain-2");                                       // an ordinary chain: the default does not touch it
  await expect(page.getByTestId("parallel-main")).toHaveAttribute("data-on", "0");
  await expect(page.getByTestId("parallel-main-default")).toHaveCount(0);
  expect(errs).toEqual([]);
});

test("«Прямой режим» + «Главный ∥ мост» on any chain: ordinary chains and an On-Bridge chain without sub-chains", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  // every chain but the main node has both switches
  for (const cid of ["chain-1", "chain-2", "chain-3", "chain-4"]) {
    await selectChain(page, cid);
    await expect(page.getByTestId("direct-mode")).toBeVisible();
    await expect(page.getByTestId("parallel-main")).toBeVisible();
  }
  await selectChain(page, "chain-0");
  await expect(page.getByTestId("parallel-main")).toHaveCount(0);

  // an ordinary chain without an exit node: "Прямой режим" first, then "Главный ∥ мост" - both on, kept
  await selectChain(page, "chain-2");
  const dm = page.getByTestId("direct-mode");
  const pm = page.getByTestId("parallel-main");
  await expect(dm).toHaveAttribute("data-on", "0");
  await page.getByTestId("switch-direct-mode").click();
  await expect(dm).toHaveAttribute("data-on", "1");
  await page.getByTestId("switch-parallel-main").click();
  await expect(pm).toHaveAttribute("data-on", "1");
  await expect(dm).toHaveAttribute("data-on", "1");
  await expect(page.getByTestId("switch-direct-mode")).toBeDisabled();      // the mode keeps the chain direct
  await expect(page.getByTestId("parallel-main-no-node")).toHaveText("нет конечного узла");
  await expect(page.getByTestId("parallel-main-default")).toHaveCount(0);
  await expect(page.getByTestId("btn-parallel-reset")).toHaveCount(0);
  await expect(L(page).detail().getByTestId("chain-graph")).toHaveAttribute("data-parallel", "0");
  await expect(L(page).row("chain-2").getByTestId("chain-direct")).toBeVisible();
  await selectChain(page, "chain-1");                                       // kept when coming back
  await selectChain(page, "chain-2");
  await expect(pm).toHaveAttribute("data-on", "1");
  await expect(dm).toHaveAttribute("data-on", "1");
  // "Главный ∥ мост" first on another ordinary chain: "Прямой режим" comes on with it
  await selectChain(page, "chain-1");
  await expect(dm).toHaveAttribute("data-on", "0");
  await page.getByTestId("switch-parallel-main").click();
  await expect(pm).toHaveAttribute("data-on", "1");
  await expect(dm).toHaveAttribute("data-on", "1");
  // off: "Прямой режим" free again (chain-1 had none of its own)
  await page.getByTestId("switch-parallel-main").click();
  await expect(pm).toHaveAttribute("data-on", "0");
  await expect(dm).toHaveAttribute("data-on", "0");
  await expect(page.getByTestId("switch-direct-mode")).toBeEnabled();

  // an On-Bridge chain WITHOUT sub-chains (an exit node): both on, the stacked column, no note
  await selectChain(page, "chain-4");
  await expect(page.getByTestId("units-panel")).toHaveCount(0);
  await page.getByTestId("switch-parallel-main").click();
  await expect(pm).toHaveAttribute("data-on", "1");
  await expect(dm).toHaveAttribute("data-on", "1");
  await expect(page.getByTestId("parallel-main-no-node")).toHaveCount(0);
  await expectStacked(page);
  expect(errs).toEqual([]);
});

// 18.11.2026 bug (live chain-29 "Discord · USA_SOCKS-1", the clone of On-Bridge chain-19): the exit hop is the node's
// own SOCKET (the node keeps riding its On-Bridge chain), not a node hop - the card said "нет конечного узла" and the
// scheme stayed sequential. Such an exit IS an exit node (Chain.exit_node, par_route = the node's On-Bridge chain, whose
// front runs the main node ∥ the bridge up to the node's server): stacked column, a "через On-Bridge узла" note; on
// switches the node's chain on too when it was off (chains_model.set_parallel_main); off leaves it alone.
test("«Главный ∥ мост» on a clone of an On-Bridge chain (exit = the node's socket): stacked column, no «нет конечного узла»", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await selectChain(page, "chain-4");
  await expect(page.getByTestId("parallel-main")).toHaveAttribute("data-on", "0");   // the default is off here
  await L(page).clone().click();
  await expect(L(page).row("chain-5")).toBeVisible();
  await expect(L(page).detail()).toContainText("(копия)");                          // the clone is selected
  const d = L(page).detail();
  await expect(d.locator('[data-testid="hop-card"][data-hop="1"]')).toBeVisible();
  const pm = page.getByTestId("parallel-main");
  await expect(pm).toHaveAttribute("data-on", "0");
  await expect(d.getByTestId("chain-graph")).toHaveAttribute("data-parallel", "0");

  await page.getByTestId("switch-parallel-main").click();
  await expect(pm).toHaveAttribute("data-on", "1");
  await expect(page.getByTestId("switch-direct-mode")).toBeDisabled();
  await expect(page.getByTestId("parallel-main-no-node")).toHaveCount(0);
  const note = page.getByTestId("parallel-main-route");
  await expect(note).toHaveText("через On-Bridge узла");
  await expect(note).toHaveAttribute("data-route", "chain-4");
  await expect(note).toHaveAttribute("data-on", "1");
  await expectStacked(page, '[data-testid="route-bridge"]');               // the real bridge path: chain-4's bridge
  await expect(d.getByTestId("par-badge")).toHaveText("∥ параллельно");

  // the node's On-Bridge chain was switched on with it (its front runs the two paths)
  await selectChain(page, "chain-4");
  await expect(pm).toHaveAttribute("data-on", "1");
  await expectStacked(page);
  // the clone off: its scheme sequential again, the On-Bridge chain keeps its mode
  await selectChain(page, "chain-5");
  await page.getByTestId("switch-parallel-main").click();
  await expect(pm).toHaveAttribute("data-on", "0");
  await expect(d.getByTestId("chain-graph")).toHaveAttribute("data-parallel", "0");
  await expect(page.getByTestId("parallel-main-route")).toHaveCount(0);
  await selectChain(page, "chain-4");
  await expect(pm).toHaveAttribute("data-on", "1");

  // the On-Bridge chain off while the clone is on: the clone notes it, sequential scheme, still not "нет конечного узла"
  await page.getByTestId("switch-parallel-main").click();
  await expect(pm).toHaveAttribute("data-on", "0");
  await selectChain(page, "chain-5");
  await page.getByTestId("switch-parallel-main").click();                   // on again -> chain-4 on again
  await expect(pm).toHaveAttribute("data-on", "1");
  await expect(page.getByTestId("parallel-main-route")).toHaveAttribute("data-on", "1");
  await selectChain(page, "chain-4");
  await page.getByTestId("switch-parallel-main").click();                   // chain-4 off by hand
  await expect(pm).toHaveAttribute("data-on", "0");
  await selectChain(page, "chain-5");
  await expect(pm).toHaveAttribute("data-on", "1");
  await expect(page.getByTestId("parallel-main-route")).toHaveText("в цепочке узла выключен");
  await expect(page.getByTestId("parallel-main-route")).toHaveAttribute("data-on", "0");
  await expect(page.getByTestId("parallel-main-no-node")).toHaveCount(0);
  await expect(d.getByTestId("chain-graph")).toHaveAttribute("data-parallel", "0");
  expect(errs).toEqual([]);
});

test("a clone of an On-Bridge chain: the scheme shows the bridge of the node's On-Bridge chain instead of its own hop 1 (the real path)", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await selectChain(page, "chain-4");
  const d = L(page).detail();
  const srcBridge = ((await d.locator('[data-testid="hop-card"][data-hop="0"] div[title]').first().getAttribute("title")) ?? "").trim();
  expect(srcBridge).not.toBe("");
  await L(page).clone().click();
  await expect(L(page).row("chain-5")).toBeVisible();
  await expect(L(page).detail()).toContainText("(копия)");

  // sequential scheme: ПК -> [мост цепочки узла] -> the node's socket -> Интернет; no card of its own hop 1
  const rb = d.getByTestId("route-bridge");
  await expect(rb).toBeVisible();
  await expect(rb).toHaveAttribute("data-route", "chain-4");
  await expect(d.locator('[data-testid="hop-card"][data-hop="0"]')).toHaveCount(0);
  await expect(d.locator('[data-testid="hop-card"][data-hop="1"]')).toBeVisible();
  await expect(rb.getByTestId("route-bridge-badge")).toContainText("мост цепочки узла");
  await expect(rb.getByTestId("route-bridge-label")).toHaveText(srcBridge);
  await expect(rb.getByTestId("route-own-idle")).toContainText("не несёт трафик");
  await expect(d.locator('[data-testid="btn-add-par"][data-hop="0"]')).toHaveCount(0);   // its hop 1 carries nothing
  await expect(rb.getByTestId("route-bridge-open")).toContainText("On-Bridge: PL Warsaw");
  // left of the node's socket card, in one row
  await expect(async () => {
    const [a, b] = await Promise.all([box(rb), box(d.locator('[data-testid="hop-card"][data-hop="1"]'))]);
    expect(a.x + a.width).toBeLessThan(b.x);
    expect(Math.abs(a.y - b.y)).toBeLessThan(2);
  }).toPass({ timeout: 5_000 });

  // "Главный ∥ мост" on: the same card is the bridge path of the stacked column
  await page.getByTestId("switch-parallel-main").click();
  await expect(page.getByTestId("parallel-main")).toHaveAttribute("data-on", "1");
  await expectStacked(page, '[data-testid="route-bridge"]');
  await expect(d.getByTestId("route-bridge")).toHaveAttribute("data-route", "chain-4");

  // the link opens the On-Bridge chain of the node: there its own bridge is an ordinary hop 1 card
  await d.getByTestId("route-bridge-open").click();
  await expect(d.getByTestId("route-bridge")).toHaveCount(0);
  await expect(d.locator('[data-testid="hop-card"][data-hop="0"]')).toBeVisible();
  expect(errs).toEqual([]);
});
