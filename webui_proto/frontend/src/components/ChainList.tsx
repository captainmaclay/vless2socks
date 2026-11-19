import { CopyPlus, Pencil, Play, Plus, Square, Trash2, Loader2, ShieldCheck, Layers, Globe2, Settings, HeartHandshake } from "lucide-react";
import { memo } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { useQueryClient } from "@tanstack/react-query";
import { api, STATE_KEY, useAct, useAppState } from "@/hooks";
import { useUi } from "@/store";
import { T } from "@/texts";
import type { AppState, Chain, ReserveSlot, SystemTun } from "@/types";
import { CountryChip, STATE_TEXT, StateDot } from "./bits";
import { rcText, RsvChainPlaque, slotAlias, slotOf, useReserveChain } from "./ReserveChain";

export function useChainActions() {
  const act = useAct();
  // 19.11.2026 (CPU): read the store and the state at call time - a subscription here re-rendered every chain row
  // (memo) on each SSE "status"
  const qc = useQueryClient();
  return {
    start: (c: Chain) => act(() => api.start(c.id)),
    stop: (c: Chain) => act(() => api.stop(c.id)),
    check: (c: Chain) => act(() => api.check(c.id), `Проверка "${c.name}" запущена`),
    clone: (c: Chain) =>
      act(() => api.cloneChain(c.id), (r) => {
        const n = r as Chain;
        if (n?.id) useUi.getState().select(n.id);
        return T.copied(c.name, n?.name ?? "");
      }),
    remove: (c: Chain) => {
      const data = qc.getQueryData<AppState>(STATE_KEY);
      const nodes = data?.nodes ?? [];
      if (c.system_tun) { toast.error(T.systun_locked); return; }
      if (c.reserve_node) { toast.error(rcText(slotOf(c, data) || 1).locked); return; }
      const users = c.users?.length ? c.users : (c.apps ?? []).map((a) => a.label || a.sys);
      const node = c.service_node ? nodes.find((n) => n.id === c.service_node)?.name ?? c.service_node : "";
      useUi.getState().ask({
        title: c.service ? T.ask_delete_service(c.name) : T.ask_delete(c.name),
        text: c.service ? T.ask_delete_service_text(node) : users.length ? "Её используют приложения - из их порядка резерва она пропадёт:" : c.owner ? `Её используют: ${c.owner}. Из их порядка резерва она пропадёт.` : undefined,
        lines: c.service ? undefined : users,
        action: T.delete,
        testid: "dlg-confirm-chain-delete",
        onOk: () => act(() => api.deleteChain(c.id), `Цепочка "${c.name}" удалена`),
      });
    },
    rename: (c: Chain) => useUi.getState().openRename(c.id),
  };
}

/** The main node (System TUN) first, right after it "Резервный узел", then "Резервный узел 2", then the rest. */
export const sysTunFirst = (chains: Chain[], s?: AppState) => [
  ...chains.filter((c) => c.system_tun),
  ...chains.filter((c) => !c.system_tun && slotOf(c, s) === 1),
  ...chains.filter((c) => !c.system_tun && slotOf(c, s) === 2),
  ...chains.filter((c) => !c.system_tun && !c.reserve_node),
];
/** a chain that cannot be deleted: the main node, "Резервный узел", "Резервный узел 2" */
export const lockedOf = (c?: Chain | null, s?: AppState) => (c?.system_tun ? T.systun_locked : c?.reserve_node ? rcText(slotOf(c, s) || 1).locked : "");

export function ChainList({ chains: raw }: { chains: Chain[] }) {
  const { selectedId, select, openPicker, selectMode } = useUi();
  const a = useChainActions();
  const data = useAppState().data;
  const sysTun = data?.system_tun;
  const chains = sysTunFirst(raw, data);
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
          <Tip text={lockedOf(sel, data) || T.delete_tip}>
            <span><Button size="icon-sm" variant="ghost" data-testid="btn-list-delete" disabled={!sel || !!lockedOf(sel, data)} onClick={() => sel && a.remove(sel)}><Trash2 className="text-destructive" /></Button></span>
          </Tip>
        </div>
      </div>
      {selectMode && <SelectBar chains={chains} />}
      <div className="min-h-0 flex-1 overflow-y-auto p-2">
        {sysTun && !chains.some((c) => c.system_tun) && <SysTunPlaceholder st={sysTun} />}
        {chains.length === 0 && <p className="p-4 text-sm text-muted-foreground">{T.empty}</p>}
        <ul className="flex flex-col gap-1">
          {chains.map((c) => (
            <li key={c.id}>
              <ChainRow chain={c} slot={slotOf(c, data)} active={c.id === selectedId} onSelect={select} sysTun={c.system_tun ? sysTun : undefined} />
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
  const stdSubs = useAppState().data?.meta?.max_subs ?? 2;   // subs of the standard failover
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
        <Tip text={T.select_std_tip(stdSubs + 1)}>
          <span><Button size="xs" variant="outline" data-testid="btn-select-std" disabled={!checked.length} onClick={() => void std()}><ShieldCheck />{T.select_std}</Button></span>
        </Tip>
      </div>
    </div>
  );
}

/** The main node plaque: "Главный узел · TUN · :<port>", on / off, "∥ Резерв · вкл/выкл" (settings "parallel_nodes"
 * right after the main node), hop 1 now. */
export function SysTunPlaque({ st, chain, className }: { st?: SystemTun; chain?: Chain; className?: string }) {
  const port = st?.port ?? chain?.local_socks ?? 0;
  const on = !!st?.enabled;
  const cur = st?.current?.name ?? chain?.hops[0]?.label ?? "";
  return (
    <div data-testid="systun-plaque" data-enabled={on ? "1" : "0"} className={cn("flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 text-[11px]", className)}>
      <Tip text={T.systun_tip}>
        <span className="inline-flex items-center gap-1 rounded bg-primary/15 px-1.5 py-px font-semibold text-primary"><Globe2 className="size-3" />{T.systun_badge(port)}</span>
      </Tip>
      <span data-testid="systun-onoff" className={cn("rounded px-1 py-px font-medium", on ? "bg-ok/15 text-ok" : "bg-muted text-muted-foreground")}>{on ? T.systun_state_on : T.systun_state_off}</span>
      <RsvChip chain={chain} />
      <Rsv2Chip />
      {cur && <span data-testid="systun-current" className="truncate text-muted-foreground">{T.systun_now(cur)}</span>}
    </div>
  );
}

/** "∥ Резерв · вкл/выкл" next to the main node: settings "parallel_nodes" - a link to the chain "Резервный узел"
 * (off - ⚙, where it is switched on). */
function RsvChip({ chain }: { chain?: Chain }) {
  const { on, cid } = useReserveChain();
  const ui = useUi();
  const n = chain?.hops.reduce((s, h) => s + (h.parallel?.length ?? 0), 0) ?? 0;
  return (
    <Tip text={T.rsv_plaque_tip(on, n)}>
      <button data-testid="rsv-plaque" data-on={on ? "1" : "0"} data-chain={cid ?? undefined}
        onClick={(e) => { e.stopPropagation(); if (on) ui.select(cid ?? slotAlias(1)); else ui.openSettings(true); }}
        className={cn("cursor-pointer rounded px-1 py-px font-medium", on ? "bg-primary/10 text-primary" : "bg-muted text-muted-foreground")}>
        {T.rsv_plaque(on)}{n ? ` · ${n}` : ""}
      </button>
    </Tip>
  );
}

/** "‖ Резерв 2 · вкл/выкл" next to the main node - only while settings "reserve2" is on: a link to "Резервный узел 2". */
function Rsv2Chip() {
  const stored = !!useAppState().data?.reserve2?.enabled;
  const { on, cid } = useReserveChain(2);
  const ui = useUi();
  if (!stored) return null;
  return (
    <Tip text={T.rsv2_plaque_tip(on)}>
      <button data-testid="rsv2-plaque" data-on={on ? "1" : "0"} data-chain={cid ?? undefined}
        onClick={(e) => { e.stopPropagation(); if (on) ui.select(cid ?? slotAlias(2)); else ui.openSettings(true); }}
        className={cn("cursor-pointer rounded px-1 py-px font-medium", on ? "bg-primary/10 text-primary" : "bg-muted text-muted-foreground")}>
        {T.rsv2_plaque} · {on ? T.systun_state_on : T.systun_state_off}
      </button>
    </Tip>
  );
}

/** "донор" of a recipient (Chain.donors) / "отдан донором" of a chain whose proxy is lent (Chain.lent). */
function DonorChips({ c }: { c: Chain }) {
  const donors = c.donors ?? [];
  const lent = c.lent ?? [];
  if (!donors.length && !lent.length) return null;
  return (
    <>
      {donors.length > 0 && (
        <Tip text={T.chain_donor_tip(donors.map((d) => T.donor_badge(d.label, d.from_name)).join("; "))}>
          <span data-testid="chain-donor" data-count={donors.length} className="inline-flex shrink-0 items-center gap-0.5 rounded bg-peach/15 px-1 text-[11px] font-semibold text-peach">
            <HeartHandshake className="size-3" />{T.chain_donor(donors.length)}
          </span>
        </Tip>
      )}
      {lent.length > 0 && (
        <Tip text={T.chain_lent_tip(lent.map((l) => l.to_name).join(", "))}>
          <span data-testid="chain-lent" data-count={lent.length} className="inline-flex shrink-0 items-center gap-0.5 rounded bg-peach/10 px-1 text-[11px] text-peach">
            <HeartHandshake className="size-3" />{T.chain_lent}
          </span>
        </Tip>
      )}
    </>
  );
}

/** The main node before the core created its chain: a dim card with a link to the settings. */
function SysTunPlaceholder({ st }: { st: SystemTun }) {
  const openSettings = useUi((s) => s.openSettings);
  return (
    <div data-testid="systun-card" data-state="none" className="mb-1 flex flex-col gap-1.5 rounded-lg border border-dashed px-3 py-2.5 opacity-70">
      <SysTunPlaque st={st} />
      <p className="text-[12px] text-muted-foreground">{T.systun_none}</p>
      <div>
        <Button size="xs" variant="outline" data-testid="systun-open-settings" onClick={() => openSettings(true)}><Settings />{st.enabled ? T.systun_to_settings : T.systun_enable}</Button>
      </div>
    </div>
  );
}

/** 19.11.2026 (CPU): memo - an SSE "status" of one chain re-renders only that row (the cache keeps the other chains'
 * objects: structural sharing), not every row with its tooltips; the store is read by selectors for the same reason */
const ChainRow = memo(function ChainRow({ chain: c, slot, active, onSelect, sysTun }: { chain: Chain; slot: 0 | ReserveSlot; active: boolean; onSelect: (id: string) => void; sysTun?: SystemTun }) {
  const a = useChainActions();
  const selectMode = useUi((s) => s.selectMode);
  const isChecked = useUi((s) => s.checked.includes(c.id));
  const toggleChecked = useUi((s) => s.toggleChecked);
  const openSettings = useUi((s) => s.openSettings);
  const onClick = () => onSelect(c.id);
  const sysOff = !!c.system_tun && !sysTun?.enabled;
  const running = c.state === "up" || c.state === "starting";
  const subs = Math.max(0, (c.units?.length ?? 0) - 1);
  return (
    <div
      role="button"
      tabIndex={0}
      data-testid="chain-row"
      data-chain={c.id}
      data-systun={c.system_tun ? (sysOff ? "off" : "on") : undefined}
      data-reserve={slot ? String(slot) : undefined}
      data-state={c.state ?? "unknown"}
      onClick={onClick}
      onDoubleClick={() => a.rename(c)}
      onKeyDown={(e) => e.key === "Enter" && onClick()}
      className={cn(
        "group flex cursor-pointer flex-col gap-1 rounded-lg border border-transparent px-3 py-2.5 transition-colors outline-none hover:bg-accent/60 focus-visible:ring-2 focus-visible:ring-ring/40",
        active && "border-border bg-accent hover:bg-accent",
        selectMode && isChecked && "border-primary/50",
        (c.system_tun || c.reserve_node) && "border-primary/30 bg-primary/5",
        sysOff && "opacity-60",
      )}
    >
      {c.system_tun && <SysTunPlaque st={sysTun} chain={c} />}
      {slot > 0 && !c.system_tun && <RsvChainPlaque chain={c} slot={slot || 1} />}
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
        {c.tun_bypass && !c.system_tun && (
          <Tip text={`↗ ${T.bypass}: ${T.bypass_tip}`}><span data-testid="chain-direct" className="mt-0.5 shrink-0 rounded bg-peach/15 px-1 text-[11px] font-semibold text-peach">↗ {T.direct_badge}</span></Tip>
        )}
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
        <span className="ml-auto flex items-center gap-1"><DonorChips c={c} />{STATE_TEXT[c.state ?? "unknown"]}</span>
      </div>
      <div className="flex h-[18px] items-center gap-1.5 pl-[18px] text-[12px]">
        <CountryChip cc={c.exit_country} />
        <span className={cn("truncate font-mono tabular", c.exit_ip ? "text-foreground/90" : "text-muted-foreground/60")}>{c.exit_ip ?? (c.state == null || c.state === "unknown" ? "—" : "выход не проверен")}</span>
        {c.reserve_node ? (
          <span className="ml-auto truncate text-[11px] text-primary">{rcText(slot || 1).service}</span>
        ) : c.service ? (
          <span className="ml-auto truncate text-[11px] text-peach">служебная · On-Bridge</span>
        ) : c.owner ? (
          <span className="ml-auto truncate text-[11px] text-muted-foreground">{T.owner(c.owner)}</span>
        ) : c.apps?.length ? (
          <span className="ml-auto truncate text-[11px] text-muted-foreground">{T.owner(c.apps[0].sys)}{c.apps.length > 1 ? ` +${c.apps.length - 1}` : ""}</span>
        ) : null}
      </div>
      {sysOff && (
        <div className="pl-[18px]">
          <Button size="xs" variant="outline" data-testid="systun-open-settings" onClick={(e) => { e.stopPropagation(); openSettings(true); }}><Settings />{T.systun_enable}</Button>
        </div>
      )}
    </div>
  );
});
