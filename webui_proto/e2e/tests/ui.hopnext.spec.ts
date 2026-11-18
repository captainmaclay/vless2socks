import { expect, test } from "@playwright/test";
import { L, open, selectChain, watchConsole } from "./helpers";

// "→ next node from the favorites" on a hop bound to sets (mock mode: chain-1 hop 2 is bound to "WG Европа":
// n-fi-hel, n-pl-waw, n-fi-hel2). POST /api/chains/{cid}/hops/{i}/next.

test("hop next: shown only on a hop bound to favorites (graph + hops table)", async ({ page }) => {
  await open(page);
  await selectChain(page, "chain-1");
  await expect(L(page).hop(1).getByTestId("hop-next")).toBeVisible();
  await expect(L(page).hop(0).getByTestId("hop-next")).toHaveCount(0);
  await expect(L(page).hop(2).getByTestId("hop-next")).toHaveCount(0);
  const rows = page.getByTestId("hop-row");
  await expect(rows.nth(1).getByTestId("hop-row-next")).toBeVisible();
  await expect(rows.nth(0).getByTestId("hop-row-next")).toHaveCount(0);
  await selectChain(page, "chain-2");
  await expect(L(page).hops()).toHaveCount(4);
  await expect(page.getByTestId("hop-next")).toHaveCount(0);
  await expect(page.getByTestId("hop-row-next")).toHaveCount(0);
});

test("hop next: click calls the API, switches to the next of the set (wraps), toast, no popover", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await selectChain(page, "chain-1");
  const hop = L(page).hop(1);
  await expect(hop).toContainText("FI Helsinki · WG");
  await hop.getByTestId("hop-next").click();
  await expect(hop).toContainText("PL Warsaw · WG");
  await expect(page.getByText("Звено 2: следующий узел из избранного - PL Warsaw · WG")).toBeVisible();
  await expect(L(page).hopPopover()).toBeHidden();
  await hop.getByTestId("hop-next").click();
  await expect(hop).toContainText("FI Helsinki · WG (копия)");
  await page.getByTestId("hop-row").nth(1).getByTestId("hop-row-next").click();     // the table button: wraps
  await expect(hop).not.toContainText("копия");
  await expect(hop).toContainText("FI Helsinki · WG");
  expect(errs).toEqual([]);
});

test("hop next: walks ONLY the chosen set, never other sets / other proxies of the type (regression 16.11)", async ({ page }) => {
  // chain-2 exit (DE Frankfurt, VLESS) is bound to "Быстрые мосты" (4 of the 7 VLESS proxies); the other VLESS
  // proxies (NL Amsterdam · Aeza, DE Frankfurt, CH Zürich, the built-in "Все VLESS") must never come up
  const inSet = ["KZ Almaty · мост", "LV Riga · мост", "EE Tallinn · мост", "NL Amsterdam 2 · Reality"];
  await open(page);
  await selectChain(page, "chain-2");
  const hop = L(page).hop(3);
  await hop.click();
  await page.getByTestId("btn-hop-mode-sets").click();
  await expect(page.getByTestId("dlg-sets-pick")).toBeVisible();
  await page.getByTestId("dlg-sets-pick").locator("label", { hasText: "Быстрые мосты" }).getByTestId("sets-pick-item").check();
  await page.getByTestId("btn-sets-pick-ok").click();
  await expect(page.getByTestId("dlg-sets-pick")).toBeHidden();
  await expect(hop.getByTestId("hop-next")).toBeVisible();
  const label = async () => (await hop.locator("div[title]").first().getAttribute("title")) ?? "";
  const seen: string[] = [await label()];
  expect(inSet).toContain(seen[0]);
  for (let k = 0; k < 6; k++) {
    await hop.getByTestId("hop-next").click();
    await expect.poll(label).not.toBe(seen.at(-1));
    const now = await label();
    expect(inSet).toContain(now);
    seen.push(now);
  }
  expect(new Set(seen).size).toBe(inSet.length);       // the whole set, round and round
});
