export type ChainState = "up" | "down" | "starting" | "error" | "unknown";
export type HopStatus = "ok" | "slow" | "dead" | "unknown";
export type HopKind = "proxy" | "set";
export type HopFlag = "socket" | "fast" | "reserve" | "lock";

/** A hop that rides ANOTHER chain (chains_model.nested_of): click jumps to that chain. */
export interface NestedRef {
  id: string;
  name: string;
  text?: string;
}

export interface Hop {
  index: number;
  id: string;
  kind: HopKind | string;
  ref: string;
  label: string;
  type: string | null;
  country: string | null;
  socket: boolean;
  fast: boolean;
  reserve: boolean;
  lock: boolean;
  auto: boolean;
  port: number | null;
  /** live mode: runtime may be unknown (null) */
  status: HopStatus | null;
  ping_ms: number | null;
  // extras
  flag?: string | null;
  role?: string;
  pool?: string[];
  sets?: string[];
  /** the sets the "→ next" button walks (chains_model.next_sets); [] - no button. Absent (mock) - `sets` */
  next_sets?: string[];
  lock_reason?: string | null;
  node_hop?: boolean;
  /** live: [cid, name, "A → B"]; mock: {id,name,text} */
  nested?: NestedRef | [string, string, string?] | null;
  note?: string | null;
  error?: string | null;
  checking?: boolean | null;
  cands?: { sid: string; name: string; ok: boolean | null; ms: number | null }[];
  fav?: string[] | string | null;
  fav_n?: number | null;
  reserve_n?: number | null;
  reserve_ok?: boolean | null;
  /** "Резервный узел" in parallel: the stacked nodes of the hop's level (at most Meta.max_parallel) */
  parallel?: ParallelNode[];
  /** why "＋ параллельно" is off (null - on): node hop / socket hop / reserved hop / hop 1 of a front chain / full */
  parallel_problem?: string | null;
  /** priority failover (18.11.2026): who carries this level now - 0 the hop itself, j reserve j, null unknown */
  par_carrier?: number | null;
  /** the node of the hop is on the Watcher's stop-list / paused (node_backoff): "узел в стоп-листе Watcher" ... */
  watcher_hold?: string | null;
  /** "Донор прокси вне очереди" (RESERVE2_DONOR_CONTRACT.md §2.4): a live proxy of another chain borrowed for this dead
   * level - the last member of the ladder (after the hop and its reserves); null - none */
  donor?: DonorRow | null;
  /** Bridgeless On-Bridge carrier ref ("@main" | "@main2" | "@reserve" | "@reserve2") when hop 0 rides a service chain directly */
  carrier?: string | null;
  /** Selected mode id for this hop (e.g. "dual_awg", "triple_vless_awg", "carrier", "manual") */
  mode?: string | null;
  /** Human-readable mode badge for this hop (e.g. "@reserve ∥ @reserve2 · 3×VLESS → AWG", "2×AWG (∥)", "Ручной") */
  mode_label?: string | null;
}

/** "Резервный узел" in parallel with a hop (Hop.parallel, 18.11.2026): a proxy that runs at the same time as the hop
 * at its level - priority failover: the hop carries the traffic, the reserves (in order) only while it is dead. */
export interface ParallelNode {
  sid: string;
  label: string;
  type?: string | null;
  country?: string | null;
  flag?: string | null;
  port?: number | null;
  running?: boolean | null;
  /** its own probe (STATE "par"): ok / dead / unknown */
  status: HopStatus | null;
  ping_ms: number | null;
  /** false - stored but not used now (the hop cannot run parallel nodes: Hop.parallel_problem) */
  active?: boolean;
  /** true - this reserve carries the level now (the hop and the reserves before it are dead), false - waiting */
  in_use?: boolean | null;
  /** true - not stored at the hop: "@reserve" by default (GET /api/reserve default_all, the level has no own reserves) */
  pool?: boolean;
  /** sid "@reserve": the cid of the reserve service chain (the card links to it) */
  chain?: string | null;
  /** the Watcher's stop-list / pause of this node (null - not held) */
  watcher_hold?: string | null;
  /** "@reserve" / "@reserve2": the slot of the reserve chain (1 - "Резервный узел", 2 - "Резервный узел 2") */
  slot?: 1 | 2 | null;
  reserve?: boolean;
  /** a borrowed donor proxy at the end of the level (Chain.par_reserve may carry it too) */
  donor?: boolean;
  /** favorites sets bound to this parallel reserve slot (auto-rotates on failure) */
  sets?: string[];
  set_names?: string[];
}

/** "Донор прокси вне очереди" (§2.4 DonorRow): a proxy of another chain lent to a dead level of the main node /
 * a reserve chain; not stored anywhere, the last of the ladder. */
export interface DonorRow {
  key: string;
  hop: number;
  unit: string | null;
  sid: string;
  label: string;
  type?: string | null;
  country?: string | null;
  flag?: string | null;
  from_chain: string;
  from_name: string;
  from_hop: number;
  mode: "member" | "via";
  since?: string | null;
  status: "ok" | "dead" | "unknown";
  ping_ms: number | null;
  in_use: boolean | null;
}
/** Chain.lent: where a proxy of this chain is lent as a donor */
export interface LentRow {
  hop: number;
  sid: string;
  to_chain: string;
  to_name: string;
  to_hop: number;
  to_unit?: string | null;
  in_use?: boolean | null;
}
/** GET /api/donors */
export interface DonorsInfo {
  enabled: boolean;
  hold_s: number;
  release_s: number;
  rows: (DonorRow & { cid: string; name: string })[];
}

/** Chain.shared_vless (SHARED_VLESS_MAIN_RESERVE_CONTRACT.md): gradual convergence & stability signal state. */
export interface SharedVlessState {
  stable_since?: string | null;
  signaled_at?: string | null;
  signaled_sid?: string | null;
  converging_to?: string | null;
  state?: string | null;
}

/** A failover unit (main chain or a sub-chain) - chains_failover.units + the runner state. */
export interface Unit {
  id: string;
  main: boolean;
  ref: string | null;
  bridge: string | null;
  /** mock: a ready status; live: derived from ok / kill */
  status?: "ok" | "kill" | "wait" | "down" | null;
  ping_ms?: number | null;
  active?: boolean | null;
  ok?: boolean | null;
  ms?: number | null;
  kill?: boolean | null;
  error?: string | null;
  running?: boolean | null;
  country?: string | null;
  type?: string | null;
  /** "Резервный узел" of hop 1 of THIS unit (18.11.2026): its own list next to its own bridge (at most Meta.max_parallel;
   * the main unit - Hop.parallel of hop 1 of the chain) */
  parallel?: ParallelNode[];
  /** why "＋ резерв" of this unit is off (null - on) */
  parallel_problem?: string | null;
  /** the unit's bridge is on the Watcher's stop-list / paused */
  watcher_hold?: string | null;
  donor?: DonorRow | null;
}

/** Hop 1 of a service On-Bridge chain: where the bridges come from (API.md "Chain.bridge", server.bridge_json). */
export interface BridgeSet {
  id: string;
  name: string;
  size?: number | null;
}
export interface BridgeSource {
  sid: string;
  name: string;
  excluded?: boolean;
  in_pool?: boolean;
  /** why "exclude" is off (the last bridge of the pool) */
  exclude_problem?: string | null;
}
export interface BridgeInfo {
  source: "group" | "sets";
  sets: BridgeSet[];
  /** every bridge the source offers (before exclude) */
  sources: BridgeSource[];
  excluded: string[];
  /** the effective pool (sids) */
  pool: string[];
  current: { sid: string; name: string } | null;
  drop_problem?: string | null;
  remove_set_problem?: string | null;
}

export interface ChainApp {
  sys: string;
  label: string;
  name?: string;
  exe?: string;
  instance?: string;
  path?: string | null;
  found?: boolean | null;
  source?: string | null;
  others?: number | null;
}

/** Chain.via_main (server.systun_via): the state of the main node (chain `chain`) and the node that dials through it. */
export interface ViaMain {
  chain: string;
  name: string;
  port: number;
  state: ChainState | null;
  exit_ip?: string | null;
  exit_country?: string | null;
  ping_ms?: number | null;
  error?: string | null;
  /** the adapter v2s-system: running | starting */
  tun: string;
  /** hop 1 of the main node now */
  current: { sid: string; name: string } | null;
  /** the node of this chain that dials into the TUN */
  entry: { sid: string; name: string };
  /** the entry node rides this chain (a chain inside a chain) */
  through: string | null;
}

/** Chain.parallel_paths: main node -> exit node and bridge -> exit node, each alive or not. */
export interface ParallelPath { alive: boolean; ms: number | null }
/** The id of "Резервный узел" in Hop.parallel / Unit.parallel / candidates?mode=parallel (RESERVE_CHAIN_CONTRACT.md,
 * 18.11.2026): the level's reserve goes through the local SOCKS of the reserve service chain. */
export const MAIN_SID = "@main";
export const MAIN2_SID = "@main2";
export const RESERVE_SID = "@reserve";
/** "Резервный узел 2" (RESERVE2_DONOR_CONTRACT.md §1): the second reserve service chain, the same as the first */
export const RESERVE2_SID = "@reserve2";
export const RESERVE_SIDS = [RESERVE_SID, RESERVE2_SID] as const;
export const CARRIER_SIDS = [MAIN_SID, MAIN2_SID, RESERVE_SID, RESERVE2_SID] as const;
export type ReserveSlot = 1 | 2;

/** GET /api/reserve: "Резервный узел" - the reserve service chain (Chain.reserve_node) and where "@reserve" stands. */
export interface ReserveApplied {
  cid: string;
  name: string;
  /** hop index (0-based) */
  hop: number;
  /** a failover sub-chain of that chain (its own hop 1) */
  unit?: string | null;
  /** as the backend (server.reserve_json): reserve - "@reserve" stored in the level's own list; pool - "@reserve" by
   * default_all (the level has no own reserves); own - only the level's own reserve proxies (no "@reserve") */
  via: "own" | "pool" | "reserve";
  state: "standby" | "active" | "dead";
}
export interface ReserveInfo {
  /** cid of the reserve service chain; null - not created yet */
  chain: string | null;
  enabled: boolean;
  default_all: boolean;
  chain_mode?: SystemTunMode;
  entry_sets?: string[];
  exit_sets?: string[];
  mode_info?: SystemTunModeInfo;
  applied: ReserveApplied[];
  /** the slot (GET /api/reserve?n=) and its sid "@reserve" / "@reserve2" */
  n?: ReserveSlot;
  sid?: string;
  /** donors this reserve chain borrowed now (§2.4) */
  donors?: DonorRow[];
  /** non-fatal warnings collected while applying mode or restarting chains */
  apply_warnings?: string[];
}
export interface ReserveApplyReply {
  ok?: boolean;
  /** hops (0-based) that took / dropped "@reserve" */
  applied?: number[] | { hop: number; unit?: string | null }[];
  skipped?: { hop: number; reason: string }[];
  reserve?: ReserveInfo;
}

/** Chain.par_reserve: a level whose traffic its reserve carries now (the hop's own proxy is dead) */
export interface ParReserve {
  index: number;
  sid: string;
  label: string;
  country?: string | null;
  flag?: string | null;
  /** the level is carried by a borrowed donor proxy */
  donor?: boolean;
}

/** Chain.par_route: the chain that carries the exit node (the node rides it) */
export interface ParRoute {
  id: string;
  name: string;
  parallel: boolean;
  /** the CURRENT bridge of that chain (its active unit's) - the real first link of this chain's traffic: the scheme
   * shows it instead of the chain's own hop 1, which carries none of it (18.11.2026) */
  bridge?: RouteBridge | null;
}
export interface RouteBridge {
  sid: string;
  label: string;
  type?: string | null;
  country?: string | null;
  flag?: string | null;
  status: HopStatus | null;
  ping_ms: number | null;
  /** the unit of that chain whose bridge it is (null - no sub-chains) and how many units the chain has */
  unit_id?: string | null;
  units?: number;
  /** labels of that unit's reserve nodes ("Резервный узел") */
  parallel?: string[];
}
export interface ParallelPaths { main: ParallelPath; bridge: ParallelPath & { unit_id?: string } }

/** One path of udp_dup ("Дублирование через VPS"): its stats as `udp_dup --stats-file` writes them. */
export interface DupVpsPath {
  name: string;
  alive: boolean;
  rtt_ms?: number | null;
  first?: number;
  dups?: number;
  failures?: number;
  last_error?: string;
}
/** udp_dup stats of the chain (the last --stats-file JSON) */
export interface DupVpsStats {
  listen?: string;
  remote?: string;
  uptime_s?: number;
  from_wg?: number;
  to_wg?: number;
  unique_replies?: number;
  dropped_no_path?: number;
  alive?: number;
  paths?: DupVpsPath[];
}
/** Chain.dup_vps: "Дублирование через VPS" of the chain (dup_vps.json, PATCH {dup_vps}) */
export interface DupVps {
  /** the mode is on for this chain */
  enabled: boolean;
  /** the VPS settings (dup_vps.json) can run; otherwise `problems` say why */
  ready: boolean;
  problems: string[];
  /** udp_dup of the chain runs (null - unknown / the mode off) */
  running?: boolean | null;
  error?: string | null;
  stats?: DupVpsStats | null;
}

export interface Chain {
  id: string;
  name: string;
  owner: string;
  enabled: boolean;
  state: ChainState | null;
  local_socks: number | null;
  local_http: number | null;
  exit_ip: string | null;
  exit_country: string | null;
  hops: Hop[];
  // extras
  service?: boolean;
  service_node?: string | null;
  /** "Резервный узел": the reserve service chain (one per system, RESERVE_CHAIN_CONTRACT.md) - pinned right after the
   * main node, cannot be deleted (off in ⚙ hides it); "@reserve" at a level goes through its local SOCKS */
  reserve_node?: boolean;
  /** 1 - "Резервный узел", 2 - "Резервный узел 2" (both have reserve_node: true); null - an ordinary chain */
  reserve_slot?: ReserveSlot | null;
  /** donors this chain (the main node / a reserve chain) borrowed now */
  donors?: DonorRow[];
  /** proxies of this chain lent as donors */
  lent?: LentRow[];
  /** shared VLESS convergence / stability state for Main / Reserve chains */
  shared_vless?: SharedVlessState | null;
  /** the main node: the service chain "system_tun" (build/system_tun_brief.md) - always first, cannot be deleted */
  system_tun?: boolean;
  /** 1 - "Главный узел", 2 - "Главный узел 2" (both have system_tun: true); null - an ordinary chain */
  main_slot?: 1 | 2 | null;
  /** "Напрямую, мимо TUN": the hops and hop 1 bridges go out directly while the System TUN is on (main node - always) */
  tun_bypass?: boolean;
  /** Per-chain ⚙ setting: true when nodes with IP in Russia / Belarus are allowed on all hops of this chain */
  allow_ru_by?: boolean;
  /** Marked as a Telegram Proxy node: appears read-only in Overview -> TelegramProxy service group */
  telegram_proxy?: boolean;
  /** the main node as the first link before hop 1: the hop 1 node dials its server through the system TUN; null - the
   * chain goes past it (direct node / "↗ мимо TUN" / main node off or not up / the main node itself) */
  via_main?: ViaMain | null;
  /** "Through Главный TUN": true when System TUN is on and this chain goes sequentially through Main Node TUN */
  through_main?: boolean;
  /** blockers preventing this chain from going sequentially through Main Node TUN */
  through_main_blockers?: { code: string; text: string; fixable?: boolean; sid?: string }[];
  /** automation summary returned by PATCH {through_main: true} or {parallel_main: true} */
  automation?: { actions: string[]; warnings: string[] } | null;
  /** "Главный ∥ мост" (On-Bridge chains with a locked exit node): the main node and the current bridge both reach the
   * exit node at once (active-active, PATCH {parallel_main}) - no switching between them */
  parallel_main?: boolean;
  /** where parallel_main comes from: "chain" - the chain's own true / false, "default" - settings
   * "parallel_main_default" (PATCH {parallel_main: null} goes back to it) */
  parallel_main_source?: "chain" | "default";
  /** the live state of both parallel paths (parallel_main on) */
  parallel_paths?: ParallelPaths | null;
  /** the chain has an exit node for the two paths: its own node hop, or its exit is the socket of a node that rides
   * another chain (par_route) - "нет конечного узла" only without one */
  exit_node?: boolean;
  /** the exit is the socket of a node riding this chain (its On-Bridge chain, chains_model.exit_route): the main node ∥
   * the bridge run in ITS front; `parallel` - that chain has "Главный ∥ мост" on (null - the exit is not such a socket) */
  /** priority failover of "Резервный узел": the levels a reserve carries now (the real path; [] - all on their own) */
  par_reserve?: ParReserve[];
  par_route?: ParRoute | null;
  /** "Дублирование через VPS" (service On-Bridge chains with sub-chains): every packet of the exit node over the main
   * node and the bridge at once to the user's VPS (udp_dup) */
  dup_vps?: DupVps | null;
  /** the chain has failover sub-chains (runs as a front + units): "Главный ∥ мост" and the duplication act only then */
  has_subchains?: boolean;
  clone_of?: string | null;
  apps?: ChainApp[];
  standard?: boolean;
  units?: Unit[];
  /** the chain as failover sub-chain `unit` sees it (GET /api/chains/{cid}/units/{uid}): hop 1 - the unit's own,
   * hops 2..N shared; the hop 1 endpoints then go with ?unit=uid (api.scoped) */
  unit?: string | null;
  can_add_left?: string | null;
  can_add_right?: string | null;
  bridge?: BridgeInfo | null;
  /** true when the sole bridge1 of a service On-Bridge chain was removed so exit rides @main / @reserve directly */
  bridgeless?: boolean;
  /** Selected topology mode id on this chain */
  topology_mode?: string | null;
  /** Human-readable topology mode label on this chain */
  topology_mode_label?: string | null;
  /** Active parallel Main carriers when this chain rides Main (e.g. ["@main", "@main2"]) */
  via_main_carriers?: string[];
  /** Human-readable label for Main carriers (e.g. "@main ∥ @main2 · 2×AWG") */
  via_main_mode_label?: string | null;
  mock?: boolean;
  // live runtime extras
  running?: boolean | null;
  ping_ms?: number | null;
  checked_at?: string | null;
  error?: string | null;
  retry_in?: number | null;
  users?: string[];
}

export interface NodeInfo {
  /** candidates?mode=parallel: the first items {"sid": "@reserve"} / {"sid": "@reserve2"} - the reserve chains */
  sid?: string;
  slot?: ReserveSlot | null;
  reserve?: boolean;
  /** "@reserve": the cid and state of the reserve chain */
  chain?: string | null;
  state?: ChainState | null;
  id: string;
  name: string;
  proto: string;
  country: string | null;
  host: string;
  flag?: string | null;
  port?: number | null;
  bridge?: boolean;
  running?: boolean | null;
}

export interface SetInfo {
  id: string;
  name: string;
  type: string;
  size: number;
  types?: string[];
  /** backend extra: proxy ids of the set */
  proxies?: string[];
  builtin?: boolean;
  users?: number;
}

export interface Meta {
  sandbox?: boolean;
  mock?: boolean;
  mock_runtime?: boolean;
  /** "live" - real settings.json and the running mod; "sandbox" - a copy */
  mode?: "live" | "sandbox" | string;
  mod_up?: boolean | null;
  mod_version?: string | null;
  host_up?: boolean | null;
  max_hops?: number;
  /** subs the standard failover adds (STANDARD_UNITS - 1); "＋ Сабцепочка" itself has no limit */
  max_subs?: number;
  /** parallel reserve nodes per hop ("Резервный узел") */
  max_parallel?: number;
  hop_types?: string[];
}

export type SystemTunMode =
  | "manual"
  | "dual_awg"
  | "triple_vless_plus_awg"
  | "triple_vless_awg"
  | "triple_awg_awg"
  | "dual_awg_dual_awg";

export interface SystemTunModeOption {
  ready: boolean;
  degraded: boolean;
  note: string;
}

export interface SystemTunModeSlotNode {
  sid: string;
  name: string;
  proto: string;
  running: boolean;
}

export interface SystemTunModeInfo {
  mode: SystemTunMode;
  vless_count: number;
  awg_count: number;
  modes: Record<SystemTunMode, SystemTunModeOption>;
  entries: SystemTunModeSlotNode[];
  exits: SystemTunModeSlotNode[];
  warning: string;
}

/** settings.json "system_tun" + the main node chain (GET/PUT /api/settings/system_tun, GET /api/state "system_tun"). */
export interface SystemTun {
  enabled: boolean;
  /** the service socket of the main node: SOCKS5 127.0.0.1:<port> */
  port: number;
  /** the TUN adapter name - shown only */
  tun_name: string;
  /** id of the main node chain; null - not created yet (the core creates it at the first enabling) */
  chain: string | null;
  /** hop 1 of the main node now */
  current: { sid: string; name: string } | null;
  /** enabling needs administrator rights (UAC) */
  admin?: boolean;
  state?: ChainState | null;
  /** the port range (the front also listens on port + 10000 - HTTP) */
  port_min?: number;
  port_max?: number;
  /** "Идут напрямую (белый список)": the main node, chains and nodes with "tun_bypass" and their local sockets */
  direct?: SystemTunDirect[];
  /** the service set "Главный узел - прямые": hop 1 of the main node is auto-picked only from it */
  direct_set?: DirectSet;
  /** VLESS proxies outside the set (to add by hand) */
  direct_candidates?: DirectCandidate[];
  /** Dual Main Node ("Главный узел 2"): independent second Main Node + role selection */
  main2_enabled?: boolean;
  port2?: number;
  tun_slot?: 1 | 2;
  chains_slot?: 1 | 2;
  chain2?: string | null;
  state2?: ChainState | null;
  current2?: { sid: string; name: string } | null;
  tun_chain?: string | null;
  chains_chain?: string | null;
  mode?: SystemTunMode;
  entry_sets?: string[];
  exit_sets?: string[];
  mode2?: SystemTunMode;
  entry_sets2?: string[];
  exit_sets2?: string[];
  mode_info?: SystemTunModeInfo;
  mode_info2?: SystemTunModeInfo;
  /** non-fatal warnings collected while applying mode or restarting chains */
  apply_warnings?: string[];
}

/** One proxy of the direct set + the result of its last direct probe. */
export interface DirectSetNode {
  sid: string;
  name: string;
  host: string;
  port: number;
  /** auto - added by the probe (a failed probe removes it); manual - added by the user (never removed by the probe) */
  mode: "auto" | "manual";
  /** the last probe: true / false; null - not asked yet */
  ok: boolean | null;
  ms: number | null;
  /** ISO 8601 */
  checked: string | null;
}

export interface DirectSet {
  nodes: DirectSetNode[];
  /** a probe runs now: poll GET /api/settings/system_tun every ~2 s */
  probing: boolean;
  /** the last finished probe, ISO 8601; null - never */
  checked: string | null;
  alive: number;
  /** fewer than 2 alive proxies - the main node has no reserve */
  warning: string;
  /** "нет узлов, работающих напрямую" (an empty set: the main node and the TUN do not come up) / the probe error */
  error: string;
}

export interface DirectCandidate {
  sid: string;
  name: string;
  host: string;
  port: number;
}

/** POST /api/settings/system_tun/direct/refresh, POST .../direct, DELETE .../direct/{sid} */
export interface DirectSetReply {
  direct_set: DirectSet;
  direct_candidates?: DirectCandidate[];
}

export interface SystemTunDirect {
  kind: "main" | "chain" | "node" | string;
  id: string;
  name: string;
  socket: number | null;
  host?: string | null;
  /** from runtime/system_tun.json of the core (live), else [] */
  ips?: string[];
}

export interface AppState {
  chains: Chain[];
  nodes: NodeInfo[];
  sets: SetInfo[];
  failover_sets?: string[];
  /** ⚙ settings "parallel_main_default": "Главный ∥ мост" of the service On-Bridge chains without their own value */
  parallel_main_default?: boolean;
  /** ⚙ settings "parallel_nodes" ("Резервный узел", no key - on): off - no "＋" of a reserve node, nothing runs */
  parallel_nodes?: boolean;
  /** "Резервный узел": cid of the reserve service chain (Chain.reserve_node), null - not created yet */
  reserve_chain?: string | null;
  /** "Резервный узел 2": its cid (null - off in total: parallel_nodes AND reserve2.enabled) */
  reserve_chain2?: string | null;
  /** settings "reserve2" (stored) */
  reserve2?: { enabled: boolean; default_all: boolean };
  reserve_modes?: Record<string, { mode: SystemTunMode; entry_sets: string[]; exit_sets: string[]; mode_info?: SystemTunModeInfo }>;
  /** settings "donor_nodes" ("Донор прокси вне очереди", no key - on) */
  donor_nodes?: boolean;
  /** settings "main_reserve_shared_vless" ("Общие VLESS-прокси Главного и Резервного", no key - on) */
  main_reserve_shared_vless?: boolean;
  /** settings "tun_allow_tethering_adapters" ("Разрешить USB-тетеринг / PdaNet для TUN", no key - off) */
  tun_allow_tethering_adapters?: boolean;
  meta: Meta;
  system_tun?: SystemTun;
}

/** A diff of one chain: any runtime field of Chain, hops by index, units by id. */
export interface StatusEvent extends Partial<Omit<Chain, "hops" | "units">> {
  cid: string;
  hops?: ({ index: number } & Partial<Hop>)[];
  units?: ({ id: string } & Partial<Unit>)[];
}

export interface CheckEvent {
  cid: string;
  index: number;
  state: "running" | "ok" | "fail";
  error?: string | null;
}

export interface ModEvent {
  up: boolean;
  version?: string | null;
}

export interface HopRef {
  kind: HopKind | string;
  ref: string;
}

export type HopPatch = Partial<Pick<Hop, "socket" | "fast" | "reserve" | "lock">> & { type?: string; ref?: string; parallel?: string[] };

export interface HopMenuState {
  hop_id?: string | null;
  service?: boolean;
  types?: Record<string, string | null>;
  current_type?: string | null;
  lock?: string | null;
  socket?: string | null;
  fast?: string | null;
  reserve?: string | null;
  auto?: string | null;
  left?: string | null;
  right?: string | null;
  remove?: string | null;
  sets_for?: string[];
  wg_conflicts?: string[];
  wg_conflict_items?: { index: number; sid?: string; port?: number | null; running?: boolean; apps?: string[]; text: string }[];
}

export interface ReservePreview {
  nodes_to_stop: { sid?: string; name: string; port?: number | null }[];
  problem?: string | null;
}

export interface AwgPreview {
  plan: { keep: string; keep_name: string; drop: string[]; drop_names: string[] }[];
  text?: string;
}

export interface GlobeResult {
  ip?: string | null;
  country?: string | null;
  ms?: number | null;
  error?: string | null;
  started?: boolean;
  ok?: boolean;
  chain?: Chain;
}

/** ⚙ "Скорость обновлений" (API.md "Speed presets"): one preset of GET /api/settings/chains_speed. */
export type SpeedPresetId = "max" | "fast" | "eco" | "min";
export interface SpeedSummary {
  detect_silent_s: number;
  detect_silent_min_s: number;
  reserve_stale_s: number;
  observatory_exclusion_s: number;
  front_exclusion_s: number;
  watcher_s: number;
  cpu_text: string;
  instant: string[];
}
export interface SpeedPreset {
  id: SpeedPresetId;
  label: string;
  probe_every_s: number;
  reserve_every_s: number;
  observatory_s: number;
  observatory: string;
  front_observatory_s: number;
  front_observatory: string;
  watcher_s: number;
  cpu_pct: [number, number];
  summary: SpeedSummary;
}
export interface ChainsSpeed {
  preset: SpeedPresetId;
  default: SpeedPresetId;
  /** slider order max -> min */
  presets: SpeedPreset[];
  pending_restart: boolean;
  /** running chains whose xray still carries another preset's observatory interval */
  stale: string[];
  /** POST .../apply only */
  restarted?: string[];
}
