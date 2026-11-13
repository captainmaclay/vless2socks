import { memo, useEffect, useMemo, useState } from "react";
import {
  Background, BackgroundVariant, Handle, MarkerType, Position, ReactFlow, ReactFlowProvider, useReactFlow,
  type Edge, type Node, type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { Globe, Link2, Loader2, Monitor, Plus } from "lucide-react";
import { ContextMenu, ContextMenuTrigger } from "@/components/ui/context-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { useUi } from "@/store";
import { protoTitle, roleOf, T } from "@/texts";
import type { Chain, Hop, HopStatus } from "@/types";
import { CountryChip, HopFlags, hs, nestedOf, PingBadge } from "./bits";
import { useGlobe } from "./globe";
import { HopContextMenu, HopPanel } from "./HopMenu";

const HOP_W = 212;
const HOP_H = 96;
const END_W = 104;
const END_H = 64;
const PLUS = 26;
const GAP = 26;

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

const handles = (
  <>
    <Handle type="target" position={Position.Left} isConnectable={false} />
    <Handle type="source" position={Position.Right} isConnectable={false} />
  </>
);

const HopNode = memo(function HopNode({ data }: NodeProps<Node<HopData>>) {
  const { chain, hop } = data;
  const [open, setOpen] = useState(false);
  const select = useUi((s) => s.select);
  const exit = hop.index === chain.hops.length - 1;
  const role = roleOf(hop.index, chain.hops.length);
  const globe = useGlobe(chain, hop.index, role);
  const nested = nestedOf(hop);
  const service = chain.service && hop.index === 0;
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
              style={{ width: HOP_W, height: HOP_H }}
              className={cn(
                "nodrag nopan group relative flex cursor-pointer flex-col overflow-hidden rounded-lg border bg-card px-3 pt-2 pb-1.5 text-left shadow-sm transition-[border-color,box-shadow] outline-none hover:border-primary/60 hover:shadow-md focus-visible:ring-2 focus-visible:ring-ring/40",
                "before:absolute before:inset-y-0 before:left-0 before:w-[3px] before:transition-colors",
                STATUS_RING[hs(hop.status)],
                open && "border-primary ring-2 ring-primary/25",
                hop.error && "border-dead/60",
              )}
            >
              {handles}
              <div className="flex items-center gap-1.5">
                <span className={cn("shrink-0 rounded px-1.5 py-px text-[10px] leading-4 font-bold", exit ? "bg-peach text-background" : "bg-primary text-primary-foreground")}>
                  {role}
                </span>
                <span className="truncate text-[11px] font-medium text-purple">{service ? "🌉 мост" : protoTitle(hop.type ?? "")}</span>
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
              <div className="mt-auto flex items-center gap-1.5 text-[11px] text-muted-foreground">
                <CountryChip cc={hop.country} />
                {hop.socket && hop.port ? <span className="font-mono">:{hop.port}</span> : null}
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
                <span className="ml-auto shrink-0"><HopFlags hop={hop} size={12} /></span>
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

const nodeTypes = { hop: HopNode, end: EndNode, plus: PlusNode };

function build(chain: Chain): { nodes: Node[]; edges: Edge[] } {
  const nodes: Node[] = [];
  const mid = HOP_H / 2;
  let x = 0;
  const push = (n: Omit<Node, "position">, w: number, h: number) => {
    nodes.push({ ...n, position: { x, y: mid - h / 2 }, draggable: false, selectable: false } as Node);
    x += w + GAP;
  };
  push({ id: "pc", type: "end", data: { kind: "pc", chain } }, END_W, END_H);
  push({ id: "addL", type: "plus", data: { side: "left", chain } }, PLUS, PLUS);
  chain.hops.forEach((hop) => push({ id: `h${hop.index}`, type: "hop", data: { chain, hop } }, HOP_W, HOP_H));
  push({ id: "addR", type: "plus", data: { side: "right", chain } }, PLUS, PLUS);
  push({ id: "net", type: "end", data: { kind: "net", chain } }, END_W, END_H);

  const up = chain.state === "up";
  const edges: Edge[] = [];
  for (let i = 0; i < nodes.length - 1; i++) {
    const a = nodes[i], b = nodes[i + 1];
    const hopB = b.type === "hop" ? (b.data as HopData).hop : null;
    const hopA = a.type === "hop" ? (a.data as HopData).hop : null;
    const st: HopStatus =
      hopB?.status ?? (b.id === "addL" ? chain.hops[0]?.status : chain.hops.at(-1)?.status) ?? "unknown";
    const color = up ? EDGE_COLOR[st] : "var(--unknown)";
    const toPlus = b.type === "plus";
    edges.push({
      id: `e${i}`,
      source: a.id,
      target: b.id,
      animated: up && (st === "ok" || st === "slow") && !(hopA && hopA.status === "dead"),
      style: { stroke: color, strokeWidth: 1.8, opacity: up ? 0.95 : 0.55 },
      markerEnd: toPlus ? undefined : { type: MarkerType.ArrowClosed, color, width: 16, height: 16 },
    });
  }
  return { nodes, edges };
}

function Graph({ chain }: { chain: Chain }) {
  const { nodes, edges } = useMemo(() => build(chain), [chain]);
  const rf = useReactFlow();
  const shape = `${chain.id}:${chain.hops.length}`;
  useEffect(() => {
    const t = requestAnimationFrame(() => void rf.fitView({ padding: 0.06, maxZoom: 1, duration: 250 }));
    return () => cancelAnimationFrame(t);
  }, [shape, rf]);
  useEffect(() => {
    const on = () => void rf.fitView({ padding: 0.06, maxZoom: 1 });
    window.addEventListener("resize", on);
    return () => window.removeEventListener("resize", on);
  }, [rf]);
  return (
    <ReactFlow
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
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
  return (
    <div className="h-[180px] w-full overflow-hidden rounded-xl border bg-[var(--flow-bg)]">
      <ReactFlowProvider>
        <Graph chain={chain} />
      </ReactFlowProvider>
    </div>
  );
}
