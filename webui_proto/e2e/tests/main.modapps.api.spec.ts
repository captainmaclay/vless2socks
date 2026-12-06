import { expect, test } from "@playwright/test";

/** /api/main/mod/apps/... over the SANDBOX backend (main_ui/mod_apps.py + sandbox/mod_apps.py): shapes, refusals,
 * the same rules as the Tk window of the mod (apps_console.py). */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

const A = "/api/main/mod/apps";

test("api apps: state shape, sandbox runtime, rev", async ({ request }) => {
  const d = await (await request.get(`${A}/state`)).json();
  expect(d).toMatchObject({ mode: "sandbox", mock: true, watcher: true, legacy: false, host_up: true });
  expect(d.instances.map((i: { id: string }) => i.id)).toEqual(["i1", "i2"]);
  const discord = d.instances[0].apps[0];
  expect(discord).toMatchObject({ sys: "discord1", exe: "Discord.exe", can_chain: false, capps_n: 1 });
  expect(discord.subs.map((s: { proto: string }) => s.proto)).toEqual(["chain", "vless", "wireguard"]);
  expect(discord.chain.hops.map((h: { role: string }) => h.role)).toEqual(["bridge1", "выход"]);
  expect(d.instances[0].apps[1].draft_default).toEqual([{ kind: "group", ref: "telegram1.vless" }]);
  expect(d.runtime).toMatchObject({ available: true, mock: true, task: "ok", snapshot: { tun: "running" } });
  expect(d.nodes[0]).toMatchObject({ sid: "Proxy-1", proto: "vless", port: 1081 });
  expect(JSON.stringify(d)).not.toMatch(/key_hash|server_key|url/);
  expect(typeof d.rev).toBe("string");
});

test("api apps: refusals - unknown op / program / instance / bad hop / sub order", async ({ request }) => {
  const post = (b: object) => request.post(`${A}/action`, { data: b });
  expect((await post({ op: "nope" })).status()).toBe(422);
  expect((await post({ op: "app_rename", sys: "nope1", name: "x" })).status()).toBe(404);
  expect((await post({ op: "instance_delete", iid: "nope" })).status()).toBe(404);
  expect((await post({ op: "app_add", iid: "i1", exe: "" })).status()).toBe(422);
  expect((await post({ op: "sub_order", sys: "discord1", order: ["vless"] })).status()).toBe(422);
  expect((await post({ op: "sub_set", sys: "discord1", proto: "chain", proxies: [] })).status()).toBe(422);
  expect((await post({ op: "chain_create", sys: "discord1", hops: [] })).status()).toBe(409);      // has a chain
  expect((await post({ op: "chain_create", sys: "telegram1", hops: [] })).status()).toBe(422);
  // a group may only be hop 1
  const r = await post({ op: "chain_create", sys: "telegram1", hops: [{ kind: "proxy", ref: "Proxy-2" }, { kind: "group", ref: "telegram1.vless" }] });
  expect(r.status()).toBe(409);
  expect((await post({ op: "chain_remove_hop", sys: "telegram1", index: 0 })).status()).toBe(404); // no chain
  expect((await post({ op: "traffic", sys: "nope1" })).status()).toBe(404);
  expect((await post({ op: "task", do: "format" })).status()).toBe(422);
});

test("api apps: chain of an app - create, last hop kept, service chain is never edited", async ({ request }) => {
  const post = (b: object) => request.post(`${A}/action`, { data: b });
  let r = await (await post({ op: "chain_create", sys: "telegram1", hops: [{ kind: "group", ref: "telegram1.vless" }, { kind: "proxy", ref: "Proxy-5" }] })).json();
  expect(r.ok).toBe(true);
  const cid = r.cid;
  expect((await post({ op: "chain_remove_hop", sys: "telegram1", index: 1 })).ok()).toBe(true);
  const last = await post({ op: "chain_remove_hop", sys: "telegram1", index: 0 });
  expect(last.status()).toBe(409);
  expect((await last.json()).detail).toContain("хотя бы одно звено");
  r = await (await post({ op: "chain_use", sys: "steam1", cid: "chain-3" })).json();
  expect(r.cid).not.toBe("chain-3");                                                    // a copy, not the original
  const st = await (await request.get(`${A}/state`)).json();
  expect(st.instances[0].apps[1].chain.id).toBe(cid);
  expect(st.instances[1].apps[0].subs[0].items[0].id).toBe(r.cid);
});

test("api apps: hop candidates, draft view, chooser, hop menu, wizard, set candidates, capps, probe", async ({ request }) => {
  const hc = await (await request.post(`${A}/hop_candidates`, { data: { sys: "telegram1", index: 0, replace: false, hops: [] } })).json();
  expect(hc.rows[0].hop.kind).toBe("group");                                             // groups first for hop 1
  expect(hc.title).toContain("bridge1");
  const hc2 = await (await request.post(`${A}/hop_candidates`, { data: { sys: "telegram1", index: 1, replace: false, hops: [{ kind: "group", ref: "telegram1.vless" }] } })).json();
  const reasons = hc2.rows.map((r: { reason: string }) => !!r.reason);
  expect(reasons.indexOf(true)).toBeGreaterThan(reasons.lastIndexOf(false));             // allowed first
  expect(hc2.rows.some((r: { hop: { kind: string } }) => r.hop.kind === "group")).toBe(false);
  const dv = await (await request.post(`${A}/draft`, { data: { sys: "telegram1", hops: [] } })).json();
  expect(dv).toMatchObject({ draft: true, hops: [], can_left: { ok: true } });
  const ch = await (await request.get(`${A}/chooser?sys=discord1`)).json();
  expect(ch.current).toBe("chain-1");
  expect(ch.items.find((i: { id: string }) => i.id === "chain-3").service).toBe(true);
  const hm = await (await request.get(`${A}/hop_menu?sys=discord1&index=1`)).json();
  expect(hm).toMatchObject({ count: 2, reserve_ok: true, fast_ok: true, new_types: ["wireguard"] });
  expect((await request.get(`${A}/hop_menu?sys=telegram1&index=0`)).status()).toBe(404);
  const w = await (await request.get(`${A}/wizard?step=2&sys=steam1`)).json();
  expect(w.types).toEqual(["wireguard", "amneziawg"]);
  const sc = await (await request.post(`${A}/set_candidates`, { data: { types: ["wireguard", "amneziawg"], reserve: true } })).json();
  expect(sc.rows.find((r: { sid: string }) => r.sid === "Proxy-4").reason).not.toBe("");
  expect(sc.rows.find((r: { sid: string }) => r.sid === "Proxy-5").reason).toBe("");
  const cp = await (await request.get(`${A}/capps?cid=chain-1`)).json();
  expect(cp.rows.map((r: { sys: string }) => r.sys)).toEqual(["discord1"]);
  expect((await request.get(`${A}/capps?cid=nope`)).status()).toBe(404);
  // Service On-Bridge chain (chain-3) also accepts attaching and detaching apps via capps_attach / capps_detach
  const svcAdd = await (await request.post(`${A}/action`, { data: { op: "capps_attach", cid: "chain-3", exe: "WorkApp.exe" } })).json();
  expect(svcAdd.ok).toBe(true);
  const cpSvc = await (await request.get(`${A}/capps?cid=chain-3`)).json();
  expect(cpSvc.rows.map((r: { sys: string }) => r.sys)).toContain(svcAdd.sys);
  const svcDel = await (await request.post(`${A}/action`, { data: { op: "capps_detach", cid: "chain-3", sys: svcAdd.sys } })).json();
  expect(svcDel.ok).toBe(true);
  expect((await (await request.get(`${A}/capps?cid=chain-3`)).json()).rows.map((r: { sys: string }) => r.sys)).not.toContain(svcAdd.sys);
  expect((await (await request.post(`${A}/probe`, { data: { kind: "proxy", sid: "Proxy-1" } })).json()).ok).toBe(true);
  expect((await (await request.post(`${A}/probe`, { data: { kind: "proxy", sid: "Proxy-3" } })).json()).ok).toBe(false);
  expect((await (await request.post(`${A}/probe`, { data: { kind: "hop", sys: "discord1", index: -1 } })).json()).ok).toBe(true);
  expect((await request.post(`${A}/probe`, { data: { kind: "x" } })).status()).toBe(422);
});

test("api apps: reserve asks first; favorites wizard validation; log; sandbox switch", async ({ request }) => {
  const post = (b: object) => request.post(`${A}/action`, { data: b });
  const ask = await (await post({ op: "chain_reserve", sys: "discord1", index: 1, on: true })).json();
  expect(ask).toMatchObject({ ok: false, title: "Резерв цепочки" });
  expect(ask.confirm).toContain("US WireGuard :1084");
  expect((await (await post({ op: "chain_reserve", sys: "discord1", index: 1, on: true, confirmed: true })).json()).ok).toBe(true);
  expect((await post({ op: "fav_chain", sys: "steam1", first: {}, second: {} })).status()).toBe(409);
  const ok = await (await post({ op: "fav_chain", sys: "steam1", first: { id: "set-1" }, second: { new: { name: "X", proxies: ["Proxy-5"], types: ["amneziawg"] } } })).json();
  expect(ok.ok).toBe(true);
  const log = await (await request.get(`${A}/log`)).json();
  expect(log.lines.map((l: { text: string }) => l.text).join("\n")).toContain("создана из избранного");
  expect((await request.post(`${A}/_sandbox`, { data: { task: "outdated" } })).ok()).toBe(true);
  expect((await (await request.get(`${A}/state`)).json()).runtime.task).toBe("outdated");
});
