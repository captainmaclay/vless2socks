import { expect, test, type APIRequestContext, type APIResponse, type Page } from "@playwright/test";

/** API contract of the WSL-изоляция tab (docs/main/api_backup.md, "WSL-изоляция") over the SANDBOX backend
 * (main_ui/sandbox/wsl.py: scripted jobs, a line per 0.25 s, never runs wsl.exe): STATUS / JOB / LINE shapes,
 * 409 busy, 422 ports and confirmation, the journal (since / clear / epoch), SSE wsl_log / wsl_done, sandbox reset.
 * Independent: only this tab's demo state is reset before each test. */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/wsl/sandbox", { data: { reset: true } })).ok()).toBe(true);
});

const body = async (r: APIResponse) => (await r.json()) as Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
const get = async (request: APIRequestContext, path: string) => body(await request.get(`/api/main${path}`));
const post = async (request: APIRequestContext, path: string, data: unknown) => body(await request.post(`/api/main${path}`, { data }));
const idle = (request: APIRequestContext) =>
  expect.poll(async () => (await get(request, "/wsl/log")).busy, { timeout: 10_000 }).toBeNull();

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

const STATUS_KEYS = ["busy", "checked_at", "direct_leak", "distro", "dns_protected", "installed", "job", "kernel_isolation",
  "module", "port", "verdict"];
const JOB_KEYS = ["action", "finished", "id", "ok", "port", "result", "started", "state"];

test("wsl API: STATUS shape before any check - nulls, no job; port 422 (0 / 65536 / abc), blank port -> port null", async ({ request }) => {
  const st = await get(request, "/wsl/status");
  const { ok: _ok, mock, ...rest } = st;
  expect(mock).toBe(true);
  expect(Object.keys(rest).sort()).toEqual(STATUS_KEYS);
  expect(st).toMatchObject({ module: null, installed: null, distro: "", kernel_isolation: null, port: null,
    dns_protected: null, direct_leak: null, verdict: "", checked_at: null, busy: null, job: null });
  for (const p of ["0", "65536", "abc", "-1", "1.5"]) {
    const r = await request.get(`/api/main/wsl/status?port=${p}`);
    expect(r.status(), p).toBe(422);
    expect(JSON.stringify(await r.json())).toContain("Некорректный номер порта");
  }
  expect((await get(request, "/wsl/status?port=%20")).port).toBeNull();
  expect((await get(request, "/wsl/status?port=65535")).port).toMatchObject({ port: 65535, ok: false, latency_ms: 0 });
  // nothing was started by these reads
  expect((await get(request, "/wsl/log")).jobs).toEqual([]);
});

test("wsl API: refresh=1 starts one status job (job id), a second refresh while busy gives job null; then checked", async ({ request }) => {
  const a = await get(request, "/wsl/status?refresh=1&port=1015");
  expect(a.job).toBe("w1");
  expect(a.busy).toMatchObject({ id: "w1", action: "status", state: "running", port: 1015 });
  expect(Object.keys(a.busy).sort()).toEqual(JOB_KEYS);
  const b = await get(request, "/wsl/status?refresh=1");
  expect(b.job).toBeNull();
  expect(b.busy.id).toBe("w1");
  await idle(request);
  const c = await get(request, "/wsl/status?port=1015");
  expect(c).toMatchObject({ module: true, installed: true, distro: "Ubuntu-24.04", kernel_isolation: false,
    port: { port: 1015, ok: true }, busy: null, job: null });
  expect(typeof c.checked_at).toBe("number");
  const jobs = (await get(request, "/wsl/log")).jobs;
  expect(jobs).toHaveLength(1);
  expect(jobs[0]).toMatchObject({ id: "w1", action: "status", state: "done", ok: true });
  expect(jobs[0].finished).toBeGreaterThanOrEqual(jobs[0].started);
});

test("wsl API: one job at a time - apply / audit / remove / refresh while busy -> 409 code busy «уже выполняется: apply»", async ({ request }) => {
  const j = await post(request, "/wsl/apply", { port: 1015 });
  expect(j).toMatchObject({ job: "w1", action: "apply" });
  for (const [path, data] of [["/wsl/apply", { port: 1015 }], ["/wsl/audit", { port: 1015 }],
    ["/wsl/remove", { confirm: true }]] as const) {
    const r = await request.post(`/api/main${path}`, { data });
    expect(r.status(), path).toBe(409);
    expect((await r.json()).detail, path).toEqual({ detail: "уже выполняется: apply", code: "busy" });
  }
  expect((await get(request, "/wsl/status?refresh=1")).job).toBeNull();
  await idle(request);
  expect((await post(request, "/wsl/audit", { port: 1015 })).job).toBe("w2");             // free again; ids go on
});

test("wsl API: port and confirmation checks - 422 before the host for apply / audit / remove", async ({ request }) => {
  for (const path of ["/wsl/apply", "/wsl/audit"])
    for (const data of [{}, { port: null }, { port: "" }, { port: 0 }, { port: 70000 }, { port: "x" }]) {
      const r = await request.post(`/api/main${path}`, { data });
      expect(r.status(), `${path} ${JSON.stringify(data)}`).toBe(422);
    }
  for (const data of [{}, { confirm: "true" }, { confirm: 1 }, { confirm: false }, { full_clean: true }, { confirm: true, port: "x" }])
    expect((await request.post("/api/main/wsl/remove", { data })).status(), JSON.stringify(data)).toBe(422);
  expect((await get(request, "/wsl/log")).jobs).toEqual([]);                             // nothing started
  expect((await post(request, "/wsl/apply", { port: "2080" })).action).toBe("apply");    // a numeric string is a port
  await idle(request);
  expect((await get(request, "/wsl/log")).jobs[0].port).toBe(2080);
});

test("wsl API: apply -> LINE shape, journal of the job, result, jail on; audit isolated; remove full_clean -> jail off", async ({ request }) => {
  await post(request, "/wsl/apply", { port: 1015 });
  await idle(request);
  const log = await get(request, "/wsl/log");
  expect(log.lines).toHaveLength(5);
  for (const [i, l] of log.lines.entries()) {
    expect(Object.keys(l).sort()).toEqual(["job", "level", "msg", "seq", "ts"]);
    expect(l).toMatchObject({ seq: i + 1, job: "w1" });
    expect(l.ts).toMatch(/^\d\d:\d\d:\d\d$/);
    expect(["STEP", "INFO", "SUCCESS", "ERROR", "WARN", "TIMESTAMP"]).toContain(l.level);
  }
  expect(log.lines[0]).toMatchObject({ level: "STEP", msg: "=== Применение изоляции WSL2 на порт 1015 ===" });
  expect(log.jobs[0]).toMatchObject({ state: "done", ok: true, result: { message: "Правила сетевой изоляции WSL2 успешно применены!" } });
  expect((await get(request, "/wsl/status")).kernel_isolation).toBe(true);
  // audit with the jail: isolated, no leak
  await post(request, "/wsl/audit", { port: 1015 });
  await idle(request);
  expect((await get(request, "/wsl/log")).jobs.at(-1).result).toEqual({ dns_leak_protected: true, direct_leak_detected: false, verdict: "isolated" });
  expect(await get(request, "/wsl/status")).toMatchObject({ dns_protected: true, direct_leak: false, verdict: "isolated" });
  // remove with the full clean-up
  await post(request, "/wsl/remove", { confirm: true, full_clean: true });
  await idle(request);
  const after = await get(request, "/wsl/log");
  expect(after.jobs.at(-1)).toMatchObject({ action: "remove", ok: true, result: { full_clean: true } });
  expect(after.lines.some((l: { job: string; msg: string }) => l.job === after.jobs.at(-1).id && l.msg.startsWith("Полная очистка"))).toBe(true);
  expect(await get(request, "/wsl/status")).toMatchObject({ kernel_isolation: false, dns_protected: null, direct_leak: null, verdict: "" });
});

test("wsl API: audit without the jail -> DIRECT (leak), remove without full_clean has no clean-up line", async ({ request }) => {
  await post(request, "/wsl/audit", { port: 1015 });
  await idle(request);
  const l = await get(request, "/wsl/log");
  expect(l.jobs[0].result).toEqual({ dns_leak_protected: false, direct_leak_detected: true, verdict: "direct" });
  expect(l.lines.map((x: { level: string }) => x.level)).toContain("ERROR");
  expect(await get(request, "/wsl/status")).toMatchObject({ dns_protected: false, direct_leak: true, verdict: "direct" });
  await post(request, "/wsl/remove", { confirm: true });
  await idle(request);
  const r = await get(request, "/wsl/log");
  expect(r.jobs.at(-1).result).toEqual({ full_clean: false });
  expect(r.lines.filter((x: { msg: string }) => x.msg.startsWith("Полная очистка"))).toEqual([]);
});

test("wsl API: journal - since filter, DELETE clears lines but keeps seq, new lines go on from it; jobs stay", async ({ request }) => {
  await post(request, "/wsl/apply", { port: 1015 });
  await idle(request);
  const all = await get(request, "/wsl/log");
  expect(all.seq).toBe(5);
  expect((await get(request, "/wsl/log?since=3")).lines.map((l: { seq: number }) => l.seq)).toEqual([4, 5]);
  expect((await get(request, "/wsl/log?since=5")).lines).toEqual([]);
  expect((await get(request, "/wsl/log?since=99")).lines).toEqual([]);
  expect(await body(await request.delete("/api/main/wsl/log"))).toMatchObject({ seq: 5 });
  const cleared = await get(request, "/wsl/log");
  expect(cleared).toMatchObject({ seq: 5, lines: [], epoch: all.epoch });
  expect(cleared.jobs).toHaveLength(1);
  await post(request, "/wsl/audit", { port: 1015 });
  await idle(request);
  const next = await get(request, "/wsl/log");
  expect(next.lines[0].seq).toBe(6);
  expect(next.lines.every((l: { job: string }) => l.job === "w2")).toBe(true);
});

test("wsl API: active_port = the first running demo node; status port open for it, closed for a stopped one", async ({ request }) => {
  const ap = await get(request, "/wsl/active_port");
  expect(Object.keys(ap).filter((k) => !["ok", "mock"].includes(k)).sort()).toEqual(["found", "name", "port", "sid"]);
  expect(ap.found).toBe(true);
  const nodes = (await get(request, "/nodes")).nodes as { sid: string; port: number; running: boolean }[];
  const first = nodes.find((n) => n.running)!;
  expect(ap).toMatchObject({ sid: first.sid, port: first.port });
  expect((await get(request, `/wsl/status?port=${ap.port}`)).port).toMatchObject({ port: ap.port, ok: true });
  const stopped = nodes.find((n) => !n.running && n.port && n.port !== 1015);
  if (stopped) expect((await get(request, `/wsl/status?port=${stopped.port}`)).port.ok).toBe(false);
});

test("wsl API: SSE wsl_log (one per line, in order) and wsl_done after a job", async ({ page, request }) => {
  await sse(page, ["wsl_log", "wsl_done"]);
  await page.waitForTimeout(1200);                               // the wsl poller (0.5 s) took its first look
  const j = await post(request, "/wsl/apply", { port: 1015 });
  await expect.poll(async () => (await events(page, "wsl_done")) as { job: string }[], { timeout: 10_000 })
    .toContainEqual({ job: j.job, action: "apply", ok: true, result: { message: "Правила сетевой изоляции WSL2 успешно применены!" } });
  const lines = (await events(page, "wsl_log")) as { seq: number; job: string }[];
  expect(lines.map((l) => l.seq)).toEqual([1, 2, 3, 4, 5]);
  expect(lines.every((l) => l.job === j.job)).toBe(true);
  // after a sandbox reset (new epoch) the numbering starts again and lines still arrive
  await request.post("/api/main/wsl/sandbox", { data: { reset: true } });
  await page.waitForTimeout(800);
  const j2 = await post(request, "/wsl/audit", { port: 1015 });
  expect(j2.job).toBe("w1");
  await expect.poll(async () => ((await events(page, "wsl_done")) as { action: string }[]).filter((e) => e.action === "audit").length,
    { timeout: 10_000 }).toBe(1);
  const l2 = ((await events(page, "wsl_log")) as { seq: number; job: string; msg: string }[]).slice(5);
  expect(l2[0].seq).toBe(1);
  expect(l2[0].msg).toContain("Запуск комплексного аудита");
});

test("wsl API: sandbox control - reset gives a new epoch and an empty journal; reset:false keeps it", async ({ request }) => {
  await post(request, "/wsl/apply", { port: 1015 });
  await idle(request);
  const e1 = (await get(request, "/wsl/log")).epoch;
  expect(e1).toMatch(/^[0-9a-f]{8}$/);
  expect((await post(request, "/wsl/sandbox", {})).epoch).toBe(e1);
  expect((await get(request, "/wsl/log")).seq).toBe(5);
  const r = await post(request, "/wsl/sandbox", { reset: true });
  expect(r.epoch).not.toBe(e1);
  expect(await get(request, "/wsl/log")).toMatchObject({ seq: 0, epoch: r.epoch, lines: [], jobs: [], busy: null });
  expect(await get(request, "/wsl/status")).toMatchObject({ checked_at: null, kernel_isolation: null });
  // a reset in the middle of a job drops it: not busy any more
  await post(request, "/wsl/apply", { port: 1015 });
  await post(request, "/wsl/sandbox", { reset: true });
  expect((await get(request, "/wsl/log")).busy).toBeNull();
  expect((await post(request, "/wsl/apply", { port: 1015 })).job).toBe("w1");
});
