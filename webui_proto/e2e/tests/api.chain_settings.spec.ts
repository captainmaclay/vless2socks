import { expect, test, type APIRequestContext } from "@playwright/test";

// Per-chain ⚙ settings modal ("Исключить узлы из России и Беларуси" toggle -> PATCH /api/chains/{cid} {allow_ru_by}):
// - Gear button on each chain opens modal dialog
// - Toggle defaults to ON (allow_ru_by=false -> RU/BY forbidden on all hops)
// - Toggling OFF sets allow_ru_by=true only for that chain, persists across reload, leaves other chains untouched
// - API validates boolean (422 on non-bool)
test.describe.configure({ mode: "serial" });

type C = { id: string; name: string; allow_ru_by?: boolean };
type S = { chains: C[] };
const getState = async (r: APIRequestContext) => (await (await r.get("/api/state")).json()) as S;

test.beforeAll(async ({ request }) => {
  await request.post("/api/sandbox/reset");
});

test.afterAll(async ({ request }) => {
  await request.post("/api/sandbox/reset");
});

test("per-chain ⚙ modal toggles allow_ru_by independently and persists", async ({ page, request }) => {
  const s0 = await getState(request);
  expect(s0.chains.length).toBeGreaterThanOrEqual(2);
  const c1 = s0.chains[0];
  const c2 = s0.chains[1];
  expect(c1.allow_ru_by).toBe(false);
  expect(c2.allow_ru_by).toBe(false);

  // API validation: non-bool returns 422
  const bad = await request.patch(`/api/chains/${c1.id}`, { data: { allow_ru_by: "yes" } });
  expect(bad.status()).toBe(422);

  await page.goto("/#/mods/chains");
  const row1 = page.getByTestId("chain-row").filter({ hasText: c1.name }).first();
  const row2 = page.getByTestId("chain-row").filter({ hasText: c2.name }).first();
  await expect(row1).toBeVisible();
  await row1.click();
  await expect(page.getByTestId("btn-chain-settings")).toBeVisible();

  // Open chain 1 gear modal
  await page.getByTestId("btn-chain-settings").click();
  const dlg = page.getByTestId("dlg-chain-settings");
  await expect(dlg).toBeVisible();
  const sw = dlg.getByTestId("switch-chain-non-ru-by");
  await expect(sw).toHaveAttribute("aria-checked", "true");
  await expect(dlg.getByTestId("chain-geo-section")).toHaveAttribute("data-allow-ru-by", "0");

  // Toggle OFF -> allow_ru_by = true on c1 only
  await sw.click();
  await expect(sw).toHaveAttribute("aria-checked", "false");
  await expect(dlg.getByTestId("chain-geo-section")).toHaveAttribute("data-allow-ru-by", "1");
  await dlg.getByTestId("btn-chain-settings-close").click();
  await expect(dlg).toBeHidden();

  await expect(page.getByTestId("chain-detail-allow-ru-by")).toBeVisible();

  // Verify backend state: c1 allowed, c2 untouched
  const s1 = await getState(request);
  expect(s1.chains.find((c) => c.id === c1.id)?.allow_ru_by).toBe(true);
  expect(s1.chains.find((c) => c.id === c2.id)?.allow_ru_by).toBe(false);

  // Switch to chain 2 -> its gear modal still has toggle ON (RU/BY forbidden)
  await row2.click();
  await expect(page.getByTestId("chain-detail-allow-ru-by")).toHaveCount(0);
  await page.getByTestId("btn-chain-settings").click();
  await expect(dlg).toBeVisible();
  await expect(dlg.getByTestId("switch-chain-non-ru-by")).toHaveAttribute("aria-checked", "true");
  await dlg.getByTestId("btn-chain-settings-close").click();
  await expect(dlg).toBeHidden();

  // Reload page -> c1 setting persisted, then restore back to default
  await page.reload();
  await page.getByTestId("chain-row").filter({ hasText: c1.name }).first().click();
  await expect(page.getByTestId("chain-detail-allow-ru-by")).toBeVisible();
  await page.getByTestId("btn-chain-settings").click();
  await expect(dlg.getByTestId("switch-chain-non-ru-by")).toHaveAttribute("aria-checked", "false");
  await dlg.getByTestId("switch-chain-non-ru-by").click();
  await expect(dlg.getByTestId("switch-chain-non-ru-by")).toHaveAttribute("aria-checked", "true");
  await dlg.getByTestId("btn-chain-settings-close").click();
  await expect(dlg).toBeHidden();
  await expect(page.getByTestId("chain-detail-allow-ru-by")).toHaveCount(0);
});
