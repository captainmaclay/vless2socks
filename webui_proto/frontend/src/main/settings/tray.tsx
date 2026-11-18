/** The tray of the Tk host in the web: its menu as a panel (Options page) and as a header dropdown. The real tray
 * icon stays with the host (SPEC 2.12); here - the same checkboxes and actions. */
import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Monitor } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuCheckboxItem, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Switch } from "@/components/ui/switch";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { errText, mpatch, mpost } from "../api";
import { QK, useTray, type Tray, type TrayItem } from "./api";
import { ConfirmDialog, type Ask } from "./confirm";

export const TRAY_KEY: Record<string, string> = {
  launch_at_startup: "launch_at_startup", start_minimized_tray: "start_minimized_tray",
  wsl_watchdog: "wsl_watchdog_enabled", rs_wsl: "restart_wsl", rs_work: "restart_work_proxy",
  rs_system: "restart_system_proxy", rs_telegram: "restart_telegram_proxy",
};

/** "show" of the host tray shows the Tk window (app.show = gui._do_show): in the web it is the explicit way to the
 * old view (15.11.2026: windows open the web view by default), so it says so instead of the host's "Показать окно". */
export const SHOW_TK_TEXT = "🪟 Старый вид (Tk): показать окно";
const label = (it: TrayItem) => (it.id === "show" ? SHOW_TK_TEXT : it.text);

const ICON_CLS: Record<string, string> = { green: "bg-ok", yellow: "bg-slow", red: "bg-dead", gray: "bg-unknown" };

export const EXIT_ASK = (onYes: () => void): Ask => ({
  title: "Выйти из vless2socks?",
  text: "Все прокси будут остановлены, окно Tk и трей закроются. Веб-вид потеряет связь с приложением.",
  yes: "Выйти", danger: true, onYes,
});

export function useTrayActions() {
  const qc = useQueryClient();
  const toggle = async (id: string, on: boolean) => {
    const key = TRAY_KEY[id];
    try {
      const r = await mpatch<Tray>("/tray", { [key]: on });
      qc.setQueryData(QK.tray, r);
      qc.invalidateQueries({ queryKey: QK.options });
      qc.invalidateQueries({ queryKey: QK.app });
    } catch (e) { toast.error(errText(e)); }
  };
  const action = async (id: string) => {
    try {
      const r = await mpost<{ which?: string[]; opened?: string }>("/tray/action", { id });
      if (id === "show") toast.success("Окно Tk (старый вид) показано");
      else if (r.which) toast.success(`RestartServices: ${r.which.join(", ")}`);
      else if (r.opened) toast.success(`Мод ${r.opened} открыт`);
      qc.invalidateQueries({ queryKey: QK.app });
    } catch (e) { toast.error(errText(e)); }
  };
  const exit = async () => {
    try {
      await mpost("/app/exit", { confirm: true });
      toast.success("vless2socks завершается");
    } catch (e) { toast.error(errText(e)); }
  };
  return { toggle, action, exit };
}

function Row({ it, depth, onToggle, onAction }: { it: TrayItem; depth: number; onToggle: (id: string, on: boolean) => void; onAction: (id: string) => void }) {
  if (!it.visible) return null;
  const checkable = it.checked !== undefined;
  const parent = !!it.children;
  return (
    <>
      <div data-testid={`tray-item-${it.id}`} data-checked={checkable ? String(!!it.checked) : undefined}
        className={cn("flex min-h-9 items-center gap-2 rounded-md px-2 text-[13px]", depth && "ml-5 border-l pl-3",
          !it.enabled && "opacity-50")}>
        <span className={cn("min-w-0 flex-1 truncate", it.danger && "text-destructive", parent && "font-medium text-muted-foreground")}>{label(it)}</span>
        {checkable && (
          <Switch checked={!!it.checked} disabled={!it.enabled} aria-label={label(it)}
            onCheckedChange={(v) => onToggle(it.id, v)} data-testid={`tray-switch-${it.id}`} />
        )}
        {!checkable && !parent && (
          <Button size="xs" variant={it.danger ? "destructive" : "secondary"} disabled={!it.enabled}
            data-testid={`tray-run-${it.id}`} onClick={() => onAction(it.id)}>{it.danger ? "Выйти" : "Выполнить"}</Button>
        )}
      </div>
      {it.children?.map((c) => <Row key={c.id} it={c} depth={depth + 1} onToggle={onToggle} onAction={onAction} />)}
    </>
  );
}

/** The tray menu as a panel (Options page). */
export function TrayPanel() {
  const tray = useTray();
  const { toggle, action, exit } = useTrayActions();
  const [ask, setAsk] = useState<Ask | null>(null);
  const onAction = (id: string) => (id === "exit" ? setAsk(EXIT_ASK(exit)) : action(id));
  if (!tray.data) return <div className="text-sm text-muted-foreground">{tray.error ? errText(tray.error) : "Загрузка..."}</div>;
  const t = tray.data;
  return (
    <div data-testid="tray-panel">
      <div className="mb-2 flex items-center gap-2 text-[13px]" data-testid="tray-icon" data-icon={t.icon}>
        <span className={cn("size-2.5 rounded-full", ICON_CLS[t.icon] ?? "bg-unknown")} />
        <span className="text-muted-foreground">{t.supported ? t.title : "Значка в трее нет (pystray недоступен)"}</span>
      </div>
      <div className="flex flex-col gap-0.5">
        {t.items.map((it) => <Row key={it.id} it={it} depth={0} onToggle={toggle} onAction={onAction} />)}
      </div>
      <ConfirmDialog ask={ask} onClose={() => setAsk(null)} />
    </div>
  );
}

/** The header button: the tray menu as a dropdown. */
export function TrayMenu() {
  const tray = useTray();
  const { toggle, action, exit } = useTrayActions();
  const [ask, setAsk] = useState<Ask | null>(null);
  const items = tray.data?.items ?? [];
  const item = (it: TrayItem): React.ReactNode => {
    if (!it.visible) return null;
    if (it.children) {
      return [
        <DropdownMenuLabel key={`${it.id}-l`}>{label(it)}</DropdownMenuLabel>,
        ...it.children.map((c) => item(c)),
        <DropdownMenuSeparator key={`${it.id}-s`} />,
      ];
    }
    if (it.checked !== undefined)
      return (
        <DropdownMenuCheckboxItem key={it.id} data-testid={`trm-${it.id}`} checked={!!it.checked} disabled={!it.enabled}
          onSelect={(e) => e.preventDefault()} onCheckedChange={(v) => toggle(it.id, !!v)}>{label(it)}</DropdownMenuCheckboxItem>
      );
    return (
      <DropdownMenuItem key={it.id} data-testid={`trm-${it.id}`} disabled={!it.enabled}
        variant={it.danger ? "destructive" : "default"}
        onSelect={() => (it.id === "exit" ? setAsk(EXIT_ASK(exit)) : action(it.id))}>{label(it)}</DropdownMenuItem>
    );
  };
  return (
    <>
      <DropdownMenu>
        <Tip text="Трей: настройки и действия">
          <DropdownMenuTrigger asChild>
            <Button size="icon-sm" variant="ghost" data-testid="hdr-tray" aria-label="Трей">
              <span className="relative">
                <Monitor />
                {tray.data && <span className={cn("absolute -right-0.5 -bottom-0.5 size-2 rounded-full ring-2 ring-card", ICON_CLS[tray.data.icon])} />}
              </span>
            </Button>
          </DropdownMenuTrigger>
        </Tip>
        <DropdownMenuContent align="end" className="max-h-[min(75vh,var(--radix-dropdown-menu-content-available-height))] w-72" data-testid="hdr-tray-menu">
          {tray.data && <DropdownMenuLabel>{tray.data.title}</DropdownMenuLabel>}
          {items.map((it) => item(it))}
        </DropdownMenuContent>
      </DropdownMenu>
      <ConfirmDialog ask={ask} onClose={() => setAsk(null)} />
    </>
  );
}
