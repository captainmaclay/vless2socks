import { ApiError, mockRequest, mockSubscribe } from "./mock";
import type {
  DonorsInfo, ReserveApplyReply, ReserveInfo, ReserveSlot,
  AppState, AwgPreview, Chain, ChainApp, CheckEvent, GlobeResult, HopMenuState, HopPatch, HopRef, ModEvent, NodeInfo, ReservePreview, SetInfo,
  DirectSetReply, StatusEvent, SystemTun, SystemTunMode, ChainsSpeed, SpeedPresetId,
} from "./types";

let mock = new URLSearchParams(location.search).has("mock");

export const isMock = () => mock;
export const enableMock = () => { mock = true; };

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  if (mock) return (await mockRequest(method, path, body)) as T;
  const res = await fetch(path, {
    method,
    headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const j = await res.json();
      if (j?.detail) detail = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
    } catch { /* not json */ }
    throw new ApiError(res.status, detail);
  }
  const text = await res.text();
  return (text ? JSON.parse(text) : {}) as T;
}

/** /api/state. A failure in the BUILT app (served by the host) is a host that is starting / restarting: retry with
 * backoff, never drop into demo data - it used to stick the live window in "песочница" until a reload (17.11.2026).
 * The silent fallback to mock stays only for `vite dev` without a backend; tests open the sandbox with ?mock=1. */
export async function fetchState(): Promise<AppState> {
  if (!mock && !import.meta.env.DEV) {
    for (let i = 0; ; i++) {
      try {
        return await request<AppState>("GET", "/api/state");
      } catch (e) {
        if (i >= 30) throw e;
        await new Promise((r) => setTimeout(r, Math.min(500 * (i + 1), 3000)));
      }
    }
  }
  try {
    return await request<AppState>("GET", "/api/state");
  } catch (e) {
    if (mock) throw e;
    enableMock();
    window.dispatchEvent(new CustomEvent("v2s-mock-fallback"));
    return await request<AppState>("GET", "/api/state");
  }
}

const enc = encodeURIComponent;
/** "cid#uid": hop 1 of failover sub-chain `uid` - the hop endpoints get ?unit=uid (17.11.2026). */
const sp = (cid: string): [string, string] => { const k = cid.indexOf("#"); return k < 0 ? [cid, ""] : [cid.slice(0, k), cid.slice(k + 1)]; };
const ch = (cid: string) => `/api/chains/${enc(sp(cid)[0])}`;
const hp = (cid: string, i: number) => `${ch(cid)}/hops/${i}`;
/** the ?unit= query of a scoped id ("" - the chain itself); `sep` "&" after an existing query */
const uq = (cid: string, sep = "?") => { const u = sp(cid)[1]; return u ? `${sep}unit=${enc(u)}` : ""; };
/** The id for the hop 1 endpoints of a chain view: a sub-chain view (Chain.unit) - "cid#uid", else the chain id. */
export const scoped = (c: Pick<Chain, "id" | "unit">, index = 0) => (c.unit && index === 0 ? `${c.id}#${c.unit}` : c.id);
/** ?n= of /api/reserve (slot 1 keeps the old path) */
const rq = (n: ReserveSlot) => (n === 1 ? "" : `?n=${n}`);
export const api = {
  showMain: () => request<{ ok: boolean }>("POST", "/api/main"),
  showTk: () => request<{ ok: boolean }>("POST", "/api/mod/show_tk"),
  popoutChains: () => request<{ ok: boolean }>("POST", "/api/window/chains"),
  createChain: (name?: string, hops?: HopRef[]) => request<Chain>("POST", "/api/chains", { name, hops }),
  deleteChain: (cid: string) => request("DELETE", ch(cid)),
  renameChain: (cid: string, name: string) => request<Chain>("POST", `${ch(cid)}/rename`, { name }),
  cloneChain: (cid: string) => request<Chain>("POST", `${ch(cid)}/clone`),
  setEnabled: (cid: string, enabled: boolean) => request<Chain>("PATCH", ch(cid), { enabled }),
  setTunBypass: (cid: string, tun_bypass: boolean) => request<Chain>("PATCH", ch(cid), { tun_bypass }),
  setThroughMain: (cid: string, through_main: boolean) => request<Chain>("PATCH", ch(cid), { through_main }),
  setAllowRuBy: (cid: string, allow_ru_by: boolean) => request<Chain>("PATCH", ch(cid), { allow_ru_by }),
  setTelegramProxy: (cid: string, telegram_proxy: boolean) => request<Chain>("PATCH", ch(cid), { telegram_proxy }),
  /** null - back to settings "parallel_main_default" */
  setParallelMain: (cid: string, parallel_main: boolean | null) => request<Chain>("PATCH", ch(cid), { parallel_main }),
  setDupVps: (cid: string, dup_vps: boolean) => request<Chain>("PATCH", ch(cid), { dup_vps }),
  start: (cid: string) => request<Chain>("POST", `${ch(cid)}/start`),
  stop: (cid: string) => request<Chain>("POST", `${ch(cid)}/stop`),
  check: (cid: string) => request<Chain>("POST", `${ch(cid)}/check`),
  insertHop: (cid: string, index: number, r: HopRef) => request<Chain>("POST", `${ch(cid)}/hops`, { index, ...r }),
  replaceHop: (cid: string, index: number, r: HopRef) => request<Chain>("PUT", hp(cid, index) + uq(cid), r),
  deleteHop: (cid: string, index: number) => request<Chain>("DELETE", hp(cid, index)),
  patchHop: (cid: string, index: number, p: HopPatch) => request<Chain>("PATCH", hp(cid, index) + uq(cid), p),
  moveHop: (cid: string, index: number, delta: -1 | 1) => request<Chain>("POST", `${hp(cid, index)}/move`, { delta }),
  setAuto: (cid: string, index: number, on: boolean) => request<Chain>("POST", `${hp(cid, index)}/auto${uq(cid)}`, { on }),
  nextSetNode: (cid: string, index: number) => request<Chain & { picked?: string }>("POST", `${hp(cid, index)}/next${uq(cid)}`),
  bindSets: (cid: string, index: number, set_ids: string[]) => request<Chain>("POST", `${hp(cid, index)}/sets${uq(cid)}`, { set_ids }),
  candidates: (cid: string, index: number, mode: "insert" | "replace" | "parallel") =>
    request<(NodeInfo & { problem: string | null })[]>("GET", `${ch(cid)}/candidates?index=${index}&mode=${mode}${uq(cid, "&")}`),
  hopMenu: (cid: string, index: number) => request<HopMenuState>("GET", `${hp(cid, index)}/menu${uq(cid)}`),
  globe: (cid: string, index: number) => request<GlobeResult>("POST", `${hp(cid, index)}/globe${uq(cid)}`, {}),
  /** "＋ параллельно": a parallel reserve node of hop `index` ("Резервный узел"), optionally backed by favorites set(s) */
  addParallel: (cid: string, index: number, sid?: string, sets?: string[]) =>
    request<Chain>("POST", `${hp(cid, index)}/parallel${uq(cid)}`, sets?.length ? (sid ? { sid, sets } : { sets }) : { sid }),
  removeParallel: (cid: string, index: number, sid: string) => request<Chain>("DELETE", `${hp(cid, index)}/parallel/${enc(sid)}${uq(cid)}`),
  reservePreview: (cid: string, index: number) => request<ReservePreview>("GET", `${hp(cid, index)}/reserve_preview`),
  stopNode: (port: number) => request("POST", "/api/nodes/stop", { port }),
  chrome: (cid: string) => request("POST", `${ch(cid)}/chrome`),
  checkAll: () => request("POST", "/api/check_all"),
  // failover units
  addSub: (cid: string) => request<Chain>("POST", `${ch(cid)}/subs`),
  removeSub: (cid: string, uid: string) => request<Chain>("DELETE", `${ch(cid)}/subs/${enc(uid)}`),
  unitHop: (cid: string, uid: string, ref: string) => request<Chain>("PUT", `${ch(cid)}/subs/${enc(uid)}/hop`, { kind: "proxy", ref }),
  /** the chain as sub-chain `uid` sees it (its hop 1 + the shared hops 2..N) */
  unitView: (cid: string, uid: string) => request<Chain>("GET", `${ch(cid)}/units/${enc(uid)}`),
  patchUnit: (cid: string, uid: string, p: HopPatch & { auto?: boolean; set_ids?: string[] }) =>
    request<Chain>("PATCH", `${ch(cid)}/units/${enc(uid)}`, p),
  /** "★ сделать основной": the sub-chain becomes the main unit, the main one - that sub-chain */
  promoteUnit: (cid: string, uid: string) => request<Chain>("POST", `${ch(cid)}/units/${enc(uid)}/promote`),
  setStandard: (cid: string, on: boolean) => request<Chain>("POST", `${ch(cid)}/standard`, { on }),
  selectSystemProfile: () => request<{ ids: string[] }>("GET", "/api/select/system_profile"),
  selectStandard: (ids: string[]) =>
    request<{ ok: string[]; skip: string[]; fail: { id: string; reason: string }[] }>("POST", "/api/select/standard", { ids }),
  // favorites sets
  createSet: (name: string, types: string[], proxies: string[]) => request<SetInfo>("POST", "/api/sets", { name, types, proxies }),
  updateSet: (id: string, p: { name?: string; proxies?: string[]; types?: string[] }) => request<SetInfo>("PUT", `/api/sets/${enc(id)}`, p),
  deleteSet: (id: string) => request<{ ok: boolean; unbound_hops?: number }>("DELETE", `/api/sets/${enc(id)}`),
  /** ⚙ "Скорость обновлений": settings "chains_speed_preset" (API.md "Speed presets") */
  getChainsSpeed: () => request<ChainsSpeed>("GET", "/api/settings/chains_speed"),
  putChainsSpeed: (preset: SpeedPresetId) => request<ChainsSpeed>("PUT", "/api/settings/chains_speed", { preset }),
  applyChainsSpeed: () => request<ChainsSpeed>("POST", "/api/settings/chains_speed/apply"),
  getParallelDefault: () => request<{ enabled: boolean }>("GET", "/api/settings/parallel_main_default"),
  putParallelDefault: (enabled: boolean) => request<{ enabled: boolean }>("PUT", "/api/settings/parallel_main_default", { enabled }),
  /** ⚙ / chain card "Резервный узел": settings "parallel_nodes" */
  getParallelNodes: () => request<{ enabled: boolean }>("GET", "/api/settings/parallel_nodes"),
  putParallelNodes: (enabled: boolean) => request<{ enabled: boolean }>("PUT", "/api/settings/parallel_nodes", { enabled }),
  /** "Резервный узел" (RESERVE_CHAIN_CONTRACT.md): the reserve service chain, default_all, where "@reserve" stands */
  /** slot n: 1 - "Резервный узел" (the old path, no ?n), 2 - "Резервный узел 2" (?n=2) */
  getReserve: (n: ReserveSlot = 1) => request<ReserveInfo>("GET", `/api/reserve${rq(n)}`),
  putReserve: (
    p: {
      default_all?: boolean;
      chain_mode?: SystemTunMode;
      entry_sets?: string[];
      exit_sets?: string[];
    },
    n: ReserveSlot = 1,
  ) => request<ReserveInfo>("PUT", `/api/reserve${rq(n)}`, p),
  /** "@reserve" / "@reserve2" to every hop of the chain (no hop) / to hop `hop` / to hop 1 of sub-chain `unit` */
  applyReserve: (cid: string, hop?: number | null, unit?: string | null, n: ReserveSlot = 1) =>
    request<ReserveApplyReply>("POST", `/api/reserve/apply${rq(n)}`, { cid, ...(hop != null ? { hop } : {}), ...(unit ? { unit } : {}), ...(n !== 1 ? { n } : {}) }),
  unapplyReserve: (cid: string, hop?: number | null, unit?: string | null, n: ReserveSlot = 1) =>
    request<ReserveApplyReply>("DELETE", `/api/reserve/apply${rq(n)}`, { cid, ...(hop != null ? { hop } : {}), ...(unit ? { unit } : {}), ...(n !== 1 ? { n } : {}) }),
  /** ⚙ "Резервный узел 2": settings "reserve2" {enabled} (stored; works only with "parallel_nodes" on) */
  getReserve2: () => request<{ enabled: boolean }>("GET", "/api/settings/reserve2"),
  putReserve2: (enabled: boolean) => request<{ enabled: boolean }>("PUT", "/api/settings/reserve2", { enabled }),
  /** ⚙ "Донор прокси вне очереди": settings "donor_nodes" */
  getDonorNodes: () => request<{ enabled: boolean }>("GET", "/api/settings/donor_nodes"),
  putDonorNodes: (enabled: boolean) => request<{ enabled: boolean }>("PUT", "/api/settings/donor_nodes", { enabled }),
  getDonors: () => request<DonorsInfo>("GET", "/api/donors"),
  /** ⚙ "Общие VLESS-прокси Главного и Резервного": settings "main_reserve_shared_vless" */
  getSharedVless: () => request<{ enabled: boolean }>("GET", "/api/settings/main_reserve_shared_vless"),
  putSharedVless: (enabled: boolean) => request<{ enabled: boolean }>("PUT", "/api/settings/main_reserve_shared_vless", { enabled }),
  /** ⚙ "Расширенные настройки": settings "tun_allow_tethering_adapters" */
  getTunTethering: () => request<{ enabled: boolean }>("GET", "/api/settings/tun_allow_tethering_adapters"),
  putTunTethering: (enabled: boolean) => request<{ enabled: boolean }>("PUT", "/api/settings/tun_allow_tethering_adapters", { enabled }),
  getFailover: () => request<{ sets: string[] }>("GET", "/api/settings/failover"),
  putFailover: (sets: string[]) => request<{ sets: string[] }>("PUT", "/api/settings/failover", { sets }),
  // ⚙ the main node (System TUN)
  getSystemTun: () => request<SystemTun>("GET", "/api/settings/system_tun"),
  putSystemTun: (p: {
    enabled?: boolean;
    port?: number;
    tun_name?: string;
    main2_enabled?: boolean;
    port2?: number;
    tun_slot?: 1 | 2;
    chains_slot?: 1 | 2;
    mode?: SystemTunMode;
    entry_sets?: string[];
    exit_sets?: string[];
    mode2?: SystemTunMode;
    entry_sets2?: string[];
    exit_sets2?: string[];
  }) =>
    request<SystemTun>("PUT", "/api/settings/system_tun", p),
  // the direct set of the main node ("Главный узел - прямые")
  directRefresh: () => request<DirectSetReply>("POST", "/api/settings/system_tun/direct/refresh"),
  directAdd: (sid: string) => request<DirectSetReply>("POST", "/api/settings/system_tun/direct", { sid }),
  directRemove: (sid: string) => request<DirectSetReply>("DELETE", `/api/settings/system_tun/direct/${enc(sid)}`),
  // service On-Bridge chain: hop 1 bridge
  bridgeSource: (cid: string, source: "group" | "sets", set_ids?: string[]) => request<Chain>("POST", `${ch(cid)}/bridge/source${uq(cid)}`, { source, set_ids }),
  bridgeAddSets: (cid: string, set_ids: string[]) => request<Chain>("POST", `${ch(cid)}/bridge/sets${uq(cid)}`, { set_ids }),
  bridgeRemoveSet: (cid: string, sid: string) => request<Chain>("DELETE", `${ch(cid)}/bridge/sets/${enc(sid)}${uq(cid)}`),
  bridgeExclude: (cid: string, sid: string, on: boolean) => request<Chain>("POST", `${ch(cid)}/bridge/exclude${uq(cid)}`, { sid, on }),
  bridgeDrop: (cid: string) => request<Chain & { dropped?: { old: string; new: string } }>("POST", `${ch(cid)}/bridge/drop${uq(cid)}`),
  restoreBridge: (cid: string, ref?: string) => request<Chain>("POST", `${ch(cid)}/bridge/restore`, ref ? { ref } : {}),
  // App.exe page
  apps: (cid: string) => request<ChainApp[]>("GET", `${ch(cid)}/apps`),
  addApp: (cid: string, exe: string) => request<Chain>("POST", `${ch(cid)}/apps`, { exe }),
  removeApp: (cid: string, sys: string) => request<Chain>("DELETE", `${ch(cid)}/apps/${enc(sys)}`),
  openPath: (path: string) => request<{ ok: boolean; mock?: boolean }>("POST", "/api/open_path", { path }),
  focus: (cid: string) => request("POST", `${ch(cid)}/focus`),
  // ⚙ copies of AmneziaWG
  awgPreview: () => request<AwgPreview>("GET", "/api/dedupe_awg"),
  awgDedupe: () => request<{ ok?: boolean; deleted?: number | string[]; refused?: unknown[]; text?: string }>("POST", "/api/dedupe_awg"),
};

export interface LiveHandlers {
  status: (e: StatusEvent) => void;
  mod?: (e: ModEvent) => void;
  changed?: () => void;
  check?: (e: CheckEvent) => void;
  chrome?: (e: { cid: string; ok: boolean; error?: string | null }) => void;
}

/** Live status: SSE /api/events "status" + "mod" (or the mock ticker). Returns the unsubscribe function. */
export function subscribeStatus(h: LiveHandlers): () => void {
  if (mock) return mockSubscribe(h);
  const es = new EventSource("/api/events");
  const on = <T,>(name: string, fn?: (e: T) => void) =>
    es.addEventListener(name, (m) => {
      try { fn?.(JSON.parse((m as MessageEvent).data || "{}")); } catch { /* bad event */ }
    });
  on("status", h.status);
  on("mod", h.mod);
  on("changed", () => h.changed?.());
  on("check", h.check);
  on("chrome", h.chrome);
  return () => es.close();
}
