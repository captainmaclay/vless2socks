/** Обзор: data + actions (/api/main/overview/..., /groups..., /watcher..., docs/main/api_overview.md). */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { errText, mdel, mget, mpatch, mpost, mput, useMainEvent } from "../api";

export type Dot = "up" | "starting" | "unhealthy" | "down";
export interface Click { kind: "onbridge" | "chain" | "setup"; sid?: string; chain?: string }
export interface BadgeRow { text: string; color: string | null; kind: string; click?: Click; action?: boolean; edit?: { value: string; validate: string } | null }
export interface CardRow {
  kind: "card"; sid: string; section: string; port: number; dot: Dot; order: number; order_text: string; name: string;
  ports: string; geo: string; geo_color: string | null; ip: string; ip_today: boolean; globe: "green" | "gray" | "red";
  globe_state: "idle" | "checking" | "fail"; bridge: string | null; bridge_text: string; bridge_click: Click | null;
  badges: BadgeRow[]; toggle: { label: string; state: "start" | "stop" | "busy" }; running: boolean;
  transitioning: boolean; reserved: string; system_proxy: boolean;
  /** "Напрямую, мимо TUN" (instances.json "tun_bypass") - the ↗ mark */
  tun_bypass?: boolean;
  /** Chain card marked as Telegram Proxy (read-only in Overview -> sys:telegram) */
  is_chain?: boolean;
  chain_id?: string;
  healthy?: boolean;
  unhealthy?: boolean;
  upstream_reason?: string;
  proto?: string;
  awg_engine?: string;
  awg_active_engine?: string;
  awg_probe?: {
    ok: boolean;
    tcp_http_ok: boolean;
    tls_ok: boolean;
    udp_ok: boolean | null;
    ms: number | null;
    stage: string;
    error: string;
    checked_at: number;
  } | null;
}
export interface HeaderRow {
  kind: "header"; key: string; section: string; icon: string; name: string; count_text: string; count: number;
  renamable: boolean; system: boolean; fixed_order: boolean; menu: "group" | "apps" | null; members: string[];
  actions: boolean; system_running: string[];
}
export interface HintRow { kind: "hint"; text: string; italic: boolean; big: boolean }
export interface TopologyRow { kind: "topology"; key: string; stages: { title: string; value: string; color: string | null }[]; note: string; eye: boolean; eye_open: boolean }
export interface ModButton { name: string; text: string; short: string; accent: boolean; enabled: boolean }
export interface ModHeaderRow {
  kind: "mod_header"; key: string; section: string; mod: string; icon: string; name: string; count_text: string;
  live: boolean; enabled: boolean; start: boolean; button: ModButton | null;
  bulk: { name: string; text: string; min_selected: number; enabled: boolean }[]; reorder: boolean;
}
export interface ModCardRow {
  kind: "mod_card"; mod: string; key: string; section: string; dot: Dot; order_text: string; order_action: boolean;
  name: string; rename_action: boolean; ports: string; geo: string; geo_color: string | null; ip: string; node_sid: string;
  globe: "green" | "gray" | "red" | null; globe_state: string; bridge: string | null; bridge_text: string;
  badges: BadgeRow[]; buttons: ModButton[]; select: string | null; context: boolean;
}
export type Row = CardRow | HeaderRow | HintRow | TopologyRow | ModHeaderRow | ModCardRow;

export interface Pill { key: string; label: string; up: number; total: number; state: "ok" | "partial" | "down" | "none"; icon: string }
export interface WatcherTarget { key: string; id?: string; label: string; count: number; checked: boolean }
export interface Watcher {
  enabled: boolean; targets: string[]; pills: Pill[];
  auto_rotation: { enabled: boolean; vless: number; awg: number; desc: string };
  menu: { all: WatcherTarget; groups: WatcherTarget[]; always: string; hint: string; inactive: string };
}
export interface FilterOption { section: "all" | "type" | "group" | "set"; ref: string; icon: string; name: string; count: number }
export interface View {
  mode: string; filter: { ref: string; by_type: boolean }; running_first: boolean; tabs: string[]; sort_default: boolean;
  filter_target: { kind: string; key: string; name: string; icon: string } | null; filter_count: number; sp_pin_top: boolean;
}
export interface Tab { id: string; title: string; icon: string; system: boolean }
export interface Group { id: string; name: string; count: number }
export interface OvState {
  view: View; tabs: Tab[]; groups: Group[]; filter_options: FilterOption[]; rows: Row[]; visible: string[];
  watcher: Watcher; counts: { total: number; running: number }; scope: { id: string; name: string } | null;
  workspaces: { id: string; name: string }[]; classic_onbridge: number; rev: string; mock?: boolean;
}
export interface NodeMenu {
  sid: string; name: string; killswitch: boolean; tun_bypass?: boolean; onbridge: { on: boolean; disabled: boolean; why: string };
  shows_bridge: boolean; classic_migrate_n: number; flags: { id: string; icon: string; name: string; on: boolean }[];
  lock_reason: string; groups: { id: string; name: string; member: boolean }[];
  workspaces: { id: string; name: string; member: boolean }[];
  apps: { app_sys: string; title: string; position: number }[]; mod_items: { mod: string; text: string; idx: number }[];
}
export interface Brief { sid: string; name: string; port: number }
export interface DeletePreview { items: Brief[]; locked: (Brief & { reason: string })[]; reserved: (Brief & { reason: string })[]; last: boolean; ws: { id: string; name: string } | null }
export interface PickerRow { id: string; title: string; icon: string; count: number; open: boolean }

export const OV_KEY = ["main", "overview"] as const;
const enc = encodeURIComponent;

export function useOverview(reveal: boolean) {
  return useQuery({
    queryKey: [...OV_KEY, "state", reveal],
    queryFn: () => mget<OvState>(`/overview/state${reveal ? "?reveal_host_ip=1" : ""}`),
    staleTime: 5_000, refetchOnWindowFocus: false,
  });
}

interface NodeState { sid: string; running: boolean; healthy: boolean; transitioning: boolean; ip: string; flag: string; country: string }

const dotOf = (s: NodeState): Dot => (s.transitioning ? "starting" : s.running && s.healthy ? "up" : s.running ? "unhealthy" : "down");

/** SSE: "nodes.states" patches the cards in place (dot, toggle); "overview.changed" / "nodes.changed" refetch. */
export function useOverviewEvents() {
  const qc = useQueryClient();
  useMainEvent("nodes.states", (d: { states?: NodeState[] }) => {
    const by = new Map((d?.states ?? []).map((s) => [s.sid, s]));
    if (!by.size) return;
    qc.setQueriesData<OvState>({ queryKey: [...OV_KEY, "state"] }, (old) => old && {
      ...old,
      rows: old.rows.map((r) => {
        if (r.kind !== "card" || r.is_chain) return r;
        const s = by.get(r.sid);
        if (!s) return r;
        const state = s.transitioning ? "busy" : s.running ? "stop" : "start";
        return {
          ...r, dot: dotOf(s), running: s.running, transitioning: s.transitioning,
          toggle: { label: state === "busy" ? "⏳ ..." : state === "stop" ? "⏹  Стоп" : "▶  Старт", state },
        };
      }),
    });
  });
  const refetch = () => void qc.invalidateQueries({ queryKey: [...OV_KEY, "state"] });
  useMainEvent("overview.changed", refetch);
  useMainEvent("nodes.changed", refetch);
}

/** Run an action: toast the error; refetch the state afterwards. */
export function useRun() {
  const qc = useQueryClient();
  return async <T,>(fn: () => Promise<T>, ok?: string | ((r: T) => string | undefined)): Promise<T | undefined> => {
    try {
      const r = await fn();
      const msg = typeof ok === "function" ? ok(r) : ok;
      if (msg) toast.success(msg);
      return r;
    } catch (e) {
      toast.error(errText(e));
      return undefined;
    } finally {
      void qc.invalidateQueries({ queryKey: [...OV_KEY, "state"] });
    }
  };
}

export const api = {
  view: (b: Partial<{ mode: string; filter_ref: string; by_type: boolean; sort_default: boolean; running_first: boolean }>) => mput("/overview/view", b),
  tabsOpen: (open: string[]) => mpost("/overview/tabs", { open }),
  tabsOrder: (order: string[]) => mput("/overview/tabs", { order }),
  tabClose: (gid: string) => mdel(`/overview/tabs/${enc(gid)}`),
  picker: () => mget<{ system: PickerRow[]; types: PickerRow[]; groups: PickerRow[] }>("/overview/tab_picker"),
  groups: () => mget<{ groups: Group[]; suggest: string }>("/groups"),
  groupCreate: (name: string, add_sids?: string[]) => mpost<{ group: Group; added: number }>("/groups", { name, add_sids: add_sids ?? [] }),
  groupRename: (gid: string, name: string) => mpatch(`/groups/${enc(gid)}`, { name }),
  groupDeletePreview: (gid: string) => mget<{ group: Group; members: number; exclusive: Brief[]; shared: Brief[] }>(`/groups/${enc(gid)}/delete_preview`),
  groupDelete: (gid: string, mode: "only" | "with_proxies") => mdel<{ deleted_proxies: string[]; left: string[] }>(`/groups/${enc(gid)}?mode=${mode}`),
  groupWs: (gid: string, ws_id: string, member: boolean) => mpost(`/groups/${enc(gid)}/workspace`, { ws_id, member }),
  start: (b: { sids?: string[]; all?: boolean }) => mpost<{ queued: number; reserved: { sid: string; name: string; reason: string }[] }>("/overview/nodes/start", b),
  stop: (b: { sids?: string[]; all?: boolean }) => mpost<{ stopped: number }>("/overview/nodes/stop", b),
  nodeStart: (sid: string) => mpost(`/nodes/${enc(sid)}/start`),
  nodeStop: (sid: string) => mpost(`/nodes/${enc(sid)}/stop`),
  set: (sids: string[], set: Record<string, unknown>) => mpost<{ changed: string[]; refused: { sid: string; field: string; reason: string }[]; added: number; already: number }>("/overview/nodes/set", { sids, set }),
  onbridge: (sids: string[], on: boolean) => mpost<{ changed: string[]; errors: { sid: string; name: string; reason: string }[] }>("/overview/nodes/onbridge", { sids, on }),
  migratePlan: () => mget<{ plan: { sid: string; bridge: string; chain: string }[]; names: Record<string, string>; skip: unknown[] }>("/overview/onbridge/migrate"),
  migrateRun: () => mpost<{ done: string[]; errors: unknown[]; backup: string }>("/overview/onbridge/migrate"),
  checkIp: (sids: string[], bridge = false) => mpost<{ checked: number; skipped: number }>("/overview/nodes/check_ip", { sids, bridge }),
  refreshGeo: () => mpost<{ count: number }>("/overview/geo/refresh_all"),
  globe: (sid: string) => mpost<{ started: boolean }>(`/overview/nodes/${enc(sid)}/globe`),
  chrome: (sid: string) => mpost<{ started: boolean }>(`/overview/nodes/${enc(sid)}/chrome`),
  reorder: (keys: string[]) => mpost("/overview/nodes/reorder", { keys }),
  menu: (sid: string) => mget<NodeMenu>(`/overview/nodes/${enc(sid)}/menu`),
  names: (sid: string) => mget<{ lines: { label: string; value: string }[]; hint: string }>(`/overview/nodes/${enc(sid)}/names`),
  modMenu: (sid: string, idx: number) => mpost(`/overview/nodes/${enc(sid)}/mod_menu/${idx}`),
  deletePreview: (sids: string[]) => mpost<DeletePreview>("/overview/nodes/delete_preview", { sids }),
  deleteNodes: (sids: string[]) => mpost<{ deleted: string[]; refused: { sid: string; reason: string }[] }>("/nodes/delete", { sids }),
  wsRemove: (sids: string[]) => mpost<{ removed: number }>("/overview/nodes/ws_remove", { sids }),
  wsList: () => mget<{ workspaces: { id: string; name: string; groups: string[] }[]; current: string }>("/overview/workspaces"),
  apps: () => mget<{ apps: { sys: string; instance: string; app: string; n: number; subs: { proto: string; n: number }[] }[]; installed: boolean }>("/overview/apps"),
  wsCreate:(b: { add_sids?: string[]; add_group?: string }) => mpost<{ workspace: { id: string; name: string } }>("/overview/workspaces", b),
  wsProxies: (ws: string, sids: string[], member: boolean) => mpost(`/overview/workspaces/${enc(ws)}/proxies`, { sids, member }),
  watcher: (enabled: boolean) => mpost<Watcher>("/watcher", { enabled }),
  watcherTarget: (key: string) => mpost<Watcher>("/watcher/targets", { key }),
  autoRotation: (on: boolean) => mpost<Watcher & { outside: number; pool: number }>("/watcher/auto_rotation", { on }),
  stopOutside: () => mpost<{ stopping: number }>("/watcher/stop_outside"),
  tgLink: () => mget<{ url: string }>("/overview/telegram_link"),
  modAction: (mod: string, b: { ref: string; card?: string; text?: string; keys?: string[] }) =>
    mpost<{ sent?: boolean; host?: { cmd: string; args: string[]; sid?: string; ip?: string } }>(`/overview/mods/${enc(mod)}/action`, b),
  modStart: (mod: string) => mpost(`/overview/mods/${enc(mod)}/start`),
};

export async function copyText(text: string, label?: string) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); } catch { /* ignore */ }
    ta.remove();
  }
  toast.success(`📋 ${label ?? text} - Скопировано!`);
}

export const COLOR: Record<string, string> = {
  green: "text-ok", yellow: "text-slow", red: "text-dead", blue: "text-primary", teal: "text-cyan-600 dark:text-cyan-300",
  peach: "text-peach", purple: "text-purple", muted: "text-muted-foreground", subtext: "text-muted-foreground", text: "text-foreground",
};
export const BADGE: Record<string, string> = {
  green: "bg-ok/15 text-ok", yellow: "bg-slow/15 text-slow", red: "bg-dead/15 text-dead", blue: "bg-primary/15 text-primary",
  teal: "bg-cyan-500/15 text-cyan-700 dark:text-cyan-300", peach: "bg-peach/15 text-peach", purple: "bg-purple/15 text-purple",
  muted: "bg-muted text-muted-foreground",
};
export const colorCls = (c: string | null | undefined) => (c && COLOR[c]) || "text-foreground";
export const badgeCls = (c: string | null | undefined) => (c && BADGE[c]) || "bg-secondary text-secondary-foreground";
