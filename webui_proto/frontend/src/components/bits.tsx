import { Cable, Lock, Shield, Zap, RefreshCw } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { COUNTRY_NAMES, T } from "@/texts";
import type { Chain, ChainState, Hop, HopStatus, NestedRef, Unit } from "@/types";

const STATE_TEXT_MAP: Record<ChainState, string> = { up: T.running, down: T.stopped, starting: T.starting, error: T.error, unknown: "—" };
/** null / unknown state (live mode, mod down) -> "—" */
export const STATE_TEXT = new Proxy(STATE_TEXT_MAP, { get: (t, k: string) => t[k as ChainState] ?? "—" }) as Record<string, string>;
const STATE_COLOR: Record<ChainState, string> = { up: "bg-ok", down: "bg-unknown", starting: "bg-slow", error: "bg-dead", unknown: "bg-unknown" };

export const st = (s: ChainState | null | undefined): ChainState => s ?? "unknown";
export const hs = (s: HopStatus | null | undefined): HopStatus => s ?? "unknown";
/** "Главный ∥ мост" has an exit node to lead both paths to: Chain.exit_node (its own node hop, or the exit is the socket
 * of a node riding its On-Bridge chain - chain-29 "Discord · USA_SOCKS-1"); an older backend - a node hop */
export const hasExitNode = (c: Chain): boolean => c.exit_node ?? c.hops.some((h) => h.node_hop);

export function StateDot({ state: raw, className }: { state: ChainState | null; className?: string }) {
  const state = st(raw);
  return (
    <span className={cn("relative inline-flex size-2.5 shrink-0", className)}>
      {/* up - a soft breathing halo (index.css .v2s-halo: transform + opacity only, composited; paused while the page is
          hidden, a still halo with prefers-reduced-motion); starting - the quicker ping (something in progress) */}
      {state === "starting" && <span className={cn("absolute inset-0 rounded-full opacity-60 animate-ping", STATE_COLOR[state])} />}
      {state === "up" && <span className={cn("v2s-halo absolute inset-0 rounded-full", STATE_COLOR[state])} />}
      <span className={cn("relative inline-flex size-2.5 rounded-full", STATE_COLOR[state] ?? "bg-unknown", state === "unknown" && "opacity-50")} />
    </span>
  );
}

const STATUS_TEXT: Record<HopStatus, string> = { ok: "ок", slow: "медленно", dead: "не отвечает", unknown: "не проверено" };
export const statusText = (s: HopStatus | null | undefined) => (s ? STATUS_TEXT[s] ?? "—" : "—");

export function PingBadge({ status: raw, ms, className }: { status: HopStatus | null; ms: number | null; className?: string }) {
  const status = hs(raw);
  const label = status === "dead" ? "✕ нет" : ms != null ? `${ms} мс` : "—";
  return (
    <Badge variant={status} className={cn("min-w-[52px] font-mono", className)}>
      {label}
    </Badge>
  );
}

export function CountryChip({ cc, className }: { cc?: string | null; className?: string }) {
  if (!cc) return null;
  return (
    <Tip text={COUNTRY_NAMES[cc] ?? cc}>
      <span className={cn("inline-flex h-[18px] items-center rounded-[4px] border border-border bg-secondary px-1 font-mono text-[10px] font-semibold tracking-wide text-secondary-foreground", className)}>
        {cc}
      </span>
    </Tip>
  );
}

export function HopFlags({ hop, size = 13 }: { hop: Hop; size?: number }) {
  const items = [
    hop.socket && { k: "socket", icon: <Cable size={size} />, tip: `🔌 ${T.menu_socket}${hop.port ? ` :${hop.port}` : ""}`, cls: "text-primary" },
    hop.fast && { k: "fast", icon: <Zap size={size} />, tip: `⚡ ${T.menu_fast}`, cls: "text-slow" },
    hop.reserve && { k: "reserve", icon: <Shield size={size} />, tip: `🛡 ${T.menu_reserve}`, cls: "text-purple" },
    hop.lock && { k: "lock", icon: <Lock size={size} />, tip: `🔒 ${T.lock_tip}`, cls: "text-peach" },
    hop.auto && !hop.lock && { k: "auto", icon: <RefreshCw size={size} />, tip: T.menu_auto_on, cls: "text-ok" },
  ].filter(Boolean) as { k: string; icon: React.ReactNode; tip: string; cls: string }[];
  if (!items.length) return <span className="text-muted-foreground/50">—</span>;
  return (
    <span className="inline-flex items-center gap-1">
      {items.map((i) => (
        <Tip key={i.k} text={i.tip}>
          <span className={cn("inline-flex", i.cls)}>{i.icon}</span>
        </Tip>
      ))}
    </span>
  );
}

/** Hop.nested in either shape (live tuple / mock object). */
export function nestedOf(h: Hop): NestedRef | null {
  const n = h.nested;
  if (!n) return null;
  if (Array.isArray(n)) return n[0] ? { id: n[0], name: n[1] ?? n[0], text: n[2] } : null;
  return n;
}

export type UnitStatus = "ok" | "kill" | "wait" | "down";
/** A unit's status (mock: `status`; live: ok / kill) and ping. */
export function unitView(u: Unit): { status: UnitStatus | null; ms: number | null } {
  let status: UnitStatus | null = u.status ?? null;
  if (!status) {
    if (u.kill) status = "kill";
    else if (u.ok === true) status = "ok";
    else if (u.ok === false) status = "down";
    else if (u.running) status = "wait";
  }
  return { status, ms: u.ping_ms ?? u.ms ?? null };
}
