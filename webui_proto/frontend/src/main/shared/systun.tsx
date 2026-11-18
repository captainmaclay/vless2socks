/** "Напрямую, мимо TUN" (build/system_tun_brief.md, addendum 16.11.2026): whether the main node (System TUN) is on,
 * the ↗ mark and the note under the switch. The setting lives in the chains backend: GET /api/settings/system_tun. */
import { useQuery } from "@tanstack/react-query";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

export const TUN_BYPASS = "Напрямую, мимо TUN";
export const TUN_BYPASS_TIP = "При включённом главном узле (TUN на всю систему) этот узел выходит напрямую через физический адаптер, а не через главный узел";
export const TUN_BYPASS_OFF_NOTE = "действует при включённом главном узле TUN";

export function useSysTunOn(): boolean | null {
  const q = useQuery({
    queryKey: ["main", "systun"],
    queryFn: async () => {
      const r = await fetch("/api/settings/system_tun");
      if (!r.ok) throw new Error(String(r.status));
      return (await r.json()) as { enabled: boolean };
    },
    staleTime: 5_000,
    retry: false,
  });
  return q.data ? !!q.data.enabled : null;
}

/** ↗ after the name of a node / chain with "tun_bypass". */
export function TunBypassMark({ testid, className }: { testid?: string; className?: string }) {
  return (
    <Tip text={`↗ ${TUN_BYPASS}: ${TUN_BYPASS_TIP}`}>
      <span data-testid={testid} className={cn("shrink-0 rounded bg-peach/15 px-1 text-[11px] font-semibold text-peach", className)}>↗</span>
    </Tip>
  );
}
