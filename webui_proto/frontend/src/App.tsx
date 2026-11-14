import { useEffect } from "react";
import { AlertTriangle, CheckSquare, History, Home, Link2, Moon, RotateCw, Settings, Star, Sun } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Tip } from "@/components/ui/tooltip";
import { AppsPage } from "@/components/AppsPage";
import { ChainDetail } from "@/components/ChainDetail";
import { ChainList } from "@/components/ChainList";
import { ErrorBoundary } from "@/components/ErrorBoundary";
import { ConfirmDialog, NodePicker, RenameDialog, ReserveDialog } from "@/components/Dialogs";
import { SetEditor, SetsDialog, SetsPicker } from "@/components/Sets";
import { SettingsDialog } from "@/components/Settings";
import { cn } from "@/lib/utils";
import { isMock } from "@/api";
import { api, useAct, useAppState, useLiveStatus } from "@/hooks";
import { useUi } from "@/store";
import { T } from "@/texts";

export default function App() {
  const q = useAppState();
  useLiveStatus();
  const { selectedId, select, theme, toggleTheme, openSets, openSettings, selectMode, setSelectMode, appsPage, openApps, modUp } = useUi();
  const act = useAct();
  const chains = q.data?.chains ?? [];
  const meta = q.data?.meta;
  const live = meta?.mode === "live";
  // the banner: SSE "mod" {up} wins; before it - meta.mod_up
  const modDown = modUp === false || (modUp === null && meta?.mod_up === false);

  useEffect(() => {
    if (!q.data) return;
    if (!selectedId || !chains.some((c) => c.id === selectedId)) select(chains[0]?.id ?? null);
  }, [q.data, selectedId, chains, select]);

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

  return (
    <div className="flex h-full flex-col">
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
          <Tip text={theme === "dark" ? "Светлая тема" : "Тёмная тема"}>
            <Button size="icon-sm" variant="ghost" data-testid="btn-theme" onClick={toggleTheme}>{theme === "dark" ? <Sun /> : <Moon />}</Button>
          </Tip>
          <Tip text="Открыть старый вид «Цепочек» (окно Tk)">
            <Button size="sm" variant="ghost" data-testid="btn-old-view" onClick={() => {
              if (isMock()) { toast("Старый вид: в демо-режиме нет"); return; }
              api.showTk().catch((e: unknown) => toast.error(e instanceof Error ? e.message : String(e)));
            }}><History /><span className="hidden sm:inline">Старый вид</span></Button>
          </Tip>
          <Tip text="Открыть vless2socks"><Button size="sm" variant="outline" data-testid="btn-main" onClick={() => {
            if (isMock()) { toast("⌂ vless2socks: в демо-режиме нет"); return; }
            api.showMain().then((r) => { if (!r?.ok) toast.error("vless2socks не отвечает"); })
              .catch((e: unknown) => toast.error(e instanceof Error ? e.message : String(e)));
          }}><Home /><span className="hidden sm:inline">{T.go_main}</span></Button></Tip>
        </div>
      </header>
      {modDown && (
        <div data-testid="banner-mod-down" role="status" className="flex shrink-0 items-center gap-2 border-b border-slow/40 bg-slow/10 px-4 py-2 text-[13px] text-slow">
          <AlertTriangle className="size-4 shrink-0" />
          <span>{T.mod_down}</span>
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
