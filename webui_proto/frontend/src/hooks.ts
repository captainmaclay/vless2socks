import { useEffect } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, fetchState, subscribeStatus } from "./api";
import { useUi } from "./store";
import type { AppState, Chain, StatusEvent } from "./types";

export const STATE_KEY = ["state"] as const;
/** the sub-chain views (GET /api/chains/{cid}/units/{uid}): ["unit", cid, uid, ...] */
export const UNIT_KEY = ["unit"] as const;
/** GET /api/reserve - the page of the card "Резервный узел" */
export const RESERVE_KEY = ["reserve"] as const;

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

/** Patch the cached state in place from the SSE "status" events - no refetch, no flicker. "mod" -> the banner. */
export function useLiveStatus() {
  const qc = useQueryClient();
  const setModUp = useUi((s) => s.setModUp);
  useEffect(() => {
    let off = () => {};
    const on = () => {
      off();
      off = subscribeStatus({
        status: (ev) => qc.setQueryData<AppState>(STATE_KEY, (old) => (old ? applyStatus(old, ev) : old)),
        mod: (ev) => setModUp(ev?.up !== false),
        changed: () => { void qc.invalidateQueries({ queryKey: STATE_KEY }); void qc.invalidateQueries({ queryKey: UNIT_KEY }); },
        check: (ev) => window.dispatchEvent(new CustomEvent("v2s-check", { detail: ev })),
        chrome: (ev) => (ev?.ok ? toast.success(`◎ Chrome открыт (${ev.cid})`) : toast.error(`Chrome не открыт: ${ev?.error ?? "ошибка"}`)),
      });
    };
    on();
    window.addEventListener("v2s-mock-fallback", on);
    return () => { off(); window.removeEventListener("v2s-mock-fallback", on); };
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
