import { expect, test, type Page } from "@playwright/test";

/** Tab "Прокси", part 3: the Watcher stop-list / back-off pause (node_backoff.py, 18.11.2026) - the mark in the side
 * list ("⛔ стоп" / "⏸ HH:MM"), the line of the node panel with its actions (В стоп-лист / Убрать из стоп-листа /
 * Снять паузу), the API (POST /proxies/{sid}/hold, GET /proxies/holds), a user's start clears the pause.
 * SANDBOX backend, serial (one sandbox per shard). */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

const open = async (page: Page, sid: string) => {
  await page.goto(`/main#/proxies/${sid}`);
  await expect(page.getByTestId(`proxies-tabpanel-${sid}`)).toBeVisible();
  return page.getByTestId(`proxies-tabpanel-${sid}`);
};

test("proxies3: API - stop / unstop / pause / unpause, holds list, bad action 422", async ({ request }) => {
  let r = await request.post("/api/main/proxies/Proxy-2/hold", { data: { action: "stop" } });
  expect(r.ok()).toBe(true);
  expect((await r.json()).node.hold).toBe("stop");
  r = await request.post("/api/main/proxies/Proxy-3/hold", { data: { action: "pause" } });
  const paused = (await r.json()).node;
  expect(paused.hold).toBe("pause");
  expect(paused.hold_text).toMatch(/^\d\d:\d\d$/);
  expect(paused.hold_until).toBeGreaterThan(Date.now() / 1000);
  const holds = await (await request.get("/api/main/proxies/holds")).json();
  expect(holds.stoplist.map((e: { sid: string }) => e.sid)).toEqual(["Proxy-2"]);
  expect(holds.paused.map((e: { sid: string }) => e.sid)).toEqual(["Proxy-3"]);
  const items = (await (await request.get("/api/main/proxies")).json()).items as { sid: string; hold: string }[];
  expect(items.find((x) => x.sid === "Proxy-2")?.hold).toBe("stop");
  expect(items.find((x) => x.sid === "Proxy-1")?.hold).toBe("");
  expect((await request.post("/api/main/proxies/Proxy-2/hold", { data: { action: "bogus" } })).status()).toBe(422);
  expect((await request.post("/api/main/proxies/Proxy-99/hold", { data: { action: "stop" } })).status()).toBe(404);
  r = await request.post("/api/main/proxies/Proxy-2/hold", { data: { action: "unstop" } });
  expect((await r.json()).node.hold).toBe("");
  r = await request.post("/api/main/proxies/Proxy-3/hold", { data: { action: "unpause" } });
  expect((await r.json()).node.hold).toBe("");
});

test("proxies3: panel - В стоп-лист -> mark in the list -> Убрать; a pause shows 'до HH:MM' and Снять паузу", async ({ page, request }) => {
  const p = await open(page, "Proxy-4");
  await expect(p.getByTestId("node-hold")).toHaveAttribute("data-hold", "none");
  await expect(page.getByTestId("proxies-hold-Proxy-4")).toHaveCount(0);
  await p.getByTestId("node-hold-stop").click();
  await expect(p.getByTestId("node-hold")).toHaveAttribute("data-hold", "stop");
  await expect(p.getByTestId("node-hold-text")).toHaveText(/В стоп-листе Watcher/);
  await expect(page.getByTestId("proxies-hold-Proxy-4")).toHaveAttribute("data-hold", "stop");
  await expect(page.getByTestId("proxies-hold-Proxy-4")).toContainText("стоп");
  await p.getByTestId("node-hold-unstop").click();
  await expect(p.getByTestId("node-hold")).toHaveAttribute("data-hold", "none");
  await expect(page.getByTestId("proxies-hold-Proxy-4")).toHaveCount(0);

  await request.post("/api/main/proxies/Proxy-5/hold", { data: { action: "pause" } });
  const p5 = await open(page, "Proxy-5");
  await expect(p5.getByTestId("node-hold")).toHaveAttribute("data-hold", "pause");
  await expect(p5.getByTestId("node-hold-text")).toHaveText(/Пауза Watcher до \d\d:\d\d/);
  await expect(page.getByTestId("proxies-hold-Proxy-5")).toHaveText(/⏸ \d\d:\d\d/);
  await p5.getByTestId("node-hold-unpause").click();
  await expect(p5.getByTestId("node-hold")).toHaveAttribute("data-hold", "none");
  await expect(page.getByTestId("proxies-hold-Proxy-5")).toHaveCount(0);
});

test("proxies3: a user's Старт clears the pause, the stop-list stays after a start", async ({ page, request }) => {
  const items = (await (await request.get("/api/main/proxies")).json()).items as { sid: string; running: boolean; has_url: boolean; reserved: boolean }[];
  const stopped = items.filter((x) => !x.running && x.has_url && !x.reserved).map((x) => x.sid);
  expect(stopped.length).toBeGreaterThanOrEqual(2);
  const [a, b] = stopped;
  await request.post(`/api/main/proxies/${a}/hold`, { data: { action: "pause" } });
  const pa = await open(page, a);
  await expect(pa.getByTestId("node-hold")).toHaveAttribute("data-hold", "pause");
  await pa.getByTestId("node-toggle").click();
  await expect(pa.getByTestId("node-hold")).toHaveAttribute("data-hold", "none");
  await request.post(`/api/main/proxies/${b}/hold`, { data: { action: "stop" } });
  const pb = await open(page, b);
  await pb.getByTestId("node-toggle").click();
  await expect(pb.getByTestId("node-status-text")).toHaveAttribute("data-state", "running");
  await expect(pb.getByTestId("node-hold")).toHaveAttribute("data-hold", "stop");
});
