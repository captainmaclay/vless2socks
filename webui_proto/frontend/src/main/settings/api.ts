/** Options / tray / header data of the main window web UI (docs/main/api_settings.md). */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { mget, mpatch, useMainEvent } from "../api";

export type Applied = "now" | "host" | "restart";
export type AwgEngine = "auto" | "mihomo" | "xray-native" | "awg-wireproxy";
export interface AwgEngineMeta {
  id: string;
  label: string;
  library: string;
  installed: boolean;
  path: string | null;
  supports_via: boolean;
  supports_bind: boolean;
  supports_awg_full: boolean;
  note: string;
}

export interface OptionValues {
  window_aspect_lock: boolean;
  sp_pin_top: boolean;
  sp_chain_geo_block: boolean;
  proxy_start_port: number;
  force_port_takeover: boolean;
  launch_at_startup: boolean;
  start_minimized_tray: boolean;
  reconnect_intervals: string;
  auto_rotation_vless_count: number;
  auto_rotation_awg_count: number;
  telegram_proxy_port: number;
  restart_wsl: boolean;
  restart_work_proxy: boolean;
  restart_system_proxy: boolean;
  restart_telegram_proxy: boolean;
  wsl_watchdog_enabled: boolean;
  /** 15.11.2026: windows of the host / mods open the web view by default (no key = true); missing - an older host */
  webui_default?: boolean;
  /** 16.11.2026 lean startup: the Watcher keeps up of the chain pools only what the chains use + spares; missing - an older host */
  lean_startup?: boolean;
  chains_bridge_reserve?: number;
  /** extra proxies started at program start beyond the rotation model (N VLESS + M AmneziaWG); missing - an older host */
  startup_extra_reserve?: number;
  awg_engine?: AwgEngine;
  awg_bind_interface?: string;
}

export interface Options {
  values: OptionValues;
  meta: {
    start_port: { min: number; max: number; default: number };
    tg_port: { min: number; max: number; default: number };
    rotation: { min: number; max: number; defaults: { vless: number; awg: number } };
    chains_reserve?: { min: number; max: number; default: number };
    extra_reserve?: { min: number; max: number; default: number };
    reconnect_default: string;
    autostart_supported: boolean;
    layouts: { key: string; title: string; w: number; h: number }[];
    awg_engines?: AwgEngineMeta[];
    awg_engine_choices?: string[];
    applied: Record<string, Applied>;
  };
  parsed: { reconnect_intervals: number[] };
  tg: { port: number; listen_port: number; running: boolean };
  applied?: Record<string, Applied>;
  tg_port?: { state: "applied" | "applying" | "failed"; port: number };
}

export interface TrayItem {
  id: string;
  text: string;
  checked?: boolean;
  enabled: boolean;
  visible: boolean;
  default?: boolean;
  danger?: boolean;
  children?: TrayItem[];
}
export interface Tray {
  supported: boolean;
  icon: "gray" | "green" | "yellow" | "red";
  title: string;
  items: TrayItem[];
  values: Record<string, boolean>;
}

export type Service = "wsl" | "work" | "system" | "telegram";
export interface AppState {
  version: string;
  lang: string;
  hidden: boolean;
  counts: { total: number; running: number; healthy: number; all: number; scope: string };
  workspace: { id: string; name: string } | null;
  update: { available: boolean; version: string; downloading: boolean };
  services: { busy: boolean; flags: Record<Service, boolean> };
  watchdog: { enabled: boolean; status: string; recovering: boolean; text: string };
  tray: { supported: boolean; icon: string; title: string };
  frozen: boolean;
  log_seq: number;
}

export const QK = {
  options: ["main", "settings", "options"] as const,
  tray: ["main", "settings", "tray"] as const,
  app: ["main", "app", "state"] as const,
  ws: ["main", "app", "workspaces"] as const,
  lang: ["main", "localization"] as const,
};

export const APPLIED_TEXT: Record<Applied, string> = { now: "сразу", host: "сразу (хост)", restart: "после перезапуска" };

export function useOptions() {
  const qc = useQueryClient();
  // SSE "options": another window (or the tray menu) changed the settings -> refetch
  useMainEvent("options", () => {
    qc.invalidateQueries({ queryKey: QK.options });
    qc.invalidateQueries({ queryKey: QK.tray });
  });
  return useQuery({ queryKey: QK.options, queryFn: () => mget<Options>("/options") });
}

export function useTray() {
  return useQuery({ queryKey: QK.tray, queryFn: () => mget<Tray>("/tray") });
}

/** The header state; SSE "app" keeps it fresh. */
export function useAppState() {
  const qc = useQueryClient();
  useMainEvent("app", (d: AppState) => { if (d) qc.setQueryData(QK.app, d); });
  return useQuery({ queryKey: QK.app, queryFn: () => mget<AppState>("/app/state"), staleTime: 5_000 });
}

/** PATCH /options and spread the result to every view of the same settings (options, tray, header). */
export function useApplyOptions() {
  const qc = useQueryClient();
  return async (values: Partial<OptionValues>, extra?: { confirm_geo_off?: boolean }) => {
    const r = await mpatch<Options>("/options", { ...values, ...(extra ?? {}) });
    qc.setQueryData(QK.options, r);
    qc.invalidateQueries({ queryKey: QK.tray });
    qc.invalidateQueries({ queryKey: QK.app });
    return r;
  };
}
