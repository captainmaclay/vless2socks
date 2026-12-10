/** Пульт профилей: the profile card (Tk ProfilesConsole._card) + its menu (right click or ⋮: the console's and the
 * Overview SystemProfile menu of dialogs.py together) + "…" service names (a click copies). */
import { useState } from "react";
import { EllipsisVertical, GripVertical, MoreHorizontal, Pencil, Settings } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Tip } from "@/components/ui/tooltip";
import {
  ContextMenu, ContextMenuCheckboxItem, ContextMenuContent, ContextMenuItem, ContextMenuLabel, ContextMenuSeparator, ContextMenuTrigger,
} from "@/components/ui/context-menu";
import {
  DropdownMenu, DropdownMenuCheckboxItem, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { errText } from "../../api";
import { useShell } from "../../store";
import { api, copyText, KIND_INFO, PROF_KEY, type Density, type Dot, type Kind, type Row } from "./api";
import { dlg } from "./dialogs";
import {
  checkIp, emailFlow, launch, logicalFlow, manualIpFlow, onBridge, pinFlow, renameFlow, unpinFlow, wslGuiFlow,
} from "./flows";

export const DOT_CLS: Record<Dot, string> = { up: "bg-ok", unhealthy: "bg-slow", down: "bg-dead", unknown: "bg-muted-foreground/50" };
const DOT_TIP: Record<Dot, string> = {
  up: "узел работает", unhealthy: "узел запущен, но не отвечает", down: "узел остановлен или не закреплён", unknown: "состояние узла неизвестно (vless2socks не отвечает)",
};

export interface CardCtx {
  density: Density; buttons: Kind[]; selecting: boolean; selected: Set<number>; selectedIds: number[];
  refresh: () => void; toggleSelected: (id: number) => void; toggleSelecting: () => void; move: (id: number, d: -1 | 1) => void;
  setButtons: (order: Kind[]) => void; first: boolean; last: boolean;
}

interface DragProps {
  draggable: boolean; onDragStart: (e: React.DragEvent) => void; onDragOver: (e: React.DragEvent) => void;
  onDrop: (e: React.DragEvent) => void; onDragEnd: () => void; over: boolean; dragging: boolean;
}

export function ProfileCard({ r, c, drag }: { r: Row; c: CardCtx; drag: DragProps }) {
  const t = `prof-card-${r.id}`;
  const [menuOpen, setMenuOpen] = useState(false);
  const [editing, setEditing] = useState(false);
  const one = c.density === "S";
  const nodeText = r.port != null ? `:${r.port}` : "не закреплён";
  const geo = [c.density === "L" && r.node ? "" : nodeText, r.country, r.ip, r.ip_at].filter(Boolean).join(" · ");
  const sel = c.selected.has(r.id);
  return (
    <ContextMenu onOpenChange={setMenuOpen}>
      <ContextMenuTrigger asChild>
        <div data-testid={t} data-id={r.id} data-dot={r.dot} draggable={drag.draggable && !editing}
          onDragStart={drag.onDragStart} onDragOver={drag.onDragOver} onDrop={drag.onDrop} onDragEnd={drag.onDragEnd}
          className={cn("group/card rounded-lg border bg-card px-3 shadow-xs transition-colors", one ? "py-1.5" : "py-2",
            sel && "border-primary/60 bg-primary/5", drag.over && "border-t-2 border-t-primary", drag.dragging && "opacity-50")}>
          <div className="flex min-w-0 items-start gap-1">
          <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-1.5 gap-y-1 pt-0.5">
            <GripVertical className="-ml-1.5 size-3.5 shrink-0 cursor-grab text-muted-foreground/50 max-sm:hidden" aria-hidden />
            {c.selecting && (
              <input type="checkbox" className="size-4 accent-[var(--primary)]" checked={sel} onChange={() => c.toggleSelected(r.id)}
                data-testid={`${t}-check`} aria-label="Выбрать профиль" />
            )}
            <Tip text={DOT_TIP[r.dot]}>
              <span className={cn("size-2.5 shrink-0 rounded-full", DOT_CLS[r.dot])} data-testid={`${t}-dot`} data-state={r.dot} />
            </Tip>
            <Tip text="Номер {L}: порядок и префикс ярлыков (клик - изменить)">
              <button type="button" className="font-mono text-xs text-muted-foreground hover:text-primary" data-testid={`${t}-logical`}
                onClick={() => logicalFlow(r, c.refresh)}>{`{${r.logical}}`}</button>
            </Tip>
            {editing ? (
              <InlineName r={r} done={(saved) => { setEditing(false); if (saved) c.refresh(); }} />
            ) : (
              <span className="min-w-0 truncate font-semibold" data-testid={`${t}-name`} title="Двойной клик - переименовать"
                onDoubleClick={() => setEditing(true)}>{r.name}</span>
            )}
            {!editing && (
              <Tip text="Переименовать (служебное название Profile-N не меняется)">
                <button type="button" className="text-muted-foreground opacity-60 hover:opacity-100" data-testid={`${t}-rename`}
                  onClick={() => setEditing(true)}><Pencil className="size-3.5" /></button>
              </Tip>
            )}
            {!one && r.email && (
              <button type="button" className="min-w-0 truncate text-xs text-peach hover:underline" data-testid={`${t}-email`}
                title="Клик - изменить метку почты" onClick={() => emailFlow(r, c.refresh)}>{r.email}</button>
            )}
            {one && <span className="ml-auto flex flex-wrap items-center gap-1"><Buttons r={r} c={c} t={t} short /></span>}
          </div>
          <div className="flex shrink-0 items-center">
            <Tip text="Билдер установки окружения (Claude-Win, WSL, agy, Chrome)">
              <Button size="icon-xs" variant="ghost" className="size-6" data-testid={`${t}-gear`}
                aria-label="Билдер установки окружения" onClick={() => dlg.envBuilder(r)}>
                <Settings className="size-3.5" />
              </Button>
            </Tip>
            <NamesMenu r={r} testid={`${t}-sid`} />
            <MenuButton r={r} c={c} testid={`${t}-menu`} />
          </div>
          </div>
          {!one && (
            <>
              {c.density === "L" && r.node && (
                <div className="mt-0.5 truncate pl-4 font-mono text-[11px] text-muted-foreground" data-testid={`${t}-node`}>SystemProxy: {r.node} {nodeText}</div>
              )}
              {geo && (
                <div className="mt-0.5 flex min-w-0 items-center gap-1 pl-4 text-xs" data-testid={`${t}-geo`}>
                  {r.ip && <Tip text={r.ip_confirmed ? "IP подтверждён в этом запуске узла" : "IP не подтверждён"}><span className={r.ip_confirmed ? "text-ok" : "text-muted-foreground"} data-testid={`${t}-globe`} data-state={r.ip_confirmed ? "green" : "grey"}>🌐</span></Tip>}
                  <span className={cn("min-w-0 truncate font-medium", r.ip ? "cursor-pointer text-slow hover:underline" : "text-muted-foreground")}
                    onClick={r.ip ? () => void copyText(r.ip) : undefined}>{geo}</span>
                </div>
              )}
              {r.on_bridge && (
                <div className="mt-0.5 flex min-w-0 items-center gap-1 pl-4 text-xs" data-testid={`${t}-bridge`}>
                  <span className={r.bridge?.confirmed ? "text-ok" : "text-muted-foreground"}>🌉</span>
                  <span className="min-w-0 truncate text-muted-foreground">{r.bridge?.summary || "On-Bridge"}</span>
                </div>
              )}
              <div className="mt-1.5 flex flex-wrap items-center gap-1">
                <Buttons r={r} c={c} t={t} />
              </div>
            </>
          )}
        </div>
      </ContextMenuTrigger>
      {menuOpen && <ContextMenuContent data-testid="prof-ctx" className="max-h-[min(80vh,var(--radix-context-menu-content-available-height))] w-max max-w-[min(380px,var(--radix-context-menu-content-available-width),calc(100vw-16px))] min-w-[min(240px,var(--radix-context-menu-content-available-width),calc(100vw-16px))] [&_[role^=menuitem]]:whitespace-normal"><MenuItems r={r} c={c} kind="ctx" /></ContextMenuContent>}
    </ContextMenu>
  );
}

function InlineName({ r, done }: { r: Row; done: (saved: boolean) => void }) {
  const [v, setV] = useState(r.user_name);
  const [busy, setBusy] = useState(false);
  const finish = async (save: boolean) => {
    if (busy) return;
    if (!save || v.trim() === r.user_name) { done(false); return; }
    setBusy(true);
    try {
      await api.edit(r.id, { name: v.trim() });
      done(true);
    } catch (e) {
      toast.error(`Имя не сохранено: ${errText(e)}`);
      done(false);
    }
  };
  return (
    <input autoFocus value={v} onChange={(e) => setV(e.target.value)} onFocus={(e) => e.target.select()} disabled={busy}
      data-testid={`prof-card-${r.id}-name-input`} placeholder={r.sid}
      onKeyDown={(e) => { if (e.key === "Enter") void finish(true); if (e.key === "Escape") void finish(false); }}
      onBlur={() => void finish(true)}
      className="h-6 w-40 min-w-0 rounded border bg-background px-1.5 text-sm font-semibold outline-none focus:ring-2 focus:ring-ring/40" />
  );
}

/** WSL-CLI / CLI / GUI (saved order, drag one onto another to reorder for every card), Chrome, agy. */
function Buttons({ r, c, t, short }: { r: Row; c: CardCtx; t: string; short?: boolean }) {
  const [over, setOver] = useState<Kind | null>(null);
  const kinds: Kind[] = [...c.buttons, "chrome"];
  const label = (k: Exclude<Kind, "agy">) => (short || c.density === "S" ? KIND_INFO[k].short : KIND_INFO[k].text);
  return (
    <>
      {kinds.map((k) => {
        const kk = k as Exclude<Kind, "agy">;
        const ok = r.installed[kk];
        const reorder = k !== "chrome";
        return (
          <Button key={k} size="xs" variant="secondary" disabled={!ok} data-testid={`${t}-btn-${k}`}
            className={cn("font-semibold", KIND_INFO[kk].cls, over === k && "ring-2 ring-primary/60", short && "h-6 px-1.5")}
            title={ok ? (reorder ? "Клик - запустить; перетащите на другую кнопку - поменять порядок у всех карточек" : "Chrome через закреплённый узел (сначала проверка IP)")
              : k === "chrome" ? "профиль не закреплён за SystemProxy" : "набор не установлен"}
            draggable={reorder}
            onDragStart={(e) => { e.stopPropagation(); e.dataTransfer.setData("application/x-prof-btn", k); e.dataTransfer.effectAllowed = "move"; }}
            onDragOver={(e) => { if (reorder && e.dataTransfer.types.includes("application/x-prof-btn")) { e.preventDefault(); e.stopPropagation(); setOver(k); } }}
            onDragLeave={() => setOver((o) => (o === k ? null : o))}
            onDrop={(e) => {
              const from = e.dataTransfer.getData("application/x-prof-btn") as Kind;
              setOver(null);
              if (!from || !reorder) return;
              e.preventDefault(); e.stopPropagation();
              if (from === k) return;
              const order = c.buttons.filter((x) => x !== from);
              order.splice(c.buttons.indexOf(k) > c.buttons.indexOf(from) ? order.indexOf(k) + 1 : order.indexOf(k), 0, from);
              c.setButtons(order);
            }}
            onClick={() => void launch(r, k)}>{label(kk)}</Button>
        );
      })}
      {r.agy && (
        <Button size="xs" variant="secondary" disabled={r.port == null} data-testid={`${t}-btn-agy`}
          title="Antigravity CLI профиля в консоли (проверка IP, вход, agy)" className={cn("font-semibold text-slow", !short && "ml-auto", short && "h-6 px-1.5")}
          onClick={() => void launch(r, "agy")}>agy</Button>
      )}
    </>
  );
}

function NamesMenu({ r, testid }: { r: Row; testid: string }) {
  const [open, setOpen] = useState(false);
  const q = useQuery({ queryKey: [...PROF_KEY, "names", r.id], queryFn: () => api.names(r.id), enabled: open, staleTime: 0, gcTime: 0 });
  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <Tip text="Служебные имена">
        <DropdownMenuTrigger asChild>
          <Button size="icon-xs" variant="ghost" className="size-6" data-testid={testid}><MoreHorizontal /></Button>
        </DropdownMenuTrigger>
      </Tip>
      <DropdownMenuContent align="end" data-testid="prof-names-menu" className="max-w-[min(420px,var(--radix-dropdown-menu-content-available-width),calc(100vw-16px))]">
        {(q.data?.lines ?? []).map((l, i) => (
          <DropdownMenuItem key={i} data-testid={`prof-names-${i}`} onSelect={() => void copyText(l.value.split(" (")[0].split(" :")[0])}>
            <span className="min-w-0 break-words">{l.label}: <span className="font-mono">{l.value}</span></span>
          </DropdownMenuItem>
        ))}
        {q.isLoading && <DropdownMenuItem disabled>Загрузка...</DropdownMenuItem>}
        {q.isError && <DropdownMenuItem disabled>{errText(q.error)}</DropdownMenuItem>}
        {q.data && <><DropdownMenuSeparator /><DropdownMenuLabel className="font-normal text-muted-foreground">{q.data.hint}</DropdownMenuLabel></>}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function MenuButton({ r, c, testid }: { r: Row; c: CardCtx; testid: string }) {
  return (
    <DropdownMenu>
      <Tip text="Меню профиля (или правый клик по карточке)">
        <DropdownMenuTrigger asChild>
          <Button size="icon-xs" variant="ghost" className="size-6" data-testid={testid}><EllipsisVertical /></Button>
        </DropdownMenuTrigger>
      </Tip>
      <DropdownMenuContent align="end" data-testid="prof-dd" className="max-h-[min(80vh,var(--radix-dropdown-menu-content-available-height))] w-max max-w-[min(380px,var(--radix-dropdown-menu-content-available-width),calc(100vw-16px))] min-w-[min(240px,var(--radix-dropdown-menu-content-available-width),calc(100vw-16px))] [&_[role^=menuitem]]:whitespace-normal">
        <MenuItems r={r} c={c} kind="dd" />
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

type It =
  | { sep: true }
  | { label: string; header?: boolean }
  | { label: string; id: string; on: () => void; disabled?: boolean; danger?: boolean; checked?: boolean };

/** One list of items for both menus (right click and ⋮). */
function MenuItems({ r, c, kind }: { r: Row; c: CardCtx; kind: "ctx" | "dd" }) {
  const go = useShell((s) => s.go);
  const many = c.selecting && c.selectedIds.length > 1;
  const items: It[] = [{ label: `🧩 {${r.logical}} · ${r.name}`, header: true }, { sep: true }];
  if (r.node_found && r.node_sid) items.push({ label: `Открыть SystemProxy ${r.node || r.node_sid} :${r.port}`, id: "open-node", on: () => go("proxies", r.node_sid) });
  items.push({ label: "Сменить SystemProxy...", id: "repin", on: () => dlg.repin(r.id) });
  items.push({ label: "⚙ Билдер окружения…", id: "env-builder", on: () => dlg.envBuilder(r) });
  if (r.port == null) items.push({ label: "📌 Закрепить за SystemProxy…", id: "pin", on: () => pinFlow(r, c.refresh) });
  else items.push({ label: "Открепить от SystemProfile", id: "unpin", on: () => void unpinFlow(r, c.refresh) });
  if (r.node_found) {
    items.push({ sep: true });
    items.push({ label: r.menu.on_bridge_why ? `⛓ On-Bridge через цепочку - ${r.menu.on_bridge_why}` : `⛓ On-Bridge через цепочку (узел :${r.port}, выходной IP тот же)`,
      id: "onbridge", checked: r.on_bridge, disabled: r.menu.on_bridge_disabled, on: () => void onBridge(r, !r.on_bridge, c.refresh) });
    items.push({ label: `🌐 Check IP (узел :${r.port})`, id: "check-ip", on: () => void checkIp(r, false, c.refresh) });
    if (r.menu.shows_bridge) {
      items.push({ label: "🌐🌉 Check IP + Bridge", id: "check-ip-bridge", on: () => void checkIp(r, true, c.refresh) });
      items.push({ label: "🌉 Настройка bridge…", id: "bridge-setup", on: () => go("proxies", r.node_sid) });
    }
  }
  items.push({ sep: true });
  items.push({ label: "⬆ Обновить GUI_WSL версию", id: "wsl-gui", disabled: !r.installed.gui, on: () => void wslGuiFlow([r.id], c.refresh) });
  if (many) items.push({ label: `⬆ Обновить GUI_WSL у выбранных (${c.selectedIds.length})`, id: "wsl-gui-many", on: () => void wslGuiFlow(c.selectedIds, c.refresh) });
  items.push({ label: r.agy ? "➖ Убрать agy" : "➕ Добавить agy", id: "agy", on: () => void api.edit(r.id, { agy: !r.agy }).then(c.refresh, (e) => toast.error(`agy не сохранён: ${errText(e)}`)) });
  items.push({ sep: true });
  items.push({ label: "Переименовать", id: "rename", on: () => renameFlow(r, c.refresh) });
  items.push({ label: `Номер {${r.logical}}…`, id: "logical", on: () => logicalFlow(r, c.refresh) });
  items.push({ label: "Почта (метка)…", id: "email", on: () => emailFlow(r, c.refresh) });
  items.push({ label: `Ручной IP${r.manual_ip ? ` (${r.manual_ip})` : ""}…`, id: "manual-ip", on: () => manualIpFlow(r, c.refresh) });
  items.push({ label: "⬆ Выше", id: "up", disabled: c.first, on: () => c.move(r.id, -1) });
  items.push({ label: "⬇ Ниже", id: "down", disabled: c.last, on: () => c.move(r.id, 1) });
  items.push({ sep: true });
  items.push({ label: c.selecting ? "☐ Выйти из выделения" : "☑ Выделить", id: "select", on: c.toggleSelecting });
  items.push({ sep: true });
  items.push({ label: "🗑 Удалить профиль…", id: "delete", danger: true, on: () => dlg.remove([r.id]) });
  if (many) items.push({ label: `🗑 Удалить выбранные (${c.selectedIds.length})…`, id: "delete-many", danger: true, on: () => dlg.remove(c.selectedIds) });

  const P = kind === "ctx"
    ? { Item: ContextMenuItem, Check: ContextMenuCheckboxItem, Label: ContextMenuLabel, Sep: ContextMenuSeparator }
    : { Item: DropdownMenuItem, Check: DropdownMenuCheckboxItem, Label: DropdownMenuLabel, Sep: DropdownMenuSeparator };
  const pre = kind === "ctx" ? "prof-ctx" : "prof-dd";
  return (
    <>
      {items.map((it, i) => {
        if ("sep" in it) return <P.Sep key={i} />;
        if (!("id" in it)) return <P.Label key={i} className="text-foreground">{it.label}</P.Label>;
        if (it.checked !== undefined)
          return <P.Check key={i} checked={it.checked} disabled={it.disabled} data-testid={`${pre}-${it.id}`} onSelect={it.on}>{it.label}</P.Check>;
        return <P.Item key={i} disabled={it.disabled} variant={it.danger ? "destructive" : "default"} data-testid={`${pre}-${it.id}`} onSelect={it.on}>{it.label}</P.Item>;
      })}
    </>
  );
}
