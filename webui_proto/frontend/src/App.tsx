import { useEffect, useState } from "react";
import { AlertTriangle, CheckSquare, ExternalLink, History, Home, Link2, Moon, RotateCw, Settings, Star, Sun } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Tip } from "@/components/ui/tooltip";
import { AppsPage } from "@/components/AppsPage";
import { ChainDetail } from "@/components/ChainDetail";
import { ChainList } from "@/components/ChainList";
import { reserveOf, RSV2_ID, RSV_ID, visibleChains } from "@/components/ReserveChain";
import { ErrorBoundary } from "@/components/ErrorBoundary";
import { ConfirmDialog, NodePicker, RenameDialog, ReserveDialog } from "@/components/Dialogs";
import { SetEditor, SetsDialog, SetsPicker } from "@/components/Sets";
import { SettingsDialog } from "@/components/Settings";
import { cn } from "@/lib/utils";
import { isMock } from "@/api";
import { api, useAct, useAppState, useLiveStatus } from "@/hooks";
import { useUi } from "@/store";
import { T } from "@/texts";

/** The chains pop-out window (app_window --app chains: "/?view=chains&popout=1", 16.11.2026). */
const isPopout = () => new URLSearchParams(location.search).get("popout") === "1";

/** POST /api/mod/start (17.11.2026): the chains mod is down -> the backend starts it on the host in the background
 * (mod_host.ensure_running, as the Tk tab click / ServiceWatch.kick). auto - the page saw mod_up=false by itself: the
 * backend also honours settings mods_watchdog; mods_disabled always. null - mock / no answer. */
export async function startChainsMod(auto: boolean): Promise<{ ok?: boolean; started?: boolean; busy?: boolean; reason?: string } | null> {
  if (isMock()) return null;
  try {
    const r = await fetch("/api/mod/start", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ auto }) });
    return r.ok ? await r.json() : null;
  } catch {
    return null;
  }
}

/** embedded: inside the main window shell (#/mods/chains) - no "⌂ vless2socks" / theme buttons (the shell has them);
 * there the ⧉ button opens this view alone in its own native window (POST /api/window/chains). */
export default function App({ embedded = false }: { embedded?: boolean } = {}) {
  const popout = !embedded && isPopout();
  const q = useAppState();
  useLiveStatus();
  const { selectedId, select, theme, toggleTheme, openSets, openSettings, selectMode, setSelectMode, appsPage, openApps, modUp } = useUi();
  const act = useAct();
  // "Резервный узел" off: its service chain is hidden (stopped, not deleted)
  const chains = visibleChains(q.data);
  const meta = q.data?.meta;
  const live = meta?.mode === "live";
  // the banner: SSE "mod" {up} wins; before it - meta.mod_up
  const modDown = modUp === false || (modUp === null && meta?.mod_up === false);
  // the mod is down (live): start it now and every 30 s while it stays down (the backend: one start at a time)
  const [starting, setStarting] = useState(false);
  useEffect(() => {
    if (!modDown || !live || isMock()) { setStarting(false); return; }
    let gone = false;
    const kick = () => void startChainsMod(true).then((r) => { if (!gone) setStarting(!!(r?.started || r?.busy)); });
    kick();
    const t = setInterval(kick, 30000);
    return () => { gone = true; clearInterval(t); };
  }, [modDown, live]);

  useEffect(() => {
    if (!q.data) return;
    // default: the first ordinary chain (the main node stays first in the list, but is not picked by itself)
    // RSV_ID / RSV2_ID - "open the reserve node (2)" before its cid was known (⚙ of the mods, links): its chain
    const alias = selectedId === RSV_ID ? 1 : selectedId === RSV2_ID ? 2 : 0;
    if (alias) {
      const rc = reserveOf(q.data, alias);
      if (rc.on && rc.chain) { select(rc.chain.id); return; }
      // the state with the reserve node on may still be on its way (the switch was just turned on): keep the alias
      if (q.isFetching) return;
    }
    if (!selectedId || !chains.some((c) => c.id === selectedId)) select((chains.find((c) => !c.system_tun && !c.reserve_node) ?? chains[0])?.id ?? null);
  }, [q.data, q.isFetching, selectedId, chains, select]);

  useEffect(() => {
    if (appsPage && q.data && !chains.some((c) => c.id === appsPage)) openApps(null);
  }, [appsPage, chains, q.data, openApps]);

  useEffect(() => {
    const on = () => toast.warning("Бэкенд недоступен - демо-режим (mock)");
    window.addEventListener("v2s-mock-fallback", on);
    return () => window.removeEventListener("v2s-mock-fallback", on);
  }, []);

  const sel = chains.find((c) => c.id === selectedId);
  const appsChain = appsPage ? chains.find((c) => c.id === appsPage) : undefined;
  const checkAll = () => act(() => api.checkAll(), "Проверка всех запущенных цепочек");
  const openPopout = () => {
    if (isMock()) { toast(T.popout_mock); return; }
    api.popoutChains().catch((e: unknown) => toast.error(T.popout_err(e instanceof Error ? e.message : String(e))));
  };

  useEffect(() => {
    if (popout) document.title = T.popout_title;
  }, [popout]);

  return (
    <div className="flex h-full flex-col" data-testid={popout ? "chains-popout" : undefined}>
      <header className="flex min-h-12 shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b bg-card/60 px-4 py-1.5">
        <div className="flex items-center gap-2">
          <Link2 className="size-5 text-primary" />
          <h1 className="text-[15px] font-semibold">{T.head}</h1>
          {meta && (
            <Tip text={live ? T.mode_live_tip : T.mode_sandbox_tip}>
              <span data-testid="mode-badge" data-mode={live ? "live" : "sandbox"}>
                <Badge variant={live ? "ok" : "slow"}>{live ? T.mode_live : T.mode_sandbox}</Badge>
              </span>
            </Tip>
          )}
          {isMock() && <Badge variant="peach">демо-данные</Badge>}
        </div>
        <div className="ml-auto flex flex-wrap items-center gap-1">
          <Tip text={T.select_mode_tip}>
            <Button size="sm" variant={selectMode ? "secondary" : "ghost"} data-testid="btn-select-mode" className={cn(selectMode && "text-primary")} onClick={() => setSelectMode(!selectMode)}>
              <CheckSquare />{T.select_mode}
            </Button>
          </Tip>
          <Tip text={T.check_all_tip}><Button size="sm" variant="ghost" data-testid="btn-check-all" onClick={checkAll}><RotateCw /><span className="hidden sm:inline">{T.check_all}</span></Button></Tip>
          <Tip text={T.sets_btn_tip}><Button size="sm" variant="ghost" data-testid="btn-sets" onClick={() => openSets(true)}><Star /><span className="hidden sm:inline">{T.sets_btn}</span></Button></Tip>
          <Tip text={T.settings_tip}><Button size="icon-sm" variant="ghost" data-testid="btn-settings" onClick={() => openSettings(true)}><Settings /></Button></Tip>
          {!embedded && <Tip text={theme === "dark" ? "Светлая тема" : "Тёмная тема"}>
            <Button size="icon-sm" variant="ghost" data-testid="btn-theme" onClick={toggleTheme}>{theme === "dark" ? <Sun /> : <Moon />}</Button>
          </Tip>}
          <Tip text="Открыть старый вид «Цепочек» (окно Tk)">
            <Button size="sm" variant="ghost" data-testid="btn-old-view" onClick={() => {
              if (isMock()) { toast("Старый вид: в демо-режиме нет"); return; }
              api.showTk().catch((e: unknown) => toast.error(e instanceof Error ? e.message : String(e)));
            }}><History /><span className="hidden sm:inline">Старый вид</span></Button>
          </Tip>
          {embedded && <Tip text={T.popout_tip}>
            <Button size="icon-sm" variant="ghost" data-testid="btn-popout" aria-label={T.popout} onClick={openPopout}><ExternalLink /></Button>
          </Tip>}
          {!embedded && <Tip text="Открыть vless2socks"><Button size="sm" variant="outline" data-testid="btn-main" onClick={() => {
            if (isMock()) { toast("⌂ vless2socks: в демо-режиме нет"); return; }
            api.showMain().then((r) => { if (!r?.ok) toast.error("vless2socks не отвечает"); })
              .catch((e: unknown) => toast.error(e instanceof Error ? e.message : String(e)));
          }}><Home /><span className="hidden sm:inline">{T.go_main}</span></Button></Tip>}
        </div>
      </header>
      {modDown && (
        <div data-testid="banner-mod-down" role="status" className="flex shrink-0 items-center gap-2 border-b border-slow/40 bg-slow/10 px-4 py-2 text-[13px] text-slow">
          <AlertTriangle className="size-4 shrink-0" />
          <span>{T.mod_down}{starting && <span data-testid="banner-mod-starting"> - запускаю службу...</span>}</span>
        </div>
      )}
      <main className="flex min-h-0 flex-1 flex-col md:flex-row">
        {q.isLoading ? (
          <div className="flex flex-1 items-center justify-center text-sm text-muted-foreground">Загрузка…</div>
        ) : q.isError ? (
          <div className="flex flex-1 items-center justify-center text-sm text-destructive">{(q.error as Error).message}</div>
        ) : appsChain ? (
          <ErrorBoundary scope="panel" resetKey={`apps|${appsChain.id}`}>
            <AppsPage chain={appsChain} />
          </ErrorBoundary>
        ) : (
          <>
            <ChainList chains={chains} />
            {sel ? (
              <ErrorBoundary scope="panel" resetKey={`chain|${sel.id}`}>
                <ChainDetail chain={sel} />
              </ErrorBoundary>
            ) : (
              <div className="flex flex-1 items-center justify-center p-8 text-center text-sm text-muted-foreground">{T.empty}</div>
            )}
          </>
        )}
      </main>
      {q.data && (
        <>
          <NodePicker state={q.data} />
          <SetsDialog state={q.data} />
          <SetEditor state={q.data} />
          <SetsPicker state={q.data} />
          <SettingsDialog state={q.data} />
          <ReserveDialog state={q.data} />
        </>
      )}
      <RenameDialog chains={chains} />
      <ConfirmDialog />
    </div>
  );
}
