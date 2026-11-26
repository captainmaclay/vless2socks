/** MOCK backend: ?mock=1, or automatically when /api/state fails. In-memory state, the same contract as /api.
 * Extra URL switches for screenshots / e2e: &mode=live (header badge "живые данные"), &moddown=1 (the "mod" SSE
 * event {up:false} - the banner), &nullrt=1 (runtime fields null, as live mode with the mod down), &systun=off (the main
 * node is switched off in the settings), &systun=none (its chain is not created yet), &direct=empty (the direct set
 * of the main node is empty), &direct=one (one alive proxy in it: the warning), &probe=<ms> (how long the imitated
 * direct probe runs, 1500). */
import type {
  AppState, AwgPreview, BridgeInfo, Chain, ChainApp, Hop, HopMenuState, HopPatch, HopRef, ModEvent, NodeInfo, ParallelNode, SetInfo,
  DirectSet, DirectSetNode, DonorRow, LentRow, ReserveApplied, ReserveInfo, StatusEvent, SystemTun, Unit,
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
const SYSTUN = params.get("systun");
const DIRECT = params.get("direct");
const PROBE_MS = Number(params.get("probe")) || 1500;
/** "Главный ∥ мост" demo: ?par=1 - chain-4 starts with parallel_main; ?pardead=main|bridge - that path reported dead */
const PAR = params.has("par");
/** ?pardefault=1 - settings "parallel_main_default" on at start */
let parDefault = params.get("pardefault") === "1";
/** ?rsvoff=1 - settings "parallel_nodes" ("Резервный узел") off at start (no key - on) */
let parNodes = params.get("rsvoff") !== "1";
const PAR_DEAD = params.get("pardead");
/** "Резервный узел" - the reserve service chain (RESERVE_CHAIN_CONTRACT.md, 18.11.2026): ?rsvdefault=1 - "резерв по
 * умолчанию для всех узлов" on at start; ?rsvat=<cid>:<hop> - where "@reserve" stands at start (default chain-3:2,
 * "none" - nowhere); ?rsvchain=down - the reserve chain is stopped (its "@reserve" levels: dead). The chain itself: one hop
 * + two sub-chains (the migration of the old pool: node 1 - hop 1, every next node - a sub-chain). */
let rsvDefault = params.get("rsvdefault") === "1";
const RSV = "@reserve";
const RSV_CID = "chain-90";
const MAIN_CARRIER = "@main";
const isCarrierRefM = (ref?: string | null) => ref === MAIN_CARRIER || ref === RSV || ref === RSV2;
const carrierLabelM = (ref: string) =>
  ref === MAIN_CARRIER ? "Главный узел (TUN)" : ref === RSV2 ? "Резервный узел 2" : "Резервный узел";
const carrierPortM = (ref: string): number | null => {
  if (ref === MAIN_CARRIER) return chainsMainPortM();
  if (ref === RSV) return rsvChain(1)?.local_socks ?? null;
  if (ref === RSV2) return rsvChain(2)?.local_socks ?? null;
  return null;
};
const RSV_AT = params.get("rsvat") ?? "chain-3:2";
const RSV_SELF = "Резервный узел не может резервировать сам себя";
const RSV_NONE = "«Резервный узел» ещё не создан - включите его в ⚙";
/** "Резервный узел 2" (RESERVE2_DONOR_CONTRACT.md §1.4): ?rsv2=1 - settings "reserve2" on at start (its chain chain-91,
 * one hop); ?rsv2at=<cid>:<hop> - where "@reserve2" stands at start (absent - nowhere); ?rsv2default=1 - its default_all
 * on; ?rsv2chain=down - the chain is stopped. Works only under "parallel_nodes" (?rsvoff=1 hides both). */
let reserve2On = params.get("rsv2") === "1";
let rsv2Default = params.get("rsv2default") === "1";
const RSV2 = "@reserve2";
const RSV2_CID = "chain-91";
const RSV2_AT = params.get("rsv2at");
const RSV2_SELF = "Резервный узел 2 не может быть резервом самого себя";
const RSV2_NONE = "Резервный узел 2 ещё не создан - включите «Резервный узел 2» (⚙)";
const RSV2_OFF = "«Резервный узел 2» выключен - включите его (⚙)";
const RSV2_TWICE = "Резервный узел 2 уже стоит резервом этого звена";
const RSV2_LOCKED = "Резервный узел 2 нельзя удалить - выключите «Резервный узел 2» в настройках (⚙)";
const RESERVE_LOOP = (path: string) => `цикл резервов: ${path} - такой резерв никогда не поднимется`;
const RSV_CYCLE = "цикл: Резервный узел идёт через Главный узел («Главный ∥ мост» или без «Прямого режима») - Главному узлу его резервом не взять";
const RSV2_CYCLE = "цикл: Резервный узел 2 идёт через Главный узел («Главный ∥ мост» или без «Прямого режима») - Главному узлу его резервом не взять";
const RSV_CYCLE_OFF = "Главный узел берёт Резервный узел резервом: Резервному узлу нельзя идти через Главный узел («Главный ∥ мост» / выключить «Прямой режим») - сначала снимите «@reserve» у Главного узла";
const RSV2_CYCLE_OFF = "Главный узел берёт Резервный узел 2 резервом: Резервному узлу 2 нельзя идти через Главный узел («Главный ∥ мост» / выключить «Прямой режим») - сначала снимите «@reserve2» у Главного узла";
type Slot = 1 | 2;
const slotSidM = (k: Slot) => (k === 2 ? RSV2 : RSV);
const sidSlotM = (sid?: string | null): 0 | Slot => (sid === RSV ? 1 : sid === RSV2 ? 2 : 0);
const isRsvM = (sid?: string | null) => sidSlotM(sid) > 0;
const slotOfM = (c?: Chain | null): 0 | Slot => (!c?.reserve_node ? 0 : c.reserve_slot === 2 ? 2 : 1);
/** the slot is on in total: 1 - "parallel_nodes"; 2 - "parallel_nodes" AND "reserve2" */
const slotOn = (k: Slot) => parNodes && (k === 1 || reserve2On);
const rsvChain = (k: Slot = 1) => chains.find((c) => slotOfM(c) === k);

/** "Донор прокси вне очереди" (§2.5): ?donor=<cid>:<hop>[:<sid>[:<from>]] (any other value - chain-0:0, the proxy n-lv-rix
 * of chain-2) - a donor stands at start and that level is dead; ?donorvia=1 - mode "via"; ?donoroff=1 - settings
 * "donor_nodes" off at start. POST /api/sandbox/donor {cid, hop, dead} marks a level dead / alive. */
let donorNodes = params.get("donoroff") !== "1";
/** ?tethering=1 - settings "tun_allow_tethering_adapters" on at start (default off) */
let tunTethering = params.get("tethering") === "1";
type MDonor = { cid: string; hop: number; unit: string | null; sid: string; from: string; fromHop: number; mode: "member" | "via"; since: string };
let donors: MDonor[] = [];
/** the levels reported dead ("cid:hop") */
const deadLevels = new Set<string>();
const DONOR_NOT_RECIPIENT = "донор - только для Главного и Резервных узлов";
/** "Дублирование через VPS" demo: ?dup=1 - the VPS settings (dup_vps.json) ready; ?dup=on - ready and chain-4 has the
 * mode on; absent - not ready (the checkbox is disabled with the problems). ?par / ?dup also give chain-4 a sub-chain
 * (both switches act only on a chain with sub-chains). */
const DUP = params.get("dup");
const DUP_READY = DUP === "1" || DUP === "on";
const DUP_PROBLEMS = ["не задан адрес VPS", "нет ключа клиента WireGuard (gen-keys)", "нет публичного ключа сервера WireGuard"];

type MNode = NodeInfo & { rides?: string; key?: string; tun_bypass?: boolean };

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
  { id: "n-tr-ist", name: "TR Istanbul · SOCKS", proto: "socks5", country: "TR", host: "185.123.101.7", port: 1091, running: false, tun_bypass: true },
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
const STD_SUBS = 2;                    // subs of the standard failover; "＋ Сабцепочка" has no limit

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

// ── "Резервный узел" in parallel with a hop (server: chains_model.parallel_problem / parallel_candidate_problem) ──
const MAX_PARALLEL = 3;
const PAR_FULL = `у звена уже ${MAX_PARALLEL} резервных узла - больше нельзя`;
const PAR_OFF = "«Резервный узел» выключен в настройках - включите его (⚙ или переключатель «Резервный узел» в карточке)";

/** why the hop cannot run parallel reserve nodes ("" - it can), not counting the full level: any hop of the row
 * (18.11.2026, second round) - only settings "parallel_nodes" off stops them */
function parBase(_c: MChain, _h: Hop): string {
  return parNodes ? "" : PAR_OFF;
}

function parCandidate(c: MChain, h: Hop, sid: string): string {
  const why = parBase(c, h);
  if (why) return why;
  if (sid === h.ref) return "это сам узел звена";
  const k = sidSlotM(sid);
  if (k) {                                              // "‖ Резервный узел (2)": that reserve chain's local SOCKS
    if (slotOfM(c) === k) return k === 2 ? RSV2_SELF : RSV_SELF;
    const r = rsvChain(k);
    if (!r) return k === 2 ? RSV2_NONE : RSV_NONE;
    if (k === 2 && !reserve2On) return RSV2_OFF;
    // one of each slot per level: "@reserve" and "@reserve2" may both stand at one hop
    if ((h.parallel ?? []).some((p) => p.sid === sid)) return k === 2 ? RSV2_TWICE : "уже резерв этого звена";
    // the main node cannot take a reserve chain that rides it (chains_model.reserve_member_problem "cycle")
    if (c.system_tun && ridesMainM(r)) return k === 2 ? RSV2_CYCLE : RSV_CYCLE;
    // Р1 <-> Р2 only one way, Главный -> Р1 -> Р2 -> Главный ... (chains_model.reserve_loop): refused while `c` is
    // reachable from that reserve chain on the graph of the explicit lists (hops and sub-chains)
    return rsvLoopM(c, k);
  }
  if (sid === h.ref) return "это сам узел звена";
  if ((h.parallel ?? []).some((p) => p.sid === sid)) return "уже резервный узел этого звена";
  const other = c.hops.find((x) => x.index !== h.index && ((x.kind === "proxy" && x.ref === sid) || (x.parallel ?? []).some((p) => p.sid === sid)));
  if (other) return `уже в цепочке (${other.index === c.hops.length - 1 ? "выход" : `bridge${other.index + 1}`})`;
  if (c.units.some((u) => !u.main && u.ref === sid)) return "уже мост сабцепочки этой цепочки";
  const n = NODES.find((x) => x.id === sid);
  if (!n) return "нет такого прокси";
  if (h.index === 0) return n.port ? "" : "у узла нет локального порта";
  if (!["vless", "wireguard", "socks5"].includes(n.proto)) {
    // next to the node hop / a socket / reserved hop: a node of its own process through its socket
    if (h.node_hop || h.socket || h.reserve) return n.port ? "" : "у узла нет локального порта";
    return `${TYPE_TITLES[n.proto] ?? n.proto} работает в своём процессе: параллельно обычному звену 2..N - только VLESS / WireGuard / SOCKS5 (узел своего процесса - к звену-узлу или звену через сокет узла)`;
  }
  if (n.rides && n.rides !== c.id) return "узел уже едет по другой цепочке: параллельно его не поставить";
  if (n.proto === "wireguard" && n.running) return "ключ WireGuard занят (узел запущен или стоит в приложении) - два сеанса одного ключа выбивают друг друга";
  return "";
}

/** chains_model.reserve_rides_main: the reserve chain reaches the net through the main node */
const ridesMainM = (c: MChain) => parOf(c) || !c.tun_bypass;
/** chains_model.uses_reserve: a hop / a sub-chain's own hop 1 of `c` holds the member of slot k in its own list */
function usesRsvM(c: MChain, k: Slot): boolean {
  const sid = slotSidM(k);
  const subs = c.units.filter((u) => !u.main).map((u) => unitHops[`${c.id}/${u.id}`]).filter((h): h is Hop => !!h);
  return [...c.hops, ...subs].some((h) => (h.parallel ?? []).some((p) => p.sid === sid));
}
/** chains_model._reserve_graph: X -> Rk (X holds "@reserve_k" explicitly), Rk -> the main node (Rk rides it) */
function rsvGraphM(): Map<string, string[]> {
  const g = new Map<string, string[]>();
  const main = chains.find((x) => x.system_tun);
  for (const c of chains) {
    const out: string[] = [];
    for (const k of [1, 2] as Slot[]) {
      const r = rsvChain(k);
      if (r && r.id !== c.id && usesRsvM(c, k)) out.push(r.id);
    }
    if (slotOfM(c) && main && main !== c && ridesMainM(c)) out.push(main.id);
    g.set(c.id, out);
  }
  return g;
}
/** the shortest path src -> ... -> dst (both ends), [] - none */
function graphPathM(g: Map<string, string[]>, src: string, dst: string): string[] {
  const prev = new Map<string, string | null>([[src, null]]);
  const queue = [src];
  while (queue.length) {
    const cur = queue.shift()!;
    if (cur === dst) {
      const path: string[] = [];
      for (let n: string | null | undefined = cur; n != null; n = prev.get(n)) path.push(n);
      return path.reverse();
    }
    for (const nx of g.get(cur) ?? []) if (!prev.has(nx)) { prev.set(nx, cur); queue.push(nx); }
  }
  return [];
}
/** chains_model._chain_label: the main node / the reserve chains by their fixed names */
const labelM = (id: string) => {
  const c = chains.find((x) => x.id === id);
  const k = slotOfM(c);
  return c?.system_tun ? "Главный узел" : k === 2 ? "Резервный узел 2" : k === 1 ? "Резервный узел" : c?.name ?? id;
};
/** chains_model.reserve_loop: "" - `c` may take "@reserve_k", else RESERVE_LOOP with the path */
function rsvLoopM(c: MChain, k: Slot): string {
  const r = rsvChain(k);
  if (!r || r.id === c.id) return "";
  const path = graphPathM(rsvGraphM(), r.id, c.id);
  return path.length ? RESERVE_LOOP([c.id, ...path].map(labelM).join(" → ")) : "";
}
/** chains_model._main_reach_problem: reserve chain `c` is about to ride the main node - refused while the main node
 * reaches it (directly - RESERVE(2)_CYCLE_OFF, through the other reserve chain - RESERVE_LOOP) */
function mainReachM(c: MChain): string {
  const k = slotOfM(c);
  const main = chains.find((x) => x.system_tun);
  if (!k || !main) return "";
  const path = graphPathM(rsvGraphM(), main.id, c.id);
  if (!path.length) return "";
  if (path.length === 2) return k === 2 ? RSV2_CYCLE_OFF : RSV_CYCLE_OFF;
  return RESERVE_LOOP([...path, path[0]].map(labelM).join(" → "));
}

/** the levels without their own reserves take "@reserve" / "@reserve2" (their "default_all" on), in slot order;
 * never for a reserve chain itself */
function defaultLevels(c: MChain): Map<number, string[]> {
  const m = new Map<number, string[]>();
  if (c.reserve_node) return m;
  for (const k of [1, 2] as Slot[]) {
    if (!(k === 1 ? rsvDefault : rsv2Default) || !slotOn(k) || !rsvChain(k)) continue;
    const sid = slotSidM(k);
    for (const h of c.hops) if (!(h.parallel ?? []).length && !parCandidate(c, h, sid)) m.set(h.index, [...(m.get(h.index) ?? []), sid]);
  }
  return m;
}

/** the live state of "@reserve" / "@reserve2" at a level of chain `c` (its own state up): that chain up - ok, else dead */
function rsvStatus(c: MChain, k: Slot = 1): { status: ParallelNode["status"]; ping_ms: number | null } {
  const r = rsvChain(k);
  if (c.state !== "up" || !r || !slotOn(k)) return { status: "unknown", ping_ms: null };
  if (r.state !== "up") return { status: "dead", ping_ms: null };
  const ms = r.hops.reduce((t, h) => t + (h.ping_ms ?? 0), 0);
  return { status: "ok", ping_ms: ms || 120 };
}

function reserveOut(n: Slot = 1): ReserveInfo {
  const applied: ReserveApplied[] = [];
  const r = rsvChain(n);
  const RSV = slotSidM(n);                             // the sid of this slot (shadows "@reserve" here)
  for (const c of chains) {
    if (slotOfM(c) === n) continue;
    const o = out(c);
    for (const h of o.hops) {
      const list = (h.parallel ?? []).filter((x) => !x.donor);
      if (!list.length) continue;
      // via as server.reserve_json: reserve - its sid stored, pool - by default_all, own - the rest (the other slot too)
      const p = list.find((x) => x.sid === RSV);
      const mine = p ? [p] : list;
      applied.push({ cid: c.id, name: c.name, hop: h.index, unit: null, via: !p ? "own" : p.pool ? "pool" : "reserve",
        state: mine.some((x) => x.in_use) ? "active" : mine.every((x) => x.status === "dead") ? "dead" : "standby" });
    }
    for (const u of o.units ?? []) {
      const p = u.main ? undefined : (u.parallel ?? []).find((x) => x.sid === RSV);
      if (!p) continue;
      applied.push({ cid: c.id, name: c.name, hop: 0, unit: u.id, via: "reserve", state: p.status === "dead" ? "dead" : "standby" });
    }
  }
  return { chain: r?.id ?? null, enabled: slotOn(n), default_all: n === 1 ? rsvDefault : rsv2Default, applied, n, sid: RSV,
    donors: r ? out(r).donors ?? [] : [] };
}

/** the reserve service chain: created at the first enabling (settings "parallel_nodes"), never deleted */
function makeReserveChain(slot: Slot = 1): MChain {
  if (slot === 2) return {
    id: RSV2_CID, name: "Резервный узел 2", owner: "", enabled: true, state: params.get("rsv2chain") === "down" ? "down" : "up", reserve_node: true,
    reserve_slot: 2, tun_bypass: true, local_socks: 1991, local_http: 11991, exit_ip: "93.185.10.4", exit_country: "EE",
    hops: [makeHop(0, { kind: "proxy", ref: "n-ee-tll" }, { status: "ok", ping_ms: 66, auto: true, sets: ["all:vless"] })],
    units: [],
  };
  return {
    id: RSV_CID, name: "Резервный узел", owner: "", enabled: true, state: params.get("rsvchain") === "down" ? "down" : "up", reserve_node: true, reserve_slot: 1, tun_bypass: true,
    local_socks: 1990, local_http: 11990, exit_ip: "116.203.44.9", exit_country: "DE",
    hops: [makeHop(0, { kind: "proxy", ref: "n-de-fra" }, { status: "ok", ping_ms: 58, auto: true, sets: ["all:vless"] })],
    units: [
      { id: "u-main", main: true, ref: "n-de-fra", bridge: nodeName("n-de-fra"), status: "ok", ping_ms: 58, active: true },
      { id: "u-r1", main: false, ref: "n-nl-ams2", bridge: nodeName("n-nl-ams2"), status: "ok", ping_ms: 77, active: false },
      { id: "u-r2", main: false, ref: "n-lv-rix", bridge: nodeName("n-lv-rix"), status: "ok", ping_ms: 64, active: false },
    ],
  };
}

function parNode(sid: string): ParallelNode {
  const k = sidSlotM(sid);
  if (k) {
    const r = rsvChain(k);
    return { sid, label: k === 2 ? "Резервный узел 2" : "Резервный узел", type: null, country: r?.exit_country ?? null, port: r?.local_socks ?? null, chain: r?.id ?? null,
      running: r ? r.state === "up" : null, status: "unknown", ping_ms: null, active: true, slot: k, reserve: true };
  }
  const n = NODES.find((x) => x.id === sid);
  return { sid, label: n?.name ?? sid, type: n?.proto ?? null, country: n?.country ?? null, port: n?.port ?? null,
    running: n ? !!n.running : null, status: "unknown", ping_ms: null, active: true };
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

type MChain = Chain & { units: Unit[]; dup_on?: boolean; saved_bridge?: Hop | null };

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
    id: "chain-3", name: "Резерв US", owner: "", enabled: false, state: "down", tun_bypass: true,
    local_socks: 1903, local_http: 11903, exit_ip: null, exit_country: "US", units: [],
    hops: [
      makeHop(0, { kind: "proxy", ref: "n-ch-zrh" }),
      makeHop(1, { kind: "proxy", ref: "n-fi-hel" }),
      makeHop(2, { kind: "proxy", ref: "n-us-nyc" }, { status: "dead" }),
    ],
  };
  const c4: MChain = {
    id: "chain-4", name: "On-Bridge: PL Warsaw · WG", owner: "", enabled: true, state: "up", service: true,
    service_node: "n-pl-waw", ...(PAR ? { parallel_main: true } : {}), local_socks: 1904, local_http: 11904, exit_ip: "51.68.140.33", exit_country: "PL", units: [],
    hops: [
      makeHop(0, { kind: "proxy", ref: "n-kz-ala" }, { status: "ok", ping_ms: 52, auto: true, pool: ["n-kz-ala", "n-lv-rix", "n-ee-tll"] }),
      makeHop(1, { kind: "proxy", ref: "n-pl-waw" }, { status: "ok", ping_ms: 140, node_hop: true, socket: true, port: 1264 }),
    ],
  };
  if (PAR || DUP) {
    c4.units = [
      { id: "u-main", main: true, ref: "n-kz-ala", bridge: nodeName("n-kz-ala"), status: "ok", ping_ms: 192, active: true },
      { id: "u-1", main: false, ref: "n-ee-tll", bridge: nodeName("n-ee-tll"), status: "ok", ping_ms: 230, active: false },
    ];
    c4.dup_on = DUP === "on";
  }
  // the main node (System TUN, build/system_tun_brief.md): hop 1 auto-picked from all VLESS; kept up (warm) also while
  // the option is off (chains_model.needed, 17.11.2026) - "off" = no TUN only
  const c0: MChain = {
    id: "chain-0", name: "Главный узел", owner: "", enabled: SYSTUN !== "off", state: "up", system_tun: true, main_slot: 1, tun_bypass: true,
    local_socks: 1888, local_http: null, exit_ip: "185.184.195.70", exit_country: "NL", units: [],
    hops: [makeHop(0, { kind: "proxy", ref: "n-nl-ams1" }, { status: "ok", ping_ms: 44, auto: true, sets: ["all:vless"] })],
  };
  const all = SYSTUN === "none" ? [c1, c2, c3, c4] : [c0, c1, c2, c3, c4];
  if (parNodes) {
    const r = makeReserveChain();
    all.push(r);
    const [cid, hop] = RSV_AT.split(":");
    const h = all.find((c) => c.id === cid)?.hops[Number(hop)];
    if (h) h.parallel = [...(h.parallel ?? []), { sid: RSV, label: "Резервный узел", type: null, country: r.exit_country, port: r.local_socks, chain: r.id, running: true, status: "unknown", ping_ms: null, active: true, slot: 1, reserve: true }];
  }
  // "Резервный узел 2": created when settings "reserve2" is on (hidden while "parallel_nodes" is off)
  if (reserve2On) {
    const r2 = makeReserveChain(2);
    all.push(r2);
    if (RSV2_AT && RSV2_AT !== "none") {
      const [cid, hop] = RSV2_AT.split(":");
      const h = all.find((c) => c.id === cid)?.hops[Number(hop)];
      if (h) h.parallel = [...(h.parallel ?? []), { sid: RSV2, label: "Резервный узел 2", type: null, country: r2.exit_country, port: r2.local_socks, chain: r2.id, running: true, status: "unknown", ping_ms: null, active: true, slot: 2, reserve: true }];
    }
  }
  return all;
}

const sysTun: {
  enabled: boolean;
  port: number;
  tun_name: string;
  main2_enabled: boolean;
  port2: number;
  tun_slot: 1 | 2;
  chains_slot: 1 | 2;
} = {
  enabled: SYSTUN !== "off" && SYSTUN !== "none",
  port: 1888,
  tun_name: "v2s-system",
  main2_enabled: false,
  port2: 1889,
  tun_slot: 1,
  chains_slot: 1,
};
const mainSlotM = (c?: Chain | null): 0 | 1 | 2 => (!c?.system_tun ? 0 : c.main_slot === 2 ? 2 : 1);
const mainChainM = (slot: 1 | 2 = 1) => chains.find((x) => mainSlotM(x) === slot);
const tunMainM = () => (sysTun.main2_enabled && sysTun.tun_slot === 2 ? mainChainM(2) : undefined) ?? mainChainM(1);
const chainsMainM = () => (sysTun.main2_enabled && sysTun.chains_slot === 2 ? mainChainM(2) : undefined) ?? mainChainM(1);
const chainsMainPortM = () => (sysTun.main2_enabled && sysTun.chains_slot === 2 ? sysTun.port2 : sysTun.port);
function makeMain2Chain(): MChain {
  return {
    id: "chain-0b", name: "Главный узел 2", owner: "", enabled: true, state: "up", system_tun: true, main_slot: 2, tun_bypass: true,
    local_socks: sysTun.port2, local_http: null, exit_ip: "116.203.44.9", exit_country: "DE", units: [],
    hops: [makeHop(0, { kind: "proxy", ref: "n-de-fra" }, { status: "ok", ping_ms: 52, auto: true, sets: ["all:vless"] })],
  };
}
const SYSTUN_LOCKED = "Главный узел удалить нельзя - выключите его в настройках (⚙ «Главный узел — TUN на всю систему»)";
const SYSTUN2_LOCKED = "Главный узел 2 нельзя удалить — выключите его в настройках (⚙)";
// the direct set of the main node ("Главный узел - прямые"): members + the imitated direct probe
const NO_DIRECT = "нет узлов, работающих напрямую";
const DIRECT_FEW = "в наборе прямых только один рабочий узел - у главного узла нет резерва";
/** what the imitated probe finds working directly: sid -> ms */
const DIRECT_ALIVE: Record<string, number> = { "n-nl-ams1": 44, "n-de-fra": 61, "n-nl-ams2": 187, "n-lv-rix": 95 };
type MDirect = { sid: string; mode: "auto" | "manual"; ok: boolean | null; ms: number | null; checked: string | null };
const T0 = "2026-11-16T15:40:00+03:00";
let directSet: MDirect[] = DIRECT === "empty" ? [] : DIRECT === "one"
  ? [{ sid: "n-nl-ams1", mode: "auto", ok: true, ms: 44, checked: T0 }, { sid: "n-kz-ala", mode: "manual", ok: false, ms: null, checked: T0 }]
  : [
    { sid: "n-nl-ams1", mode: "auto", ok: true, ms: 44, checked: T0 },
    { sid: "n-de-fra", mode: "auto", ok: true, ms: 61, checked: T0 },
    { sid: "n-kz-ala", mode: "manual", ok: null, ms: null, checked: null },
  ];
let directChecked: string | null = DIRECT === "empty" ? null : T0;
let directProbing = false;
function directOut(): DirectSet {
  const nodes: DirectSetNode[] = directSet.map((d) => {
    const n = NODES.find((x) => x.id === d.sid);
    return { sid: d.sid, name: n?.name ?? d.sid, host: n?.host ?? "", port: 443, mode: d.mode, ok: d.ok, ms: d.ms, checked: d.checked };
  });
  const alive = nodes.filter((n) => n.ok === true).length;
  const live = alive + nodes.filter((n) => n.ok === null).length;
  return { nodes, probing: directProbing, checked: directChecked, alive, warning: nodes.length && live < 2 ? DIRECT_FEW : "", error: nodes.length ? "" : NO_DIRECT };
}
const directCands = () =>
  NODES.filter((n) => n.proto === "vless" && !directSet.some((d) => d.sid === n.id)).map((n) => ({ sid: n.id, name: n.name, host: n.host ?? "", port: 443 }));
function directProbe() {
  if (directProbing) return;
  directProbing = true;
  setTimeout(() => {
    const now = new Date().toISOString();
    const vless = NODES.filter((n) => n.proto === "vless").map((n) => n.id);
    directSet = directSet.filter((d) => vless.includes(d.sid) && (d.mode === "manual" || d.sid in DIRECT_ALIVE));
    for (const sid of vless) if (sid in DIRECT_ALIVE && !directSet.some((d) => d.sid === sid)) directSet.push({ sid, mode: "auto", ok: true, ms: null, checked: now });
    directSet = directSet.map((d) => ({ ...d, ok: d.sid in DIRECT_ALIVE, ms: DIRECT_ALIVE[d.sid] ?? null, checked: now }));
    directChecked = now;
    directProbing = false;
  }, PROBE_MS);
}

function sysTunOut(): SystemTun {
  const c1 = mainChainM(1);
  const c2 = sysTun.main2_enabled ? mainChainM(2) : undefined;
  const tunC = tunMainM();
  const chC = chainsMainM();
  return {
    ...sysTun,
    chain: c1?.id ?? null,
    chain2: c2?.id ?? null,
    tun_chain: tunC?.id ?? null,
    chains_chain: chC?.id ?? null,
    admin: true,
    state: c1?.state ?? null,
    state2: c2?.state ?? null,
    port_min: 1024,
    port_max: 55535,
    direct_set: directOut(),
    direct_candidates: directCands(),
    direct: [
      ...(c1 ? [{ kind: "main", id: c1.id, name: c1.name, socket: sysTun.port, ips: [] as string[] }] : []),
      ...(c2 ? [{ kind: "main", id: c2.id, name: c2.name, socket: sysTun.port2, ips: [] as string[] }] : []),
      ...chains.filter((x) => x.tun_bypass && !x.system_tun).map((x) => ({ kind: "chain", id: x.id, name: x.name, socket: x.local_socks, ips: [] as string[] })),
      ...NODES.filter((n) => n.tun_bypass).map((n) => ({ kind: "node", id: n.id, name: n.name, socket: n.port ?? null, ips: [] as string[] })),
    ],
    current: c1?.hops[0] ? { sid: c1.hops[0].ref, name: c1.hops[0].label } : null,
    current2: c2?.hops[0] ? { sid: c2.hops[0].ref, name: c2.hops[0].label } : null,
  };
}
function sysTunPort(port: number, slot: 1 | 2 = 1, otherPort?: number) {
  if (!Number.isInteger(port) || port < 1024 || port > 55535) throw new ApiError(422, "Служебный сокет главного узла: целое число 1024–55535");
  if (slot === 1 && port === sysTun.port) return;
  if (slot === 2 && port === sysTun.port2) return;
  if (slot === 2 && port === (otherPort ?? sysTun.port)) throw new ApiError(409, "Порт Главного узла 2 совпадает с портом Главного узла 1");
  if (slot === 1 && sysTun.main2_enabled && port === (otherPort ?? sysTun.port2)) throw new ApiError(409, "Порт Главного узла 1 совпадает с портом Главного узла 2");
  const pair = [port, port + 10000];
  if (pair.includes(9910)) throw new ApiError(409, "Порт 9910 занят Telegram-прокси");
  const n = NODES.find((x) => x.port && (pair.includes(x.port) || pair.includes(x.port + 10000)));
  if (n) throw new ApiError(409, `Порт ${port} занят узлом «${n.name}» (:${n.port})`);
  const c = chains.find((x) => !x.system_tun && x.local_socks && (pair.includes(x.local_socks) || pair.includes(x.local_socks + 10000)));
  if (c) throw new ApiError(409, `Порт ${port} занят цепочкой «${c.name}»`);
}

let chains: MChain[] = [];
chains = initial();
initDonors();

/** ?donor=: the donor of the demo (the level is dead - its donor carries it) */
function initDonors() {
  const v = params.get("donor");
  if (v === null) return;
  const [cid, hop, sid, from] = v.includes(":") ? v.split(":") : ["chain-0", "0"];
  const c = chains.find((x) => x.id === cid);
  const hi = Number(hop) || 0;
  if (!c?.hops[hi]) return;
  const ps = sid || "n-lv-rix";
  const f = (from ? chains.find((x) => x.id === from) : undefined)
    ?? chains.find((x) => x.id !== cid && !x.system_tun && !x.reserve_node && x.hops.some((h) => h.ref === ps))
    ?? chains.find((x) => x.id === "chain-2");
  donors.push({ cid, hop: hi, unit: null, sid: ps, from: f?.id ?? "chain-2", fromHop: Math.max(0, f?.hops.findIndex((h) => h.ref === ps) ?? 0),
    mode: params.get("donorvia") === "1" ? "via" : "member", since: "2026-11-18T12:00:00+03:00" });
  deadLevels.add(`${cid}:${hi}`);
  c.hops[hi].status = "dead";
  c.hops[hi].ping_ms = null;
}

/** donors stand only at the main node and the reserve chains that are on, and only with settings "donor_nodes" on */
const recipient = (c?: Chain | null) => !!c && (!!c.system_tun || !!c.reserve_node);
function activeDonors(): MDonor[] {
  if (!donorNodes) return [];
  return donors.filter((d) => {
    const c = chains.find((x) => x.id === d.cid);
    const k = slotOfM(c);
    return recipient(c) && (!k || slotOn(k));
  });
}
function donorRow(d: MDonor, inUse: boolean | null): DonorRow {
  const n = NODES.find((x) => x.id === d.sid);
  const f = chains.find((x) => x.id === d.from);
  return { key: d.unit ? `u:${d.unit}` : String(d.hop), hop: d.hop, unit: d.unit, sid: d.sid, label: n?.name ?? d.sid, type: n?.proto ?? null,
    country: n?.country ?? null, flag: null, from_chain: d.from, from_name: f?.name ?? d.from, from_hop: d.fromHop, mode: d.mode, since: d.since,
    status: "ok", ping_ms: 90, in_use: inUse };
}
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
/** Chain.via_main as server.systun_via: the main node on (a non-empty direct set), the chain not "↗ мимо TUN" /
 * "Прямой режим", its hop 1 node not a hop of the main node and without its own "tun_bypass"; a mere member of the
 * direct set is NOT direct (17.11.2026: only the main node's own hops go out directly - On-Bridge chains on a direct
 * set bridge go through the main node); a node riding another chain - that chain decides. */
function viaMain(c: MChain, seen: string[] = []): Chain["via_main"] {
  const m = chainsMainM();
  if (!sysTun.enabled || !m || !directSet.length || c.system_tun || c.tun_bypass || seen.includes(c.id)) return null;
  const sid = c.hops[0]?.ref;
  if (!sid || isCarrierRefM(sid)) return null;
  const node = NODES.find((n) => n.id === sid);
  if (!node) return null;
  if (node.rides && node.rides !== c.id) {
    const other = chains.find((x) => x.id === node.rides);
    const v = other ? viaMain(other, [...seen, c.id]) : null;
    return v ? { ...v, through: other!.id } : null;
  }
  if (node.tun_bypass || m.hops.some((h) => h.ref === sid)) return null;
  const h = m.hops[0];
  return {
    chain: m.id, name: m.name, port: chainsMainPortM(), state: m.state, exit_ip: m.exit_ip, exit_country: m.exit_country,
    ping_ms: h?.ping_ms ?? null, error: null, tun: "running", current: h ? { sid: h.ref, name: h.label } : null,
    entry: { sid, name: node.name }, through: null,
  };
}

/** chains_model.parallel_main: any chain but the main node (18.11.2026); its own value wins, no value - settings
 * "parallel_main_default" for a service On-Bridge chain, off for an ordinary one. */
function parOf(c: MChain): boolean {
  if (c.system_tun) return false;
  if (typeof c.parallel_main === "boolean") return c.parallel_main;
  return !!c.service && parDefault;
}

/** chains_model.exit_route: the exit is the socket of a node that is the node hop of another chain (its On-Bridge chain
 * - the clone of a service chain, chain-29 "Discord · USA_SOCKS-1" live) - that chain carries the node */
function routeOf(c: MChain): MChain | undefined {
  const last = c.hops[c.hops.length - 1];
  if (c.hops.length < 2 || !last?.socket || last.node_hop || c.system_tun) return undefined;
  return chains
    .filter((x) => x.id !== c.id && !x.system_tun && x.hops.some((h) => h.index >= 1 && h.node_hop && h.ref === last.ref))
    .sort((a, b) => Number(!!b.service) - Number(!!a.service))[0];
}

/** Chain.par_route.bridge (server.route_json): the current bridge of the chain that carries the exit node. */
function routeBridge(r: MChain): NonNullable<Chain["par_route"]>["bridge"] {
  const h0 = r.hops[0];
  if (!h0 || h0.kind !== "proxy") return null;
  const unit = r.units.length > 1 ? (r.units.find((u) => u.active) ?? r.units.find((u) => u.main)) : undefined;
  const h = unit && !unit.main ? unitHopOf(r, unit) : h0;
  const n = NODES.find((x) => x.id === h.ref);
  return {
    sid: h.ref, label: n?.name ?? h.label, type: n?.proto ?? null, country: n?.country ?? null,
    status: unit ? (unit.status === "ok" ? "ok" : unit.status === "kill" || unit.status === "down" ? "dead" : "unknown") : h0.status,
    ping_ms: unit ? (unit.status === "ok" ? (unit.ping_ms ?? null) : null) : h0.ping_ms,
    unit_id: unit?.id ?? null, units: r.units.length > 1 ? r.units.length : 0, parallel: (h.parallel ?? []).map((p) => p.label),
  };
}

/** Chain.parallel_paths ("Главный ∥ мост"): main node -> exit node and bridge -> exit node, each alive or not. */
function parallelPaths(c: MChain): Chain["parallel_paths"] {
  const m = chainsMainM();
  const h0 = c.hops[0];
  const mainUp = !!m && m.state === "up" && PAR_DEAD !== "main";
  const bridgeUp = c.state === "up" && h0?.status !== "dead" && PAR_DEAD !== "bridge";
  const unit = c.units.find((u) => u.active) ?? c.units.find((u) => u.main);
  return {
    main: { alive: mainUp, ms: mainUp ? (m?.hops[0]?.ping_ms ?? null) : null },
    bridge: { alive: bridgeUp, ms: bridgeUp ? (h0?.ping_ms ?? null) : null, ...(unit ? { unit_id: unit.id } : {}) },
  };
}

/** Chain.dup_vps ("Дублирование через VPS"): the mock VPS settings + udp_dup stats while the chain is up. */
function dupVps(c: MChain): Chain["dup_vps"] {
  const on = !!c.dup_on && DUP_READY && !!c.service;
  const up = on && c.state === "up";
  const ms = c.hops[0]?.ping_ms ?? 50;
  return {
    enabled: on, ready: DUP_READY, problems: DUP_READY ? [] : [...DUP_PROBLEMS], running: on ? up : null, error: null,
    stats: up ? {
      listen: "127.0.0.1:51999", remote: "203.0.113.10:59401", uptime_s: 60, from_wg: 240, to_wg: 218, unique_replies: 218, dropped_no_path: 0, alive: 2,
      paths: [{ name: "p1:127.0.0.1:1888", alive: true, rtt_ms: ms }, { name: "p2:127.0.0.1:2004", alive: true, rtt_ms: ms + 23 }],
    } : null,
  };
}

/** ?hold=<sid,...> - those nodes are on the Watcher's stop-list (node_backoff; server: Hop.watcher_hold) */
const HOLD = new Set((params.get("hold") ?? "").split(",").filter(Boolean));
const holdOf = (sid?: string | null) => (sid && HOLD.has(sid) ? "узел в стоп-листе Watcher" : null);

function out(c: MChain): Chain {
  const plevels = defaultLevels(c);
  const rsts = { 1: rsvStatus(c, 1), 2: rsvStatus(c, 2) };
  const rcs = { 1: rsvChain(1), 2: rsvChain(2) };
  /** "@reserve" / "@reserve2": that reserve chain's live state (slot 2 off - stored, not active) */
  const rsvLive = (p: ParallelNode): ParallelNode => {
    const k = sidSlotM(p.sid);
    if (!k) return p;
    const rc = rcs[k];
    return { ...p, ...rsts[k], slot: k, reserve: true, chain: rc?.id ?? null, port: rc?.local_socks ?? null, country: rc?.exit_country ?? null,
      ...(k === 2 && !reserve2On ? { active: false } : {}) };
  };
  const myDonors = activeDonors().filter((d) => d.cid === c.id);
  const o = clone(c) as Chain;
  o.hops.forEach((h) => {
    h.watcher_hold = h.kind === "proxy" ? holdOf(h.ref) : null;
    const node = NODES.find((n) => n.id === h.ref);
    const other = node?.rides && node.rides !== c.id ? chains.find((x) => x.id === node.rides) : undefined;
    h.nested = other ? { id: other.id, name: other.name, text: other.hops.map((x) => x.label).join(" → ") } : null;
    h.role = h.index === o.hops.length - 1 ? "выход" : `bridge${h.index + 1}`;
    if (c.units.length > 1 && h.index > 0) h.lock_reason = "звенья 2..N фиксированы при сабцепочках";
    const base = parBase(c, h);
    h.parallel = (h.parallel ?? []).map((p) => {
      const sets = (p.sets ?? []).filter((id) => !!setById(id));
      const set_names = sets.map((id) => setById(id)?.name ?? id);
      return rsvLive({
        ...p,
        active: !base,
        watcher_hold: isRsvM(p.sid) ? null : holdOf(p.sid),
        ...(sets.length ? { sets, set_names } : { sets: [], set_names: [] }),
      });
    });
    if (!h.parallel.length && plevels.has(h.index)) h.parallel = (plevels.get(h.index) ?? []).map((sid) => rsvLive({ ...parNode(sid), pool: true, active: !base }));
    h.parallel_problem = base || (h.parallel.length >= MAX_PARALLEL ? PAR_FULL : null);
    // priority failover (18.11.2026): the hop carries its level while it answers, else the first live reserve in order
    const known = c.state === "up" && !base && h.parallel.length > 0;
    let carrier = !known ? null : h.status !== "dead" ? 0 : h.parallel.findIndex((p) => p.active !== false && p.status === "ok") + 1;
    // "Донор прокси вне очереди": the last of the ladder - carries the level only while the hop and every reserve are dead
    const dn = myDonors.find((d) => d.hop === h.index && !d.unit);
    if (dn) {
      const dead = c.state === "up" && h.status === "dead" && !h.parallel.some((p) => p.active !== false && p.status === "ok");
      h.donor = donorRow(dn, c.state === "up" ? dead : null);
      if (dead) carrier = h.parallel.length + 1;
    } else h.donor = null;
    h.par_carrier = h.parallel.length || dn ? carrier : null;
    h.parallel.forEach((p, j) => { p.in_use = carrier == null ? null : carrier === j + 1; });
  });
  o.par_reserve = o.hops.flatMap((h) => [
    ...(h.parallel ?? []).filter((p) => p.in_use === true).map((p) => ({ index: h.index, sid: p.sid, label: p.label, country: p.country ?? null, flag: p.flag ?? null })),
    ...(h.donor?.in_use ? [{ index: h.index, sid: h.donor.sid, label: h.donor.label, country: h.donor.country ?? null, flag: null, donor: true }] : []),
  ]);
  o.donors = o.hops.flatMap((h) => (h.donor ? [h.donor] : []));
  o.lent = activeDonors().filter((d) => d.from === c.id).map((d): LentRow => {
    const to = chains.find((x) => x.id === d.cid);
    return { hop: d.fromHop, sid: d.sid, to_chain: d.cid, to_name: to?.name ?? d.cid, to_hop: d.hop, to_unit: d.unit,
      in_use: to?.state === "up" ? to.hops[d.hop]?.status === "dead" : null };
  });
  o.reserve_slot = slotOfM(c) || null;
  o.main_slot = mainSlotM(c) || null;
  if (mainSlotM(c) === 2) o.enabled = sysTun.main2_enabled;
  if (slotOfM(c) === 2) o.enabled = slotOn(2);
  const exitRsv = o.par_reserve.find((r) => r.index === o.hops.length - 1);
  if (exitRsv?.country && o.exit_ip) o.exit_country = exitRsv.country;
  o.apps = clone(apps[c.id] ?? []);
  const bridgeless = !!c.service && isCarrierRefM(c.hops[0]?.ref);
  o.bridgeless = bridgeless;
  if (bridgeless && o.hops[0]) {
    const cref = o.hops[0].ref;
    o.hops[0].carrier = cref;
    o.hops[0].label = carrierLabelM(cref);
    o.hops[0].type = cref === MAIN_CARRIER ? "tun" : "chain";
    o.hops[0].port = carrierPortM(cref);
  }
  const par = parOf(c);
  const bridgelessMain = bridgeless && o.hops[0]?.ref === MAIN_CARRIER;
  o.via_main = par || bridgelessMain ? null : viaMain(c);
  o.tun_bypass = bridgelessMain ? false : !!c.tun_bypass || par; // chains_model.tun_bypass: the mode keeps the chain direct
  o.telegram_proxy = !!c.telegram_proxy;
  o.through_main = bridgelessMain ? sysTun.enabled : !c.system_tun && sysTun.enabled && !o.tun_bypass && !par;
  o.through_main_blockers = [];
  o.parallel_main = par;
  o.parallel_main_source = typeof c.parallel_main === "boolean" ? "chain" : "default";
  const route = routeOf(c);
  const routePar = !!route && parOf(route);
  o.exit_node = c.hops.some((h) => h.node_hop) || !!route;
  o.par_route = route ? { id: route.id, name: route.name, parallel: routePar, bridge: routeBridge(route) } : null;
  // a socket exit riding its On-Bridge chain: the paths of THAT chain's front; any other chain with parallel_main (1-hop, multi-hop, On-Bridge) gets its own parallelPaths
  o.parallel_paths = !o.parallel_main || bridgelessMain ? null : route ? (routePar ? parallelPaths(route) : null) : parallelPaths(c);
  o.dup_vps = dupVps(c);
  o.has_subchains = c.units.length > 1;
  delete (o as Partial<MChain>).dup_on;
  delete (o as Partial<MChain>).saved_bridge;
  o.can_add_left = c.service ? "служебная цепочка On-Bridge: меняется из Обзора" : c.units.length > 1 ? "у цепочки есть сабцепочки" : c.hops.length >= 8 ? "В цепочке не больше 8 звеньев" : null;
  o.can_add_right = c.service ? "служебная цепочка On-Bridge: меняется из Обзора" : c.hops.length >= 8 ? "В цепочке не больше 8 звеньев" : null;
  o.bridge = bridgeInfo(c);
  o.units = c.units.length > 1 ? o.units : [];
  // "Резервный узел" of hop 1 per unit (18.11.2026): the main unit - hop 1 of the chain, a sub - its own hop 1
  o.units?.forEach((u) => {
    const h = u.main ? o.hops[0] : unitHopOf(c, u);
    const base = h ? parBase(c, h) : "";
    u.parallel = clone(h?.parallel ?? []).map((p) => rsvLive({ ...p, active: !base, watcher_hold: isRsvM(p.sid) ? null : holdOf(p.sid) }));
    u.watcher_hold = holdOf(u.ref);
    u.parallel_problem = base || ((u.parallel?.length ?? 0) >= MAX_PARALLEL ? PAR_FULL : null);
  });
  if (NULL_RT || MOD_DOWN) {
    o.state = null; o.exit_ip = null;
    o.hops.forEach((h) => { h.status = null; h.ping_ms = null; });
    o.units?.forEach((u) => { u.status = null; u.ping_ms = null; u.active = false; });
  }
  return o;
}

function emit(c: MChain) {
  if (NULL_RT || MOD_DOWN) return;
  const o = out(c);
  const ev: StatusEvent = {
    cid: c.id, state: c.state, exit_ip: c.exit_ip, exit_country: o.exit_country, par_reserve: o.par_reserve, donors: o.donors, lent: o.lent,
    hops: c.hops.map((h) => ({ index: h.index, status: h.status, ping_ms: h.ping_ms, donor: o.hops[h.index].donor ?? null,
      ...(h.parallel?.length || o.hops[h.index].donor ? { parallel: o.hops[h.index].parallel, par_carrier: o.hops[h.index].par_carrier } : {}) })),
    units: c.units.map((u) => ({ id: u.id, status: u.status, ping_ms: u.ping_ms, active: u.active })),
  };
  listeners.forEach((l) => l(ev));
}

function probe(c: MChain) {
  for (const h of c.hops) {
    if (c.state !== "up") { h.status = "unknown"; h.ping_ms = null; continue; }
    if (isCarrierRefM(h.ref)) {
      const target = h.ref === MAIN_CARRIER ? chainsMainM() : rsvChain(h.ref === RSV2 ? 2 : 1);
      h.status = target?.state === "up" ? "ok" : "dead";
      h.ping_ms = target?.state === "up" ? (target.hops[0]?.ping_ms ?? 45) : null;
      continue;
    }
    // ?rsvfail=<hop index>: that hop is reported dead (its level goes through a reserve - priority failover)
    if (params.get("rsvfail") === String(h.index)) { h.status = "dead"; h.ping_ms = null; continue; }
    // a level marked dead (?donor= / POST /api/sandbox/donor)
    if (deadLevels.has(`${c.id}:${h.index}`)) { h.status = "dead"; h.ping_ms = null; continue; }
    if (h.status === "dead" && Math.random() < 0.7) continue;
    const base = 40 + h.index * 55 + (h.type === "amneziawg" ? 120 : 0);
    const ms = Math.round(base + Math.random() * 90 + (Math.random() < 0.06 ? 350 : 0));
    h.ping_ms = ms;
    h.status = ms > 380 ? "slow" : "ok";
  }
  // the members of the parallel levels: their own probe (?rsvdead=<sid> - that one is reported dead)
  const subHops = c.units.filter((u) => !u.main).map((u) => unitHops[`${c.id}/${u.id}`]).filter((h): h is Hop => !!h);
  for (const h of [...c.hops, ...subHops]) for (const p of h.parallel ?? []) {
    if (isRsvM(p.sid)) continue;                       // its state is the reserve chain's (out)
    if (c.state !== "up") { p.status = "unknown"; p.ping_ms = null; continue; }
    if (params.get("rsvdead") === p.sid) { p.status = "dead"; p.ping_ms = null; continue; }
    p.status = "ok";
    p.ping_ms = Math.round(45 + h.index * 55 + Math.random() * 90);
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
  if (p.parallel) {                                     // the whole list of the hop's parallel reserve nodes
    const want = [...new Set(p.parallel)];
    if (want.length > MAX_PARALLEL) throw new ApiError(409, PAR_FULL);
    const keep = h.parallel;
    h.parallel = [];
    for (const sid of want) {
      const why = parCandidate(c, h, sid);
      if (why) { h.parallel = keep; throw new ApiError(409, why); }
      h.parallel.push(keep?.find((x) => x.sid === sid) ?? parNode(sid));
    }
    if (Object.keys(p).length === 1) return;
  }
  if (c.service && h.index === c.hops.length - 1) throw new ApiError(409, "служебная цепочка On-Bridge: меняется из Обзора");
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
  const { type: _t, ref: _r, parallel: _p, ...flags } = p;
  void _t; void _r; void _p;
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
    left: h.index > (c.service ? 1 : 0) ? null : "нельзя", right: h.index < (c.service ? c.hops.length - 2 : c.hops.length - 1) ? null : "нельзя",
    remove: c.service ? (h.index >= 1 && h.index < c.hops.length - 1 ? null : "нельзя") : (c.hops.length > 1 ? null : "нельзя"),
    sets_for: setsOut()
      .filter((s) => {
        if (c.service && h.index === c.hops.length - 1) return false;
        const types = s.types ?? [s.type];
        if (h.reserve) return types.some((t) => t === "wireguard" || t === "amneziawg");
        if (h.socket || h.index === 0) return types.length > 0;
        return types.every((t) => t !== "openvpn");
      })
      .map((s) => s.id),
    wg_conflicts: conflicts.map((x) => x.text),
    wg_conflict_items: conflicts,
  };
}

// ── failover sub-chains: hop 1 of every sub (chains_failover "hop" of a sub; 17.11.2026 the chain page shows a sub) ──
const unitHops: Record<string, Hop> = {};
const UNIT_SHARED = "звенья 2..N общие для всех единиц: они меняются у основной";

/** Hop 1 of sub `u` (made on first use: auto from the failover sets, ref - its bridge; follows u.ref). */
function unitHopOf(c: MChain, u: Unit): Hop {
  const k = `${c.id}/${u.id}`;
  const h = (unitHops[k] ??= makeHop(0, { kind: "proxy", ref: u.ref ?? "" }, { auto: true, sets: [...failoverSets] }));
  if (u.ref && h.ref !== u.ref) {
    const n = NODES.find((x) => x.id === u.ref);
    Object.assign(h, { ref: u.ref, label: n?.name ?? u.ref, country: n?.country ?? null, type: n?.proto ?? h.type });
  }
  return h;
}

/** The chain as unit `uid` sees it (GET /api/chains/{cid}/units/{uid}). */
function unitOut(c: MChain, uid: string): Chain {
  const u = c.units.find((x) => x.id === uid);
  if (!u) throw new ApiError(404, `нет единицы ${uid}`);
  const o = out(c);
  o.unit = uid;
  if (!u.main) {
    const h = clone(unitHopOf(c, u));
    o.hops[0] = { ...h, index: 0, role: o.hops[0]?.role, lock_reason: null, nested: null, watcher_hold: holdOf(h.ref),
      parallel: (h.parallel ?? []).map((p) => ({ ...p, watcher_hold: holdOf(p.sid) })) };
  }
  return o;
}

/** Run `fn` with hop 1 of sub `su` standing in place of hop 1 of the chain (server.Ctx(unit)), then write it back.
 * `fn` must not wait on timers (only microtasks): another request would see the swapped hop 1. */
async function inUnit<R>(c: MChain, su: Unit, fn: () => Promise<R> | R): Promise<R> {
  const main0 = c.hops[0];
  c.hops[0] = unitHopOf(c, su);
  try {
    return await fn();
  } finally {
    const h = (unitHops[`${c.id}/${su.id}`] = c.hops[0]);
    c.hops[0] = main0;
    su.ref = h.ref;
    su.bridge = h.label;
    exitOf(c);
  }
}

/** "★ сделать основной" (chains_failover.promote): hop 1 settings swap, the old main unit takes the sub's place. */
function promoteUnit(c: MChain, uid: string) {
  const k = c.units.findIndex((x) => x.id === uid);
  const mi = c.units.findIndex((x) => x.main);
  if (k < 0 || mi < 0) throw new ApiError(409, `нет сабцепочки ${uid}`);
  const sub = c.units[k], main = c.units[mi];
  if (sub.main) throw new ApiError(409, "эта единица уже основная");
  const subHop = unitHopOf(c, sub), mainHop = c.hops[0];
  c.hops[0] = { ...clone(subHop), id: mainHop.id, index: 0 };
  unitHops[`${c.id}/${main.id}`] = { ...clone(mainHop), id: `hop-${++hopSeq}`, index: 0 };
  delete unitHops[`${c.id}/${sub.id}`];
  sub.main = true;
  main.main = false;
  c.units[mi] = sub;
  c.units[k] = main;
  Object.assign(main, { ref: mainHop.ref, bridge: mainHop.label });
  Object.assign(sub, { ref: c.hops[0].ref, bridge: c.hops[0].label });
  if (main.active) { main.active = false; sub.active = true; }
  exitOf(c);
}

/** Dispatch one API request against the in-memory state. */
/** candidates?mode=parallel: the first item - "‖ Резервный узел" (the reserve chain) */
function rsvCand(c: MChain, h: Hop, k: Slot = 1) {
  const r = rsvChain(k);
  const sid = slotSidM(k);
  return { sid, id: sid, name: k === 2 ? "Резервный узел 2" : "Резервный узел", proto: "chain", country: r?.exit_country ?? null, host: "127.0.0.1", port: r?.local_socks ?? null,
    running: r ? r.state === "up" : null, chain: r?.id ?? null, state: r?.state ?? null, slot: k, reserve: true, problem: parCandidate(c, h, sid) || null };
}
/** the reserve rows of candidates?mode=parallel: "@reserve", then "@reserve2" while settings "reserve2" is on */
const rsvCands = (c: MChain, h: Hop) => [rsvCand(c, h, 1), ...(reserve2On ? [rsvCand(c, h, 2)] : [])];

/** ⚙ "Скорость обновлений" (API.md "Speed presets", vless2socks/chain_speed.py): the presets, max -> min. */
const SPEED_INSTANT = ["выход процесса xray / узла", "соединение отклонено (refused)", "смена сети / пробуждение"];
const SPEED_PRESETS = ([
  ["max", "Максимальная", 10, 10, 5, 10, 20, [5, 22], "5–22 %"],
  ["fast", "Быстрая", 20, 30, 5, 10, 20, [4, 20], "4–20 %"],
  ["eco", "Экономная", 30, 150, 10, 20, 30, [3, 18], "3–18 %"],
  ["min", "Минимальная", 60, 600, 30, 30, 60, [2, 16], "2–16 %"],
] as const).map(([id, label, probe, reserve, obs, front, watcher, cpu, cpuText]) => ({
  id, label, probe_every_s: probe, reserve_every_s: reserve, observatory_s: obs, observatory: `${obs}s`,
  front_observatory_s: front, front_observatory: `${front}s`, watcher_s: watcher, cpu_pct: [...cpu],
  summary: { detect_silent_s: probe + 28, detect_silent_min_s: 26, reserve_stale_s: reserve, observatory_exclusion_s: obs + 5,
    front_exclusion_s: front * 2 + 5, watcher_s: watcher, cpu_text: cpuText, instant: [...SPEED_INSTANT] },
}));
let speedPreset = "max";
let speedRunning = "max";                 // the preset the mock xrays "run" with
const speedStale = () => (speedPreset === speedRunning ? [] : chains.filter((c) => c.state === "up" || c.state === "starting").map((c) => c.id));
const speedOut = () => {
  const stale = speedStale();
  return { preset: speedPreset, default: "max", presets: clone(SPEED_PRESETS), pending_restart: stale.length > 0, stale };
};

export async function mockRequest(method: string, path: string, body?: unknown, delay = true): Promise<unknown> {
  // `delay` false: a nested call (inUnit) - no await while hop 1 of a sub stands in the chain
  if (delay) await new Promise((r) => setTimeout(r, 120 + Math.random() * 160));
  const b = (body ?? {}) as Record<string, unknown>;
  const seg = path.replace(/^\/api\//, "").split("?")[0].split("/").map(decodeURIComponent);
  if (method === "GET" && seg[0] === "state") {
    const s: AppState = {
      // "Резервный узел" off: its chain is stopped and hidden from the list (not deleted)
      // order: Main 1, Main 2 (while main2_enabled), "Резервный узел", "Резервный узел 2" (each only while on), the rest
      chains: [
        ...chains.filter((c) => mainSlotM(c) === 1),
        ...chains.filter((c) => mainSlotM(c) === 2 && sysTun.main2_enabled),
        ...chains.filter((c) => slotOfM(c) === 1 && slotOn(1)),
        ...chains.filter((c) => slotOfM(c) === 2 && slotOn(2)),
        ...chains.filter((c) => !c.system_tun && !c.reserve_node),
      ].map(out),
      nodes: clone(NODES), sets: setsOut(), failover_sets: [...failoverSets], system_tun: sysTunOut(), parallel_main_default: parDefault, parallel_nodes: parNodes, reserve_chain: rsvChain(1)?.id ?? null,
      reserve_chain2: slotOn(2) ? rsvChain(2)?.id ?? null : null, reserve2: { enabled: reserve2On, default_all: rsv2Default }, donor_nodes: donorNodes, tun_allow_tethering_adapters: tunTethering,
      meta: { sandbox: MODE === "sandbox", mock: true, mode: MODE, mod_up: !MOD_DOWN, max_hops: 8, max_subs: STD_SUBS, max_parallel: MAX_PARALLEL, hop_types: HOP_TYPES },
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
      chains.forEach((c) => c.hops.forEach((h) => {
        h.sets = (h.sets ?? []).filter((x) => x !== s.id);
        (h.parallel ?? []).forEach((p) => { if (p.sets) p.sets = p.sets.filter((x) => x !== s.id); });
      }));
      failoverSets = failoverSets.filter((x) => x !== s.id);
      return { ok: true, unbound_hops: n };
    }
  }
  if (seg[0] === "settings" && seg[1] === "chains_speed") {
    if (method === "PUT") {
      const id = String(b.preset ?? "");
      if (!SPEED_PRESETS.some((p) => p.id === id)) throw new ApiError(422, "preset: max / fast / eco / min");
      speedPreset = id;
    } else if (method === "POST" && seg[2] === "apply") {
      const restarted = speedStale();
      speedRunning = speedPreset;
      return { ...speedOut(), restarted };
    }
    return speedOut();
  }
  if (seg[0] === "settings" && seg[1] === "system_tun" && seg[2] === "direct") {
    if (method === "POST" && seg[3] === "refresh") directProbe();
    else if (method === "POST") {
      const sid = String(b.sid ?? "");
      const n = NODES.find((x) => x.id === sid);
      if (!n) throw new ApiError(400, sid ? `нет узла ${sid}` : "нужен sid узла");
      if (n.proto !== "vless") throw new ApiError(400, "в набор прямых добавляются только узлы VLESS");
      const cur = directSet.find((d) => d.sid === sid);
      if (cur) cur.mode = "manual";
      else directSet.push({ sid, mode: "manual", ok: null, ms: null, checked: null });
    } else if (method === "DELETE") {
      const sid = decodeURIComponent(seg[3] ?? "");
      if (!directSet.some((d) => d.sid === sid)) throw new ApiError(404, "узла нет в наборе прямых");
      directSet = directSet.filter((d) => d.sid !== sid);
    }
    return { direct_set: directOut(), direct_candidates: directCands() };
  }
  if (seg[0] === "settings" && seg[1] === "system_tun") {
    if (method === "PUT") {
      const keys = ["enabled", "port", "tun_name", "main2_enabled", "port2", "tun_slot", "chains_slot"];
      if (!keys.some((k) => k in b)) throw new ApiError(422, "нужно enabled, port, main2_enabled, port2, tun_slot или chains_slot");
      if ("enabled" in b && typeof b.enabled !== "boolean") throw new ApiError(422, "enabled: true или false");
      if ("main2_enabled" in b && typeof b.main2_enabled !== "boolean") throw new ApiError(422, "main2_enabled: true или false");
      if ("tun_slot" in b && b.tun_slot !== 1 && b.tun_slot !== 2) throw new ApiError(422, "tun_slot: 1 или 2");
      if ("chains_slot" in b && b.chains_slot !== 1 && b.chains_slot !== 2) throw new ApiError(422, "chains_slot: 1 или 2");
      const nextMain2 = typeof b.main2_enabled === "boolean" ? b.main2_enabled : sysTun.main2_enabled;
      if ((b.tun_slot === 2 || b.chains_slot === 2) && !nextMain2) throw new ApiError(409, "Сначала включите Главный узел 2");
      const nextPort = "port" in b ? Number(b.port) : sysTun.port;
      const nextPort2 = "port2" in b ? Number(b.port2) : sysTun.port2;
      if ("port" in b) sysTunPort(nextPort, 1, nextPort2);
      if ("port2" in b) sysTunPort(nextPort2, 2, nextPort);
      sysTun.port = nextPort;
      sysTun.port2 = nextPort2;
      if (typeof b.enabled === "boolean") sysTun.enabled = b.enabled;
      if (typeof b.tun_name === "string" && b.tun_name.trim()) sysTun.tun_name = b.tun_name.trim();
      sysTun.main2_enabled = nextMain2;
      if (!nextMain2) {
        sysTun.tun_slot = 1;
        sysTun.chains_slot = 1;
      } else {
        if (b.tun_slot === 1 || b.tun_slot === 2) sysTun.tun_slot = b.tun_slot;
        if (b.chains_slot === 1 || b.chains_slot === 2) sysTun.chains_slot = b.chains_slot;
      }
      const c1 = mainChainM(1);
      if (c1) {
        // the switch only puts the TUN on / off: the warm chain is never stopped / restarted (17.11.2026)
        c1.local_socks = sysTun.port;
        c1.enabled = sysTun.enabled;
      }
      let c2 = mainChainM(2);
      if (sysTun.main2_enabled) {
        if (!c2) {
          c2 = makeMain2Chain();
          const idx1 = chains.findIndex((x) => mainSlotM(x) === 1);
          chains.splice(idx1 >= 0 ? idx1 + 1 : 0, 0, c2);
        }
        c2.local_socks = sysTun.port2;
        c2.enabled = true;
        c2.state = "up";
      } else if (c2) {
        c2.enabled = false;
      }
    }
    return sysTunOut();
  }
  if (seg[0] === "settings" && seg[1] === "parallel_main_default") {
    if (method === "PUT") {
      if (typeof b.enabled !== "boolean") throw new ApiError(422, "enabled: true или false");
      parDefault = b.enabled;
    }
    return { enabled: parDefault };
  }
  // /api/reserve?n=1|2 (no n - 1; the body "n" of apply when the query has none)
  const slotQ = (): Slot => {
    const raw = new URLSearchParams(path.split("?")[1] ?? "").get("n") ?? (b.n != null ? String(b.n) : "1");
    if (raw !== "1" && raw !== "2") throw new ApiError(422, "n: 1 или 2");
    return raw === "2" ? 2 : 1;
  };
  if (seg[0] === "reserve" && seg.length === 1) {
    const n = slotQ();
    if (method === "PUT") {
      if ("nodes" in b || "auto" in b) throw new ApiError(422, "пул заменён цепочкой: только default_all");
      if (typeof b.default_all !== "boolean") throw new ApiError(422, "default_all: true или false");
      if (n === 1) rsvDefault = b.default_all;
      else rsv2Default = b.default_all;
      chains.filter((c) => c.state === "up").forEach((c) => emit(c));
    }
    return reserveOut(n);
  }
  if (seg[0] === "reserve" && seg[1] === "apply" && (method === "POST" || method === "DELETE")) {
    const n = slotQ();
    const RSV = slotSidM(n);                           // the sid of this slot (shadows "@reserve" here)
    const c = find(String(b.cid ?? ""));
    const idx = b.hop;
    const uid = typeof b.unit === "string" && b.unit ? b.unit : null;
    if (idx != null && (typeof idx !== "number" || !c.hops[idx])) throw new ApiError(404, `нет звена ${String(idx)}`);
    if (slotOfM(c) === n) throw new ApiError(409, n === 2 ? RSV2_SELF : RSV_SELF);
    if (method === "POST" && !parNodes) throw new ApiError(409, PAR_OFF);
    if (method === "POST" && !rsvChain(n)) throw new ApiError(409, n === 2 ? RSV2_NONE : RSV_NONE);
    if (method === "POST" && n === 2 && !reserve2On) throw new ApiError(409, RSV2_OFF);
    const applied: number[] = [];
    const skipped: { hop: number; reason: string }[] = [];
    if (uid) {
      const su = c.units.find((u) => u.id === uid && !u.main);
      if (!su) throw new ApiError(404, `нет сабцепочки ${uid}`);
      const uh = unitHopOf(c, su);
      if (method === "POST") {
        const why = (uh.parallel ?? []).length >= MAX_PARALLEL ? PAR_FULL : parCandidate(c, uh, RSV);
        if (why) throw new ApiError(409, why);
        uh.parallel = [...(uh.parallel ?? []), parNode(RSV)];
      } else uh.parallel = (uh.parallel ?? []).filter((p) => p.sid !== RSV);
      applied.push(0);
    } else {
      for (const h of idx != null ? [c.hops[idx as number]] : c.hops) {
        if (method === "DELETE") {
          if ((h.parallel ?? []).some((p) => p.sid === RSV)) { h.parallel = (h.parallel ?? []).filter((p) => p.sid !== RSV); applied.push(h.index); }
          continue;
        }
        const why = (h.parallel ?? []).length >= MAX_PARALLEL ? PAR_FULL : parCandidate(c, h, RSV);
        if (why) { skipped.push({ hop: h.index, reason: why }); continue; }
        h.parallel = [...(h.parallel ?? []), parNode(RSV)];
        applied.push(h.index);
      }
      if (idx != null && method === "POST" && skipped.length) throw new ApiError(409, skipped[0].reason);
    }
    if (c.state === "up") { probe(c); emit(c); }
    return { ok: true, applied, skipped, reserve: reserveOut(n) };
  }
  if (seg[0] === "settings" && seg[1] === "parallel_nodes") {
    if (method === "PUT") {
      if (typeof b.enabled !== "boolean") throw new ApiError(422, "enabled: true или false");
      parNodes = b.enabled;
      // on: the reserve chain is created at the first enabling and started; off: stopped and hidden (kept)
      let r = rsvChain();
      if (parNodes && !r) { r = makeReserveChain(); r.state = "down"; chains.push(r); startChain(r); }
      else if (parNodes && r && r.state !== "up" && r.state !== "starting") startChain(r);
      else if (!parNodes && r) { r.state = "down"; r.hops.forEach((h) => { h.status = "unknown"; h.ping_ms = null; }); }
      followReserve2();
    }
    return { enabled: parNodes };
  }
  if (seg[0] === "settings" && seg[1] === "reserve2") {
    if (method === "PUT") {
      if (typeof b.enabled !== "boolean") throw new ApiError(422, "enabled: true или false");
      setReserve2(b.enabled);
    }
    return { enabled: reserve2On };
  }
  if (seg[0] === "settings" && seg[1] === "donor_nodes") {
    if (method === "PUT") {
      if (typeof b.enabled !== "boolean") throw new ApiError(422, "enabled: true или false");
      donorNodes = b.enabled;
      chains.filter((c) => c.state === "up").forEach((c) => emit(c));
    }
    return { enabled: donorNodes };
  }
  if (seg[0] === "settings" && seg[1] === "tun_allow_tethering_adapters") {
    if (method === "PUT") {
      if (typeof b.enabled !== "boolean") throw new ApiError(422, "enabled: true или false");
      tunTethering = b.enabled;
    }
    return { enabled: tunTethering };
  }
  if (seg[0] === "donors" && method === "GET") {
    const rows = chains.flatMap((c) => (out(c).donors ?? []).map((d) => ({ ...d, cid: c.id, name: c.name })));
    return { enabled: donorNodes, hold_s: 6, release_s: 60, rows };
  }
  if (seg[0] === "sandbox" && seg[1] === "reset" && method === "POST") {
    tunTethering = false;
    return { ok: true };
  }
  if (seg[0] === "sandbox" && seg[1] === "donor" && method === "POST") return sandboxDonor(b);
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
    if (q.get("mode") === "parallel" && cc) {
      // ?unit=<sub>: the reserve list of that unit's own hop 1 (its bridge and the other units' bridges are taken)
      const su = q.get("unit") ? cc.units.find((x) => x.id === q.get("unit") && !x.main) : undefined;
      if (su && idx === 0) {
        const uh = unitHopOf(cc, su);
        return [...rsvCands(cc, uh), ...NODES.map((n) => {
          let why = parCandidate(cc, uh, n.id);
          if (!why && cc.units.some((u) => u.id !== su.id && u.ref === n.id)) why = cc.units.find((u) => u.ref === n.id)?.main ? "уже мост основной единицы этой цепочки" : "уже мост сабцепочки этой цепочки";
          if (why === "уже мост сабцепочки этой цепочки" && n.id === su.ref) why = "это сам узел звена";
          return { ...clone(n), problem: why || null };
        })];
      }
      const ph = cc.hops[idx];
      if (!ph) throw new ApiError(404, `нет звена ${idx}`);
      return [...rsvCands(cc, ph), ...NODES.map((n) => ({ ...clone(n), problem: parCandidate(cc, ph, n.id) || null }))];
    }
    const mode = q.get("mode");
    return NODES.map((n) => {
      let problem: string | null = null;
      if (cc?.service && mode === "insert" && (idx < 1 || idx >= cc.hops.length)) problem = "служебная цепочка On-Bridge: меняется из Обзора";
      else if (cc?.service && mode === "replace" && idx === cc.hops.length - 1) problem = "служебная цепочка On-Bridge: меняется из Обзора";
      else if (cc?.service && n.id === cc.service_node) problem = "это выходной узел On-Bridge";
      else if (cc?.hops.some((h, i) => h.ref === n.id && !(mode === "replace" && i === idx))) problem = "уже есть в этой цепочке";
      else if (cc && n.rides && n.rides === cc.id) problem = "сам едет по этой цепочке";
      else if (idx === 0 && n.proto === "amneziawg") problem = "AmneziaWG не может быть bridge1";
      return { ...clone(n), problem };
    });
  }
  const c = find(seg[1]);
  if (seg.length === 2 && method === "DELETE") {
    if (mainSlotM(c) === 2) throw new ApiError(409, SYSTUN2_LOCKED);
    if (c.system_tun) throw new ApiError(409, SYSTUN_LOCKED);
    if (slotOfM(c) === 2) throw new ApiError(409, RSV2_LOCKED);
    if (c.reserve_node) throw new ApiError(409, "Резервный узел удалить нельзя - выключите его в настройках (⚙ «Резервный узел»)");
    chains = chains.filter((x) => x !== c);
    return { ok: true };
  }
  if (seg.length === 2 && method === "PATCH") {
    if (typeof b.enabled === "boolean" && slotOfM(c) === 2) setReserve2(b.enabled);   // = PUT /api/settings/reserve2
    else if (typeof b.enabled === "boolean" && mainSlotM(c) === 2) {
      c.enabled = b.enabled;
      sysTun.main2_enabled = b.enabled;
      if (!b.enabled) { sysTun.tun_slot = 1; sysTun.chains_slot = 1; }
    } else if (typeof b.enabled === "boolean") {
      c.enabled = b.enabled;
      if (c.system_tun) sysTun.enabled = b.enabled;     // the main node: its switch IS the setting (server.patch_chain)
    }
    // a reserve chain about to ride the main node while the main node reaches it: 409 (chains_model._main_reach_problem)
    if (slotOfM(c) && (b.parallel_main === true || b.tun_bypass === false || b.through_main === true)) {
      const why = mainReachM(c);
      if (why) throw new ApiError(409, why);
    }
    const ensureMainUp = (actions: string[]) => {
      if (!sysTun.enabled) {
        sysTun.enabled = true;
        actions.push("включён Главный узел (System TUN)");
      }
      let m = chains.find((x) => x.system_tun);
      if (!m) {
        m = {
          id: "chain-0", name: "Главный узел", owner: "", enabled: true, state: "up", system_tun: true, tun_bypass: true,
          local_socks: sysTun.port, local_http: null, exit_ip: "185.184.195.70", exit_country: "NL", units: [],
          hops: [makeHop(0, { kind: "proxy", ref: "n-nl-ams1" }, { status: "ok", ping_ms: 44, auto: true, sets: ["all:vless"] })],
        };
        chains.unshift(m);
      }
      m.enabled = true;
      if (m.state !== "up") {
        m.state = "up";
        probe(m);
        actions.push("запущен Главный узел");
      }
    };
    const ensureChainUp = (target: MChain, actions: string[]) => {
      if (!target.enabled) {
        target.enabled = true;
        actions.push("включён автозапуск цепочки");
      }
      if (target.state !== "up") {
        target.state = "up";
        if (!target.local_socks) {
          target.local_socks = 1900 + (Number(target.id.split("-")[1]) || 99);
          target.local_http = target.local_socks + 10000;
        }
        probe(target);
        actions.push("запущена цепочка");
      }
    };
    let automation: { actions: string[]; warnings: string[] } | null = null;
    if ("through_main" in b) {
      if (typeof b.through_main !== "boolean") throw new ApiError(422, "through_main: true или false");
      if (c.system_tun) throw new ApiError(409, "главный узел и так идёт напрямую");
      if (b.through_main) {
        const actions: string[] = [];
        ensureMainUp(actions);
        if (parOf(c)) { c.parallel_main = false; actions.push("выключен параллельный режим"); }
        if (c.tun_bypass) { c.tun_bypass = false; actions.push("снят прямой режим (мимо TUN)"); }
        if (c.service && isCarrierRefM(c.hops[0]?.ref) && c.hops[0].ref !== MAIN_CARRIER) {
          const prevRef = c.hops[0].ref;
          const prevPar = c.hops[0].parallel ?? [];
          if (!prevPar.some((p) => p.sid === prevRef)) prevPar.push(parNode(prevRef));
          c.hops[0] = {
            ...c.hops[0],
            ref: MAIN_CARRIER,
            label: carrierLabelM(MAIN_CARRIER),
            type: "tun",
            carrier: MAIN_CARRIER,
            port: carrierPortM(MAIN_CARRIER),
            parallel: prevPar.filter((p) => p.sid !== MAIN_CARRIER),
          };
          actions.push("несущий узел переключён на Главный узел (TUN)");
        }
        const h0Node = NODES.find((n) => n.id === c.hops[0]?.ref);
        if (h0Node?.tun_bypass) { h0Node.tun_bypass = false; actions.push("снят «мимо TUN» с узла звена 1"); }
        ensureChainUp(c, actions);
        automation = { actions, warnings: [] };
      } else {
        c.tun_bypass = true;
      }
    }
    if ("parallel_main" in b) {                          // before tun_bypass (server.patch_chain): any chain but the main node
      if (c.system_tun) throw new ApiError(409, "«Параллельный Главный узел» - не для главного узла");
      if (b.parallel_main === null) delete c.parallel_main;
      else c.parallel_main = !!b.parallel_main;
      if (b.parallel_main === true) {
        const actions: string[] = [];
        ensureMainUp(actions);
        const route = routeOf(c);
        if (route && !parOf(route)) route.parallel_main = true;   // chains_model.set_parallel_main: the node's chain too
        ensureChainUp(c, actions);
        automation = { actions, warnings: [] };
      }
    }
    if ("tun_bypass" in b) {
      if (c.system_tun) throw new ApiError(409, "главный узел и так идёт напрямую");
      if (!b.tun_bypass && parOf(c)) throw new ApiError(409, "в режиме «Параллельный Главный узел» цепочка всегда идёт напрямую - сначала выключите его");
      c.tun_bypass = !!b.tun_bypass;
    }
    if ("allow_ru_by" in b) {
      c.allow_ru_by = !!b.allow_ru_by;
    }
    if ("telegram_proxy" in b) {
      if (typeof b.telegram_proxy !== "boolean") throw new ApiError(422, "telegram_proxy: true или false");
      c.telegram_proxy = b.telegram_proxy;
    }
    if ("dup_vps" in b) {                                 // server.set_dup_vps
      if (b.dup_vps) {
        if (!c.service || c.system_tun) throw new ApiError(409, "«Дублирование через VPS» - только для служебной цепочки On-Bridge");
        if (c.units.length < 2) throw new ApiError(409, "«Дублирование через VPS» работает только у цепочки с сабцепочками");
        if (!DUP_READY) throw new ApiError(409, `настройки VPS не готовы: ${DUP_PROBLEMS.join("; ")}`);
      }
      c.dup_on = !!b.dup_vps;
    }
    return automation ? { ...out(c), automation } : out(c);
  }
  const act = seg[2];
  const unitQ = new URLSearchParams(path.split("?")[1] ?? "").get("unit");
  if (unitQ && (act === "hops" || act === "bridge")) {          // ?unit=: hop 1 of that sub-chain (server.Ctx(unit))
    const su = c.units.find((x) => x.id === unitQ);
    if (!su) throw new ApiError(404, `нет единицы ${unitQ}`);
    if (!su.main) {
      if (act === "hops" && Number(seg[3]) !== 0) throw new ApiError(409, UNIT_SHARED);
      const r = await inUnit(c, su, () => mockRequest(method, path.split("?")[0], body, false));
      if (method === "GET" || seg[4] === "globe") return r;   // 🌐 of the sub-chain's hop 1: its node
      return { ...unitOut(c, su.id), picked: (r as { picked?: string })?.picked };
    }
  }
  if (act === "units") {
    const u = c.units.find((x) => x.id === seg[3]);
    if (seg[4] === "promote" && method === "POST") { promoteUnit(c, seg[3]); return out(c); }
    if (!u) throw new ApiError(404, `нет единицы ${seg[3]}`);
    if (method === "GET") return unitOut(c, u.id);
    if (method === "PATCH") {
      const apply = () => {
        const h = c.hops[0];
        if (b.ref) c.hops[0] = { ...makeHop(0, { kind: "proxy", ref: String(b.ref) }), id: h.id, lock: h.lock, fast: h.fast };
        const p: HopPatch = {};
        for (const key of ["type", "lock", "socket", "fast"] as const) if (key in b) (p as Record<string, unknown>)[key] = b[key];
        hopPatch(c, c.hops[0], p);
        if (Array.isArray(b.set_ids)) {
          const ids = (b.set_ids as string[]).filter((x) => setById(x));
          if (ids.length) bindHopSets(c.hops[0], ids);
          else c.hops[0].sets = [];
        }
        if ("auto" in b) c.hops[0].auto = !!b.auto;
      };
      if (u.main) apply();
      else await inUnit(c, u, apply);
      return unitOut(c, u.id);
    }
  }
  if (act === "rename") { c.name = String(b.name ?? "").slice(0, 40) || c.name; return out(c); }
  if (act === "clone") {
    const n = ++chainSeq;
    const cp: MChain = { ...clone(c), id: `chain-${n}`, name: `${c.name} (копия)`, state: "down", enabled: false, local_socks: null, local_http: null, exit_ip: null, owner: "", service: false, service_node: null, bridgeless: false, saved_bridge: null, system_tun: false, main_slot: null, tun_bypass: false, parallel_main: false, telegram_proxy: false, dup_on: false, units: [], standard: false, reserve_node: false, reserve_slot: null };
    cp.hops.forEach((h) => { h.id = `hop-${++hopSeq}`; h.status = "unknown"; h.ping_ms = null; });
    // chains_model.clone_chain: the node of a service chain becomes a hop through the node's own socket (it keeps
    // riding its service chain), the bridge an auto hop of its own
    if (c.service) cp.hops.forEach((h) => { if (h.node_hop) { h.node_hop = false; h.socket = true; } });
    cp.clone_of = c.id;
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
    } else if (sub === "restore" && method === "POST") {
      const wantRef = typeof b.ref === "string" && b.ref ? b.ref : c.saved_bridge?.ref || bridgeInfo(c)?.pool[0] || "n-kz-ala";
      const prevH = c.hops[0];
      const restored = makeHop(0, { kind: "proxy", ref: wantRef }, {
        id: prevH.id,
        auto: true,
        parallel: prevH.parallel ?? [],
      });
      c.hops[0] = restored;
      c.bridgeless = false;
      c.saved_bridge = null;
      applyBridge(c);
      exitOf(c);
      if (c.state === "up") probe(c);
      return out(c);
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
      if (c.hops.length >= 8) throw new ApiError(409, "В цепочке не больше 8 звеньев");
      const idx = Math.max(0, Math.min(Number(b.index ?? c.hops.length), c.hops.length));
      if (c.service && (idx < 1 || idx >= c.hops.length)) {
        throw new ApiError(409, "служебная цепочка On-Bridge: меняется из Обзора");
      }
      c.hops.splice(idx, 0, makeHop(idx, { kind: String(b.kind), ref: String(b.ref) }));
      reindex(c);
      if (c.service) {
        c.hops.forEach((xh, xi) => { xh.node_hop = xi === c.hops.length - 1; });
      }
      exitOf(c);
      if (c.state === "up") probe(c);
      return out(c);
    }
    const idx = Number(seg[3]);
    const h = c.hops[idx];
    if (!h) throw new ApiError(404, "нет такого звена");
    if (method === "DELETE" && seg.length === 4) {
      if (c.service) {
        if (idx >= 1 && idx < c.hops.length - 1) {
          c.hops.splice(idx, 1);
          reindex(c);
          c.hops.forEach((xh, xi) => { xh.node_hop = xi === c.hops.length - 1; });
          exitOf(c);
          if (c.state === "up") probe(c);
          return out(c);
        }
        if (idx !== 0) throw new ApiError(409, "служебная цепочка On-Bridge: меняется из Обзора");
        if (isCarrierRefM(h.ref)) throw new ApiError(409, "мост уже убран");
        const par = parOf(c);
        let carrier: string | null = null;
        if (!c.tun_bypass || par) {
          carrier = MAIN_CARRIER;
        } else {
          const rsv = (h.parallel ?? []).find((p) => p.sid === RSV || p.sid === RSV2);
          if (rsv) carrier = rsv.sid;
        }
        if (!carrier) {
          throw new ApiError(409, "нельзя убрать мост: включите Главный узел (TUN) или добавьте Резервный узел на звено 1");
        }
        c.saved_bridge = clone(h);
        c.bridgeless = true;
        c.units = [];
        c.standard = false;
        c.hops[0] = {
          ...h,
          kind: "proxy",
          ref: carrier,
          label: carrierLabelM(carrier),
          type: carrier === MAIN_CARRIER ? "tun" : "chain",
          country: null,
          auto: false,
          pool: [],
          sets: [],
          carrier,
          port: carrierPortM(carrier),
          parallel: (h.parallel ?? []).filter((p) => p.sid !== carrier),
        };
        if (c.state === "up") probe(c);
        return out(c);
      }
      if (c.hops.length === 1) throw new ApiError(409, "Последнее звено цепочки удалить нельзя");
      c.hops.splice(idx, 1); reindex(c); exitOf(c); return out(c);
    }
    if (method === "PUT" && seg.length === 4) {
      const wantRef = String(b.ref);
      if (c.service && idx === 0) {
        if (isCarrierRefM(wantRef)) {
          if (!c.bridgeless && !isCarrierRefM(h.ref)) c.saved_bridge = clone(h);
          c.bridgeless = true;
          c.units = [];
          c.standard = false;
          c.hops[0] = {
            ...h,
            kind: "proxy",
            ref: wantRef,
            label: carrierLabelM(wantRef),
            type: wantRef === MAIN_CARRIER ? "tun" : "chain",
            country: null,
            auto: false,
            pool: [],
            sets: [],
            carrier: wantRef,
            port: carrierPortM(wantRef),
            parallel: (h.parallel ?? []).filter((p) => p.sid !== wantRef),
          };
          if (c.state === "up") probe(c);
          return out(c);
        }
        if (c.bridgeless || isCarrierRefM(h.ref)) {
          const restored = makeHop(0, { kind: "proxy", ref: wantRef }, {
            id: h.id,
            auto: true,
            parallel: h.parallel ?? [],
          });
          c.hops[0] = restored;
          c.bridgeless = false;
          c.saved_bridge = null;
          exitOf(c);
          if (c.state === "up") probe(c);
          return out(c);
        }
      }
      if (c.service && idx === c.hops.length - 1) throw new ApiError(409, "служебная цепочка On-Bridge: меняется из Обзора");
      const nh = makeHop(idx, { kind: String(b.kind), ref: wantRef });
      // the place keeps its parallel reserve nodes (minus the new proxy itself), as chains_model.replace_hop
      c.hops[idx] = { ...nh, id: h.id, lock: h.lock, fast: h.fast, parallel: (h.parallel ?? []).filter((p) => p.sid !== nh.ref) };
      exitOf(c);
      if (c.state === "up") probe(c);
      return out(c);
    }
    if (method === "PATCH" && seg.length === 4) { hopPatch(c, h, b as HopPatch); return out(c); }
    if (seg[4] === "parallel" && method === "POST") {
      if ((h.parallel ?? []).length >= MAX_PARALLEL) throw new ApiError(409, PAR_FULL);
      const rawSets = Array.isArray(b.sets) ? (b.sets as string[]).filter((x) => !!setById(x)) : [];
      if (rawSets.length > 0) {
        const union = [...new Set(rawSets.flatMap(setProxies))];
        const fitting = union.filter((p) => !parCandidate(c, h, p));
        if (h.index === 0) {
          fitting.sort((a, z) => Number(!!NODES.find((n) => n.id === z)?.running) - Number(!!NODES.find((n) => n.id === a)?.running));
        }
        const wantSid = typeof b.sid === "string" && b.sid ? b.sid : "";
        const sid = wantSid && !parCandidate(c, h, wantSid) ? wantSid : fitting[0];
        if (!sid) throw new ApiError(409, "в выбранных наборах нет подходящего прокси для резерва");
        const pn = parNode(sid);
        pn.sets = [...rawSets];
        pn.set_names = rawSets.map((id) => setById(id)?.name ?? id);
        h.parallel = [...(h.parallel ?? []), pn];
        if (c.state === "up") probe(c);
        return out(c);
      }
      const sid = String(b.sid ?? "");
      const why = parCandidate(c, h, sid);
      if (why) throw new ApiError(409, why);
      h.parallel = [...(h.parallel ?? []), parNode(sid)];
      if (c.state === "up") probe(c);
      return out(c);
    }
    if (seg[4] === "parallel" && method === "DELETE") {
      const sid = decodeURIComponent(seg[5] ?? "");
      if (!(h.parallel ?? []).some((p) => p.sid === sid)) throw new ApiError(404, `у звена ${idx + 1} нет резервного узла ${sid}`);
      h.parallel = (h.parallel ?? []).filter((p) => p.sid !== sid);
      return out(c);
    }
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
      if (c.service && (idx === 0 || idx === c.hops.length - 1 || j === 0 || j === c.hops.length - 1)) {
        throw new ApiError(409, "служебная цепочка On-Bridge: меняется из Обзора");
      }
      if (!c.hops[j]) throw new ApiError(409, "Дальше двигать некуда");
      [c.hops[idx], c.hops[j]] = [c.hops[j], c.hops[idx]];
      reindex(c); exitOf(c); return out(c);
    }
    if (seg[4] === "auto") {
      if (c.service && idx === c.hops.length - 1) throw new ApiError(409, "служебная цепочка On-Bridge: меняется из Обзора");
      h.auto = !!b.on; return out(c);
    }
    if (seg[4] === "next" && method === "POST") {
      // chains_model.next_set_node: the proxy after the current one in the hop's favorites (wraps, skips the current)
      if (h.lock) throw new ApiError(409, "звено закреплено 🔒");
      if (!h.sets?.length) throw new ApiError(409, "у звена нет наборов избранного");
      const order = [...new Set(h.sets.flatMap(setProxies))].filter((s) => NODES.some((n) => n.id === s));
      const start = order.indexOf(h.ref) + 1;
      const sid = [...order.slice(start), ...order.slice(0, start)].find((s) => s !== h.ref);
      if (!sid) throw new ApiError(409, "в наборах избранного нет другого подходящего прокси");
      const node = NODES.find((n) => n.id === sid)!;
      Object.assign(h, { ref: node.id, label: node.name, country: node.country, type: node.proto });
      exitOf(c);
      if (c.state === "up") probe(c);
      return { ...out(c), picked: sid };
    }
    if (seg[4] === "sets") {
      if (c.service && idx === c.hops.length - 1) throw new ApiError(409, "служебная цепочка On-Bridge: меняется из Обзора");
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
  if (!c.units.length) c.units = [{ id: "u-main", main: true, ref: c.hops[0].ref, bridge: c.hops[0].label, status: "wait", ping_ms: null, active: true }];
  const ref = freeBridge(c);
  if (!ref) throw new ApiError(409, "нет свободного моста в наборах \"Bridge отказоустойчивости\"");
  c.units.push({ id: `u-${++unitSeq}`, main: false, ref, bridge: nodeName(ref), status: "wait", ping_ms: null, active: false });
  c.hops.slice(1).forEach((h) => { h.fast = false; h.reserve = false; h.auto = false; });
}

function applyStandard(c: MChain) {
  if (!failoverSets.length) throw new ApiError(409, "не выбраны наборы \"Bridge отказоустойчивости\" (⚙)");
  while (c.units.length < STD_SUBS + 1) addSub(c);
  c.standard = true;
}

/** "Резервный узел 2" follows its total switch ("parallel_nodes" AND "reserve2"): on - started, off - stopped (kept) */
function followReserve2() {
  const r = rsvChain(2);
  if (!r) return;
  if (slotOn(2) && r.state !== "up" && r.state !== "starting") startChain(r);
  else if (!slotOn(2)) { r.state = "down"; r.hops.forEach((h) => { h.status = "unknown"; h.ping_ms = null; }); }
}

/** PUT /api/settings/reserve2 (and PATCH {enabled} of its chain): true - create it at the first enabling, start */
function setReserve2(on: boolean) {
  reserve2On = on;
  if (on && !rsvChain(2)) { const r = makeReserveChain(2); r.state = "down"; chains.push(r); }
  followReserve2();
}

/** POST /api/sandbox/donor {cid, hop, unit?, dead} - mark a level dead (a donor is picked: a live proxy of another
 * ordinary chain at a hop of the same kind - 1 of 1, 2..N of 2..N) or alive again (the donor is dropped). */
function sandboxDonor(b: Record<string, unknown>): { donor: DonorRow | null; problem: string | null } {
  if (MODE === "live") throw new ApiError(409, "режим live: песочницы нет");
  const c = find(String(b.cid ?? ""));
  const hi = Number(b.hop ?? 0);
  const unit = typeof b.unit === "string" && b.unit ? b.unit : null;
  if (!c.hops[hi]) throw new ApiError(404, `нет звена ${hi}`);
  const key = `${c.id}:${hi}`;
  donors = donors.filter((d) => !(d.cid === c.id && d.hop === hi && d.unit === unit));
  if (!b.dead) {
    deadLevels.delete(key);
    if (c.state === "up") probe(c);
    chains.filter((x) => x.state === "up").forEach((x) => emit(x));
    return { donor: null, problem: null };
  }
  if (!recipient(c)) return { donor: null, problem: DONOR_NOT_RECIPIENT };
  deadLevels.add(key);
  c.hops[hi].status = "dead";
  c.hops[hi].ping_ms = null;
  const last = hi === c.hops.length - 1;
  const want = last ? c.hops[hi].country : null;
  const cands = chains.filter((x) => x.id !== c.id && !recipient(x) && x.state === "up").flatMap((x) => x.hops
    .filter((h) => h.kind === "proxy" && (hi === 0 ? h.index === 0 : h.index > 0) && h.status !== "dead" && h.status !== "unknown" && !isRsvM(h.ref))
    .map((h) => ({ x, h })));
  cands.sort((a, b2) => Number(b2.h.country === want) - Number(a.h.country === want) || (a.h.ping_ms ?? 1e9) - (b2.h.ping_ms ?? 1e9));
  const pick = cands[0];
  if (!pick) {
    chains.filter((x) => x.state === "up").forEach((x) => emit(x));
    return { donor: null, problem: "живого прокси для донора нет" };
  }
  donors.push({ cid: c.id, hop: hi, unit, sid: pick.h.ref, from: pick.x.id, fromHop: pick.h.index,
    mode: hi === 0 && !c.system_tun && !c.reserve_node ? "via" : "member", since: new Date().toISOString() });
  chains.filter((x) => x.state === "up").forEach((x) => emit(x));
  return { donor: donorNotNull(out(c).hops[hi].donor), problem: donorNodes ? null : "«Донор прокси вне очереди» выключен (⚙)" };
}
const donorNotNull = (d: DonorRow | null | undefined) => d ?? null;
