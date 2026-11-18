/** Header actions of the shell (right side), owned by the "settings" tab agent: WorkSpace selector, counter,
 * RestartServices (split button with its flags), Refresh, update badge, "Старый вид" (the Tk window), the host log,
 * the tray menu. One row; on narrow screens - icons only. Data: GET /app/state + SSE "app". */
import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { AppWindow, ArrowUpCircle, ChevronDown, FolderKanban, Loader2, RefreshCw, RotateCcw, ScrollText } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuCheckboxItem, DropdownMenuContent, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Switch } from "@/components/ui/switch";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { errText, mget, mpost, mput } from "../api";
import { useShell } from "../store";
import { QK, useAppState, type AppState, type Service } from "../settings/api";
import { TrayMenu } from "../settings/tray";
import { LogPanel, useLog, useLogFeed, useUnseen } from "./LogPanel";

const SERVICES: { key: Service; icon: string; label: string }[] = [
  { key: "wsl", icon: "🐧", label: "Restart WSL" },
  { key: "work", icon: "💼", label: "Restart WorkProxy" },
  { key: "system", icon: "⚙️", label: "Restart SystemProxy" },
  { key: "telegram", icon: "✈️", label: "Restart TelegramProxy" },
];

interface WsList { current: string; all: number; items: { id: string; name: string; count: number }[] }

function WorkspaceMenu({ st }: { st: AppState }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const list = useQuery({ queryKey: QK.ws, queryFn: () => mget<WsList>("/app/workspaces"), enabled: open });
  const pick = async (id: string) => {
    try {
      const r = await mput<WsList>("/app/workspace", { id });
      qc.setQueryData(QK.ws, r);
      qc.invalidateQueries({ queryKey: QK.app });
      qc.invalidateQueries({ queryKey: ["main", "overview"] });
    } catch (e) { toast.error(errText(e)); }
  };
  const cur = list.data?.current ?? st.counts.scope;
  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <Tip text="WorkSpace: какие прокси показаны и считаются (и область Watcher)">
        <DropdownMenuTrigger asChild>
          <Button size="sm" variant="secondary" data-testid="hdr-workspace" data-ws={st.workspace?.id ?? ""} className="max-w-48">
            <FolderKanban /><span className="truncate max-sm:hidden">{st.workspace?.name ?? "Все прокси"}</span><ChevronDown className="opacity-60" />
          </Button>
        </DropdownMenuTrigger>
      </Tip>
      <DropdownMenuContent align="start" data-testid="hdr-ws-menu">
        <DropdownMenuLabel>WorkSpace</DropdownMenuLabel>
        <DropdownMenuCheckboxItem data-testid="hdr-ws-all" checked={cur === ""} onCheckedChange={() => pick("")}>
          Все прокси <span className="ml-auto pl-3 text-muted-foreground tabular">{list.data?.all ?? st.counts.all}</span>
        </DropdownMenuCheckboxItem>
        {list.data?.items.length ? <DropdownMenuSeparator /> : null}
        {list.data?.items.map((w) => (
          <DropdownMenuCheckboxItem key={w.id} data-testid={`hdr-ws-${w.id}`} checked={cur === w.id} onCheckedChange={() => pick(w.id)}>
            🗂 {w.name} <span className="ml-auto pl-3 text-muted-foreground tabular">{w.count}</span>
          </DropdownMenuCheckboxItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function RestartServices({ st }: { st: AppState }) {
  const qc = useQueryClient();
  const busy = st.services.busy;
  const [done, setDone] = useState(false);
  const prev = useRef(busy);
  useEffect(() => {
    if (prev.current && !busy) {
      setDone(true);
      toast.success("RestartServices: готово");
      const t = setTimeout(() => setDone(false), 2500);
      prev.current = busy;
      return () => clearTimeout(t);
    }
    prev.current = busy;
  }, [busy]);
  const patchState = (p: Partial<AppState["services"]>) =>
    qc.setQueryData<AppState>(QK.app, (s) => (s ? { ...s, services: { ...s.services, ...p } } : s));
  const run = async (only?: Service) => {
    try {
      const r = await mpost<{ which: string[] }>("/app/services/restart", only ? { only } : {});
      patchState({ busy: true });
      toast.info(`RestartServices: ${r.which.join(", ")}`);
    } catch (e) { toast.error(errText(e)); }
  };
  const flag = async (k: Service, v: boolean) => {
    try {
      const r = await mput<{ flags: Record<Service, boolean> }>("/app/services/flags", { [k]: v });
      patchState({ flags: r.flags });
      qc.invalidateQueries({ queryKey: QK.tray });
      qc.invalidateQueries({ queryKey: QK.options });
    } catch (e) { toast.error(errText(e)); }
  };
  return (
    <div className="flex items-center" data-testid="hdr-restart-group">
      <Tip text="Перезапустить отмеченные сервисы (WSL, WorkProxy, SystemProxy, TelegramProxy)">
        <Button size="sm" variant={done ? "success" : "default"} className="rounded-r-none" disabled={busy}
          data-testid="hdr-restart" data-busy={busy || undefined} onClick={() => run()}>
          {busy ? <Loader2 className="animate-spin" /> : <RotateCcw />}
          <span className="max-md:hidden">{busy ? "Перезапуск..." : done ? "Готово" : "RestartServices"}</span>
        </Button>
      </Tip>
      <Popover>
        <PopoverTrigger asChild>
          <Button size="sm" variant="default" className="rounded-l-none border-l border-primary-foreground/25 px-1.5"
            data-testid="hdr-restart-menu" aria-label="Настройки RestartServices"><ChevronDown /></Button>
        </PopoverTrigger>
        <PopoverContent align="end" className="w-80" data-testid="rs-menu">
          <div className="mb-2 text-sm font-medium">⚙️ Настройки RestartServices</div>
          <div className="flex flex-col gap-1">
            {SERVICES.map((s) => (
              <div key={s.key} className="flex items-center gap-2">
                <Tip text={`Перезапустить только ${s.label.replace("Restart ", "")}`}>
                  <button type="button" data-testid={`rs-run-${s.key}`} disabled={busy}
                    className="flex-1 rounded px-1.5 py-1 text-left text-[13px] text-primary hover:bg-accent hover:underline disabled:opacity-45"
                    onClick={() => run(s.key)}>{s.icon} {s.label}</button>
                </Tip>
                <Switch data-testid={`rs-flag-${s.key}`} checked={!!st.services.flags[s.key]} aria-label={s.label}
                  onCheckedChange={(v) => flag(s.key, v)} />
              </div>
            ))}
          </div>
          <p className="mt-2 text-xs text-muted-foreground" data-testid="rs-hint">Галочки - общий перезапуск; клик по названию - только этот сервис</p>
        </PopoverContent>
      </Popover>
    </div>
  );
}

export function HeaderBar() {
  const { go } = useShell();
  const qc = useQueryClient();
  const st = useAppState();
  useLogFeed();
  const logOpen = useLog((s) => s.open);
  const setLogOpen = useLog((s) => s.setOpen);
  const unseen = useUnseen();
  const s = st.data;

  const refresh = async () => {
    try {
      await mpost("/app/refresh");
      qc.invalidateQueries({ queryKey: ["main"] });
      toast.success("Интерфейс обновлён");
    } catch (e) { toast.error(errText(e)); }
  };
  const showTk = async () => {
    try {
      await mpost("/app/show");
      toast.success("Окно Tk (старый вид) показано");
      qc.invalidateQueries({ queryKey: QK.app });
    } catch (e) { toast.error(errText(e)); }
  };

  return (
    <div className="flex flex-wrap items-center gap-1.5" data-testid="hdr">
      {s && (
        <>
          <WorkspaceMenu st={s} />
          <span data-testid="hdr-count" data-total={s.counts.total} data-running={s.counts.running}
            className="px-1 text-[13px] text-muted-foreground tabular">
            <span className="max-sm:hidden">Вкладок: </span><b className="text-foreground">{s.counts.total}</b>
            <span className="max-sm:hidden"> | Активных: </span><span className="sm:hidden"> / </span>
            <b className="text-ok">{s.counts.running}</b>
          </span>
          {s.update.available && (
            <Tip text={`Доступна версия ${s.update.version}`}>
              <Button size="sm" variant="ghost" className="text-purple" data-testid="hdr-update" onClick={() => go("update")}>
                <ArrowUpCircle /><span className="max-md:hidden">Обновить {s.update.version}</span>
              </Button>
            </Tip>
          )}
          <RestartServices st={s} />
        </>
      )}
      {st.error && !s && <span className="text-xs text-destructive" data-testid="hdr-error">{errText(st.error)}</span>}
      <Tip text="Обновить интерфейс (Обзор, карточки модов, блокировки маршрутов); прокси не перезапускаются">
        <Button size="icon-sm" variant="ghost" data-testid="hdr-refresh" onClick={refresh} aria-label="Обновить интерфейс"><RefreshCw /></Button>
      </Tip>
      <Tip text="Старый вид: показать окно Tk">
        <Button size="icon-sm" variant="ghost" data-testid="hdr-oldview" onClick={showTk} aria-label="Старый вид"><AppWindow /></Button>
      </Tip>
      <Tip text="Журнал приложения">
        <Button size="icon-sm" variant={logOpen ? "secondary" : "ghost"} data-testid="hdr-log" aria-pressed={logOpen}
          onClick={() => setLogOpen(!logOpen)} aria-label="Журнал" className="relative">
          <ScrollText />
          {unseen > 0 && !logOpen && (
            <span data-testid="hdr-log-unseen" className={cn("absolute -top-0.5 -right-0.5 min-w-4 rounded-full bg-primary px-1 text-[10px] leading-4 text-primary-foreground tabular")}>
              {unseen > 99 ? "99+" : unseen}
            </span>
          )}
        </Button>
      </Tip>
      <TrayMenu />
      <LogPanel />
    </div>
  );
}
