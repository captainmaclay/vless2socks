import { expect, test, type APIRequestContext, type APIResponse, type Page } from "@playwright/test";

/** API contract of the Обновление tab (docs/main/api_backup.md, "Обновление") over the SANDBOX backend
 * (main_ui/sandbox/update.py: current 1.4.2, a check takes 1 s, scenario by POST /update/sandbox; frozen fakes a 2 s
 * download - nothing is downloaded, swapped or exits): UPDATE shape and phases, 409 no_update / busy, 422, the
 * header (app.state.update) follows the check, SSE "update", sandbox controls. Only this tab's state is reset. */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/update/sandbox", { data: { reset: true } })).ok()).toBe(true);
});

const body = async (r: APIResponse) => (await r.json()) as Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
const state = async (request: APIRequestContext) => body(await request.get("/api/main/update"));
const sandbox = async (request: APIRequestContext, data: Record<string, unknown>) => body(await request.post("/api/main/update/sandbox", { data }));
const phase = (request: APIRequestContext, p: string, timeout = 8_000) =>
  expect.poll(async () => (await state(request)).phase, { timeout }).toBe(p);

async function sse(page: Page, names: string[]) {
  await page.goto("/api/main/meta");
  await page.evaluate((ns) => {
    const w = window as unknown as { __ev: [string, unknown][]; __es: EventSource };
    w.__ev = [];
    w.__es = new EventSource("/api/main/events");
    for (const n of ["host", ...ns]) w.__es.addEventListener(n, (e) => w.__ev.push([n, JSON.parse((e as MessageEvent).data)]));
  }, names);
  await expect.poll(() => events(page, "host")).not.toHaveLength(0);
}
const events = (page: Page, name: string) =>
  page.evaluate((n) => (window as unknown as { __ev: [string, unknown][] }).__ev.filter((e) => e[0] === n).map((e) => e[1]), name);

const KEYS = ["available", "checked_at", "checking", "current", "downloading", "error", "frozen", "latest", "pct", "phase", "status_text"];

test("update API: UPDATE shape before a check - not_checked, latest null, exact keys; the header has no update", async ({ request }) => {
  const s = await state(request);
  const { ok: _ok, mock, ...rest } = s;
  expect(mock).toBe(true);
  expect(Object.keys(rest).sort()).toEqual(KEYS);
  expect(s).toEqual(expect.objectContaining({ current: "1.4.2", latest: null, available: false, checked_at: null, checking: false,
    downloading: false, pct: 0, phase: "not_checked", status_text: "Ещё не проверялось.", error: "", frozen: false }));
  // the header button follows what a check found (live: app.update_available()), not a fixed demo value
  expect((await body(await request.get("/api/main/app/state"))).update).toEqual({ available: false, version: "", downloading: false });
});

test("update API: check -> checking (started) -> available 9.9.9: latest fields, notes, page url; header follows", async ({ request }) => {
  const c = await body(await request.post("/api/main/update/check"));
  expect(c).toMatchObject({ started: true, phase: "checking", checking: true, status_text: "Проверяю GitHub…" });
  await phase(request, "available");
  const s = await state(request);
  expect(s).toMatchObject({ available: true, checking: false, status_text: "Вышла версия 9.9.9.", error: "" });
  expect(Object.keys(s.latest).sort()).toEqual(["notes", "page_url", "tag", "version"]);
  expect(s.latest).toMatchObject({ version: "9.9.9", tag: "v9.9.9", page_url: expect.stringMatching(/^https:\/\/github\.com\/.+\/releases\/tag\/v9\.9\.9$/) });
  expect(s.latest.notes.length).toBeLessThanOrEqual(4000);
  expect(typeof s.checked_at).toBe("number");
  expect((await body(await request.get("/api/main/app/state"))).update).toEqual({ available: true, version: "9.9.9", downloading: false });
  // a new check is allowed again after it ended
  expect((await body(await request.post("/api/main/update/check"))).started).toBe(true);
});

test("update API: scenarios up_to_date / error - phases, texts; start -> 409 no_update", async ({ request }) => {
  await sandbox(request, { scenario: "up_to_date" });
  await request.post("/api/main/update/check");
  await phase(request, "up_to_date");
  const u = await state(request);
  expect(u).toMatchObject({ available: false, status_text: "У вас последняя версия.", latest: { version: "1.4.2" }, error: "" });
  const r = await request.post("/api/main/update/start", { data: { confirm: true } });
  expect(r.status()).toBe(409);
  expect((await r.json()).detail).toEqual({ detail: "обновления нет: сначала проверьте", code: "no_update" });
  await sandbox(request, { scenario: "error" });
  await request.post("/api/main/update/check");
  await phase(request, "error");
  const e = await state(request);
  expect(e).toMatchObject({ available: false, latest: null });
  expect(e.error).toContain("GitHub недоступен");
  expect(e.status_text).toBe(`Проверка не удалась: ${e.error}`);
  expect((await body(await request.get("/api/main/app/state"))).update.available).toBe(false);
});

test("update API: start - 422 without confirm:true (before the host), source tree -> {frozen:false, open_url, version}", async ({ request }) => {
  for (const data of [{}, { confirm: 1 }, { confirm: "true" }, { confirm: false }]) {
    const r = await request.post("/api/main/update/start", { data });
    expect(r.status(), JSON.stringify(data)).toBe(422);
  }
  await request.post("/api/main/update/check");
  await phase(request, "available");
  const r = await body(await request.post("/api/main/update/start", { data: { confirm: true } }));
  expect(r).toMatchObject({ frozen: false, version: "9.9.9", open_url: expect.stringContaining("/releases/tag/v9.9.9") });
  expect(r).not.toHaveProperty("started");
  const s = await state(request);
  expect(s).toMatchObject({ phase: "available", downloading: false });              // nothing downloads from the source tree
});

test("update API: frozen - download progress (pct multiple of 5, not down), busy 409, check refused, then restarting", async ({ request }) => {
  const sb = await sandbox(request, { frozen: true });
  expect(sb).toMatchObject({ scenario: "available", frozen: true });
  await request.post("/api/main/update/check");
  await phase(request, "available");
  const r = await body(await request.post("/api/main/update/start", { data: { confirm: true } }));
  expect(r).toMatchObject({ frozen: true, started: true, version: "9.9.9" });
  expect(typeof r.at).toBe("number");
  const again = await request.post("/api/main/update/start", { data: { confirm: true } });
  expect(again.status()).toBe(409);
  expect((await again.json()).detail.code).toBe("busy");
  const c = await body(await request.post("/api/main/update/check"));
  expect(c).toMatchObject({ started: false, downloading: true });
  expect((await body(await request.get("/api/main/app/state"))).update.downloading).toBe(true);
  const seen: number[] = [];
  await expect.poll(async () => {
    const s = await state(request);
    if (s.phase === "downloading") {
      expect(s.pct % 5).toBe(0);
      expect(s.status_text).toBe(`Скачиваю новую версию… ${s.pct}%`);
      seen.push(s.pct);
    }
    return s.phase;
  }, { timeout: 8_000, intervals: [200] }).toBe("restarting");
  expect(seen.length).toBeGreaterThan(0);
  expect([...seen].sort((a, b) => a - b)).toEqual(seen);
  const end = await state(request);
  expect(end).toMatchObject({ phase: "restarting", status_text: "Скачано. Перезапускаю в новой версии…", downloading: true, pct: 100 });
});

test("update API: sandbox controls - scenario 422 (code bad_args), reset clears the result, body required", async ({ request }) => {
  const bad = await request.post("/api/main/update/sandbox", { data: { scenario: "nope" } });
  expect(bad.status()).toBe(422);
  expect((await bad.json()).detail.code).toBe("bad_args");
  expect((await request.post("/api/main/update/sandbox")).status()).toBe(422);          // no JSON body
  const cur = await sandbox(request, {});
  expect(cur).toMatchObject({ scenario: "available", frozen: false, phase: "not_checked" });
  await sandbox(request, { scenario: "up_to_date", frozen: true });
  await request.post("/api/main/update/check");
  await phase(request, "up_to_date");
  const r = await sandbox(request, { reset: true });
  expect(r).toMatchObject({ scenario: "available", frozen: false, phase: "not_checked", latest: null, checked_at: null });
  // reset and a scenario in one call: the scenario applies after the reset
  expect(await sandbox(request, { reset: true, scenario: "error" })).toMatchObject({ scenario: "error", phase: "not_checked" });
});

test("update API: SSE «update» - checking then available (no mock field), a frozen run goes to restarting", async ({ page, request }) => {
  await sse(page, ["update"]);
  await page.waitForTimeout(1500);                               // the update poller (1 s) took its first look
  await request.post("/api/main/update/check");
  await expect.poll(async () => ((await events(page, "update")) as { phase: string }[]).map((e) => e.phase), { timeout: 10_000 })
    .toContain("available");
  const ev = (await events(page, "update")) as Record<string, unknown>[];
  expect(ev.map((e) => e.phase)).toContain("checking");
  for (const e of ev) {
    expect(e).not.toHaveProperty("mock");
    expect(Object.keys(e).filter((k) => k !== "ok").sort()).toEqual(KEYS);
  }
  await sandbox(request, { frozen: true });
  await request.post("/api/main/update/start", { data: { confirm: true } });
  await expect.poll(async () => ((await events(page, "update")) as { phase: string }[]).map((e) => e.phase), { timeout: 10_000 })
    .toContain("restarting");
  // the header state follows over SSE «app» too (the shell uses it for the «Обновить» button)
  await request.post("/api/main/update/sandbox", { data: { reset: true } });
});
