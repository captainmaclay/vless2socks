import { CopyPlus, Pencil, Play, Plus, Square, Trash2, Loader2, ShieldCheck, Layers } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { api, useAct, useAppState } from "@/hooks";
import { useUi } from "@/store";
import { T } from "@/texts";
import type { Chain } from "@/types";
import { CountryChip, STATE_TEXT, StateDot } from "./bits";

export function useChainActions() {
  const act = useAct();
  const ui = useUi();
  const nodes = useAppState().data?.nodes ?? [];
  return {
    start: (c: Chain) => act(() => api.start(c.id)),
    stop: (c: Chain) => act(() => api.stop(c.id)),
    check: (c: Chain) => act(() => api.check(c.id), `Проверка "${c.name}" запущена`),
    clone: (c: Chain) =>
      act(() => api.cloneChain(c.id), (r) => {
        const n = r as Chain;
        if (n?.id) ui.select(n.id);
        return T.copied(c.name, n?.name ?? "");
      }),
    remove: (c: Chain) => {
      const users = c.users?.length ? c.users : (c.apps ?? []).map((a) => a.label || a.sys);
      const node = c.service_node ? nodes.find((n) => n.id === c.service_node)?.name ?? c.service_node : "";
      ui.ask({
        title: c.service ? T.ask_delete_service(c.name) : T.ask_delete(c.name),
        text: c.service ? T.ask_delete_service_text(node) : users.length ? "Её используют приложения - из их порядка резерва она пропадёт:" : c.owner ? `Её используют: ${c.owner}. Из их порядка резерва она пропадёт.` : undefined,
        lines: c.service ? undefined : users,
        action: T.delete,
        testid: "dlg-confirm-chain-delete",
        onOk: () => act(() => api.deleteChain(c.id), `Цепочка "${c.name}" удалена`),
      });
    },
    rename: (c: Chain) => ui.openRename(c.id),
  };
}

export function ChainList({ chains }: { chains: Chain[] }) {
  const { selectedId, select, openPicker, selectMode } = useUi();
  const a = useChainActions();
  const sel = chains.find((c) => c.id === selectedId) ?? null;
  const running = sel && (sel.state === "up" || sel.state === "starting");
  return (
    <aside className="flex max-h-[45vh] min-h-0 w-full shrink-0 flex-col border-b bg-card/40 md:max-h-none md:w-[320px] md:border-r md:border-b-0">
      <div className="flex items-center gap-1 border-b px-3 py-2">
        <Button size="sm" data-testid="btn-new-chain" onClick={() => openPicker({ mode: "new" })}><Plus />{T.new_chain}</Button>
        <div className="ml-auto flex items-center gap-0.5">
          <Tip text={T.copy_tip}><Button size="icon-sm" variant="ghost" data-testid="btn-list-clone" disabled={!sel} onClick={() => sel && a.clone(sel)}><CopyPlus /></Button></Tip>
          <Tip text={T.rename}><Button size="icon-sm" variant="ghost" data-testid="btn-list-rename" disabled={!sel} onClick={() => sel && a.rename(sel)}><Pencil /></Button></Tip>
          <Tip text={running ? T.stop_tip : T.start_tip}>
            <Button size="icon-sm" variant="ghost" data-testid="btn-list-startstop" disabled={!sel} onClick={() => sel && (running ? a.stop(sel) : a.start(sel))}>
              {running ? <Square className="text-dead" /> : <Play className="text-ok" />}
            </Button>
          </Tip>
          <Tip text={T.delete_tip}><Button size="icon-sm" variant="ghost" data-testid="btn-list-delete" disabled={!sel} onClick={() => sel && a.remove(sel)}><Trash2 className="text-destructive" /></Button></Tip>
        </div>
      </div>
      {selectMode && <SelectBar chains={chains} />}
      <div className="min-h-0 flex-1 overflow-y-auto p-2">
        {chains.length === 0 && <p className="p-4 text-sm text-muted-foreground">{T.empty}</p>}
        <ul className="flex flex-col gap-1">
          {chains.map((c) => (
            <li key={c.id}>
              <ChainRow chain={c} active={c.id === selectedId} onClick={() => select(c.id)} />
            </li>
          ))}
        </ul>
      </div>
    </aside>
  );
}

/** "Выбор": actions over the checked chains (chains_console select mode). */
function SelectBar({ chains }: { chains: Chain[] }) {
  const { checked, setChecked } = useUi();
  const act = useAct();
  const maxSubs = useAppState().data?.meta?.max_subs ?? 2;
  const names = (ids: string[]) => ids.map((id) => chains.find((c) => c.id === id)?.name ?? id).join(", ");
  const sp = () => act(() => api.selectSystemProfile().then((r) => { setChecked(r.ids ?? []); return r; }), (r) => T.select_sp_done((r as { ids?: string[] })?.ids?.length ?? 0));
  const std = () =>
    act(() => api.selectStandard(checked), (r) => {
      const x = r as { ok: string[]; skip: string[]; fail: { id: string; reason: string }[] };
      const parts = [T.select_std_done(x.ok.length, checked.length)];
      if (x.ok.length) parts.push(`где: ${names(x.ok)}`);
      if (x.skip.length) parts.push(`уже включена: ${names(x.skip)}`);
      if (x.fail.length) parts.push(`нет: ${x.fail.map((f) => `${names([f.id])} (${f.reason})`).join("; ")}`);
      return parts.join(" · ");
    });
  return (
    <div data-testid="select-bar" className="flex flex-col gap-1.5 border-b bg-primary/5 px-3 py-2">
      <div className="flex items-center gap-2 text-xs">
        <span className="font-medium">{checked.length ? `Выбрано: ${checked.length}` : T.select_none}</span>
        <button className="ml-auto cursor-pointer text-muted-foreground hover:text-foreground" onClick={() => setChecked(chains.map((c) => c.id))}>все</button>
        <button className="cursor-pointer text-muted-foreground hover:text-foreground" onClick={() => setChecked([])}>снять</button>
      </div>
      <div className="flex flex-wrap gap-1">
        <Tip text={T.select_sp_tip}><Button size="xs" variant="outline" data-testid="btn-select-sp" onClick={() => void sp()}>{T.select_sp}</Button></Tip>
        <Tip text={T.select_std_tip(maxSubs + 1)}>
          <span><Button size="xs" variant="outline" data-testid="btn-select-std" disabled={!checked.length} onClick={() => void std()}><ShieldCheck />{T.select_std}</Button></span>
        </Tip>
      </div>
    </div>
  );
}

function ChainRow({ chain: c, active, onClick }: { chain: Chain; active: boolean; onClick: () => void }) {
  const a = useChainActions();
  const { selectMode, checked, toggleChecked } = useUi();
  const running = c.state === "up" || c.state === "starting";
  const subs = Math.max(0, (c.units?.length ?? 0) - 1);
  const isChecked = checked.includes(c.id);
  return (
    <div
      role="button"
      tabIndex={0}
      data-testid="chain-row"
      data-chain={c.id}
      onClick={onClick}
      onDoubleClick={() => a.rename(c)}
      onKeyDown={(e) => e.key === "Enter" && onClick()}
      className={cn(
        "group flex cursor-pointer flex-col gap-1 rounded-lg border border-transparent px-3 py-2.5 transition-colors outline-none hover:bg-accent/60 focus-visible:ring-2 focus-visible:ring-ring/40",
        active && "border-border bg-accent hover:bg-accent",
        selectMode && isChecked && "border-primary/50",
      )}
    >
      <div className="flex items-start gap-2">
        {selectMode && (
          <Tip text={T.select_card_tip}>
            <input
              type="checkbox"
              data-testid="chain-check"
              className="mt-[3px] size-3.5 shrink-0 cursor-pointer accent-[var(--primary)]"
              checked={isChecked}
              onClick={(e) => e.stopPropagation()}
              onChange={() => toggleChecked(c.id)}
            />
          </Tip>
        )}
        <StateDot state={c.state} className="mt-[5px]" />
        <span className="line-clamp-2 min-w-0 flex-1 text-[14px] leading-5 font-semibold break-words">{c.name}</span>
        <Tip text={running ? T.stop_tip : T.start_tip}>
          <button
            onClick={(e) => { e.stopPropagation(); if (running) a.stop(c); else a.start(c); }}
            className={cn(
              "flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-md opacity-0 transition-opacity group-hover:opacity-100 hover:bg-background/70",
              active && "opacity-100",
            )}
          >
            {c.state === "starting" ? <Loader2 className="size-3.5 animate-spin" /> : running ? <Square className="size-3.5 text-dead" /> : <Play className="size-3.5 text-ok" />}
          </button>
        </Tip>
      </div>
      <div className="flex items-center gap-2 pl-[18px] text-[12px] text-muted-foreground">
        <Tip text={c.local_socks ? T.port_tip(c.local_socks, c.local_http) : T.port_none_tip}>
          <span className="font-mono tabular">{c.local_socks ? `:${c.local_socks} / :${c.local_http}` : ":-"}</span>
        </Tip>
        <span className="text-border">|</span>
        <span>{c.hops.length} {c.hops.length === 1 ? "звено" : c.hops.length < 5 ? "звена" : "звеньев"}</span>
        {subs > 0 && (
          <Tip text={c.standard ? T.std_toggle_n(subs + 1) : T.units_head}>
            <span className={cn("inline-flex items-center gap-0.5", c.standard ? "text-ok" : "text-primary")}><Layers className="size-3" />+{subs}</span>
          </Tip>
        )}
        <span className="ml-auto">{STATE_TEXT[c.state ?? "unknown"]}</span>
      </div>
      <div className="flex h-[18px] items-center gap-1.5 pl-[18px] text-[12px]">
        <CountryChip cc={c.exit_country} />
        <span className={cn("truncate font-mono tabular", c.exit_ip ? "text-foreground/90" : "text-muted-foreground/60")}>{c.exit_ip ?? (c.state == null || c.state === "unknown" ? "—" : "выход не проверен")}</span>
        {c.service ? (
          <span className="ml-auto truncate text-[11px] text-peach">служебная · On-Bridge</span>
        ) : c.owner ? (
          <span className="ml-auto truncate text-[11px] text-muted-foreground">{T.owner(c.owner)}</span>
        ) : c.apps?.length ? (
          <span className="ml-auto truncate text-[11px] text-muted-foreground">{T.owner(c.apps[0].sys)}{c.apps.length > 1 ? ` +${c.apps.length - 1}` : ""}</span>
        ) : null}
      </div>
    </div>
  );
}
