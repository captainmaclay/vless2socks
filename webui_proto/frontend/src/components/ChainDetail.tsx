import { useEffect, useState } from "react";
import { Check, Compass, Copy, CopyPlus, Globe, Layers, Link2, Loader2, MoreHorizontal, Pencil, Play, Plus, RotateCcw, RotateCw, Settings, ShieldCheck, Square, Trash2, TriangleAlert, AppWindow } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Switch } from "@/components/ui/switch";
import { Tip } from "@/components/ui/tooltip";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { DropdownMenu, DropdownMenuCheckboxItem, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";
import { api, useAct, useAppState } from "@/hooks";
import { useUi } from "@/store";
import { protoTitle, roleOf, T } from "@/texts";
import type { Chain, Hop } from "@/types";
import { CountryChip, hasExitNode, HopFlags, nestedOf, PingBadge, STATE_TEXT, StateDot, statusText } from "./bits";
import { ChainGraph } from "./ChainGraph";
import { HopPanel, NextSetNodeButton } from "./HopMenu";
import { lockedOf, mainSlotOf, SysTunPlaque, useChainActions } from "./ChainList";
import { MainTunModeBlock, ReserveModeBlock } from "./MainTunModeBlock";
import { ReserveBlock, ReserveStrip, RsvChainPlaque, slotOf } from "./ReserveChain";
import { useGlobe } from "./globe";
import { UnitBanner, UnitsPanel, useUnitScreen } from "./Units";

function useCheckedAt(chain: Chain) {
  const [at, setAt] = useState<string>("");
  const sig = chain.hops.map((h) => h.ping_ms).join(",");
  useEffect(() => {
    if (chain.state === "up") setAt(new Date().toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit", second: "2-digit" }));
  }, [sig, chain.state]);
  if (chain.checked_at !== undefined) return chain.checked_at ?? "";
  return chain.state === "up" ? at : "";
}

export function ChainDetail({ chain }: { chain: Chain }) {
  const a = useChainActions();
  const act = useAct();
  const ui = useUi();
  const data = useAppState().data;
  const [chainSettingsOpen, setChainSettingsOpen] = useState(false);
  /** subs added by "Стандартная отказоустойчивость" (meta.max_subs = STANDARD_UNITS - 1); "＋ Сабцепочка" has no limit */
  const stdSubs = data?.meta?.max_subs ?? 2;
  const nodes = data?.nodes ?? [];
  /** "Резервный узел" (1) / "Резервный узел 2" (2) / an ordinary chain (0) */
  const slot = slotOf(chain, data);
  const running = chain.state === "up" || chain.state === "starting";
  const at = useCheckedAt(chain);
  const scr = useUnitScreen(chain);              // a sub-chain picked in the units panel: its scheme + hop 1
  const total = chain.ping_ms ?? chain.hops.reduce((s, h) => s + (h.ping_ms ?? 0), 0);
  // a dead hop whose level a reserve carries now (priority failover) does not break the chain
  const anyDead = chain.hops.some((h) => h.status === "dead" && !((h.par_carrier ?? 0) > 0));
  const totalOk = chain.state === "up" && !anyDead;
  const nApps = chain.apps?.length ?? 0;
  const units = chain.units ?? [];
  /** the chain runs as a front + units (chains_watcher: a chain with sub-chains) - the duplication through the VPS acts
   * only then; a mode left on is still shown (to switch it off) */
  const hasSubs = chain.has_subchains ?? units.length > 0;
  /** 2 toggles ("Through Главный TUN" + "Параллельный Главный узел") on every chain except the main node itself,
   * always visible even when System TUN is off (turning either on auto-enables Main Node & TUN and starts the chain) */
  const parAllowed = !chain.system_tun;
  const throughOn = chain.through_main ?? (!!data?.system_tun?.enabled && !chain.tun_bypass && !chain.parallel_main);
  const throughBlockers = chain.through_main_blockers ?? [];
  const nodeMode = hasExitNode(chain);
  const route = chain.par_route ?? null;
  const parDefault = !!chain.service && chain.parallel_main_source === "default";
  const toggleThroughMain = (v: boolean) =>
    void act(
      () => api.setThroughMain(chain.id, v),
      (r) => {
        const auto = (r as Chain | undefined)?.automation;
        if (auto?.warnings?.length) toast.warning(auto.warnings.join("; "));
        if (!v) return T.through_main_off(chain.name);
        return auto?.actions?.length ? T.through_main_on_actions(chain.name, auto.actions) : T.through_main_on(chain.name);
      },
    );
  const toggleParallelMain = (v: boolean) =>
    void act(
      () => api.setParallelMain(chain.id, v),
      (r) => {
        const auto = (r as Chain | undefined)?.automation;
        if (auto?.warnings?.length) toast.warning(auto.warnings.join("; "));
        if (!v) return T.par_off(chain.name);
        return auto?.actions?.length ? T.par_on_actions(chain.name, auto.actions) : T.par_on(chain.name);
      },
    );
  const dup = chain.dup_vps;
  const showDup = !!chain.service && !chain.system_tun && !!dup && (hasSubs || dup.enabled);
  const dupBlocked = !!dup && !dup.ready && !dup.enabled;
  const mslot = mainSlotOf(chain, data);
  const sysTun = mslot > 0 ? data?.system_tun : undefined;
  const sysOff = mslot === 2 ? !sysTun?.main2_enabled : mslot === 1 ? !sysTun?.enabled : false;
  const main2On = !!data?.system_tun?.main2_enabled;
  const isTunRole = mslot > 0 && (data?.system_tun?.tun_slot ?? 1) === mslot;
  const isChainsRole = mslot > 0 && (data?.system_tun?.chains_slot ?? 1) === mslot;
  const serviceNode = chain.service_node ? nodes.find((n) => n.id === chain.service_node)?.name ?? chain.service_node : "";
  const addSub = () =>
    act(() => api.addSub(chain.id), (r) => {
      const c = r as Chain;
      const u = c?.units?.filter((x) => !x.main).at(-1);
      return T.sub_added(u?.bridge ?? u?.ref ?? "");
    });
  const standard = (on: boolean) => {
    if (on) return act(() => api.setStandard(chain.id, true), (r) => T.std_on(chain.name, Math.max(0, ((r as Chain)?.units?.length ?? 1) - 1)));
    ui.ask({
      title: T.ask_std_off(chain.name),
      action: "Удалить сабцепочки",
      testid: "dlg-confirm-std-off",
      onOk: () => act(() => api.setStandard(chain.id, false), T.std_off(chain.name)),
    });
  };
  const stateLabel =
    chain.state === "up" ? (anyDead ? T.fail : T.ok)
      : chain.state === "starting" ? T.starting
        : chain.state === "down" ? T.stopped
          : chain.state === "error" ? T.error : "—";

  return (
    <section data-testid="chain-detail" className="flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto">
      {/* header */}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b px-5 py-3">
        <StateDot state={chain.state} className="size-3" />
        <div className="min-w-0 flex-1 basis-[240px]">
          <Tip text={T.rename_tip.replace("{id}", chain.id)}>
            <h2 data-testid="chain-title" onDoubleClick={() => a.rename(chain)} className="cursor-text text-lg leading-6 font-semibold break-words">{chain.name}</h2>
          </Tip>
          <div className="flex flex-wrap items-center gap-x-2 text-xs text-muted-foreground">
            <span className="font-mono">{chain.id}</span>
            <span>·</span>
            <span>{STATE_TEXT[chain.state ?? "unknown"]}</span>
            {chain.owner && (<><span>·</span><span>{T.owner(chain.owner)}</span></>)}
            {chain.service && !chain.system_tun && !chain.reserve_node && (<><span>·</span><Tip text={T.service_tip}><span className="text-peach">{T.service(serviceNode)}</span></Tip></>)}
            {chain.topology_mode_label && (
              <>
                <span>·</span>
                <span data-testid="chain-detail-topology-mode" data-mode={chain.topology_mode ?? undefined} className="rounded bg-primary/10 px-1.5 py-px font-medium text-primary">
                  {chain.topology_mode_label}
                </span>
              </>
            )}
            {chain.bridgeless && (<><span>·</span><Tip text={T.bridgeless_tip}><span data-testid="chain-detail-bridgeless" className="rounded bg-primary/15 px-1.5 py-px font-medium text-primary">{T.bridgeless_badge}</span></Tip></>)}
            {chain.standard && (<><span>·</span><span className="text-ok">{T.std_toggle_n(units.length || stdSubs + 1)}</span></>)}
            {chain.tun_bypass && !chain.system_tun && !(chain.bridgeless && (chain.hops[0]?.carrier ?? chain.hops[0]?.ref) === "@main") && (<><span>·</span><Tip text={T.bypass_tip}><span data-testid="chain-detail-direct" className="text-peach">↗ {T.bypass}{data?.system_tun?.enabled ? "" : ` (${T.bypass_off_note})`}</span></Tip></>)}
            {chain.allow_ru_by && (<><span>·</span><Tip text={T.chain_allow_ru_by_badge_tip}><span data-testid="chain-detail-allow-ru-by" className="text-peach">{T.chain_allow_ru_by_badge}</span></Tip></>)}
            {chain.telegram_proxy && (<><span>·</span><Tip text={T.tg_proxy_tip}><span data-testid="chain-detail-tg" className="font-medium text-primary">{T.tg_proxy_badge}</span></Tip></>)}
          </div>
          {chain.system_tun && <SysTunPlaque st={sysTun} chain={chain} className="mt-1" />}
          {slot > 0 && !chain.system_tun && <RsvChainPlaque chain={chain} slot={slot || 1} className="mt-1" />}
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {running ? (
            <Tip text={T.stop_tip}>
              <Button size="sm" variant="destructive" data-testid="btn-stop" onClick={() => a.stop(chain)}>
                {chain.state === "starting" ? <Loader2 className="animate-spin" /> : <Square />}{T.stop}
              </Button>
            </Tip>
          ) : (
            <Tip text={T.start_tip}><Button size="sm" variant="success" data-testid="btn-start" onClick={() => a.start(chain)}><Play />{T.start}</Button></Tip>
          )}
          <Tip text={T.auto_tip}>
            <label className="flex h-8 cursor-pointer items-center gap-2 rounded-md border bg-card px-2.5 text-[13px]">
              <Switch data-testid="switch-auto" checked={chain.enabled} onCheckedChange={(v) => act(() => api.setEnabled(chain.id, v), v ? "авто: держать поднятой" : "авто выключено")} />
              {T.auto}
            </label>
          </Tip>
          {mslot > 0 && main2On && (() => {
            const slotVal: 1 | 2 = mslot === 2 ? 2 : 1;
            return (
              <>
                <Button
                  size="sm"
                  variant={isTunRole ? "secondary" : "outline"}
                  data-testid="btn-main-set-tun"
                  data-active={isTunRole ? "1" : "0"}
                  disabled={isTunRole}
                  onClick={() => void act(() => api.putSystemTun({ tun_slot: slotVal }), T.systun_role_tun_set(slotVal))}
                >
                  {isTunRole && <Check className="text-ok" />}
                  {isTunRole ? T.systun_role_tun_active : T.systun_btn_set_tun}
                </Button>
                <Button
                  size="sm"
                  variant={isChainsRole ? "secondary" : "outline"}
                  data-testid="btn-main-set-chains"
                  data-active={isChainsRole ? "1" : "0"}
                  disabled={isChainsRole}
                  onClick={() => void act(() => api.putSystemTun({ chains_slot: slotVal }), T.systun_role_chains_set(slotVal))}
                >
                  {isChainsRole && <Check className="text-ok" />}
                  {isChainsRole ? T.systun_role_chains_active : T.systun_btn_set_chains}
                </Button>
              </>
            );
          })()}
          {parAllowed && (
            <Tip text={T.through_main_tip}>
              <label data-testid="through-main" data-on={throughOn ? "1" : "0"}
                className="flex h-8 cursor-pointer items-center gap-2 rounded-md border bg-card px-2.5 text-[13px]">
                <Switch data-testid="switch-through-main" checked={throughOn} onCheckedChange={toggleThroughMain} />
                {T.through_main}
                {throughOn && throughBlockers.length > 0 && (
                  <Tip text={throughBlockers.map((b) => b.text).join("; ")}>
                    <span data-testid="through-main-warn" className="inline-flex items-center text-slow">
                      <TriangleAlert className="size-3.5" />
                    </span>
                  </Tip>
                )}
              </label>
            </Tip>
          )}
          {parAllowed && (
            <Tip text={T.par_tip}>
              <label data-testid="parallel-main" data-on={chain.parallel_main ? "1" : "0"}
                className="flex h-8 cursor-pointer items-center gap-2 rounded-md border bg-card px-2.5 text-[13px]">
                <Switch data-testid="switch-parallel-main" checked={!!chain.parallel_main} onCheckedChange={toggleParallelMain} />
                {T.par_mode}
                {parDefault && (
                  <Tip text={T.par_src_default_tip}>
                    <span data-testid="parallel-main-default" className="text-[11px] text-muted-foreground">{T.par_src_default}</span>
                  </Tip>
                )}
                {!!chain.parallel_main && nodeMode && route && (
                  <Tip text={route.parallel ? T.par_route_tip(route.name) : T.par_route_off_tip(route.name)}>
                    <span data-testid="parallel-main-route" data-route={route.id} data-on={route.parallel ? "1" : "0"}
                      className="text-[11px] text-muted-foreground">{route.parallel ? T.par_route : T.par_route_off}</span>
                  </Tip>
                )}
              </label>
            </Tip>
          )}
          {parAllowed && chain.service && chain.parallel_main_source === "chain" && (
            <Tip text={T.par_reset_tip}>
              <Button size="icon-sm" variant="outline" data-testid="btn-parallel-reset" aria-label={T.par_reset}
                onClick={() => void act(() => api.setParallelMain(chain.id, null), T.par_reset_done(chain.name))}><RotateCcw /></Button>
            </Tip>
          )}
          {/* "Резервный узел" right after "Главный ∥ мост" (settings "parallel_nodes", as the main node switch) */}
          <RsvModeBox chain={chain} />
          {showDup && dup && <DupVpsBox chain={chain} dup={dup} blocked={dupBlocked}
            onToggle={(v) => void act(() => api.setDupVps(chain.id, v), v ? T.dup_on(chain.name) : T.dup_off(chain.name))} />}
          <Tip text={T.check_tip}><Button size="icon-sm" variant="outline" data-testid="btn-check" onClick={() => a.check(chain)}><RotateCw /></Button></Tip>
          <Tip text={T.chrome_tip}><Button size="sm" variant="outline" data-testid="btn-chrome" onClick={() => act(() => api.chrome(chain.id), `Chrome цепочки ${chain.name}: проверка IP…`)}><Compass />{T.chrome}</Button></Tip>
          <Tip text={T.copy_tip}><Button size="sm" variant="outline" data-testid="btn-clone" onClick={() => a.clone(chain)}><CopyPlus />{T.copy}</Button></Tip>
          <Tip text={T.capps_btn_tip}>
            <Button size="sm" variant="outline" data-testid="btn-apps" onClick={() => ui.openApps(chain.id)}><AppWindow />{nApps ? `App.exe · ${nApps}` : "App.exe"}</Button>
          </Tip>
          <Tip text={T.chain_settings_tip}>
            <Button size="icon-sm" variant={chain.allow_ru_by ? "secondary" : "outline"} data-testid="btn-chain-settings"
              aria-label={T.chain_settings_tip} onClick={() => setChainSettingsOpen(true)}>
              <Settings />
            </Button>
          </Tip>
          <DropdownMenu>
            <DropdownMenuTrigger asChild><Button size="icon-sm" variant="outline" data-testid="btn-chain-menu"><MoreHorizontal /></Button></DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-80">
              <DropdownMenuItem onSelect={() => a.rename(chain)}><Pencil />{T.rename}…</DropdownMenuItem>
              <DropdownMenuItem data-testid="menu-sub-add" onSelect={() => void addSub()}>
                <Layers />{T.sub_add}
              </DropdownMenuItem>
              <DropdownMenuItem data-testid="menu-standard" onSelect={() => void standard(!chain.standard)}>
                <ShieldCheck className={chain.standard ? "text-ok" : undefined} />
                <span className="flex-1">{T.std_toggle_n(stdSubs + 1)}</span>
                {chain.standard && <Check className="text-ok" />}
              </DropdownMenuItem>
              <DropdownMenuCheckboxItem data-testid="menu-tun-bypass" checked={!!chain.tun_bypass}
                disabled={!!chain.system_tun || !!chain.parallel_main || (!!chain.bridgeless && (chain.hops[0]?.carrier ?? chain.hops[0]?.ref) === "@main")}
                onSelect={() => void act(() => api.setTunBypass(chain.id, !chain.tun_bypass), !chain.tun_bypass ? T.bypass_on(chain.name) : T.bypass_off(chain.name))}>
                <span className="flex flex-col">
                  <span>↗ {T.bypass}</span>
                  {chain.system_tun ? <span className="text-[11px] text-muted-foreground">{T.bypass_main}</span>
                    : (chain.bridgeless && (chain.hops[0]?.carrier ?? chain.hops[0]?.ref) === "@main") ? <span className="text-[11px] text-muted-foreground">без моста: идёт через Главный узел (TUN)</span>
                    : !data?.system_tun?.enabled && <span data-testid="menu-tun-bypass-note" className="text-[11px] text-muted-foreground">{T.bypass_off_note}</span>}
                </span>
              </DropdownMenuCheckboxItem>
              <DropdownMenuCheckboxItem data-testid="menu-telegram-proxy" checked={!!chain.telegram_proxy}
                onSelect={() => void a.setTelegramProxy(chain, !chain.telegram_proxy)}>
                {T.tg_proxy_menu}
              </DropdownMenuCheckboxItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem variant="destructive" data-testid="menu-delete" disabled={!!lockedOf(chain, data)} onSelect={() => a.remove(chain)}><Trash2 />{lockedOf(chain, data) || T.delete_tip}</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>

      {ui.rsvPick === chain.id && data?.parallel_nodes !== false && (
        <div data-testid="rsv-pick-banner" role="status" className="flex flex-wrap items-center gap-2 border-b bg-primary/5 px-5 py-2 text-[13px]">
          <Plus className="size-4 text-primary" />
          <span className="flex-1">{T.rsv_pick_hint}</span>
          <Button size="xs" variant="outline" data-testid="rsv-pick-done" onClick={() => ui.setRsvPick(null)}>{T.rsv_pick_done}</Button>
        </div>
      )}
      {sysOff && (
        <div data-testid="systun-off-banner" role="status" className="flex flex-wrap items-center gap-2 border-b bg-muted/40 px-5 py-2 text-[13px] text-muted-foreground">
          <span className="flex-1">{T.systun_disabled}</span>
          <Button size="xs" variant="outline" data-testid="systun-banner-settings" onClick={() => ui.openSettings(true)}>{T.systun_enable}</Button>
        </div>
      )}
      <div className="flex flex-col gap-4 px-5 py-4">
        {mslot > 0 && sysTun && data && <MainTunModeBlock st={sysTun} sets={data.sets} slot={mslot as 1 | 2} compact />}
        {slot > 0 && !chain.system_tun && data && <ReserveModeBlock state={data} sets={data.sets} slot={slot || 1} compact />}
        {slot > 0 && <ReserveStrip slot={slot || 1} />}
        <UnitBanner chain={chain} scr={scr} />
        <ChainGraph chain={scr.shown ?? chain} />

        {/* total line, as chain_strip "Итог:" */}
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5 text-[13px]">
          <span className="text-muted-foreground">{T.total}</span>
          <Globe className={cn("size-4", totalOk ? "text-ok" : chain.state === "up" ? "text-dead" : "text-muted-foreground")} />
          <span data-testid="chain-total" className={cn("font-medium", totalOk ? "text-ok" : chain.state === "up" || chain.state === "error" ? "text-dead" : "text-muted-foreground")}>{stateLabel}</span>
          {chain.state === "up" && total > 0 && (<><span className="text-muted-foreground">·</span><span className="font-mono tabular">{total} мс</span></>)}
          {chain.exit_ip && (<><span className="text-muted-foreground">·</span><CountryChip cc={chain.exit_country} /><span className="font-mono tabular">{chain.exit_ip}</span></>)}
          {/* priority failover of "Резервный узел": the levels a reserve carries now - the real path */}
          {(chain.par_reserve ?? []).map((r) => {
            // a borrowed donor carries the level ("Донор прокси вне очереди"): name the chain it comes from
            const d = r.donor ? (chain.donors ?? []).find((x) => x.hop === r.index && x.sid === r.sid) : undefined;
            const role = roleOf(r.index, chain.hops.length);
            return (
              <Tip key={`${r.index}:${r.sid}`} text={d ? T.donor_tip(d.label, d.from_name, role) : T.rsv_total_tip}>
                <span data-testid="chain-total-rsv" data-hop={r.index} data-sid={r.sid} data-donor={r.donor ? "1" : undefined} className="flex items-center gap-1 text-slow">
                  <span className="text-muted-foreground">·</span><CountryChip cc={r.country} />{d ? T.donor_total(d.label, d.from_name, role) : T.rsv_total(r.label, role)}
                </span>
              </Tip>
            );
          })}
          {at && <span className="text-muted-foreground">· проверено {at}</span>}
          {chain.error && <span className={chain.state === "up" ? "text-slow" : "text-dead"}>· {chain.error}{chain.retry_in ? ` (повтор через ${chain.retry_in} с)` : ""}</span>}
          {/* sub-chains: any chain, the service ones too (On-Bridge, the main node; 17.11.2026) */}
          <div className="ml-auto flex flex-wrap items-center gap-2">
            <Tip text={T.std_tip(stdSubs + 1)}>
              <label className="flex cursor-pointer items-center gap-2 text-[12.5px] text-muted-foreground">
                <Switch data-testid="switch-standard" checked={!!chain.standard} onCheckedChange={(v) => void standard(v)} />
                {T.std_toggle_n(stdSubs + 1)}
              </label>
            </Tip>
            <Tip text={T.sub_add_tip}>
              <span>
                <Button size="xs" variant="outline" data-testid="btn-sub-add" onClick={() => void addSub()}><Layers />{T.sub_add}</Button>
              </span>
            </Tip>
          </div>
        </div>

        <UnitsPanel chain={chain} />

        <div className="grid grid-cols-1 gap-4 xl:grid-cols-[1fr_330px]">
          <HopTable chain={scr.shown ?? chain} />
          <Endpoints chain={chain} />
        </div>
        {slot > 0 && <ReserveBlock chain={chain} slot={slot || 1} />}
      </div>
      <ChainSettingsDialog chain={chain} open={chainSettingsOpen} onOpenChange={setChainSettingsOpen} />
    </section>
  );
}

function ChainSettingsDialog({ chain, open, onOpenChange }: { chain: Chain; open: boolean; onOpenChange: (v: boolean) => void }) {
  const act = useAct();
  const nonRuBy = !chain.allow_ru_by;
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent data-testid="dlg-chain-settings" className="sm:max-w-[480px]">
        <DialogHeader>
          <DialogTitle>{T.chain_settings_title(chain.name)}</DialogTitle>
        </DialogHeader>
        <section data-testid="chain-geo-section" data-allow-ru-by={chain.allow_ru_by ? "1" : "0"}
          className="flex flex-col gap-2 rounded-xl border bg-card p-4">
          <label className="flex cursor-pointer items-center gap-3">
            <span className="flex-1 text-sm font-semibold">{T.chain_non_ru_by_label}</span>
            <Switch
              data-testid="switch-chain-non-ru-by"
              checked={nonRuBy}
              onCheckedChange={(checked) =>
                void act(
                  () => api.setAllowRuBy(chain.id, !checked),
                  checked ? T.chain_non_ru_by_on(chain.name) : T.chain_non_ru_by_off(chain.name),
                )
              }
            />
          </label>
          <DialogDescription data-testid="chain-geo-hint" className="text-xs">
            {nonRuBy ? T.chain_non_ru_by_hint_on : T.chain_non_ru_by_hint_off}
          </DialogDescription>
        </section>
        <DialogFooter>
          <Button variant="secondary" data-testid="btn-chain-settings-close" onClick={() => onOpenChange(false)}>
            {T.sets_close}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** "Резервный узел" of the chain header: the switch of settings "parallel_nodes" (one for every chain, as ⚙) with the
 * number of this chain's reserve nodes; turning it on (and the "＋ резерв" button) starts the add mode - every "＋" of
 * the scheme is highlighted, a click on any adds a reserve node next to that node. */
function RsvModeBox({ chain }: { chain: Chain }) {
  const act = useAct();
  const ui = useUi();
  const on = useAppState().data?.parallel_nodes !== false;
  const picking = ui.rsvPick === chain.id;
  const n = chain.hops.reduce((s, h) => s + (h.parallel?.length ?? 0), 0);
  const toggle = (v: boolean) => {
    ui.setRsvPick(v ? chain.id : null);
    void act(() => api.putParallelNodes(v), v ? T.rsv_mode_on : T.rsv_mode_off);
  };
  return (
    <>
      <Tip text={T.rsv_mode_tip}>
        <label data-testid="rsv-mode" data-on={on ? "1" : "0"} className="flex h-8 cursor-pointer items-center gap-2 rounded-md border bg-card px-2.5 text-[13px]">
          <Switch data-testid="switch-rsv-mode" checked={on} onCheckedChange={toggle} />
          ∥ {T.rsv_mode}
          {n > 0 && <span data-testid="rsv-mode-count" className="text-[11px] text-muted-foreground tabular">{T.rsv_mode_n(n)}</span>}
        </label>
      </Tip>
      {on && (
        <Tip text={T.rsv_pick_btn_tip}>
          <Button size="sm" variant={picking ? "default" : "outline"} data-testid="btn-rsv-pick" aria-pressed={picking}
            onClick={() => ui.setRsvPick(picking ? null : chain.id)}><Plus />{T.rsv_pick_btn}</Button>
        </Tip>
      )}
    </>
  );
}

/** "Дублирование через VPS": a checkbox (disabled with the problems of dup_vps.json while it is not ready) + the live
 * paths of udp_dup when it runs */
function DupVpsBox({ chain, dup, blocked, onToggle }: { chain: Chain; dup: NonNullable<Chain["dup_vps"]>; blocked: boolean; onToggle: (v: boolean) => void }) {
  const paths = dup.stats?.paths ?? [];
  const alive = dup.stats?.alive ?? paths.filter((p) => p.alive).length;
  const tip = blocked ? T.dup_not_ready(dup.problems) : dup.error ? `${T.dup_tip}. ${dup.error}` : T.dup_tip;
  return (
    <Tip text={tip}>
      <label data-testid="dup-vps" data-on={dup.enabled ? "1" : "0"} data-ready={dup.ready ? "1" : "0"}
        className={cn("flex h-8 items-center gap-2 rounded-md border bg-card px-2.5 text-[13px]", blocked ? "cursor-not-allowed opacity-60" : "cursor-pointer")}>
        <input type="checkbox" data-testid="check-dup-vps" className="size-4 accent-primary" checked={dup.enabled} disabled={blocked}
          aria-label={T.dup_mode} onChange={(e) => onToggle(e.target.checked)} />
        {T.dup_mode}
        {dup.enabled && chain.state === "up" && (
          dup.running && paths.length ? (
            <span data-testid="dup-vps-paths" className={cn("font-mono text-[11px] tabular", alive >= paths.length ? "text-ok" : alive > 0 ? "text-slow" : "text-dead")}>
              {T.dup_paths(alive, paths.length)}
            </span>
          ) : dup.running === false ? <span data-testid="dup-vps-paths" className="text-[11px] text-dead">{T.dup_stopped}</span> : null
        )}
      </label>
    </Tip>
  );
}

function HopRow({ chain, h }: { chain: Chain; h: Hop }) {
  const exit = h.index === chain.hops.length - 1;
  const role = roleOf(h.index, chain.hops.length);
  const globe = useGlobe(chain, h.index, role);
  const select = useUi((s) => s.select);
  const nested = nestedOf(h);
  return (
    <tr data-testid="hop-row" className="border-b last:border-0 hover:bg-accent/40">
      <td className="px-4 py-2 font-mono text-muted-foreground tabular">{h.index + 1}</td>
      <td className="px-2 py-2">
        <span className={cn("rounded px-1.5 py-px text-[10px] font-bold whitespace-nowrap", exit ? "bg-peach text-background" : "bg-primary text-primary-foreground")}>{role}</span>
      </td>
      <td className="min-w-[180px] px-2 py-2">
        <div className="flex items-center gap-1.5">
          <CountryChip cc={h.country} />
          <span className="line-clamp-2 break-words" title={h.label}>{h.label}</span>
        </div>
        {nested && (
          <button data-testid="hop-row-nested" onClick={() => select(nested.id)} className="mt-0.5 flex cursor-pointer items-center gap-1 text-[11px] text-primary hover:underline" title={T.nested_tip(nested.name, nested.text)}>
            <Link2 className="size-3" />⛓ {nested.name}
          </button>
        )}
        {h.note && <div className="text-[11px] text-muted-foreground">{h.note}</div>}
        {h.error && <div className="text-[11px] text-dead">{h.error}</div>}
      </td>
      <td className="px-2 py-2 whitespace-nowrap text-purple">
        {h.carrier || h.ref === "@main" || h.ref === "@main2" || h.ref === "@reserve" || h.ref === "@reserve2"
          ? ((h.carrier || h.ref) === "@main" ? "TUN" : (h.carrier || h.ref) === "@main2" ? "TUN 2" : (h.carrier || h.ref) === "@reserve2" ? "‖ Резерв 2" : "‖ Резерв")
          : chain.service && h.index === 0 ? "🌉 мост" : protoTitle(h.type ?? "")}
        {(h.socket || h.carrier || h.ref === "@main" || h.ref === "@main2" || h.ref === "@reserve" || h.ref === "@reserve2") && h.port ? <span className="ml-1 font-mono text-[11px] text-muted-foreground">:{h.port}</span> : null}
        {h.mode_label && <div data-testid="hop-row-mode" className="mt-0.5 text-[10.5px] font-medium text-primary/90">{h.mode_label}</div>}
      </td>
      <td className="px-2 py-2"><span className="inline-flex items-center gap-1"><HopFlags hop={h} /><NextSetNodeButton chain={chain} hop={h} testid="hop-row-next" /></span></td>
      <td className="px-2 py-2 whitespace-nowrap text-muted-foreground">{statusText(h.status)}</td>
      <td className="px-2 py-2 text-right"><PingBadge status={h.status} ms={h.ping_ms} /></td>
      <td className="px-1 py-1">
        <Tip text={T.globe_tip}>
          <Button size="icon-xs" variant="ghost" data-testid="hop-row-globe" onClick={() => void globe.run()}>
            {globe.busy || h.checking ? <Loader2 className="animate-spin" /> : <Globe />}
          </Button>
        </Tip>
      </td>
      <td className="px-2 py-1">
        <Popover>
          <PopoverTrigger asChild><Button size="icon-xs" variant="ghost" data-testid="hop-row-menu"><MoreHorizontal /></Button></PopoverTrigger>
          <PopoverContent align="end" className="max-h-[min(640px,var(--radix-popover-content-available-height))] w-[340px] overflow-y-auto" onOpenAutoFocus={(e) => e.preventDefault()}>
            <HopPanel chain={chain} hop={h} />
          </PopoverContent>
        </Popover>
      </td>
    </tr>
  );
}

function HopTable({ chain }: { chain: Chain }) {
  return (
    <div className="min-w-0 overflow-hidden rounded-xl border bg-card">
      <div className="flex flex-wrap items-center justify-between gap-x-3 border-b px-4 py-2.5">
        <h3 className="text-sm font-semibold">Звенья</h3>
        <span className="text-xs text-muted-foreground">щелчок по звену или ⋯ - меню · правая кнопка на схеме - тоже</span>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-[13px]">
          <thead>
            <tr className="border-b text-left text-[11px] tracking-wide text-muted-foreground uppercase">
              <th className="w-10 px-4 py-2 font-medium">#</th>
              <th className="px-2 py-2 font-medium">Роль</th>
              <th className="px-2 py-2 font-medium">Узел</th>
              <th className="px-2 py-2 font-medium">Тип</th>
              <th className="px-2 py-2 font-medium">Флаги</th>
              <th className="px-2 py-2 font-medium">Статус</th>
              <th className="px-2 py-2 text-right font-medium">Пинг</th>
              <th className="w-8 px-1 py-2" />
              <th className="w-10 px-2 py-2" />
            </tr>
          </thead>
          <tbody>
            {chain.hops.map((h) => <HopRow key={h.id ?? `${h.index}:${h.ref}`} chain={chain} h={h} />)}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function CopyRow({ label, value, disabled }: { label: string; value: string; disabled?: boolean }) {
  const [done, setDone] = useState(false);
  const copy = () => {
    void navigator.clipboard?.writeText(value).catch(() => undefined);
    setDone(true);
    toast(`Скопировано: ${value}`);
    setTimeout(() => setDone(false), 1200);
  };
  return (
    <div className="flex items-center gap-2 rounded-lg border bg-background/50 py-1.5 pr-1.5 pl-3">
      <Badge variant="secondary" className="w-14">{label}</Badge>
      <span className={cn("min-w-0 flex-1 truncate font-mono text-[12.5px] tabular", disabled && "text-muted-foreground")}>{value}</span>
      <Button size="icon-xs" variant="ghost" disabled={disabled} onClick={copy}>{done ? <Check className="text-ok" /> : <Copy />}</Button>
    </div>
  );
}

function Endpoints({ chain }: { chain: Chain }) {
  const s = chain.local_socks, h = chain.local_http;
  return (
    <div className="flex flex-col gap-2 rounded-xl border bg-card p-4">
      <h3 className="text-sm font-semibold">Локальные порты</h3>
      <CopyRow label="SOCKS5" value={s ? `127.0.0.1:${s}` : "127.0.0.1:-"} disabled={!s} />
      <CopyRow label="HTTP" value={h ? `127.0.0.1:${h}` : "127.0.0.1:-"} disabled={!h} />
      <CopyRow label="URL" value={s ? `socks5://127.0.0.1:${s}` : "socks5://-"} disabled={!s} />
      <p className="text-xs text-muted-foreground">{s ? T.port_tip(s, h) : T.port_none_tip}</p>
    </div>
  );
}
