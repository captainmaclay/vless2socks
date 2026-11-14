/** MOCK backend: ?mock=1, or automatically when /api/state fails. In-memory state, the same contract as /api.
 * Extra URL switches for screenshots / e2e: &mode=live (header badge "живые данные"), &moddown=1 (the "mod" SSE
 * event {up:false} - the banner), &nullrt=1 (runtime fields null, as live mode with the mod down). */
import type {
  AppState, AwgPreview, BridgeInfo, Chain, ChainApp, Hop, HopMenuState, HopPatch, HopRef, ModEvent, NodeInfo, SetInfo,
  StatusEvent, Unit,
} from "./types";

export class ApiError extends Error {
  status: number;
  constructor(status: number, detail: string) {
    super(detail);
    this.status = status;
  }
}

const params = new URLSearchParams(typeof location !== "undefined" ? location.search : "");
const MODE = params.get("mode") === "live" ? "live" : "sandbox";
const MOD_DOWN = params.has("moddown");
const NULL_RT = params.has("nullrt");

type MNode = NodeInfo & { rides?: string; key?: string };

let NODES: MNode[] = [
  { id: "n-nl-ams1", name: "NL Amsterdam · Aeza", proto: "vless", country: "NL", host: "185.184.195.70", port: 1081, running: true },
  { id: "n-nl-ams2", name: "NL Amsterdam 2 · Reality", proto: "vless", country: "NL", host: "45.89.52.11", port: 1082, running: false },
  { id: "n-de-fra", name: "DE Frankfurt · Hetzner", proto: "vless", country: "DE", host: "116.203.44.9", port: 1083, running: true },
  { id: "n-fi-hel", name: "FI Helsinki · WG", proto: "wireguard", country: "FI", host: "95.216.11.80", port: 1262, running: true, key: "k1" },
  { id: "n-fi-hel2", name: "FI Helsinki · WG (копия)", proto: "wireguard", country: "FI", host: "95.216.11.80", port: 1263, running: false, key: "k1" },
  { id: "n-se-sto", name: "SE Stockholm · AmneziaWG", proto: "amneziawg", country: "SE", host: "31.13.190.4", port: 1270, running: true, key: "k2" },
  { id: "n-se-sto2", name: "SE Stockholm · AmneziaWG 2", proto: "amneziawg", country: "SE", host: "31.13.190.4", port: 1271, running: false, key: "k2" },
  { id: "n-se-sto3", name: "SE Stockholm · AmneziaWG 3", proto: "amneziawg", country: "SE", host: "31.13.190.4", port: 1272, running: false, key: "k2" },
  { id: "n-kz-ala", name: "KZ Almaty · мост", proto: "vless", country: "KZ", host: "5.188.33.20", port: 1090, running: true, bridge: true },
  { id: "n-tr-ist", name: "TR Istanbul · SOCKS", proto: "socks5", country: "TR", host: "185.123.101.7", port: 1091, running: false },
  { id: "n-us-nyc", name: "US New York · OpenVPN", proto: "openvpn", country: "US", host: "104.238.150.2", port: 1092, running: false },
  { id: "n-pl-waw", name: "PL Warsaw · WG", proto: "wireguard", country: "PL", host: "51.68.140.33", port: 1264, running: true, key: "k3" },
  { id: "n-ch-zrh", name: "CH Zürich · VLESS (по цепочке)", proto: "vless", country: "CH", host: "84.17.53.150", port: 1093, running: true, rides: "chain-1" },
  { id: "n-lv-rix", name: "LV Riga · мост", proto: "vless", country: "LV", host: "80.233.240.17", port: 1094, running: true, bridge: true },
  { id: "n-ee-tll", name: "EE Tallinn · мост", proto: "vless", country: "EE", host: "93.185.10.4", port: 1095, running: true, bridge: true },
  { id: "n-jp-tyo", name: "JP Tokyo · AmneziaWG с очень длинным названием сервера", proto: "amneziawg", country: "JP", host: "45.76.98.3", port: 1273, running: false, key: "k4" },
];

const HOP_TYPES = ["vless", "wireguard", "amneziawg", "socks5", "openvpn"];
const TYPE_TITLES: Record<string, string> = { vless: "VLESS", wireguard: "WireGuard", amneziawg: "AmneziaWG", socks5: "SOCKS5", openvpn: "OpenVPN" };

interface MSet { id: string; name: string; types: string[]; proxies: string[] }
let USER_SETS: MSet[] = [
  { id: "set-1", name: "Быстрые мосты", types: ["vless"], proxies: ["n-kz-ala", "n-lv-rix", "n-ee-tll", "n-nl-ams2"] },
  { id: "set-2", name: "WG Европа", types: ["wireguard"], proxies: ["n-fi-hel", "n-pl-waw", "n-fi-hel2"] },
  { id: "set-3", name: "AmneziaWG резерв", types: ["amneziawg"], proxies: ["n-se-sto", "n-jp-tyo"] },
];
let setSeq = 3;
let failoverSets: string[] = ["set-1"];
const MAX_SUBS = 2;

const builtinSets = (): SetInfo[] =>
  HOP_TYPES.map((t) => ({ id: `all:${t}`, name: `Все ${TYPE_TITLES[t]}`, type: t, types: [t], builtin: true, size: NODES.filter((n) => n.proto === t).length }));

function setUsers(id: string) {
  if (typeof chains === "undefined") return 0;
  return chains.reduce((n, c) => n + c.hops.filter((h) => (h.sets ?? []).includes(id) || h.ref === id).length, 0);
}
function setsOut(): SetInfo[] {
  return [
    ...builtinSets(),
    ...USER_SETS.map((s) => ({
      id: s.id, name: s.name, type: s.types.length === 1 ? s.types[0] : "mixed", types: s.types, builtin: false,
      size: s.proxies.length, proxies: [...s.proxies], users: setUsers(s.id),
    })),
  ];
}
const setById = (id: string) => setsOut().find((s) => s.id === id);
const setProxies = (id: string) => {
  const u = USER_SETS.find((s) => s.id === id);
  if (u) return u.proxies;
  if (id.startsWith("all:")) return NODES.filter((n) => n.proto === id.slice(4)).map((n) => n.id);
  return [];
};
const nodeName = (sid: string | null | undefined) => NODES.find((n) => n.id === sid)?.name ?? sid ?? "—";

let hopSeq = 20;
let chainSeq = 4;
let unitSeq = 10;

function makeHop(index: number, r: HopRef, extra: Partial<Hop> = {}): Hop {
  const node = NODES.find((n) => n.id === r.ref);
  const set = setById(r.ref);
  return {
    index,
    id: `hop-${++hopSeq}`,
    kind: r.kind,
    ref: r.ref,
    label: node?.name ?? (set ? `★ ${set.name}` : r.ref),
    type: node?.proto ?? set?.type ?? "vless",
    country: node?.country ?? null,
    socket: false,
    fast: false,
    reserve: false,
    lock: false,
    auto: r.kind === "set",
    port: null,
    status: "unknown",
    ping_ms: null,
    sets: set ? [set.id] : [],
    pool: [],
    ...extra,
  };
}

/** sets bound to a hop: label shows the current proxy, ref stays a proxy (as the real backend) */
function bindHopSets(h: Hop, ids: string[]) {
  const all = ids.flatMap(setProxies);
  const cur = all.includes(h.ref) ? h.ref : all[0];
  const node = NODES.find((n) => n.id === cur);
  if (!node) throw new ApiError(409, "В выбранных наборах нет прокси, который может стать этим звеном");
  Object.assign(h, { kind: "proxy", ref: node.id, label: node.name, country: node.country, type: node.proto, sets: [...ids], auto: true });
}

const apps: Record<string, ChainApp[]> = {
  "chain-1": [
    { sys: "Discord.exe", label: "Приложение1 › Discord", path: "C:\\Users\\User\\AppData\\Local\\Discord\\app-1.0.9183\\Discord.exe" },
    { sys: "Telegram.exe", label: "Приложение1 › Telegram", path: "C:\\Users\\User\\AppData\\Roaming\\Telegram Desktop\\Telegram.exe" },
  ],
  "chain-2": [{ sys: "chrome.exe", label: "Приложение2 › Chrome", path: "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe" }],
};

type MChain = Chain & { units: Unit[] };

function initial(): MChain[] {
  const c1: MChain = {
    id: "chain-1", name: "Рабочая NL через мост и WG Европа", owner: "Discord.exe", enabled: true, state: "up",
    local_socks: 1901, local_http: 11901, exit_ip: "185.184.195.70", exit_country: "NL", standard: true,
    hops: [
      makeHop(0, { kind: "proxy", ref: "n-kz-ala" }, { status: "ok", ping_ms: 48, lock: true }),
      makeHop(1, { kind: "proxy", ref: "n-fi-hel" }, { status: "ok", ping_ms: 97, fast: true, auto: true, sets: ["set-2"] }),
      makeHop(2, { kind: "proxy", ref: "n-nl-ams1" }, { status: "ok", ping_ms: 131 }),
    ],
    units: [
      { id: "u-main", main: true, ref: "n-kz-ala", bridge: nodeName("n-kz-ala"), status: "ok", ping_ms: 276, active: true },
      { id: "u-1", main: false, ref: "n-lv-rix", bridge: nodeName("n-lv-rix"), status: "ok", ping_ms: 301, active: false },
      { id: "u-2", main: false, ref: "n-ee-tll", bridge: nodeName("n-ee-tll"), status: "kill", ping_ms: null, active: false },
    ],
  };
  const c2: MChain = {
    id: "chain-2", name: "Стрим DE", owner: "Chrome", enabled: true, state: "up",
    local_socks: 1902, local_http: 11902, exit_ip: "116.203.44.9", exit_country: "DE", units: [],
    hops: [
      makeHop(0, { kind: "proxy", ref: "n-lv-rix" }, { status: "ok", ping_ms: 61 }),
      makeHop(1, { kind: "proxy", ref: "n-se-sto" }, { status: "slow", ping_ms: 412, reserve: true }),
      makeHop(2, { kind: "proxy", ref: "n-pl-waw" }, { status: "ok", ping_ms: 188, socket: true, port: 1264 }),
      makeHop(3, { kind: "proxy", ref: "n-de-fra" }, { status: "ok", ping_ms: 236 }),
    ],
  };
  const c3: MChain = {
    id: "chain-3", name: "Резерв US", owner: "", enabled: false, state: "down",
    local_socks: 1903, local_http: 11903, exit_ip: null, exit_country: "US", units: [],
    hops: [
      makeHop(0, { kind: "proxy", ref: "n-ch-zrh" }),
      makeHop(1, { kind: "proxy", ref: "n-fi-hel" }),
      makeHop(2, { kind: "proxy", ref: "n-us-nyc" }, { status: "dead" }),
    ],
  };
  const c4: MChain = {
    id: "chain-4", name: "On-Bridge: PL Warsaw · WG", owner: "", enabled: true, state: "up", service: true,
    service_node: "n-pl-waw", local_socks: 1904, local_http: 11904, exit_ip: "51.68.140.33", exit_country: "PL", units: [],
    hops: [
      makeHop(0, { kind: "proxy", ref: "n-kz-ala" }, { status: "ok", ping_ms: 52, auto: true, pool: ["n-kz-ala", "n-lv-rix", "n-ee-tll"] }),
      makeHop(1, { kind: "proxy", ref: "n-pl-waw" }, { status: "ok", ping_ms: 140, node_hop: true, socket: true, port: 1264 }),
    ],
  };
  return [c1, c2, c3, c4];
}

let chains: MChain[] = [];
chains = initial();
const bridges: Record<string, { source: "group" | "sets"; sets: string[]; excluded: string[] }> = {
  "chain-4": { source: "group", sets: [], excluded: [] },
};
const listeners = new Set<(e: StatusEvent) => void>();
const modListeners = new Set<(e: ModEvent) => void>();

const clone = <T,>(x: T): T => JSON.parse(JSON.stringify(x));
const reindex = (c: Chain) => c.hops.forEach((h, i) => (h.index = i));
const find = (cid: string) => {
  const c = chains.find((x) => x.id === cid);
  if (!c) throw new ApiError(404, "цепочка не найдена");
  return c;
};
const exitOf = (c: Chain) => {
  const last = c.hops[c.hops.length - 1];
  const node = NODES.find((n) => n.id === last?.ref);
  c.exit_country = last?.country || null;
  c.exit_ip = c.state === "up" ? (node?.host ?? "203.0.113.10") : null;
};

function bridgeInfo(c: Chain): BridgeInfo | null {
  const b = bridges[c.id];
  if (!c.service || !b) return null;
  const own = c.service_node;
  const sources = b.source === "group"
    ? NODES.filter((n) => n.bridge && n.id !== own).map((n) => n.id)
    : [...new Set(b.sets.flatMap(setProxies))].filter((s) => s !== own && !NODES.find((n) => n.id === s)?.rides);
  const all = [...new Set([...sources, ...b.excluded])];
  const pool = sources.filter((s) => !b.excluded.includes(s));
  const last = pool.length <= 1;
  const ref = c.hops[0]?.ref ?? "";
  // the wire shape of server.bridge_json (API.md "Chain.bridge"): objects, not bare ids
  return {
    source: b.source,
    sets: b.sets.map((id) => ({ id, name: setById(id)?.name ?? id, size: setProxies(id).length })),
    sources: all.map((sid) => ({
      sid, name: nodeName(sid), excluded: b.excluded.includes(sid), in_pool: pool.includes(sid),
      exclude_problem: !b.excluded.includes(sid) && last && pool.includes(sid) ? "последний мост пула" : null,
    })),
    excluded: [...b.excluded],
    pool,
    current: ref ? { sid: ref, name: nodeName(ref) } : null,
    drop_problem: last && (pool.includes(ref) || !pool.length) ? "последний мост пула" : null,
    remove_set_problem: b.sets.length === 1 ? "последний набор" : b.sets.length ? null : "источник - группа Bridge",
  };
}

function applyBridge(c: MChain) {
  const bi = bridgeInfo(c);
  if (!bi) return;
  const h = c.hops[0];
  h.pool = bi.pool;
  if (!bi.pool.includes(h.ref) && bi.pool[0]) {
    const n = NODES.find((x) => x.id === bi.pool[0])!;
    Object.assign(h, { ref: n.id, label: n.name, country: n.country, type: n.proto });
  }
}

/** The public view of a chain: computed extras (nested, apps, can_add, bridge), runtime nulls in ?nullrt. */
function out(c: MChain): Chain {
  const o = clone(c) as Chain;
  o.hops.forEach((h) => {
    const node = NODES.find((n) => n.id === h.ref);
    const other = node?.rides && node.rides !== c.id ? chains.find((x) => x.id === node.rides) : undefined;
    h.nested = other ? { id: other.id, name: other.name, text: other.hops.map((x) => x.label).join(" → ") } : null;
    h.role = h.index === o.hops.length - 1 ? "выход" : `bridge${h.index + 1}`;
    if (c.units.length > 1 && h.index > 0) h.lock_reason = "звенья 2..N фиксированы при сабцепочках";
  });
  o.apps = clone(apps[c.id] ?? []);
  o.can_add_left = c.service ? "служебная цепочка On-Bridge: меняется из Обзора" : c.units.length > 1 ? "у цепочки есть сабцепочки" : c.hops.length >= 8 ? "В цепочке не больше 8 звеньев" : null;
  o.can_add_right = c.service ? "служебная цепочка On-Bridge: меняется из Обзора" : c.hops.length >= 8 ? "В цепочке не больше 8 звеньев" : null;
  o.bridge = bridgeInfo(c);
  o.units = c.units.length > 1 ? o.units : [];
  if (NULL_RT || MOD_DOWN) {
    o.state = null; o.exit_ip = null;
    o.hops.forEach((h) => { h.status = null; h.ping_ms = null; });
    o.units?.forEach((u) => { u.status = null; u.ping_ms = null; u.active = false; });
  }
  return o;
}

function emit(c: MChain) {
  if (NULL_RT || MOD_DOWN) return;
  const ev: StatusEvent = {
    cid: c.id, state: c.state, exit_ip: c.exit_ip,
    hops: c.hops.map((h) => ({ index: h.index, status: h.status, ping_ms: h.ping_ms })),
    units: c.units.map((u) => ({ id: u.id, status: u.status, ping_ms: u.ping_ms, active: u.active })),
  };
  listeners.forEach((l) => l(ev));
}

function probe(c: MChain) {
  for (const h of c.hops) {
    if (c.state !== "up") { h.status = "unknown"; h.ping_ms = null; continue; }
    if (h.status === "dead" && Math.random() < 0.7) continue;
    const base = 40 + h.index * 55 + (h.type === "amneziawg" ? 120 : 0);
    const ms = Math.round(base + Math.random() * 90 + (Math.random() < 0.06 ? 350 : 0));
    h.ping_ms = ms;
    h.status = ms > 380 ? "slow" : "ok";
  }
  const shared = c.hops.slice(1).reduce((s, h) => s + (h.ping_ms ?? 0), 0);
  c.units.forEach((u) => {
    if (c.state !== "up") { u.status = "wait"; u.ping_ms = null; return; }
    if (u.status === "kill" && Math.random() < 0.8) return;
    u.status = "ok";
    u.ping_ms = shared + 40 + Math.round(Math.random() * 60);
  });
  if (c.units.length) {
    const best = c.units.filter((u) => u.status === "ok").sort((a, b) => (a.ping_ms ?? 1e9) - (b.ping_ms ?? 1e9))[0];
    c.units.forEach((u) => (u.active = u === best));
  }
  exitOf(c);
}

function startChain(c: MChain) {
  c.state = "starting";
  c.hops.forEach((h) => { h.status = "unknown"; h.ping_ms = null; });
  emit(c);
  setTimeout(() => {
    if (c.state !== "starting") return;
    c.state = "up";
    if (!c.local_socks) { c.local_socks = 1900 + Number(c.id.split("-")[1]); c.local_http = c.local_socks + 10000; }
    probe(c);
    emit(c);
  }, 1200);
}

export function mockSubscribe(h: { status: (e: StatusEvent) => void; mod?: (e: ModEvent) => void }) {
  const fn = h.status, mod = h.mod;
  listeners.add(fn);
  if (mod) modListeners.add(mod);
  const m0 = setTimeout(() => mod?.({ up: !MOD_DOWN }), 300);
  const t = setInterval(() => {
    const up = chains.filter((c) => c.state === "up");
    if (!up.length) return;
    const c = up[Math.floor(Math.random() * up.length)];
    probe(c);
    emit(c);
  }, 2500);
  return () => { listeners.delete(fn); if (mod) modListeners.delete(mod); clearInterval(t); clearTimeout(m0); };
}

function hopPatch(c: MChain, h: Hop, p: HopPatch) {
  if (c.service) throw new ApiError(409, "служебная цепочка On-Bridge: меняется из Обзора");
  if (p.socket && h.reserve) throw new ApiError(409, "Через сокет нельзя вместе с резервом: сначала снимите 🛡 резерв");
  if (p.reserve && h.socket) throw new ApiError(409, "Резерв нельзя вместе с \"через сокет\": сначала снимите 🔌");
  if (p.reserve && h.index === 0) throw new ApiError(409, "Резерв: только звенья 2..N (bridge1 не резервируется)");
  if (p.reserve && !["wireguard", "amneziawg"].includes(p.type ?? h.type ?? "")) throw new ApiError(409, "Резерв: только WireGuard / AmneziaWG");
  if ((p.reserve || p.fast) && c.units.length > 1 && h.index > 0) throw new ApiError(409, "звенья 2..N фиксированы при сабцепочках");
  if (p.type && p.type !== h.type) {
    const n = NODES.find((x) => x.id === p.ref) ?? NODES.find((x) => x.proto === p.type);
    if (!n) throw new ApiError(409, `Нет прокси типа ${p.type}`);
    Object.assign(h, { ref: n.id, kind: "proxy", label: n.name, country: n.country, type: n.proto, sets: [] });
    if (h.reserve && !["wireguard", "amneziawg"].includes(n.proto)) h.reserve = false;
  }
  const { type: _t, ref: _r, ...flags } = p;
  void _t; void _r;
  Object.assign(h, flags);
  if (p.socket !== undefined) h.port = p.socket ? (NODES.find((n) => n.id === h.ref)?.port ?? 1200) : null;
  if (p.reserve) reservePool(h).forEach((n) => (n.running = false));
  exitOf(c);
}

const reservePool = (h: Hop) => {
  const ids = h.sets?.length ? h.sets.flatMap(setProxies) : [h.ref, ...(h.pool ?? [])];
  return NODES.filter((n) => ids.includes(n.id) && ["wireguard", "amneziawg"].includes(n.proto));
};

function awgGroups(): AwgPreview {
  const by = new Map<string, MNode[]>();
  NODES.filter((n) => n.key).forEach((n) => by.set(n.key!, [...(by.get(n.key!) ?? []), n]));
  const plan = [...by.values()].filter((g) => g.length > 1).map((g) => ({
    keep: g[0].id, keep_name: g[0].name, drop: g.slice(1).map((x) => x.id), drop_names: g.slice(1).map((x) => x.name),
  }));
  return { plan };
}

function menuState(c: MChain, h: Hop): HopMenuState {
  const subs = c.units.length > 1 && h.index > 0;
  const wg = NODES.find((n) => n.id === h.ref);
  const conflicts =
    h.index > 0 && !h.reserve && !h.socket && wg?.proto === "wireguard" && wg.running
      ? [{ index: h.index, sid: wg.id, port: wg.port, running: true, text: `этот ключ WireGuard уже использует запущенный узел :${wg.port} - они будут выбивать друг друга; остановите узел` }]
      : [];
  return {
    hop_id: h.id, service: !!c.service,
    types: Object.fromEntries(HOP_TYPES.map((t) => [t, NODES.some((n) => n.proto === t) ? null : `нет прокси типа ${t}`])),
    current_type: h.type,
    lock: subs ? "звенья 2..N фиксированы при сабцепочках" : null,
    socket: h.reserve ? "сначала снимите 🛡 резерв" : null,
    fast: subs ? "звенья 2..N фиксированы при сабцепочках" : null,
    reserve: h.index === 0 ? "только звенья 2..N" : !["wireguard", "amneziawg"].includes(h.type ?? "") ? "только WireGuard / AmneziaWG" : h.socket ? "сначала снимите 🔌" : subs ? "звенья 2..N фиксированы при сабцепочках" : null,
    auto: subs ? "звенья 2..N фиксированы при сабцепочках" : null,
    left: h.index > 0 ? null : "нельзя", right: h.index < c.hops.length - 1 ? null : "нельзя",
    remove: c.hops.length > 1 ? null : "нельзя",
    sets_for: setsOut().filter((s) => (s.types ?? [s.type]).includes(h.type ?? "")).map((s) => s.id),
    wg_conflicts: conflicts.map((x) => x.text),
    wg_conflict_items: conflicts,
  };
}

/** Dispatch one API request against the in-memory state. */
export async function mockRequest(method: string, path: string, body?: unknown): Promise<unknown> {
  await new Promise((r) => setTimeout(r, 120 + Math.random() * 160));
  const b = (body ?? {}) as Record<string, unknown>;
  const seg = path.replace(/^\/api\//, "").split("?")[0].split("/").map(decodeURIComponent);
  if (method === "GET" && seg[0] === "state") {
    const s: AppState = {
      chains: chains.map(out), nodes: clone(NODES), sets: setsOut(), failover_sets: [...failoverSets],
      meta: { sandbox: MODE === "sandbox", mock: true, mode: MODE, mod_up: !MOD_DOWN, max_hops: 8, max_subs: MAX_SUBS, hop_types: HOP_TYPES },
    };
    return s;
  }
  if (method === "POST" && seg[0] === "check_all") {
    chains.filter((c) => c.state === "up").forEach((c) => { probe(c); emit(c); });
    return { ok: true };
  }
  if (seg[0] === "nodes" && seg[1] === "stop") {
    const n = NODES.find((x) => x.port === Number(b.port));
    if (n) n.running = false;
    return { ok: true };
  }
  if (seg[0] === "open_path") return { ok: false, mock: true };
  if (seg[0] === "dedupe_awg") {
    const g = awgGroups();
    if (method === "GET") return g;
    const by = new Set<string>();
    NODES = NODES.filter((n) => {
      if (!n.key) return true;
      if (by.has(n.key)) return false;
      by.add(n.key);
      return true;
    });
    USER_SETS.forEach((s) => (s.proxies = s.proxies.filter((p) => NODES.some((n) => n.id === p))));
    const n = g.plan.reduce((s, x) => s + x.drop.length, 0);
    return { ok: true, deleted: n, refused: [], text: `удалено ${n}` };
  }
  if (seg[0] === "select") {
    if (seg[1] === "system_profile") return { ids: ["chain-1", "chain-2"] };
    const res = { ok: [] as string[], skip: [] as string[], fail: [] as { id: string; reason: string }[] };
    for (const id of (b.ids as string[]) ?? []) {
      const c = chains.find((x) => x.id === id);
      if (!c) continue;
      if (c.standard) { res.skip.push(id); continue; }
      try { applyStandard(c); res.ok.push(id); } catch (e) { res.fail.push({ id, reason: (e as Error).message }); }
    }
    return res;
  }
  if (seg[0] === "sets") {
    if (seg.length === 1 && method === "GET") return setsOut();
    if (seg.length === 1 && method === "POST") {
      const name = String(b.name ?? "").trim();
      if (!name) throw new ApiError(422, "нет имени избранного");
      const s: MSet = { id: `set-${++setSeq}`, name, types: (b.types as string[]) ?? [], proxies: (b.proxies as string[]) ?? [] };
      USER_SETS.push(s);
      return setById(s.id);
    }
    const s = USER_SETS.find((x) => x.id === seg[1]);
    if (!s) throw new ApiError(seg[1]?.startsWith("all:") ? 409 : 404, seg[1]?.startsWith("all:") ? "встроенное избранное не меняется" : "нет такого избранного");
    if (method === "PUT") {
      if (typeof b.name === "string" && b.name.trim()) s.name = b.name.trim();
      if (Array.isArray(b.proxies)) s.proxies = b.proxies as string[];
      if (Array.isArray(b.types)) s.types = b.types as string[];
      return setById(s.id);
    }
    if (method === "DELETE") {
      const n = setUsers(s.id);
      USER_SETS = USER_SETS.filter((x) => x !== s);
      chains.forEach((c) => c.hops.forEach((h) => (h.sets = (h.sets ?? []).filter((x) => x !== s.id))));
      failoverSets = failoverSets.filter((x) => x !== s.id);
      return { ok: true, unbound_hops: n };
    }
  }
  if (seg[0] === "settings" && seg[1] === "failover") {
    if (method === "PUT") failoverSets = ((b.sets as string[]) ?? []).filter((x) => setById(x));
    return { sets: [...failoverSets] };
  }
  if (seg[0] !== "chains") throw new ApiError(404, "нет такого пути");
  if (seg.length === 1 && method === "POST") {
    const n = ++chainSeq;
    const hops = ((b.hops as HopRef[]) ?? []).map((r, i) => makeHop(i, r));
    const c: MChain = {
      id: `chain-${n}`, name: (b.name as string) || `Цепочка ${n}`, owner: "", enabled: false, state: "down",
      local_socks: null, local_http: null, exit_ip: null, exit_country: null, hops, units: [],
    };
    exitOf(c);
    chains.push(c);
    return out(c);
  }
  if (seg[2] === "candidates") {
    const q = new URLSearchParams(path.split("?")[1] ?? "");
    const idx = Number(q.get("index") ?? 0);
    const cc = seg[1] === "new" ? null : find(seg[1]);
    return NODES.map((n) => {
      let problem: string | null = null;
      if (cc?.hops.some((h, i) => h.ref === n.id && !(q.get("mode") === "replace" && i === idx))) problem = "уже есть в этой цепочке";
      else if (n.rides === cc?.id) problem = "сам едет по этой цепочке";
      else if (idx === 0 && n.proto === "amneziawg") problem = "AmneziaWG не может быть bridge1";
      return { ...clone(n), problem };
    });
  }
  const c = find(seg[1]);
  if (seg.length === 2 && method === "DELETE") { chains = chains.filter((x) => x !== c); return { ok: true }; }
  if (seg.length === 2 && method === "PATCH") { if (typeof b.enabled === "boolean") c.enabled = b.enabled; return out(c); }
  const act = seg[2];
  if (act === "rename") { c.name = String(b.name ?? "").slice(0, 40) || c.name; return out(c); }
  if (act === "clone") {
    const n = ++chainSeq;
    const cp: MChain = { ...clone(c), id: `chain-${n}`, name: `${c.name} (копия)`, state: "down", enabled: false, local_socks: null, local_http: null, exit_ip: null, owner: "", service: false, service_node: null, units: [], standard: false };
    cp.hops.forEach((h) => { h.id = `hop-${++hopSeq}`; h.status = "unknown"; h.ping_ms = null; });
    chains.push(cp);
    return out(cp);
  }
  if (act === "chrome") return { ok: true, mock: true };
  if (act === "start") { startChain(c); return out(c); }
  if (act === "stop") { c.state = "down"; probe(c); emit(c); return out(c); }
  if (act === "check") {
    if (c.state !== "up") throw new ApiError(409, "цепочка не запущена");
    probe(c); emit(c); return out(c);
  }
  if (act === "subs") {
    if (seg.length === 3 && method === "POST") { addSub(c); return out(c); }
    const uid = seg[3];
    const u = c.units.find((x) => x.id === uid);
    if (!u || u.main) throw new ApiError(409, "нельзя удалить эту единицу");
    if (method === "DELETE") {
      c.units = c.units.filter((x) => x !== u);
      if (c.units.length < 2) { c.units = []; c.standard = false; }
      return out(c);
    }
    if (seg[4] === "hop" && method === "PUT") {
      const ref = String(b.ref);
      if (c.units.some((x) => x !== u && x.ref === ref)) throw new ApiError(409, "этот мост уже у другой единицы");
      u.ref = ref; u.bridge = nodeName(ref); u.status = "wait";
      return out(c);
    }
  }
  if (act === "standard") {
    if (b.on) applyStandard(c);
    else { c.units = []; c.standard = false; }
    return out(c);
  }
  if (act === "bridge") {
    if (!c.service) throw new ApiError(409, "не служебная цепочка On-Bridge");
    const br = bridges[c.id];
    const sub = seg[3];
    if (sub === "source") {
      br.source = b.source === "sets" ? "sets" : "group";
      if (br.source === "sets") br.sets = ((b.set_ids as string[]) ?? br.sets).filter((x) => setById(x));
      br.excluded = [];
    } else if (sub === "sets" && method === "POST") {
      br.sets = [...new Set([...br.sets, ...((b.set_ids as string[]) ?? [])])];
    } else if (sub === "sets" && method === "DELETE") {
      if (br.sets.length <= 1) throw new ApiError(409, "последний набор: пул был бы пуст");
      br.sets = br.sets.filter((x) => x !== seg[4]);
    } else if (sub === "exclude") {
      const sid = String(b.sid);
      if (b.on) {
        if ((bridgeInfo(c)?.pool.length ?? 0) <= 1) throw new ApiError(409, "последний мост пула");
        br.excluded = [...new Set([...br.excluded, sid])];
      } else br.excluded = br.excluded.filter((x) => x !== sid);
    } else if (sub === "drop") {
      const old = c.hops[0].ref;
      if ((bridgeInfo(c)?.pool.length ?? 0) <= 1) throw new ApiError(409, "это последний мост пула");
      br.excluded.push(old);
      applyBridge(c);
      return { ...out(c), dropped: { old, new: c.hops[0].ref } };
    }
    applyBridge(c);
    return out(c);
  }
  if (act === "apps") {
    const list = (apps[c.id] ??= []);
    if (seg.length === 3 && method === "GET") return clone(list);
    if (seg.length === 3 && method === "POST") {
      if (c.service) throw new ApiError(409, "служебная цепочка On-Bridge: меняется из Обзора");
      const exe = String(b.exe ?? "").trim().split(/[\\/]/).pop() ?? "";
      if (!/\.exe$/i.test(exe)) throw new ApiError(422, "нужно имя .exe");
      if (!list.some((a) => a.sys.toLowerCase() === exe.toLowerCase()))
        list.push({ sys: exe, label: `Приложение1 › ${exe.replace(/\.exe$/i, "")}`, path: String(b.exe).includes("\\") ? String(b.exe) : null });
      return out(c);
    }
    const i = list.findIndex((a) => a.sys === seg[3]);
    if (i < 0) throw new ApiError(404, "программа не идёт через эту цепочку");
    if (seg[4] === "reveal") return { ok: true };
    if (method === "DELETE") { list.splice(i, 1); return out(c); }
  }
  if (act === "hops") {
    if (seg.length === 3 && method === "POST") {
      if (c.service) throw new ApiError(409, "служебная цепочка On-Bridge: меняется из Обзора");
      if (c.hops.length >= 8) throw new ApiError(409, "В цепочке не больше 8 звеньев");
      const idx = Math.max(0, Math.min(Number(b.index ?? c.hops.length), c.hops.length));
      c.hops.splice(idx, 0, makeHop(idx, { kind: String(b.kind), ref: String(b.ref) }));
      reindex(c); exitOf(c);
      if (c.state === "up") probe(c);
      return out(c);
    }
    const idx = Number(seg[3]);
    const h = c.hops[idx];
    if (!h) throw new ApiError(404, "нет такого звена");
    if (method === "DELETE" && seg.length === 4) {
      if (c.service) throw new ApiError(409, "служебная цепочка On-Bridge: меняется из Обзора");
      if (c.hops.length === 1) throw new ApiError(409, "Последнее звено цепочки удалить нельзя");
      c.hops.splice(idx, 1); reindex(c); exitOf(c); return out(c);
    }
    if (method === "PUT" && seg.length === 4) {
      const nh = makeHop(idx, { kind: String(b.kind), ref: String(b.ref) });
      c.hops[idx] = { ...nh, id: h.id, lock: h.lock, fast: h.fast };
      exitOf(c);
      if (c.state === "up") probe(c);
      return out(c);
    }
    if (method === "PATCH" && seg.length === 4) { hopPatch(c, h, b as HopPatch); return out(c); }
    if (seg[4] === "menu") return menuState(c, h);
    if (seg[4] === "reserve_preview") {
      return { nodes_to_stop: reservePool(h).filter((n) => n.running).map((n) => ({ sid: n.id, name: n.name, port: n.port })), problem: menuState(c, h).reserve ?? null };
    }
    if (seg[4] === "globe") {
      if (c.state !== "up") throw new ApiError(409, "цепочка не запущена");
      const node = NODES.find((n) => n.id === h.ref);
      return { ip: node?.host ?? "203.0.113.7", country: node?.country, ms: 60 + Math.round(Math.random() * 300) };
    }
    if (seg[4] === "move") {
      const j = idx + Number(b.delta);
      if (!c.hops[j]) throw new ApiError(409, "Дальше двигать некуда");
      [c.hops[idx], c.hops[j]] = [c.hops[j], c.hops[idx]];
      reindex(c); exitOf(c); return out(c);
    }
    if (seg[4] === "auto") { h.auto = !!b.on; return out(c); }
    if (seg[4] === "sets") {
      const ids = ((b.set_ids as string[]) ?? []).filter((x) => setById(x));
      if (ids.length) bindHopSets(h, ids);
      else h.sets = [];
      return out(c);
    }
  }
  throw new ApiError(404, "нет такого пути");
}

function freeBridge(c: MChain): string | null {
  const taken = new Set([c.hops[0]?.ref, ...c.units.map((u) => u.ref)]);
  const from = failoverSets.flatMap(setProxies);
  const cands = [...from, ...NODES.filter((n) => n.bridge).map((n) => n.id)];
  return cands.find((s) => !taken.has(s) && !NODES.find((n) => n.id === s)?.rides && s !== c.hops.at(-1)?.ref) ?? null;
}

function addSub(c: MChain) {
  if (c.service) throw new ApiError(409, "служебная цепочка On-Bridge: меняется из Обзора");
  if (c.hops.length < 2) throw new ApiError(409, "нужно хотя бы 2 звена: мост и выход");
  if (!c.units.length) c.units = [{ id: "u-main", main: true, ref: c.hops[0].ref, bridge: c.hops[0].label, status: "wait", ping_ms: null, active: true }];
  if (c.units.length > MAX_SUBS) throw new ApiError(409, `не больше ${MAX_SUBS} сабцепочек`);
  const ref = freeBridge(c);
  if (!ref) throw new ApiError(409, "нет свободного моста в наборах \"Bridge отказоустойчивости\"");
  c.units.push({ id: `u-${++unitSeq}`, main: false, ref, bridge: nodeName(ref), status: "wait", ping_ms: null, active: false });
  c.hops.slice(1).forEach((h) => { h.fast = false; h.reserve = false; h.auto = false; });
}

function applyStandard(c: MChain) {
  if (!failoverSets.length) throw new ApiError(409, "не выбраны наборы \"Bridge отказоустойчивости\" (⚙)");
  while (c.units.length < MAX_SUBS + 1) addSub(c);
  c.standard = true;
}
