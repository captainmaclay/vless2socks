import { expect, test, type APIRequestContext, type Locator, type Page } from "@playwright/test";
import { L, open, selectChain, watchConsole } from "./helpers";

// The Watcher's stop-list / pauses vs. the auto-pick (chains_model.picked_hold, 19.11.2026): a held node is OUT of the
// pool of a hop / unit that picks its node itself - the hop leaves it for another pool node, no other node - it waits
// without a bridge (chains_watcher._hop1_hold: the chain stops, reason=watcher_hold); a hop the user set keeps it.
// The re-pick itself runs in the chains mod (no mod in the sandbox) - backend/test_watcher_hold_pool.py covers it;
// here: (1) the SANDBOX API carries Hop.watcher_hold / Unit.watcher_hold (null or the reason) and the hold endpoints;
// (2) the page served by the sandbox backend over the in-browser mock (?mock=1&hold=...) shows «⛔ Watcher» on an
// auto hop and on a unit with the NEW tip (T.hold_tip: "временно вне пула", the auto hop leaves the node).
test.describe.configure({ mode: "serial" });

const NEW_TIP = [/временно вне пула/, /Звено с автоподбором уходит с него на другой узел пула/, /ждёт без моста/,
  /Звено, заданное вами \(вручную или 🔒\), остаётся на узле/];

type H = { index: number; kind: string; ref: string; watcher_hold?: string | null };
type U = { id: string; ref: string | null; watcher_hold?: string | null };
type C = { id: string; hops: H[]; units?: U[] };

const state = async (r: APIRequestContext) => (await (await r.get("/api/state")).json()) as { chains: C[]; nodes: { id: string; proto: string }[]; meta: { sandbox?: boolean; mode?: string } };

test.beforeAll(async ({ request }) => {
  const meta = (await state(request)).meta ?? {};
  if (meta.sandbox !== true || (meta.mode && meta.mode !== "sandbox"))
    throw new Error(`backend is not in sandbox mode: ${JSON.stringify(meta)}`);
});

async function tipOf(page: Page, badge: Locator): Promise<void> {
  await expect(async () => {
    await page.mouse.move(0, 0);
    await badge.hover();
    const tip = page.getByRole("tooltip").first();
    for (const re of NEW_TIP) await expect(tip).toContainText(re, { timeout: 1_500 });
  }).toPass({ timeout: 15_000 });
  await page.mouse.move(0, 0);
}

test("watcher hold api: Hop / Unit watcher_hold is null or the reason (sandbox), the hold endpoints round-trip", async ({ request }) => {
  const s = await state(request);
  const v = s.nodes.filter((n) => n.proto === "vless").map((n) => n.id);
  test.skip(v.length < 2, "sandbox has fewer than 2 VLESS nodes");
  const ch = await (await request.post("/api/chains", { data: { name: "E2E hold", hops: [{ kind: "proxy", ref: v[0] }, { kind: "proxy", ref: v[1] }] } })).json();
  try {
    const c = (await state(request)).chains.find((x) => x.id === ch.id)!;
    expect(c.hops).toHaveLength(2);
    for (const h of c.hops) {
      expect(h, `hop ${h.index}`).toHaveProperty("watcher_hold");
      const w = h.watcher_hold;
      expect(w === null || /^узел (в стоп-листе|на паузе) Watcher/.test(String(w)), `hop ${h.index}: ${w}`).toBe(true);
    }
    for (const x of (await state(request)).chains)
      for (const u of x.units ?? []) expect(u, `${x.id}/${u.id}`).toHaveProperty("watcher_hold");
    // the hold endpoints (the sandbox stop-list): stop -> listed -> unstop
    let r = await request.post(`/api/main/proxies/${v[0]}/hold`, { data: { action: "stop" } });
    expect(r.status(), await r.text()).toBe(200);
    expect((await r.json()).node.hold).toBe("stop");
    expect(((await (await request.get("/api/main/proxies/holds")).json()).stoplist as { sid: string }[]).map((e) => e.sid)).toContain(v[0]);
    r = await request.post(`/api/main/proxies/${v[0]}/hold`, { data: { action: "unstop" } });
    expect((await r.json()).node.hold).toBe("");
  } finally {
    await request.post(`/api/main/proxies/${v[0]}/hold`, { data: { action: "unstop" } });
    await request.delete(`/api/chains/${ch.id}`);
  }
});

test("watcher hold ui: an auto hop and a unit on a held node show «⛔ Watcher» with the new tip (out of the pool)", async ({ page }) => {
  const errs = watchConsole(page);
  // chain-1 of the mock: hop 0 🔒 n-kz-ala, hop 1 auto n-fi-hel (set-2), hop 2 fixed n-nl-ams1; units u-main / u-1 n-lv-rix
  await open(page, "?mock=1&hold=n-fi-hel,n-lv-rix");
  await selectChain(page, "chain-1");
  const d = L(page).detail();
  const h1 = d.locator('[data-testid="hop-card"][data-hop="1"]');
  await expect(h1.getByTestId("hop-hold")).toHaveText("⛔ Watcher");
  await expect(h1.getByTestId("hop-hold")).toHaveAttribute("data-hold", "узел в стоп-листе Watcher");
  for (const i of [0, 2]) await expect(d.locator(`[data-testid="hop-card"][data-hop="${i}"]`).getByTestId("hop-hold")).toHaveCount(0);
  await tipOf(page, h1.getByTestId("hop-hold"));
  // the unit u-1 on the held node: the same mark and tip; u-main (not held) - none
  const u1 = page.locator('[data-testid="unit-row"][data-unit="u-1"]');
  await expect(u1.getByTestId("unit-hold")).toHaveText("⛔ Watcher");
  await expect(page.locator('[data-testid="unit-row"][data-unit="u-main"]').getByTestId("unit-hold")).toHaveCount(0);
  await tipOf(page, u1.getByTestId("unit-hold"));
  expect(errs).toEqual([]);
});
