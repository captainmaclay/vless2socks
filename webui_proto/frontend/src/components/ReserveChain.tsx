import { useQuery } from "@tanstack/react-query";
import { ChevronDown, ShieldCheck, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { Tip } from "@/components/ui/tooltip";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";
import { api, RESERVE_KEY, useAct, useAppState } from "@/hooks";
import { useUi } from "@/store";
import { roleOf, T } from "@/texts";
import { RESERVE_SID, type AppState, type Chain, type ReserveApplied, type ReserveApplyReply, type ReserveInfo } from "@/types";

/** "Резервный узел" (RESERVE_CHAIN_CONTRACT.md, 18.11.2026): a service chain (Chain.reserve_node) - its card pinned right
 * after the main node, its detail = ChainDetail + ReserveBlock. RSV_ID is the selection alias of it ("open the reserve
 * node" before its cid is known: ⚙ of the mods, links) - App turns it into the chain id. */
export const RSV_ID = RESERVE_SID;

/** sid "@reserve" of Hop.parallel / Unit.parallel / candidates */
export const isRsvSid = (sid?: string | null) => sid === RESERVE_SID;

/** The reserve chain of the state (null - not created / not in the list) and the switch (settings "parallel_nodes"). */
export function reserveOf(s?: AppState): { on: boolean; cid: string | null; chain: Chain | null } {
  const on = s?.parallel_nodes !== false;
  const chain = (s?.chains ?? []).find((c) => c.reserve_node) ?? (s?.reserve_chain ? (s.chains ?? []).find((c) => c.id === s.reserve_chain) ?? null : null);
  return { on, cid: chain?.id ?? s?.reserve_chain ?? null, chain };
}

export function useReserveChain() {
  return reserveOf(useAppState().data);
}

/** The chains of the list: "Резервный узел" off - its chain is hidden (stopped, not deleted). */
export function visibleChains(s?: AppState): Chain[] {
  const on = s?.parallel_nodes !== false;
  return (s?.chains ?? []).filter((c) => on || !c.reserve_node);
}

/** "сейчас: <bridge> → <exit>" of the reserve chain: the active unit's bridge, the exit hop */
function nowOf(c: Chain): string {
  const unit = (c.units ?? []).find((u) => u.active) ?? (c.units ?? []).find((u) => u.main);
  const bridge = (unit?.bridge ?? c.hops[0]?.label) || "";
  const exit = c.hops.length > 1 ? c.hops[c.hops.length - 1].label : "";
  return exit ? `${bridge} → ${exit}` : bridge;
}

/** The plaque of the reserve chain (list card, detail header): "‖ Резервный узел · :port", on / off, now. */
export function RsvChainPlaque({ chain, className }: { chain: Chain; className?: string }) {
  const on = useAppState().data?.parallel_nodes !== false;
  const cur = nowOf(chain);
  return (
    <div data-testid="rsvchain-plaque" data-enabled={on ? "1" : "0"} className={cn("flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 text-[11px]", className)}>
      <Tip text={T.rc_tip}>
        <span className="inline-flex items-center gap-1 rounded bg-primary/15 px-1.5 py-px font-semibold text-primary"><ShieldCheck className="size-3" />{T.rc_badge(chain.local_socks)}</span>
      </Tip>
      <span data-testid="rsvchain-onoff" className={cn("rounded px-1 py-px font-medium", on ? "bg-ok/15 text-ok" : "bg-muted text-muted-foreground")}>{on ? T.systun_state_on : T.systun_state_off}</span>
      {cur && <span data-testid="rsvchain-current" className="truncate text-muted-foreground">{T.systun_now(cur)}</span>}
    </div>
  );
}

const STATE_CLS: Record<string, string> = { active: "bg-slow/20 text-slow", standby: "bg-muted text-muted-foreground", dead: "bg-dead/15 text-dead" };
const stateText = (s?: string) => (s === "active" ? T.rc_state_active : s === "dead" ? T.rc_state_dead : T.rc_state_standby);
/** via (server.reserve_json): reserve - stored "@reserve", pool - by default_all; own (only proxies) - not listed */
const VIA: Record<string, [string, string, string]> = {
  reserve: [T.rc_via_reserve, T.rc_via_reserve_tip, "bg-primary/10 text-primary"],
  pool: [T.rc_via_pool, T.rc_via_pool_tip, "bg-slow/15 text-slow"],
};
const nApplied = (r: unknown) => {
  const a = (r as ReserveApplyReply | undefined)?.applied;
  return Array.isArray(a) ? a.length : 0;
};

/** The block "Резервный узел" of the reserve chain's detail: the switch, the mode (only when the main one fails),
 * "Резерв по умолчанию для всех узлов", where "@reserve" stands (× takes it off) and "Применить" to another chain. */
export function ReserveBlock({ chain }: { chain: Chain }) {
  const s = useAppState().data;
  const act = useAct();
  const ui = useUi();
  const q = useQuery({ queryKey: RESERVE_KEY, queryFn: api.getReserve, refetchInterval: 5000, staleTime: 2000 });
  const r: ReserveInfo | undefined = q.data;
  const on = s?.parallel_nodes !== false;
  const applied: ReserveApplied[] = (r?.applied ?? []).filter((a) => a.via !== "own");
  const ownOnly = (r?.applied ?? []).length - applied.length;
  const others: Chain[] = (s?.chains ?? []).filter((c) => !c.reserve_node && c.id !== chain.id && c.hops.length > 0);
  const nameOf = (cid: string) => (s?.chains ?? []).find((c) => c.id === cid)?.name ?? cid;
  const roleIn = (cid: string, hop: number) => {
    const n = (s?.chains ?? []).find((c) => c.id === cid)?.hops.length ?? 0;
    return roleOf(hop, n);
  };
  return (
    <section data-testid="rsvchain-block" data-on={on ? "1" : "0"} id="rsvchain-block" className="flex flex-col gap-3 rounded-xl border border-primary/30 bg-primary/5 p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold">{T.rc_block_head}</h3>
        <label data-testid="rsvchain-enabled" data-on={on ? "1" : "0"} className="ml-auto flex cursor-pointer items-center gap-2 rounded-md border bg-card px-2.5 py-1 text-[13px]">
          <Switch data-testid="rsvchain-enabled-switch" checked={on}
            onCheckedChange={(v) => void act(() => api.putParallelNodes(v), v ? T.rsv_mode_on : T.rsv_mode_off)} />
          {T.rsv_mode}
        </label>
      </div>
      <p className="text-xs text-muted-foreground">{T.rc_block_hint}</p>
      {on && chain.hops.length === 0 && <p data-testid="rsvchain-empty" className="rounded-md border border-dead/40 bg-dead/10 px-3 py-2 text-[13px] text-dead">{T.rc_empty}</p>}
      {!on && <p data-testid="rsvchain-off" className="rounded-md border border-slow/40 bg-slow/10 px-3 py-2 text-[13px] text-slow">{T.rc_off_note}</p>}
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        <div className="flex flex-col gap-2 rounded-lg border bg-card p-3">
          <div data-testid="rsvchain-mode" data-mode="failover" className="flex flex-col gap-1">
            <h4 className="text-[13px] font-semibold">{T.rc_mode_head}: {T.rc_mode}</h4>
            <p className="text-xs text-muted-foreground">{T.rc_mode_hint}</p>
          </div>
          <label className="flex cursor-pointer items-start gap-2 border-t pt-2">
            <span className="flex-1">
              <span className="block text-[13px] font-medium">{T.rc_default}</span>
              <span className="block text-xs text-muted-foreground">{T.rc_default_hint}</span>
            </span>
            <Switch data-testid="rsvchain-default" checked={!!r?.default_all} disabled={!r || !on}
              onCheckedChange={(v) => void act(() => api.putReserve({ default_all: v }), v ? T.rc_default_on : T.rc_default_off)} />
          </label>
        </div>

        <div className="flex flex-col gap-2 rounded-lg border bg-card p-3">
          <h4 className="text-[13px] font-semibold">{T.rc_where_head}</h4>
          {applied.length === 0 && <p data-testid="rsvchain-where-none" className="text-xs text-muted-foreground">{T.rc_where_none}</p>}
          <ul className="flex flex-col gap-1">
            {applied.map((a) => {
              const via = VIA[a.via] ?? VIA.reserve;
              const role = roleIn(a.cid, a.hop);
              return (
                <li key={`${a.cid}:${a.hop}:${a.unit ?? ""}`} data-testid="rsvchain-where" data-chain={a.cid} data-hop={a.hop}
                  data-unit={a.unit ?? undefined} data-via={a.via} data-state={a.state}
                  className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-[12.5px]">
                  <button className="cursor-pointer truncate font-medium text-primary hover:underline" onClick={() => ui.select(a.cid)}>{a.name || nameOf(a.cid)}</button>
                  <span className="text-muted-foreground">{role}{a.unit ? ` · ${a.unit}` : ""}</span>
                  <Tip text={via[1]}><span className={cn("rounded px-1 text-[10.5px] font-semibold", via[2])}>{via[0]}</span></Tip>
                  <span data-testid="rsvchain-where-state" className={cn("rounded px-1 text-[10.5px] font-semibold", STATE_CLS[a.state] ?? STATE_CLS.standby)}>{stateText(a.state)}</span>
                  {a.via === "reserve" && (
                    <Tip text={T.rc_unapply}>
                      <button type="button" data-testid="rsvchain-where-remove" aria-label={T.rc_unapply}
                        onClick={() => void act(() => api.unapplyReserve(a.cid, a.hop, a.unit ?? null), T.rc_unapplied(a.name || nameOf(a.cid), role))}
                        className="ml-auto flex size-5 cursor-pointer items-center justify-center rounded text-muted-foreground hover:bg-dead/15 hover:text-dead">
                        <X className="size-3.5" />
                      </button>
                    </Tip>
                  )}
                </li>
              );
            })}
          </ul>
          {ownOnly > 0 && <p data-testid="rsvchain-where-own" className="text-[11.5px] text-muted-foreground">{T.rc_own_only(ownOnly)}</p>}
        </div>
      </div>

      <div className="flex flex-col gap-2 rounded-lg border bg-card p-3">
        <h4 className="text-[13px] font-semibold">{T.rc_apply_head}</h4>
        <p className="text-xs text-muted-foreground">{T.rc_apply_hint}</p>
        {others.length === 0 && <p className="text-xs text-muted-foreground">{T.rc_apply_none_chains}</p>}
        <ul className="flex flex-col gap-1">
          {others.map((c) => (
            <li key={c.id} data-testid="rsvchain-apply-row" data-chain={c.id} className="flex min-w-0 items-center gap-2 text-[12.5px]">
              <span className="min-w-0 flex-1 truncate">{c.system_tun ? `${c.name} · TUN` : c.name}</span>
              <Button size="xs" variant="outline" data-testid="rsvchain-apply-all" disabled={!on}
                onClick={() => void act(() => api.applyReserve(c.id), (res) => (nApplied(res) ? T.rc_apply_done(c.name, nApplied(res)) : T.rc_apply_none(c.name)))}>
                {T.rc_apply_all}
              </Button>
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button size="xs" variant="ghost" data-testid="rsvchain-apply-one" disabled={!on}>{T.rc_apply_one}<ChevronDown /></Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" className="w-72" data-testid="rsvchain-apply-menu">
                  <DropdownMenuLabel className="truncate text-xs">{c.name}</DropdownMenuLabel>
                  {c.hops.map((h) => {
                    const role = roleOf(h.index, c.hops.length);
                    const has = (h.parallel ?? []).some((p) => isRsvSid(p.sid) && !p.pool);
                    return (
                      <DropdownMenuItem key={h.id} data-testid="rsvchain-apply-hop" data-hop={h.index} disabled={has}
                        onSelect={() => void act(() => api.applyReserve(c.id, h.index), T.rc_apply_hop(c.name, role))}>
                        <span className="w-[52px] shrink-0 text-[11px] font-bold text-muted-foreground">{role}</span>
                        <span className="min-w-0 flex-1 truncate">{h.label}</span>
                        {has && <span className="text-[10.5px] text-primary">‖</span>}
                      </DropdownMenuItem>
                    );
                  })}
                  <DropdownMenuSeparator />
                  <DropdownMenuItem data-testid="rsvchain-apply-scheme" onSelect={() => { ui.select(c.id); ui.setRsvPick(c.id); }}>{T.rc_apply_scheme}</DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}

/** A compact strip of the reserve chain on top of its detail: mode, applied, default - a link down to the block. */
export function ReserveStrip() {
  const q = useQuery({ queryKey: RESERVE_KEY, queryFn: api.getReserve, refetchInterval: 5000, staleTime: 2000 });
  const r = q.data;
  const mine = (r?.applied ?? []).filter((a) => a.via !== "own");
  const n = mine.length;
  const active = mine.filter((a) => a.state === "active").length;
  return (
    <button type="button" data-testid="rsvchain-strip" data-applied={n} data-active={active}
      onClick={() => document.getElementById("rsvchain-block")?.scrollIntoView({ behavior: "smooth", block: "start" })}
      className="flex w-full cursor-pointer flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border border-primary/30 bg-primary/5 px-3 py-2 text-left text-[12.5px] hover:bg-primary/10">
      <ShieldCheck className="size-4 text-primary" />
      <span className="font-semibold text-primary">{T.rc_block_head}</span>
      <span className="text-muted-foreground">· {T.rc_mode}</span>
      <span className="text-muted-foreground">· {T.rc_where_head.toLowerCase()}: {n}</span>
      {active > 0 && <span className="text-slow">· {T.rc_state_active}: {active}</span>}
      {r?.default_all && <span className="rounded bg-slow/15 px-1 text-[11px] font-semibold text-slow">{T.rc_default}</span>}
      <ChevronDown className="ml-auto size-4 text-muted-foreground" />
    </button>
  );
}
