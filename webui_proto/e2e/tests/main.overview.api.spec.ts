import { expect, test, type APIRequestContext, type APIResponse } from "@playwright/test";

/** API contract of the Overview tab (docs/main/api_overview.md) over the SANDBOX backend: reply shapes, refusal codes
 * (404 / 409 / 422 + body.detail.code), no secrets in any reply, SSE after actions. Own sandbox reset in beforeEach;
 * serial: every test resets the one sandbox of this shard. */
test.describe.configure({ mode: "serial" });

const A = "/api/main";
// secrets of the sandbox fixtures (main_ui/sandbox/proxies.py): never in an Overview reply
const SECRETS = ["5a1d0b7e-0000-4000-8000-0000000000", "SANDBOXprivateKEY", "SANDBOXpeerPUBLIC", "sandbox-pass-07",
  "vless://", "wireguard://", "amneziawg://", "socks5://", "openvpn://"];

test.beforeEach(async ({ request }) => {
  expect((await request.post(`${A}/sandbox/reset`)).ok()).toBe(true);
});

async function refused(r: APIResponse, status: number, code?: string): Promise<string> {
  expect(r.status(), await r.text()).toBe(status);
  const b = await r.json();
  const d = typeof b.detail === "object" ? b.detail : { detail: b.detail };
  if (code) expect(d.code).toBe(code);
  expect(typeof d.detail).toBe("string");
  return d.detail as string;
}

async function ok(r: APIResponse) {
  expect(r.ok(), `${r.url()} -> ${r.status()} ${await r.text()}`).toBe(true);
  return r.json();
}

const noSecrets = (where: string, body: unknown) => {
  const s = JSON.stringify(body);
  for (const x of SECRETS) expect(s, `${where} carries ${x}`).not.toContain(x);
};

/** Read the SSE stream /api/main/events until `want` matched (or the timeout); returns the events seen. */
async function sse(baseURL: string, want: (name: string, data: any) => boolean, during: () => Promise<void>, ms = 8000) {
  const ac = new AbortController();
  const seen: { name: string; data: any }[] = [];
  const res = await fetch(`${baseURL}${A}/events`, { signal: ac.signal, headers: { Accept: "text/event-stream" } });
  const reader = res.body!.getReader();
  const dec = new TextDecoder();
  let buf = "";
  let hit = false;
  let started = false;
  const deadline = Date.now() + ms;
  const timer = setTimeout(() => ac.abort(), ms);
  try {
    while (!hit && Date.now() < deadline) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true }).replace(/\r\n/g, "\n");
      let i: number;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const chunk = buf.slice(0, i);
        buf = buf.slice(i + 2);
        let name = "message";
        let data = "";
        for (const line of chunk.split("\n")) {
          if (line.startsWith("event:")) name = line.slice(6).trim();
          else if (line.startsWith("data:")) data += line.slice(5).trim();
        }
        let parsed: any = data;
        try { parsed = JSON.parse(data); } catch { /* plain */ }
        seen.push({ name, data: parsed });
        if (name === "host" && !started) {
          started = true;
          await new Promise((r) => setTimeout(r, 1500));       // let the pollers take their baseline first
          await during();
        } else if (started && want(name, parsed)) hit = true;
      }
    }
  } catch (e) {
    if (!(e instanceof Error && e.name === "AbortError")) throw e;
  } finally {
    clearTimeout(timer);
    ac.abort();
  }
  return { hit, seen };
}

test("overview api: state shape - view, rows by kind, counts, mock; topology mask unless revealed", async ({ request }) => {
  const st = await ok(await request.get(`${A}/overview/state`));
  expect(st.mock).toBe(true);
  for (const k of ["view", "tabs", "groups", "filter_options", "rows", "visible", "watcher", "counts", "scope", "workspaces", "classic_onbridge", "rev"])
    expect(st, `STATE.${k}`).toHaveProperty(k);
  for (const k of ["mode", "filter", "running_first", "tabs", "sort_default", "filter_target", "filter_count", "sp_pin_top"])
    expect(st.view, `view.${k}`).toHaveProperty(k);
  expect(st.view.mode).toBe("list");
  expect(st.counts).toEqual({ total: 8, running: 4 });
  expect(st.classic_onbridge).toBe(1);
  const kinds = new Set(st.rows.map((r: any) => r.kind));
  for (const k of ["topology", "card", "mod_header", "mod_card"]) expect(kinds.has(k), `row kind ${k}`).toBe(true);
  const topo = st.rows.find((r: any) => r.kind === "topology");
  expect(topo.stages[0].value).toContain("***.***.***.***");
  expect(topo.eye).toBe(true);
  const card = st.rows.find((r: any) => r.kind === "card" && r.sid === "Proxy-1");
  for (const k of ["sid", "section", "port", "dot", "order_text", "name", "ports", "geo", "globe", "globe_state", "badges", "toggle", "running", "reserved"])
    expect(card, `card.${k}`).toHaveProperty(k);
  expect(["up", "starting", "unhealthy", "down"]).toContain(card.dot);
  expect(["start", "stop", "busy"]).toContain(card.toggle.state);
  expect(st.visible).toHaveLength(8);
  expect(st.filter_options.map((o: any) => o.section)).toEqual(expect.arrayContaining(["all", "type", "group", "set"]));
  const rev = await ok(await request.get(`${A}/overview/state?reveal_host_ip=1`));
  expect(rev.rows.find((r: any) => r.kind === "topology").stages[0].value).toContain("198.51.100.23");
});

test("overview api: no secrets in any Overview reply (state in every view, menus, names, groups, watcher, apps, migrate)", async ({ request }) => {
  const gets = ["/overview/state", "/overview/state?reveal_host_ip=1", "/overview/tab_picker", "/groups", "/watcher",
    "/overview/apps", "/overview/workspaces", "/overview/onbridge/migrate", "/overview/telegram_link", "/groups/g1/delete_preview"];
  for (let i = 1; i <= 8; i++) gets.push(`/overview/nodes/Proxy-${i}/menu`, `/overview/nodes/Proxy-${i}/names`);
  for (const g of gets) noSecrets(g, await ok(await request.get(`${A}${g}`)));
  for (const mode of ["groups", "group:sys:system", "group:sys:apps", "group:g2"]) {
    if (mode.startsWith("group:")) await ok(await request.post(`${A}/overview/tabs`, { data: { open: [mode.slice(6)] } }));
    else await ok(await request.put(`${A}/overview/view`, { data: { mode } }));
    noSecrets(`state ${mode}`, await ok(await request.get(`${A}/overview/state`)));
  }
  noSecrets("delete_preview", await ok(await request.post(`${A}/overview/nodes/delete_preview`, { data: { sids: ["Proxy-1", "Proxy-2"] } })));
  noSecrets("set", await ok(await request.post(`${A}/overview/nodes/set`, { data: { sids: ["Proxy-2"], set: { killswitch: true } } })));
  const tg = await ok(await request.get(`${A}/overview/telegram_link`));
  expect(tg.url).toMatch(/^tg:\/\/socks\?server=127\.0\.0\.1&port=\d+$/);
});

test("overview api: refusals - 404 not_found (node, group, WorkSpace, mod), 422 bad_args, 409 taken", async ({ request }) => {
  await refused(await request.get(`${A}/overview/nodes/Proxy-99/menu`), 404, "not_found");
  await refused(await request.get(`${A}/overview/nodes/Proxy-99/names`), 404, "not_found");
  await refused(await request.post(`${A}/overview/nodes/Proxy-99/globe`), 404, "not_found");
  await refused(await request.patch(`${A}/overview/nodes/Proxy-99`, { data: { killswitch: true } }), 404, "not_found");
  await refused(await request.patch(`${A}/groups/nope`, { data: { name: "X" } }), 404, "not_found");
  await refused(await request.get(`${A}/groups/nope/delete_preview`), 404, "not_found");
  await refused(await request.delete(`${A}/groups/nope`), 404, "not_found");
  await refused(await request.post(`${A}/groups/g1/workspace`, { data: { ws_id: "nope", member: true } }), 404, "not_found");
  await refused(await request.post(`${A}/overview/workspaces/nope/proxies`, { data: { sids: ["Proxy-1"], member: true } }), 404, "not_found");
  await refused(await request.post(`${A}/overview/nodes/set`, { data: { sids: ["Proxy-1"], set: { add_group: "nope" } } }), 404, "not_found");
  await refused(await request.post(`${A}/overview/mods/nomod/action`, { data: { ref: "button:x" } }), 404, "not_found");
  await refused(await request.post(`${A}/overview/mods/nomod/start`), 404, "not_found");
  await refused(await request.post(`${A}/overview/nodes/Proxy-2/mod_menu/0`), 404, "not_found");    // no mod item: not a SystemProxy
  // 422
  await refused(await request.put(`${A}/overview/view`, { data: { mode: "group:nope" } }), 422, "bad_args");
  await refused(await request.post(`${A}/overview/tabs`, { data: { open: ["nope"] } }), 422, "bad_args");
  expect(await refused(await request.patch(`${A}/overview/nodes/Proxy-1`, { data: { order: "-1" } }), 422, "bad_args")).toContain("отрицательным");
  expect(await refused(await request.patch(`${A}/overview/nodes/Proxy-1`, { data: { order: "abc" } }), 422, "bad_args")).toContain("корректное число");
  await refused(await request.patch(`${A}/overview/nodes/Proxy-1`, { data: {} }), 422, "bad_args");
  await refused(await request.post(`${A}/overview/nodes/set`, { data: { sids: [], set: { killswitch: true } } }), 422, "bad_args");
  await refused(await request.post(`${A}/overview/nodes/reorder`, { data: { keys: [] } }), 422, "bad_args");
  await refused(await request.post(`${A}/watcher/targets`, { data: { key: "bogus" } }), 422, "bad_args");
  await refused(await request.delete(`${A}/groups/g1?mode=bogus`), 422, "bad_args");
  expect(await refused(await request.post(`${A}/groups`, { data: { name: "   " } }), 422, "bad_args")).toContain("не может быть пустым");
  expect(await refused(await request.post(`${A}/overview/mods/profiles/action`, { data: { ref: "edit:0", card: "p1", text: "999.1.1.1" } }), 422, "bad_args"))
    .toBe("Неверный IP-адрес");
  await refused(await request.post(`${A}/overview/nodes/ws_remove`, { data: { sids: ["Proxy-1"] } }), 422, "bad_args");  // no WorkSpace shown
  // 409
  expect(await refused(await request.post(`${A}/groups`, { data: { name: "работа" } }), 409, "taken")).toBe("Группа «работа» уже существует.");
  await refused(await request.patch(`${A}/groups/g2`, { data: { name: "Работа" } }), 409, "taken");
  // the row of an unchanged object stays: refusals change nothing
  const st = await ok(await request.get(`${A}/overview/state`));
  expect(st.groups.map((g: any) => g.name)).toEqual(["Работа", "Финляндия"]);
});

test("overview api: view and tabs - PUT view, open (last active), order, close active -> groups", async ({ request }) => {
  let v = (await ok(await request.put(`${A}/overview/view`, { data: { filter_ref: "set:s1", by_type: true, running_first: false } }))).view;
  expect(v.filter).toEqual({ ref: "set:s1", by_type: true });
  expect(v.running_first).toBe(false);
  const st = await ok(await request.get(`${A}/overview/state`));
  expect(st.view.filter_target).toMatchObject({ kind: "set" });
  expect(st.rows.filter((r: any) => r.kind === "card").map((r: any) => r.sid)).toEqual(["Proxy-1", "Proxy-4"]);
  const t = await ok(await request.post(`${A}/overview/tabs`, { data: { open: ["g2", "sys:work"] } }));
  expect(t.tabs.map((x: any) => x.id)).toEqual(["g2", "sys:work"]);
  expect(t.view.mode).toBe("group:sys:work");
  expect(t.tabs.find((x: any) => x.id === "sys:work").system).toBe(true);
  const o = await ok(await request.put(`${A}/overview/tabs`, { data: { order: ["sys:work", "g2"] } }));
  expect(o.tabs.map((x: any) => x.id)).toEqual(["sys:work", "g2"]);
  const pick = await ok(await request.get(`${A}/overview/tab_picker`));
  for (const k of ["system", "types", "groups"]) expect(Array.isArray(pick[k])).toBe(true);
  expect(pick.groups.find((r: any) => r.id === "g2")).toMatchObject({ open: true, count: 2 });
  expect(pick.system.find((r: any) => r.id === "sys:work")).toMatchObject({ open: true, count: 1 });
  const c = await ok(await request.delete(`${A}/overview/tabs/sys:work`));
  expect(c.view.mode).toBe("groups");
  expect(c.tabs.map((x: any) => x.id)).toEqual(["g2"]);
  v = (await ok(await request.put(`${A}/overview/view`, { data: { sort_default: true } }))).view;
  expect(v.sort_default).toBe(true);
  expect((await ok(await request.post(`${A}/overview/nodes/reorder`, { data: { keys: ["Proxy-2", "Proxy-1"] } }))).sort_default).toBe(false);
  expect((await ok(await request.get(`${A}/overview/state`))).view.sort_default).toBe(false);
});

test("overview api: nodes - start (reserved list), stop, set refused (pinned SystemProxy), add_group added/already, check_ip", async ({ request }) => {
  const s = await ok(await request.post(`${A}/overview/nodes/start`, { data: { sids: ["Proxy-3", "Proxy-1"] } }));
  expect(s).toMatchObject({ queued: 1, reserved: [] });
  const stop = await ok(await request.post(`${A}/overview/nodes/stop`, { data: { sids: ["Proxy-3", "Proxy-5"] } }));
  expect(stop.stopped).toBe(1);
  const r = await ok(await request.post(`${A}/overview/nodes/set`, { data: { sids: ["Proxy-1", "Proxy-2"], set: { system_proxy: false } } }));
  expect(r.refused).toEqual([{ sid: "Proxy-1", field: "system_proxy", reason: expect.stringContaining("SystemProfile") }]);
  expect(r.changed).toEqual(["Proxy-2"]);
  const g = await ok(await request.post(`${A}/overview/nodes/set`, { data: { sids: ["Proxy-1", "Proxy-6"], set: { add_group: "g1" } } }));
  expect([g.added, g.already]).toEqual([1, 1]);
  const ck = await ok(await request.post(`${A}/overview/nodes/check_ip`, { data: { sids: ["Proxy-1", "Proxy-6"] } }));
  expect(ck).toMatchObject({ checked: 1, skipped: 1 });
  const all = await ok(await request.post(`${A}/overview/nodes/stop`, { data: { all: true } }));
  expect(all.stopped).toBe(4);
  expect((await ok(await request.get(`${A}/overview/state`))).counts.running).toBe(0);
  expect((await ok(await request.post(`${A}/overview/nodes/start`, { data: { all: true } }))).queued).toBe(8);
  // the single-node patch of the same SET
  const p = await ok(await request.patch(`${A}/overview/nodes/Proxy-6`, { data: { name: "  Локальный  ", order: "2,5" } }));
  expect(p.changed).toEqual(["Proxy-6"]);
  const card = (await ok(await request.get(`${A}/overview/state`))).rows.find((x: any) => x.kind === "card" && x.sid === "Proxy-6");
  expect(card.name).toBe("Локальный");
  expect(card.order_text).toContain("2.5");
});

test("overview api: delete_preview (locked, last, ws), ws_remove of the shown WorkSpace, menus of a WorkSpace", async ({ request }) => {
  const p = await ok(await request.post(`${A}/overview/nodes/delete_preview`, { data: { sids: ["Proxy-1", "Proxy-6"] } }));
  expect(p.items.map((x: any) => x.sid)).toEqual(["Proxy-1", "Proxy-6"]);
  expect(p.items[0]).toEqual({ sid: "Proxy-1", name: "NL Amsterdam VLESS", port: 1081 });
  expect(p.locked.map((x: any) => x.sid)).toEqual(["Proxy-1"]);
  expect(p.locked[0].reason).toContain("SystemProfile");
  expect(p.last).toBe(false);
  expect(p.ws).toBeNull();
  const sids = Array.from({ length: 8 }, (_, i) => `Proxy-${i + 1}`);
  expect((await ok(await request.post(`${A}/overview/nodes/delete_preview`, { data: { sids } }))).last).toBe(true);
  // the header shows WorkSpace "Дом" (groups g2: Proxy-3, Proxy-5)
  await ok(await request.put(`${A}/app/workspace`, { data: { id: "ws2" } }));
  const st = await ok(await request.get(`${A}/overview/state`));
  expect(st.scope).toMatchObject({ id: "ws2" });
  expect(st.rows.filter((r: any) => r.kind === "card").map((r: any) => r.sid).sort()).toEqual(["Proxy-3", "Proxy-5"]);
  expect((await ok(await request.post(`${A}/overview/nodes/delete_preview`, { data: { sids: ["Proxy-5"] } }))).ws).toMatchObject({ id: "ws2" });
  const rm = await ok(await request.post(`${A}/overview/nodes/ws_remove`, { data: { sids: ["Proxy-5"] } }));
  expect(rm).toMatchObject({ removed: 1, ws: { id: "ws2" } });
  const st2 = await ok(await request.get(`${A}/overview/state`));
  expect(st2.rows.filter((r: any) => r.kind === "card").map((r: any) => r.sid)).toEqual(["Proxy-3"]);
  expect(st2.counts.total).toBe(1);                                                  // counts of the shown WorkSpace
  expect((await ok(await request.get(`${A}/proxies`))).items).toHaveLength(8);      // still in the app
  const m = await ok(await request.get(`${A}/overview/nodes/Proxy-5/menu`));
  expect(m.workspaces.find((w: any) => w.id === "ws2").member).toBe(false);
  // back into the WorkSpace explicitly (the exclusion drops)
  expect((await ok(await request.post(`${A}/overview/workspaces/ws2/proxies`, { data: { sids: ["Proxy-5"], member: true } }))).changed).toBe(1);
  const ws = await ok(await request.get(`${A}/overview/workspaces`));
  expect(ws.current).toBe("ws2");
  const created = await ok(await request.post(`${A}/overview/workspaces`, { data: { add_sids: ["Proxy-6"], add_group: "g1" } }));
  expect(created.workspace.name).toMatch(/^WorkSpace\d+$/);
  expect((await ok(await request.get(`${A}/overview/nodes/Proxy-6/menu`))).workspaces.find((w: any) => w.id === created.workspace.id).member).toBe(true);
  expect((await ok(await request.post(`${A}/groups/g2/workspace`, { data: { ws_id: created.workspace.id, member: true } }))).changed).toBe(true);
  expect((await ok(await request.post(`${A}/groups/g2/workspace`, { data: { ws_id: created.workspace.id, member: true } }))).changed).toBe(false);
});

test("overview api: groups - list suggest, create with proxies, rename, delete_preview exclusive/shared, delete with_proxies / only", async ({ request }) => {
  const l = await ok(await request.get(`${A}/groups`));
  expect(l.groups).toEqual([{ id: "g1", name: "Работа", count: 2 }, { id: "g2", name: "Финляндия", count: 2 }]);
  expect(l.suggest).toBe("Группа 1");
  const c = await ok(await request.post(`${A}/groups`, { data: { name: "  Общая   группа ", add_sids: ["Proxy-3", "Proxy-6"] } }));
  expect(c).toMatchObject({ group: { name: "Общая группа" }, added: 2 });
  const gid = c.group.id;
  expect((await ok(await request.patch(`${A}/groups/${gid}`, { data: { name: "Общая" } }))).group.name).toBe("Общая");
  const pv = await ok(await request.get(`${A}/groups/g2/delete_preview`));
  expect(pv.members).toBe(2);
  expect(pv.exclusive.map((x: any) => x.sid)).toEqual(["Proxy-5"]);
  expect(pv.shared.map((x: any) => x.sid)).toEqual(["Proxy-3"]);
  const d = await ok(await request.delete(`${A}/groups/g2?mode=with_proxies`));
  expect(d).toMatchObject({ deleted_proxies: ["Proxy-5"], left: ["Proxy-3"] });
  const d2 = await ok(await request.delete(`${A}/groups/${gid}?mode=only`));
  expect(d2.deleted_proxies).toEqual([]);
  const st = await ok(await request.get(`${A}/overview/state`));
  expect(st.counts.total).toBe(7);
  expect(st.groups.map((g: any) => g.id)).toEqual(["g1"]);
  // the Watcher target of a deleted group falls back to "all"
  await ok(await request.post(`${A}/watcher/targets`, { data: { key: "group:g1" } }));
  await ok(await request.delete(`${A}/groups/g1`));
  expect((await ok(await request.get(`${A}/watcher`))).targets).toEqual(["all"]);
});

test("overview api: On-Bridge - errors for a bridge / OpenVPN, migrate plan and run; one truth with the Proxies tab", async ({ request }) => {
  const r = await ok(await request.post(`${A}/overview/nodes/onbridge`, { data: { sids: ["Proxy-2", "Proxy-3", "Proxy-7"], on: true } }));
  expect(r.changed).toEqual(["Proxy-2"]);
  expect(r.errors.map((e: any) => e.sid)).toEqual(["Proxy-3", "Proxy-7"]);
  for (const e of r.errors) expect(Object.keys(e).sort()).toEqual(["name", "reason", "sid"]);
  // the Proxies tab sees the same service chain (bug fixed: the Overview sandbox kept its own flag)
  const n = (await ok(await request.get(`${A}/proxies/Proxy-2`))).node;
  expect(n.onbridge).toBe(true);
  expect(n.onbridge_chain).toMatchObject({ name: "On-Bridge · DE Frankfurt VLESS" });
  expect((await ok(await request.get(`${A}/overview/nodes/Proxy-2/menu`))).onbridge).toMatchObject({ on: true, disabled: false });
  const m7 = await ok(await request.get(`${A}/overview/nodes/Proxy-7/menu`));
  expect(m7.onbridge).toMatchObject({ on: false, disabled: true });
  expect(m7.onbridge.why).toContain("OpenVPN");
  expect((await ok(await request.get(`${A}/overview/nodes/Proxy-3/menu`))).onbridge.disabled).toBe(true);
  const m8 = await ok(await request.get(`${A}/overview/nodes/Proxy-8/menu`));
  expect(m8).toMatchObject({ shows_bridge: true, classic_migrate_n: 1 });
  const plan = await ok(await request.get(`${A}/overview/onbridge/migrate`));
  expect(plan).toMatchObject({ dry_run: true, classic: 1, backup: "" });
  expect(plan.plan.map((p: any) => p.sid)).toEqual(["Proxy-8"]);
  expect(plan.names["Proxy-8"]).toBe("DE On-Bridge");
  const run = await ok(await request.post(`${A}/overview/onbridge/migrate`));
  expect(run).toMatchObject({ dry_run: false, done: ["Proxy-8"], errors: [] });
  expect(run.backup).toBeTruthy();
  expect((await ok(await request.get(`${A}/proxies/Proxy-8`))).node.onbridge).toBe(true);
  expect((await ok(await request.get(`${A}/overview/state`))).classic_onbridge).toBe(0);
  expect((await ok(await request.get(`${A}/overview/onbridge/migrate`))).plan).toEqual([]);
  const off = await ok(await request.post(`${A}/overview/nodes/onbridge`, { data: { sids: ["Proxy-2"], on: false } }));
  expect(off.changed).toEqual(["Proxy-2"]);
  expect((await ok(await request.get(`${A}/proxies/Proxy-2`))).node.onbridge_chain).toBeNull();
});

test("overview api: killswitch and groups are shared with the Proxies tab (one sandbox truth)", async ({ request }) => {
  await ok(await request.patch(`${A}/overview/nodes/Proxy-6`, { data: { killswitch: true } }));
  expect((await ok(await request.get(`${A}/proxies/Proxy-6`))).node.killswitch).toBe(true);
  await ok(await request.patch(`${A}/proxies/Proxy-6`, { data: { killswitch: false } }));
  expect((await ok(await request.get(`${A}/overview/nodes/Proxy-6/menu`))).killswitch).toBe(false);
  // Proxy-1 has the killswitch on in both views of the fixture
  expect((await ok(await request.get(`${A}/overview/nodes/Proxy-1/menu`))).killswitch).toBe(true);
  expect((await ok(await request.get(`${A}/proxies/Proxy-1`))).node.killswitch).toBe(true);
  const g = await ok(await request.post(`${A}/proxies/groups`, { data: { name: "Из прокси", sid: "Proxy-4" } }));
  const gl = await ok(await request.get(`${A}/groups`));
  expect(gl.groups.find((x: any) => x.id === g.group.id)).toMatchObject({ name: "Из прокси", count: 1 });
  const og = await ok(await request.post(`${A}/groups`, { data: { name: "Из обзора" } }));
  expect((await ok(await request.get(`${A}/proxies/groups`))).groups.map((x: any) => x.name)).toContain("Из обзора");
  expect(og.group.id).not.toBe(g.group.id);
  await refused(await request.post(`${A}/proxies/groups`, { data: { name: "из обзора" } }), 409, "taken");
});

test("overview api: Watcher - enabled, group target drops All, Auto-rotation outside / stop_outside", async ({ request }) => {
  let w = await ok(await request.get(`${A}/watcher`));
  for (const k of ["enabled", "targets", "pills", "auto_rotation", "menu"]) expect(w, `WATCHER.${k}`).toHaveProperty(k);
  expect(w.menu.all).toMatchObject({ key: "all", checked: true });
  for (const p of w.pills) expect(["ok", "partial", "down", "none"]).toContain(p.state);
  w = await ok(await request.post(`${A}/watcher`, { data: { enabled: false } }));
  expect(w.enabled).toBe(false);
  // Auto-rotation with the Watcher off: no question about the proxies outside the pool
  let ar = await ok(await request.post(`${A}/watcher/auto_rotation`, { data: { on: true } }));
  expect(ar).toMatchObject({ outside: 0 });
  await ok(await request.post(`${A}/watcher/auto_rotation`, { data: { on: false } }));
  await ok(await request.post(`${A}/watcher`, { data: { enabled: true } }));
  w = await ok(await request.post(`${A}/watcher/targets`, { data: { key: "group:g2" } }));
  expect(w.targets).toEqual(["group:g2"]);
  expect(w.menu.all.checked).toBe(false);
  w = await ok(await request.post(`${A}/watcher/targets`, { data: { key: "group:g2" } }));
  expect(w.targets).toEqual(["all"]);                                              // the last one unticked -> All
  ar = await ok(await request.post(`${A}/watcher/auto_rotation`, { data: { on: true } }));
  expect(ar.auto_rotation.enabled).toBe(true);
  expect(ar.outside).toBe(1);
  expect(ar.pool).toBeGreaterThan(0);
  const so = await ok(await request.post(`${A}/watcher/stop_outside`));
  expect(so.stopping).toBe(1);
  expect((await ok(await request.post(`${A}/watcher/stop_outside`))).stopping).toBe(0);
  // a group target while rotating switches the rotation off
  w = await ok(await request.post(`${A}/watcher/targets`, { data: { key: "group:g1" } }));
  expect(w.auto_rotation.enabled).toBe(false);
  expect(w.targets).toContain("group:g1");
});

test("overview api: globe once at a time, chrome, refresh_geo of the WorkSpace, apps, mod_menu, mod action / start", async ({ request }) => {
  expect((await ok(await request.post(`${A}/overview/nodes/Proxy-2/globe`))).started).toBe(true);
  expect((await ok(await request.post(`${A}/overview/nodes/Proxy-2/globe`))).started).toBe(false);
  const c = (await ok(await request.get(`${A}/overview/state`))).rows.find((r: any) => r.kind === "card" && r.sid === "Proxy-2");
  expect(c.globe_state).toBe("checking");
  expect((await ok(await request.post(`${A}/overview/nodes/Proxy-6/chrome`))).started).toBe(true);
  expect((await ok(await request.post(`${A}/overview/geo/refresh_all`))).count).toBe(8);
  await ok(await request.put(`${A}/app/workspace`, { data: { id: "ws2" } }));
  expect((await ok(await request.post(`${A}/overview/geo/refresh_all`))).count).toBe(2);
  const apps = await ok(await request.get(`${A}/overview/apps`));
  expect(apps.installed).toBe(true);
  expect(apps.apps[0]).toMatchObject({ sys: "app-discord", app: "Discord", n: 2, subs: [{ proto: "VLESS", n: 2 }] });
  expect((await ok(await request.post(`${A}/overview/nodes/Proxy-1/mod_menu/0`))).sent).toBe(true);
  await refused(await request.post(`${A}/overview/nodes/Proxy-1/mod_menu/5`), 404, "not_found");
  const host = await ok(await request.post(`${A}/overview/mods/profiles/action`, { data: { ref: "button:node", card: "p1" } }));
  expect(host.host).toMatchObject({ cmd: "node.show", sid: "Proxy-1" });
  expect((await ok(await request.post(`${A}/overview/mods/profiles/action`, { data: { ref: "edit:0", card: "p1", text: "192.0.2.5" } }))).sent).toBe(true);
  expect((await ok(await request.post(`${A}/overview/mods/profiles/action`, { data: { ref: "bulk:check", keys: ["p1"] } }))).sent).toBe(true);
  await refused(await request.post(`${A}/overview/mods/profiles/action`, { data: { ref: "button:nope", card: "p1" } }), 404, "not_found");
  expect((await ok(await request.post(`${A}/overview/mods/profiles/start`))).started).toBe(true);
  const st = await ok(await request.get(`${A}/overview/state`));
  expect(st.rows.find((r: any) => r.kind === "mod_header").live).toBe(true);
});

test("overview api: SSE - overview.changed after an action, nodes.states after a start", async ({ request, baseURL }) => {
  const a = await sse(baseURL!, (n) => n === "overview.changed",
    async () => { await ok(await request.post(`${A}/groups`, { data: { name: "SSE группа" } })); });
  expect(a.hit, `events: ${a.seen.map((e) => e.name).join(",")}`).toBe(true);
  const ev = a.seen.find((e) => e.name === "overview.changed")!;
  expect(ev.data).toHaveProperty("rev");
  noSecrets("sse", a.seen);
  const b = await sse(baseURL!, (n, d) => n === "nodes.states" && d.states?.some((s: any) => s.sid === "Proxy-5" && s.running),
    async () => { await ok(await request.post(`${A}/nodes/Proxy-5/start`)); });
  expect(b.hit).toBe(true);
  const states = b.seen.filter((e) => e.name === "nodes.states").at(-1)!.data.states;
  expect(Object.keys(states[0]).sort()).toEqual(["country", "flag", "healthy", "ip", "running", "sid", "transitioning"]);
});
