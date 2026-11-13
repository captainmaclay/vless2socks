import { expect, test } from "@playwright/test";
import { L, noHorizontalScroll, open, pingTexts, watchConsole } from "./helpers";

// Backend in SANDBOX mode on :8770 with its own temp data dir. Mutating tests run serially in this file.
test.describe.configure({ mode: "serial" });

type Id = { id: string };

// Safety: never run the mutating smoke against a live-mode backend.
test.beforeAll(async ({ request }) => {
  const meta = (await (await request.get("/api/state")).json()).meta ?? {};
  if (meta.sandbox !== true || (meta.mode && meta.mode !== "sandbox"))
    throw new Error(`backend on :8770 is not in sandbox mode: ${JSON.stringify(meta)}`);
});

test("GET /api/state: sandbox meta, chains, nodes", async ({ request }) => {
  const r = await request.get("/api/state");
  expect(r.status()).toBe(200);
  const s = await r.json();
  expect(s.meta?.sandbox).toBe(true);
  expect(Array.isArray(s.chains)).toBe(true);
  expect(Array.isArray(s.nodes)).toBe(true);
  expect(Array.isArray(s.sets)).toBe(true);
});

test("openapi.json is served", async ({ request }) => {
  const r = await request.get("/openapi.json");
  expect(r.status()).toBe(200);
  expect(Object.keys((await r.json()).paths)).toContain("/api/state");
});

test("unknown chain -> 404 {detail}", async ({ request }) => {
  const r = await request.post("/api/chains/no-such-chain/rename", { data: { name: "x" } });
  expect(r.status()).toBe(404);
  expect(typeof (await r.json()).detail).toBe("string");
});

test("create, rename, clone, delete chain", async ({ request }) => {
  const s = await (await request.get("/api/state")).json();
  test.skip(!s.nodes.length, "sandbox has no nodes (instances.json empty)");
  const c = await request.post("/api/chains", { data: { name: "e2e-api", hops: [{ kind: "proxy", ref: s.nodes[0].id }] } });
  expect(c.status(), await c.text()).toBe(200);
  const chain = await c.json();
  expect(chain.hops.length).toBe(1);
  const rn = await request.post(`/api/chains/${chain.id}/rename`, { data: { name: "e2e-api-2" } });
  expect(rn.status(), await rn.text()).toBe(200);
  expect((await rn.json()).name).toBe("e2e-api-2");
  const cl = await request.post(`/api/chains/${chain.id}/clone`);
  expect(cl.status(), await cl.text()).toBe(200);
  const clone = await cl.json();
  expect(clone.id).not.toBe(chain.id);
  for (const id of [clone.id, chain.id]) {
    const d = await request.delete(`/api/chains/${id}`);
    expect(d.status(), await d.text()).toBe(200);
  }
  const after = await (await request.get("/api/state")).json();
  expect(after.chains.map((x: Id) => x.id)).not.toContain(chain.id);
});

test("SSE /api/events emits status events", async ({ page, request }) => {
  const s = await (await request.get("/api/state")).json();
  test.skip(!s.chains.length, "sandbox has no chains -> no status events");
  await page.goto("/openapi.json");
  const ev = await page.evaluate(() => new Promise<string>((res) => {
    const es = new EventSource("/api/events");
    const t = setTimeout(() => { es.close(); res("ERR no status event in 8s"); }, 8000);
    es.addEventListener("status", (m) => { clearTimeout(t); es.close(); res((m as MessageEvent).data); });
  }));
  expect(ev.startsWith("ERR"), ev).toBe(false);
  const j = JSON.parse(ev);
  expect(j).toHaveProperty("cid");
  expect(j).toHaveProperty("state");
  expect(Array.isArray(j.hops)).toBe(true);
});

test("live UI (served by backend): renders, no console errors, no h-scroll", async ({ page, request }) => {
  const s = await (await request.get("/api/state")).json();
  test.skip(!s.chains.length, "sandbox has no chains");
  const errs = watchConsole(page);
  await open(page, "");
  await expect(page.getByText("демо-данные")).toHaveCount(0); // did not fall back to mock
  await noHorizontalScroll(page);
  await page.waitForTimeout(500);
  expect(errs).toEqual([]);
});

test("live UI: SSE status updates change ping text", async ({ page, request }) => {
  test.setTimeout(45_000);
  const s = await (await request.get("/api/state")).json();
  test.skip(!s.chains.length, "sandbox has no chains");
  const c = s.chains[0];
  if (c.state !== "up") await request.post(`/api/chains/${c.id}/start`);
  await expect.poll(async () => {
    const x = await (await request.get("/api/state")).json();
    return x.chains.find((y: Id) => y.id === c.id)?.state;
  }, { timeout: 10_000 }).toBe("up");
  await open(page, "");
  await L(page).rows().filter({ hasText: c.name }).first().click();
  await expect.poll(() => pingTexts(page), { timeout: 10_000 }).toMatch(/\d/);
  const t0 = await pingTexts(page);
  await expect.poll(() => pingTexts(page), { timeout: 30_000, intervals: [500] }).not.toBe(t0);
});
