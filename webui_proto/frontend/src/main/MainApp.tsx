/** Shell of the main window web UI: header + left navigation + the active tab (route = location.hash). */
import { Suspense, useEffect, useState } from "react";
import { Moon, Sun, Unplug } from "lucide-react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Tip } from "@/components/ui/tooltip";
import { ErrorBoundary } from "@/components/ErrorBoundary";
import { cn } from "@/lib/utils";
import { useUi } from "@/store";
import { mget, useMainEvent, useMainResume } from "./api";
import { HeaderBar } from "./shared/HeaderBar";
import { useShell } from "./store";
import { TABS } from "./tabs";

interface Meta { mode: "live" | "sandbox"; sandbox: boolean; host_up: boolean; tabs: string[] }

export default function MainApp() {
  const { tab, go } = useShell();
  const { theme, toggleTheme } = useUi();
  const meta = useQuery({ queryKey: ["main", "meta"], queryFn: () => mget<Meta>("/meta"), staleTime: 30_000 });
  const [hostUp, setHostUp] = useState<boolean | null>(null);
  const qc = useQueryClient();
  // the stream reopened after a hidden pause: re-read the tab data its events would have refreshed (one-shot
  // previews - staleTime Infinity - stay as they are)
  useMainResume(() => void qc.invalidateQueries({
    predicate: (q) => q.queryKey[0] === "main" && (q.options as { staleTime?: unknown }).staleTime !== Infinity,
  }));
  useMainEvent("host", (d: { up: boolean }) => setHostUp(!!d?.up));
  useMainEvent("navigate", (d: { tab?: string; sub?: string[] }) => {
    if (d?.tab && TABS.some((t) => t.key === d.tab)) go(d.tab as never, ...(d.sub ?? []));
  });
  const up = hostUp ?? meta.data?.host_up ?? true;
  const live = meta.data?.mode === "live";
  const def = TABS.find((t) => t.key === tab) ?? TABS[0];

  useEffect(() => { document.title = `${def.title} - vless2socks`; }, [def.title]);

  return (
    <div className="flex h-full flex-col" data-testid="main-shell">
      <header className="flex min-h-12 shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b bg-card/60 px-4 py-1.5">
        <h1 className="text-[15px] font-semibold">vless2socks</h1>
        {meta.data && (
          <span data-testid="main-mode" data-mode={meta.data.mode}>
            <Badge variant={live ? "ok" : "slow"}>{live ? "живые данные" : "песочница"}</Badge>
          </span>
        )}
        <div className="ml-auto flex flex-wrap items-center gap-1">
          <HeaderBar />
          <Tip text={theme === "dark" ? "Светлая тема" : "Тёмная тема"}>
            <Button size="icon-sm" variant="ghost" data-testid="main-theme" onClick={toggleTheme}>{theme === "dark" ? <Sun /> : <Moon />}</Button>
          </Tip>
        </div>
      </header>
      {!up && (
        <div className="flex items-center gap-2 border-b bg-destructive/15 px-4 py-1.5 text-sm" data-testid="main-host-down">
          <Unplug className="size-4" />vless2socks не отвечает - данные могут быть устаревшими, действия недоступны
        </div>
      )}
      <div className="flex min-h-0 flex-1">
        <nav className="flex w-52 shrink-0 flex-col gap-0.5 border-r bg-card/40 p-2 max-md:w-14" data-testid="main-nav">
          {TABS.map((t) => (
            <button key={t.key} type="button" data-testid={`nav-${t.key}`} data-active={t.key === def.key || undefined}
              onClick={() => go(t.key)}
              className={cn("flex items-center gap-2.5 rounded-md px-2.5 py-2 text-left text-sm hover:bg-accent",
                t.key === def.key && "bg-accent font-medium text-primary")}>
              <t.icon className="size-4 shrink-0" /><span className="truncate max-md:hidden">{t.title}</span>
            </button>
          ))}
        </nav>
        <main className="min-w-0 flex-1 overflow-auto" data-testid={`main-tab-${def.key}`}>
          <ErrorBoundary scope="panel" resetKey={def.key} testid="main-tab-error">
            <Suspense fallback={<div className="p-6 text-muted-foreground">Загрузка...</div>}>
              <def.Page />
            </Suspense>
          </ErrorBoundary>
        </main>
      </div>
    </div>
  );
}
