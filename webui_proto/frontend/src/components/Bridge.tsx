import { Ban, Check, Minus, Plus, ShieldCheck, Trash2, Undo2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { api, useAct, useAppState } from "@/hooks";
import { scoped } from "@/api";
import { useUi } from "@/store";
import { T } from "@/texts";
import { MAIN2_SID, MAIN_SID, RESERVE2_SID, RESERVE_SID, type Chain, type Hop } from "@/types";
import { CountryChip, PingBadge } from "./bits";

export { MAIN2_SID };
export const isCarrierRef = (ref?: string | null) =>
  ref === MAIN_SID || ref === MAIN2_SID || ref === RESERVE_SID || ref === RESERVE2_SID;
export const isCarrierHop = (hop?: Hop | null) => !!hop && (!!hop.carrier || isCarrierRef(hop.ref));

export const CARRIER_OPTIONS = [
  { ref: MAIN_SID, label: "Главный узел (TUN)", short: "Главный узел", badge: "TUN", testid: "bridge-carrier-main" },
  { ref: MAIN2_SID, label: "Главный узел 2 (TUN)", short: "Главный 2", badge: "TUN 2", testid: "bridge-carrier-main2" },
  { ref: RESERVE_SID, label: "Резервный узел", short: "Резервный узел", badge: "‖ Резерв", testid: "bridge-carrier-reserve" },
  { ref: RESERVE2_SID, label: "Резервный узел 2", short: "Резервный узел 2", badge: "‖ Резерв 2", testid: "bridge-carrier-reserve2" },
] as const;

/** The bridge view the panel renders: every id is a string, every name resolved. */
export interface BridgeView {
  source: "group" | "sets";
  sets: { id: string; name: string }[];
  /** the bridges of the source plus the excluded ones */
  items: { sid: string; name: string; excluded: boolean; exclude_problem: string | null }[];
  excluded: string[];
  pool: string[];
  current: string | null;
  currentName: string | null;
  drop_problem: string | null;
  remove_set_problem: string | null;
}

type Named = { id?: unknown; sid?: unknown; name?: unknown };
const str = (x: unknown): string => (x == null ? "" : typeof x === "string" ? x : String(x));
/** An id from a bare string or a `{id|sid, name}` object (server.bridge_json sends objects). */
const idOf = (x: unknown): string => (x && typeof x === "object" ? str((x as Named).sid ?? (x as Named).id) : str(x));
const nameOf = (x: unknown): string | null => (x && typeof x === "object" && (x as Named).name != null ? str((x as Named).name) : null);
const arr = (x: unknown): unknown[] => (Array.isArray(x) ? x : []);

/** Bridge of a service chain: Chain.bridge (objects as API.md, or bare ids), or derived from hop 1 (pool / sets)
 *  when the backend has no field. Never returns an object where the panel renders text. */
export function bridgeOf(chain: Chain, nodeName: (sid: string) => string = (s) => s, setName: (id: string) => string = (s) => s): BridgeView {
  const raw = chain.bridge as unknown as Record<string, unknown> | null | undefined;
  const h = chain.hops[0];
  if (!raw || typeof raw !== "object") {
    const sets = (h?.sets ?? []).map(String);
    const pool = h?.pool?.length ? h.pool.map(String) : h ? [h.ref] : [];
    return {
      source: sets.length ? "sets" : "group",
      sets: sets.map((id) => ({ id, name: setName(id) })),
      items: pool.map((sid) => ({ sid, name: nodeName(sid), excluded: false, exclude_problem: null })),
      excluded: [], pool, current: h?.ref ?? null, currentName: h?.ref ? nodeName(h.ref) : null,
      drop_problem: null, remove_set_problem: null,
    };
  }
  const excluded = arr(raw.excluded).map(idOf).filter(Boolean);
  const pool = arr(raw.pool).map(idOf).filter(Boolean);
  const sets = arr(raw.sets).map((x) => { const id = idOf(x); return { id, name: nameOf(x) ?? setName(id) }; }).filter((x) => x.id);
  const items: BridgeView["items"] = [];
  const seen = new Set<string>();
  for (const x of [...arr(raw.sources), ...excluded]) {
    const sid = idOf(x);
    if (!sid || seen.has(sid)) continue;
    seen.add(sid);
    const o = x && typeof x === "object" ? (x as Record<string, unknown>) : {};
    items.push({
      sid,
      name: nameOf(x) ?? nodeName(sid),
      excluded: typeof o.excluded === "boolean" ? o.excluded : excluded.includes(sid),
      exclude_problem: o.exclude_problem ? str(o.exclude_problem) : null,
    });
  }
  const cur = raw.current;
  const current = cur ? idOf(cur) || null : null;
  return {
    source: raw.source === "sets" ? "sets" : "group",
    sets, items, excluded, pool, current,
    currentName: current ? nameOf(cur) ?? nodeName(current) : null,
    drop_problem: raw.drop_problem ? str(raw.drop_problem) : null,
    remove_set_problem: raw.remove_set_problem ? str(raw.remove_set_problem) : null,
  };
}

/** The bridge menu of hop 1 of a service On-Bridge chain (chains_console bridge items). */
export function BridgePanel({ chain, hop, onDone, inContextMenu }: { chain: Chain; hop: Hop; onDone?: () => void; inContextMenu?: boolean }) {
  const act = useAct();
  const { pickSets, ask } = useUi();
  const state = useAppState().data;
  const nodeName = (sid: string | null) => state?.nodes.find((n) => n.id === sid)?.name ?? sid ?? "—";
  const nodeCc = (sid: string) => state?.nodes.find((n) => n.id === sid)?.country ?? null;
  const setName = (id: string) => state?.sets.find((s) => s.id === id)?.name ?? id;
  const own = chain.service_node ? nodeName(chain.service_node) : chain.name;
  const bridgeless = !!chain.bridgeless || isCarrierHop(hop);

  if (bridgeless) {
    const carrierRef = hop.carrier || (isCarrierRef(hop.ref) ? hop.ref : MAIN_SID);
    const curOpt = CARRIER_OPTIONS.find((o) => o.ref === carrierRef) ?? CARRIER_OPTIONS[0];
    const switchCarrier = (ref: string, label: string) => {
      if (ref === carrierRef) return;
      onDone?.();
      void act(
        () => api.replaceHop(chain.id, 0, { kind: "proxy", ref }),
        (r) => T.bridge_carrier_switched((r as Chain)?.hops?.[0]?.label ?? label),
      );
    };
    const restore = () => {
      onDone?.();
      void act(
        () => api.restoreBridge(chain.id),
        (r) => T.bridge_restored((r as Chain)?.hops?.[0]?.label ?? ""),
      );
    };
    return (
      <div data-testid="bridge-panel" data-bridgeless="1" className="flex flex-col gap-3">
        <div className="flex items-start gap-2">
          <span className="flex shrink-0 items-center gap-0.5 rounded bg-primary/15 px-1.5 py-0.5 text-[10px] font-bold text-primary">
            {(carrierRef === MAIN_SID || carrierRef === MAIN2_SID) && <ShieldCheck className="size-3" />}
            {curOpt.badge}
          </span>
          <div className="min-w-0 flex-1">
            <div className="truncate text-sm font-semibold" title={hop.label || curOpt.label}>
              {hop.label || curOpt.label}
              {hop.port ? <span className="ml-1.5 font-mono text-xs font-normal text-muted-foreground">:{hop.port}</span> : null}
            </div>
            <div className="text-xs text-muted-foreground">{T.bridge_carrier_head} · {T.service(own)}</div>
          </div>
          <PingBadge status={hop.status} ms={hop.ping_ms} />
        </div>
        <p className="rounded-md bg-primary/5 px-2.5 py-2 text-xs leading-snug text-muted-foreground">{T.bridgeless_tip}</p>
        <div className="flex flex-col gap-1">
          <span className="text-xs text-muted-foreground">Переключить несущий узел</span>
          <div className="grid grid-cols-1 gap-1 rounded-md border bg-card/60 p-1 text-[13px]">
            {CARRIER_OPTIONS.map((opt) => {
              const active = opt.ref === carrierRef;
              return (
                <button
                  key={opt.ref}
                  type="button"
                  data-testid={opt.testid}
                  data-carrier={opt.ref}
                  data-active={active ? "1" : "0"}
                  onClick={() => switchCarrier(opt.ref, opt.label)}
                  className={cn(
                    "flex cursor-pointer items-center gap-2 rounded px-2 py-1.5 text-left hover:bg-accent",
                    active && "bg-primary/10 font-medium text-primary",
                  )}
                >
                  <span className="flex w-4 items-center justify-center">{active ? <Check className="size-3.5" /> : "○"}</span>
                  <span className="flex-1 truncate">{opt.label}</span>
                  <span className="rounded bg-primary/10 px-1 py-px text-[10px] font-semibold text-primary">{opt.badge}</span>
                </button>
              );
            })}
          </div>
        </div>
        <Button size="xs" variant="outline" data-testid="bridge-restore" onClick={restore}>
          <Undo2 />{T.bridge_restore}
        </Button>
      </div>
    );
  }

  const b = bridgeOf(chain, nodeName, setName);
  const setIds = b.sets.map((s) => s.id);
  const poolN = (c: unknown) => ((c as Chain)?.bridge?.pool ?? b.pool).length;

  const toGroup = () => act(() => api.bridgeSource(scoped(chain), "group"), (r) => T.bridge_source_group(own, poolN(r)));
  const toSets = () =>
    pickSets({
      title: T.bridge_mode_sets.replace("…", ""),
      hint: T.bridge_mode_sets_tip,
      initial: setIds,
      min: 1,
      ok: T.save,
      onOk: (ids) => act(() => api.bridgeSource(scoped(chain), "sets", ids), (r) => T.bridge_source_sets(own, ids.map(setName).join(", "), poolN(r))),
    });
  const addSets = () =>
    pickSets({
      title: T.bridge_add_sets.replace("＋ ", "").replace("…", ""),
      initial: [],
      min: 1,
      allowed: state?.sets.filter((s) => !setIds.includes(s.id)).map((s) => s.id),
      why: "уже в источнике",
      ok: "Добавить",
      onOk: (ids) => act(() => api.bridgeAddSets(scoped(chain), ids), (r) => T.bridge_source_sets(own, [...setIds, ...ids].map(setName).join(", "), poolN(r))),
    });
  const removeSet = (id: string) => act(() => api.bridgeRemoveSet(scoped(chain), id), (r) => T.bridge_source_sets(own, setIds.filter((x) => x !== id).map(setName).join(", "), poolN(r)));
  const exclude = (sid: string, on: boolean) =>
    act(() => api.bridgeExclude(scoped(chain), sid, on), (r) => (on ? T.bridge_excluded(nodeName(sid), poolN(r)) : T.bridge_included(nodeName(sid), poolN(r))));
  const drop = () => {
    onDone?.();
    ask({
      title: T.ask_bridge_drop(b.currentName ?? "—"),
      text: T.ask_bridge_drop_text,
      action: "Удалить мост",
      testid: "dlg-confirm-bridge-drop",
      onOk: () =>
        act(() => api.bridgeDrop(scoped(chain)), (r) => {
          const d = (r as { dropped?: { old: string; new: string } })?.dropped;
          return d ? T.bridge_dropped(nodeName(d.old), nodeName(d.new)) : "Мост удалён";
        }),
    });
  };
  const last = b.pool.length <= 1;

  return (
    <div data-testid="bridge-panel" className="flex flex-col gap-3">
      <div className="flex items-start gap-2">
        <span className="rounded bg-primary px-1.5 py-0.5 text-[10px] font-bold text-primary-foreground">bridge1</span>
        <div className="min-w-0 flex-1">
          <div className="truncate text-sm font-semibold" title={hop.label}>{hop.label}</div>
          <div className="text-xs text-muted-foreground">{T.bridge_head} · {T.service(own)}</div>
        </div>
        <PingBadge status={hop.status} ms={hop.ping_ms} />
      </div>
      <div className="grid grid-cols-1 gap-1 rounded-md border bg-card/60 p-1 text-[13px]">
        <Tip text={T.bridge_mode_group_tip} side="left">
          <button data-testid="btn-bridge-group" onClick={() => b.source !== "group" && void toGroup()} className={cn("flex cursor-pointer items-center gap-2 rounded px-2 py-1.5 text-left hover:bg-accent", b.source === "group" && "bg-primary/10 text-primary")}>
            <span className="w-3">{b.source === "group" ? "●" : "○"}</span>{T.bridge_mode_group}
          </button>
        </Tip>
        <Tip text={T.bridge_mode_sets_tip} side="left">
          <button data-testid="btn-bridge-sets" onClick={toSets} className={cn("flex cursor-pointer items-center gap-2 rounded px-2 py-1.5 text-left hover:bg-accent", b.source === "sets" && "bg-primary/10 text-primary")}>
            <span className="w-3">{b.source === "sets" ? "●" : "○"}</span>{T.bridge_mode_sets}
          </button>
        </Tip>
      </div>
      {b.source === "sets" ? (
        <div className="flex flex-col gap-1">
          <div className="flex items-center justify-between text-xs text-muted-foreground">
            <span>Наборы</span>
            <Button size="xs" variant="ghost" data-testid="btn-bridge-add-sets" onClick={addSets}><Plus />{T.bridge_add_sets.replace("＋ ", "")}</Button>
          </div>
          {b.sets.map(({ id, name }) => (
            <div key={id} className="flex items-center gap-2 rounded px-2 py-1 text-[13px] hover:bg-accent/50">
              <span className="min-w-0 flex-1 truncate">⭐ {name}</span>
              <Tip text={b.sets.length <= 1 ? T.bridge_remove_set_last(name) : T.bridge_remove_set}>
                <span>
                  <Button size="icon-xs" variant="ghost" data-testid="btn-bridge-remove-set" disabled={b.sets.length <= 1} onClick={() => void removeSet(id)}><Minus /></Button>
                </span>
              </Tip>
            </div>
          ))}
        </div>
      ) : (
        <p className="text-xs text-muted-foreground">{T.bridge_sets_only}</p>
      )}
      <div className="flex flex-col gap-0.5">
        <span className="text-xs text-muted-foreground">Мосты пула: {b.pool.length}</span>
        <ul className="max-h-[180px] overflow-y-auto">
          {b.items.map(({ sid, name, excluded: ex, exclude_problem }) => {
            const cur = sid === b.current;
            const noEx = last || !!exclude_problem;
            return (
              <li key={sid} data-testid="bridge-item" className={cn("flex items-center gap-2 rounded px-2 py-1 text-[13px] hover:bg-accent/50", ex && "opacity-50")}>
                <CountryChip cc={nodeCc(sid)} />
                <span className={cn("min-w-0 flex-1 truncate", ex && "line-through")}>{name}</span>
                {cur && <span className="text-[11px] text-primary">сейчас</span>}
                {ex ? (
                  <Tip text={T.bridge_include}><Button size="icon-xs" variant="ghost" data-testid="btn-bridge-include" onClick={() => void exclude(sid, false)}><Undo2 /></Button></Tip>
                ) : (
                  <Tip text={noEx ? T.bridge_exclude_last(name) : T.bridge_exclude}>
                    <span><Button size="icon-xs" variant="ghost" data-testid="btn-bridge-exclude" disabled={noEx} onClick={() => void exclude(sid, true)}><Ban className="text-destructive" /></Button></span>
                  </Tip>
                )}
              </li>
            );
          })}
        </ul>
      </div>
      <Button size="xs" variant="destructive" data-testid="btn-bridge-drop" disabled={last || !b.current || !!b.drop_problem} onClick={drop} title={last ? T.bridge_drop_last : undefined}>
        <Trash2 />{last ? T.bridge_drop_last.replace("🗑 ", "") : T.bridge_drop_current(b.currentName ?? "—").replace("🗑 ", "")}
      </Button>
      {!inContextMenu && (
        <div className="flex flex-col gap-1.5 border-t pt-2.5">
          <Tip text={T.bridge_remove_tip} side="left">
            <Button
              size="xs"
              variant="outline"
              data-testid="bridge-remove"
              onClick={() => {
                onDone?.();
                void act(
                  () => api.deleteHop(chain.id, 0),
                  (r) => T.bridge_removed((r as Chain)?.hops?.[0]?.label ?? "Главный / Резерв"),
                );
              }}
            >
              <Trash2 />{T.bridge_remove}
            </Button>
          </Tip>
          <p className="text-[11px] leading-snug text-muted-foreground">{T.bridge_remove_tip}</p>
        </div>
      )}
    </div>
  );
}
