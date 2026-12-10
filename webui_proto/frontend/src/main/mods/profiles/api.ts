/** Web section of mod "profiles" (Пульт профилей): /api/main/mod/profiles/... (live: the mod's control port 10198,
 * WEB <json> -> mods/profiles/web_api.py; sandbox: main_ui/sandbox/mod_profiles.py). */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { ApiError, errText, mget, mpatch, mpost, mput } from "../../api";

export type Kind = "cli" | "gui" | "wslcli" | "chrome" | "agy";
export type Dot = "up" | "unhealthy" | "down" | "unknown";
export type EnvComponent = "claude_win" | "claude_gui_wsl" | "claude_cli_wsl" | "agy" | "chrome";

export const ENV_COMPONENTS: { key: EnvComponent; label: string; desc: string }[] = [
  { key: "claude_win", label: "Claude-Win", desc: "Claude Code CLI на Windows (%USERPROFILE%\\.claude-N, ярлык {L}_CLI.lnk)" },
  { key: "claude_gui_wsl", label: "Claude-Gui-wsl", desc: "Claude Desktop GUI в WSL (/home/<user>/.claude-N, ярлык {L}_GUI.lnk)" },
  { key: "claude_cli_wsl", label: "Claude-Cli-wsl", desc: "Claude Code CLI в WSL (claude-cli-N, ярлык {L}_WSL_CLI.lnk)" },
  { key: "agy", label: "agy", desc: "Antigravity CLI на Windows (%USERPROFILE%\\.agy-N, кнопка agy на карточке)" },
  { key: "chrome", label: "Chrome", desc: "Изолированный Chrome профиля (Proxy<port>, батник и ярлык с проверкой IP)" },
];

export interface EnvInstallPrompt {
  title: string; now: string; current: string; email: string; manual_ip: string;
  pinned: boolean; port: number | null; target: string;
  components: EnvComponent[]; labels: string[]; ready: boolean;
  placeholder: string; prompt: string; warning: string;
}

export interface Row {
  id: number; logical: number; sid: string; user_name: string; name: string;
  email: string; email_detected: string; email_manual: string; manual_ip: string;
  port: number | null; node_sid: string; node: string; node_found: boolean;
  ip: string; country: string; dot: Dot; ip_confirmed: boolean; ip_at: string; running: boolean;
  on_bridge: boolean; bridge: { summary: string; confirmed: boolean } | null; dnd_pos: number | null;
  installed: Record<"cli" | "gui" | "wslcli" | "chrome", boolean>; agy: boolean;
  menu: { bridge_node: boolean; shows_bridge: boolean; on_bridge_disabled: boolean; on_bridge_why: string };
}
export interface JobBrief { id: string; kind: string; title: string; done: boolean; ok: boolean | null; result: string[] }
export interface State {
  rows: Row[]; live: boolean; error: string; sort_default: boolean; buttons: Kind[]; desktop_shortcuts: boolean;
  retired: { id: number; state: string; n: number }[]; jobs: JobBrief[]; mock?: boolean;
}
export interface Candidate { sid: string; name: string; port: number; running: boolean; ip: string; country: string; target: string }
export interface Repin {
  title: string; now: string; current: string; email: string; manual_ip: string; target: string; prompt: string;
  placeholder: string; install_head: string; install_prompt: string; install_text: string; warning: string;
}

export interface ProfilesBackupExportResult {
  ok: boolean;
  filename: string;
  data_b64: string;
  encrypted: boolean;
  profiles_count: number;
  source_app: string;
  mock?: boolean;
}
export interface ProfilesBackupImportResult {
  ok: boolean;
  imported: number;
  skipped: number;
  replaced: number;
  unbound_proxies: number[];
  warnings: string[];
  encrypted?: boolean;
  source_app?: string;
  pre_import_backup?: string;
  mock?: boolean;
}

async function rawPost<T>(url: string, body: unknown): Promise<T> {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    let code: string | undefined;
    try {
      const j = await res.json();
      const d = j?.detail;
      detail = typeof d === "string" ? d : typeof d?.detail === "string" ? d.detail : JSON.stringify(d ?? j);
      const c = d?.code ?? j?.code;
      if (typeof c === "string") code = c;
    } catch { /* not json */ }
    throw new ApiError(res.status, detail, code);
  }
  return (await res.json()) as T;
}

export const PROF_KEY = ["main", "mod_profiles"] as const;
const B = "/mod/profiles";

export const api = {
  state: () => mget<State>(`${B}/state`),
  names: (id: number) => mget<{ lines: { label: string; value: string }[]; hint: string }>(`${B}/${id}/names`),
  candidates: () => mget<{ nodes: Candidate[]; hint: string }>(`${B}/candidates`),
  repin: (id: number, port?: number | null, now?: string) => {
    const q = new URLSearchParams();
    if (port != null) q.set("port", String(port));
    if (now) q.set("now", now);
    const s = q.toString();
    return mget<Repin>(`${B}/${id}/repin${s ? `?${s}` : ""}`);
  },
  installPrompt: (id: number, body: { components: EnvComponent[]; port?: number | null; now?: string }) =>
    mpost<EnvInstallPrompt>(`${B}/${id}/install_prompt`, {
      components: body.components,
      ...(body.port != null ? { port: body.port } : {}),
      ...(body.now ? { now: body.now } : {}),
    }),
  unpinCheck: (id: number) => mget<{ running: string[]; port: number; text: string }>(`${B}/${id}/unpin_check`),
  unpin: (id: number) => mpost<{ old_port: number | null }>(`${B}/${id}/unpin`),
  edit: (id: number, body: Partial<{ name: string; logical: string; email: string; manual_ip: string; agy: boolean }>) =>
    mpatch<Record<string, unknown>>(`${B}/${id}`, body),
  order: (ids: number[]) => mput<{ ids: number[]; sort_default: boolean }>(`${B}/order`, { ids }),
  view: (body: Partial<{ sort_default: boolean; buttons: Kind[]; desktop_shortcuts: boolean }>) => mput(`${B}/view`, body),
  create: (port?: number) => mpost<{ profile: { id: number; logical: number; port: number | null } }>(`${B}/create`, port ? { port } : {}),
  pin: (id: number, port: number) => mpost(`${B}/${id}/pin`, { port }),
  checkIp: (id: number, bridge = false) => mpost<{ port: number }>(`${B}/${id}/check_ip`, { bridge }),
  onBridge: (sid: string, on: boolean) => mpost(`${B}/on_bridge`, { sid, on }),
  launch: (id: number, kind: Kind) => mpost<{ started: string; mock?: boolean }>(`${B}/${id}/launch`, { kind }),
  deletePrompt: (ids: number[]) => mpost<{ ids: number[]; prompt: string; head: string }>(`${B}/delete_prompt`, { ids }),
  tails: () => mget<{ lines: string[]; none: string; log: string; log_path: string; prompt: string }>(`${B}/tails`),
  tailsRecheck: () => mpost<{ ids: number[] }>(`${B}/tails/recheck`),
  wslGuiConfirm: (ids: number[]) => mpost<{ ok_to_run: boolean; text: string }>(`${B}/wsl_gui/confirm`, { ids }),
  wslGuiUpdate: (ids: number[]) => mpost<{ job: JobBrief }>(`${B}/wsl_gui/update`, { ids }),
  wslRestart: () => mpost<{ job: JobBrief }>(`${B}/wsl_restart`),
  /** The separate Пульт профилей web view window (app_window.py --app profiles -> /profiles). */
  openWindow: () => mpost<{ started: boolean; mock?: boolean }>("/mods/profiles/window"),
  job: (id: string) => mget<{ job: JobBrief & { lines: string[] } }>(`${B}/jobs/${encodeURIComponent(id)}`),
  backupExport: (password = "") =>
    rawPost<ProfilesBackupExportResult>("/api/profiles/backup/export", { password }),
  backupImport: (body: { data_b64: string; password?: string; mode: "merge" | "replace" }) =>
    rawPost<ProfilesBackupImportResult>("/api/profiles/backup/import", {
      data_b64: body.data_b64,
      password: body.password ?? "",
      mode: body.mode,
    }),
};

export const useProfiles = () =>
  useQuery({ queryKey: [...PROF_KEY, "state"], queryFn: api.state, refetchInterval: 3000, refetchOnWindowFocus: true, retry: false });

export function useRefresh() {
  const qc = useQueryClient();
  return () => void qc.invalidateQueries({ queryKey: [...PROF_KEY, "state"] });
}

/** Run an action: toast the error (or the ok text), refresh the state after. */
export function useRun() {
  const refresh = useRefresh();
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
      refresh();
    }
  };
}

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

/** Buttons of a card: WSL-CLI / CLI / GUI in the saved order, then Chrome (Tk COMPONENTS). */
export const KIND_INFO: Record<Exclude<Kind, "agy">, { text: string; short: string; cls: string }> = {
  wslcli: { text: "WSL-CLI", short: "WSL", cls: "text-teal-600 dark:text-teal-300" },
  cli: { text: "CLI", short: "CLI", cls: "text-primary" },
  gui: { text: "GUI", short: "GUI", cls: "text-purple" },
  chrome: { text: "◎ Chrome", short: "◎", cls: "text-peach" },
};

export function moved(order: Kind[], kind: Kind, index: number): Kind[] {
  const rest = order.filter((k) => k !== kind);
  const i = Math.max(0, Math.min(index, rest.length));
  return [...rest.slice(0, i), kind, ...rest.slice(i)];
}

export type Density = "S" | "M" | "L";
const DENSITY_KEY = "webui_mod_profiles_density";
export function loadDensity(): Density {
  try {
    const v = localStorage.getItem(DENSITY_KEY);
    if (v === "S" || v === "M" || v === "L") return v;
  } catch { /* storage off */ }
  return "M";
}
export function saveDensity(d: Density) {
  try { localStorage.setItem(DENSITY_KEY, d); } catch { /* storage off */ }
}
