import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ChevronDown, Globe2, Loader2, Plus, RefreshCw, ShieldAlert, ShieldCheck, SlidersHorizontal, Trash2, TriangleAlert, X } from "lucide-react";
import { toast } from "sonner";
import { ChainSpeedSection } from "@/components/ChainSpeed";
import { MainTunModeBlock, ReserveModeBlock } from "@/components/MainTunModeBlock";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { api, STATE_KEY, useAct } from "@/hooks";
import { useUi } from "@/store";
import { T } from "@/texts";
import type { AppState, DirectSet, SystemTun } from "@/types";

/** ⚙ "Настройки цепочек": Bridge отказоустойчивости (failover sets) + "Удалить копии AmneziaWG". */
export function SettingsDialog({ state }: { state: AppState }) {
  const { settingsOpen, openSettings, pickSets, ask } = useUi();
  const act = useAct();
  const [busy, setBusy] = useState(false);
  const fo = state.failover_sets ?? [];
  const names = state.sets.filter((s) => fo.includes(s.id)).map((s) => s.name);
  const choose = () =>
    pickSets({
      title: T.fo_sets_title,
      hint: T.fo_sets_hint,
      initial: fo,
      ok: T.save,
      onOk: (ids) => {
        const nm = state.sets.filter((s) => ids.includes(s.id)).map((s) => s.name).join(", ") || "-";
        void act(() => api.putFailover(ids), T.fo_sets_saved(nm));
      },
    });
  const dedupe = async () => {
    setBusy(true);
    try {
      const p = await api.awgPreview();
      const plan = p.plan ?? [];
      const n = plan.reduce((s, g) => s + g.drop.length, 0);
      if (!n) { toast(T.dd_none); return; }
      ask({
        title: T.dd_ask_title(plan.length, n),
        text: T.dd_ask_text,
        lines: plan.map((g) => T.dd_line(g.keep_name || g.keep, g.drop.length, (g.drop_names?.length ? g.drop_names : g.drop).join(", "))),
        action: T.dd_button,
        testid: "dlg-confirm-awg",
        onOk: () =>
          act(() => api.awgDedupe(), (r) => {
            const x = r as { deleted?: number | string[]; text?: string };
            const d = Array.isArray(x?.deleted) ? x.deleted.length : x?.deleted ?? n;
            return x?.text && !x.deleted ? x.text : T.dd_done(d);
          }),
      });
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open={settingsOpen} onOpenChange={openSettings}>
      <DialogContent data-testid="dlg-settings" className="max-h-[92vh] overflow-y-auto sm:max-w-[520px] [&>*]:min-w-0">
        <DialogHeader>
          <DialogTitle>{T.settings_title}</DialogTitle>
        </DialogHeader>
        <SystemTunSection state={state} />
        <ParallelNodesSection state={state} />
        <Reserve2Section state={state} />
        <DonorSection state={state} />
        <SharedVlessSection state={state} />
        <ParallelDefaultSection state={state} />
        <ChainSpeedSection state={state} />
        <section className="flex flex-col gap-2 rounded-xl border bg-card p-4">
          <h3 className="flex items-center gap-2 text-sm font-semibold"><ShieldCheck className="size-4 text-ok" />{T.fo_sets_head}</h3>
          <div className="flex items-center gap-2">
            <span data-testid="fo-sets-now" className="min-w-0 flex-1 text-[13px] break-words">{names.length ? T.fo_sets_now(names.join(", ")) : T.fo_sets_none}</span>
            <Button size="sm" variant="outline" data-testid="btn-fo-choose" onClick={choose}>{T.fo_sets_choose}</Button>
          </div>
          <DialogDescription className="text-xs">{T.fo_sets_hint}</DialogDescription>
        </section>
        <section className="flex flex-col gap-2 rounded-xl border bg-card p-4">
          <h3 className="text-sm font-semibold">{T.dd_head}</h3>
          <p className="text-xs text-muted-foreground">{T.dd_hint}</p>
          <div>
            <Button size="sm" variant="destructive" data-testid="btn-awg-dedupe" disabled={busy} onClick={() => void dedupe()}>
              {busy ? <Loader2 className="animate-spin" /> : <Trash2 />}{T.dd_button}
            </Button>
          </div>
        </section>
        <AdvancedSection state={state} />
        <DialogFooter>
          <Button variant="secondary" onClick={() => openSettings(false)}>{T.sets_close}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** ⚙ "Расширенные настройки": collapsible section for advanced TUN / network options. */
function AdvancedSection({ state }: { state: AppState }) {
  const activeCount = state.tun_allow_tethering_adapters ? 1 : 0;
  return (
    <details data-testid="chains-advanced-section" className="group rounded-xl border bg-card">
      <summary
        data-testid="chains-advanced-toggle"
        className="flex cursor-pointer list-none items-center gap-2 p-4 text-sm font-semibold select-none [&::-webkit-details-marker]:hidden"
      >
        <SlidersHorizontal className="size-4 shrink-0 text-muted-foreground" />
        <span className="flex-1">{T.chains_advanced_head}</span>
        {activeCount > 0 && (
          <span data-testid="chains-advanced-badge" className="text-xs font-normal text-muted-foreground tabular">
            · {activeCount}
          </span>
        )}
        <ChevronDown className="size-4 shrink-0 text-muted-foreground transition-transform group-open:rotate-180" />
      </summary>
      <div className="flex flex-col gap-3 border-t px-4 pt-3 pb-4">
        <TunTetheringRow state={state} />
      </div>
    </details>
  );
}

/** ⚙ "Разрешить USB-тетеринг / PdaNet для TUN": settings "tun_allow_tethering_adapters" (no key - off). */
function TunTetheringRow({ state }: { state: AppState }) {
  const act = useAct();
  const on = !!state.tun_allow_tethering_adapters;
  return (
    <div data-testid="tun-tethering-section" data-on={on ? "1" : "0"} className="flex flex-col gap-2">
      <label className="flex cursor-pointer items-center gap-2">
        <span className="flex-1 text-sm font-semibold">{T.tun_tethering_setting}</span>
        <Switch
          data-testid="tun-tethering-switch"
          checked={on}
          onCheckedChange={(v) => void act(() => api.putTunTethering(v), v ? T.tun_tethering_on : T.tun_tethering_off)}
        />
      </label>
      <p data-testid="tun-tethering-hint" className="text-xs text-muted-foreground">{T.tun_tethering_hint}</p>
    </div>
  );
}

/** ⚙ "Резервный узел": settings "parallel_nodes" (as the main node: one switch for every chain; no key - on). */
function ParallelNodesSection({ state }: { state: AppState }) {
  const act = useAct();
  const on = state.parallel_nodes !== false;
  const n = state.chains.reduce((s, c) => s + c.hops.reduce((k, h) => k + (h.parallel?.length ?? 0), 0), 0);
  return (
    <section data-testid="rsvnodes-section" data-on={on ? "1" : "0"} className="flex flex-col gap-2 rounded-xl border bg-card p-4">
      <label className="flex cursor-pointer items-center gap-2">
        <span className="flex-1 text-sm font-semibold">∥ {T.rsv_head}</span>
        {n > 0 && <span data-testid="rsvnodes-count" className="text-xs text-muted-foreground tabular">{n}</span>}
        <Switch data-testid="rsvnodes-switch" checked={on}
          onCheckedChange={(v) => void act(() => api.putParallelNodes(v), v ? T.rsv_mode_on : T.rsv_mode_off)} />
      </label>
      <p className="text-xs text-muted-foreground">{T.rsv_hint}</p>
      {on && <ReserveModeBlock state={state} sets={state.sets} slot={1} />}
    </section>
  );
}

/** ⚙ "Резервный узел 2": settings "reserve2" {enabled} - right after "Резервный узел", works only under it (the common
 * switch of the reserves "parallel_nodes"): with it off the switch is disabled and says so. */
function Reserve2Section({ state }: { state: AppState }) {
  const act = useAct();
  const stored = !!state.reserve2?.enabled;
  const main = state.parallel_nodes !== false;
  return (
    <section data-testid="rsv2-section" data-on={stored ? "1" : "0"} data-main={main ? "1" : "0"} className="flex flex-col gap-2 rounded-xl border bg-card p-4">
      <label className={main ? "flex cursor-pointer items-center gap-2" : "flex cursor-not-allowed items-center gap-2 opacity-70"}>
        <span className="flex-1 text-sm font-semibold">∥ {T.rsv2_head}</span>
        <Switch data-testid="rsv2-switch" checked={stored} disabled={!main}
          onCheckedChange={(v) => void act(() => api.putReserve2(v), v ? T.rsv2_mode_on : T.rsv2_mode_off)} />
      </label>
      <p data-testid="rsv2-hint" className={main ? "text-xs text-muted-foreground" : "text-xs text-slow"}>{main ? T.rsv2_hint : T.rc2_need_main}</p>
      {main && stored && <ReserveModeBlock state={state} sets={state.sets} slot={2} />}
    </section>
  );
}

/** ⚙ "Донор прокси вне очереди": settings "donor_nodes" (no key - on); independent of "parallel_nodes". */
function DonorSection({ state }: { state: AppState }) {
  const act = useAct();
  const on = state.donor_nodes !== false;
  const n = state.chains.reduce((k, c) => k + (c.donors?.length ?? 0), 0);
  return (
    <section data-testid="donor-section" data-on={on ? "1" : "0"} className="flex flex-col gap-2 rounded-xl border bg-card p-4">
      <label className="flex cursor-pointer items-center gap-2">
        <span className="flex-1 text-sm font-semibold">{T.donor_setting}</span>
        {n > 0 && <span data-testid="donor-count" className="text-xs text-muted-foreground tabular">{n}</span>}
        <Switch data-testid="donor-switch" checked={on}
          onCheckedChange={(v) => void act(() => api.putDonorNodes(v), v ? T.donor_on : T.donor_off)} />
      </label>
      <p data-testid="donor-hint" className="text-xs text-muted-foreground">{T.donor_hint}</p>
    </section>
  );
}

/** ⚙ "Общие VLESS-прокси Главного и Резервного": settings "main_reserve_shared_vless" (no key - on). */
function SharedVlessSection({ state }: { state: AppState }) {
  const act = useAct();
  const on = state.main_reserve_shared_vless !== false;
  return (
    <section data-testid="shared-vless-section" data-on={on ? "1" : "0"} className="flex flex-col gap-2 rounded-xl border bg-card p-4">
      <label className="flex cursor-pointer items-center gap-2">
        <span className="flex-1 text-sm font-semibold">{T.shared_vless_setting}</span>
        <Switch data-testid="shared-vless-switch" checked={on}
          onCheckedChange={(v) => void act(() => api.putSharedVless(v), v ? T.shared_vless_on : T.shared_vless_off)} />
      </label>
      <p data-testid="shared-vless-hint" className="text-xs text-muted-foreground">{T.shared_vless_hint}</p>
    </section>
  );
}

/** ⚙ "Главный ∥ мост по умолчанию": settings "parallel_main_default" (service On-Bridge chains without their own value). */
function ParallelDefaultSection({ state }: { state: AppState }) {
  const act = useAct();
  const on = !!state.parallel_main_default;
  return (
    <section data-testid="pardefault-section" data-on={on ? "1" : "0"} className="flex flex-col gap-2 rounded-xl border bg-card p-4">
      <label className="flex cursor-pointer items-center gap-2">
        <span className="flex-1 text-sm font-semibold">∥ {T.par_default_head}</span>
        <Switch data-testid="pardefault-switch" checked={on}
          onCheckedChange={(v) => void act(() => api.putParallelDefault(v), v ? T.par_default_on : T.par_default_off)} />
      </label>
      <p className="text-xs text-muted-foreground">{T.par_default_hint}</p>
    </section>
  );
}

/** ⚙ "Главный узел — TUN на всю систему": settings "system_tun" (enabled, port; tun_name - shown only; + Main Node 2 & roles). */
function SystemTunSection({ state }: { state: AppState }) {
  const act = useAct();
  const st = state.system_tun;
  const [port, setPort] = useState(String(st?.port ?? ""));
  const [err, setErr] = useState<string | null>(null);
  const [port2, setPort2] = useState(String(st?.port2 ?? 1889));
  const [err2, setErr2] = useState<string | null>(null);
  useEffect(() => { setPort(String(st?.port ?? "")); setErr(null); }, [st?.port]);
  useEffect(() => { setPort2(String(st?.port2 ?? 1889)); setErr2(null); }, [st?.port2]);
  if (!st) return null;
  const lo = st.port_min ?? 1024, hi = st.port_max ?? 55535;
  const bad = T.systun_port_bad(lo, hi);
  const n = Number(port.trim());
  const valid = /^\d+$/.test(port.trim()) && n >= lo && n <= hi;
  const dirty = valid && n !== st.port;
  const savePort = async () => {
    if (!valid) { setErr(bad); return; }
    setErr(null);
    try {
      await api.putSystemTun({ port: n });
      void act(async () => undefined, T.systun_port_saved(n));
    } catch (e) {
      setErr((e as Error).message);
    }
  };
  const main2On = !!st.main2_enabled;
  const curPort2 = st.port2 ?? 1889;
  const n2 = Number(port2.trim());
  const inRange2 = /^\d+$/.test(port2.trim()) && n2 >= lo && n2 <= hi;
  const samePort2 = inRange2 && n2 === st.port;
  const valid2 = inRange2 && !samePort2;
  const dirty2 = valid2 && n2 !== curPort2;
  const bad2 = !inRange2 ? bad : samePort2 ? T.systun2_port_same : "";
  const savePort2 = async () => {
    if (!valid2) { setErr2(bad2 || bad); return; }
    setErr2(null);
    try {
      await api.putSystemTun({ port2: n2 });
      void act(async () => undefined, T.systun2_port_saved(n2));
    } catch (e) {
      setErr2((e as Error).message);
    }
  };
  const tunSlot: 1 | 2 = st.tun_slot === 2 ? 2 : 1;
  const chainsSlot: 1 | 2 = st.chains_slot === 2 ? 2 : 1;
  return (
    <section data-testid="systun-section" data-enabled={st.enabled ? "1" : "0"} className="flex flex-col gap-2 rounded-xl border bg-card p-4">
      <label className="flex cursor-pointer items-center gap-2">
        <Globe2 className="size-4 shrink-0 text-primary" />
        <span className="flex-1 text-sm font-semibold">{T.systun_head}</span>
        <Switch
          data-testid="systun-switch"
          checked={st.enabled}
          onCheckedChange={(v) => void act(() => api.putSystemTun({ enabled: v }), v ? T.systun_on : T.systun_off)}
        />
      </label>
      <p data-testid="systun-hint" className="flex gap-1.5 text-xs text-muted-foreground">
        <ShieldAlert className="mt-px size-3.5 shrink-0 text-slow" />{T.systun_hint}
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[13px]" title={T.systun_port_tip}>{T.systun_port}</span>
        <Input
          data-testid="systun-port"
          inputMode="numeric"
          className="h-8 w-24 font-mono"
          value={port}
          aria-invalid={!!err || (port.trim() !== "" && !valid)}
          onChange={(e) => { setPort(e.target.value); setErr(null); }}
          onKeyDown={(e) => { if (e.key === "Enter") void savePort(); }}
        />
        <Button size="sm" variant="outline" data-testid="systun-port-save" disabled={!dirty} onClick={() => void savePort()}>{T.save}</Button>
        <span data-testid="systun-tun-name" className="ml-auto text-xs text-muted-foreground">{T.systun_tun_name(st.tun_name)}</span>
      </div>
      {(err || (port.trim() !== "" && !valid)) && (
        <p data-testid="systun-port-error" role="alert" className="text-xs text-destructive">{err ?? bad}</p>
      )}
      <MainTunModeBlock st={st} sets={state.sets} slot={1} />
      {/* Dual Main Node ("Главный узел 2") & independent TUN / Chains role selection */}
      <div data-testid="systun-main2-section" data-enabled={main2On ? "1" : "0"} className="mt-1 flex flex-col gap-2 border-t pt-2">
        <label className="flex cursor-pointer items-center gap-2">
          <Globe2 className="size-4 shrink-0 text-primary" />
          <span className="flex-1 text-[13px] font-semibold">{T.systun2_head}</span>
          <Switch
            data-testid="systun-main2-switch"
            checked={main2On}
            onCheckedChange={(v) => void act(() => api.putSystemTun({ main2_enabled: v }), v ? T.systun2_on : T.systun2_off)}
          />
        </label>
        <p className="text-xs text-muted-foreground">{T.systun2_hint}</p>
        {main2On && (
          <div className="flex flex-col gap-2.5 pt-0.5">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[13px]">{T.systun2_port}</span>
              <Input
                data-testid="systun-port2"
                inputMode="numeric"
                className="h-8 w-24 font-mono"
                value={port2}
                aria-invalid={!!err2 || (port2.trim() !== "" && !valid2)}
                onChange={(e) => { setPort2(e.target.value); setErr2(null); }}
                onKeyDown={(e) => { if (e.key === "Enter") void savePort2(); }}
              />
              <Button size="sm" variant="outline" data-testid="systun-port2-save" disabled={!dirty2} onClick={() => void savePort2()}>{T.save}</Button>
            </div>
            {(err2 || (port2.trim() !== "" && !valid2)) && (
              <p data-testid="systun-port2-error" role="alert" className="text-xs text-destructive">{err2 ?? bad2}</p>
            )}
            <MainTunModeBlock st={st} sets={state.sets} slot={2} />
            <div data-testid="systun-tun-slot" data-slot={String(tunSlot)} className="flex flex-col gap-1">
              <span className="text-xs font-medium text-muted-foreground">
                {T.systun_role_tun_head} ({st.tun_name})
              </span>
              <div className="grid grid-cols-2 gap-1.5">
                <Button
                  size="sm"
                  type="button"
                  variant={tunSlot === 1 ? "default" : "outline"}
                  data-testid="systun-tun-slot-1"
                  data-active={tunSlot === 1 ? "1" : "0"}
                  aria-pressed={tunSlot === 1}
                  onClick={() => { if (tunSlot !== 1) void act(() => api.putSystemTun({ tun_slot: 1 }), T.systun_role_tun_set(1)); }}
                >
                  Главный узел (:{st.port})
                </Button>
                <Button
                  size="sm"
                  type="button"
                  variant={tunSlot === 2 ? "default" : "outline"}
                  data-testid="systun-tun-slot-2"
                  data-active={tunSlot === 2 ? "1" : "0"}
                  aria-pressed={tunSlot === 2}
                  onClick={() => { if (tunSlot !== 2) void act(() => api.putSystemTun({ tun_slot: 2 }), T.systun_role_tun_set(2)); }}
                >
                  Главный узел 2 (:{curPort2})
                </Button>
              </div>
            </div>
            <div data-testid="systun-chains-slot" data-slot={String(chainsSlot)} className="flex flex-col gap-1">
              <span className="text-xs font-medium text-muted-foreground">{T.systun_role_chains_head}</span>
              <div className="grid grid-cols-2 gap-1.5">
                <Button
                  size="sm"
                  type="button"
                  variant={chainsSlot === 1 ? "default" : "outline"}
                  data-testid="systun-chains-slot-1"
                  data-active={chainsSlot === 1 ? "1" : "0"}
                  aria-pressed={chainsSlot === 1}
                  onClick={() => { if (chainsSlot !== 1) void act(() => api.putSystemTun({ chains_slot: 1 }), T.systun_role_chains_set(1)); }}
                >
                  Главный узел (:{st.port})
                </Button>
                <Button
                  size="sm"
                  type="button"
                  variant={chainsSlot === 2 ? "default" : "outline"}
                  data-testid="systun-chains-slot-2"
                  data-active={chainsSlot === 2 ? "1" : "0"}
                  aria-pressed={chainsSlot === 2}
                  onClick={() => { if (chainsSlot !== 2) void act(() => api.putSystemTun({ chains_slot: 2 }), T.systun_role_chains_set(2)); }}
                >
                  Главный узел 2 (:{curPort2})
                </Button>
              </div>
            </div>
          </div>
        )}
      </div>
      <DirectSetBlock st={st} />
      <div data-testid="systun-direct" className="mt-1 flex flex-col gap-1 border-t pt-2">
        <h4 className="text-[13px] font-semibold">↗ {T.direct_head}</h4>
        {(st.direct ?? []).length === 0 && <p className="text-xs text-muted-foreground">{T.direct_none}</p>}
        <ul className="flex flex-col gap-0.5">
          {(st.direct ?? []).map((d) => (
            <li key={`${d.kind}:${d.id}`} data-testid="systun-direct-row" data-kind={d.kind} data-id={d.id}
              className="flex flex-wrap items-center gap-x-2 text-[12.5px]">
              <span className="w-24 shrink-0 text-muted-foreground">{T.direct_kind[d.kind] ?? d.kind}</span>
              <span className="min-w-0 flex-1 truncate">{d.name}</span>
              <span className="font-mono text-xs tabular">{d.socket ? `:${d.socket}` : ":-"}</span>
              {!!d.ips?.length && <span className="w-full pl-26 font-mono text-[11px] text-muted-foreground">{d.ips.join(", ")}</span>}
            </li>
          ))}
        </ul>
        {!st.enabled && (st.direct ?? []).length > 1 && <p className="text-xs text-muted-foreground">{T.bypass_off_note}</p>}
      </div>
    </section>
  );
}

const fmtTime = (iso: string | null | undefined) => {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
};

/** ⚙ "Работают напрямую (набор главного узла)": the service set hop 1 of the main node is picked from - members with
 * the result of the last direct probe, "Обновить прямые", add by hand / remove. */
function DirectSetBlock({ st }: { st: SystemTun }) {
  const act = useAct();
  const qc = useQueryClient();
  const ds: DirectSet | undefined = st.direct_set;
  const probing = !!ds?.probing;
  const [pick, setPick] = useState("");
  const was = useRef(false);
  // while a probe runs: GET /api/settings/system_tun every 2 s; it ended - the whole state again (the chain may appear)
  useEffect(() => {
    if (!probing) return;
    const t = setInterval(() => {
      void api.getSystemTun().then((s) => {
        qc.setQueryData<AppState>(STATE_KEY, (old) => (old ? { ...old, system_tun: s } : old));
      }).catch(() => undefined);
    }, 2000);
    return () => clearInterval(t);
  }, [probing, qc]);
  useEffect(() => {
    if (was.current && !probing) {
      void qc.invalidateQueries({ queryKey: STATE_KEY });
      if (ds) toast(T.dset_done(ds.alive));
    }
    was.current = probing;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [probing]);
  if (!ds) return null;
  const cands = st.direct_candidates ?? [];
  const put = (r: unknown) => {
    const x = r as { direct_set?: DirectSet; direct_candidates?: SystemTun["direct_candidates"] };
    if (x?.direct_set) {
      qc.setQueryData<AppState>(STATE_KEY, (old) => (old?.system_tun
        ? { ...old, system_tun: { ...old.system_tun, direct_set: x.direct_set, direct_candidates: x.direct_candidates ?? old.system_tun.direct_candidates } }
        : old));
    }
    return r;
  };
  const add = () => {
    const c = cands.find((x) => x.sid === pick);
    if (!c) return;
    setPick("");
    void act(() => api.directAdd(c.sid).then(put), T.dset_added(c.name));
  };
  return (
    <div data-testid="systun-set" data-probing={probing ? "1" : "0"} data-count={ds.nodes.length} className="mt-1 flex flex-col gap-1.5 border-t pt-2">
      <div className="flex flex-wrap items-center gap-2">
        <h4 className="flex-1 text-[13px] font-semibold">{T.dset_head}</h4>
        <Button size="sm" variant="outline" data-testid="systun-set-refresh" disabled={probing} title={T.dset_refresh_tip}
          onClick={() => void act(() => api.directRefresh().then(put), T.dset_started)}>
          {probing ? <Loader2 className="animate-spin" /> : <RefreshCw />}{T.dset_refresh}
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">{T.dset_hint}</p>
      <p className="flex flex-wrap items-center gap-x-2 text-xs text-muted-foreground">
        {probing
          ? <span data-testid="systun-set-probing" className="flex items-center gap-1 text-primary"><Loader2 className="size-3 animate-spin" />{T.dset_probing}</span>
          : <span data-testid="systun-set-checked">{ds.checked ? T.dset_checked(fmtTime(ds.checked)) : T.dset_never}</span>}
        {ds.nodes.length > 0 && <span data-testid="systun-set-alive">{T.dset_alive(ds.alive, ds.nodes.length)}</span>}
      </p>
      {ds.error && (
        <p data-testid="systun-set-error" role="alert" className="flex items-center gap-1.5 text-xs text-destructive">
          <TriangleAlert className="size-3.5 shrink-0" />{ds.error}
        </p>
      )}
      {ds.warning && (
        <p data-testid="systun-set-warning" className="flex items-center gap-1.5 text-xs text-slow">
          <TriangleAlert className="size-3.5 shrink-0" />{ds.warning}
        </p>
      )}
      {ds.nodes.length > 0 && (
        <ul data-testid="systun-set-list" className="flex max-h-44 flex-col gap-0.5 overflow-y-auto pr-1">
          {ds.nodes.map((n) => (
            <li key={n.sid} data-testid="systun-set-row" data-sid={n.sid} data-mode={n.mode} data-ok={n.ok === null ? "unknown" : n.ok ? "ok" : "fail"}
              className="flex items-center gap-2 text-[12.5px]">
              <span className="min-w-0 flex-1 truncate" title={n.name}>{n.name}</span>
              <span className="max-w-[9.5rem] shrink-0 truncate font-mono text-[11px] text-muted-foreground" title={`${n.host}:${n.port}`}>{n.host ? `${n.host}:${n.port}` : "-"}</span>
              <span data-testid="systun-set-mode" title={n.mode === "manual" ? T.dset_manual_tip : T.dset_auto_tip}
                className={`w-14 shrink-0 rounded border px-1 text-center text-[11px] ${n.mode === "manual" ? "border-primary/50 text-primary" : "text-muted-foreground"}`}>
                {n.mode === "manual" ? T.dset_manual : T.dset_auto}
              </span>
              <span data-testid="systun-set-result" title={n.checked ? fmtTime(n.checked) : undefined}
                className={`w-24 shrink-0 text-right text-xs tabular ${n.ok === null ? "text-muted-foreground" : n.ok ? "text-ok" : "text-destructive"}`}>
                {n.ok === null ? T.dset_unknown : n.ok ? T.dset_ok(n.ms) : T.dset_fail}
              </span>
              <button type="button" data-testid="systun-set-remove" title={T.dset_remove_tip} aria-label={T.dset_remove_tip}
                className="shrink-0 cursor-pointer rounded p-0.5 text-muted-foreground hover:bg-accent hover:text-destructive"
                onClick={() => void act(() => api.directRemove(n.sid).then(put), T.dset_removed(n.name))}>
                <X className="size-3.5" />
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className="flex items-center gap-2">
        <select data-testid="systun-set-pick" value={pick} disabled={!cands.length} onChange={(e) => setPick(e.target.value)}
          className="h-8 min-w-0 flex-1 rounded-md border bg-background px-2 text-[13px] disabled:opacity-50">
          <option value="">{cands.length ? T.dset_pick : T.dset_no_cands}</option>
          {cands.map((c) => <option key={c.sid} value={c.sid}>{c.name}{c.host ? ` - ${c.host}:${c.port}` : ""}</option>)}
        </select>
        <Button size="sm" variant="outline" data-testid="systun-set-add" disabled={!pick} onClick={add}><Plus />{T.dset_add}</Button>
      </div>
    </div>
  );
}
