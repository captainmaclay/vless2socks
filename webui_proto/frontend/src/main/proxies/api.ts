/** Прокси tab: types, queries and actions (/api/main/proxies..., docs/main/api_proxies.md). No reply carries a link,
 * key or password except GET /proxies/{sid}/secret and POST /proxies/{sid}/export_conf (explicit user actions). */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { create } from "zustand";
import { ApiError, mget, mpatch, mpost, mput, useMainEvent } from "../api";

export type Proto = "vless" | "socks5" | "wireguard" | "amneziawg" | "openvpn";
export const PROTOS: { key: Proto; title: string }[] = [
  { key: "vless", title: "VLESS" }, { key: "socks5", title: "SOCKS5" }, { key: "wireguard", title: "WireGuard" },
  { key: "amneziawg", title: "AmneziaWG" }, { key: "openvpn", title: "OpenVPN" },
];
export type NodeState = "stopped" | "starting" | "running" | "stopping" | "error" | "reserved";
export type AwgEngineChoice = "" | "auto" | "mihomo" | "xray-native" | "awg-wireproxy";
export interface AwgProbe {
  ok: boolean;
  tcp_http_ok: boolean;
  tls_ok: boolean;
  udp_ok: boolean | null;
  ms: number | null;
  stage: string;
  error: string;
  checked_at: number;
}

export interface Row {
  sid: string; name: string; order: number; port: number; flag: string; country: string; proto: Proto | "";
  has_url: boolean; state: NodeState; running: boolean; healthy: boolean; transitioning: boolean;
  unhealthy?: boolean; upstream_reason?: string;
  awg_engine?: AwgEngineChoice; awg_active_engine?: string; awg_probe?: AwgProbe | null;
  system_proxy: boolean; work_proxy: boolean; telegram_proxy: boolean; bridge: boolean; onbridge: boolean;
  reserved: boolean; groups: string[]; killswitch: boolean;
  /** "Напрямую, мимо TUN" (instances.json "tun_bypass") */
  tun_bypass?: boolean;
  /** Watcher stop-list / back-off pause (runtime/watcher_backoff.json): "stop" | "pause" | "" */
  hold?: Hold;
  /** pause end: Unix time (0 = no pause) and "HH:MM" */
  hold_until?: number;
  hold_text?: string;
}

export type Hold = "stop" | "pause" | "";
export type HoldAction = "stop" | "unstop" | "pause" | "unpause";
export const HOLD_TIP: Record<"stop" | "pause", string> = {
  stop: "В стоп-листе: Watcher и авторотация не запускают, не поднимают и не останавливают этот узел. Ручной старт работает.",
  pause: "Пауза Watcher: узел несколько раз подряд не поднялся. До конца паузы Watcher и авторотация его не трогают (10 мин → 30 мин → 2 ч → 6 ч). Успешная работа или ручной старт снимают паузу.",
};
export const holdLabel = (r: Pick<Row, "hold" | "hold_text">): string =>
  r.hold === "stop" ? "стоп-лист" : r.hold === "pause" ? `пауза до ${r.hold_text ?? ""}`.trim() : "";

export interface Detail extends Omit<Row, "reserved"> {
  host: string; listen: string; http_port: number; order_text: string; geo_text: string; verified: boolean;
  upstream_summary: string; on_bridge_classic: boolean;
  onbridge_chain: { id: string; name: string; text: string } | null; onbridge_refusal: string;
  chain_bridge: { chain: string; port: number | null; text: string } | null;
  reserved: { chain?: string; name?: string } | null; reserve_reason: string; route_lock: string;
  tag_label: { text: string; color: string }; subscription: string;
  ip: { ip: string; flag: string; country: string; summary: string; confirmed: boolean; stable_days: number; at: number };
  globe: "idle" | "checking" | "ok" | "fail"; ks_check: { state: string; text: string } | null; log_seq: number;
  mock?: boolean;
}

export interface ListData { items: Row[]; workspace: { id: string; name: string } | null; classic_onbridge: number }
export interface Group { id: string; name: string }

export const QK = {
  all: ["main", "proxies"] as const,
  list: ["main", "proxies", "list"] as const,
  node: (sid: string) => ["main", "proxies", "node", sid] as const,
  groups: ["main", "proxies", "groups"] as const,
};

const enc = encodeURIComponent;
export const P = (sid: string, tail = "") => `/proxies/${enc(sid)}${tail}`;

export const useList = () => useQuery({ queryKey: QK.list, queryFn: () => mget<ListData>("/proxies"), staleTime: 5_000 });
export const useNode = (sid: string | undefined) =>
  useQuery({ queryKey: QK.node(sid ?? ""), queryFn: async () => (await mget<{ node: Detail }>(P(sid!))).node, enabled: !!sid, staleTime: 3_000 });
export const useGroups = () =>
  useQuery({ queryKey: QK.groups, queryFn: async () => (await mget<{ groups: Group[] }>("/proxies/groups")).groups, staleTime: 30_000 });

/** SSE: node states / set changes refresh the list; checks of the watched node refresh its panel. */
export function useProxiesEvents(current?: string) {
  const qc = useQueryClient();
  useMainEvent("nodes.states", (d: { states?: { sid: string }[] }) => {
    void qc.invalidateQueries({ queryKey: QK.list });
    if (current && d?.states?.some((s) => s.sid === current)) void qc.invalidateQueries({ queryKey: QK.node(current) });
  });
  useMainEvent("nodes.changed", () => void qc.invalidateQueries({ queryKey: QK.list }));
  useMainEvent("proxies.holds", () => {   // the Watcher paused / released a node (no state change of its own)
    void qc.invalidateQueries({ queryKey: QK.list });
    if (current) void qc.invalidateQueries({ queryKey: QK.node(current) });
  });
  useMainEvent("proxies.check", (d: { sid?: string }) => {
    if (d?.sid) void qc.invalidateQueries({ queryKey: QK.node(d.sid) });
  });
}

/** Put a fresh node reply into the cache and refresh the list. */
export function useSetNode() {
  const qc = useQueryClient();
  return (n: Detail | undefined) => {
    if (n) {
      qc.setQueryData(QK.node(n.sid), n);
      const row: Row = { ...n, reserved: !!n.reserved };
      qc.setQueryData<ListData>(QK.list, (old) => old && {
        ...old, items: old.items.some((x) => x.sid === n.sid) ? old.items.map((x) => (x.sid === n.sid ? { ...x, ...pickRow(row) } : x)) : [...old.items, pickRow(row)],
      });
    }
    void qc.invalidateQueries({ queryKey: QK.list });
  };
}

const ROW_KEYS: (keyof Row)[] = ["sid", "name", "order", "port", "flag", "country", "proto", "has_url", "state", "running", "healthy",
  "transitioning", "unhealthy", "upstream_reason", "awg_engine", "awg_active_engine", "awg_probe",
  "system_proxy", "work_proxy", "telegram_proxy", "bridge", "onbridge", "reserved", "groups", "killswitch", "tun_bypass", "hold", "hold_until", "hold_text"];
const pickRow = (r: Row): Row => Object.fromEntries(ROW_KEYS.map((k) => [k, r[k]])) as unknown as Row;

export const api = {
  add: (name = "") => mpost<{ node: Detail }>("/proxies", { name }),
  patch: (sid: string, body: Record<string, unknown>) => mpatch<{ node: Detail }>(P(sid), body),
  toggle: (sid: string) => mpost<{ node: Detail; action: string }>(P(sid, "/toggle")),
  hold: (sid: string, action: HoldAction) => mpost<{ node: Detail; action: HoldAction }>(P(sid, "/hold"), { action }),
  apply: (sid: string, body: Record<string, unknown>) => mpost<{ node: Detail; action: string }>(P(sid, "/apply"), body),
  secret: (sid: string) => mget<{ url: string; proto: string }>(P(sid, "/secret")),
  form: (sid: string) => mget<{ form: UpstreamForm }>(P(sid, "/upstream")),
  setUpstream: (sid: string, body: Record<string, unknown>) => mput<{ node: Detail; needs_restart: boolean }>(P(sid, "/upstream"), body),
  setOpenvpn: (sid: string, body: Record<string, unknown>) => mput<{ node: Detail; needs_restart: boolean }>(P(sid, "/openvpn"), body),
  parseConf: (text: string, kind: string) => mpost<{ kind: Proto; switched_to_awg: boolean; fields: WgFields }>("/proxies/parse_conf", { text, kind }),
  exportConf: (sid: string, fields: unknown, kind: string) => mpost<{ text: string }>(P(sid, "/export_conf"), { fields, kind }),
  freePort: (sid: string) => mpost<{ ok_kill: boolean; message: string; node: Detail }>(P(sid, "/free_port")),
  verifyKs: (sid: string) => mpost<{ started: boolean; node: Detail }>(P(sid, "/verify_killswitch")),
  checkGeo: (sid: string) => mpost<{ started: boolean; node: Detail }>(P(sid, "/check_geo")),
  globe: (sid: string) => mpost<{ started: boolean; node: Detail }>(P(sid, "/globe")),
  ipHistory: (sid: string) => mget<IpHistory>(P(sid, "/ip_history")),
  log: (sid: string, after = 0) => mget<{ seq: number; lines: string[] }>(P(sid, `/log?after=${after}`)),
  watch: (sid: string) => mpost(P(sid, "/watch")),
  groupCreate: (name: string, sid?: string) => mpost<{ group: Group; node?: Detail }>("/proxies/groups", sid ? { name, sid } : { name }),
  deleteCheck: (sids: string[]) => mpost<DeleteCheck>("/proxies/delete_check", { sids }),
  wsRemove: (sids: string[]) => mpost<{ removed: number; workspace: { id: string; name: string } }>("/proxies/ws_remove", { sids }),
  del: (sids: string[]) => mpost<{ deleted: string[]; refused: { sid: string; reason: string }[] }>("/nodes/delete", { sids }),
  onbridge: (sid: string, on: boolean) => mpost<{ node: Detail }>(P(sid, "/onbridge"), { on }),
  obGet: (sid: string) => mget<ObView>(P(sid, "/onbridge")),
  obPool: (sid: string, pref: string, exclude: string[]) => mput<ObView>(P(sid, "/onbridge/pool"), { pref, exclude }),
  obSource: (sid: string, source: string, set_ids: string[]) => mpost<ObView>(P(sid, "/onbridge/source"), { source, set_ids }),
  obDrop: (sid: string) => mpost<ObView>(P(sid, "/onbridge/drop")),
  migratePlan: () => mget<{ plan: MigrateRow[] }>("/proxies/onbridge_migrate"),
  migrate: () => mpost<{ plan: MigrateRow[]; backup: string; done: string[]; skip: string[]; errors: unknown[] }>("/proxies/onbridge_migrate"),
  batchRead: (text: string, files: B64File[]) => mpost<{ token: string; rows: BatchRow[] }>("/conf_batch/read", { text, files }),
  batchAdd: (token: string, items: { i: number; name: string }[]) => mpost<{ created: { sid: string; name: string; port: number }[] }>("/conf_batch/add", { token, items }),
  subPreview: (url: string) => mpost<SubPreview>("/subscriptions/preview", { url }),
  subAdd: (body: Record<string, unknown>) => mpost<SubResult>("/subscriptions", body),
  ovpnStatus: () => mget<{ installed: boolean; exe: string; install: { state: string; text: string } }>("/openvpn/status"),
  ovpnInstall: () => mpost<{ started: boolean }>("/openvpn/install"),
};

export interface WgFields {
  name?: string; address?: string; port?: number | string; public_key?: string; local_address?: string; allowed_ips?: string;
  dns?: string; mtu?: number | string; keepalive?: number | string; awg_text?: string; has_private_key?: boolean; has_psk?: boolean;
  private_key?: string; psk?: string;
}
export interface UpstreamForm { proto: Proto | ""; has_url: boolean; valid: boolean; fields: Record<string, any> } // eslint-disable-line @typescript-eslint/no-explicit-any
export interface IpHistory { head: string; days: number; rows: { kind: string; from: number; to: number; n: number; result: string; ip: string; info: string }[] }
export interface DeleteCheck { workspace: { id: string; name: string } | null; locked: { sid: string; name: string; reason: string }[]; last: boolean; names: { sid: string; name: string; port: number }[] }
export interface ObView {
  chain: { id: string; name: string }; source: "group" | "sets"; sets: { id: string; name: string; n: number; checked: boolean; why: string }[];
  bridges: { sid: string; name: string; port: number; state: string; ip: string; in_pool: boolean; now: boolean }[];
  pref: string; now: string; now_text: string; node: { sid: string; name: string; port: string };
}
export interface MigrateRow { sid: string; name: string; port: number; proto: string; action: "chain" | "skip" | string; why: string; note: string; pref_name: string }
export interface B64File { name: string; b64: string }
export interface BatchRow { i: number; name: string; kind: string; type_title: string; badge: string; endpoint: string; error: string; duplicate: string | boolean; checked: boolean }
export interface SubPreview { token: string; count: number; duplicates: number; unsupported: number; invalid: number; route: string; url_host: string }
export interface SubResult { ports: number[]; group_id: string | null; group_name: string; subscription: string; created: string[] }

export async function fileB64(f: File): Promise<B64File> {
  const buf = new Uint8Array(await f.arrayBuffer());
  let s = "";
  for (let i = 0; i < buf.length; i += 0x8000) s += String.fromCharCode(...buf.subarray(i, i + 0x8000));
  return { name: f.name, b64: btoa(s) };
}

export const isCode = (e: unknown, code: string) => e instanceof ApiError && e.code === code;

// ── one confirm dialog for the whole tab (askConfirm returns a promise) ──
export interface ConfirmReq { title: string; text: string; ok?: string; danger?: boolean }
interface ConfirmStore { req: (ConfirmReq & { resolve: (v: boolean) => void }) | null; set: (r: ConfirmStore["req"]) => void }
export const useConfirm = create<ConfirmStore>((set) => ({ req: null, set: (req) => set({ req }) }));
export const askConfirm = (r: ConfirmReq) =>
  new Promise<boolean>((resolve) => useConfirm.getState().set({ ...r, resolve }));

/** A change of the link of a protected node is refused with code "pinned" until the user confirms it. */
export async function withPinned<T>(run: (confirm: boolean) => Promise<T>): Promise<T | null> {
  try {
    return await run(false);
  } catch (e) {
    if (!isCode(e, "pinned")) throw e;
    const ok = await askConfirm({ title: "Защищённый узел: смена IP", text: (e as Error).message, ok: "Сохранить новую ссылку", danger: true });
    if (!ok) return null;
    return await run(true);
  }
}

export const STATUS_TEXT = (n: Pick<Detail, "state" | "port" | "http_port" | "reserved" | "unhealthy">): string => {
  if (n.state === "error" || (n.unhealthy && n.state !== "stopped" && n.state !== "stopping")) return "Нет подключения";
  switch (n.state) {
    case "running": return `Работает: SOCKS5 :${n.port} | HTTP :${n.http_port}`;
    case "starting": return "Проверка…";
    case "stopping": return "Остановка...";
    case "reserved": return `🔒 зарезервирован цепочкой ${n.reserved?.name ?? ""}`.trim();
    default: return "SOCKS5 — остановлен";
  }
};
