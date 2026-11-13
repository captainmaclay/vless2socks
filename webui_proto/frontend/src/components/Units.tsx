import { useState } from "react";
import { ChevronRight, Replace, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ContextMenu, ContextMenuContent, ContextMenuItem, ContextMenuLabel, ContextMenuSeparator, ContextMenuTrigger } from "@/components/ui/context-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { api, useAct, useAppState } from "@/hooks";
import { useUi } from "@/store";
import { T } from "@/texts";
import type { Chain, Hop, Unit } from "@/types";
import { CountryChip, hs, unitView, type UnitStatus } from "./bits";
import { HopContextMenu, HopPanel } from "./HopMenu";

const U_TEXT: Record<UnitStatus, string> = { ok: T.unit_ok, kill: T.unit_kill, wait: T.unit_wait, down: T.unit_down };
const U_COLOR: Record<UnitStatus, string> = { ok: "text-ok", kill: "text-dead", wait: "text-muted-foreground", down: "text-dead" };
const DOT: Record<string, string> = { ok: "bg-ok", slow: "bg-slow", dead: "bg-dead", unknown: "bg-unknown" };

/** "Единицы отказоустойчивости": a row per unit with its mini strip (chains_subs_ui.UnitsPanel). */
export function UnitsPanel({ chain }: { chain: Chain }) {
  const units = chain.units ?? [];
  const act = useAct();
  const ask = useUi((s) => s.ask);
  if (units.length < 2) return null;
  const subs = units.filter((u) => !u.main);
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
      <ul className="flex flex-col">
        {units.map((u) => {
          const n = u.main ? 0 : subs.indexOf(u) + 1;
          return <UnitRow key={u.id} chain={chain} unit={u} n={n} onRemove={() => remove(u, n)} />;
        })}
      </ul>
      <p className="border-t px-4 py-2 text-[11px] text-muted-foreground">{T.subs_hint}</p>
    </div>
  );
}

function UnitRow({ chain, unit: u, n, onRemove }: { chain: Chain; unit: Unit; n: number; onRemove: () => void }) {
  const v = unitView(u);
  return (
    <li data-testid="unit-row" data-unit={u.id} className={cn("flex flex-col gap-1.5 border-b px-4 py-2.5 last:border-0", u.active && "bg-primary/5")}>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px]">
        <span className={cn("font-semibold", u.main && "text-slow")}>{u.main ? T.unit_main : T.unit_sub(n)}</span>
        {u.active && (
          <Tip text={T.unit_active_tip}><span className="rounded bg-primary/15 px-1.5 text-[11px] text-primary">активна</span></Tip>
        )}
        <Tip text={v.status === "kill" ? T.unit_kill_tip : u.error ?? ""}>
          <span className={cn("text-xs", v.status ? U_COLOR[v.status] : "text-muted-foreground")}>{v.status ? U_TEXT[v.status] : "—"}</span>
        </Tip>
        <span className="font-mono text-xs text-muted-foreground tabular">{v.ms != null ? `${v.ms} мс` : "—"}</span>
        <span className="min-w-0 truncate text-xs text-muted-foreground">{T.unit_bridge(u.bridge ?? u.ref ?? "—")}</span>
        {!u.main && (
          <Tip text={T.unit_remove_tip}>
            <Button size="icon-xs" variant="ghost" data-testid="btn-unit-remove" className="ml-auto" onClick={onRemove}><X className="text-destructive" /></Button>
          </Tip>
        )}
      </div>
      <MiniStrip chain={chain} unit={u} n={n} />
    </li>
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
