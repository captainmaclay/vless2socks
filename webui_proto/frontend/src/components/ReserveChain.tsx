import { useQuery } from "@tanstack/react-query";
import { toast } from "sonner";
import { ChevronDown, HeartHandshake, ShieldCheck, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { Tip } from "@/components/ui/tooltip";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";
import { api, reserveKey, useAct, useAppState } from "@/hooks";
import { useUi } from "@/store";
import { roleOf, T } from "@/texts";
import {
  RESERVE2_SID, RESERVE_SID, type AppState, type Chain, type DonorRow, type ReserveApplied, type ReserveApplyReply, type ReserveInfo, type ReserveSlot,
} from "@/types";

/** "Резервный узел" (RESERVE_CHAIN_CONTRACT.md) and "Резервный узел 2" (RESERVE2_DONOR_CONTRACT.md §1.4, 18.11.2026):
 * service chains (Chain.reserve_node, Chain.reserve_slot 1 | 2) - their cards pinned right after the main node (slot 1,
 * then slot 2), the detail = ChainDetail + ReserveBlock. RSV_ID / RSV2_ID are the selection aliases ("open the reserve
 * node" before its cid is known: ⚙ of the mods, links) - App turns them into the chain id. */
export const RSV_ID = RESERVE_SID;
export const RSV2_ID = RESERVE2_SID;
export const SLOTS: ReserveSlot[] = [1, 2];

/** sid "@reserve" / "@reserve2" of Hop.parallel / Unit.parallel / candidates (any slot) */
export const isRsvSid = (sid?: string | null) => sid === RESERVE_SID || sid === RESERVE2_SID;
/** the slot of a reserve sid (0 - not a reserve chain) */
export const sidSlot = (sid?: string | null): 0 | ReserveSlot => (sid === RESERVE_SID ? 1 : sid === RESERVE2_SID ? 2 : 0);
export const slotSid = (slot: ReserveSlot) => (slot === 2 ? RESERVE2_SID : RESERVE_SID);
export const slotAlias = (slot: ReserveSlot) => (slot === 2 ? RSV2_ID : RSV_ID);

/** The slot of a chain: Chain.reserve_slot; an older backend without it - by /api/state reserve_chain2, else 1. */
export function slotOf(c?: Chain | null, s?: AppState): 0 | ReserveSlot {
  if (!c?.reserve_node) return 0;
  if (c.reserve_slot === 1 || c.reserve_slot === 2) return c.reserve_slot;
  return s?.reserve_chain2 && s.reserve_chain2 === c.id ? 2 : 1;
}

/** The slot is on in total: 1 - settings "parallel_nodes"; 2 - "parallel_nodes" AND "reserve2.enabled". */
export const slotOn = (s: AppState | undefined, slot: ReserveSlot) =>
  s?.parallel_nodes !== false && (slot === 1 || !!s?.reserve2?.enabled);

/** The reserve chain of a slot (null - not created / not in the list) and its switch. */
export function reserveOf(s?: AppState, slot: ReserveSlot = 1): { on: boolean; cid: string | null; chain: Chain | null } {
  const on = slotOn(s, slot);
  const ref = slot === 2 ? s?.reserve_chain2 : s?.reserve_chain;
  const chains = s?.chains ?? [];
  const chain = chains.find((c) => slotOf(c, s) === slot) ?? (ref ? chains.find((c) => c.id === ref) ?? null : null);
  return { on, cid: chain?.id ?? ref ?? null, chain };
}

export function useReserveChain(slot: ReserveSlot = 1) {
  return reserveOf(useAppState().data, slot);
}

/** The chains of the list: a reserve slot off - its chain is hidden (stopped, not deleted). */
export function visibleChains(s?: AppState): Chain[] {
  return (s?.chains ?? []).filter((c) => { const k = slotOf(c, s); return !k || slotOn(s, k); });
}

/** The texts of a slot (slot 1 - the old ones, unchanged). */
export function rcText(slot: ReserveSlot) {
  const two = slot === 2;
  return {
    card: two ? `‖ ${T.rc2_card}` : T.rc_card,
    name: two ? T.rc2_card : T.rsv_mode,
    badge: two ? T.rc2_badge : T.rc_badge,
    tip: two ? T.rc2_tip : T.rc_tip,
    locked: two ? T.rc2_locked : T.rc_locked,
    head: two ? T.rc2_block_head : T.rc_block_head,
    hint: two ? T.rc2_block_hint : T.rc_block_hint,
    off: two ? T.rc2_off_note : T.rc_off_note,
    empty: two ? T.rc2_empty : T.rc_empty,
    mode: two ? T.rsv2_mode : T.rsv_mode,
    modeOn: two ? T.rsv2_mode_on : T.rsv_mode_on,
    modeOff: two ? T.rsv2_mode_off : T.rsv_mode_off,
    defHint: two ? T.rc2_default_hint : T.rc_default_hint,
    defOn: two ? T.rc2_default_on : T.rc_default_on,
    defOff: two ? T.rc2_default_off : T.rc_default_off,
    whereNone: two ? T.rc2_where_none : T.rc_where_none,
    viaReserveTip: two ? T.rc2_via_reserve_tip : T.rc_via_reserve_tip,
    viaPoolTip: two ? T.rc2_via_pool_tip : T.rc_via_pool_tip,
    unapply: two ? T.rc2_unapply : T.rc_unapply,
    unapplied: two ? T.rc2_unapplied : T.rc_unapplied,
    applyHint: two ? T.rc2_apply_hint : T.rc_apply_hint,
    applyDone: two ? T.rc2_apply_done : T.rc_apply_done,
    applyNone: two ? T.rc2_apply_none : T.rc_apply_none,
    applyHop: two ? T.rc2_apply_hop : T.rc_apply_hop,
    cardTip: two ? T.rc2_card_tip : T.rc_card_tip,
    pickSub: two ? T.rc2_pick_sub : T.rc_pick_sub,
    none: two ? T.rc2_none : T.rc_none,
    service: two ? T.rc2_service : "служебная · резерв",
  };
}

/** "сейчас: <bridge> → <exit>" of the reserve chain: the active unit's bridge, the exit hop */
function nowOf(c: Chain): string {
  const unit = (c.units ?? []).find((u) => u.active) ?? (c.units ?? []).find((u) => u.main);
  const bridge = (unit?.bridge ?? c.hops[0]?.label) || "";
  const exit = c.hops.length > 1 ? c.hops[c.hops.length - 1].label : "";
  return exit ? `${bridge} → ${exit}` : bridge;
}

/** The plaque of the reserve chain (list card, detail header): "‖ Резервный узел · :port", on / off, now. */
export function RsvChainPlaque({ chain, slot = 1, className }: { chain: Chain; slot?: ReserveSlot; className?: string }) {
  const data = useAppState().data;
  const on = slotOn(data, slot);
  const cur = nowOf(chain);
  const tx = rcText(slot);
  const rsvMode = data?.reserve_modes?.[String(slot)]?.mode ?? "triple_vless_plus_awg";
  return (
    <div data-testid="rsvchain-plaque" data-slot={slot} data-enabled={on ? "1" : "0"} className={cn("flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 text-[11px]", className)}>
      <Tip text={tx.tip}>
        <span className="inline-flex items-center gap-1 rounded bg-primary/15 px-1.5 py-px font-semibold text-primary"><ShieldCheck className="size-3" />{tx.badge(chain.local_socks)}</span>
      </Tip>
      <span data-testid="rsvchain-onoff" data-slot={slot} className={cn("rounded px-1 py-px font-medium", on ? "bg-ok/15 text-ok" : "bg-muted text-muted-foreground")}>{on ? T.systun_state_on : T.systun_state_off}</span>
      {rsvMode !== "manual" && (
        <span data-testid="rsvchain-mode-badge" data-slot={slot} data-mode={rsvMode} className="rounded bg-primary/10 px-1 py-px font-medium text-primary">
          {T.systun_mode_labels[rsvMode] ?? rsvMode}
        </span>
      )}
      {cur && <span data-testid="rsvchain-current" data-slot={slot} className="truncate text-muted-foreground">{T.systun_now(cur)}</span>}
    </div>
  );
}

const STATE_CLS: Record<string, string> = { active: "bg-slow/20 text-slow", standby: "bg-muted text-muted-foreground", dead: "bg-dead/15 text-dead" };
const stateText = (s?: string) => (s === "active" ? T.rc_state_active : s === "dead" ? T.rc_state_dead : T.rc_state_standby);
/** via (server.reserve_json): reserve - stored "@reserve", pool - by default_all; own (only proxies) - not listed */
const viaOf = (slot: ReserveSlot): Record<string, [string, string, string]> => ({
  reserve: [T.rc_via_reserve, rcText(slot).viaReserveTip, "bg-primary/10 text-primary"],
  pool: [T.rc_via_pool, rcText(slot).viaPoolTip, "bg-slow/15 text-slow"],
});
const nApplied = (r: unknown) => {
  const a = (r as ReserveApplyReply | undefined)?.applied;
  return Array.isArray(a) ? a.length : 0;
};
/** "Применить ко всем" took nothing because of a cycle (RESERVE_LOOP / the cycle through the main node - the backend
 * puts it into skipped, not 409): the refusal itself, as an error */
const loopSkip = (r: unknown) => (r as ReserveApplyReply | undefined)?.skipped?.find((x) => /^цикл/.test(x.reason ?? ""))?.reason;

/** The block "Резервный узел" / "Резервный узел 2" of a reserve chain's detail: the switch, the mode (only when the main
 * one fails), "Резерв по умолчанию для всех узлов", where its sid stands (× takes it off), "Применить" to another chain
 * and the donors it borrowed now. */
export function ReserveBlock({ chain, slot = 1 }: { chain: Chain; slot?: ReserveSlot }) {
  const s = useAppState().data;
  const act = useAct();
  const ui = useUi();
  const tx = rcText(slot);
  const sid = slotSid(slot);
  const q = useQuery({ queryKey: reserveKey(slot), queryFn: () => api.getReserve(slot), refetchInterval: 5000, staleTime: 2000 });
  const r: ReserveInfo | undefined = q.data;
  const main = s?.parallel_nodes !== false;
  const on = slotOn(s, slot);
  // slot 2: its switch is settings "reserve2" (stored), and it works only under the common switch "parallel_nodes"
  const stored = slot === 1 ? main : !!s?.reserve2?.enabled;
  const needMain = slot === 2 && !main;
  const flip = (v: boolean) => void act(() => (slot === 1 ? api.putParallelNodes(v) : api.putReserve2(v)), v ? tx.modeOn : tx.modeOff);
  const VIA = viaOf(slot);
  const applied: ReserveApplied[] = (r?.applied ?? []).filter((a) => a.via !== "own");
  const ownOnly = (r?.applied ?? []).length - applied.length;
  // other chains: the main node and ordinary ones; the other reserve chain too (cross reserves - explicitly, one way)
  const others: Chain[] = (s?.chains ?? []).filter((c) => c.id !== chain.id && c.hops.length > 0 && (!c.reserve_node || slotOf(c, s) !== slot));
  const nameOf = (cid: string) => (s?.chains ?? []).find((c) => c.id === cid)?.name ?? cid;
  const roleIn = (cid: string, hop: number) => {
    const n = (s?.chains ?? []).find((c) => c.id === cid)?.hops.length ?? 0;
    return roleOf(hop, n);
  };
  const donors: DonorRow[] = r?.donors ?? chain.donors ?? [];
  return (
    <section data-testid="rsvchain-block" data-slot={slot} data-on={on ? "1" : "0"} id="rsvchain-block" className="flex flex-col gap-3 rounded-xl border border-primary/30 bg-primary/5 p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold">{tx.head}</h3>
        <Tip text={needMain ? T.rc2_need_main : tx.mode}>
          <label data-testid="rsvchain-enabled" data-slot={slot} data-on={on ? "1" : "0"} className={cn("ml-auto flex items-center gap-2 rounded-md border bg-card px-2.5 py-1 text-[13px]", needMain ? "cursor-not-allowed opacity-60" : "cursor-pointer")}>
            <Switch data-testid="rsvchain-enabled-switch" checked={stored} disabled={needMain} onCheckedChange={flip} />
            {tx.mode}
          </label>
        </Tip>
      </div>
      <p className="text-xs text-muted-foreground">{tx.hint}</p>
      {needMain && <p data-testid="rsvchain-need-main" className="rounded-md border border-slow/40 bg-slow/10 px-3 py-2 text-[13px] text-slow">{T.rc2_need_main}</p>}
      {on && chain.hops.length === 0 && <p data-testid="rsvchain-empty" className="rounded-md border border-dead/40 bg-dead/10 px-3 py-2 text-[13px] text-dead">{tx.empty}</p>}
      {!on && <p data-testid="rsvchain-off" className="rounded-md border border-slow/40 bg-slow/10 px-3 py-2 text-[13px] text-slow">{tx.off}</p>}
      {donors.length > 0 && (
        <div data-testid="rsvchain-donors" className="flex flex-col gap-1 rounded-lg border border-peach/40 bg-peach/5 p-3">
          <h4 className="flex items-center gap-1.5 text-[13px] font-semibold"><HeartHandshake className="size-4 text-peach" />{T.rc_donors_head}</h4>
          <ul className="flex flex-col gap-1">
            {donors.map((d) => (
              <li key={d.key} data-testid="rsvchain-donor" data-hop={d.hop} data-unit={d.unit ?? undefined} data-sid={d.sid} data-from={d.from_chain}
                data-mode={d.mode} data-status={d.status} className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-[12.5px]">
                <span className="text-muted-foreground">{T.rc_donor_line(roleOf(d.hop, chain.hops.length))}{d.unit ? ` · ${d.unit}` : ""}</span>
                <span className="truncate">{d.label}</span>
                <span className="text-muted-foreground">из</span>
                <button className="cursor-pointer truncate font-medium text-primary hover:underline" onClick={() => ui.select(d.from_chain)}>{d.from_name || nameOf(d.from_chain)}</button>
                {d.mode === "via" && <span className="rounded bg-muted px-1 text-[10.5px] text-muted-foreground">{T.donor_via}</span>}
                <span className={cn("rounded px-1 text-[10.5px] font-semibold", d.status === "dead" ? "bg-dead/15 text-dead" : d.in_use ? "bg-slow/20 text-slow" : "bg-muted text-muted-foreground")}>
                  {d.status === "dead" ? T.donor_dead : d.in_use ? T.donor_in_use : T.donor_standby}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        <div className="flex flex-col gap-2 rounded-lg border bg-card p-3">
          <div data-testid="rsvchain-mode" data-mode="failover" className="flex flex-col gap-1">
            <h4 className="text-[13px] font-semibold">{T.rc_mode_head}: {T.rc_mode}</h4>
            <p className="text-xs text-muted-foreground">{T.rc_mode_hint}</p>
          </div>
          <label className="flex cursor-pointer items-start gap-2 border-t pt-2">
            <span className="flex-1">
              <span className="block text-[13px] font-medium">{T.rc_default}</span>
              <span className="block text-xs text-muted-foreground">{tx.defHint}</span>
            </span>
            <Switch data-testid="rsvchain-default" checked={!!r?.default_all} disabled={!r || !on}
              onCheckedChange={(v) => void act(() => api.putReserve({ default_all: v }, slot), v ? tx.defOn : tx.defOff)} />
          </label>
        </div>

        <div className="flex flex-col gap-2 rounded-lg border bg-card p-3">
          <h4 className="text-[13px] font-semibold">{T.rc_where_head}</h4>
          {applied.length === 0 && <p data-testid="rsvchain-where-none" className="text-xs text-muted-foreground">{tx.whereNone}</p>}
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
                    <Tip text={tx.unapply}>
                      <button type="button" data-testid="rsvchain-where-remove" aria-label={tx.unapply}
                        onClick={() => void act(() => api.unapplyReserve(a.cid, a.hop, a.unit ?? null, slot), tx.unapplied(a.name || nameOf(a.cid), role))}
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
        <p className="text-xs text-muted-foreground">{tx.applyHint}</p>
        {others.length === 0 && <p className="text-xs text-muted-foreground">{T.rc_apply_none_chains}</p>}
        <ul className="flex flex-col gap-1">
          {others.map((c) => (
            <li key={c.id} data-testid="rsvchain-apply-row" data-chain={c.id} className="flex min-w-0 items-center gap-2 text-[12.5px]">
              <span className="min-w-0 flex-1 truncate">{c.system_tun ? `${c.name} · TUN` : c.name}</span>
              <Button size="xs" variant="outline" data-testid="rsvchain-apply-all" disabled={!on}
                onClick={() => void act(() => api.applyReserve(c.id, null, null, slot), (res) => {
                  if (nApplied(res)) return tx.applyDone(c.name, nApplied(res));
                  const loop = loopSkip(res);
                  if (loop) { toast.error(loop); return ""; }
                  return tx.applyNone(c.name);
                })}>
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
                    const has = (h.parallel ?? []).some((p) => p.sid === sid && !p.pool);
                    return (
                      <DropdownMenuItem key={h.id} data-testid="rsvchain-apply-hop" data-hop={h.index} disabled={has}
                        onSelect={() => void act(() => api.applyReserve(c.id, h.index, null, slot), tx.applyHop(c.name, role))}>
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

/** A compact strip of a reserve chain on top of its detail: mode, applied, default - a link down to the block. */
export function ReserveStrip({ slot = 1 }: { slot?: ReserveSlot }) {
  const q = useQuery({ queryKey: reserveKey(slot), queryFn: () => api.getReserve(slot), refetchInterval: 5000, staleTime: 2000 });
  const r = q.data;
  const mine = (r?.applied ?? []).filter((a) => a.via !== "own");
  const n = mine.length;
  const active = mine.filter((a) => a.state === "active").length;
  return (
    <button type="button" data-testid="rsvchain-strip" data-slot={slot} data-applied={n} data-active={active}
      onClick={() => document.getElementById("rsvchain-block")?.scrollIntoView({ behavior: "smooth", block: "start" })}
      className="flex w-full cursor-pointer flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border border-primary/30 bg-primary/5 px-3 py-2 text-left text-[12.5px] hover:bg-primary/10">
      <ShieldCheck className="size-4 text-primary" />
      <span className="font-semibold text-primary">{rcText(slot).head}</span>
      <span className="text-muted-foreground">· {T.rc_mode}</span>
      <span className="text-muted-foreground">· {T.rc_where_head.toLowerCase()}: {n}</span>
      {active > 0 && <span className="text-slow">· {T.rc_state_active}: {active}</span>}
      {r?.default_all && <span className="rounded bg-slow/15 px-1 text-[11px] font-semibold text-slow">{T.rc_default}</span>}
      <ChevronDown className="ml-auto size-4 text-muted-foreground" />
    </button>
  );
}
