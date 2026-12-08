/** "Моды -> Профиль" (#/mods/profiles): the web view of the Пульт профилей window (mods/profiles/profiles_console.py +
 * dialogs.py). Header: link state, + Профиль, S/M/L density, ⇅ sort by {L}, ☑ select (bulk ⬆ GUI_WSL / 🗑), WSL-Restart,
 * ⚙ (Desktop shortcuts, tails), the mod's Tk window. Cards: CLI / GUI / WSL-CLI / Chrome / agy, rename, {L}, email,
 * IP / bridge lines, drag order, menus. Data and actions - the mod (api.ts); the state is polled while open. */
import { useEffect, useMemo, useState } from "react";
import { AppWindow, ArrowDownUp, Download, ExternalLink, Plus, RotateCw, Settings, SquareCheckBig, Upload } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Tip } from "@/components/ui/tooltip";
import {
  DropdownMenu, DropdownMenuCheckboxItem, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { ApiError, errText } from "../../api";
import { MODS_KEY, openMod, setAutostart, type ModInfo } from "../api";
import { ModStatus } from "../ModPage";
import { api, loadDensity, PROF_KEY, saveDensity, useProfiles, useRefresh, type Density, type Kind, type State } from "./api";
import { ProfileCard, type CardCtx } from "./Card";
import { dlg, ProfilesDialogs } from "./dialogs";
import { createFlow, createPinFlow, wslGuiFlow, wslRestartFlow } from "./flows";

/** standalone - rendered in the separate window (ProfilesWindow): no "Отдельное окно" item. */
export function ProfilesSection({ m, standalone }: { m: ModInfo; sub: string[]; standalone?: boolean }) {
  const q = useProfiles();
  const qc = useQueryClient();
  const refresh = useRefresh();
  const [density, setDensity] = useState<Density>(loadDensity);
  const [selecting, setSelecting] = useState(false);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [dragId, setDragId] = useState<number | null>(null);
  const [overId, setOverId] = useState<number | null>(null);
  const d = q.data;
  const rows = useMemo(() => d?.rows ?? [], [d]);

  useEffect(() => {          // checked ids follow the cards (a deleted profile drops out)
    setSelected((s) => {
      const ids = new Set(rows.map((r) => r.id));
      const n = new Set([...s].filter((i) => ids.has(i)));
      return n.size === s.size ? s : n;
    });
  }, [rows]);

  const patch = (fn: (s: State) => State) => qc.setQueryData<State>([...PROF_KEY, "state"], (old) => (old ? fn(old) : old));
  const selectedIds = rows.filter((r) => selected.has(r.id)).map((r) => r.id);
  const withGui = rows.filter((r) => selected.has(r.id) && r.installed.gui).length;

  const saveOrder = async (ids: number[]) => {
    patch((s) => ({ ...s, sort_default: false, rows: ids.map((i) => s.rows.find((r) => r.id === i)!).filter(Boolean) }));
    try {
      const x = await api.order(ids);
      if (d?.sort_default && !x.sort_default) toast.info("⇅ выключена: теперь ваш порядок перетаскиванием");
    } catch (e) {
      toast.error(`Порядок не сохранён: ${errText(e)}`);
    }
    refresh();
  };
  const move = (id: number, dir: -1 | 1) => {
    const ids = rows.map((r) => r.id);
    const i = ids.indexOf(id);
    const j = i + dir;
    if (i < 0 || j < 0 || j >= ids.length) return;
    [ids[i], ids[j]] = [ids[j], ids[i]];
    void saveOrder(ids);
  };
  const dropOn = (target: number) => {
    if (dragId == null || dragId === target) return;
    const ids = rows.map((r) => r.id).filter((i) => i !== dragId);
    const from = rows.findIndex((r) => r.id === dragId);
    const to = rows.findIndex((r) => r.id === target);
    const at = ids.indexOf(target);
    ids.splice(from < to ? at + 1 : at, 0, dragId);
    void saveOrder(ids);
  };
  const setButtons = async (order: Kind[]) => {
    patch((s) => ({ ...s, buttons: order }));
    try { await api.view({ buttons: order }); } catch (e) { toast.error(errText(e)); }
    refresh();
  };
  const toggleSort = async () => {
    if (!d) return;
    const on = !d.sort_default;
    patch((s) => ({ ...s, sort_default: on }));
    try { await api.view({ sort_default: on }); } catch (e) { toast.error(errText(e)); }
    refresh();
  };
  const toggleDesktop = async () => {
    if (!d) return;
    try {
      await api.view({ desktop_shortcuts: !d.desktop_shortcuts });
      toast.success(`Ярлыки Vendor C на Рабочем столе: ${!d.desktop_shortcuts ? "включены" : "выключены"}`);
    } catch (e) { toast.error(errText(e)); }
    refresh();
  };
  const openWindow = async () => {
    try {
      await api.openWindow();
      toast.success("Пульт профилей: отдельное окно открывается");
    } catch (e) { toast.error(errText(e)); }
  };
  const toggleSelecting = () => { setSelecting((v) => !v); setSelected(new Set()); };
  const pickDensity = (v: Density) => { setDensity(v); saveDensity(v); };

  const err = q.error;
  const modDown = err instanceof ApiError && (err.code === "mod_down" || err.code === "mod_old");
  const ctxBase = {
    density, buttons: d?.buttons ?? (["wslcli", "cli", "gui"] as Kind[]), selecting, selected, selectedIds, refresh,
    toggleSelected: (id: number) => setSelected((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; }),
    toggleSelecting, move, setButtons,
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col" data-testid="mods-section-profiles">
      <div className="shrink-0 border-b bg-card/30 px-3 py-2">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5">
          <span className="font-semibold" data-testid="prof-title">{m.icon} Пульт профилей</span>
          <Tip text={d?.live ? "vless2socks: подключено" : "vless2socks не отвечает - состояние узлов неизвестно"}>
            <span className={cn("size-2 rounded-full", d?.live ? "bg-ok" : "bg-muted-foreground/50")} data-testid="prof-link" data-live={d?.live || undefined} />
          </Tip>
          {d && <span className="text-xs text-muted-foreground" data-testid="prof-count">{rows.length} проф.</span>}
          <span className="text-xs max-sm:hidden"><ModStatus m={m} /></span>
          <span className="flex-1" />
          <Button size="xs" data-testid="prof-create" onClick={() => void createFlow(refresh)} disabled={!d}><Plus />Профиль</Button>
          <DropdownMenu>
            <Tip text="Настройки пульта">
              <DropdownMenuTrigger asChild>
                <Button size="icon-xs" variant="ghost" data-testid="prof-gear" disabled={!d}><Settings /></Button>
              </DropdownMenuTrigger>
            </Tip>
            <DropdownMenuContent align="end" data-testid="prof-gear-menu" className="max-w-[min(380px,var(--radix-dropdown-menu-content-available-width),calc(100vw-16px))]">
              <DropdownMenuCheckboxItem checked={!!d?.desktop_shortcuts} data-testid="prof-gear-desktop" onSelect={() => void toggleDesktop()}>
                Создавать ярлыки инстансов Вендора на Рабочем столе
              </DropdownMenuCheckboxItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem data-testid="prof-gear-tails" onSelect={() => dlg.tails()}>
                🧹 Хвосты удалённых профилей…{d?.retired.length ? ` (${d.retired.length})` : ""}
              </DropdownMenuItem>
              <DropdownMenuItem data-testid="prof-gear-create-pin" onSelect={() => createPinFlow(refresh)}>+ Новый SystemProfile и закрепить…</DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem data-testid="prof-gear-backup-export" onSelect={() => dlg.backupExport()}>
                <Download />Экспорт профилей (.v2sprof)…
              </DropdownMenuItem>
              <DropdownMenuItem data-testid="prof-gear-backup-import" onSelect={() => dlg.backupImport()}>
                <Upload />Импорт профилей (.v2sprof)…
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              {m.autostart && (
                <DropdownMenuCheckboxItem checked={m.autostart.value} data-testid="prof-gear-autostart"
                  onSelect={async () => {
                    try { await setAutostart(m.id, !m.autostart!.value); } catch (e) { toast.error(errText(e)); }
                    void qc.invalidateQueries({ queryKey: MODS_KEY });
                  }}>Запускать мод вместе с vless2socks</DropdownMenuCheckboxItem>
              )}
              {!standalone && (
                <DropdownMenuItem data-testid="prof-gear-separate" onSelect={() => void openWindow()}><AppWindow />Отдельное окно</DropdownMenuItem>
              )}
              <DropdownMenuItem data-testid="prof-gear-window" onSelect={() => void openMod(m.id, m.title)}><ExternalLink />Открыть окно мода (Tk)</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
        <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
          <div className="flex rounded-md border p-0.5" role="radiogroup" aria-label="Плотность карточек" data-testid="prof-density">
            {(["S", "M", "L"] as Density[]).map((v) => (
              <button key={v} type="button" role="radio" aria-checked={density === v} data-testid={`prof-density-${v}`}
                title={{ S: "S - одна строка, короткие кнопки", M: "M - две строки", L: "L - с узлом SystemProxy" }[v]}
                onClick={() => pickDensity(v)}
                className={cn("h-6 min-w-7 rounded px-1.5 text-xs font-semibold", density === v ? "bg-accent text-foreground" : "text-muted-foreground hover:text-foreground")}>{v}</button>
            ))}
          </div>
          <Tip text={d?.sort_default ? "Сортировка: по номеру ({L}). Нажмите - вернуть ваш порядок drag and drop"
            : "Сортировка: ваш порядок drag and drop. Нажмите - отсортировать по номеру ({L})"}>
            <Button size="xs" variant={d?.sort_default ? "secondary" : "ghost"} data-testid="prof-sort" data-on={d?.sort_default || undefined}
              className={d?.sort_default ? "text-primary" : "text-muted-foreground"} disabled={!d} onClick={() => void toggleSort()}><ArrowDownUp />{"{L}"}</Button>
          </Tip>
          <span className="flex-1" />
          <Tip text="Экспорт профилей в переносимый файл .v2sprof (совместим с vless2socksLite)">
            <Button size="xs" variant="ghost" className="text-muted-foreground" data-testid="prof-backup-export" disabled={!d}
              onClick={() => dlg.backupExport()}><Download /><span className="max-md:hidden">Экспорт</span></Button>
          </Tip>
          <Tip text="Импорт профилей из файла .v2sprof (из vless2socks или vless2socksLite)">
            <Button size="xs" variant="ghost" className="text-muted-foreground" data-testid="prof-backup-import" disabled={!d}
              onClick={() => dlg.backupImport()}><Upload /><span className="max-md:hidden">Импорт</span></Button>
          </Tip>
          <Tip text="Перезапустить WSL (wsl --shutdown): чинит зависший WSLg, когда GUI-профили не открываются. Закроет все WSL-окна и WSL-CLI">
            <Button size="xs" variant="ghost" className="text-muted-foreground" data-testid="prof-wsl-restart" disabled={!d}
              onClick={() => void wslRestartFlow(refresh)}><RotateCw /><span className="max-sm:hidden">{density === "S" ? "WSL" : "WSL-Restart"}</span><span className="sm:hidden">WSL</span></Button>
          </Tip>
          <Tip text="Выделить профили (массовые действия)">
            <Button size="xs" variant={selecting ? "secondary" : "outline"} className="border-purple/50 text-purple" data-testid="prof-select"
              data-on={selecting || undefined} disabled={!d} onClick={toggleSelecting}><SquareCheckBig /><span className="max-sm:hidden">{selecting ? "Готово" : "Выделить"}</span></Button>
          </Tip>
        </div>
        {selecting && (
          <div className="mt-1.5 flex flex-wrap items-center gap-1.5 rounded-md bg-muted/50 px-2 py-1" data-testid="prof-selbar">
            <Button size="xs" variant="ghost" data-testid="prof-sel-all" onClick={() => setSelected(new Set(rows.map((r) => r.id)))}>☑ Все</Button>
            <Button size="xs" variant="ghost" data-testid="prof-sel-none" onClick={() => setSelected(new Set())}>☐ Снять</Button>
            <span className="text-xs font-semibold text-muted-foreground" data-testid="prof-sel-count">✓ {selected.size}{selected.size ? ` · GUI ${withGui}` : ""}</span>
            <span className="flex-1" />
            {selected.size > 1 && (
              <Tip text="Удалить отмеченные профили со всеми наборами CLI / GUI / WSL-CLI (окно с промптом)">
                <Button size="xs" variant="destructive" data-testid="prof-bulk-delete" onClick={() => dlg.remove(selectedIds)}>🗑</Button>
              </Tip>
            )}
            <Tip text="Обновить GUI_WSL версию (Claude Desktop в WSL) у отмеченных профилей">
              <Button size="xs" variant="outline" className={cn("border-purple/50", withGui ? "text-purple" : "text-muted-foreground")}
                data-testid="prof-bulk-wslgui" onClick={() => void wslGuiFlow(selectedIds, refresh)}>⬆ GUI_WSL</Button>
            </Tip>
          </div>
        )}
        {d && (
          <div className="mt-1 text-[11px] text-muted-foreground" data-testid="prof-status">
            vless2socks: {d.live ? "подключено" : "не запущен - состояние узлов неизвестно"}{d.error ? ` · ${d.error}` : ""}{d.mock ? " · песочница" : ""}
          </div>
        )}
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto grid max-w-[900px] gap-2 p-3">
          {q.isLoading && <div className="p-4 text-muted-foreground">Загрузка...</div>}
          {err && (
            <div className="rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-sm" data-testid="prof-error" data-code={(err as ApiError).code}>
              <div className="whitespace-pre-line text-destructive">{errText(err)}</div>
              {modDown && (
                <Button size="sm" variant="outline" className="mt-2" data-testid="prof-error-open"
                  onClick={async () => { await openMod(m.id, m.title, undefined, qc); setTimeout(refresh, 2500); }}><ExternalLink />Открыть окно мода</Button>
              )}
            </div>
          )}
          {d && !rows.length && (
            <div className="p-6 text-center text-sm text-muted-foreground" data-testid="prof-empty">
              {d.error || "Профилей (SystemProfile) пока нет - создайте кнопкой «+ Профиль» в этом заголовке."}
            </div>
          )}
          {rows.map((r, i) => {
            const c: CardCtx = { ...ctxBase, first: i === 0, last: i === rows.length - 1 };
            return (
              <ProfileCard key={r.id} r={r} c={c} drag={{
                draggable: rows.length > 1,
                onDragStart: (e) => { setDragId(r.id); e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("application/x-prof-card", String(r.id)); },
                onDragOver: (e) => { if (dragId != null) { e.preventDefault(); setOverId(r.id); } },
                onDrop: (e) => { if (dragId == null) return; e.preventDefault(); dropOn(r.id); setDragId(null); setOverId(null); },
                onDragEnd: () => { setDragId(null); setOverId(null); },
                over: overId === r.id && dragId !== r.id, dragging: dragId === r.id,
              }} />
            );
          })}
        </div>
      </div>
      <ProfilesDialogs />
    </div>
  );
}
