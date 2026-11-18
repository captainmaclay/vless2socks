/** Small pieces of the section: the globe of a manual check (globe_check: wheel -> green / red for 2 s) and the
 * compact picture of a chain (chain_strip.ChainStrip compact): PC -> hop boxes -> Internet, ( + ) at both ends. */
import { useEffect, useRef, useState } from "react";
import { ChevronRight, Globe as GlobeIcon, Loader2, Monitor, MoreHorizontal, Plus } from "lucide-react";
import { toast } from "sonner";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { errText } from "../../api";
import { api, protoTitle, type ChainView, type HopView } from "./api";

type GlobeState = "idle" | "run" | "ok" | "fail";

/** A globe: idle tone from the state; a click runs the probe (POST /mod/apps/probe). */
export function Globe({ tone, probe, testid, tip = "Щелчок - проверить сейчас (generate_204 через локальный порт)" }: {
  tone: "ok" | "muted" | "dead"; probe: Record<string, unknown>; testid: string; tip?: string;
}) {
  const [st, setSt] = useState<GlobeState>("idle");
  const timer = useRef<number>(0);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const run = async (e: React.MouseEvent) => {
    e.stopPropagation();
    if (st === "run") return;
    setSt("run");
    let ok = false;
    try { ok = (await api.probe(probe)).ok; } catch (err) { toast.error(errText(err)); }
    setSt(ok ? "ok" : "fail");
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setSt("idle"), 2000);
  };
  const cls = st === "ok" ? "text-ok" : st === "fail" ? "text-dead" : tone === "ok" ? "text-ok" : tone === "dead" ? "text-dead" : "text-muted-foreground/60";
  return (
    <Tip text={tip}>
      <button type="button" onClick={run} data-testid={testid} data-state={st} data-tone={tone}
        className={cn("inline-flex size-5 shrink-0 items-center justify-center rounded hover:bg-accent", cls)} aria-label="Проверить">
        {st === "run" ? <Loader2 className="size-3.5 animate-spin text-primary" /> : <GlobeIcon className="size-3.5" />}
      </button>
    </Tip>
  );
}

const STATUS: Record<string, string> = { ok: "before:bg-ok", slow: "before:bg-slow", dead: "before:bg-dead", unknown: "before:bg-unknown" };
export const toneOf = (status: string): "ok" | "muted" | "dead" => (status === "ok" ? "ok" : status === "dead" ? "dead" : "muted");

function PlusBtn({ can, side, onClick, testid }: { can: { ok: boolean; why: string }; side: "left" | "right"; onClick?: () => void; testid: string }) {
  return (
    <Tip text={can.ok ? (side === "left" ? "Новое звено слева (bridge1)" : "Новое звено справа (выход)") : can.why}>
      <button type="button" disabled={!can.ok} onClick={onClick} data-testid={testid} aria-label={side === "left" ? "Добавить слева" : "Добавить справа"}
        className="inline-flex size-7 shrink-0 items-center justify-center rounded-full border border-dashed border-primary/60 text-primary hover:bg-primary/10 disabled:cursor-not-allowed disabled:border-border disabled:text-muted-foreground/50">
        <Plus className="size-4" />
      </button>
    </Tip>
  );
}

function HopBox({ h, view, sys, readOnly, onClick, onMenu }: {
  h: HopView; view: ChainView; sys?: string; readOnly?: boolean; onClick?: () => void; onMenu?: (e: React.MouseEvent | null) => void;
}) {
  const exit = h.index === view.hops.length - 1 && !view.draft;
  const flags = [h.fast && "⚡", h.reserve && "🛡", h.set && `★ ${h.set}`, h.socket && "🔌"].filter(Boolean).join(" ");
  return (
    <div role={readOnly ? undefined : "button"} tabIndex={readOnly ? undefined : 0} data-testid={`apps-hop-${h.index}`} data-status={h.status}
      onClick={readOnly ? undefined : onClick} onKeyDown={(e) => { if (!readOnly && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); onClick?.(); } }}
      onContextMenu={readOnly ? undefined : (e) => { e.preventDefault(); onMenu?.(e); }}
      className={cn("relative flex w-[150px] min-w-0 shrink-0 flex-col overflow-hidden rounded-md border bg-card py-1 pr-1 pl-2.5 text-left text-[12px] shadow-xs",
        "before:absolute before:inset-y-0 before:left-0 before:w-[3px]", STATUS[h.status] ?? STATUS.unknown,
        !readOnly && "cursor-pointer hover:border-primary/60")}>
      <div className="flex min-w-0 items-center gap-1">
        <span className={cn("shrink-0 rounded px-1 text-[10px] leading-4 font-bold", exit ? "bg-peach text-background" : "bg-primary text-primary-foreground")}>{h.role}</span>
        <span className="min-w-0 truncate text-[10px] text-purple">{h.kind === "group" ? "группа" : protoTitle(h.proto)}</span>
        <span className="ml-auto flex shrink-0 items-center">
          {sys && !readOnly && <Globe tone={toneOf(h.status)} probe={{ kind: "hop", sys, index: h.index, ...(view.draft ? { hops: view.hops.map((x) => ({ kind: x.kind, ref: x.ref })) } : {}) }} testid={`apps-hop-globe-${h.index}`} />}
          {!readOnly && onMenu && (
            <button type="button" onClick={(e) => { e.stopPropagation(); onMenu(e); }} className="inline-flex size-5 items-center justify-center rounded hover:bg-accent" data-testid={`apps-hop-menu-${h.index}`} aria-label="Меню звена">
              <MoreHorizontal className="size-3.5" />
            </button>
          )}
        </span>
      </div>
      <Tip text={h.lock || h.ref}><span className="truncate font-medium" data-testid="apps-hop-title">{h.title}</span></Tip>
      <span className="flex min-h-4 items-center gap-1 text-[10px] text-muted-foreground">
        {h.ping_ms != null && <span className="tabular">{h.ping_ms} мс</span>}
        {flags && <span className="truncate">{flags}</span>}
      </span>
    </div>
  );
}

/** The compact strip of a chain view. Editable when the callbacks are given (the mini editor), else only a picture. */
export function MiniChain({ view, readOnly, sys, onAdd, onHop, onMenu, totalExtra }: {
  view: ChainView; readOnly?: boolean; sys?: string;
  onAdd?: (side: "left" | "right") => void; onHop?: (i: number) => void; onMenu?: (i: number, e: React.MouseEvent | null) => void;
  totalExtra?: React.ReactNode;
}) {
  const arrow = <ChevronRight className="size-3.5 shrink-0 text-muted-foreground/60" aria-hidden />;
  return (
    <div className="min-w-0" data-testid="apps-mini-chain" data-chain={view.id || "draft"}>
      {readOnly && <div className="mb-1 truncate text-[13px] font-semibold">{view.name}{view.service && <span className="ml-1 text-[11px] font-normal text-muted-foreground">🌉 On-Bridge</span>}</div>}
      <div className="flex flex-wrap items-center gap-1">
        <span className="inline-flex items-center gap-1 rounded border px-1.5 py-1 text-[11px] text-muted-foreground"><Monitor className="size-3.5" />ПК</span>
        {arrow}
        {!readOnly && <PlusBtn can={view.can_left} side="left" onClick={() => onAdd?.("left")} testid="apps-chain-add-left" />}
        {view.hops.map((h) => (
          <span key={h.index} className="contents">
            {(h.index > 0 || !readOnly) && arrow}
            <HopBox h={h} view={view} sys={sys} readOnly={readOnly} onClick={() => onHop?.(h.index)} onMenu={onMenu ? (e) => onMenu(h.index, e) : undefined} />
          </span>
        ))}
        {!view.hops.length && <span className="rounded border border-dashed px-2 py-2 text-[11px] text-muted-foreground">нет звеньев</span>}
        {arrow}
        {!readOnly && <PlusBtn can={view.can_right} side="right" onClick={() => onAdd?.("right")} testid="apps-chain-add-right" />}
        {!readOnly && arrow}
        <span className="inline-flex items-center gap-1 rounded border px-1.5 py-1 text-[11px] text-muted-foreground"><GlobeIcon className="size-3.5" />Интернет</span>
      </div>
      {!view.draft && (
        <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-muted-foreground" data-testid="apps-chain-total">
          <span className="font-medium text-foreground/80">Итог:</span>
          {sys && !readOnly && <Globe tone={view.ok ? "ok" : "muted"} probe={{ kind: "hop", sys, index: -1 }} testid="apps-chain-globe" tip="Щелчок - проверить цепочку через её порт" />}
          <span className={cn(view.ok ? "text-ok" : "")}>{view.ok ? "работает" : view.state === "unknown" ? "нет данных" : "не работает"}</span>
          {view.port && <span className="tabular">:{view.port}</span>}
          {view.ping_ms != null && <span className="tabular">{view.ping_ms} мс</span>}
          {view.exit_ip && <span className="tabular">IP {view.exit_ip}</span>}
          {totalExtra && <span className="ml-auto">{totalExtra}</span>}
        </div>
      )}
    </div>
  );
}
