import { Ban, Minus, Plus, Trash2, Undo2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { api, useAct, useAppState } from "@/hooks";
import { useUi } from "@/store";
import { T } from "@/texts";
import type { BridgeInfo, Chain, Hop } from "@/types";
import { CountryChip, PingBadge } from "./bits";

/** Bridge of a service chain: Chain.bridge, or derived from hop 1 (pool / sets) when the backend has no field. */
export function bridgeOf(chain: Chain): BridgeInfo {
  if (chain.bridge) return chain.bridge;
  const h = chain.hops[0];
  const sets = h?.sets ?? [];
  const pool = h?.pool?.length ? h.pool : h ? [h.ref] : [];
  return { source: sets.length ? "sets" : "group", sets, sources: pool, excluded: [], pool, current: h?.ref ?? null };
}

/** The bridge menu of hop 1 of a service On-Bridge chain (chains_console bridge items). */
export function BridgePanel({ chain, hop, onDone }: { chain: Chain; hop: Hop; onDone?: () => void }) {
  const act = useAct();
  const { pickSets, ask } = useUi();
  const state = useAppState().data;
  const b = bridgeOf(chain);
  const nodeName = (sid: string | null) => state?.nodes.find((n) => n.id === sid)?.name ?? sid ?? "—";
  const nodeCc = (sid: string) => state?.nodes.find((n) => n.id === sid)?.country ?? null;
  const setName = (id: string) => state?.sets.find((s) => s.id === id)?.name ?? id;
  const own = chain.service_node ? nodeName(chain.service_node) : chain.name;
  const poolN = (c: unknown) => ((c as Chain)?.bridge?.pool ?? b.pool).length;

  const toGroup = () => act(() => api.bridgeSource(chain.id, "group"), (r) => T.bridge_source_group(own, poolN(r)));
  const toSets = () =>
    pickSets({
      title: T.bridge_mode_sets.replace("…", ""),
      hint: T.bridge_mode_sets_tip,
      initial: b.sets,
      min: 1,
      ok: T.save,
      onOk: (ids) => act(() => api.bridgeSource(chain.id, "sets", ids), (r) => T.bridge_source_sets(own, ids.map(setName).join(", "), poolN(r))),
    });
  const addSets = () =>
    pickSets({
      title: T.bridge_add_sets.replace("＋ ", "").replace("…", ""),
      initial: [],
      min: 1,
      allowed: state?.sets.filter((s) => !b.sets.includes(s.id)).map((s) => s.id),
      why: "уже в источнике",
      ok: "Добавить",
      onOk: (ids) => act(() => api.bridgeAddSets(chain.id, ids), (r) => T.bridge_source_sets(own, [...b.sets, ...ids].map(setName).join(", "), poolN(r))),
    });
  const removeSet = (id: string) => act(() => api.bridgeRemoveSet(chain.id, id), (r) => T.bridge_source_sets(own, b.sets.filter((x) => x !== id).map(setName).join(", "), poolN(r)));
  const exclude = (sid: string, on: boolean) =>
    act(() => api.bridgeExclude(chain.id, sid, on), (r) => (on ? T.bridge_excluded(nodeName(sid), poolN(r)) : T.bridge_included(nodeName(sid), poolN(r))));
  const drop = () => {
    onDone?.();
    ask({
      title: T.ask_bridge_drop(nodeName(b.current)),
      text: T.ask_bridge_drop_text,
      action: "Удалить мост",
      testid: "dlg-confirm-bridge-drop",
      onOk: () =>
        act(() => api.bridgeDrop(chain.id), (r) => {
          const d = (r as { dropped?: { old: string; new: string } })?.dropped;
          return d ? T.bridge_dropped(nodeName(d.old), nodeName(d.new)) : "Мост удалён";
        }),
    });
  };
  const all = [...new Set([...b.sources, ...b.excluded])];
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
          {b.sets.map((id) => (
            <div key={id} className="flex items-center gap-2 rounded px-2 py-1 text-[13px] hover:bg-accent/50">
              <span className="min-w-0 flex-1 truncate">⭐ {setName(id)}</span>
              <Tip text={b.sets.length <= 1 ? T.bridge_remove_set_last(setName(id)) : T.bridge_remove_set}>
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
          {all.map((sid) => {
            const ex = b.excluded.includes(sid);
            const cur = sid === b.current;
            return (
              <li key={sid} data-testid="bridge-item" className={cn("flex items-center gap-2 rounded px-2 py-1 text-[13px] hover:bg-accent/50", ex && "opacity-50")}>
                <CountryChip cc={nodeCc(sid)} />
                <span className={cn("min-w-0 flex-1 truncate", ex && "line-through")}>{nodeName(sid)}</span>
                {cur && <span className="text-[11px] text-primary">сейчас</span>}
                {ex ? (
                  <Tip text={T.bridge_include}><Button size="icon-xs" variant="ghost" data-testid="btn-bridge-include" onClick={() => void exclude(sid, false)}><Undo2 /></Button></Tip>
                ) : (
                  <Tip text={last ? T.bridge_exclude_last(nodeName(sid)) : T.bridge_exclude}>
                    <span><Button size="icon-xs" variant="ghost" data-testid="btn-bridge-exclude" disabled={last} onClick={() => void exclude(sid, true)}><Ban className="text-destructive" /></Button></span>
                  </Tip>
                )}
              </li>
            );
          })}
        </ul>
      </div>
      <Button size="xs" variant="destructive" data-testid="btn-bridge-drop" disabled={last || !b.current} onClick={drop} title={last ? T.bridge_drop_last : undefined}>
        <Trash2 />{last ? T.bridge_drop_last.replace("🗑 ", "") : T.bridge_drop_current(nodeName(b.current)).replace("🗑 ", "")}
      </Button>
    </div>
  );
}
