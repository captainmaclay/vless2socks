import { memo, useEffect, useMemo, useRef, useState, type CSSProperties, type RefObject } from "react";
import {
  Background, BackgroundVariant, Handle, MarkerType, Position, ReactFlow, ReactFlowProvider, useReactFlow,
  type Edge, type Node, type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { ArrowUpRight, Globe, HeartHandshake, Link2, Loader2, Monitor, Plus, ShieldCheck, TriangleAlert, X } from "lucide-react";
import { ContextMenu, ContextMenuTrigger } from "@/components/ui/context-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { useUi } from "@/store";
import { protoTitle, roleOf, T } from "@/texts";
import { api, useAct, useAppState } from "@/hooks";
import { scoped } from "@/api";
import type { Chain, DonorRow, Hop, HopStatus, ParallelNode, RouteBridge, ViaMain } from "@/types";
import { CountryChip, hasExitNode, HopFlags, hs, nestedOf, PingBadge } from "./bits";
import { useGlobe } from "./globe";
import { HopContextMenu, HopPanel, NextSetNodeButton } from "./HopMenu";
import { isCarrierRef } from "./Bridge";
import { isRsvSid, rcText, sidSlot, slotAlias, useReserveChain } from "./ReserveChain";
import { edgeTypes, type FlowRole } from "./FlowEdge";

const HOP_W = 212;
const HOP_H = 96;
const END_W = 104;
const END_H = 64;
const PLUS = 26;
const BETWEEN_PLUS = 24;
const BETWEEN_GAP = 16;
const GAP = 26;
/** "Главный ∥ мост": the vertical gap of the stacked column (main node over the bridge) - the "∥" badge sits in it */
const VGAP = 26;
const BADGE_W = 104;
const BADGE_H = 18;
/** "Резервный узел" in parallel: the stacked node cards under the hop of their level and the "＋" under the stack */
const RSV_H = 62;
const RSV_GAP = 12;
const RSV_PLUS = 22;

const STATUS_RING: Record<HopStatus, string> = {
  ok: "before:bg-ok",
  slow: "before:bg-slow",
  dead: "before:bg-dead",
  unknown: "before:bg-unknown",
};
const EDGE_COLOR: Record<HopStatus, string> = { ok: "var(--ok)", slow: "var(--slow)", dead: "var(--dead)", unknown: "var(--unknown)" };

type HopData = { chain: Chain; hop: Hop };
type EndData = { kind: "pc" | "net"; chain: Chain };
type PlusData = { side: "left" | "right"; chain: Chain };
type BetweenPlusData = { chain: Chain; index: number; prevIndex: number; nextIndex: number };
type RsvData = { chain: Chain; hop: Hop; node: ParallelNode };
/** "Донор прокси вне очереди": the borrowed proxy - the last card of the level's ladder */
type DonorData = { chain: Chain; hop: Hop; donor: DonorRow };
/** pick - the "Резервный узел" add mode of the chain (header switch / button): the "＋" is highlighted */
type RsvPlusData = { chain: Chain; hop: Hop; pick?: boolean };
/** "Резервный узел" on (settings "parallel_nodes") and the add mode of this chain */
type RsvOpts = { on: boolean; pick: boolean };
/** par - "Главный ∥ мост": the main node beside the bridge (its own path to the exit node), not before hop 1 */
type ParMain = { alive: boolean | null; ms: number | null; end: string };
type MainData = { via: ViaMain; par?: ParMain };
/** a socket-exit chain riding the On-Bridge chain of its node (Chain.par_route.bridge): that chain's bridge stands in
 * place of the chain's own hop 1 (which carries none of the traffic) - the real path */
type RouteData = { chain: Chain; hop: Hop; bridge: RouteBridge; rid: string; rname: string };

/** The status of the main node link: its chain state (live from the list when present). */
const viaStatus = (v: ViaMain): HopStatus => (v.state === "up" ? "ok" : v.state === "down" || v.state === "error" ? "dead" : "unknown");

const handles = (
  <>
    <Handle type="target" position={Position.Left} isConnectable={false} />
    <Handle type="source" position={Position.Right} isConnectable={false} />
  </>
);

/** The card carries live traffic: its soft breathing glow at the status bar (index.css .v2s-breathe - opacity only,
 * paused while the page is hidden, still with prefers-reduced-motion). */
function Glow({ status }: { status: HopStatus }) {
  if (status !== "ok" && status !== "slow") return null;
  return (
    <span aria-hidden className={cn("v2s-breathe pointer-events-none absolute inset-y-0 left-0 w-12 bg-linear-to-r to-transparent",
      status === "slow" ? "from-slow/25" : "from-ok/25")} />
  );
}
/** a hop of a running chain that carries its level itself (no reserve / donor of the level in use) */
const hopGlow = (chain: Chain, hop: Hop) => chain.state === "up"
  && !(ladderOf(hop).some((p) => p.in_use === true && p.active !== false) || donorOf(chain, hop)?.in_use === true);

const HopNode = memo(function HopNode({ data }: NodeProps<Node<HopData>>) {
  const { chain, hop } = data;
  const [open, setOpen] = useState(false);
  const select = useUi((s) => s.select);
  const exit = hop.index === chain.hops.length - 1;
  const role = roleOf(hop.index, chain.hops.length);
  const globe = useGlobe(chain, hop.index, role);
  const nested = nestedOf(hop);
  const service = chain.service && hop.index === 0;
  const carrierRef = hop.carrier || (isCarrierRef(hop.ref) ? hop.ref : null);
  const isCarrier = !!carrierRef;
  const isMainReserveCarrier = Boolean(
    chain.system_tun && (carrierRef === "@reserve" || carrierRef === "@reserve2"),
  );
  const status = hs(hop.status);
  return (
    <ContextMenu>
      <Popover open={open} onOpenChange={setOpen}>
        <ContextMenuTrigger asChild>
          <PopoverTrigger asChild>
            <div
              role="button"
              tabIndex={0}
              data-testid="hop-card"
              data-hop={hop.index}
              data-status={status}
              data-carrier={carrierRef ?? undefined}
              style={{ width: HOP_W, height: HOP_H }}
              className={cn(
                "nodrag nopan group relative flex cursor-pointer flex-col overflow-hidden rounded-lg border bg-card px-3 pt-2 pb-1.5 text-left shadow-sm transition-[border-color,box-shadow] outline-none hover:border-primary/60 hover:shadow-md focus-visible:ring-2 focus-visible:ring-ring/40",
                "before:absolute before:inset-y-0 before:left-0 before:w-[3px] before:transition-colors",
                STATUS_RING[status],
                isCarrier && "border-dashed border-primary/50 bg-primary/5 hover:border-primary",
                isCarrier && status === "dead" && "border-dead/70 bg-dead/5",
                open && "border-primary ring-2 ring-primary/25",
                hop.error && "border-dead/60",
              )}
            >
              {handles}
              {hopGlow(chain, hop) && <Glow status={status} />}
              <div className="flex items-center gap-1.5">
                {isCarrier ? (
                  <>
                    <span className="flex shrink-0 items-center gap-0.5 rounded bg-primary/15 px-1.5 py-px text-[10px] leading-4 font-bold text-primary">
                      {carrierRef === "@main"
                        ? <><ShieldCheck className="size-3" />{T.via_badge}</>
                        : carrierRef === "@main2"
                          ? <><ShieldCheck className="size-3" />Главный 2</>
                          : carrierRef === "@reserve2"
                            ? "‖ Резерв 2"
                            : "‖ Резерв"}
                    </span>
                    <span className="truncate text-[11px] font-medium text-primary/80">
                      {isMainReserveCarrier ? T.reserve_entry_badge : T.bridgeless_badge}
                    </span>
                  </>
                ) : (
                  <>
                    <span className={cn("shrink-0 rounded px-1.5 py-px text-[10px] leading-4 font-bold", exit ? "bg-peach text-background" : "bg-primary text-primary-foreground")}>
                      {role}
                    </span>
                    <span className="truncate text-[11px] font-medium text-purple">{service ? "🌉 мост" : protoTitle(hop.type ?? "")}</span>
                  </>
                )}
                <span className="ml-auto flex shrink-0 items-center gap-0.5">
                  <Tip text={T.globe_tip}>
                    <button
                      data-testid="hop-globe"
                      onClick={(e) => { e.stopPropagation(); void globe.run(); }}
                      onPointerDown={(e) => e.stopPropagation()}
                      className="flex size-5 cursor-pointer items-center justify-center rounded text-muted-foreground hover:bg-accent hover:text-foreground"
                    >
                      {globe.busy || hop.checking ? <Loader2 className="size-3.5 animate-spin" /> : <Globe className="size-3.5" />}
                    </button>
                  </Tip>
                  <PingBadge status={hop.status} ms={hop.ping_ms} className="min-w-[46px]" />
                </span>
              </div>
              <div className="mt-1 line-clamp-2 text-[12.5px] leading-[16px] font-semibold break-words" title={hop.label}>{hop.label}</div>
              {hop.mode_label && (
                <div className="mt-0.5 flex items-center">
                  <span
                    data-testid="hop-mode-badge"
                    data-mode={hop.mode ?? undefined}
                    title={hop.mode_label}
                    className="max-w-full truncate rounded bg-primary/10 px-1.5 py-px text-[10px] leading-[14px] font-medium text-primary"
                  >
                    {hop.mode_label}
                  </span>
                </div>
              )}
              <div className="mt-auto flex items-center gap-1.5 text-[11px] text-muted-foreground">
                <CountryChip cc={hop.country} />
                {(hop.socket || isCarrier) && hop.port ? <span className="font-mono">:{hop.port}</span> : null}
                {nested ? (
                  <Tip text={T.nested_tip(nested.name, nested.text)}>
                    <button
                      data-testid="hop-nested"
                      onClick={(e) => { e.stopPropagation(); select(nested.id); }}
                      onPointerDown={(e) => e.stopPropagation()}
                      className="flex min-w-0 cursor-pointer items-center gap-0.5 truncate rounded px-1 text-primary hover:bg-primary/10"
                    >
                      <Link2 className="size-3 shrink-0" /><span className="truncate">{nested.name}</span>
                    </button>
                  </Tip>
                ) : hop.sets?.length ? (
                  <span className="truncate text-slow">⭐ наборы · {hop.sets.length}</span>
                ) : hop.kind === "set" ? (
                  <span className="truncate">набор</span>
                ) : null}
                {(hop.par_carrier ?? 0) > 0 && (
                  <Tip text={T.rsv_main_off_tip(hop.parallel?.[(hop.par_carrier ?? 1) - 1]?.label ?? "")}>
                    <span data-testid="hop-rsv-carrier" data-carrier={hop.par_carrier ?? 0} className="shrink-0 rounded bg-slow/20 px-1 text-[10px] leading-4 font-semibold text-slow">{T.rsv_main_off}</span>
                  </Tip>
                )}
                {(chain.lent ?? []).filter((l) => l.hop === hop.index).slice(0, 1).map((l) => (
                  <Tip key={`${l.to_chain}:${l.to_hop}`} text={T.donor_lent_tip(l.to_name, `bridge${l.to_hop + 1}`)}>
                    <button data-testid="donor-lent" data-to={l.to_chain} data-sid={l.sid} data-in-use={l.in_use === true ? "1" : l.in_use === false ? "0" : undefined}
                      onClick={(e) => { e.stopPropagation(); select(l.to_chain); }}
                      onPointerDown={(e) => e.stopPropagation()}
                      className="flex min-w-0 shrink cursor-pointer items-center gap-0.5 truncate rounded bg-peach/15 px-1 text-[10px] leading-4 font-semibold text-peach hover:bg-peach/25">
                      <HeartHandshake className="size-3 shrink-0" /><span className="truncate">{T.donor_lent(l.to_name)}</span>
                    </button>
                  </Tip>
                ))}
                {hop.watcher_hold && (
                  <Tip text={T.hold_tip(hop.watcher_hold)}>
                    <span data-testid="hop-hold" data-hold={hop.watcher_hold} className="shrink-0 rounded bg-dead/15 px-1 text-[10px] leading-4 font-semibold text-dead">{T.hold_badge}</span>
                  </Tip>
                )}
                <span className="ml-auto flex shrink-0 items-center gap-0.5"><HopFlags hop={hop} size={12} /><NextSetNodeButton chain={chain} hop={hop} size="size-3" /></span>
              </div>
            </div>
          </PopoverTrigger>
        </ContextMenuTrigger>
        <PopoverContent side="bottom" className="max-h-[min(640px,var(--radix-popover-content-available-height))] w-[340px] overflow-y-auto" onOpenAutoFocus={(e) => e.preventDefault()}>
          <HopPanel chain={chain} hop={hop} onDone={() => setOpen(false)} />
        </PopoverContent>
      </Popover>
      <HopContextMenu chain={chain} hop={hop} />
    </ContextMenu>
  );
});

const EndNode = memo(function EndNode({ data }: NodeProps<Node<EndData>>) {
  const { kind, chain } = data;
  const pc = kind === "pc";
  const up = chain.state === "up";
  return (
    <div
      style={{ width: END_W, height: END_H }}
      className={cn("flex flex-col items-center justify-center gap-0.5 rounded-xl border border-dashed bg-background/60 text-center", !pc && up && "border-ok/50")}
    >
      {handles}
      {pc ? <Monitor className="size-5 text-muted-foreground" /> : <Globe className={cn("size-5", up ? "text-ok" : "text-muted-foreground")} />}
      <div className="text-[12px] font-semibold">{pc ? "ПК" : "Интернет"}</div>
      <div className="max-w-full truncate px-1 font-mono text-[10px] text-muted-foreground">
        {pc ? (chain.local_socks ? `:${chain.local_socks}` : ":-") : (chain.exit_ip ?? "—")}
      </div>
    </div>
  );
});

/** "Главный узел" before hop 1 (Chain.via_main): the hop 1 node dials its server through the system TUN. */
const MainNode = memo(function MainNode({ data }: NodeProps<Node<MainData>>) {
  const { via, par } = data;
  const select = useUi((s) => s.select);
  const status: HopStatus = par && par.alive !== null ? (par.alive ? "ok" : "dead") : viaStatus(via);
  const down = status === "dead";
  const tip = par ? T.par_main_tip(par.end) : `${T.via_tip(via.port, via.entry.name)}${via.through ? ` (${T.via_through(via.through)})` : ""}`;
  return (
    <Tip text={`${down ? `⚠ ${T.via_down}. ` : ""}${tip}. ${T.via_open}`}>
      <div
        role="button"
        tabIndex={0}
        data-testid="via-main"
        data-state={via.state ?? "unknown"}
        data-chain={via.chain}
        data-parallel={par ? "1" : undefined}
        data-alive={par ? (down ? "0" : "1") : undefined}
        onClick={() => select(via.chain)}
        onKeyDown={(e) => { if (e.key === "Enter") select(via.chain); }}
        style={{ width: HOP_W, height: HOP_H }}
        className={cn(
          "nodrag nopan relative flex cursor-pointer flex-col overflow-hidden rounded-lg border border-dashed border-primary/50 bg-primary/5 px-3 pt-2 pb-1.5 text-left shadow-sm transition-[border-color,box-shadow] outline-none hover:border-primary hover:shadow-md focus-visible:ring-2 focus-visible:ring-ring/40",
          "before:absolute before:inset-y-0 before:left-0 before:w-[3px] before:transition-colors",
          STATUS_RING[status],
          down && "border-dead/70 bg-dead/5",
        )}
      >
        {handles}
        {via.state === "up" && <Glow status={status} />}
        <div className="flex items-center gap-1.5">
          <span className="flex shrink-0 items-center gap-0.5 rounded bg-primary/15 px-1.5 py-px text-[10px] leading-4 font-bold text-primary">
            <ShieldCheck className="size-3" />{T.via_badge}
          </span>
          <span className="truncate text-[12.5px] font-semibold">{via.name || T.via_title}</span>
          <PingBadge status={status} ms={(par ? par.ms : null) ?? via.ping_ms ?? null} className="ml-auto min-w-[46px]" />
        </div>
        <div data-testid="via-main-current" className="mt-1 truncate text-[11.5px] leading-[16px] text-muted-foreground" title={via.current?.name}>
          {via.current ? T.via_now(via.current.name) : "—"}
        </div>
        <div className="mt-auto flex min-w-0 items-center gap-1.5 text-[11px] text-muted-foreground">
          {down ? (
            <span data-testid="via-main-down" title={via.error ? `${T.via_down}: ${via.error}` : T.via_down} className="flex min-w-0 items-center gap-1 truncate font-medium text-dead">
              <TriangleAlert className="size-3 shrink-0" /><span className="truncate">{T.via_down_short}</span>
            </span>
          ) : (
            <>
              <CountryChip cc={via.exit_country} />
              <span className="font-mono">:{via.port}</span>
              {via.tun === "starting" && <span className="truncate text-slow">{T.via_starting}</span>}
            </>
          )}
        </div>
      </div>
    </Tip>
  );
});

const PlusNode = memo(function PlusNode({ data }: NodeProps<Node<PlusData>>) {
  const openPicker = useUi((s) => s.openPicker);
  const left = data.side === "left";
  const why = (left ? data.chain.can_add_left : data.chain.can_add_right) ?? (data.chain.hops.length >= 8 ? "В цепочке не больше 8 звеньев" : null);
  return (
    <Tip text={why ?? (left ? T.add_left : T.add_right)}>
      <button
        data-testid={left ? "btn-add-left" : "btn-add-right"}
        disabled={!!why}
        onClick={() => openPicker({ mode: "insert", cid: data.chain.id, index: left ? 0 : data.chain.hops.length })}
        style={{ width: PLUS, height: PLUS }}
        className="nodrag nopan flex cursor-pointer items-center justify-center rounded-full border border-dashed bg-card text-muted-foreground transition-colors hover:border-primary hover:text-primary disabled:opacity-40"
      >
        {handles}
        <Plus className="size-4" />
      </button>
    </Tip>
  );
});

/** Inline "+" button centered between adjacent hops i and i + 1 (inserts an intermediate hop at index i + 1). */
const BetweenPlusNode = memo(function BetweenPlusNode({ data }: NodeProps<Node<BetweenPlusData>>) {
  const openPicker = useUi((s) => s.openPicker);
  return (
    <Tip text={T.insert_between_tip}>
      <button
        type="button"
        data-testid="btn-insert-between"
        data-index={data.index}
        aria-label={T.insert_between_tip}
        onClick={(e) => { e.stopPropagation(); openPicker({ mode: "insert", cid: data.chain.id, index: data.index }); }}
        onPointerDown={(e) => e.stopPropagation()}
        style={{ width: BETWEEN_PLUS, height: BETWEEN_PLUS }}
        className="nodrag nopan flex cursor-pointer items-center justify-center rounded-full border border-dashed border-muted-foreground/50 bg-card text-muted-foreground shadow-xs transition-colors hover:border-primary hover:bg-primary/10 hover:text-primary"
      >
        {handles}
        <Plus className="size-3.5" />
      </button>
    </Tip>
  );
});

/** "Резервный узел" in parallel with a hop: its own card under the hop (its own health, × removes it). */
const RsvNode = memo(function RsvNode(props: NodeProps<Node<RsvData>>) {
  if (isRsvSid(props.data.node.sid)) return <RsvChainNode data={props.data} />;
  return <RsvNodeCard data={props.data} />;
});

/** "‖ Резервный узел" ("@reserve") at a level: the reserve service chain - its state (активен / ожидание), a click opens
 * that chain; × takes it off the level. */
function RsvChainNode({ data }: { data: RsvData }) {
  const { chain, hop, node } = data;
  const act = useAct();
  const select = useUi((s) => s.select);
  const slot = node.slot === 1 || node.slot === 2 ? node.slot : sidSlot(node.sid) || 1;
  const tx = rcText(slot);
  const rc = useReserveChain(slot);
  const inactive = node.active === false || !rc.on;
  const status = inactive ? "unknown" : hs(node.status);
  const st = node.in_use ? T.rc_state_active : status === "dead" ? T.rc_state_dead : T.rc_state_standby;
  const cid = node.chain ?? rc.cid;
  const port = rc.chain?.local_socks ?? node.port;
  const subs = Math.max(0, (rc.chain?.units?.length ?? 0) - 1);
  const modeLbl = rc.chain?.topology_mode_label || "";
  const sub = rc.chain && !rc.chain.hops.length ? T.rc_no_hops : rc.chain || port ? `${port ? `:${port}` : ""}${subs ? ` · +${subs}` : ""}` : tx.none;
  const go = () => select(cid ?? slotAlias(slot));
  return (
    <Tip text={inactive ? T.rsv_inactive(hop.parallel_problem ?? tx.off) : tx.cardTip(st)}>
      <div
        role="button"
        tabIndex={0}
        data-testid="rsv-node"
        data-reserve-chain={slot}
        data-hop={hop.index}
        data-sid={node.sid}
        data-status={status}
        data-active={inactive ? "0" : "1"}
        data-in-use={node.in_use === true ? "1" : node.in_use === false ? "0" : undefined}
        data-pool={node.pool ? "1" : undefined}
        onClick={(e) => { e.stopPropagation(); go(); }}
        onKeyDown={(e) => e.key === "Enter" && go()}
        style={{ width: HOP_W, height: RSV_H }}
        className={cn(
          "nodrag nopan relative flex cursor-pointer flex-col overflow-hidden rounded-lg border border-dashed border-primary/50 bg-primary/5 px-3 text-left shadow-sm hover:bg-primary/10",
          modeLbl ? "pt-1 pb-1" : "pt-1.5 pb-1",
          "before:absolute before:inset-y-0 before:left-0 before:w-[3px]",
          STATUS_RING[status],
          inactive && "opacity-55",
        )}
      >
        {handles}
        {!inactive && node.in_use === true && <Glow status={status} />}
        <div className="flex items-center gap-1.5">
          <span className="shrink-0 rounded bg-primary/15 px-1.5 py-px text-[10px] leading-4 font-bold text-primary">{node.pool ? T.rsv_pool_badge : tx.card}</span>
          {!inactive && (
            <span data-testid="rsv-in-use" data-on={node.in_use ? "1" : "0"}
              className={cn("shrink-0 rounded px-1 py-px text-[10px] leading-4 font-semibold",
                node.in_use ? "bg-slow/20 text-slow" : status === "dead" ? "bg-dead/15 text-dead" : "bg-muted text-muted-foreground")}>
              {st}
            </span>
          )}
          <span className="ml-auto flex shrink-0 items-center gap-0.5">
            <PingBadge status={status} ms={inactive ? null : node.ping_ms} className="min-w-[46px]" />
            {!node.pool && <Tip text={T.rsv_remove}>
              <button
                data-testid="rsv-remove"
                aria-label={T.rsv_remove}
                onClick={(e) => { e.stopPropagation(); void act(() => api.removeParallel(scoped(chain, hop.index), hop.index, node.sid), T.rsv_removed(tx.name)); }}
                onPointerDown={(e) => e.stopPropagation()}
                className="flex size-5 cursor-pointer items-center justify-center rounded text-muted-foreground hover:bg-dead/15 hover:text-dead"
              >
                <X className="size-3.5" />
              </button>
            </Tip>}
          </span>
        </div>
        <div className="mt-0.5 flex min-w-0 items-center gap-1.5">
          <ShieldCheck className="size-3.5 shrink-0 text-primary" />
          <span className="truncate text-[12px] leading-[16px] font-semibold" title={rc.chain?.name ?? node.label}>{rc.chain?.name ?? node.label}</span>
          <Tip text={rc.chain ? T.rc_card_sub(rc.chain.local_socks, rc.chain.hops.length, subs) : sub}><span data-testid="rsv-goto" className="ml-auto max-w-[45%] shrink-0 truncate font-mono text-[10.5px] text-muted-foreground">{sub}</span></Tip>
        </div>
        {modeLbl && (
          <div className="flex min-w-0 items-center">
            <span
              data-testid="rsv-mode-badge"
              title={modeLbl}
              className="max-w-full truncate rounded bg-primary/10 px-1 text-[10px] leading-[14px] font-medium text-primary"
            >
              {modeLbl}
            </span>
          </div>
        )}
      </div>
    </Tip>
  );
}

const RsvNodeCard = memo(function RsvNodeCard({ data }: { data: RsvData }) {
  const { chain, hop, node } = data;
  const act = useAct();
  const role = roleOf(hop.index, chain.hops.length);
  const inactive = node.active === false;
  const status = hs(node.status);
  const setsLabel = node.sets?.length
    ? (node.set_names?.length ? node.set_names.join(" + ") : `набор · ${node.sets.length}`)
    : "";
  const tip = inactive ? T.rsv_inactive(hop.parallel_problem ?? "")
    : `${node.pool ? T.rsv_pool_tip(node.label) : T.rsv_tip(node.label, role)}${setsLabel ? `. ${T.rsv_sets_tip(setsLabel)}` : ""}${status === "dead" ? `. ⚠ ${T.rsv_dead}` : ""}`;
  return (
    <Tip text={tip}>
      <div
        data-testid="rsv-node"
        data-hop={hop.index}
        data-sid={node.sid}
        data-status={status}
        data-active={inactive ? "0" : "1"}
        data-in-use={node.in_use === true ? "1" : node.in_use === false ? "0" : undefined}
        data-pool={node.pool ? "1" : undefined}
        style={{ width: HOP_W, height: RSV_H }}
        className={cn(
          "nodrag nopan relative flex flex-col overflow-hidden rounded-lg border border-dashed bg-card/90 px-3 text-left shadow-sm",
          setsLabel ? "pt-1 pb-1" : "pt-1.5 pb-1",
          "before:absolute before:inset-y-0 before:left-0 before:w-[3px]",
          STATUS_RING[status],
          inactive && "opacity-55",
          status === "dead" && !inactive && "border-dead/60",
        )}
      >
        {handles}
        {!inactive && node.in_use === true && <Glow status={status} />}
        <div className="flex items-center gap-1.5">
          <span className="shrink-0 rounded bg-primary/15 px-1.5 py-px text-[10px] leading-4 font-bold text-primary">{node.pool ? T.rsv_pool_badge : T.rsv_badge}</span>
          {!inactive && node.in_use != null && (
            <Tip text={node.in_use ? T.rsv_in_use_tip : T.rsv_standby_tip}>
              <span data-testid="rsv-in-use" data-on={node.in_use ? "1" : "0"}
                className={cn("shrink-0 rounded px-1 py-px text-[10px] leading-4 font-semibold",
                  node.in_use ? "bg-slow/20 text-slow" : "bg-muted text-muted-foreground")}>
                {node.in_use ? T.rsv_in_use : T.rsv_standby}
              </span>
            </Tip>
          )}
          <span className="truncate text-[11px] font-medium text-purple">{protoTitle(node.type ?? "")}</span>
          <span className="ml-auto flex shrink-0 items-center gap-0.5">
            <PingBadge status={inactive ? "unknown" : status} ms={inactive ? null : node.ping_ms} className="min-w-[46px]" />
            {!node.pool && <Tip text={T.rsv_remove}>
              <button
                data-testid="rsv-remove"
                aria-label={T.rsv_remove}
                onClick={(e) => { e.stopPropagation(); void act(() => api.removeParallel(scoped(chain, hop.index), hop.index, node.sid), T.rsv_removed(node.label)); }}
                onPointerDown={(e) => e.stopPropagation()}
                className="flex size-5 cursor-pointer items-center justify-center rounded text-muted-foreground hover:bg-dead/15 hover:text-dead"
              >
                <X className="size-3.5" />
              </button>
            </Tip>}
          </span>
        </div>
        <div className="mt-0.5 flex min-w-0 items-center gap-1.5">
          <CountryChip cc={node.country} />
          <span className="truncate text-[12px] leading-[16px] font-semibold" title={node.label}>{node.label}</span>
          {node.watcher_hold && (
            <Tip text={T.hold_tip(node.watcher_hold)}>
              <span data-testid="rsv-hold" data-hold={node.watcher_hold} className="ml-auto shrink-0 rounded bg-dead/15 px-1 text-[10px] leading-4 font-semibold text-dead">{T.hold_badge}</span>
            </Tip>
          )}
        </div>
        {setsLabel && (
          <div className="flex min-w-0 items-center">
            <span data-testid="rsv-sets" className="truncate text-[10px] leading-[14px] text-slow" title={setsLabel}>⭐ {setsLabel}</span>
          </div>
        )}
      </div>
    </Tip>
  );
});

/** "донор: <прокси> из <цепочки>" - the last card of a dead level of the main node / a reserve chain (Hop.donor): a live
 * proxy of another chain borrowed out of turn (not stored); a click opens the donor chain. */
const DonorNode = memo(function DonorNode({ data }: NodeProps<Node<DonorData>>) {
  const { chain, hop, donor } = data;
  const select = useUi((s) => s.select);
  const role = roleOf(hop.index, chain.hops.length);
  const status = hs(donor.status);
  const go = () => select(donor.from_chain);
  return (
    <Tip text={T.donor_tip(donor.label, donor.from_name, role)}>
      <div
        role="button"
        tabIndex={0}
        data-testid="donor-node"
        data-hop={hop.index}
        data-unit={donor.unit ?? undefined}
        data-sid={donor.sid}
        data-from={donor.from_chain}
        data-mode={donor.mode}
        data-status={status}
        data-in-use={donor.in_use === true ? "1" : donor.in_use === false ? "0" : undefined}
        onClick={(e) => { e.stopPropagation(); go(); }}
        onKeyDown={(e) => e.key === "Enter" && go()}
        style={{ width: HOP_W, height: RSV_H }}
        className={cn(
          "nodrag nopan relative flex cursor-pointer flex-col overflow-hidden rounded-lg border border-dashed border-peach/60 bg-peach/5 px-3 pt-1.5 pb-1 text-left shadow-sm hover:bg-peach/10",
          "before:absolute before:inset-y-0 before:left-0 before:w-[3px]",
          STATUS_RING[status],
        )}
      >
        {handles}
        {donor.in_use === true && <Glow status={status} />}
        <div className="flex items-center gap-1.5">
          <span className="flex shrink-0 items-center gap-0.5 rounded bg-peach/20 px-1.5 py-px text-[10px] leading-4 font-bold text-peach"><HeartHandshake className="size-3" />донор</span>
          <span data-testid="donor-in-use" className={cn("shrink-0 rounded px-1 py-px text-[10px] leading-4 font-semibold",
            status === "dead" ? "bg-dead/15 text-dead" : donor.in_use ? "bg-slow/20 text-slow" : "bg-muted text-muted-foreground")}>
            {status === "dead" ? T.donor_dead : donor.in_use ? T.donor_in_use : T.donor_standby}
          </span>
          {donor.mode === "via" && <span className="truncate text-[10px] text-muted-foreground">{T.donor_via}</span>}
          <PingBadge status={status} ms={donor.ping_ms} className="ml-auto min-w-[46px]" />
        </div>
        <div className="mt-0.5 flex min-w-0 items-center gap-1.5">
          <CountryChip cc={donor.country} />
          <span className="truncate text-[12px] leading-[16px] font-semibold" title={T.donor_badge(donor.label, donor.from_name)}>{T.donor_badge(donor.label, donor.from_name)}</span>
        </div>
      </div>
    </Tip>
  );
});

/** "＋ параллельно" under the stack of a hop: a reserve node of that level (disabled with the reason). */
const RsvPlusNode = memo(function RsvPlusNode({ data }: NodeProps<Node<RsvPlusData>>) {
  const { chain, hop, pick } = data;
  const openPicker = useUi((s) => s.openPicker);
  const why = hop.parallel_problem ?? null;
  const lit = !!pick && !why;
  const role = roleOf(hop.index, chain.hops.length);
  // hop 1 of a chain with failover units: every unit has its own reserve list (18.11.2026)
  const subN = chain.unit ? (chain.units ?? []).filter((u) => !u.main).findIndex((u) => u.id === chain.unit) + 1 : 0;
  const tip = hop.index !== 0 ? T.rsv_add_tip(role)
    : chain.unit && subN > 0 ? T.rsv_sub_unit_tip(subN)
    : (chain.units?.length ?? 0) > 1 ? T.rsv_main_unit_tip(role) : T.rsv_add_tip(role);
  return (
    <Tip text={why ?? tip}>
      <span className="inline-flex">
        <button
          data-testid="btn-add-par"
          data-hop={hop.index}
          data-why={why ?? undefined}
          data-pick={lit ? "1" : undefined}
          aria-label={T.rsv_add}
          disabled={!!why}
          onClick={() => openPicker({ mode: "parallel", cid: scoped(chain, hop.index), index: hop.index })}
          style={{ width: RSV_PLUS, height: RSV_PLUS }}
          className={cn(
            "nodrag nopan flex cursor-pointer items-center justify-center rounded-full border border-dashed bg-card text-muted-foreground transition-colors hover:border-primary hover:text-primary disabled:pointer-events-none disabled:opacity-40",
            lit && "animate-pulse border-solid border-primary bg-primary/15 text-primary ring-2 ring-primary/40",
          )}
        >
          <Plus className="size-3.5" />
        </button>
      </span>
    </Tip>
  );
});

/** The bridge of the On-Bridge chain of the exit node (Chain.par_route.bridge) in place of the chain's own hop 1. */
const RouteNode = memo(function RouteNode({ data }: NodeProps<Node<RouteData>>) {
  const { hop, bridge, rid, rname } = data;
  const select = useUi((s) => s.select);
  const status = hs(bridge.status);
  const rsv = bridge.parallel ?? [];
  const open = () => select(rid);
  return (
    <Tip text={`${T.route_bridge_tip(bridge.label, rname)}. ${T.route_bridge_open(rname)}`}>
      <div
        role="button"
        tabIndex={0}
        data-testid="route-bridge"
        data-route={rid}
        data-sid={bridge.sid}
        data-own={hop.ref}
        data-status={status}
        onClick={open}
        onKeyDown={(e) => { if (e.key === "Enter") open(); }}
        style={{ width: HOP_W, height: HOP_H }}
        className={cn(
          "nodrag nopan relative flex cursor-pointer flex-col overflow-hidden rounded-lg border border-dashed border-purple/60 bg-purple/5 px-3 pt-2 pb-1.5 text-left shadow-sm transition-[border-color,box-shadow] outline-none hover:border-purple hover:shadow-md focus-visible:ring-2 focus-visible:ring-ring/40",
          "before:absolute before:inset-y-0 before:left-0 before:w-[3px] before:transition-colors",
          STATUS_RING[status],
          status === "dead" && "border-dead/60",
        )}
      >
        {handles}
        {data.chain.state === "up" && <Glow status={status} />}
        <div className="flex items-center gap-1.5">
          <span data-testid="route-bridge-badge" className="shrink-0 rounded bg-purple/20 px-1.5 py-px text-[10px] leading-4 font-bold text-purple">🌉 {T.route_bridge_badge}</span>
          <PingBadge status={bridge.status} ms={bridge.ping_ms} className="ml-auto min-w-[46px]" />
        </div>
        <div className="mt-1 flex min-w-0 items-center gap-1.5">
          <CountryChip cc={bridge.country} />
          <span data-testid="route-bridge-label" className="truncate text-[12.5px] leading-[16px] font-semibold" title={bridge.label}>{bridge.label}</span>
          {rsv.length > 0 && (
            <Tip text={T.route_bridge_rsv_tip(rsv.join(", "))}>
              <span data-testid="route-bridge-rsv" className="ml-auto shrink-0 rounded bg-primary/15 px-1 text-[10px] font-semibold text-primary">{T.route_bridge_rsv(rsv.length)}</span>
            </Tip>
          )}
        </div>
        <button
          type="button"
          data-testid="route-bridge-open"
          onClick={(e) => { e.stopPropagation(); open(); }}
          onPointerDown={(e) => e.stopPropagation()}
          className="mt-0.5 flex min-w-0 cursor-pointer items-center gap-0.5 truncate rounded text-[11px] text-primary hover:underline"
        >
          <ArrowUpRight className="size-3 shrink-0" /><span className="truncate">{rname}{bridge.unit_id && (bridge.units ?? 0) > 1 ? ` · ${T.route_bridge_unit(bridge.unit_id, bridge.units ?? 0)}` : ""}</span>
        </button>
        <div data-testid="route-own-idle" className="mt-auto truncate text-[10.5px] text-muted-foreground" title={T.route_own_idle(hop.label)}>{T.route_own_idle(hop.label)}</div>
      </div>
    </Tip>
  );
});

/** Chain.par_route.bridge when the chain's own hop 1 carries none of its traffic (null - draw hop 1 as usual). */
const routeOf = (chain: Chain): RouteData | null =>
  chain.par_route?.bridge && chain.hops.length >= 2 && !chain.unit
    ? { chain, hop: chain.hops[0], bridge: chain.par_route.bridge, rid: chain.par_route.id, rname: chain.par_route.name }
    : null;

/** "∥ параллельно" between the main node and the bridge of the stacked column. */
const BadgeNode = memo(function BadgeNode() {
  return (
    <Tip text={T.par_tip}>
      <div data-testid="par-badge" style={{ width: BADGE_W, height: BADGE_H }}
        className="nodrag nopan flex items-center justify-center rounded-full border border-primary/40 bg-card text-[10.5px] leading-none font-semibold text-primary shadow-sm">
        {T.par_badge}
      </div>
    </Tip>
  );
});

const nodeTypes = { hop: HopNode, end: EndNode, plus: PlusNode, between: BetweenPlusNode, main: MainNode, badge: BadgeNode, rsv: RsvNode, rsvplus: RsvPlusNode, route: RouteNode, donor: DonorNode };

/** the stored reserves of a level (a donor row the backend may put in the list is drawn by Hop.donor, last) */
const ladderOf = (hop: Hop) => (hop.parallel ?? []).filter((p) => !p.donor);
/** the donor of a level: Hop.donor, else a row {donor: true} of Hop.parallel */
function donorOf(chain: Chain, hop: Hop): DonorRow | null {
  if (hop.donor) return hop.donor;
  const p = (hop.parallel ?? []).find((x) => x.donor);
  if (!p) return null;
  const d = (chain.donors ?? []).find((x) => x.hop === hop.index && x.sid === p.sid);
  return d ?? { key: String(hop.index), hop: hop.index, unit: null, sid: p.sid, label: p.label, type: p.type, country: p.country, flag: p.flag,
    from_chain: "", from_name: "", from_hop: 0, mode: "member", status: p.status === "dead" ? "dead" : p.status === "ok" || p.status === "slow" ? "ok" : "unknown",
    ping_ms: p.ping_ms, in_use: p.in_use ?? null };
}

/** The parallel reserve nodes of a hop (Hop.parallel) stacked under its card at (x, y of the card) + the "＋" under
 * them; the ids of the level's cards (the hop first) - every edge into / out of the level goes to each of them. */
function stack(nodes: Node[], chain: Chain, hop: Hop, x: number, y: number, rsv: RsvOpts): string[] {
  const ids = [`h${hop.index}`];
  let yy = y + HOP_H + RSV_GAP;
  for (const p of ladderOf(hop)) {
    const id = `r${hop.index}-${p.sid}`;
    nodes.push({ id, type: "rsv", data: { chain, hop, node: p }, position: { x, y: yy }, draggable: false, selectable: false } as Node);
    ids.push(id);
    yy += RSV_H + RSV_GAP;
  }
  // "Донор прокси вне очереди": the last of the ladder - after the hop and every reserve
  const donor = donorOf(chain, hop);
  if (donor) {
    const id = `d${hop.index}`;
    nodes.push({ id, type: "donor", data: { chain, hop, donor }, position: { x, y: yy }, draggable: false, selectable: false } as Node);
    ids.push(id);
    yy += RSV_H + RSV_GAP;
  }
  // "Резервный узел" off (settings "parallel_nodes"): no "＋" - the stored cards stay, inactive
  if (rsv.on) nodes.push({ id: `rp${hop.index}`, type: "rsvplus", data: { chain, hop, pick: rsv.pick }, position: { x: x + (HOP_W - RSV_PLUS) / 2, y: yy - RSV_GAP / 2 },
    draggable: false, selectable: false } as Node);
  return ids;
}

/** The status of the edge into a card of a level: the hop's own status, a reserve node - its own (an inactive one - unknown). */
function cardStatus(nodes: Node[], id: string): HopStatus | null {
  const n = nodes.find((x) => x.id === id);
  if (!n) return null;
  if (n.type === "rsv") {
    const d = n.data as RsvData;
    return d.node.active === false ? "unknown" : hs(d.node.status);
  }
  if (n.type === "donor") return hs((n.data as DonorData).donor.status);
  if (n.type === "hop") return hs((n.data as HopData).hop.status);
  if (n.type === "route") return hs((n.data as RouteData).bridge.status);
  return null;
}

/** The card carries the traffic of its level now: a reserve / donor - "in use"; the hop - unless a reserve or the
 * donor of its level is in use; the other cards (ПК, ＋, main node, route bridge) - always. */
function carries(nodes: Node[], id: string): boolean {
  const n = nodes.find((x) => x.id === id);
  if (!n) return true;
  if (n.type === "rsv") { const d = n.data as RsvData; return d.node.in_use === true && d.node.active !== false; }
  if (n.type === "donor") return (n.data as DonorData).donor.in_use === true;
  if (n.type === "hop") {
    const { chain, hop } = n.data as HopData;
    return !(ladderOf(hop).some((p) => p.in_use === true && p.active !== false) || donorOf(chain, hop)?.in_use === true);
  }
  return true;
}

/** What the edge a -> b draws (FlowEdge): live traffic, an alive standby path, dead, or plain. */
function flowRole(up: boolean, st: HopStatus, nodes: Node[], a: string, b: string, blocked = false): FlowRole {
  if (!up) return "idle";
  if (st === "dead") return "dead";
  if (st !== "ok" && st !== "slow") return "idle";
  if (blocked) return "idle";
  return carries(nodes, a) && carries(nodes, b) ? "live" : "standby";
}

/** the style of an edge by its role: standby - thin, faint, dashed; dead - red dashed, dimmer */
function flowStyle(role: FlowRole, color: string, up: boolean, w: number): CSSProperties {
  if (role === "standby") return { stroke: color, strokeWidth: w - 0.5, opacity: 0.42, strokeDasharray: "3 5" };
  if (role === "dead") return { stroke: color, strokeWidth: w, opacity: 0.7, strokeDasharray: "6 4" };
  return { stroke: color, strokeWidth: w, opacity: up ? 0.95 : 0.55 };
}

/** The deepest stack of the chain: the graph grows down by it. */
export const stackDepth = (chain: Chain) => Math.max(0, ...chain.hops.map((h) => (h.index === 0 && routeOf(chain) ? 0 : ladderOf(h).length + (donorOf(chain, h) ? 1 : 0))));

/** "Параллельный Главный узел" (Chain.parallel_main): ПК -> {main node, hop 1} stacked in one column -> next hop (or
 * Интернет for 1-hop chains); both paths active at once - each edge live (animated) while alive, red dashed while dead. */
function buildParallel(chain: Chain, via: ViaMain, rsv: RsvOpts): { nodes: Node[]; edges: Edge[] } {
  const nodes: Node[] = [];
  const mid = HOP_H / 2;
  const at = (n: Omit<Node, "position">, x: number, y: number) =>
    nodes.push({ ...n, position: { x, y }, draggable: false, selectable: false } as Node);
  const pp = chain.parallel_paths;
  const single = chain.hops.length === 1;
  const last = chain.hops[chain.hops.length - 1];
  const h0 = chain.hops[0];
  const parEnd = single ? "" : (hasExitNode(chain) ? last.label : chain.hops[1].label);
  const par: ParMain = { alive: pp?.main ? pp.main.alive : null, ms: pp?.main?.ms ?? null, end: parEnd };
  let x = 0;
  at({ id: "pc", type: "end", data: { kind: "pc", chain } }, x, mid - END_H / 2);
  x += END_W + GAP * 2;
  const colX = x;
  at({ id: "main", type: "main", data: { via, par } }, colX, mid - VGAP / 2 - HOP_H);
  const route = routeOf(chain);
  if (route) at({ id: "h0", type: "route", data: route }, colX, mid + VGAP / 2);
  else at({ id: "h0", type: "hop", data: { chain, hop: h0 } }, colX, mid + VGAP / 2);
  at({ id: "par", type: "badge", data: {} }, colX + (HOP_W - BADGE_W) / 2, mid - BADGE_H / 2);
  const canBetween = chain.hops.length >= 2 && chain.hops.length < 8 && !chain.unit;
  const level: Record<number, string[]> = { 0: route ? ["h0"] : stack(nodes, chain, h0, colX, mid + VGAP / 2, rsv) };
  if (canBetween) {
    nodes.push({
      id: "ins1",
      type: "between",
      data: { chain, index: 1, prevIndex: 0, nextIndex: 1 },
      position: { x: colX + HOP_W + (GAP * 2 - BETWEEN_PLUS) / 2, y: mid - BETWEEN_PLUS / 2 },
      draggable: false,
      selectable: false,
      zIndex: 10,
    } as Node);
  }
  x += HOP_W + GAP * 2;
  chain.hops.slice(1).forEach((hop) => {
    at({ id: `h${hop.index}`, type: "hop", data: { chain, hop } }, x, mid - HOP_H / 2);
    level[hop.index] = stack(nodes, chain, hop, x, mid - HOP_H / 2, rsv);
    if (canBetween && hop.index < chain.hops.length - 1) {
      nodes.push({
        id: `ins${hop.index + 1}`,
        type: "between",
        data: { chain, index: hop.index + 1, prevIndex: hop.index, nextIndex: hop.index + 1 },
        position: { x: x + HOP_W + BETWEEN_GAP, y: mid - BETWEEN_PLUS / 2 },
        draggable: false,
        selectable: false,
        zIndex: 10,
      } as Node);
      x += HOP_W + BETWEEN_GAP * 2 + BETWEEN_PLUS;
    } else {
      x += HOP_W + GAP;
    }
  });
  at({ id: "addR", type: "plus", data: { side: "right", chain } }, x, mid - PLUS / 2);
  x += PLUS + GAP;
  at({ id: "net", type: "end", data: { kind: "net", chain } }, x, mid - END_H / 2);

  const up = chain.state === "up";
  const mainSt: HopStatus = par.alive === null ? viaStatus(via) : par.alive ? "ok" : "dead";
  const h0St = route ? hs(route.bridge.status) : hs(h0.status);
  const bridgeSt: HopStatus = pp?.bridge ? (pp.bridge.alive ? (h0St === "slow" ? "slow" : "ok") : "dead") : h0St;
  const edges: Edge[] = [];
  const edge = (id: string, source: string, target: string, st: HopStatus, path?: "main" | "bridge") => {
    const color = up ? EDGE_COLOR[st] : "var(--unknown)";
    const dead = st === "dead";
    const live = up && (st === "ok" || st === "slow");
    const role = flowRole(up, st, nodes, source, target);
    edges.push({
      id, source, target, type: "flow", data: { st, role },
      animated: role === "live",
      className: path ? `par-edge par-${path} ${dead ? "par-dead" : live ? "par-live" : "par-idle"}` : undefined,
      style: flowStyle(role, color, up, 1.8),
      markerEnd: target === "addR" ? undefined : { type: MarkerType.ArrowClosed, color, width: 16, height: 16 },
    });
  };
  edge("p-pc-main", "pc", "main", mainSt, "main");
  edge("p-pc-bridge", "pc", "h0", bridgeSt, "bridge");
  if (single) {
    edge("p-main-end", "main", "addR", mainSt, "main");
    edge("p-bridge-next", "h0", "addR", bridgeSt, "bridge");
    for (const id of level[0].slice(1)) {
      const st = cardStatus(nodes, id) ?? "unknown";
      edge(`r-pc-${id}`, "pc", id, st);
      edge(`r-${id}-addR`, id, "addR", st);
    }
    const exitSt: HopStatus = mainSt === "dead" && bridgeSt === "dead" ? "dead"
      : (mainSt === "ok" || bridgeSt === "ok") ? "ok"
      : (mainSt === "slow" || bridgeSt === "slow") ? "slow"
      : hs(last.status);
    edge("e-net", "addR", "net", exitSt);
  } else {
    const mainTarget = hasExitNode(chain) ? `h${last.index}` : "h1";
    edge("p-main-end", "main", mainTarget, mainSt, "main");
    edge("p-bridge-next", "h0", "h1", bridgeSt, "bridge");
    // the reserve nodes of a level: an edge from every card of the level before, to every card of the level after
    for (const id of level[0].slice(1)) { edge(`r-pc-${id}`, "pc", id, cardStatus(nodes, id) ?? "unknown"); edge(`r-${id}-h1`, id, "h1", bridgeSt); }
    for (let i = 1; i < chain.hops.length - 1; i++) {
      for (const a of level[i]) for (const b of level[i + 1]) {
        if (a === `h${i}` && b === `h${i + 1}`) edge(`e-h${i}`, a, b, hs(chain.hops[i + 1].status));
        else edge(`r-${a}-${b}`, a, b, cardStatus(nodes, b) ?? "unknown");
      }
    }
    for (const id of level[1]?.slice(1) ?? []) {
      edge(`r-h0-${id}`, "h0", id, cardStatus(nodes, id) ?? "unknown");
      if (!hasExitNode(chain)) edge(`r-main-${id}`, "main", id, cardStatus(nodes, id) ?? "unknown");
    }
    for (const id of level[last.index].slice(1)) edge(`r-${id}-addR`, id, "addR", cardStatus(nodes, id) ?? "unknown");
    const exitSt: HopStatus = mainSt === "dead" && bridgeSt === "dead" ? "dead" : hs(last.status);
    edge("e-addR", `h${last.index}`, "addR", exitSt);
    edge("e-net", "addR", "net", exitSt);
  }
  return { nodes, edges };
}

function build(chain: Chain, via: ViaMain | null, rsv: RsvOpts): { nodes: Node[]; edges: Edge[] } {
  const nodes: Node[] = [];
  const mid = HOP_H / 2;
  let x = 0;
  const push = (n: Omit<Node, "position">, w: number, h: number) => {
    nodes.push({ ...n, position: { x, y: mid - h / 2 }, draggable: false, selectable: false } as Node);
    x += w + GAP;
  };
  push({ id: "pc", type: "end", data: { kind: "pc", chain } }, END_W, END_H);
  push({ id: "addL", type: "plus", data: { side: "left", chain } }, PLUS, PLUS);
  if (via) push({ id: "main", type: "main", data: { via } }, HOP_W, HOP_H);
  const levels: string[][] = [];
  const extra: Node[] = [];                   // the reserve nodes / "＋" of every level (after the main row)
  const route = routeOf(chain);
  const canBetween = chain.hops.length >= 2 && chain.hops.length < 8 && !chain.unit;
  chain.hops.forEach((hop, idx) => {
    const gapAfter = canBetween && idx < chain.hops.length - 1 ? BETWEEN_GAP : GAP;
    if (hop.index === 0 && route) {
      levels.push(["h0"]);
      nodes.push({ id: "h0", type: "route", data: route, position: { x, y: mid - HOP_H / 2 }, draggable: false, selectable: false } as Node);
      x += HOP_W + gapAfter;
    } else {
      levels.push(stack(extra, chain, hop, x, 0, rsv));
      nodes.push({ id: `h${hop.index}`, type: "hop", data: { chain, hop }, position: { x, y: mid - HOP_H / 2 }, draggable: false, selectable: false } as Node);
      x += HOP_W + gapAfter;
    }
    if (canBetween && idx < chain.hops.length - 1) {
      nodes.push({
        id: `ins${idx + 1}`,
        type: "between",
        data: { chain, index: idx + 1, prevIndex: idx, nextIndex: idx + 1 },
        position: { x, y: mid - BETWEEN_PLUS / 2 },
        draggable: false,
        selectable: false,
      } as Node);
      x += BETWEEN_PLUS + BETWEEN_GAP;
    }
  });
  push({ id: "addR", type: "plus", data: { side: "right", chain } }, PLUS, PLUS);
  push({ id: "net", type: "end", data: { kind: "net", chain } }, END_W, END_H);
  const row = nodes.slice();
  nodes.push(...extra);

  const up = chain.state === "up";
  const edges: Edge[] = [];
  // the reserve nodes of a level: edges from the card(s) before the level and to the card(s) after it
  const before = (k: number) => (k === 0 ? [via ? "main" : "addL"] : levels[k - 1]);
  const seen = new Set<string>();
  /** an edge between two cards around a reserve node (each pair once: reserve -> reserve of the next level too) */
  const rEdge = (a: string, b: string, st: HopStatus, from: HopStatus | null) => {
    const id = `r-${a}-${b}`;
    if (seen.has(id)) return;
    seen.add(id);
    const color = up ? EDGE_COLOR[st] : "var(--unknown)";
    const role = flowRole(up, st, nodes, a, b, from === "dead");
    edges.push({ id, source: a, target: b, type: "flow", data: { st, role }, animated: role === "live",
      style: flowStyle(role, color, up, 1.6),
      markerEnd: b === "addR" ? undefined : { type: MarkerType.ArrowClosed, color, width: 14, height: 14 } });
  };
  levels.forEach((ids, k) => {
    for (const id of ids.slice(1)) {
      const st = cardStatus(nodes, id) ?? "unknown";
      for (const a of before(k)) rEdge(a, id, st, cardStatus(nodes, a));
      for (const b of k + 1 < levels.length ? levels[k + 1] : ["addR"]) rEdge(id, b, b === "addR" ? st : cardStatus(nodes, b) ?? "unknown", st);
    }
  });
  for (let i = 0; i < row.length - 1; i++) {
    const a = row[i], b = row[i + 1];
    const hopB = b.type === "hop" ? (b.data as HopData).hop : null;
    const hopA = a.type === "hop" ? (a.data as HopData).hop : null;
    const betA = a.type === "between" ? (a.data as BetweenPlusData) : null;
    const betB = b.type === "between" ? (b.data as BetweenPlusData) : null;
    const st: HopStatus = b.type === "main" ? viaStatus((b.data as MainData).via)
      : b.type === "route" ? hs((b.data as RouteData).bridge.status)
      : betB ? hs(chain.hops[betB.nextIndex]?.status)
      : hopB?.status ?? (b.id === "addL" ? (via ? viaStatus(via) : route ? hs(route.bridge.status) : chain.hops[0]?.status) : chain.hops.at(-1)?.status) ?? "unknown";
    const color = up ? EDGE_COLOR[st] : "var(--unknown)";
    const toPlus = b.type === "plus" || b.type === "between";
    const srcId = betA ? `h${betA.prevIndex}` : a.id;
    const dstId = betB ? `h${betB.nextIndex}` : b.id;
    const prevHop = betA ? chain.hops[betA.prevIndex] : hopA;
    const role = flowRole(up, st, nodes, srcId, dstId, !!(prevHop && prevHop.status === "dead"));
    edges.push({
      id: `e${i}`,
      source: a.id,
      target: b.id,
      type: "flow", data: { st, role },
      animated: role === "live",
      style: flowStyle(role, color, up, 1.8),
      markerEnd: toPlus ? undefined : { type: MarkerType.ArrowClosed, color, width: 16, height: 16 },
    });
  }
  return { nodes, edges };
}

/** Chain.via_main with the live state of the main node chain (SSE "status" events update the list, not via_main). */
function useVia(chain: Chain): ViaMain | null {
  const chains = useAppState().data?.chains;
  const v = chain.via_main;
  // 19.11.2026 (CPU): keyed by the 3 live values, not by the chain list - a "status" of any other chain must not
  // rebuild this scheme (new nodes/edges -> every node of react-flow re-rendered)
  const m = v ? chains?.find((c) => c.id === v.chain) : undefined;
  const found = !!m, mState = m?.state, mCountry = m?.exit_country, mPing = m?.ping_ms;
  return useMemo(() => {
    if (!v) return null;
    return found ? { ...v, state: mState ?? v.state, exit_country: mCountry ?? v.exit_country, ping_ms: mPing ?? v.ping_ms } : v;
  }, [v, found, mState, mCountry, mPing]);
}

/** "Параллельный Главный узел": works on any chain (1-hop, ordinary multi-hop, On-Bridge); for a socket-exit chain
 * riding another chain (par_route), that On-Bridge chain must have parallel_main on too.
 * Disabled when bridgeless On-Bridge already has "@main" as hop 0 (no duplicate Main Node next to itself). */
const isBridgelessMain = (chain: Chain) =>
  !!chain.bridgeless && (
    chain.hops[0]?.ref === "@main" || chain.hops[0]?.carrier === "@main"
    || chain.hops[0]?.ref === "@main2" || chain.hops[0]?.carrier === "@main2"
  );

const isParallel = (chain: Chain) =>
  !!chain.parallel_main && !isBridgelessMain(chain) && chain.hops.length >= 1 && (!chain.par_route || chain.par_route.parallel);

/** The main node for "Параллельный Главный узел": Chain.via_main when the backend gives it, else made from the main
 * node chain (GET /api/state "system_tun" + the chain list); null - no main node (the column is not drawn). */
function useParMain(chain: Chain, via: ViaMain | null): ViaMain | null {
  const data = useAppState().data;
  const on = isParallel(chain);
  return useMemo(() => {
    if (!on) return null;
    if (via) return via;
    const st = data?.system_tun;
    const targetId = st?.chains_chain ?? st?.chain;
    const m = data?.chains?.find((c) => (targetId ? c.id === targetId : c.system_tun));
    if (!m) return null;
    const last = chain.hops[chain.hops.length - 1];
    if (!last) return null;
    const h = m.hops[0];
    const isMain2 = m.main_slot === 2 || (!!st?.chain2 && m.id === st.chain2);
    const port = isMain2 ? (st?.port2 ?? m.local_socks ?? 1889) : (st?.port ?? m.local_socks ?? 0);
    const current = isMain2
      ? (st?.current2 ?? (h ? { sid: h.ref, name: h.label } : null))
      : (st?.current ?? (h ? { sid: h.ref, name: h.label } : null));
    return {
      chain: m.id, name: m.name, port, state: m.state, exit_ip: m.exit_ip, exit_country: m.exit_country,
      ping_ms: m.ping_ms ?? h?.ping_ms ?? null, error: m.error ?? null, tun: "running",
      current,
      entry: { sid: last.ref, name: last.label }, through: null,
    };
  }, [on, via, data, chain.hops]);
}

function Graph({ chain, height, boxRef }: { chain: Chain; height: number; boxRef: RefObject<HTMLDivElement | null> }) {
  const via0 = useVia(chain);
  const parVia = useParMain(chain, via0);
  const via = isParallel(chain) || isBridgelessMain(chain) ? null : via0;
  const rsvOn = useAppState().data?.parallel_nodes !== false;
  const pick = useUi((s) => s.rsvPick) === chain.id;
  const rf = useReactFlow();
  const { nodes, edges } = useMemo(() => {
    const rsv = { on: rsvOn, pick };
    const g = parVia ? buildParallel(chain, parVia, rsv) : build(chain, via, rsv);
    // 19.11.2026: a rebuilt node without `measured` makes react-flow drop its handle bounds and measure it again - every
    // edge vanished for a frame and was mounted anew (its traffic flow restarted on every status event); the cards
    // have fixed sizes, so the size measured before is carried over (react-flow's ResizeObserver still updates it)
    for (const n of g.nodes) {
      const m = rf.getInternalNode(n.id)?.measured;
      if (m?.width && m?.height) n.measured = { width: m.width, height: m.height };
    }
    return g;
  }, [chain, via, parVia, rsvOn, pick, rf]);
  const shape = `${chain.id}:${chain.unit ?? ""}:${height}:${chain.hops.length}:${chain.bridgeless ? 1 : 0}:${via ? 1 : 0}:${parVia ? 1 : 0}:${rsvOn ? 1 : 0}:${chain.par_route?.bridge ? 1 : 0}:${chain.hops.map((h) => `${(h.parallel ?? []).length}${donorOf(chain, h) ? "d" : ""}`).join(",")}`;
  useEffect(() => {
    let t2 = 0;
    const t1 = requestAnimationFrame(() => {
      t2 = requestAnimationFrame(() => void rf.fitView({ padding: 0.06, maxZoom: 1, duration: 200 }));
    });
    return () => {
      cancelAnimationFrame(t1);
      if (t2) cancelAnimationFrame(t2);
    };
  }, [shape, rf]);
  useEffect(() => {
    let t1 = 0, t2 = 0;
    const fit = () => {
      cancelAnimationFrame(t1);
      if (t2) cancelAnimationFrame(t2);
      t1 = requestAnimationFrame(() => {
        t2 = requestAnimationFrame(() => void rf.fitView({ padding: 0.06, maxZoom: 1 }));
      });
    };
    window.addEventListener("resize", fit);
    const el = boxRef.current;
    const ro = el && typeof ResizeObserver !== "undefined" ? new ResizeObserver(fit) : null;
    if (el && ro) ro.observe(el);
    return () => {
      window.removeEventListener("resize", fit);
      ro?.disconnect();
      cancelAnimationFrame(t1);
      if (t2) cancelAnimationFrame(t2);
    };
  }, [rf, boxRef]);
  return (
    <ReactFlow
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
      edgeTypes={edgeTypes}
      fitView
      fitViewOptions={{ padding: 0.06, maxZoom: 1 }}
      minZoom={0.35}
      maxZoom={1.4}
      nodesDraggable={false}
      nodesConnectable={false}
      elementsSelectable={false}
      zoomOnScroll={false}
      zoomOnDoubleClick={false}
      preventScrolling={false}
      panOnDrag
      proOptions={{ hideAttribution: true }}
    >
      <Background variant={BackgroundVariant.Dots} gap={18} size={1.2} color="var(--flow-dot)" />
    </ReactFlow>
  );
}

export function ChainGraph({ chain }: { chain: Chain }) {
  const par = isParallel(chain);
  const depth = stackDepth(chain);
  // the stacks of reserve nodes ("Резервный узел") and the "＋" under every hop make the scheme taller
  const height = (par ? 260 : 180) + 40 + depth * (RSV_H + RSV_GAP);
  const boxRef = useRef<HTMLDivElement>(null);
  return (
    <div ref={boxRef} data-testid="chain-graph" data-parallel={par ? "1" : "0"} data-rsv={depth} style={{ height }} className="relative w-full shrink-0 overflow-hidden rounded-xl border bg-[var(--flow-bg)]">
      {chain.topology_mode_label && (
        <div className="pointer-events-none absolute top-2 left-2.5 z-10 flex items-center gap-1.5">
          <span
            data-testid="chain-topology-mode"
            data-mode={chain.topology_mode ?? undefined}
            className="rounded-md border border-primary/25 bg-card/90 px-2 py-0.5 text-[11px] font-medium text-primary shadow-xs backdrop-blur-xs"
          >
            {chain.topology_mode_label}
          </span>
        </div>
      )}
      <ReactFlowProvider>
        <Graph chain={chain} height={height} boxRef={boxRef} />
      </ReactFlowProvider>
    </div>
  );
}
