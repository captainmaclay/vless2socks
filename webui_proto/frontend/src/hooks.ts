import { useEffect } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, fetchState, subscribeStatus } from "./api";
import { useUi } from "./store";
import { onHiddenPause } from "./lib/visibility";
import type { AppState, Chain, StatusEvent } from "./types";

export const STATE_KEY = ["state"] as const;
/** the sub-chain views (GET /api/chains/{cid}/units/{uid}): ["unit", cid, uid, ...] */
export const UNIT_KEY = ["unit"] as const;
/** GET /api/reserve - the page of the card "Резервный узел" */
export const RESERVE_KEY = ["reserve"] as const;
/** GET /api/reserve?n= of a slot: 1 - RESERVE_KEY itself, 2 - ["reserve", 2] (invalidating RESERVE_KEY covers both) */
export const reserveKey = (n: 1 | 2) => (n === 1 ? RESERVE_KEY : ([...RESERVE_KEY, 2] as const));

export function useAppState() {
  return useQuery({ queryKey: STATE_KEY, queryFn: fetchState, refetchOnWindowFocus: false, staleTime: 10_000 });
}

/** Apply one "status" event (a diff of one chain: only the keys present are changed). */
export function applyStatus(old: AppState, ev: StatusEvent): AppState {
  const { cid, hops, units, ...rest } = ev;
  return {
    ...old,
    chains: old.chains.map((c) => {
      if (c.id !== cid) return c;
      const n: Chain = { ...c, ...rest };
      if (Array.isArray(hops)) {
        const byIdx = new Map(hops.map((h) => [h.index, h]));
        n.hops = c.hops.map((h) => {
          const u = byIdx.get(h.index);
          return u ? { ...h, ...u } : h;
        });
      }
      if (Array.isArray(units) && c.units) {
        const byId = new Map(units.map((u) => [u.id, u]));
        n.units = c.units.map((u) => ({ ...u, ...(byId.get(u.id) ?? {}) }));
      }
      return n;
    }),
  };
}

/** the window that collects one burst of SSE "status" events into one cache update */
export const STATUS_BATCH_MS = 150;

/** Patch the cached state in place from the SSE "status" events - no refetch, no flicker. "mod" -> the banner. */
export function useLiveStatus() {
  const qc = useQueryClient();
  const setModUp = useUi((s) => s.setModUp);
  useEffect(() => {
    let off = () => {};
    // 19.11.2026 (CPU): the backend sends a burst of "status" events per tick (one per changed chain) - apply them in
    // ONE cache update (one React commit) instead of one commit per event
    let queue: StatusEvent[] = [];
    let flushT: number | null = null;
    const flush = () => {
      flushT = null;
      const evs = queue;
      queue = [];
      if (evs.length) qc.setQueryData<AppState>(STATE_KEY, (old) => (old ? evs.reduce(applyStatus, old) : old));
    };
    const on = () => {
      off();
      off = subscribeStatus({
        status: (ev) => { queue.push(ev); if (flushT === null) flushT = window.setTimeout(flush, STATUS_BATCH_MS); },
        mod: (ev) => setModUp(ev?.up !== false),
        changed: () => { void qc.invalidateQueries({ queryKey: STATE_KEY }); void qc.invalidateQueries({ queryKey: UNIT_KEY }); },
        check: (ev) => window.dispatchEvent(new CustomEvent("v2s-check", { detail: ev })),
        chrome: (ev) => (ev?.ok ? toast.success(`◎ Chrome открыт (${ev.cid})`) : toast.error(`Chrome не открыт: ${ev?.error ?? "ошибка"}`)),
      });
    };
    on();
    window.addEventListener("v2s-mock-fallback", on);
    // hidden for a while: close the stream (the backend stops building snapshots); visible again: reopen (it replays
    // every chain status) and re-read what the "changed" events would have said meanwhile
    const unvis = onHiddenPause(
      () => { off(); off = () => {}; },
      () => {
        on();
        void qc.invalidateQueries({ queryKey: STATE_KEY });
        void qc.invalidateQueries({ queryKey: UNIT_KEY });
        void qc.invalidateQueries({ queryKey: RESERVE_KEY });
      },
    );
    return () => { unvis(); off(); if (flushT !== null) window.clearTimeout(flushT); window.removeEventListener("v2s-mock-fallback", on); };
  }, [qc, setModUp]);
}

/** One mutation helper: run, put a returned Chain into the cache, refetch state, toast errors (409 detail). */
export function useAct() {
  const qc = useQueryClient();
  const m = useMutation({
    mutationFn: async ({ fn }: { fn: () => Promise<unknown>; ok?: string | ((r: unknown) => string) }) => fn(),
    onSuccess: (res, vars) => {
      const ch = res as Chain | undefined;
      // a sub-chain view (Chain.unit) is not the chain: it never replaces the chain in the list
      if (ch && typeof ch === "object" && "id" in ch && "hops" in ch && !ch.unit) {
        qc.setQueryData<AppState>(STATE_KEY, (old) => {
          if (!old) return old;
          const has = old.chains.some((c) => c.id === ch.id);
          return { ...old, chains: has ? old.chains.map((c) => (c.id === ch.id ? ch : c)) : [...old.chains, ch] };
        });
      }
      void qc.invalidateQueries({ queryKey: STATE_KEY });
      void qc.invalidateQueries({ queryKey: UNIT_KEY });
      void qc.invalidateQueries({ queryKey: RESERVE_KEY });
      const ok = typeof vars.ok === "function" ? vars.ok(res) : vars.ok;
      if (ok) toast.success(ok);
    },
    onError: (e) => toast.error((e as Error).message || "Ошибка"),
  });
  return (fn: () => Promise<unknown>, ok?: string | ((r: unknown) => string)) => m.mutateAsync({ fn, ok }).catch(() => undefined);
}

export { api };
