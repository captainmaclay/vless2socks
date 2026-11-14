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
  clone_of?: string | null;
  apps?: ChainApp[];
  standard?: boolean;
  units?: Unit[];
  can_add_left?: string | null;
  can_add_right?: string | null;
  bridge?: BridgeInfo | null;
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
  max_subs?: number;
  hop_types?: string[];
}

export interface AppState {
  chains: Chain[];
  nodes: NodeInfo[];
  sets: SetInfo[];
  failover_sets?: string[];
  meta: Meta;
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

export type HopPatch = Partial<Pick<Hop, "socket" | "fast" | "reserve" | "lock">> & { type?: string; ref?: string };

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
