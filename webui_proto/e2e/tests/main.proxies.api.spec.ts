import { expect, test, type APIRequestContext, type APIResponse } from "@playwright/test";

/** API contract of the Proxies tab (docs/main/api_proxies.md) over the SANDBOX backend: ROW / NODE shapes, refusal
 * statuses and codes (404 / 409 / 413 / 422 + body.detail.code), secrets only in the two danger replies (no-store),
 * tokens of the batch / subscription single-use, On-Bridge pool rules. Serial: every test resets the one sandbox. */
test.describe.configure({ mode: "serial" });

const A = "/api/main";
const SECRETS = ["5a1d0b7e-0000-4000-8000-0000000000", "SANDBOXprivateKEY", "SANDBOXpeerPUBLIC", "sandbox-pass-07",
  "vless://", "wireguard://", "amneziawg://", "socks5://", "openvpn://"];
const PRIV = Buffer.from(Array.from({ length: 32 }, (_, i) => i)).toString("base64");
const PUB = Buffer.from(Array.from({ length: 32 }, (_, i) => i + 1)).toString("base64");
const WG = (host: string) =>
  `[Interface]\nPrivateKey = ${PRIV}\nAddress = 10.8.0.2/32\nDNS = 1.1.1.1\n\n[Peer]\nPublicKey = ${PUB}\nEndpoint = ${host}:51820\nAllowedIPs = 0.0.0.0/0\n`;

test.beforeEach(async ({ request }) => {
  expect((await request.post(`${A}/sandbox/reset`)).ok()).toBe(true);
});

async function refused(r: APIResponse, status: number, code?: string): Promise<string> {
  expect(r.status(), await r.text()).toBe(status);
  const b = await r.json();
  const d = typeof b.detail === "object" && b.detail !== null ? b.detail : { detail: b.detail };
  if (code) expect(d.code).toBe(code);
  expect(typeof d.detail).toBe("string");
  return d.detail as string;
}

async function ok(r: APIResponse) {
  expect(r.ok(), `${r.url()} -> ${r.status()} ${await r.text()}`).toBe(true);
  return r.json();
}

/** The peer PublicKey is not a secret: the editor form shows it (only private key / PSK / passwords are masked). */
const noSecrets = (where: string, body: unknown, allowPublic = false) => {
  const s = JSON.stringify(body);
  for (const x of SECRETS) if (!(allowPublic && x === "SANDBOXpeerPUBLIC")) expect(s, `${where} carries ${x}`).not.toContain(x);
};

const node = async (request: APIRequestContext, sid: string) => (await ok(await request.get(`${A}/proxies/${sid}`))).node;

test("proxies api: list ROW and NODE shapes, meta, mock; no secrets in any read", async ({ request }) => {
  const l = await ok(await request.get(`${A}/proxies`));
  expect(l.mock).toBe(true);
  expect(l.items).toHaveLength(8);
  expect(l.classic_onbridge).toBe(1);
  expect(l.workspace).toBeNull();
  const ROW = ["sid", "name", "order", "port", "flag", "country", "proto", "has_url", "state", "running", "healthy", "unhealthy",
    "upstream_reason", "transitioning", "system_proxy", "work_proxy", "telegram_proxy", "bridge", "onbridge", "reserved",
    "groups", "killswitch", "tun_bypass", "hold", "hold_until", "hold_text",
    "awg_engine", "awg_active_engine", "awg_probe"];   // Watcher stop-list / back-off pause + AmneziaWG engine/probe diagnostics
  for (const r of l.items) expect(Object.keys(r).sort()).toEqual([...ROW].sort());
  expect(l.items.map((r: { proto: string }) => r.proto)).toEqual(["vless", "vless", "vless", "wireguard", "amneziawg", "socks5", "openvpn", "vless"]);
  for (const r of l.items) expect(["stopped", "starting", "running", "stopping", "error", "reserved"]).toContain(r.state);
  const n = await node(request, "Proxy-4");
  for (const k of [...ROW, "host", "listen", "http_port", "order_text", "geo_text", "verified", "upstream_summary", "on_bridge_classic",
    "onbridge_chain", "onbridge_refusal", "chain_bridge", "reserve_reason", "route_lock", "tag_label", "subscription", "ip", "globe", "ks_check", "log_seq"])
    expect(n, `NODE.${k}`).toHaveProperty(k);
  expect(n).toMatchObject({ port: 1084, http_port: 11084, host: "127.0.0.1", listen: "127.0.0.1:1084", state: "running" });
  expect(Object.keys(n.ip).sort()).toEqual(["at", "confirmed", "country", "flag", "ip", "stable_days", "summary"]);
  const meta = await ok(await request.get(`${A}/proxies/meta`));
  expect(meta.start_port).toBe(1080);
  expect(meta.schemes).toEqual(expect.arrayContaining(["vless", "socks5", "wireguard", "amneziawg", "openvpn"]));
  expect(meta.unsupported).toEqual(expect.arrayContaining(["vmess", "trojan"]));
  const reads = ["/proxies", "/proxies/groups", "/proxies/onbridge_migrate", "/subscriptions", "/openvpn/status"];
  for (let i = 1; i <= 8; i++) reads.push(`/proxies/Proxy-${i}`, `/proxies/Proxy-${i}/upstream`, `/proxies/Proxy-${i}/log`, `/proxies/Proxy-${i}/ip_history`);
  for (const p of reads) noSecrets(p, await ok(await request.get(`${A}${p}`)), p.endsWith("/upstream"));
  noSecrets("delete_check", await ok(await request.post(`${A}/proxies/delete_check`, { data: { sids: ["Proxy-1", "Proxy-6"] } })));
});

test("proxies api: secret and export_conf are the only replies with keys, both no-store", async ({ request }) => {
  const s = await request.get(`${A}/proxies/Proxy-6/secret`);
  expect(s.ok()).toBe(true);
  expect(s.headers()["cache-control"]).toBe("no-store");
  const sj = await s.json();
  expect(sj).toMatchObject({ sid: "Proxy-6", proto: "socks5" });
  expect(sj.url).toContain("sandbox-pass-07");
  const form = (await ok(await request.get(`${A}/proxies/Proxy-4/upstream`))).form;
  expect(form.proto).toBe("wireguard");
  expect(form.fields.has_private_key).toBe(true);
  const e = await request.post(`${A}/proxies/Proxy-4/export_conf`, { data: { fields: { ...form.fields, private_key: null }, kind: "wireguard" } });
  expect(e.ok(), await e.text()).toBe(true);
  expect(e.headers()["cache-control"]).toBe("no-store");
  const text = (await e.json()).text as string;
  expect(text).toContain("[Interface]");
  expect(text).toContain("SANDBOXprivateKEY");                     // the masked key (null) = the saved one
  await refused(await request.get(`${A}/proxies/Proxy-99/secret`), 404, "not_found");
  // an empty node has no link: secret url empty
  const add = (await ok(await request.post(`${A}/proxies`, { data: {} }))).node;
  expect((await ok(await request.get(`${A}/proxies/${add.sid}/secret`))).url).toBe("");
});

test("proxies api: 404 not_found for an unknown node on every node endpoint", async ({ request }) => {
  const X = `${A}/proxies/Proxy-99`;
  await refused(await request.get(X), 404, "not_found");
  await refused(await request.patch(X, { data: { name: "x" } }), 404, "not_found");
  await refused(await request.post(`${X}/toggle`), 404, "not_found");
  await refused(await request.post(`${X}/apply`, { data: {} }), 404, "not_found");
  await refused(await request.get(`${X}/upstream`), 404, "not_found");
  await refused(await request.post(`${X}/free_port`), 404, "not_found");
  await refused(await request.post(`${X}/verify_killswitch`), 404, "not_found");
  await refused(await request.post(`${X}/check_geo`, { data: {} }), 404, "not_found");
  await refused(await request.post(`${X}/globe`), 404, "not_found");
  await refused(await request.get(`${X}/ip_history`), 404, "not_found");
  await refused(await request.get(`${X}/log`), 404, "not_found");
  await refused(await request.get(`${X}/onbridge`), 404, "not_found");
  await refused(await request.post(`${X}/onbridge`, { data: { on: true } }), 404, "not_found");
  await refused(await request.post(`${A}/proxies/delete_check`, { data: { sids: ["Proxy-99"] } }), 404, "not_found");
  // On-Bridge dialog actions of a node without the service chain
  await refused(await request.put(`${A}/proxies/Proxy-2/onbridge/pool`, { data: { pref: "", exclude: [] } }), 404, "not_found");
});

test("proxies api: PATCH edge values - port range / HTTP collision / taken, host, order, locked node, unknown groups dropped", async ({ request }) => {
  const P = `${A}/proxies/Proxy-6`;
  for (const port of [0, 55536, 70000, "abc"]) await refused(await request.patch(P, { data: { port } }), 422, "bad_args");
  await refused(await request.patch(P, { data: { host: "bad host" } }), 422, "bad_args");
  expect(await refused(await request.patch(P, { data: { port: 1081 } }), 409, "port_taken")).toContain("NL Amsterdam VLESS");
  expect(await refused(await request.patch(P, { data: { port: 11082 } }), 409, "port_taken")).toContain("(:1082)");   // = HTTP port of Proxy-2
  await refused(await request.patch(P, { data: { order: "-0.5" } }), 422, "bad_args");
  await refused(await request.patch(P, { data: { order: "x" } }), 422, "bad_args");
  // the edges that pass
  let n = (await ok(await request.patch(P, { data: { port: 55535 } }))).node;
  expect([n.port, n.http_port]).toEqual([55535, 65535]);
  n = (await ok(await request.patch(P, { data: { port: 1, host: "  " } }))).node;
  expect([n.listen, n.host]).toEqual(["127.0.0.1:1", "127.0.0.1"]);
  n = (await ok(await request.patch(P, { data: { order: "0" } }))).node;
  expect(n.order).toBe(0);
  n = (await ok(await request.patch(P, { data: { order: "2,25" } }))).node;
  expect(n.order).toBe(2.25);
  n = (await ok(await request.patch(P, { data: { name: "   " } }))).node;
  expect(n.name).toBe("Proxy-6");                                     // empty name -> the service name
  n = (await ok(await request.patch(P, { data: { groups: ["g1", "nope", "g2"] } }))).node;
  expect(n.groups).toEqual(["g1", "g2"]);
  // the protected node: listen and System_Proxy off refused, the same values pass
  expect(await refused(await request.patch(`${A}/proxies/Proxy-1`, { data: { port: 1999 } }), 409, "locked")).toContain("защищённого узла");
  await refused(await request.patch(`${A}/proxies/Proxy-1`, { data: { system_proxy: false } }), 409, "locked");
  expect((await ok(await request.patch(`${A}/proxies/Proxy-1`, { data: { port: 1081, system_proxy: true } }))).node.port).toBe(1081);
  expect((await node(request, "Proxy-1")).system_proxy).toBe(true);
});

test("proxies api: toggle / apply refusals and actions; new node gets a free port and the next order", async ({ request }) => {
  const a = (await ok(await request.post(`${A}/proxies`, { data: { name: "  Мой  " } }))).node;
  expect(a).toMatchObject({ sid: "Proxy-9", name: "Мой", order: 9, has_url: false, proto: "" });
  expect([1081, 1082, 1083, 1084, 1085, 1086, 1087, 1088]).not.toContain(a.port);
  expect(await refused(await request.post(`${A}/proxies/${a.sid}/toggle`), 409, "no_url")).toBe("Введите ссылку VLESS");
  await refused(await request.post(`${A}/proxies/${a.sid}/apply`, { data: {} }), 409, "no_url");
  expect(await refused(await request.post(`${A}/proxies/${a.sid}/apply`, { data: { url: "vmess://abc" } }), 422, "bad_args")).toContain("не поддерживается");
  expect(await refused(await request.post(`${A}/proxies/${a.sid}/apply`, { data: { url: "ss://abc@a:1" } }), 422, "bad_args")).toContain("не поддерживается");
  // a WireGuard .conf pasted into the VLESS field -> the node's own link, started
  const r = await ok(await request.post(`${A}/proxies/${a.sid}/apply`, { data: { url: WG("198.51.100.60") } }));
  expect(r.action).toBe("start");
  expect(r.node).toMatchObject({ proto: "wireguard", running: true, has_url: true });
  noSecrets("apply", r);
  expect((await ok(await request.post(`${A}/proxies/${a.sid}/apply`, { data: {} }))).action).toBe("restart");
  expect((await ok(await request.post(`${A}/proxies/${a.sid}/toggle`))).action).toBe("stop");
  expect((await node(request, a.sid)).running).toBe(false);
  // the protected node: a new link asks (pinned), confirm_pinned saves it
  const url = "vless://11111111-2222-4333-8444-555555555555@192.0.2.9:443?type=tcp&security=tls#N";
  expect(await refused(await request.post(`${A}/proxies/Proxy-1/apply`, { data: { url } }), 409, "pinned")).toContain("Новая ссылка меняет выходной IP");
  expect((await ok(await request.post(`${A}/proxies/Proxy-1/apply`, { data: { url, confirm_pinned: true } }))).action).toBe("restart");
  expect((await node(request, "Proxy-1")).upstream_summary).toContain("192.0.2.9:443");
});

test("proxies api: checks - Killswitch verify (stopped 409, running -> ok), globe busy 409, check_geo of a stopped node, free_port", async ({ request }) => {
  expect(await refused(await request.post(`${A}/proxies/Proxy-6/verify_killswitch`), 409, "stopped")).toContain("Запустите прокси");
  const v = await ok(await request.post(`${A}/proxies/Proxy-2/verify_killswitch`));
  expect(v.started).toBe(true);
  expect(v.node.ks_check.state).toBe("running");
  await expect.poll(async () => (await node(request, "Proxy-2")).ks_check?.state, { timeout: 5000 }).toBe("ok");
  expect((await node(request, "Proxy-2")).ks_check.text).toContain("Утечек нет");
  expect((await ok(await request.post(`${A}/proxies/Proxy-2/globe`))).node.globe).toBe("checking");
  await refused(await request.post(`${A}/proxies/Proxy-2/globe`), 409, "busy");
  await expect.poll(async () => (await node(request, "Proxy-2")).globe, { timeout: 5000 }).toBe("idle");
  expect((await node(request, "Proxy-2")).ip.confirmed).toBe(true);
  // a stopped node: the globe fails (~2 s), then idle again
  await ok(await request.post(`${A}/proxies/Proxy-6/globe`));
  await expect.poll(async () => (await node(request, "Proxy-6")).globe, { timeout: 5000 }).toBe("fail");
  const g = await ok(await request.post(`${A}/proxies/Proxy-6/check_geo`, { data: { with_bridge: true } }));
  expect(g.started).toBe(false);
  expect(g.node.ip.confirmed).toBe(false);
  // free_port stops a running node, the message says what happened
  const f = await ok(await request.post(`${A}/proxies/Proxy-4/free_port`));
  expect(f.ok_kill).toBe(true);
  expect(f.message).toContain("1084");
  expect(f.message).toContain("11084");
  expect(f.node.running).toBe(false);
});

test("proxies api: log after=seq gives only new lines, watch ok, ip_history running / stopped", async ({ request }) => {
  const l = await ok(await request.get(`${A}/proxies/Proxy-2/log`));
  expect(l.seq).toBeGreaterThan(0);
  expect(l.lines.length).toBe(l.seq);
  expect((await ok(await request.get(`${A}/proxies/Proxy-2/log?after=${l.seq}`))).lines).toEqual([]);
  await ok(await request.patch(`${A}/proxies/Proxy-2`, { data: { killswitch: true } }));
  const l2 = await ok(await request.get(`${A}/proxies/Proxy-2/log?after=${l.seq}`));
  expect(l2.seq).toBe(l.seq + 1);
  expect(l2.lines).toHaveLength(1);
  expect(l2.lines[0]).toContain("Killswitch АКТИВИРОВАН");
  expect((await ok(await request.get(`${A}/proxies/Proxy-2/log?after=0`))).lines.length).toBe(l2.seq);
  expect((await ok(await request.post(`${A}/proxies/Proxy-2/watch`))).ok).toBe(true);
  const h = await ok(await request.get(`${A}/proxies/Proxy-2/ip_history`));
  expect(h.days).toBe(60);
  expect(h.head).toContain("203.0.113.12");
  expect(h.rows.map((r: { result: string }) => r.result)).toEqual(["✓", "✗", "✓"]);
  for (const r of h.rows) expect(Object.keys(r).sort()).toEqual(["from", "info", "ip", "kind", "n", "result", "to"]);
  const h6 = await ok(await request.get(`${A}/proxies/Proxy-6/ip_history`));
  expect(h6).toMatchObject({ head: "IP ещё не подтверждён", rows: [] });
});

test("proxies api: groups - create with a node, taken (any case), empty, spaces collapsed", async ({ request }) => {
  const g = await ok(await request.post(`${A}/proxies/groups`, { data: { name: "  Новая    группа ", sid: "Proxy-6" } }));
  expect(g.group.name).toBe("Новая группа");
  expect(g.node.groups).toEqual([g.group.id]);
  expect(await refused(await request.post(`${A}/proxies/groups`, { data: { name: "НОВАЯ ГРУППА" } }), 409, "taken")).toContain("уже существует");
  await refused(await request.post(`${A}/proxies/groups`, { data: { name: "\t " } }), 422, "bad_args");
  await refused(await request.post(`${A}/proxies/groups`, { data: { name: "X", sid: "Proxy-99" } }), 404, "not_found");
  expect((await ok(await request.get(`${A}/proxies/groups`))).groups.map((x: { name: string }) => x.name))
    .toEqual(["Работа", "Финляндия", "Новая группа", "X"]);                // the group of a refused node stays created
});

test("proxies api: upstream editors - SOCKS5 port / bad link, WireGuard required keys, parse_conf detects AmneziaWG, OpenVPN 413 / bad profile", async ({ request }) => {
  const S = `${A}/proxies/Proxy-6/upstream`;
  expect(await refused(await request.put(S, { data: { proto: "socks5", fields: { address: "198.51.100.77", port: 0 } } }), 422, "bad_args")).toContain("1-65535");
  await refused(await request.put(S, { data: { proto: "socks5", link: "socks5://broken" } }), 422, "bad_args");
  const r = await ok(await request.put(S, { data: { proto: "socks5", fields: { name: "S", address: "198.51.100.78", port: 1090, username: "demo", password: null } } }));
  expect(r.needs_restart).toBe(false);
  expect(r.node.upstream_summary).toContain("198.51.100.78:1090");
  expect((await ok(await request.get(`${A}/proxies/Proxy-6/secret`))).url).toContain("sandbox-pass-07");   // null = kept
  // a node with no saved key: PrivateKey required; the AmneziaWG node keeps its saved key for a masked (null) one
  const fresh = (await ok(await request.post(`${A}/proxies`, { data: {} }))).node.sid;
  const W = `${A}/proxies/${fresh}/upstream`;
  expect(await refused(await request.put(W, { data: { proto: "wireguard", fields: { public_key: PUB, address: "198.51.100.4", port: 51820 } } }), 422, "bad_args"))
    .toContain("PrivateKey");
  const kept = await ok(await request.put(`${A}/proxies/Proxy-5/upstream`, { data: { proto: "amneziawg",
    fields: { private_key: null, public_key: PUB, address: "198.51.100.5", port: 51821, awg_text: ["Jc = 4", "Jmin = 40", "Jmax = 70"].join("\n") } } }));
  expect(kept.node.upstream_summary).toContain("198.51.100.5:51821");
  expect((await ok(await request.get(`${A}/proxies/Proxy-5/secret`))).url).toContain("amneziawg://");
  const awg = WG("198.51.100.61").replace("DNS = 1.1.1.1\n", "DNS = 1.1.1.1\nJc = 4\nJmin = 40\nJmax = 70\nS1 = 20\nH1 = 1\n");
  const p = await ok(await request.post(`${A}/proxies/parse_conf`, { data: { text: awg, kind: "wireguard" } }));
  expect(p).toMatchObject({ kind: "amneziawg", switched_to_awg: true });
  expect(p.fields.private_key).toBe(PRIV);                              // the user's own input back to the form
  await refused(await request.post(`${A}/proxies/parse_conf`, { data: { text: "garbage", kind: "wireguard" } }), 422, "bad_args");
  const big = "x".repeat(200_001);
  expect((await request.put(`${A}/proxies/Proxy-7/openvpn`, { data: { ovpn_text: big } })).status()).toBe(413);
  expect(await refused(await request.put(`${A}/proxies/Proxy-7/openvpn`, { data: { ovpn_text: "client\ndev tun\n" } }), 422, "bad_args")).toContain("remote");
  const os = await ok(await request.get(`${A}/openvpn/status`));
  expect(os).toMatchObject({ installed: false, install: { state: "" } });
  await refused(await request.post(`${A}/openvpn/install`), 409, "sandbox");
});

test("proxies api: .conf batch - empty 422, token single use / unknown 404, nothing ticked 422, names unique", async ({ request }) => {
  expect((await request.post(`${A}/conf_batch/read`, { data: { text: "  " } })).status()).toBe(422);
  expect((await request.post(`${A}/conf_batch/read`, { data: { files: [{ name: "a.conf", b64: "!!!not base64" }] } })).status()).toBe(422);
  const d = await ok(await request.post(`${A}/conf_batch/read`, { data: { text: WG("198.51.100.70") + "\n" + WG("198.51.100.71") } }));
  expect(d.rows).toHaveLength(2);
  noSecrets("conf_batch.read", d);
  for (const r of d.rows) expect(r).toMatchObject({ checked: true, error: "" });
  await refused(await request.post(`${A}/conf_batch/add`, { data: { token: "nope", items: [{ i: 0 }] } }), 404, "not_found");
  await refused(await request.post(`${A}/conf_batch/add`, { data: { token: d.token, items: [] } }), 422, "bad_args");
  await refused(await request.post(`${A}/conf_batch/add`, { data: { token: d.token, items: [{ i: 7 }] } }), 422, "bad_args");
  const c = await ok(await request.post(`${A}/conf_batch/add`, { data: { token: d.token, items: [{ i: 0, name: "SOCKS local" }, { i: 1, name: "SOCKS local" }] } }));
  expect(c.created).toHaveLength(2);
  const names = c.created.map((x: { name: string }) => x.name);
  expect(new Set(names).size).toBe(2);
  expect(names).not.toContain("SOCKS local");                          // taken by Proxy-6 -> made unique
  await refused(await request.post(`${A}/conf_batch/add`, { data: { token: d.token, items: [{ i: 0 }] } }), 404, "not_found");
  expect((await ok(await request.get(`${A}/proxies`))).items).toHaveLength(10);
});

test("proxies api: subscriptions - URL errors 409 by code, empty -> sub_no_links, group errors, add, list without the token", async ({ request }) => {
  const P = `${A}/subscriptions/preview`;
  await refused(await request.post(P, { data: { url: "ftp://example.org/sub" } }), 409, "sub_bad_url");
  await refused(await request.post(P, { data: { url: "https://example.org/fail" } }), 409, "sub_network");
  await refused(await request.post(P, { data: { url: "https://example.org/format" } }), 409, "sub_bad_format");
  expect((await request.post(P, { data: {} })).status()).toBe(422);
  const e = await ok(await request.post(P, { data: { url: "https://example.org/empty" } }));
  expect(e).toMatchObject({ count: 0, unsupported: 2 });
  await refused(await request.post(`${A}/subscriptions`, { data: { token: e.token } }), 409, "sub_no_links");
  const pv = await ok(await request.post(P, { data: { url: "https://sub.example.org/s/SECRETTOKEN123?x=1" } }));
  expect(pv).toMatchObject({ count: 3, unsupported: 1, invalid: 1, duplicates: 0, url_host: "https://sub.example.org" });
  noSecrets("preview", pv);
  expect(JSON.stringify(pv)).not.toContain("SECRETTOKEN123");
  await refused(await request.post(`${A}/subscriptions`, { data: { token: pv.token, group_id: "nope" } }), 404, "not_found");
  const add = await ok(await request.post(`${A}/subscriptions`, { data: { token: pv.token, new_group: "Подписка", start_after: true } }));
  expect(add.created).toHaveLength(3);
  expect(add.group_name).toBe("Подписка");
  for (const sid of add.created) expect((await node(request, sid))).toMatchObject({ running: true, groups: [add.group_id], subscription: add.subscription });
  await refused(await request.post(`${A}/subscriptions`, { data: { token: pv.token } }), 404, "not_found");    // one use
  // the same subscription again: all duplicates now
  const again = await ok(await request.post(P, { data: { url: "https://sub.example.org/s/SECRETTOKEN123?x=1" } }));
  expect([again.count, again.duplicates]).toEqual([0, 3]);
  const list = await ok(await request.get(`${A}/subscriptions`));
  expect(list.subscriptions).toHaveLength(1);
  expect(list.subscriptions[0]).toMatchObject({ url_host: "https://sub.example.org", type: "vless", group: add.group_id, last_added: 3 });
  expect(JSON.stringify(list)).not.toContain("SECRETTOKEN123");
  // pasted text instead of a URL
  const t = await ok(await request.post(P, { data: { text: "vless://22222222-2222-4333-8444-555555555555@192.0.2.33:443?type=tcp&security=tls#T\nvmess://abc" } }));
  expect(t).toMatchObject({ count: 1, unsupported: 1, route: "text" });
});

test("proxies api: On-Bridge - bridge 422, OpenVPN 409 refused, pool rules, source sets, drop the last 409, migrate run", async ({ request }) => {
  await refused(await request.post(`${A}/proxies/Proxy-3/onbridge`, { data: { on: true } }), 422, "bad_args");
  expect(await refused(await request.post(`${A}/proxies/Proxy-7/onbridge`, { data: { on: true } }), 409, "refused")).toContain("OpenVPN");
  const on = await ok(await request.post(`${A}/proxies/Proxy-2/onbridge`, { data: { on: true } }));
  expect(on.node.onbridge_chain).toMatchObject({ name: "On-Bridge · DE Frankfurt VLESS" });
  const v = await ok(await request.get(`${A}/proxies/Proxy-2/onbridge`));
  for (const k of ["chain", "source", "sets", "bridges", "pref", "now", "now_text", "node"]) expect(v, `view.${k}`).toHaveProperty(k);
  const sids = v.bridges.map((b: { sid: string }) => b.sid);
  expect(sids.length).toBeGreaterThan(0);
  expect(await refused(await request.put(`${A}/proxies/Proxy-2/onbridge/pool`, { data: { pref: "", exclude: sids } }), 422, "bad_args")).toContain("хотя бы один");
  if (sids.length > 1)
    await refused(await request.put(`${A}/proxies/Proxy-2/onbridge/pool`, { data: { pref: sids[0], exclude: [sids[0]] } }), 422, "bad_args");
  await refused(await request.put(`${A}/proxies/Proxy-2/onbridge/pool`, { data: { pref: "Proxy-99", exclude: [] } }), 422, "bad_args");
  expect((await ok(await request.put(`${A}/proxies/Proxy-2/onbridge/pool`, { data: { pref: sids[0], exclude: [] } }))).pref).toBe(sids[0]);
  await refused(await request.post(`${A}/proxies/Proxy-2/onbridge/source`, { data: { source: "sets", set_ids: [] } }), 409, "refused");
  const ss = await ok(await request.post(`${A}/proxies/Proxy-2/onbridge/source`, { data: { source: "sets", set_ids: ["set1", "nope"] } }));
  expect(ss.source).toBe("sets");
  // leave one bridge in the pool: dropping it is refused
  const v2 = await ok(await request.post(`${A}/proxies/Proxy-2/onbridge/source`, { data: { source: "group" } }));
  const all = v2.bridges.map((b: { sid: string }) => b.sid);
  const v3 = await ok(await request.put(`${A}/proxies/Proxy-2/onbridge/pool`, { data: { pref: "", exclude: all.slice(1) } }));
  expect(v3.bridges.filter((b: { in_pool: boolean }) => b.in_pool)).toHaveLength(1);
  expect(await refused(await request.post(`${A}/proxies/Proxy-2/onbridge/drop`), 409, "refused")).toContain("последний мост");
  const off = await ok(await request.post(`${A}/proxies/Proxy-2/onbridge`, { data: { on: false } }));
  expect(off.node.onbridge_chain).toBeNull();
  const plan = await ok(await request.get(`${A}/proxies/onbridge_migrate`));
  expect(plan.plan.map((p: { sid: string; action: string }) => [p.sid, p.action])).toEqual([["Proxy-8", "chain"]]);
  const run = await ok(await request.post(`${A}/proxies/onbridge_migrate`));
  expect(run).toMatchObject({ done: ["Proxy-8"], errors: [] });
  expect(run.backup).toBeTruthy();
  expect((await ok(await request.get(`${A}/proxies`))).classic_onbridge).toBe(0);
});

test("proxies api: strict delete - preview locked / last, delete of the free one, ws_remove of the shown WorkSpace", async ({ request }) => {
  const c = await ok(await request.post(`${A}/proxies/delete_check`, { data: { sids: ["Proxy-1", "Proxy-6"] } }));
  expect(c.locked.map((x: { sid: string }) => x.sid)).toEqual(["Proxy-1"]);
  expect(c).toMatchObject({ last: false, workspace: null });
  expect(c.names).toEqual([{ sid: "Proxy-1", name: "NL Amsterdam VLESS", port: 1081 }, { sid: "Proxy-6", name: "SOCKS local", port: 1086 }]);
  const all = Array.from({ length: 8 }, (_, i) => `Proxy-${i + 1}`);
  expect((await ok(await request.post(`${A}/proxies/delete_check`, { data: { sids: all } }))).last).toBe(true);
  // the UI sends only the free ones of the preview (the shared sandbox nodes.delete does not refuse a protected node,
  // unlike the live NODE_DELETE - reported; so not asserted here)
  const d = await ok(await request.post(`${A}/nodes/delete`, { data: { sids: ["Proxy-6", "Proxy-99"] } }));
  expect(d.deleted).toEqual(["Proxy-6"]);
  expect(d.refused.map((x: { sid: string }) => x.sid)).toEqual(["Proxy-99"]);
  await refused(await request.get(`${A}/proxies/Proxy-6`), 404, "not_found");
  await refused(await request.post(`${A}/proxies/ws_remove`, { data: { sids: ["Proxy-2"] } }), 422, "bad_args");      // no WorkSpace shown
  await ok(await request.put(`${A}/app/workspace`, { data: { id: "ws1" } }));
  expect((await ok(await request.get(`${A}/proxies`))).workspace).toEqual({ id: "ws1", name: "Работа" });
  const w = await ok(await request.post(`${A}/proxies/ws_remove`, { data: { sids: ["Proxy-2", "Proxy-4"] } }));
  expect(w).toMatchObject({ removed: 1, workspace: { id: "ws1" } });                                       // Proxy-4 was not in it
  expect((await node(request, "Proxy-2")).sid).toBe("Proxy-2");                                           // stays in the app
});
