import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft, ArrowRight, Cable, Check, CircleDot, Copy, Globe, Link2, Loader2, Lock, LockOpen, Plus, Power, RefreshCw, Replace, Shield,
  SkipForward, Star, Trash2, Undo2, Zap,
} from "lucide-react";
import { toast } from "sonner";
import { Switch } from "@/components/ui/switch";
import { Button } from "@/components/ui/button";
import { Tip } from "@/components/ui/tooltip";
import { ContextMenuCheckboxItem, ContextMenuContent, ContextMenuItem, ContextMenuLabel, ContextMenuSeparator } from "@/components/ui/context-menu";
import { cn } from "@/lib/utils";
import { api, useAct, useAppState } from "@/hooks";
import { scoped } from "@/api";
import { useUi } from "@/store";
import { HOP_TYPES, protoTitle, roleOf, T } from "@/texts";
import type { Chain, Hop, HopFlag, HopMenuState } from "@/types";
import { CountryChip, nestedOf, PingBadge, statusText } from "./bits";
import { BridgePanel, CARRIER_OPTIONS, isCarrierHop, isCarrierRef } from "./Bridge";
import { ErrorBoundary } from "./ErrorBoundary";
import { useGlobe } from "./globe";

function useHopMenu(chain: Chain, hop: Hop) {
  return useQuery<HopMenuState>({
    queryKey: ["hopmenu", scoped(chain, hop.index), hop.index, hop.ref, hop.socket, hop.reserve, hop.fast, hop.lock, (hop.sets ?? []).join(",")],
    queryFn: () => api.hopMenu(scoped(chain, hop.index), hop.index),
    staleTime: 5_000,
    retry: false,
  });
}

/** All hop actions of the Tk right-click menu (chains_console.hop_menu), shared by the popover and the context menu. */
export function useHopActions(chain: Chain, hop: Hop) {
  const act = useAct();
  const ui = useUi();
  const sets = useAppState().data?.sets ?? [];
  const n = chain.hops.length;
  const role = roleOf(hop.index, n);
  const globe = useGlobe(chain, hop.index, role);
  // On a service On-Bridge chain, only the exit hop (index === n - 1) is service-locked; intermediate hops (1..n-2) are editable
  const serviceExit = !!chain.service && hop.index === n - 1;
  const locked = serviceExit ? T.service_locked : null;
  const minIdx = chain.service ? 1 : 0;
  const maxIdx = chain.service ? n - 2 : n - 1;
  // a sub-chain view (Chain.unit): hop 1 is that unit's own (?unit=), its place does not move / go away
  const cid = scoped(chain, hop.index);
  const unitHop = !!chain.unit && hop.index === 0;
  const unitN = chain.unit ? (chain.units ?? []).filter((u) => !u.main).findIndex((u) => u.id === chain.unit) + 1 : 0;
  const toggle = (flag: HopFlag, v: boolean) => {
    if (locked) return toast.error(locked);
    if (flag === "reserve" && v) return ui.askReserve({ cid: chain.id, index: hop.index });
    if (flag === "reserve") return act(() => api.patchHop(cid, hop.index, { reserve: false }), T.reserve_off(hop.index + 1));
    const what = { socket: "🔌 через сокет", fast: "⚡ самый быстрый", reserve: "🛡 резерв", lock: "🔒 закреплено" }[flag];
    return act(() => api.patchHop(cid, hop.index, { [flag]: v }), `Звено ${hop.index + 1}: ${what} ${v ? "вкл" : "выкл"}`);
  };
  const move = (d: -1 | 1) => act(() => api.moveHop(chain.id, hop.index, d));
  const remove = () => {
    if (locked) return toast.error(locked);
    if (unitHop) return toast.error(T.unit_hop1_locked);
    if (n <= 1) return toast.error(T.last_hop);
    ui.ask({
      title: T.ask_remove_hop(role, hop.label, chain.name),
      action: T.menu_remove,
      testid: "dlg-confirm-hop-delete",
      onOk: () => act(() => api.deleteHop(chain.id, hop.index), T.hop_removed(hop.label)),
    });
  };
  const copyId = () => {
    void navigator.clipboard?.writeText(hop.id).catch(() => undefined);
    toast(T.id_copied(hop.id));
  };
  const nested = nestedOf(hop);
  const setNames = (ids: string[]) => ids.map((id) => sets.find((s) => s.id === id)?.name ?? id).join(", ");
  return {
    role,
    locked,
    toggle,
    globe,
    nested,
    jump: nested ? () => ui.select(nested.id) : undefined,
    unitHop,
    setType: (type: string) => act(() => api.patchHop(cid, hop.index, { type }), `Тип звена: ${protoTitle(type)}`),
    replace: () => (locked ? toast.error(locked)
      : unitHop ? ui.openPicker({ mode: "unit", cid: chain.id, uid: chain.unit!, n: unitN })
        : ui.openPicker({ mode: "replace", cid: chain.id, index: hop.index })),
    insertLeft: () => (chain.unit ? toast.error(T.unit_hops_shared) : ui.openPicker({ mode: "insert", cid: chain.id, index: hop.index })),
    insertRight: () => (chain.unit ? toast.error(T.unit_hops_shared) : ui.openPicker({ mode: "insert", cid: chain.id, index: hop.index + 1 })),
    moveLeft: hop.index > minIdx && !locked && !chain.unit ? () => move(-1) : undefined,
    moveRight: hop.index < maxIdx && !locked && !chain.unit ? () => move(1) : undefined,
    remove,
    copyId,
    auto: () => act(() => api.setAuto(cid, hop.index, !hop.auto), hop.auto ? "Автоподбор выключен" : "Автоподбор включён"),
    manageSets: () => ui.openSets(true),
    setsCaption: hop.sets?.length ? T.menu_sets_caption(setNames(hop.sets), hop.sets.length) : null,
    modeProxy: () => act(() => api.bindSets(cid, hop.index, []), T.sets_unbound(hop.index + 1)),
    modeSets: (allowed?: string[]) =>
      ui.pickSets({
        title: T.sets_pick_title(role),
        hint: T.sets_pick_hint,
        initial: hop.sets ?? [],
        allowed: hop.kind === "proxy" && (hop.index === 0 || hop.socket) ? undefined : allowed,
        why: "не подходит на это место",
        min: 1,
        ok: "Поставить",
        onOk: (ids) => act(() => api.bindSets(cid, hop.index, ids), T.sets_bound(hop.index + 1, setNames(ids), ids.length)),
      }),
    stopNode: (port: number) => act(() => api.stopNode(port), T.node_stopped(port)),
    removeBridge: () =>
      act(
        () => api.deleteHop(chain.id, 0),
        (r) => T.bridge_removed((r as Chain)?.hops?.[0]?.label ?? "Главный / Резерв"),
      ),
    restoreBridge: (ref?: string) =>
      act(
        () => api.restoreBridge(chain.id, ref),
        (r) => T.bridge_restored((r as Chain)?.hops?.[0]?.label ?? ""),
      ),
    setCarrier: (ref: string) =>
      act(
        () => api.replaceHop(chain.id, 0, { kind: "proxy", ref }),
        (r) => T.bridge_carrier_switched((r as Chain)?.hops?.[0]?.label ?? ref),
      ),
  };
}

/** "→" next to the rotation icon of a hop bound to favorites: the next proxy of its sets takes the place
 * (POST .../hops/{i}/next - the same manual replace as the picker; the mod restarts the chain with it). */
export function NextSetNodeButton({ chain, hop, testid = "hop-next", size = "size-3.5" }: { chain: Chain; hop: Hop; testid?: string; size?: string }) {
  const act = useAct();
  const [busy, setBusy] = useState(false);
  if (!(hop.next_sets ?? hop.sets)?.length) return null;
  const why = hop.lock ? `🔒 ${T.lock_tip}` : null;
  const run = async () => {
    if (busy || why) return;
    setBusy(true);
    try {
      await act(() => api.nextSetNode(scoped(chain, hop.index), hop.index), (r) => {
        const c = r as Chain & { picked?: string };
        const name = c.hops?.[hop.index]?.label ?? c.picked ?? "";
        return T.next_done(hop.index + 1, name);
      });
    } finally {
      setBusy(false);
    }
  };
  return (
    <Tip text={why ?? T.next_tip}>
      <button
        type="button"
        data-testid={testid}
        aria-label={T.next_tip}
        disabled={!!why}
        onClick={(e) => { e.stopPropagation(); void run(); }}
        onPointerDown={(e) => e.stopPropagation()}
        className="flex size-5 shrink-0 cursor-pointer items-center justify-center rounded text-ok hover:bg-accent hover:text-foreground disabled:cursor-not-allowed disabled:opacity-40"
      >
        {busy ? <Loader2 className={cn(size, "animate-spin")} /> : <SkipForward className={size} />}
      </button>
    </Tip>
  );
}

const FLAG_ROWS:{ flag: HopFlag; icon: React.ReactNode; label: string; tip: string; reason: keyof HopMenuState }[] = [
  { flag: "socket", icon: <Cable className="text-primary" />, label: T.menu_socket, tip: T.socket_tip, reason: "socket" },
  { flag: "fast", icon: <Zap className="text-slow" />, label: T.menu_fast, tip: T.fast_tip, reason: "fast" },
  { flag: "reserve", icon: <Shield className="text-purple" />, label: T.menu_reserve, tip: T.reserve_tip, reason: "reserve" },
  { flag: "lock", icon: <Lock className="text-peach" />, label: "Закрепить (без автоподбора)", tip: T.lock_tip, reason: "lock" },
];

const conflictsOf = (m: HopMenuState | undefined, index: number) =>
  (m?.wg_conflict_items ?? []).filter((c) => c.index === index && c.running && c.port);

/** Popover body: header, the 4 toggles, sets mode, type, actions. Hop 1 of a service chain - the bridge panel. */
export function HopPanel({ chain, hop, onDone }: { chain: Chain; hop: Hop; onDone?: () => void }) {
  return (
    <ErrorBoundary scope="panel" resetKey={`${chain.id}|${hop.index}`}>
      {chain.service && hop.index === 0
        ? <BridgePanel chain={chain} hop={hop} onDone={onDone} />
        : <HopPanelBody chain={chain} hop={hop} onDone={onDone} />}
    </ErrorBoundary>
  );
}

function HopPanelBody({ chain, hop, onDone }: { chain: Chain; hop: Hop; onDone?: () => void }) {
  const a = useHopActions(chain, hop);
  const m = useHopMenu(chain, hop).data;
  const run = (f?: () => unknown) => () => { onDone?.(); f?.(); };
  const conflicts = conflictsOf(m, hop.index);
  const errText = hop.error;
  return (
    <div data-testid="hop-panel" className="flex flex-col gap-3">
      <div className="flex items-start gap-2">
        <span className={hop.index === chain.hops.length - 1 ? "rounded bg-peach px-1.5 py-0.5 text-[10px] font-bold text-background" : "rounded bg-primary px-1.5 py-0.5 text-[10px] font-bold text-primary-foreground"}>
          {a.role}
        </span>
        <div className="min-w-0 flex-1">
          <div className="text-sm leading-snug font-semibold break-words">{hop.label}</div>
          <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
            <CountryChip cc={hop.country} />
            <span>{protoTitle(hop.type ?? "")}</span>
            <span>·</span>
            <span>{statusText(hop.status)}</span>
          </div>
        </div>
        <Tip text={T.globe_tip}>
          <Button size="icon-xs" variant="ghost" data-testid="btn-hop-globe" onClick={() => void a.globe.run()}>
            {a.globe.busy ? <Loader2 className="animate-spin" /> : <Globe />}
          </Button>
        </Tip>
        <PingBadge status={hop.status} ms={hop.ping_ms} />
      </div>
      {a.locked && <p className="rounded-md bg-secondary px-2 py-1.5 text-xs text-muted-foreground">{a.locked}</p>}
      {hop.note && <p className="text-xs text-muted-foreground">{hop.note}</p>}
      {errText && <p className="text-xs text-destructive">{errText}</p>}
      {a.nested && (
        <button data-testid="hop-nested-link" onClick={run(a.jump)} className="flex cursor-pointer items-center gap-1.5 rounded-md border border-dashed px-2 py-1.5 text-left text-xs text-primary hover:bg-primary/10">
          <Link2 className="size-3.5 shrink-0" />
          <span className="min-w-0 flex-1 truncate">⛓ {a.nested.name}{a.nested.text ? ` · ${a.nested.text}` : ""}</span>
        </button>
      )}
      <div className="flex flex-col gap-0.5 rounded-md border bg-card/60 p-1">
        {FLAG_ROWS.map((r) => {
          const why = !hop[r.flag] ? (m?.[r.reason] as string | null | undefined) : null;
          return (
            <Tip key={r.flag} text={why ? `${r.label}: ${why}` : r.tip} side="left">
              <label className={cn("flex cursor-pointer items-center gap-2.5 rounded px-2 py-1.5 text-[13px] hover:bg-accent [&_svg]:size-4", (why || a.locked) && "opacity-55")}>
                {r.icon}
                <span className="flex-1">{r.label}</span>
                <Switch data-testid={`hop-flag-${r.flag}`} checked={hop[r.flag]} disabled={!!why || !!a.locked} onCheckedChange={(v) => a.toggle(r.flag, v)} />
              </label>
            </Tip>
          );
        })}
      </div>
      {!a.locked && (
        <div className="flex flex-col gap-1.5 text-[13px]">
          <div className="grid grid-cols-2 gap-1">
            <Tip text={T.mode_proxy_tip}>
              <Button size="xs" variant={hop.sets?.length ? "secondary" : "outline"} data-testid="btn-hop-mode-proxy" className={cn(!hop.sets?.length && "border-primary text-primary")} onClick={() => hop.sets?.length && void a.modeProxy()}>
                <CircleDot />Один прокси
              </Button>
            </Tip>
            <Tip text={T.mode_sets_tip}>
              <Button size="xs" variant={hop.sets?.length ? "outline" : "secondary"} data-testid="btn-hop-mode-sets" className={cn(hop.sets?.length && "border-primary text-primary")} onClick={run(() => a.modeSets(m?.sets_for))}>
                <Star />Наборы…
              </Button>
            </Tip>
          </div>
          {a.setsCaption && <span className="truncate text-xs text-slow" title={a.setsCaption}>⭐ {a.setsCaption}</span>}
          <span className="text-xs text-muted-foreground">{T.menu_type}</span>
          <div className="flex flex-wrap gap-1">
            {HOP_TYPES.map((t) => {
              const why = m?.types?.[t];
              return (
                <button
                  key={t}
                  disabled={!!why && t !== hop.type}
                  title={why ?? undefined}
                  onClick={() => t !== hop.type && a.setType(t)}
                  className={cn(
                    "cursor-pointer rounded px-1.5 py-0.5 text-[11px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-40",
                    t === hop.type ? "bg-purple/20 text-purple" : "bg-secondary text-muted-foreground hover:text-foreground",
                  )}
                >
                  {protoTitle(t)}
                </button>
              );
            })}
          </div>
        </div>
      )}
      {conflicts.map((c) => (
        <div key={c.port} className="flex flex-col gap-1 rounded-md border border-slow/40 bg-slow/10 p-2 text-xs">
          <span className="text-slow">{c.text}</span>
          <Button size="xs" variant="outline" data-testid="btn-hop-stop-node" onClick={run(() => a.stopNode(c.port!))}><Power />{T.stop_node(c.port!)}</Button>
        </div>
      ))}
      {!a.locked && (
        <div className="grid grid-cols-2 gap-1.5">
          <Button size="xs" variant="secondary" data-testid="btn-hop-replace" onClick={run(a.replace)}><Replace />{T.menu_replace}</Button>
          <Button size="xs" variant="secondary" disabled={!!m?.auto && !hop.auto} title={m?.auto ?? undefined} onClick={run(a.auto)}><RefreshCw />{hop.auto ? "Автоподбор (вкл)" : "Автоподбор…"}</Button>
          <Button size="xs" variant="secondary" disabled={(!!chain.can_add_left && hop.index === 0) || !!chain.unit || (!!chain.service && hop.index === 0)} onClick={run(a.insertLeft)}><Plus />Звено слева</Button>
          <Button size="xs" variant="secondary" disabled={!!chain.unit || (!!chain.service && hop.index >= chain.hops.length - 1)} onClick={run(a.insertRight)}><Plus />Звено справа</Button>
          <Button size="xs" variant="secondary" disabled={!a.moveLeft} onClick={run(a.moveLeft)}><ArrowLeft />Влево</Button>
          <Button size="xs" variant="secondary" disabled={!a.moveRight} onClick={run(a.moveRight)}>Вправо<ArrowRight /></Button>
        </div>
      )}
      <div className="flex items-center justify-between gap-2 border-t pt-2.5">
        <button onClick={a.copyId} className="flex min-w-0 cursor-pointer items-center gap-1 font-mono text-[11px] text-muted-foreground hover:text-foreground" title={T.menu_copy_id}>
          <Copy className="size-3 shrink-0" /><span className="truncate">{hop.id}</span>
        </button>
        <Button size="xs" variant="destructive" data-testid="btn-hop-delete" disabled={!!a.locked || a.unitHop} title={a.unitHop ? T.unit_hop1_locked : undefined} onClick={run(a.remove)}><Trash2 />{T.menu_remove}</Button>
      </div>
    </div>
  );
}

/** Right-click menu: the same items as the Tk menu. */
export function HopContextMenu({ chain, hop }: { chain: Chain; hop: Hop }) {
  const act = useAct();
  const qc = useQueryClient();
  const a = useHopActions(chain, hop);
  const serviceHop0 = !!chain.service && hop.index === 0;
  const bridgeless = !!chain.bridgeless || isCarrierHop(hop);
  const carrierRef = hop.carrier || (isCarrierRef(hop.ref) ? hop.ref : null);
  const toggleTg = (next: boolean) =>
    void act(
      () => api.setTelegramProxy(chain.id, next).then((res) => { void qc.invalidateQueries({ queryKey: ["main", "overview"] }); return res; }),
      next ? T.tg_proxy_on(chain.name) : T.tg_proxy_off(chain.name),
    );
  return (
    <ContextMenuContent className="w-80">
      {serviceHop0 ? (
        bridgeless ? (
          <>
            <ContextMenuLabel className="truncate">{T.bridge_carrier_head}: {hop.label}</ContextMenuLabel>
            {CARRIER_OPTIONS.map((opt) => {
              const active = carrierRef === opt.ref;
              return (
                <ContextMenuItem
                  key={opt.ref}
                  data-testid={`hop-ctx-carrier-${opt.ref.slice(1)}`}
                  disabled={active}
                  onSelect={() => void a.setCarrier(opt.ref)}
                >
                  {active ? <Check className="text-primary" /> : <CircleDot className="opacity-50" />}
                  <span className="flex-1 truncate">{opt.label}</span>
                </ContextMenuItem>
              );
            })}
            <ContextMenuSeparator />
            <ContextMenuItem data-testid="hop-ctx-restore-bridge" onSelect={() => void a.restoreBridge()}>
              <Undo2 />{T.bridge_restore}
            </ContextMenuItem>
          </>
        ) : (
          <>
            <div className="p-2"><ErrorBoundary scope="panel" resetKey={chain.id}><BridgePanel chain={chain} hop={hop} inContextMenu /></ErrorBoundary></div>
            <ContextMenuSeparator />
            <ContextMenuItem data-testid="hop-ctx-remove-bridge" onSelect={() => void a.removeBridge()}>
              <Trash2 />{T.bridge_remove}
            </ContextMenuItem>
          </>
        )
      ) : (
        <HopContextItems chain={chain} hop={hop} />
      )}
      <ContextMenuSeparator />
      <ContextMenuCheckboxItem
        data-testid="hop-ctx-telegram-proxy"
        checked={!!chain.telegram_proxy}
        onCheckedChange={(v) => toggleTg(!!v)}
      >
        {T.tg_proxy_menu}
      </ContextMenuCheckboxItem>
    </ContextMenuContent>
  );
}

function HopContextItems({ chain, hop }: { chain: Chain; hop: Hop }) {
  const a = useHopActions(chain, hop);
  const m = useHopMenu(chain, hop).data;
  const lockLabel = hop.lock ? T.menu_unlock : m?.lock ? `🔒 ${m.lock}` : T.menu_lock;
  return (
    <>
      <ContextMenuItem onSelect={a.copyId}><Copy />{T.menu_hop_id(hop.id)}</ContextMenuItem>
      {a.setsCaption && <ContextMenuLabel className="truncate text-slow">⭐ {a.setsCaption}</ContextMenuLabel>}
      <ContextMenuItem onSelect={a.manageSets}><Star />{T.menu_sets_manage}</ContextMenuItem>
      <ContextMenuItem onSelect={() => void a.globe.run()}><Globe />{T.globe_tip}</ContextMenuItem>
      {a.nested && <ContextMenuItem onSelect={a.jump}><Link2 />⛓ {a.nested.name}</ContextMenuItem>}
      <ContextMenuSeparator />
      <ContextMenuItem disabled={!!a.locked} onSelect={a.replace}><Replace />{T.menu_replace}</ContextMenuItem>
      <ContextMenuItem disabled={!!a.locked || !!chain.unit} onSelect={a.insertLeft}><Plus />{T.menu_insert_left}</ContextMenuItem>
      <ContextMenuItem disabled={!!a.locked || !!chain.unit} onSelect={a.insertRight}><Plus />{T.menu_insert_right}</ContextMenuItem>
      <ContextMenuItem disabled={!a.moveLeft} onSelect={a.moveLeft}><ArrowLeft />Влево</ContextMenuItem>
      <ContextMenuItem disabled={!a.moveRight} onSelect={a.moveRight}><ArrowRight />Вправо</ContextMenuItem>
      <ContextMenuSeparator />
      <ContextMenuItem disabled={!!a.locked || !hop.sets?.length} onSelect={() => void a.modeProxy()}><CircleDot />{T.menu_mode_proxy}</ContextMenuItem>
      <ContextMenuItem disabled={!!a.locked} onSelect={() => a.modeSets(m?.sets_for)}><Star className="text-slow" />{T.menu_mode_sets}</ContextMenuItem>
      <ContextMenuSeparator />
      <ContextMenuCheckboxItem disabled={!!a.locked || (!hop.socket && !!m?.socket)} checked={hop.socket} onCheckedChange={(v) => a.toggle("socket", v)}><Cable className="text-primary" />{T.menu_socket}</ContextMenuCheckboxItem>
      <ContextMenuCheckboxItem disabled={!!a.locked || (!hop.fast && !!m?.fast)} checked={hop.fast} onCheckedChange={(v) => a.toggle("fast", v)}><Zap className="text-slow" />{T.menu_fast}</ContextMenuCheckboxItem>
      <ContextMenuCheckboxItem disabled={!!a.locked || (!hop.reserve && !!m?.reserve)} checked={hop.reserve} onCheckedChange={(v) => a.toggle("reserve", v)}><Shield className="text-purple" />{T.menu_reserve}</ContextMenuCheckboxItem>
      <ContextMenuLabel>{T.menu_type}: {protoTitle(hop.type ?? "")}</ContextMenuLabel>
      <ContextMenuItem disabled={!!a.locked || (!hop.lock && !!m?.lock)} onSelect={() => a.toggle("lock", !hop.lock)}>
        {hop.lock ? <LockOpen /> : <Lock />}<span className="truncate">{lockLabel}</span>
      </ContextMenuItem>
      <ContextMenuItem disabled={!!a.locked || (!!m?.auto && !hop.auto)} onSelect={a.auto}><RefreshCw />{hop.auto ? T.menu_auto_on : T.menu_auto}</ContextMenuItem>
      {conflictsOf(m, hop.index).map((c) => (
        <ContextMenuItem key={c.port} onSelect={() => a.stopNode(c.port!)}><Power className="text-slow" />{T.stop_node(c.port!)}</ContextMenuItem>
      ))}
      <ContextMenuSeparator />
      <ContextMenuItem variant="destructive" disabled={!!a.locked || a.unitHop} onSelect={a.remove}><Trash2 />{T.menu_remove}</ContextMenuItem>
    </>
  );
}
