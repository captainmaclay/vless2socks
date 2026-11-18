import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

/** API contract of the Моды tab (docs/main/api_mods.md) over the SANDBOX backend: codes 404 / 409 / 422, reply
 * shapes, SSE after actions. Independent: the whole sandbox is reset before each test (own sandbox per shard). */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

const j = async (r: Promise<import("@playwright/test").APIResponse>) => (await r).json();
const code = async (r: import("@playwright/test").APIResponse) => (await r.json()).detail?.code;
const act = (request: APIRequestContext, id: string, data: unknown) => request.post(`/api/main/mods/${id}/action`, { data });

/** In-page EventSource on /api/main/events collecting the named events into window.__ev. */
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

test("mods API: GET /mods shape - MOD fields, order, folder, lang, rev, no secrets", async ({ request }) => {
  const d = await j(request.get("/api/main/mods"));
  expect(d).toMatchObject({ order: ["chains", "apps", "profiles"], lang: "ru", host_up: true, mock: true });
  expect(typeof d.folder).toBe("string");
  expect(d.rev).toMatch(/^[0-9a-f]{6,}$/);
  for (const m of d.mods) {
    for (const k of ["id", "icon", "title", "about", "name", "description", "version", "api", "control_port", "service",
      "carries_traffic", "enabled", "autostart", "running", "code_stale", "version_stamp", "code_stamp", "cards", "tags_live", "web"])
      expect(m, `${m.id}.${k}`).toHaveProperty(k);
    expect(m.name).toHaveProperty("ru");
    expect(m.name).toHaveProperty("en");
  }
  expect(d.mods.find((m: { id: string }) => m.id === "chains").web).toBe(true);
  expect(d.mods.find((m: { id: string }) => m.id === "profiles").cards).toMatchObject({ section_key: "sys:profile" });
  expect(JSON.stringify(d)).not.toMatch(/vless:\/\/|PrivateKey|password/i);
  const st = await j(request.get("/api/main/mods/apps/status"));
  expect(Object.keys(st).sort()).toEqual(["cards_live", "code_stale", "code_stamp", "id", "running", "tags_live", "version_stamp"].sort());
});

test("mods API: 404 for an unknown mod (status, open, autostart, action, _sandbox)", async ({ request }) => {
  const r1 = await request.get("/api/main/mods/nope/status");
  expect(r1.status()).toBe(404);
  const r2 = await request.post("/api/main/mods/nope/open", { data: {} });
  expect(r2.status()).toBe(404);
  expect(await code(r2)).toBe("not_found");
  expect((await request.put("/api/main/mods/nope/autostart", { data: { on: true } })).status()).toBe(404);
  expect((await act(request, "nope", { action: { kind: "mod", id: "x" } })).status()).toBe(404);
  expect((await request.post("/api/main/mods/_sandbox", { data: { id: "nope", running: true } })).status()).toBe(404);
});

test("mods API: 422 on bad bodies (order, autostart, action)", async ({ request }) => {
  for (const data of [{}, { order: "apps" }, { order: ["apps", "nope"] }]) {
    const r = await request.put("/api/main/mods/order", { data });
    expect(r.status(), JSON.stringify(data)).toBe(422);
  }
  // nothing was written by the refused order
  expect((await j(request.get("/api/main/mods"))).order).toEqual(["chains", "apps", "profiles"]);
  for (const on of ["yes", 1, null]) expect((await request.put("/api/main/mods/profiles/autostart", { data: { on } })).status()).toBe(422);
  for (const data of [{}, { action: "x" }, { action: { kind: "bogus" } }, { action: { kind: "mod" } },
    { action: { kind: "host", cmd: "rm.rf", args: [] } }])
    expect((await act(request, "profiles", data)).status(), JSON.stringify(data)).toBe(422);
});

test("mods API: order - a partial list keeps the rest at the end, duplicates collapse; GET follows", async ({ request }) => {
  const r = await j(request.put("/api/main/mods/order", { data: { order: ["profiles", "profiles"] } }));
  expect(r.order).toEqual(["profiles", "chains", "apps"]);
  expect((await j(request.get("/api/main/mods"))).order).toEqual(["profiles", "chains", "apps"]);
});

test("mods API: a disabled mod - open 409 code disabled, card action «disabled», status still answers", async ({ request }) => {
  await request.post("/api/main/mods/_sandbox", { data: { id: "profiles", enabled: false } });
  const r = await request.post("/api/main/mods/profiles/open", { data: {} });
  expect(r.status()).toBe(409);
  expect(await r.json()).toMatchObject({ detail: { code: "disabled" } });
  expect(JSON.stringify(await r.json())).toContain("выключен");
  const a = await j(act(request, "profiles", { action: { kind: "mod", id: "cli", args: ["1"] } }));
  expect(a.delivered).toBe("disabled");
  const d = await j(request.get("/api/main/mods"));
  expect(d.mods.find((m: { id: string }) => m.id === "profiles").enabled).toBe(false);
  expect((await request.get("/api/main/mods/profiles/status")).status()).toBe(200);
});

test("mods API: host card actions - node.show / node.bridge_setup / node.copy_ip, unknown port 404", async ({ request }) => {
  const nodes = (await j(request.get("/api/main/nodes"))).nodes as { sid: string; port: number }[];
  const n = nodes.find((x) => x.port)!;
  const show = await j(act(request, "profiles", { action: { kind: "host", cmd: "node.show", args: [n.port] } }));
  expect(show.navigate).toEqual({ tab: "proxies", sid: n.sid, port: n.port });
  const br = await j(act(request, "profiles", { action: { kind: "host", cmd: "node.bridge_setup", args: [n.port] } }));
  expect(br.navigate).toMatchObject({ tab: "proxies", sid: n.sid, dialog: "bridge_setup" });
  const ip = await j(act(request, "profiles", { action: { kind: "host", cmd: "node.copy_ip", args: [n.port] } }));
  expect(ip.sid).toBe(n.sid);
  expect(typeof ip.ip).toBe("string");
  const miss = await act(request, "profiles", { action: { kind: "host", cmd: "node.show", args: [1] } });
  expect(miss.status()).toBe(404);
  // inline edit: an empty text is not validated, a mod action without an id is refused
  expect((await j(act(request, "profiles", { action: { kind: "mod", id: "set_ip", args: ["1"] }, text: "", validate: "ip" }))).delivered).toBe("queued");
  expect((await act(request, "profiles", { action: { kind: "mod", id: "" } })).status()).toBe(422);
  // IPv6 is an IP too
  expect((await act(request, "profiles", { action: { kind: "mod", id: "set_ip", args: ["1"] }, text: "2001:db8::1", validate: "ip" })).status()).toBe(200);
});

test("mods API: apps memberships (by sid / all), summary, sections (key filter)", async ({ request }) => {
  const all = await j(request.get("/api/main/mods/apps/memberships"));
  expect(Object.keys(all.by_sid).sort()).toEqual(["Proxy-1", "Proxy-2", "Proxy-4"]);
  expect(all.by_sid["Proxy-4"][0]).toMatchObject({ app_sys: "discord", proto: "wireguard", position: 1, sub_sys: "discord.wireguard" });
  const none = await j(request.get("/api/main/mods/apps/memberships?sid=Proxy-9"));
  expect(none).toMatchObject({ sid: "Proxy-9", memberships: [] });
  const s = await j(request.get("/api/main/mods/apps/summary"));
  expect(s.apps.map((a: { sys: string; n: number }) => `${a.sys}:${a.n}`)).toEqual(["discord:3", "telegram:1"]);
  expect(s.apps[0].subs[1]).toEqual({ proto: "wireguard", proto_title: "WireGuard", n: 1 });
  expect((await j(request.get("/api/main/mods/sections?key=sys:nope"))).sections).toEqual([]);
  const sec = (await j(request.get("/api/main/mods/sections"))).sections[0];
  expect(sec).toMatchObject({ mod: "profiles", enabled: true, live: false });
  expect(sec.section.cards).toHaveLength(2);
});

test("mods API: the language follows localization (titles / about), rev changes", async ({ request }) => {
  const ru = await j(request.get("/api/main/mods"));
  expect(ru.mods.find((m: { id: string }) => m.id === "apps").title).toBe("Приложения");
  expect((await request.put("/api/main/localization", { data: { lang: "en" } })).ok()).toBe(true);
  const en = await j(request.get("/api/main/mods"));
  expect(en.lang).toBe("en");
  expect(en.mods.find((m: { id: string }) => m.id === "apps").title).toBe("Applications");
  expect(en.mods.find((m: { id: string }) => m.id === "chains").about).toContain("Proxy chains");
  expect(en.rev).not.toBe(ru.rev);
});

test("mods API: SSE «mods.changed» after order / autostart / language, «mods» after a status change", async ({ page, request }) => {
  await sse(page, ["mods", "mods.changed", "navigate"]);
  await page.waitForTimeout(3500);                                  // the mods poller (3 s) took its look
  const before = (await events(page, "mods.changed")).length;
  await request.put("/api/main/mods/order", { data: { order: ["apps"] } });
  await expect.poll(async () => (await events(page, "mods.changed")).length, { timeout: 10_000 }).toBeGreaterThan(before);
  expect((await events(page, "mods.changed")).at(-1)).toEqual({ reason: "settings" });
  const n1 = (await events(page, "mods.changed")).length;
  await request.put("/api/main/mods/profiles/autostart", { data: { on: false } });
  await expect.poll(async () => (await events(page, "mods.changed")).length, { timeout: 10_000 }).toBeGreaterThan(n1);
  const n2 = (await events(page, "mods.changed")).length;
  await request.put("/api/main/localization", { data: { lang: "en" } });
  await expect.poll(async () => (await events(page, "mods.changed")).length, { timeout: 10_000 }).toBeGreaterThan(n2);
  await request.post("/api/main/mods/_sandbox", { data: { id: "profiles", cards_live: true } });
  await expect.poll(async () => (await events(page, "mods") as { mods: { id: string; cards_live: boolean }[] }[])
    .some((e) => e.mods.some((m) => m.id === "profiles" && m.cards_live)), { timeout: 10_000 }).toBe(true);
  const nav = await j(request.post("/api/main/mods/chains/show", { data: { focus: "c-1" } }));
  expect(nav.shells).toBeGreaterThan(0);
  await expect.poll(() => events(page, "navigate")).toContainEqual({ tab: "mods", sub: ["chains", "c-1"] });
});
