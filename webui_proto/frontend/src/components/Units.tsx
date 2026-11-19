import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, ChevronRight, Loader2, Plus, Replace, Star, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ContextMenu, ContextMenuContent, ContextMenuItem, ContextMenuLabel, ContextMenuSeparator, ContextMenuTrigger } from "@/components/ui/context-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { api, UNIT_KEY, useAct, useAppState } from "@/hooks";
import { useUi } from "@/store";
import { T } from "@/texts";
import type { Chain, Hop, Unit } from "@/types";
import { CountryChip, hs, unitView, type UnitStatus } from "./bits";
import { rcText, reserveOf, sidSlot, slotAlias } from "./ReserveChain";
import { HopContextMenu, HopPanel } from "./HopMenu";

const U_TEXT: Record<UnitStatus, string> = { ok: T.unit_ok, kill: T.unit_kill, wait: T.unit_wait, down: T.unit_down };
const U_COLOR: Record<UnitStatus, string> = { ok: "text-ok", kill: "text-dead", wait: "text-muted-foreground", down: "text-dead" };
const DOT: Record<string, string> = { ok: "bg-ok", slow: "bg-slow", dead: "bg-dead", unknown: "bg-unknown" };

/** The unit on the chain page (17.11.2026): a sub-chain picked in the units panel - its view (GET .../units/{uid}:
 * its own hop 1, hops 2..N live from the chain) for ChainGraph and the hop table, null - the main unit (the chain). */
export function useUnitScreen(chain: Chain) {
  const pick = useUi((s) => s.unitView);
  const viewUnit = useUi((s) => s.viewUnit);
  const subs = (chain.units ?? []).filter((u) => !u.main);
  const unit = pick?.cid === chain.id ? subs.find((u) => u.id === pick.uid) : undefined;
  const n = unit ? subs.indexOf(unit) + 1 : 0;
  const q = useQuery({
    queryKey: [...UNIT_KEY, chain.id, unit?.id ?? "", unit?.ref ?? "", chain.hops.map((h) => `${h.id}:${h.ref}`).join(",")],
    queryFn: () => api.unitView(chain.id, unit!.id),
    enabled: !!unit,
    retry: false,
    staleTime: 5_000,
  });
  const v = unit ? q.data : undefined;
  const shown = useMemo<Chain | null>(() => {
    if (!unit || !v?.hops?.length) return null;
    const st = unitView(unit).status;
    const h0 = { ...v.hops[0], id: v.hops[0].id || `${unit.id}:hop1`, status: st === "ok" ? "ok" : st === "kill" || st === "down" ? "dead" : "unknown", ping_ms: null } as Hop;
    return {
      ...chain, unit: unit.id, hops: [h0, ...chain.hops.slice(1)], bridge: v.bridge ?? null,
      can_add_left: T.unit_hops_shared, can_add_right: T.unit_hops_shared,
    };
  }, [chain, unit, v]);
  return { unit, n, shown, loading: !!unit && !shown && q.isFetching, back: () => viewUnit(null) };
}

/** "сабцепочка N · настройка" over the scheme while a sub-chain is on the screen: the way back + "★ сделать основной". */
export function UnitBanner({ chain, scr }: { chain: Chain; scr: ReturnType<typeof useUnitScreen> }) {
  const act = useAct();
  const u = scr.unit;
  if (!u) return null;
  const promote = () => {
    scr.back();
    void act(() => api.promoteUnit(chain.id, u.id), T.unit_promoted(scr.n, u.bridge ?? u.ref ?? "?"));
  };
  return (
    <div data-testid="unit-banner" data-unit={u.id} className="flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-lg border border-primary/40 bg-primary/10 px-3 py-2 text-[13px]">
      <Tip text={T.unit_back_tip}>
        <Button size="xs" variant="outline" data-testid="unit-back" onClick={scr.back}><ArrowLeft />{T.unit_back.replace("← ", "")}</Button>
      </Tip>
      <span data-testid="unit-banner-title" className="font-semibold text-primary">{T.unit_editing(scr.n)}</span>
      <span className="text-xs text-muted-foreground">{T.unit_bridge(u.bridge ?? u.ref ?? "—")}</span>
      {scr.loading && <span className="flex items-center gap-1 text-xs text-muted-foreground"><Loader2 className="size-3.5 animate-spin" />{T.unit_loading}</span>}
      <Tip text={T.unit_promote_tip}>
        <Button size="xs" variant="outline" data-testid="unit-banner-promote" className="ml-auto text-slow" onClick={promote}><Star />{T.unit_promote.replace("★ ", "")}</Button>
      </Tip>
      <p className="basis-full text-[11.5px] text-muted-foreground">{T.unit_editing_note}</p>
    </div>
  );
}

/** "Единицы отказоустойчивости": a row per unit with its mini strip (chains_subs_ui.UnitsPanel). */
export function UnitsPanel({ chain }: { chain: Chain }) {
  const units = chain.units ?? [];
  const act = useAct();
  const ask = useUi((s) => s.ask);
  const view = useUi((s) => s.unitView);
  const viewUnit = useUi((s) => s.viewUnit);
  if (units.length < 2) return null;
  const subs = units.filter((u) => !u.main);
  // the unit on the screen: a sub-chain picked by a click, else the main one
  const shown = (view?.cid === chain.id && subs.find((u) => u.id === view.uid)) || units.find((u) => u.main);
  const open = (u: Unit) => viewUnit(u.main ? null : { cid: chain.id, uid: u.id });
  const promote = (u: Unit, n: number) => {
    viewUnit(null);
    return act(() => api.promoteUnit(chain.id, u.id), T.unit_promoted(n, u.bridge ?? u.ref ?? "?"));
  };
  const allDown = units.every((u) => { const s = unitView(u).status; return s === "kill" || s === "down"; });
  const remove = (u: Unit, n: number) =>
    ask({
      title: T.ask_remove_sub(n, u.bridge ?? u.ref ?? "?", chain.name),
      action: T.delete,
      testid: "dlg-confirm-sub-delete",
      onOk: () => act(() => api.removeSub(chain.id, u.id), T.sub_removed),
    });
  return (
    <div data-testid="units-panel" className="min-w-0 rounded-xl border bg-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b px-4 py-2.5">
        <h3 className="text-sm font-semibold">{T.units_head} · {units.length}</h3>
        {chain.standard && <span className="rounded bg-ok/15 px-1.5 py-0.5 text-[11px] text-ok">{T.std_toggle_n(units.length)}</span>}
      </div>
      {allDown && <p className="border-b bg-dead/10 px-4 py-1.5 text-xs text-dead">{T.units_all_down}</p>}
      {chain.parallel_main && <p data-testid="units-parallel-note" className="border-b bg-primary/5 px-4 py-1.5 text-xs text-primary">∥ {T.par_units_note}</p>}
      <ul className="flex flex-col">
        {units.map((u) => {
          const n = u.main ? 0 : subs.indexOf(u) + 1;
          return (
            <UnitRow key={u.id} chain={chain} unit={u} n={n} shown={u === shown} onOpen={() => open(u)}
              onPromote={() => void promote(u, n)} onRemove={() => remove(u, n)} />
          );
        })}
      </ul>
      <p className="border-t px-4 py-2 text-[11px] text-muted-foreground">{T.subs_hint}</p>
    </div>
  );
}

function UnitRow({ chain, unit: u, n, shown, onOpen, onPromote, onRemove }: {
  chain: Chain; unit: Unit; n: number; shown: boolean; onOpen: () => void; onPromote: () => void; onRemove: () => void;
}) {
  const v = unitView(u);
  // a click on the row (not on its buttons / hop pills) - this unit on the screen (scheme + hop 1 setup)
  const click = (e: React.MouseEvent) => {
    // portals (the hop popovers / menus of the strip) bubble through React: only clicks inside the row itself
    if (!e.currentTarget.contains(e.target as Node) || (e.target as HTMLElement).closest("button,[role=button],a,input,label")) return;
    onOpen();
  };
  return (
    <li data-testid="unit-row" data-unit={u.id} data-shown={shown ? "1" : "0"} onClick={click}
      className={cn("flex cursor-pointer flex-col gap-1.5 border-b border-l-2 border-l-transparent px-4 py-2.5 last:border-b-0 hover:bg-accent/40",
        u.active && "bg-primary/5", shown && "border-l-primary bg-primary/10 hover:bg-primary/10")}>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px]">
        <Tip text={u.main ? T.unit_back_tip : T.unit_open_tip}>
          <button type="button" data-testid="unit-open" onClick={onOpen}
            className={cn("cursor-pointer rounded font-semibold hover:underline", u.main && "text-slow", shown && "text-primary")}>
            {u.main ? T.unit_main : T.unit_sub(n)}
          </button>
        </Tip>
        {shown && <span data-testid="unit-shown" className="rounded bg-primary/15 px-1.5 text-[11px] text-primary">{T.unit_selected}</span>}
        {u.active && (
          <Tip text={T.unit_active_tip}><span className="rounded bg-primary/15 px-1.5 text-[11px] text-primary">активна</span></Tip>
        )}
        <Tip text={v.status === "kill" ? T.unit_kill_tip : u.error ?? ""}>
          <span className={cn("text-xs", v.status ? U_COLOR[v.status] : "text-muted-foreground")}>{v.status ? U_TEXT[v.status] : "—"}</span>
        </Tip>
        <span className="font-mono text-xs text-muted-foreground tabular">{v.ms != null ? `${v.ms} мс` : "—"}</span>
        <span className="min-w-0 truncate text-xs text-muted-foreground">{T.unit_bridge(u.bridge ?? u.ref ?? "—")}</span>
        {u.watcher_hold && (
          <Tip text={T.hold_tip(u.watcher_hold)}>
            <span data-testid="unit-hold" className="rounded bg-dead/15 px-1 text-[10.5px] font-semibold text-dead">{T.hold_badge}</span>
          </Tip>
        )}
        {!u.main && (
          <span className="ml-auto flex items-center gap-1">
            <Tip text={T.unit_promote_tip}>
              <Button size="xs" variant="ghost" data-testid="btn-unit-promote" className="h-6 px-1.5 text-[11.5px] text-slow" onClick={onPromote}>
                <Star />{T.unit_promote.replace("★ ", "")}
              </Button>
            </Tip>
            <Tip text={T.unit_remove_tip}>
              <Button size="icon-xs" variant="ghost" data-testid="btn-unit-remove" onClick={onRemove}><X className="text-destructive" /></Button>
            </Tip>
          </span>
        )}
      </div>
      <MiniStrip chain={chain} unit={u} n={n} />
      <UnitReserve chain={chain} unit={u} n={n} />
    </li>
  );
}

/** "Резервный узел" of hop 1 of THIS unit (18.11.2026): its own list next to its own bridge - the chips with ×, "＋ резерв"
 * under the bridge (the main unit - hop 1 of the chain; a sub - ?unit=<uid>). Hidden with settings "parallel_nodes" off
 * and no stored member. */
function UnitReserve({ chain, unit: u, n }: { chain: Chain; unit: Unit; n: number }) {
  const act = useAct();
  const openPicker = useUi((s) => s.openPicker);
  const data = useAppState().data;
  const on = data?.parallel_nodes !== false;
  const select = useUi((s) => s.select);
  // the donor row (if the backend lists it) is not a stored reserve: no × for it
  const list = (u.parallel ?? []).filter((p) => !p.donor);
  if (!on && !list.length) return null;
  const name = u.main ? T.unit_main : T.unit_sub(n);
  const bridge = u.bridge ?? u.ref ?? "—";
  // ?unit=<uid>: a sub - its own hop 1; the main unit - hop 1 of the chain itself (the picker names the unit either way)
  const cid = `${chain.id}#${u.id}`;
  const why = u.parallel_problem ?? null;
  return (
    <div data-testid="unit-rsv" data-unit={u.id} data-n={list.length} className="flex min-w-0 flex-wrap items-center gap-1 pl-4 text-[11.5px]">
      <span className="text-muted-foreground">{T.rsv_unit_label}:</span>
      {list.length === 0 && <span className="text-muted-foreground">{T.rsv_unit_none}</span>}
      {list.map((p) => {
        const st = p.active === false ? "unknown" : hs(p.status);
        // "@reserve" / "@reserve2": the reserve chain of that slot
        const slot = sidSlot(p.sid);
        const tx = rcText(slot || 1);
        return (
          <Tip key={p.sid} text={p.active === false ? T.rsv_inactive(why ?? "") : slot ? tx.cardTip(p.in_use ? T.rc_state_active : T.rc_state_standby) : T.rsv_unit_tip(p.label, name)}>
            <span data-testid="unit-rsv-chip" data-sid={p.sid} data-reserve-chain={slot ? String(slot) : undefined} data-status={st}
              data-in-use={p.in_use === true ? "1" : p.in_use === false ? "0" : undefined}
              className={cn("flex max-w-[200px] items-center gap-1 rounded-md border border-dashed bg-background/60 px-1.5 py-0.5", p.active === false && "opacity-55")}>
              <span className={cn("size-1.5 shrink-0 rounded-full", DOT[st])} />
              {slot ? (
                <button type="button" data-testid="unit-rsv-goto" className="cursor-pointer truncate font-medium text-primary hover:underline"
                  onClick={(e) => { e.stopPropagation(); select(p.chain ?? reserveOf(data, slot).cid ?? slotAlias(slot)); }}>{tx.card}</button>
              ) : (<><CountryChip cc={p.country} /><span className="truncate">{p.label}</span></>)}
              {p.watcher_hold && <span data-testid="unit-rsv-hold" title={T.hold_tip(p.watcher_hold)} className="text-[10px] font-semibold text-dead">⛔</span>}
              {p.ping_ms != null && p.active !== false && <span className="font-mono text-[10.5px] text-muted-foreground">{p.ping_ms}</span>}
              {p.in_use === true && p.active !== false && <span data-testid="unit-rsv-in-use" title={T.rsv_in_use_tip} className="text-[10px] font-semibold text-slow">{T.rsv_in_use}</span>}
              <button type="button" data-testid="unit-rsv-remove" aria-label={T.rsv_remove}
                onClick={(e) => { e.stopPropagation(); void act(() => api.removeParallel(cid, 0, p.sid), T.rsv_removed(slot ? tx.name : p.label)); }}
                className="flex size-4 cursor-pointer items-center justify-center rounded text-muted-foreground hover:bg-dead/15 hover:text-dead">
                <X className="size-3" />
              </button>
            </span>
          </Tip>
        );
      })}
      {on && (
        <Tip text={why ?? T.rsv_unit_add_tip(name, bridge)}>
          <span className="inline-flex">
            <Button size="xs" variant="ghost" data-testid="btn-unit-rsv-add" data-unit={u.id} data-why={why ?? undefined} disabled={!!why}
              className="h-5 gap-0.5 px-1.5 text-[11px] text-primary"
              onClick={(e) => { e.stopPropagation(); openPicker({ mode: "parallel", cid, index: 0 }); }}>
              <Plus className="size-3" />{T.rsv_unit_add}
            </Button>
          </span>
        </Tip>
      )}
    </div>
  );
}

/** The unit's chain scaled down: hop 1 - the unit's own bridge, hops 2..N - the shared ones. */
function MiniStrip({ chain, unit, n }: { chain: Chain; unit: Unit; n: number }) {
  return (
    <Tip text={unit.main ? T.shared_hop_note : T.unit_strip_tip(n)} side="bottom">
      <div className="flex min-w-0 items-center gap-1 overflow-x-auto pb-0.5">
        {chain.hops.map((h, i) => (
          <div key={h.id} className="flex shrink-0 items-center gap-1">
            {i > 0 && <ChevronRight className="size-3.5 text-muted-foreground" />}
            {i === 0 && !unit.main ? <UnitHop chain={chain} unit={unit} n={n} hop={h} /> : <SharedHop chain={chain} hop={h} />}
          </div>
        ))}
      </div>
    </Tip>
  );
}

function Pill({ hop, label, cc, own, ...rest }: { hop: Hop; label: string; cc?: string | null; own?: boolean } & React.ComponentProps<"button">) {
  return (
    <button
      {...rest}
      className={cn(
        "flex max-w-[220px] cursor-pointer items-center gap-1.5 rounded-md border bg-background/60 px-2 py-1 text-[12px] hover:border-primary/60",
        own && "border-primary/50 bg-primary/5",
      )}
    >
      <span className={cn("size-1.5 shrink-0 rounded-full", DOT[hs(hop.status)])} />
      <span className="shrink-0 text-[10px] font-bold text-muted-foreground">{hop.index + 1}</span>
      <CountryChip cc={cc} />
      <span className="truncate">{label}</span>
    </button>
  );
}

function SharedHop({ chain, hop }: { chain: Chain; hop: Hop }) {
  const [open, setOpen] = useState(false);
  return (
    <ContextMenu>
      <Popover open={open} onOpenChange={setOpen}>
        <ContextMenuTrigger asChild>
          <PopoverTrigger asChild>
            <Pill hop={hop} label={hop.label} cc={hop.country} data-testid="unit-hop" />
          </PopoverTrigger>
        </ContextMenuTrigger>
        <PopoverContent className="max-h-[min(640px,var(--radix-popover-content-available-height))] w-[340px] overflow-y-auto" onOpenAutoFocus={(e) => e.preventDefault()}>
          <p className="mb-2 text-xs text-muted-foreground">{T.shared_hop_note}</p>
          <HopPanel chain={chain} hop={hop} onDone={() => setOpen(false)} />
        </PopoverContent>
      </Popover>
      <HopContextMenu chain={chain} hop={hop} />
    </ContextMenu>
  );
}

/** Hop 1 of a sub-chain: its own bridge. Click / right click - the editor of hop 1 of THAT unit. */
function UnitHop({ chain, unit, n, hop }: { chain: Chain; unit: Unit; n: number; hop: Hop }) {
  const [open, setOpen] = useState(false);
  const openPicker = useUi((s) => s.openPicker);
  const nodes = useAppState().data?.nodes ?? [];
  const node = nodes.find((x) => x.id === unit.ref);
  const v = unitView(unit);
  const pseudo: Hop = { ...hop, ref: unit.ref ?? "", label: unit.bridge ?? node?.name ?? "—", status: v.status === "ok" ? "ok" : v.status === "kill" || v.status === "down" ? "dead" : "unknown" };
  const replace = () => { setOpen(false); openPicker({ mode: "unit", cid: chain.id, uid: unit.id, n }); };
  const body = (
    <>
      <div className="text-xs text-muted-foreground">{T.unit_hop_note(n)}</div>
      <div className="flex items-center gap-1.5 text-sm font-semibold"><CountryChip cc={node?.country} /><span className="break-words">{pseudo.label}</span></div>
    </>
  );
  return (
    <ContextMenu>
      <Popover open={open} onOpenChange={setOpen}>
        <ContextMenuTrigger asChild>
          <PopoverTrigger asChild>
            <Pill hop={pseudo} label={pseudo.label} cc={node?.country} own data-testid="unit-hop1" />
          </PopoverTrigger>
        </ContextMenuTrigger>
        <PopoverContent className="flex w-[300px] flex-col gap-2" onOpenAutoFocus={(e) => e.preventDefault()}>
          {body}
          <Button size="xs" variant="secondary" data-testid="btn-unit-hop-replace" onClick={replace}><Replace />{T.menu_replace}</Button>
          <p className="text-[11px] text-muted-foreground">← / → и удаление звена 1 у сабцепочки выключены: место своего моста единицы не двигается</p>
        </PopoverContent>
      </Popover>
      <ContextMenuContent className="w-72">
        <ContextMenuLabel>{T.unit_hop_note(n)}</ContextMenuLabel>
        <ContextMenuSeparator />
        <ContextMenuItem onSelect={replace}><Replace />{T.menu_replace}</ContextMenuItem>
        <ContextMenuItem disabled>{T.menu_left}</ContextMenuItem>
        <ContextMenuItem disabled>{T.menu_right}</ContextMenuItem>
        <ContextMenuItem disabled variant="destructive">{T.menu_remove}</ContextMenuItem>
      </ContextMenuContent>
    </ContextMenu>
  );
}
