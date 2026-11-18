/** Моды tab: data + actions (/api/main/mods/..., docs/main/api_mods.md). Other tabs may import openMod / useMods. */
import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { errText, mget, mpost, mput, useMainEvent } from "../api";
import { useShell } from "../store";

export interface ModInfo {
  id: string;
  icon: string;
  title: string;
  about: string;
  version: string;
  api: number;
  control_port: number | null;
  service: boolean;
  carries_traffic: boolean;
  enabled: boolean;
  autostart: { key: string; value: boolean } | null;
  running: boolean | null;
  code_stale: boolean | null;
  cards: { live: boolean; saved_at: number | null; section_key: string | null } | null;
  tags_live: boolean;
  web: boolean;
}

export interface ModsData { mods: ModInfo[]; order: string[]; folder: string; lang: string; rev: string; mock?: boolean }
interface ModState { id: string; running: boolean | null; code_stale: boolean | null; cards_live: boolean; tags_live: boolean }

export const MODS_KEY = ["main", "mods"] as const;

export const useMods = () =>
  useQuery({ queryKey: MODS_KEY, queryFn: () => mget<ModsData>("/mods"), staleTime: 15_000, refetchOnWindowFocus: false });

/** SSE of the tab: status patches in place, settings changes refetch. */
export function useModsEvents() {
  const qc = useQueryClient();
  useMainEvent("mods", (d: { mods?: ModState[] }) => {
    const byId = new Map((d?.mods ?? []).map((m) => [m.id, m]));
    qc.setQueryData<ModsData>(MODS_KEY, (old) => old && {
      ...old,
      mods: old.mods.map((m) => {
        const s = byId.get(m.id);
        if (!s) return m;
        return { ...m, running: s.running, code_stale: s.code_stale, tags_live: s.tags_live,
          cards: m.cards ? { ...m.cards, live: s.cards_live } : m.cards };
      }),
    });
  });
  useMainEvent("mods.changed", () => void qc.invalidateQueries({ queryKey: MODS_KEY }));
}

/** "Открыть окно" of a mod (the same as a click on its tab in Tk); focus = app_sys (apps) / chain id (chains). */
export async function openMod(id: string, title?: string, focus?: string, qc?: QueryClient) {
  try {
    await mpost(`/mods/${encodeURIComponent(id)}/open`, focus ? { focus } : {});
    toast.success(`${title ?? id}: окно открывается`);
    if (qc) setTimeout(() => void qc.invalidateQueries({ queryKey: MODS_KEY }), 1500);
  } catch (e) {
    toast.error(errText(e));
  }
}

/** A chain from anywhere in the shell: the built-in section (#/mods/chains/<cid>), not a separate window. */
export const openChain = (cid?: string) => (cid ? useShell.getState().go("mods", "chains", cid) : useShell.getState().go("mods", "chains"));

export const setOrder = (order: string[]) => mput<{ order: string[] }>("/mods/order", { order });
export const setAutostart = (id: string, on: boolean) =>
  mput<{ key: string; value: boolean }>(`/mods/${encodeURIComponent(id)}/autostart`, { on });

/** Моды -> ⚙ "Автозапуск остановленных модов (watcher)": settings mods_watchdog; on -> the host starts the stopped
 * service mods now. */
export const getWatchdog = () => mget<{ on: boolean }>("/mods/watchdog");
export const setWatchdog = (on: boolean) => mput<{ on: boolean; kicked: boolean }>("/mods/watchdog", { on });

export interface CardAction { kind: "mod" | "host"; id?: string; cmd?: string; args?: (string | number | boolean | null)[] }
export interface ActionResult { delivered?: "queued" | "disabled"; navigate?: { tab: string; section?: string; sid?: string; port?: number; dialog?: string }; ip?: string }

/** A mod card's action (Overview sections): kind mod -> ACTION to the mod; kind host -> navigate / IP to copy. */
export const runCardAction = (mod: string, body: { action: CardAction; card?: string; text?: string; validate?: string | null; keys?: string[]; section?: boolean; pointer?: [number, number] }) =>
  mpost<ActionResult>(`/mods/${encodeURIComponent(mod)}/action`, body);

export interface Membership { app_sys: string; title: string; position: number; instance: string; app: string; proto: string; sub_sys: string }
export const appsMemberships = (sid: string) =>
  mget<{ memberships: Membership[] }>(`/mods/apps/memberships?sid=${encodeURIComponent(sid)}`);
