/** Обзор: header, Watcher bar + menu, view bar (modes, ⇅, filter, group tabs), actions bar, selection bar. */
import { useState } from "react";
import { ChevronDown, ChevronUp, Eye, Filter, FolderPlus, ListChecks, Plus, RefreshCw, Send, Link2, ArrowUpDown, X, Play, Square, Trash2, FolderOpen } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Tip } from "@/components/ui/tooltip";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import {
  DropdownMenu, DropdownMenuCheckboxItem, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useShell } from "../store";
import { api, copyText, OV_KEY, useRun, type CardRow, type ModHeaderRow, type OvState, type PickerRow, type Watcher } from "./api";
import { migrateFlow, useRefresh } from "./Card";
import { choose, confirmYes, deleteGroupFlow, deleteProxiesFlow, newGroupFlow, renameGroupFlow } from "./dialogs";
import { AppsMenu, GroupMenu, useModAction } from "./Rows";

// ── header ──
export function OverviewHeader() {
  const run = useRun();
  const stopAll = async () => {
    if (!(await confirmYes("Остановить все", "Остановить все запущенные прокси? Сессии, которые идут через них (в т.ч. Claude через SystemProxy), оборвутся.",
      "Остановить все", "ov-stop-all-confirm", true))) return;
    void run(() => api.stop({ all: true }), (x) => `⏹ Остановлено: ${x.stopped}`);
  };
  return (
    <div className="flex flex-wrap items-start gap-3">
      <div className="min-w-0 flex-1">
        <h2 className="text-lg font-semibold" data-testid="ov-title">Активные SOCKS5 туннели и гео-обзор</h2>
        <p className="text-[13px] text-muted-foreground max-md:hidden">Мониторинг всех настроенных SOCKS5 прокси, портов и стран внешнего IP</p>
      </div>
      <div className="flex flex-wrap gap-1.5">
        <Button size="sm" variant="success" data-testid="ov-start-all"
          onClick={() => void run(() => api.start({ all: true }), (x) => `▶ Запуск: ${x.queued}` + (x.reserved.length ? ` · 🔒 не запускаются (резерв цепочки): ${x.reserved.map((r) => r.name).join(", ")}` : ""))}>
          <Play />Запустить все</Button>
        <Button size="sm" variant="destructive" data-testid="ov-stop-all" onClick={() => void stopAll()}><Square />Остановить все</Button>
        <Button size="sm" variant="outline" data-testid="ov-refresh-geo"
          onClick={() => void run(() => api.refreshGeo(), (x) => `🔄 Обновление гео: ${x.count}`)}><RefreshCw />Обновить все гео</Button>
      </div>
    </div>
  );
}

// ── Watcher ──
const PILL_CLS = { ok: "bg-ok/15 text-ok", partial: "bg-slow/15 text-slow", down: "bg-dead/15 text-dead", none: "bg-muted text-muted-foreground" };

export function WatcherBar({ w }: { w: Watcher }) {
  const run = useRun();
  const [open, setOpen] = useState(false);
  const [outside, setOutside] = useState(0);
  const ar = w.auto_rotation.enabled;
  const toggleAr = async () => {
    const r = await run(() => api.autoRotation(!ar));
    if (r && !ar && r.outside > 0) setOutside(r.outside);
  };
  return (
    <div className="flex flex-wrap items-center gap-2" data-testid="ov-watcher">
      <div className="flex">
        <Button size="xs" variant={w.enabled ? "success" : "secondary"} className="rounded-r-none" data-testid="ov-watcher-btn" data-on={w.enabled || undefined}
          onClick={() => void run(() => api.watcher(!w.enabled), w.enabled ? "👁 Watcher выключен" : "👁 Watcher включён")}><Eye />Watcher</Button>
        <Popover open={open} onOpenChange={setOpen}>
          <PopoverTrigger asChild>
            <Button size="xs" variant={w.enabled ? "success" : "secondary"} className="rounded-l-none border-l border-background/40 px-1.5" data-testid="ov-watcher-menu-btn">
              {open ? <ChevronUp /> : <ChevronDown />}
            </Button>
          </PopoverTrigger>
          <PopoverContent align="start" className="w-[380px] p-1.5" data-testid="ov-watcher-menu">
            <button type="button" className="w-full rounded-md px-2 py-1.5 text-left hover:bg-accent" data-testid="ov-wm-auto-rotation" data-on={ar || undefined}
              onClick={() => void toggleAr()}>
              <div className="flex items-center gap-2 text-[13px] font-medium"><span className="w-4">{ar ? "✓" : ""}</span>⟳  Авто-ротация
                <span className="ml-auto text-xs text-muted-foreground">{w.auto_rotation.vless} + {w.auto_rotation.awg}</span></div>
              <div className="pl-6 text-xs text-muted-foreground">{w.auto_rotation.desc}</div>
            </button>
            {[w.menu.all, ...w.menu.groups].map((it, i) => (
              <div key={it.key}>
                {i === 1 && <div className="px-2 pt-2 pb-1 text-[11px] font-semibold text-muted-foreground">ГРУППЫ</div>}
                {i === 0 && <div className="h-px bg-border my-1" />}
                <button type="button" data-testid={it.key === "all" ? "ov-wm-target-all" : `ov-wm-target-group-${it.id}`} data-checked={it.checked || undefined}
                  onClick={() => void run(() => api.watcherTarget(it.key))}
                  className={cn("flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-[13px] hover:bg-accent", ar && "text-muted-foreground")}>
                  <span className="w-4">{it.checked ? "✓" : ""}</span>{it.key === "all" ? "◉" : "📁"}  {it.label}
                  <span className="ml-auto text-xs text-muted-foreground">{ar ? w.menu.inactive : it.count}</span>
                </button>
                {i === 0 && (
                  <>
                    <div className="px-2 pt-2 pb-1 text-[11px] font-semibold text-muted-foreground">ФЛАГИ</div>
                    <div className="px-2 pb-1 text-xs text-muted-foreground">{w.menu.always}</div>
                  </>
                )}
              </div>
            ))}
            {!w.menu.groups.length && <div className="px-2 py-1 text-xs text-muted-foreground">Групп пока нет</div>}
            <div className="mt-1 border-t px-2 pt-1.5 text-xs text-muted-foreground">{w.menu.hint}</div>
          </PopoverContent>
        </Popover>
      </div>
      <div className="h-5 w-px bg-border" />
      {w.pills.map((p) => (
        <span key={p.key} data-testid={`ov-pill-${p.key}`} data-state={p.state}
          className={cn("rounded-full px-2 py-0.5 text-xs font-medium tabular", PILL_CLS[p.state])}>
          {p.icon} {p.label} {p.total ? `${p.up}/${p.total}` : " —"}
        </span>
      ))}
      <Dialog open={outside > 0} onOpenChange={(o) => { if (!o) setOutside(0); }}>
        <DialogContent data-testid="ov-ar-stop">
          <DialogHeader><DialogTitle>Авто-ротация</DialogTitle></DialogHeader>
          <p className="text-[13px]">Остановить {outside} прокси вне пула Авто-ротации?</p>
          <DialogFooter>
            <Button variant="outline" data-testid="ov-ar-stop-no" onClick={() => setOutside(0)}>Нет</Button>
            <Button data-testid="ov-ar-stop-yes" onClick={() => { setOutside(0); void run(() => api.stopOutside(), (x) => `Останавливается: ${x.stopping}`); }}>Да</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

// ── view bar ──
export function ViewBar({ s }: { s: OvState }) {
  const run = useRun();
  const refresh = useRefresh();
  const v = s.view;
  const [picker, setPicker] = useState(false);
  const [drag, setDrag] = useState<string | null>(null);
  const [over, setOver] = useState<string | null>(null);
  const tabMode = v.mode.startsWith("group:") ? v.mode.slice(6) : "";
  const ft = v.filter_target;
  const filtered = !!ft || v.filter.by_type;
  const dropOn = (target: string) => {
    if (!drag || drag === target) return;
    const ids = s.tabs.map((t) => t.id).filter((i) => i !== drag);
    const from = s.tabs.findIndex((t) => t.id === drag);
    const to = s.tabs.findIndex((t) => t.id === target);
    const at = ids.indexOf(target);
    ids.splice(from < to ? at + 1 : at, 0, drag);
    void run(() => api.tabsOrder(ids));
  };
  const opts = s.filter_options;
  const section = (sec: string, title: string, empty: string) => {
    const items = opts.filter((o) => o.section === sec);
    return (
      <>
        <DropdownMenuSeparator />
        <DropdownMenuLabel>{items.length ? title : `${title}: ${empty}`}</DropdownMenuLabel>
        {items.map((o) => (
          <DropdownMenuItem key={o.ref} data-testid={`ov-filter-item-${o.ref}`} data-checked={v.filter.ref === o.ref || undefined}
            onSelect={() => void run(() => api.view({ filter_ref: o.ref }))}>
            <span className="w-4">{v.filter.ref === o.ref ? "✓" : ""}</span>{o.icon} {o.name || "Другие"} ({o.count})
          </DropdownMenuItem>
        ))}
      </>
    );
  };
  return (
    <div className="flex flex-wrap items-center gap-1.5" data-testid="ov-viewbar">
      <div className="flex rounded-md border bg-card p-0.5">
        {([["list", "☰ Списком", "ov-view-list"], ["groups", "🗂 По группам", "ov-view-groups"]] as const).map(([m, label, tid]) => (
          <button key={m} type="button" data-testid={tid} data-active={v.mode === m || undefined}
            onClick={() => void run(() => api.view({ mode: m }))}
            className={cn("rounded px-2.5 py-1 text-[13px]", v.mode === m ? "bg-primary/15 font-medium text-primary" : "hover:bg-accent")}>{label}</button>
        ))}
      </div>
      <Tip text={v.sort_default ? "Сортировка по номеру (#). Нажмите - свой порядок (перетаскивание)" : "Свой порядок (перетаскивание). Нажмите - сортировать по номеру (#)"}>
        <Button size="icon-sm" variant="ghost" data-testid="ov-sort-default" data-on={v.sort_default || undefined}
          className={cn(v.sort_default && "bg-accent text-primary")} onClick={() => void run(() => api.view({ sort_default: !v.sort_default }))}><ArrowUpDown /></Button>
      </Tip>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button size="sm" variant={filtered ? "secondary" : "ghost"} data-testid="ov-filter-btn" className={cn(filtered && "text-primary")}>
            <Filter />{ft ? `${ft.icon} ${ft.name} · ${v.filter_count}` : "Фильтр: все"}{v.filter.by_type ? " ⇣" : ""}
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" className="max-h-[min(70vh,var(--radix-dropdown-menu-content-available-height))]" data-testid="ov-filter-menu">
          <DropdownMenuItem data-testid="ov-filter-item-all" onSelect={() => void run(() => api.view({ filter_ref: "" }))}>
            <span className="w-4">{!v.filter.ref ? "✓" : ""}</span>Все прокси ({opts.find((o) => o.section === "all")?.count ?? 0})
          </DropdownMenuItem>
          {section("type", "Тип подключения", "")}
          {section("group", "Группы", "групп пока нет")}
          {section("set", "Избранное (цепочки)", "наборов избранного пока нет")}
          <DropdownMenuSeparator />
          <DropdownMenuCheckboxItem checked={v.filter.by_type} data-testid="ov-filter-by-type"
            onSelect={() => void run(() => api.view({ by_type: !v.filter.by_type }))}>Сортировать по типу</DropdownMenuCheckboxItem>
          <DropdownMenuCheckboxItem checked={v.running_first} data-testid="ov-filter-running-first"
            onSelect={() => void run(() => api.view({ running_first: !v.running_first }))}>Включённые сверху</DropdownMenuCheckboxItem>
        </DropdownMenuContent>
      </DropdownMenu>
      {s.tabs.length > 0 && <div className="h-5 w-px bg-border" />}
      {s.tabs.map((t) => {
        const chip = (
          <div key={t.id} role="tab" draggable data-testid={`ov-tab-${t.id}`} data-active={tabMode === t.id || undefined}
            onDragStart={() => setDrag(t.id)} onDragOver={(e) => { if (drag) { e.preventDefault(); setOver(t.id); } }}
            onDrop={(e) => { e.preventDefault(); dropOn(t.id); setDrag(null); setOver(null); }} onDragEnd={() => { setDrag(null); setOver(null); }}
            className={cn("flex cursor-pointer items-center gap-1 rounded-full border py-0.5 pr-1 pl-2.5 text-[13px]",
              tabMode === t.id ? "border-primary/50 bg-primary/10 font-medium text-primary" : "bg-card hover:bg-accent",
              drag === t.id && "opacity-50", over === t.id && drag !== t.id && "ring-2 ring-primary/40")}
            onClick={() => void run(() => api.view({ mode: `group:${t.id}` }))}>
            <span aria-hidden>{t.icon}</span>{t.title}
            <button type="button" className="rounded-full p-0.5 text-muted-foreground hover:bg-accent hover:text-foreground" data-testid={`ov-tab-close-${t.id}`}
              onClick={(e) => { e.stopPropagation(); void run(() => api.tabClose(t.id)); }}><X className="size-3" /></button>
          </div>
        );
        if (!t.system) return <GroupMenu key={t.id} gid={t.id} name={t.title} workspaces={s.workspaces} done={refresh}>{chip}</GroupMenu>;
        if (t.id === "sys:apps") return <AppsMenu key={t.id}>{chip}</AppsMenu>;
        return chip;
      })}
      <Button size="sm" variant="ghost" data-testid="ov-add-tab" onClick={() => setPicker(true)}><Plus />Группа</Button>
      {picker && <TabPickerDialog onClose={() => setPicker(false)} />}
    </div>
  );
}

function TabPickerDialog({ onClose }: { onClose: () => void }) {
  const run = useRun();
  const refresh = useRefresh();
  const q = useQuery({ queryKey: [...OV_KEY, "picker"], queryFn: api.picker, staleTime: 0 });
  const [sel, setSel] = useState<string[]>([]);
  const [page, setPage] = useState(0);
  const toggle = (id: string) => setSel((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id]));
  const groups = q.data?.groups ?? [];
  const pages = Math.max(1, Math.ceil(groups.length / 10));
  const row = (r: PickerRow) => (
    <label key={r.id} data-testid={`ov-picker-row-${r.id}`} className={cn("flex cursor-pointer items-center gap-2 rounded-md px-2 py-1 text-[13px] hover:bg-accent", r.open && "opacity-60")}>
      <input type="checkbox" checked={r.open || sel.includes(r.id)} disabled={r.open} onChange={() => toggle(r.id)} />
      <span aria-hidden>{r.icon}</span>{r.title}<span className="ml-auto text-xs text-muted-foreground">{r.count}</span>
    </label>
  );
  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent data-testid="ov-picker" className="sm:max-w-md">
        <DialogHeader><DialogTitle>Открыть вкладки</DialogTitle></DialogHeader>
        <div className="max-h-[60vh] overflow-y-auto">
          <div className="px-2 pb-1 text-[11px] font-semibold text-muted-foreground">СИСТЕМНЫЕ КАТЕГОРИИ</div>
          {(q.data?.system ?? []).map(row)}
          <div className="px-2 pt-2 pb-1 text-[11px] font-semibold text-muted-foreground">ТИПЫ</div>
          {(q.data?.types ?? []).map(row)}
          <div className="px-2 pt-2 pb-1 text-[11px] font-semibold text-muted-foreground">МОИ ГРУППЫ</div>
          {groups.slice(page * 10, page * 10 + 10).map(row)}
          {!groups.length && <div className="px-2 text-xs text-muted-foreground">Групп пока нет</div>}
          {pages > 1 && (
            <div className="flex items-center justify-center gap-2 pt-1 text-xs">
              <Button size="xs" variant="ghost" disabled={page === 0} onClick={() => setPage(page - 1)}>◀</Button>{page + 1}/{pages}
              <Button size="xs" variant="ghost" disabled={page >= pages - 1} onClick={() => setPage(page + 1)}>▶</Button>
            </div>
          )}
        </div>
        <DialogFooter>
          <Button variant="outline" data-testid="ov-picker-new" onClick={() => void newGroupFlow([], () => { void q.refetch(); refresh(); })}><FolderPlus />Новая группа</Button>
          <Button variant="outline" onClick={onClose}>Отмена</Button>
          <Button data-testid="ov-picker-open" disabled={!sel.length}
            onClick={() => { void run(() => api.tabsOpen(sel)); onClose(); }}>Открыть вкладки</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// ── actions bar ──
export function ActionsBar({ selectMode, setSelectMode }: { selectMode: boolean; setSelectMode: (on: boolean) => void }) {
  const run = useRun();
  const [gm, setGm] = useState(false);
  return (
    <div className="flex flex-wrap items-center justify-end gap-1.5" data-testid="ov-actions">
      <Button size="sm" variant="outline" data-testid="ov-add-subscription" onClick={() => useShell.getState().go("proxies", "_sub")}><Link2 />Добавить подписку</Button>
      <Tip text="Скопировать ссылку tg://socks для Telegram">
        <Button size="sm" variant="outline" data-testid="ov-tg-link"
          onClick={() => void run(() => api.tgLink()).then((r) => { if (r?.url) void copyText(r.url, "Ссылка для Telegram"); })}><Send /></Button>
      </Tip>
      <Button size="sm" variant={selectMode ? "default" : "outline"} data-testid="ov-select-mode" data-on={selectMode || undefined}
        onClick={() => setSelectMode(!selectMode)}><ListChecks />Выделить</Button>
      <Button size="sm" variant="outline" data-testid="ov-groups-btn" onClick={() => setGm(true)}><FolderOpen />Группы</Button>
      {gm && <GroupsManager onClose={() => setGm(false)} />}
    </div>
  );
}

function GroupsManager({ onClose }: { onClose: () => void }) {
  const refresh = useRefresh();
  const q = useQuery({ queryKey: [...OV_KEY, "groups"], queryFn: api.groups, staleTime: 0 });
  const [page, setPage] = useState(0);
  const done = () => { void q.refetch(); refresh(); };
  const groups = q.data?.groups ?? [];
  const pages = Math.max(1, Math.ceil(groups.length / 10));
  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent data-testid="ov-gm" className="sm:max-w-md">
        <DialogHeader><DialogTitle>Группы</DialogTitle></DialogHeader>
        <div className="grid gap-0.5">
          {groups.slice(page * 10, page * 10 + 10).map((g) => (
            <div key={g.id} className="flex items-center gap-2 rounded-md px-2 py-1 text-[13px] hover:bg-accent" data-testid={`ov-gm-row-${g.id}`}>
              📁 <span className="font-medium">{g.name}</span><span className="text-xs text-muted-foreground">{g.count} прокси</span>
              <div className="ml-auto flex gap-0.5">
                <Button size="icon-xs" variant="ghost" data-testid={`ov-gm-rename-${g.id}`} onClick={() => renameGroupFlow(g.id, g.name, done)}>✎</Button>
                <Button size="icon-xs" variant="ghost" className="text-destructive" data-testid={`ov-gm-delete-${g.id}`} onClick={() => void deleteGroupFlow(g.id, g.name, done)}><Trash2 /></Button>
              </div>
            </div>
          ))}
          {q.data && !groups.length && <div className="px-2 py-3 text-[13px] text-muted-foreground">Групп пока нет</div>}
        </div>
        {pages > 1 && (
          <div className="flex items-center justify-center gap-2 text-xs">
            <Button size="xs" variant="ghost" disabled={page === 0} onClick={() => setPage(page - 1)}>◀</Button>Страница {page + 1} из {pages}
            <Button size="xs" variant="ghost" disabled={page >= pages - 1} onClick={() => setPage(page + 1)}>▶</Button>
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" data-testid="ov-gm-new" onClick={() => void newGroupFlow([], done)}><FolderPlus />Новая группа</Button>
          <Button onClick={onClose}>Закрыть</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// ── selection bar ──
interface SelProps {
  s: OvState; selected: Set<string>; modSel: Set<string>; setSelected: (s: Set<string>) => void; setModSel: (s: Set<string>) => void;
  flash: string; setFlash: (t: string) => void;
}

export function SelectionBar({ s, selected, modSel, setSelected, setModSel, flash, setFlash }: SelProps) {
  const run = useRun();
  const refresh = useRefresh();
  const act = useModAction();
  const sids = [...selected];
  const n = sids.length;
  const cards = s.rows.filter((r): r is CardRow => r.kind === "card");
  const bySid = new Map(cards.map((c) => [c.sid, c]));
  const modCards = s.rows.filter((r) => r.kind === "mod_card" && r.select) as { select: string; mod: string }[];
  const modHeaders = s.rows.filter((r): r is ModHeaderRow => r.kind === "mod_header");
  const anyOnBridge = sids.some((x) => bySid.get(x)?.bridge);
  const selAll = () => { setSelected(new Set(s.visible)); setModSel(new Set(modCards.map((m) => m.select))); };
  const byToday = (today: boolean) => setSelected(new Set(s.visible.filter((x) => (bySid.get(x)?.ip_today ?? false) === today && bySid.has(x))));
  const say = (t: string) => { setFlash(t); setTimeout(() => setFlash(""), 3000); };
  const [groupsOpen, setGroupsOpen] = useState(false);
  const gq = useQuery({ queryKey: [...OV_KEY, "groups"], queryFn: api.groups, enabled: groupsOpen, staleTime: 0 });
  const allIn = (gid: string) => n > 0 && sids.every((x) => memberOf(s, x, gid));
  return (
    <div className="flex flex-wrap items-center gap-1.5 rounded-lg border bg-primary/5 px-2 py-1.5" data-testid="ov-selbar">
      <Button size="xs" variant="ghost" data-testid="ov-sel-all" onClick={selAll}>Выделить все</Button>
      <Button size="xs" variant="ghost" data-testid="ov-sel-clear" onClick={() => { setSelected(new Set()); setModSel(new Set()); }}>Убрать выделение</Button>
      <DropdownMenu>
        <DropdownMenuTrigger asChild><Button size="xs" variant="ghost" data-testid="ov-sel-filter">🔎 Фильтр ▾</Button></DropdownMenuTrigger>
        <DropdownMenuContent align="start">
          <DropdownMenuItem data-testid="ov-sel-today" onSelect={() => byToday(true)}>🗓 Выбрать: IP обновлён сегодня</DropdownMenuItem>
          <DropdownMenuItem data-testid="ov-sel-not-today" onSelect={() => byToday(false)}>⚠ Выбрать: IP не обновлён сегодня (скорее всего нерабочие)</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <span className={cn("px-1 text-[13px] tabular", flash && "text-ok")} data-testid="ov-sel-count">{flash || `Выбрано: ${n + modSel.size}`}</span>
      <div className="ml-auto flex flex-wrap items-center gap-1.5">
        {modHeaders.flatMap((h) => h.bulk.map((b) => {
          const k = modCards.filter((m) => m.mod === h.mod && modSel.has(m.select)).map((m) => m.select);
          return (
            <Button key={`${h.mod}-${b.name}`} size="xs" variant="outline" disabled={!b.enabled || k.length < b.min_selected}
              data-testid={`ov-sel-mod-${h.mod}-${b.name}`} onClick={() => void act(h.mod, { ref: `bulk:${b.name}`, keys: k })}>{b.text}</Button>
          );
        }))}
        <DropdownMenu open={groupsOpen} onOpenChange={setGroupsOpen}>
          <DropdownMenuTrigger asChild>
            <Button size="xs" variant="outline" disabled={!n} data-testid="ov-sel-to-group">📁 Добавить в группу ▾</Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="max-h-[min(70vh,var(--radix-dropdown-menu-content-available-height))]" data-testid="ov-bulk-menu">
            {(gq.data?.groups ?? s.groups).map((g) => {
              const all = allIn(g.id);
              return (
                <DropdownMenuItem key={g.id} disabled={all} data-testid={`ov-bulk-group-${g.id}`}
                  onSelect={() => void run(() => api.set(sids, { add_group: g.id })).then((r) => { if (r) say(`Добавлено в «${g.name}»: ${r.added}, уже были там: ${r.already}`); })}>
                  📁 {g.name}{all ? " (все выбранные уже здесь)" : ""}
                </DropdownMenuItem>
              );
            })}
            <DropdownMenuItem data-testid="ov-bulk-new-group" onSelect={() => void newGroupFlow(sids, refresh)}>➕ Новая группа…</DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem data-testid="ov-bulk-bridge-on" onSelect={() => void run(() => api.set(sids, { bridge: true }), "🌉 Bridge включён")}>🌉 Bridge: включить у выбранных ({n})</DropdownMenuItem>
            <DropdownMenuItem data-testid="ov-bulk-bridge-off" onSelect={() => void run(() => api.set(sids, { bridge: false }), "🌉 Bridge выключен")}>🌉 Bridge: выключить у выбранных ({n})</DropdownMenuItem>
            {[true, false].map((on) => (
              <DropdownMenuItem key={String(on)} data-testid={`ov-bulk-onbridge-${on ? "on" : "off"}`}
                onSelect={() => void run(() => api.onbridge(sids, on)).then((r) => {
                  if (!r) return;
                  say(`⛓ изменено: ${r.changed.length}` + (r.errors.length ? `, отказ: ${r.errors.length}` : ""));
                  if (r.errors.length) toast.error(r.errors.map((e) => `${e.name}: ${e.reason}`).join("\n"));
                })}>⛓ On-Bridge через цепочку: {on ? "включить" : "выключить"} у выбранных ({n})</DropdownMenuItem>
            ))}
            {s.classic_onbridge > 0 && (
              <DropdownMenuItem data-testid="ov-bulk-migrate" onSelect={() => void migrateFlow(refresh)}>⛓ Перенести On-Bridge на цепочки ({s.classic_onbridge})…</DropdownMenuItem>
            )}
            <DropdownMenuItem data-testid="ov-bulk-check-ip"
              onSelect={() => void run(() => api.checkIp(sids)).then((r) => { if (r) say(`🌐 Проверка: ${r.checked}, пропущено (остановлены): ${r.skipped}`); })}>🌐 Check IP у выбранных ({n})</DropdownMenuItem>
            {anyOnBridge && (
              <DropdownMenuItem data-testid="ov-bulk-check-ip-bridge" onSelect={() => void run(() => api.checkIp(sids, true), "🌐🌉 Проверка запущена")}>🌐🌉 Check IP + Bridge у выбранных ({n})</DropdownMenuItem>
            )}
            <DropdownMenuSeparator />
            <DropdownMenuLabel>🗂 WorkSpace у выбранных ({n})</DropdownMenuLabel>
            {s.workspaces.map((w) => (
              <DropdownMenuItem key={w.id} className="pl-5" data-testid={`ov-bulk-ws-${w.id}`}
                onSelect={() => void choose(`WorkSpace «${w.name}»`, `Выбранные прокси (${n}):`, [
                  { value: "out", label: "Убрать из WorkSpace", variant: "outline", testid: "ov-bulk-ws-out" },
                  { value: "in", label: "Добавить в WorkSpace", testid: "ov-bulk-ws-in" },
                ], "ov-bulk-ws-dialog").then((c) => { if (c) void run(() => api.wsProxies(w.id, sids, c === "in"), "🗂 WorkSpace обновлён"); })}>🗂 {w.name}</DropdownMenuItem>
            ))}
            <DropdownMenuItem className="pl-5" data-testid="ov-bulk-ws-new"
              onSelect={() => void run(() => api.wsCreate({ add_sids: sids }), (x) => `🗂 WorkSpace «${x.workspace.name}» создан`)}>+ Новый WorkSpace с этим</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
        <Button size="xs" variant="destructive" disabled={!n} data-testid="ov-sel-delete"
          onClick={() => void deleteProxiesFlow(sids, () => { setSelected(new Set()); refresh(); })}><Trash2 />Удалить выбранные</Button>
      </div>
    </div>
  );
}

/** Is the proxy a member of the group: from the rows (header members) of the current state. */
function memberOf(s: OvState, sid: string, gid: string) {
  const card = s.rows.find((r) => r.kind === "card" && r.sid === sid) as CardRow | undefined;
  const g = s.groups.find((x) => x.id === gid);
  if (!card || !g) return false;
  if (s.rows.some((r) => r.kind === "header" && r.key === gid && r.members.includes(sid))) return true;
  return card.badges.some((b) => b.kind === "group" && b.text.replace(/^📁\s*/, "").split(", ").includes(g.name));
}
