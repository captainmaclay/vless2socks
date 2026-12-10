/** Мод «Приложения» (TUN для приложений) in the main window: data, actions and the section's UI state
 * (/api/main/mod/apps/..., docs/main/api_mod_apps.md). Texts - as the Tk window of the mod (mods/apps/apps_texts.py). */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { create } from "zustand";
import { toast } from "sonner";
import { errText, mget, mpost, mput, useMainEvent } from "../../api";

export interface HopRef { kind: "proxy" | "group"; ref: string }
export interface HopView {
  index: number; role: string; kind: string; ref: string; title: string; proto: string;
  status: "ok" | "slow" | "dead" | "unknown" | string; ping_ms: number | null; fast: boolean; reserve: boolean;
  set: string | null; socket: boolean; lock: string | null;
}
export interface ChainView {
  id: string; name: string; port: number | null; state: string; ok: boolean | null; ping_ms: number | null;
  exit_ip: string | null; service: boolean; owner: string; hops: HopView[]; draft: boolean;
  can_left: { ok: boolean; why: string }; can_right: { ok: boolean; why: string };
}
export interface SubItem { id: string; name: string; known: boolean; running?: boolean; ok?: boolean; port: number | null }
export interface Sub { proto: string; key: string; title: string; chain: boolean; items: SubItem[] }
export interface AppRow {
  sys: string; name: string; exe: string; path: string; subs: Sub[]; dup_others: string[];
  free_protos: { proto: string; title: string }[]; can_chain: boolean; chain: ChainView | null;
  draft_default: HopRef[]; capps_n: number;
}
export interface Instance { id: string; name: string; auto: boolean; apps: AppRow[] }
export interface NodeInfo {
  sid: string; name: string; port: number | null; running: boolean; transitioning: boolean; proto: string | null;
  groups: string[] | null; workspaces: string[] | null; reserved: boolean;
}
export interface Snapshot { result: string; watcher: boolean; tun: string; msg: string; error: string; apps: string[]; host: boolean | null; retry_in: number; net_wait?: boolean; delegated?: boolean }
export interface StatusLine { seq: number; ts: string; text: string; kind?: string }
export interface Runtime {
  available: boolean; reason?: "old" | "down"; text?: string; mock?: boolean; watcher?: boolean; snapshot?: Snapshot;
  task?: string; host?: boolean; code_stale?: boolean; status?: StatusLine[]; log_seq?: number;
}
export interface AppsState {
  mode: "live" | "sandbox"; mock: boolean; watcher: boolean; instances: Instance[]; nodes: NodeInfo[]; legacy: boolean;
  host_up: boolean; groups: { id: string; name: string }[]; workspaces: { id: string; name: string }[];
  protos: { proto: string; title: string }[]; chain_protos: string[]; chains_n: number; runtime: Runtime; rev: string;
  /** ⚙ «Создавать дубль цепочки» (settings apps_chain_clone): choosing an ordinary chain gives the app its own copy */
  chain_clone?: boolean;
  /** ⚙ «Проверять IP при запуске приложений» (settings apps_launch_ip_check): true by default */
  launch_ip_check?: boolean;
}

export const APPS_KEY = ["main", "mod_apps", "state"] as const;

export const useAppsState = () =>
  useQuery({ queryKey: APPS_KEY, queryFn: () => mget<AppsState>("/mod/apps/state"), refetchInterval: 5_000, refetchOnWindowFocus: false });

/** SSE "mod_apps" {rev}: data or runtime changed (also from the Tk window / the Watcher) -> refetch. */
export function useAppsEvents() {
  const qc = useQueryClient();
  useMainEvent("mod_apps", (d: { rev?: string }) => {
    const cur = qc.getQueryData<AppsState>(APPS_KEY);
    if (!cur || cur.rev !== d?.rev) void qc.invalidateQueries({ queryKey: APPS_KEY });
  });
}

export interface ActResult { ok: boolean; status?: string; confirm?: string; title?: string; cid?: string; sys?: string; iid?: string; [k: string]: unknown }

/** One change ({op, ...}); a status text -> toast; refetch after. `confirm` answers come back to the caller. */
export async function act(op: string, args: Record<string, unknown> = {}, opts: { quiet?: boolean } = {}): Promise<ActResult | null> {
  try {
    const r = await mpost<ActResult>("/mod/apps/action", { op, ...args });
    if (r.status && !opts.quiet) toast.success(r.status);
    void refresh();
    return r;
  } catch (e) {
    toast.error(errText(e));
    void refresh();
    return null;
  }
}

let qcRef: ReturnType<typeof useQueryClient> | null = null;
export const bindQc = (qc: ReturnType<typeof useQueryClient>) => { qcRef = qc; };
export const refresh = () => qcRef?.invalidateQueries({ queryKey: APPS_KEY });

export const api = {
  hopCandidates: (body: { sys: string; index: number; replace: boolean; hops?: HopRef[] }) =>
    mpost<{ rows: HopRow[]; current: HopRef | null; protos: string[]; title: string }>("/mod/apps/hop_candidates", body),
  draft: (sys: string, hops: HopRef[]) => mpost<ChainView>("/mod/apps/draft", { sys, hops }),
  chooser: (sys: string) => mget<{ items: ChooserItem[]; current: string; title: string; chain_clone?: boolean }>(`/mod/apps/chooser?sys=${encodeURIComponent(sys)}`),
  hopMenu: (sys: string, index: number) => mget<HopMenu>(`/mod/apps/hop_menu?sys=${encodeURIComponent(sys)}&index=${index}`),
  wizard: (step: 1 | 2, sys: string) => mget<WizardStep>(`/mod/apps/wizard?step=${step}&sys=${encodeURIComponent(sys)}`),
  setCandidates: (body: { types: string[]; reserve: boolean; sys?: string; index?: number }) =>
    mpost<{ rows: (NodeInfo & { reason: string })[] }>("/mod/apps/set_candidates", body),
  capps: (cid: string) => mget<CappsPage>(`/mod/apps/capps?cid=${encodeURIComponent(cid)}`),
  probe: (body: Record<string, unknown>) => mpost<{ ok: boolean }>("/mod/apps/probe", body),
  log: (after = 0) => mget<{ lines: StatusLine[] }>(`/mod/apps/log?after=${after}`),
  reveal: (path: string) => mpost<{ ok: boolean; note?: string }>("/mod/apps/reveal", { path }),
  getChainClone: () => mget<{ enabled: boolean }>("/mod/apps/chain_clone"),
  putChainClone: (enabled: boolean) => mput<{ enabled: boolean }>("/mod/apps/chain_clone", { enabled }),
  getLaunchIpCheck: () => mget<{ enabled: boolean }>("/mod/apps/launch_ip_check"),
  putLaunchIpCheck: (enabled: boolean) => mput<{ enabled: boolean }>("/mod/apps/launch_ip_check", { enabled }),
  verifyIp: (sys: string, toast = false) =>
    mpost<{ ok: boolean; title: string; detail: string; detected_ip: string; expected_ip: string; port: number }>("/mod/apps/verify_ip", { sys, toast }),
};

export interface HopRow { hop: HopRef; title: string; proto: string; node: NodeInfo | null; reason: string }
export interface ChooserItem { id: string; name: string; view: ChainView; owner: string; users: string[]; service: boolean; problem: string;
  /** choosing it gives the app a copy (service chain, or any chain not the app's own with «Создавать дубль цепочки» on) */
  copy?: boolean; clone: string; search: string }
export interface HopMenu {
  sets: { id: string; name: string; n: number }[]; current: string; current_name: string; sets_ok: boolean;
  fast: boolean; fast_ok: boolean; reserve: boolean; reserve_ok: boolean; new_types: string[]; new_label: string; count: number; service: boolean;
}
export interface WizardStep { items: { id: string; name: string; n: number }[]; types: string[]; reserve: boolean; title: string; head: string; new_label: string; new_title: string }
export interface CappsRow { sys: string; name: string; exe: string; instance: string; others: number; path: string | null; found: boolean | null; source: string | null }
export interface CappsPage { chain: { id: string; name: string; port: number | null; service: boolean }; subtitle: string; rows: CappsRow[] }

export const PROTO_TITLE: Record<string, string> = { vless: "VLESS", wireguard: "WireGuard", amneziawg: "AmneziaWG", socks5: "SOCKS5", openvpn: "OpenVPN", chain: "Цепочка" };
export const protoTitle = (p: string | null | undefined) => (p ? PROTO_TITLE[p] ?? p : "");

/** UI state of the section (as the Tk window keeps it in memory): open mini editors, drafts, the chosen type of
 * "+ подгруппа" waiting for "Выбрать…", the journal. */
interface Ui {
  open: Record<string, boolean>;
  drafts: Record<string, HopRef[]>;
  pending: Record<string, string>;
  journal: boolean;
  toggleChain: (sys: string, on?: boolean) => void;
  setDraft: (sys: string, hops: HopRef[] | null) => void;
  setPending: (sys: string, proto: string | null) => void;
  setJournal: (on: boolean) => void;
}
export const useAppsUi = create<Ui>((set) => ({
  open: {}, drafts: {}, pending: {}, journal: false,
  toggleChain: (sys, on) => set((s) => ({ open: { ...s.open, [sys]: on ?? !s.open[sys] } })),
  setDraft: (sys, hops) => set((s) => {
    const drafts = { ...s.drafts };
    if (hops) drafts[sys] = hops; else delete drafts[sys];
    return { drafts };
  }),
  setPending: (sys, proto) => set((s) => {
    const pending = { ...s.pending };
    if (proto) pending[sys] = proto; else delete pending[sys];
    return { pending };
  }),
  setJournal: (journal) => set({ journal }),
}));

/** Texts of the rights line / TUN line (apps_console.task_status_text / tun_lines). */
export function taskText(state: string | undefined): [string, "ok" | "slow" | "muted"] {
  switch (state) {
    case "ok": return ["задача планировщика установлена - TUN поднимается без окон UAC", "ok"];
    case "mihomo_old": return ["задача работает без UAC на прежнем mihomo. Есть новый: нажмите «Переустановить» (UAC один раз, на время установки TUN выключится)", "slow"];
    case "outdated": return ["задача планировщика устарела - переустановите её", "slow"];
    case "missing": return ["задачи планировщика нет - каждый подъём TUN спросит UAC", "slow"];
    case "busy": return ["…", "muted"];
    default: return ["проверяем задачу планировщика…", "muted"];
  }
}

export function tunLines(snap: Snapshot | undefined, watcherOn: boolean): { line: string; tone: "ok" | "slow" | "dead" | "muted"; info: string } {
  const s = snap ?? ({ tun: "stopped", apps: [] } as unknown as Snapshot);
  const apps = s.apps ?? [];
  const via = s.delegated && s.msg ? ` (${s.msg})` : "";
  if (s.tun === "running") return { line: "TUN: работает", tone: "ok", info: apps.length ? `в TUN: ${apps.join(", ")}${via}` : (s.delegated ? s.msg : "") };
  if (s.tun === "starting") return { line: "TUN: запускается…", tone: "slow", info: apps.length ? `в TUN: ${apps.join(", ")}${via}` : (s.delegated ? s.msg : "") };
  let reason = s.msg || "";
  if (!watcherOn) reason = "Watcher выключен";
  else if (s.result === "paused") reason = "на время установки задачи TUN выключен, затем поднимется сам";
  else if (s.net_wait) reason = `Нет сети (сон / переподключение) - TUN поднимется сам, как только сеть вернётся${s.error ? ` (${s.error})` : ""}`;
  else if (s.error) reason = `Ошибка: ${s.error} (повтор через ${s.retry_in ?? 0} с)`;
  else if (s.result === "host_down") reason = "vless2socks не отвечает - список прокси недоступен";
  else if (s.result === "empty") reason = "нет приложений с выбранными прокси";
  if (watcherOn && s.net_wait) return { line: "TUN: ждём сеть", tone: "slow", info: reason };
  return { line: "TUN: выключен", tone: s.error ? "dead" : "muted", info: reason };
}
