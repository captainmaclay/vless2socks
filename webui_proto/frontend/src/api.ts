import { ApiError, mockRequest, mockSubscribe } from "./mock";
import type {
  AppState, AwgPreview, Chain, ChainApp, CheckEvent, GlobeResult, HopMenuState, HopPatch, HopRef, ModEvent, NodeInfo, ReservePreview, SetInfo,
  StatusEvent,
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

export async function fetchState(): Promise<AppState> {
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
const ch = (cid: string) => `/api/chains/${enc(cid)}`;
const hp = (cid: string, i: number) => `${ch(cid)}/hops/${i}`;
export const api = {
  showMain: () => request<{ ok: boolean }>("POST", "/api/main"),
  showTk: () => request<{ ok: boolean }>("POST", "/api/mod/show_tk"),
  createChain: (name?: string, hops?: HopRef[]) => request<Chain>("POST", "/api/chains", { name, hops }),
  deleteChain: (cid: string) => request("DELETE", ch(cid)),
  renameChain: (cid: string, name: string) => request<Chain>("POST", `${ch(cid)}/rename`, { name }),
  cloneChain: (cid: string) => request<Chain>("POST", `${ch(cid)}/clone`),
  setEnabled: (cid: string, enabled: boolean) => request<Chain>("PATCH", ch(cid), { enabled }),
  start: (cid: string) => request<Chain>("POST", `${ch(cid)}/start`),
  stop: (cid: string) => request<Chain>("POST", `${ch(cid)}/stop`),
  check: (cid: string) => request<Chain>("POST", `${ch(cid)}/check`),
  insertHop: (cid: string, index: number, r: HopRef) => request<Chain>("POST", `${ch(cid)}/hops`, { index, ...r }),
  replaceHop: (cid: string, index: number, r: HopRef) => request<Chain>("PUT", hp(cid, index), r),
  deleteHop: (cid: string, index: number) => request<Chain>("DELETE", hp(cid, index)),
  patchHop: (cid: string, index: number, p: HopPatch) => request<Chain>("PATCH", hp(cid, index), p),
  moveHop: (cid: string, index: number, delta: -1 | 1) => request<Chain>("POST", `${hp(cid, index)}/move`, { delta }),
  setAuto: (cid: string, index: number, on: boolean) => request<Chain>("POST", `${hp(cid, index)}/auto`, { on }),
  bindSets: (cid: string, index: number, set_ids: string[]) => request<Chain>("POST", `${hp(cid, index)}/sets`, { set_ids }),
  candidates: (cid: string, index: number, mode: "insert" | "replace") =>
    request<(NodeInfo & { problem: string | null })[]>("GET", `${ch(cid)}/candidates?index=${index}&mode=${mode}`),
  hopMenu: (cid: string, index: number) => request<HopMenuState>("GET", `${hp(cid, index)}/menu`),
  globe: (cid: string, index: number) => request<GlobeResult>("POST", `${hp(cid, index)}/globe`, {}),
  reservePreview: (cid: string, index: number) => request<ReservePreview>("GET", `${hp(cid, index)}/reserve_preview`),
  stopNode: (port: number) => request("POST", "/api/nodes/stop", { port }),
  chrome: (cid: string) => request("POST", `${ch(cid)}/chrome`),
  checkAll: () => request("POST", "/api/check_all"),
  // failover units
  addSub: (cid: string) => request<Chain>("POST", `${ch(cid)}/subs`),
  removeSub: (cid: string, uid: string) => request<Chain>("DELETE", `${ch(cid)}/subs/${enc(uid)}`),
  unitHop: (cid: string, uid: string, ref: string) => request<Chain>("PUT", `${ch(cid)}/subs/${enc(uid)}/hop`, { kind: "proxy", ref }),
  setStandard: (cid: string, on: boolean) => request<Chain>("POST", `${ch(cid)}/standard`, { on }),
  selectSystemProfile: () => request<{ ids: string[] }>("GET", "/api/select/system_profile"),
  selectStandard: (ids: string[]) =>
    request<{ ok: string[]; skip: string[]; fail: { id: string; reason: string }[] }>("POST", "/api/select/standard", { ids }),
  // favorites sets
  createSet: (name: string, types: string[], proxies: string[]) => request<SetInfo>("POST", "/api/sets", { name, types, proxies }),
  updateSet: (id: string, p: { name?: string; proxies?: string[]; types?: string[] }) => request<SetInfo>("PUT", `/api/sets/${enc(id)}`, p),
  deleteSet: (id: string) => request<{ ok: boolean; unbound_hops?: number }>("DELETE", `/api/sets/${enc(id)}`),
  getFailover: () => request<{ sets: string[] }>("GET", "/api/settings/failover"),
  putFailover: (sets: string[]) => request<{ sets: string[] }>("PUT", "/api/settings/failover", { sets }),
  // service On-Bridge chain: hop 1 bridge
  bridgeSource: (cid: string, source: "group" | "sets", set_ids?: string[]) => request<Chain>("POST", `${ch(cid)}/bridge/source`, { source, set_ids }),
  bridgeAddSets: (cid: string, set_ids: string[]) => request<Chain>("POST", `${ch(cid)}/bridge/sets`, { set_ids }),
  bridgeRemoveSet: (cid: string, sid: string) => request<Chain>("DELETE", `${ch(cid)}/bridge/sets/${enc(sid)}`),
  bridgeExclude: (cid: string, sid: string, on: boolean) => request<Chain>("POST", `${ch(cid)}/bridge/exclude`, { sid, on }),
  bridgeDrop: (cid: string) => request<Chain & { dropped?: { old: string; new: string } }>("POST", `${ch(cid)}/bridge/drop`),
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
