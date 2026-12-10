import { expect, test, type APIResponse, type Page } from "@playwright/test";

/** API contract of Настройки / Локализация / шапка / трей (docs/main/api_settings.md) over the SANDBOX backend:
 * 404 / 409 / 422 codes, reply shapes, danger ops refused without confirmation, SSE after actions.
 * Independent: the whole sandbox is reset before each test. */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

const body = async (r: APIResponse) => (await r.json()) as Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
const detail = async (r: APIResponse) => JSON.stringify((await r.json()).detail);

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

test("options API: GET shape (values, meta ranges, parsed, tg), no secrets", async ({ request }) => {
  const o = await body(await request.get("/api/main/options"));
  expect(o.meta.start_port).toEqual({ min: 1024, max: 55535, default: 1080 });
  expect(o.meta.tg_port).toEqual({ min: 1024, max: 65535, default: 9910 });
  expect(o.meta.rotation).toMatchObject({ min: 0, max: 200 });
  expect(o.meta.layouts.length).toBeGreaterThan(0);
  for (const k of ["sp_pin_top", "sp_chain_geo_block", "proxy_start_port", "force_port_takeover",
    "launch_at_startup", "start_minimized_tray", "reconnect_intervals", "auto_rotation_vless_count", "auto_rotation_awg_count",
    "telegram_proxy_port", "restart_wsl", "restart_work_proxy", "restart_system_proxy", "restart_telegram_proxy", "wsl_watchdog_enabled"]) {
    expect(o.values, k).toHaveProperty(k);
    expect(o.meta.applied, k).toHaveProperty(k);
  }
  expect(o.parsed.reconnect_intervals).toEqual([10, 15, 30, 60, 120, 180, 30]);
  expect(o.tg).toMatchObject({ port: 9910, listen_port: 9910 });
  expect(JSON.stringify(o)).not.toMatch(/password|token|vless:\/\//i);
});

test("options API: 422 for bad values - nothing is written (all keys checked before the write)", async ({ request }) => {
  const bad: Record<string, unknown>[] = [
    { proxy_start_port: 1023 }, { proxy_start_port: 55536 }, { proxy_start_port: "abc" }, { proxy_start_port: true },
    { telegram_proxy_port: 80 }, { telegram_proxy_port: 70000 }, { reconnect_intervals: "x, 0, -5" }, { reconnect_intervals: 5 },
    { sp_pin_top: "yes" }, { auto_rotation_vless_count: "many" }, { no_such_key: 1 }, {},
  ];
  for (const data of bad) expect((await request.patch("/api/main/options", { data })).status(), JSON.stringify(data)).toBe(422);
  const r = await request.patch("/api/main/options", { data: { proxy_start_port: 2000, telegram_proxy_port: 1 } });
  expect(r.status()).toBe(422);
  expect(await detail(r)).toContain("Введите порт 1024–65535");
  const o = await body(await request.get("/api/main/options"));
  expect(o.values).toMatchObject({ proxy_start_port: 1080, telegram_proxy_port: 9910, sp_pin_top: true });
});

test("options API: applied modes, geo off needs confirm_geo_off (409 code confirm), reset keys", async ({ request }) => {
  const r = await body(await request.patch("/api/main/options", { data: { proxy_start_port: 3000, start_minimized_tray: true, sp_pin_top: false } }));
  expect(r.applied).toEqual({ proxy_start_port: "now", start_minimized_tray: "restart", sp_pin_top: "host" });
  expect(r.values).toMatchObject({ proxy_start_port: 3000, start_minimized_tray: true, sp_pin_top: false });
  const g = await request.patch("/api/main/options", { data: { sp_chain_geo_block: false } });
  expect(g.status()).toBe(409);
  expect((await g.json()).detail.code).toBe("confirm");
  expect((await body(await request.get("/api/main/options"))).values.sp_chain_geo_block).toBe(true);
  const ok = await body(await request.patch("/api/main/options", { data: { sp_chain_geo_block: false, confirm_geo_off: true } }));
  expect(ok.values.sp_chain_geo_block).toBe(false);
  // turning it back on needs no confirmation
  expect((await request.patch("/api/main/options", { data: { sp_chain_geo_block: true } })).ok()).toBe(true);
  // {values:{...}} form is accepted too
  expect((await body(await request.patch("/api/main/options", { data: { values: { auto_rotation_awg_count: -3 } } }))).values.auto_rotation_awg_count).toBe(0);
  await request.patch("/api/main/options", { data: { reconnect_intervals: "7" } });
  expect((await body(await request.post("/api/main/options/reset", { data: { key: "reconnect_intervals" } }))).values.reconnect_intervals)
    .toBe("10, 15, 30, 60, 120, 180, 30");
  for (const key of ["proxy_start_port", "", "nope"])
    expect((await request.post("/api/main/options/reset", { data: { key } })).status(), key).toBe(422);
});

test("options API: TG port applying -> applied, busy port 409/422 text, tg_link follows", async ({ request }) => {
  const busy = await request.patch("/api/main/options", { data: { telegram_proxy_port: 9150 } });
  expect(busy.status()).toBe(422);
  expect(await detail(busy)).toContain("Порт 9150 занят");
  const r = await body(await request.patch("/api/main/options", { data: { telegram_proxy_port: 9920 } }));
  expect(r.tg_port).toEqual({ state: "applying", port: 9920 });
  await expect.poll(async () => (await body(await request.get("/api/main/options"))).tg.listen_port, { timeout: 8_000 }).toBe(9920);
  expect((await body(await request.get("/api/main/options/tg_link"))).url).toBe("tg://socks?server=127.0.0.1&port=9920");
  const same = await body(await request.patch("/api/main/options", { data: { telegram_proxy_port: 9920 } }));
  expect(same.tg_port).toEqual({ state: "applied", port: 9920 });
});

test("options API: On-Bridge - plan, migrate needs {confirm:true} (422), done once then an empty plan", async ({ request }) => {
  const plan = await body(await request.get("/api/main/options/onbridge/plan"));
  expect(plan).toMatchObject({ chain: 1, skip: 1 });
  for (const data of [{}, { confirm: "yes" }, { confirm: 1 }])
    expect((await request.post("/api/main/options/onbridge/migrate", { data })).status()).toBe(422);
  expect((await body(await request.get("/api/main/options/onbridge/plan"))).chain).toBe(1);   // nothing migrated
  const m = await body(await request.post("/api/main/options/onbridge/migrate", { data: { confirm: true } }));
  expect(m).toMatchObject({ dry_run: false, done: 1, skip: 1, errors: 0 });
  expect(m.backup).toBeTruthy();
  expect((await body(await request.get("/api/main/options/onbridge/plan"))).plan).toEqual([]);
});

test("localization API: shape, unknown / empty -> 422, app.state.lang follows", async ({ request }) => {
  const l = await body(await request.get("/api/main/localization"));
  expect(l.lang).toBe("ru");
  expect(l.languages.map((x: { code: string }) => x.code)).toEqual(["en", "ru"]);
  for (const lang of ["xx", "", null]) expect((await request.put("/api/main/localization", { data: { lang } })).status()).toBe(422);
  expect((await body(await request.put("/api/main/localization", { data: { lang: "en" } }))).lang).toBe("en");
  expect((await body(await request.get("/api/main/app/state"))).lang).toBe("en");
});

test("tray API: shape, PATCH only tray keys (422 otherwise), actions show / mod / restart / unknown / exit", async ({ request }) => {
  const t = await body(await request.get("/api/main/tray"));
  expect(t).toMatchObject({ supported: true });
  expect(Object.keys(t.values).sort()).toEqual(["launch_at_startup", "restart_system_proxy", "restart_telegram_proxy",
    "restart_work_proxy", "restart_wsl", "start_minimized_tray", "wsl_watchdog_enabled"]);
  expect(t.items.map((i: { id: string }) => i.id)).toEqual(["show", "mods", "launch_at_startup", "start_minimized_tray",
    "restart_services", "restart_telegram", "wsl_watchdog", "rs", "exit"]);
  expect(t.items.find((i: { id: string }) => i.id === "exit").danger).toBe(true);
  for (const data of [{ proxy_start_port: 2000 }, {}, { launch_at_startup: "yes" }])
    expect((await request.patch("/api/main/tray", { data })).status(), JSON.stringify(data)).toBe(422);
  const pOn = await body(await request.patch("/api/main/tray", { data: { wsl_watchdog_enabled: true, restart_wsl: true } }));
  expect(pOn.values).toMatchObject({ wsl_watchdog_enabled: true, restart_wsl: true });
  expect(pOn.applied).toEqual({ wsl_watchdog_enabled: "host", restart_wsl: "host" });
  expect((await body(await request.get("/api/main/app/services/flags"))).flags.wsl).toBe(true);
  expect((await body(await request.get("/api/main/app/state"))).watchdog).toMatchObject({ enabled: true, text: "ok" });
  const p = await body(await request.patch("/api/main/tray", { data: { wsl_watchdog_enabled: false, restart_wsl: false } }));
  expect(p.values).toMatchObject({ wsl_watchdog_enabled: false, restart_wsl: false });
  expect(p.applied).toEqual({ wsl_watchdog_enabled: "host", restart_wsl: "host" });
  expect((await body(await request.get("/api/main/app/services/flags"))).flags.wsl).toBe(false);
  expect((await body(await request.get("/api/main/app/state"))).watchdog).toMatchObject({ enabled: false, text: "off" });
  expect((await body(await request.post("/api/main/tray/action", { data: { id: "mod:profiles" } })))).toMatchObject({ opened: "profiles" });
  expect((await request.post("/api/main/tray/action", { data: { id: "mod:nope" } })).status()).toBe(404);
  expect((await request.post("/api/main/tray/action", { data: { id: "bogus" } })).status()).toBe(422);
  expect((await request.post("/api/main/tray/action", { data: { id: "exit", confirm: "yes" } })).status()).toBe(422);
  const rt = await body(await request.post("/api/main/tray/action", { data: { id: "restart_telegram" } }));
  expect(rt).toMatchObject({ started: true, which: ["telegram"] });
  const again = await request.post("/api/main/tray/action", { data: { id: "restart_services" } });
  expect(again.status()).toBe(409);
  expect((await again.json()).detail.code).toBe("busy");
  const ex = await body(await request.post("/api/main/tray/action", { data: { id: "exit", confirm: true } }));
  expect(ex).toMatchObject({ exiting: true, mock: true });
});

test("tray API: the «Моды» submenu = enabled mods in the tab order; hidden with none; a disabled mod is not opened", async ({ request }) => {
  const kids = async () => ((await body(await request.get("/api/main/tray"))).items as { id: string; visible: boolean; children?: { id: string }[] }[])
    .find((i) => i.id === "mods")!;
  expect((await kids()).children!.map((c) => c.id)).toEqual(["mod:chains", "mod:apps", "mod:profiles"]);
  await request.put("/api/main/mods/order", { data: { order: ["profiles"] } });
  expect((await kids()).children!.map((c) => c.id)).toEqual(["mod:profiles", "mod:chains", "mod:apps"]);
  await request.post("/api/main/mods/_sandbox", { data: { id: "apps", enabled: false } });
  expect((await kids()).children!.map((c) => c.id)).toEqual(["mod:profiles", "mod:chains"]);
  expect((await request.post("/api/main/tray/action", { data: { id: "mod:apps" } })).status()).toBe(404);
  for (const id of ["profiles", "chains"]) await request.post("/api/main/mods/_sandbox", { data: { id, enabled: false } });
  const m = await kids();
  expect(m.visible).toBe(false);
  expect(m.children).toEqual([]);
});

test("app API: state shape, exit needs confirm, flags 422, restart codes, workspaces 404, log paging", async ({ request }) => {
  const st = await body(await request.get("/api/main/app/state"));
  for (const k of ["version", "lang", "hidden", "counts", "workspace", "update", "services", "watchdog", "tray", "frozen", "log_seq"])
    expect(st, k).toHaveProperty(k);
  expect(st.counts.total).toBe(st.counts.all);
  expect([404, 405]).toContain((await request.post("/api/main/app/show")).status());
  expect([404, 405]).toContain((await request.post("/api/main/app/hide")).status());
  expect((await body(await request.post("/api/main/app/refresh"))).mock).toBe(true);
  for (const data of [{}, { confirm: false }, { confirm: "true" }]) expect((await request.post("/api/main/app/exit", { data })).status()).toBe(422);
  for (const data of [{}, { wsl: "no" }, { nope: true }]) expect((await request.put("/api/main/app/services/flags", { data })).status(), JSON.stringify(data)).toBe(422);
  expect((await body(await request.put("/api/main/app/services/flags", { data: { work: false } }))).flags)
    .toEqual({ wsl: false, work: false, system: true, telegram: true });
  expect((await body(await request.get("/api/main/options"))).values.restart_work_proxy).toBe(false);
  expect((await request.post("/api/main/app/services/restart", { data: { only: "dns" } })).status()).toBe(422);
  await request.put("/api/main/app/services/flags", { data: { wsl: false, work: false, system: false, telegram: false } });
  const none = await request.post("/api/main/app/services/restart", { data: {} });
  expect(none.status()).toBe(409);
  expect((await none.json()).detail).toMatchObject({ code: "nothing", detail: "Выберите хотя бы один сервис для перезапуска." });
  // WorkSpace
  const ws = await body(await request.get("/api/main/app/workspaces"));
  expect(ws).toMatchObject({ current: "" });
  expect(ws.items.map((w: { id: string }) => w.id)).toEqual(["ws1", "ws2"]);
  expect((await request.put("/api/main/app/workspace", { data: { id: "ws9" } })).status()).toBe(404);
  const set = await body(await request.put("/api/main/app/workspace", { data: { id: "ws1" } }));
  expect(set.current).toBe("ws1");
  const st2 = await body(await request.get("/api/main/app/state"));
  expect(st2.workspace).toEqual({ id: "ws1", name: "Работа" });
  expect(st2.counts.scope).toBe("ws1");
  expect(st2.counts.total).toBe(ws.items[0].count);
  expect((await body(await request.put("/api/main/app/workspace", { data: { id: "" } }))).current).toBe("");
  // log: after / limit
  const log = await body(await request.get("/api/main/app/log"));
  expect(log.lines.length).toBeGreaterThan(3);
  const tail = await body(await request.get(`/api/main/app/log?after=${log.next - 2}`));
  expect(tail.lines.map((l: { seq: number }) => l.seq)).toEqual([log.next - 1, log.next]);
  expect((await body(await request.get("/api/main/app/log?limit=1"))).lines).toHaveLength(1);
  expect((await body(await request.get(`/api/main/app/log?after=${log.next}`))).lines).toEqual([]);
});

test("app API: SSE «app» after a WorkSpace / flags change, «log» after refresh", async ({ page, request }) => {
  await sse(page, ["app", "log"]);
  await page.waitForTimeout(1500);
  await request.put("/api/main/app/workspace", { data: { id: "ws2" } });
  await expect.poll(async () => (await events(page, "app") as { workspace: { id: string } | null }[])
    .some((e) => e.workspace?.id === "ws2"), { timeout: 8_000 }).toBe(true);
  await request.put("/api/main/app/services/flags", { data: { telegram: false } });
  await expect.poll(async () => (await events(page, "app") as { services: { flags: { telegram: boolean } } }[])
    .some((e) => e.services.flags.telegram === false), { timeout: 8_000 }).toBe(true);
  await request.post("/api/main/app/refresh");
  await expect.poll(async () => (await events(page, "log") as { lines: { text: string }[] }[])
    .some((e) => e.lines.some((l) => l.text.includes("[UI] refreshed"))), { timeout: 8_000 }).toBe(true);
  await request.put("/api/main/app/workspace", { data: { id: "" } });
});
