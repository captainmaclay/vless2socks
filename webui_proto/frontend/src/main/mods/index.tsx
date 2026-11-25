/** Tab "Моды" (req_mods.md): a row of chips - one per enabled mod, in the order of settings mods_tab_order (drag or
 * Alt+←/→ to move) - and the page of the chosen mod (#/mods/<id>). A click shows the page with "Открыть окно" (Tk:
 * a click opened the window at once); "Цепочки" is the chains window built in (#/mods/chains[/<cid>]). */
import { useEffect, useMemo, useState } from "react";
import { GripVertical, Settings2 } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Switch } from "@/components/ui/switch";
import { modsMenuT } from "@/texts";
import { startChainsMod } from "@/App";
import { errText } from "../api";
import { useShell } from "../store";
import { ChainsSection } from "./ChainsSection";
import { AppsSection } from "./apps";
import { ProfilesSection } from "./profiles";
import { ModPage } from "./ModPage";
import { getWatchdog, MODS_KEY, openChain, setOrder, setWatchdog, useMods, useModsEvents, type ModsData } from "./api";
import { api as chainsApi, STATE_KEY as CHAINS_STATE_KEY } from "@/hooks";
import { fetchState } from "@/api";
import { reserveOf, RSV2_ID, RSV_ID } from "@/components/ReserveChain";
import type { AppState } from "@/types";

export default function ModsTab() {
  const { sub, go } = useShell();
  const q = useMods();
  const qc = useQueryClient();
  useModsEvents();
  // "navigate" (the chains window asks the shell to show its section, req_mods 9.5) is handled by MainApp

  const mods = q.data?.mods ?? [];
  const shown = useMemo(() => mods.filter((m) => m.enabled), [mods]);
  const off = mods.filter((m) => !m.enabled);
  const wanted = sub[0];
  const cur = shown.find((m) => m.id === wanted) ?? shown[0];
  const [dragId, setDragId] = useState<string | null>(null);
  const [overId, setOverId] = useState<string | null>(null);

  useEffect(() => {   // #/mods or an unknown / disabled id -> the first mod (no history entry)
    if (cur && wanted !== cur.id && q.data) history.replaceState(null, "", `#/mods/${encodeURIComponent(cur.id)}`);
  }, [cur, wanted, q.data]);

  const move = async (ids: string[]) => {
    const order = [...ids, ...mods.map((m) => m.id).filter((i) => !ids.includes(i))];
    qc.setQueryData<ModsData>(MODS_KEY, (old) => old && {
      ...old, order, mods: order.map((i) => old.mods.find((m) => m.id === i)!).filter(Boolean),
    });
    try {
      await setOrder(ids);
    } catch (e) {
      toast.error(errText(e));
    }
    void qc.invalidateQueries({ queryKey: MODS_KEY });
  };
  const dropOn = (target: string) => {
    if (!dragId || dragId === target) return;
    const ids = shown.map((m) => m.id).filter((i) => i !== dragId);
    const at = ids.indexOf(target);
    const from = shown.findIndex((m) => m.id === dragId);
    const to = shown.findIndex((m) => m.id === target);
    ids.splice(from < to ? at + 1 : at, 0, dragId);
    void move(ids);
  };
  // 17.11.2026: a click on a stopped "Цепочки" starts the service (the Tk tab click did: app.open_mod), non-blocking
  const kickChains = async () => {
    const r = await startChainsMod(false);
    if (r?.reason === "disabled") { toast.error("Служба Цепочки выключена (Моды)"); return; }
    if (r?.started) toast("Служба Цепочки не запущена - запускаю");
    if (r) setTimeout(() => void qc.invalidateQueries({ queryKey: MODS_KEY }), 4000);
  };
  const shift = (id: string, d: -1 | 1) => {
    const ids = shown.map((m) => m.id);
    const i = ids.indexOf(id);
    const j = i + d;
    if (i < 0 || j < 0 || j >= ids.length) return;
    [ids[i], ids[j]] = [ids[j], ids[i]];
    void move(ids);
  };

  if (q.isLoading) return <div className="p-6 text-muted-foreground">Загрузка...</div>;
  if (q.isError) return <div className="p-6 text-destructive" data-testid="mods-error">{errText(q.error)}</div>;

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 flex-wrap items-center gap-1.5 border-b bg-card/30 px-3 py-2" data-testid="mods-tabs" role="tablist">
        {shown.map((m) => (
          <button key={m.id} type="button" role="tab" draggable aria-selected={m.id === cur?.id}
            data-testid={`mods-tab-${m.id}`} data-active={m.id === cur?.id || undefined}
            title="Перетащите (или Alt+← / Alt+→), чтобы поменять порядок"
            onClick={() => { go("mods", m.id); if (m.id === "chains" && m.running === false) void kickChains(); }}
            onKeyDown={(e) => {
              if (e.altKey && e.key === "ArrowLeft") { e.preventDefault(); shift(m.id, -1); }
              if (e.altKey && e.key === "ArrowRight") { e.preventDefault(); shift(m.id, 1); }
            }}
            onDragStart={(e) => { setDragId(m.id); e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", m.id); }}
            onDragOver={(e) => { if (dragId) { e.preventDefault(); setOverId(m.id); } }}
            onDragLeave={() => setOverId((o) => (o === m.id ? null : o))}
            onDrop={(e) => { e.preventDefault(); dropOn(m.id); setDragId(null); setOverId(null); }}
            onDragEnd={() => { setDragId(null); setOverId(null); }}
            className={cn("group flex items-center gap-1.5 rounded-full border px-3 py-1 text-sm transition-colors hover:bg-accent",
              m.id === cur?.id ? "border-primary/50 bg-primary/10 font-medium text-primary" : "bg-card",
              dragId === m.id && "opacity-50", overId === m.id && dragId !== m.id && "ring-2 ring-primary/40")}>
            <GripVertical className="-ml-1.5 size-3.5 text-muted-foreground/60 max-sm:hidden" aria-hidden />
            <span aria-hidden>{m.icon}</span>{m.title}
            <StatusDot running={m.running} stale={m.code_stale} />
          </button>
        ))}
        {off.length > 0 && (
          <span className="ml-1 text-xs text-muted-foreground" data-testid="mods-disabled">
            выключены: {off.map((m) => `${m.icon} ${m.title}`).join(", ")}
          </span>
        )}
        <ModsMenu lang={q.data?.lang} />
      </div>
      {!cur ? (
        <div className="flex flex-1 items-start justify-center p-6 pt-[12vh]" data-testid="mods-empty">
          <div className="max-w-[520px] text-center">
            <div className="text-lg font-semibold">🎛 Моды не установлены</div>
            <p className="mt-2 text-sm text-muted-foreground">Мод - это папка с manifest.json в: <span className="font-mono" data-testid="mods-folder">{q.data?.folder}</span></p>
          </div>
        </div>
      ) : cur.web && cur.id === "chains" ? (
        <ChainsSection focus={sub[1]} />
      ) : cur.web && cur.id === "profiles" ? (
        <ProfilesSection m={cur} sub={sub.slice(1)} />
      ) : cur.web && cur.id === "apps" ? (
        <AppsSection m={cur} sub={sub.slice(1)} />
      ) : (
        <ModPage key={cur.id} m={cur} />
      )}
    </div>
  );
}

/** ⚙ at the end of the mods row: the settings of all mods - "Автозапуск остановленных модов (watcher)" (settings
 * mods_watchdog, read on open; on -> the host starts the stopped service mods now, the status dots follow by SSE). */
function ModsMenu({ lang }: { lang?: string }) {
  const tx = modsMenuT(lang);
  const qc = useQueryClient();
  const [on, setOn] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  // "Цепочки": the main node (settings "system_tun" enabled) and right after it "Резервный узел" (settings
  // "parallel_nodes": its service chain right after the main node card, RESERVE_CHAIN_CONTRACT.md) - the same switches as ⚙ of the chains (18.11.2026)
  const [sys, setSys] = useState<boolean | null>(null);
  const [rsv, setRsv] = useState<boolean | null>(null);
  // "Резервный узел 2" (settings "reserve2", under "parallel_nodes") and "Донор прокси вне очереди" ("donor_nodes"),
  // RESERVE2_DONOR_CONTRACT.md - read each on its own: an older backend without them keeps the rest of the block
  const [rsv2, setRsv2] = useState<boolean | null>(null);
  const [donor, setDonor] = useState<boolean | null>(null);
  const [sharedVless, setSharedVless] = useState<boolean | null>(null);
  const load = async () => {
    try {
      setOn((await getWatchdog()).on);
    } catch (e) {
      toast.error(errText(e));
    }
    try {
      const [st, pn] = await Promise.all([chainsApi.getSystemTun(), chainsApi.getParallelNodes()]);
      setSys(!!st.enabled);
      setRsv(pn.enabled);
    } catch {
      setSys(null);
      setRsv(null);
    }
    chainsApi.getReserve2().then((r) => setRsv2(!!r.enabled), () => setRsv2(null));
    chainsApi.getDonorNodes().then((r) => setDonor(!!r.enabled), () => setDonor(null));
    chainsApi.getSharedVless().then((r) => setSharedVless(!!r.enabled), () => setSharedVless(null));
  };
  const flipChains = async (what: "sys" | "rsv" | "rsv2" | "donor" | "sharedVless", v: boolean) => {
    const set = { sys: setSys, rsv: setRsv, rsv2: setRsv2, donor: setDonor, sharedVless: setSharedVless }[what];
    set(v);
    try {
      if (what === "sys") set(!!(await chainsApi.putSystemTun({ enabled: v })).enabled);
      else if (what === "rsv") set((await chainsApi.putParallelNodes(v)).enabled);
      else if (what === "rsv2") set((await chainsApi.putReserve2(v)).enabled);
      else if (what === "donor") set((await chainsApi.putDonorNodes(v)).enabled);
      else set((await chainsApi.putSharedVless(v)).enabled);
      const msg = {
        sys: [tx.systun_on, tx.systun_off],
        rsv: [tx.rsv_on, tx.rsv_off],
        rsv2: [tx.rsv2_on, tx.rsv2_off],
        donor: [tx.donor_on, tx.donor_off],
        sharedVless: [tx.shared_vless_on, tx.shared_vless_off],
      }[what];
      toast.success(v ? msg[0] : msg[1]);
      void qc.invalidateQueries({ queryKey: CHAINS_STATE_KEY });
    } catch (e) {
      set(!v);
      toast.error(errText(e));
    }
  };
  // «открыть» of a reserve node (19.11.2026, e2e main.mods#2/2): the state straight from the backend, put into the
  // cache before the chain opens - not qc.fetchQuery: flipChains' invalidateQueries (cancelRefetch) cancelled that
  // in-flight fetch, the open fell back to the alias over the stale state (switch still off) and App dropped it
  const openReserve = (slot: 1 | 2) => {
    const alias = slot === 2 ? RSV2_ID : RSV_ID;
    void fetchState().then((st) => {
      qc.setQueryData(CHAINS_STATE_KEY, st);
      openChain(reserveOf(st as AppState, slot).cid ?? alias);
    }, () => openChain(alias));
  };
  const flip = async (v: boolean) => {
    setBusy(true);
    setOn(v);
    try {
      const r = await setWatchdog(v);
      setOn(r.on);
      toast.success(r.on ? tx.watchdog_on : tx.watchdog_off);
      if (r.on) setTimeout(() => void qc.invalidateQueries({ queryKey: MODS_KEY }), 2500);
    } catch (e) {
      setOn(!v);
      toast.error(errText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Popover onOpenChange={(o) => { if (o) void load(); }}>
      <PopoverTrigger asChild>
        <button type="button" data-testid="mods-menu-btn" aria-label={tx.menu} title={tx.menu}
          className="ml-auto flex size-7 items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground">
          <Settings2 className="size-4" />
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80" data-testid="mods-menu">
        <div className="mb-2 text-sm font-medium">⚙️ {tx.menu}</div>
        <label className="flex cursor-pointer items-start gap-2" data-testid="mods-watchdog-row">
          <span className="flex-1">
            <span className="block text-[13px]">{tx.watchdog}</span>
            <span className="block text-xs text-muted-foreground" data-testid="mods-watchdog-hint">{tx.watchdog_hint}</span>
          </span>
          <Switch data-testid="mods-watchdog" checked={!!on} disabled={on === null || busy} aria-label={tx.watchdog}
            onCheckedChange={(v) => void flip(v)} />
        </label>
        {sys !== null && rsv !== null && (
          <div data-testid="mods-chains-block" className="mt-3 flex flex-col gap-2 border-t pt-2">
            <div className="text-xs font-medium text-muted-foreground">{tx.chains_head}</div>
            <label className="flex cursor-pointer items-start gap-2" data-testid="mods-systun-row">
              <span className="flex-1">
                <span className="block text-[13px]">{tx.systun}</span>
                <span className="block text-xs text-muted-foreground">{tx.systun_hint}</span>
              </span>
              <Switch data-testid="mods-systun" checked={sys} aria-label={tx.systun} onCheckedChange={(v) => void flipChains("sys", v)} />
            </label>
            <label className="flex cursor-pointer items-start gap-2" data-testid="mods-rsv-row">
              <span className="flex-1">
                <span className="block text-[13px]">∥ {tx.rsv}
                  {rsv && <button type="button" data-testid="mods-rsv-open" className="ml-1.5 cursor-pointer text-xs text-primary hover:underline"
                    onClick={(e) => {
                      e.preventDefault();
                      // the reserve service chain by its cid (RSV_ID while the state does not know it yet - App resolves it)
                      openReserve(1);
                    }}>{tx.rsv_open}</button>}
                </span>
                <span className="block text-xs text-muted-foreground" data-testid="mods-rsv-hint">{tx.rsv_hint}</span>
              </span>
              <Switch data-testid="mods-rsv" checked={rsv} aria-label={tx.rsv} onCheckedChange={(v) => void flipChains("rsv", v)} />
            </label>
            {rsv2 !== null && (
              <label className={cn("flex items-start gap-2", rsv ? "cursor-pointer" : "cursor-not-allowed")} data-testid="mods-rsv2-row" data-on={rsv2 ? "1" : "0"}>
                <span className="flex-1">
                  <span className="block text-[13px]">∥ {tx.rsv2}
                    {rsv && rsv2 && <button type="button" data-testid="mods-rsv2-open" className="ml-1.5 cursor-pointer text-xs text-primary hover:underline"
                      onClick={(e) => {
                        e.preventDefault();
                        openReserve(2);
                      }}>{tx.rsv_open}</button>}
                  </span>
                  <span className={cn("block text-xs", rsv ? "text-muted-foreground" : "text-slow")} data-testid="mods-rsv2-hint">{rsv ? tx.rsv2_hint : tx.rsv2_need_main}</span>
                </span>
                <Switch data-testid="mods-rsv2" checked={rsv2} disabled={!rsv} aria-label={tx.rsv2} onCheckedChange={(v) => void flipChains("rsv2", v)} />
              </label>
            )}
            {donor !== null && (
              <label className="flex cursor-pointer items-start gap-2" data-testid="mods-donor-row" data-on={donor ? "1" : "0"}>
                <span className="flex-1">
                  <span className="block text-[13px]">{tx.donor}</span>
                  <span className="block text-xs text-muted-foreground" data-testid="mods-donor-hint">{tx.donor_hint}</span>
                </span>
                <Switch data-testid="mods-donor" checked={donor} aria-label={tx.donor} onCheckedChange={(v) => void flipChains("donor", v)} />
              </label>
            )}
            {sharedVless !== null && (
              <label className="flex cursor-pointer items-start gap-2" data-testid="mods-shared-vless-row" data-on={sharedVless ? "1" : "0"}>
                <span className="flex-1">
                  <span className="block text-[13px]">{tx.shared_vless}</span>
                  <span className="block text-xs text-muted-foreground" data-testid="mods-shared-vless-hint">{tx.shared_vless_hint}</span>
                </span>
                <Switch data-testid="mods-shared-vless" checked={sharedVless} aria-label={tx.shared_vless} onCheckedChange={(v) => void flipChains("sharedVless", v)} />
              </label>
            )}
          </div>
        )}
      </PopoverContent>
    </Popover>
  );
}

function StatusDot({ running, stale }: { running: boolean | null; stale: boolean | null }) {
  if (running === null) return null;
  return <span aria-hidden className={cn("size-1.5 rounded-full", running ? (stale ? "bg-slow" : "bg-ok") : "bg-muted-foreground/40")} />;
}
