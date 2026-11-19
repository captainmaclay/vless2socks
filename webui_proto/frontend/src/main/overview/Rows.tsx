/** Обзор: non-card rows - topology, section header (inline rename, ▶ / ■, select group, menus), hint,
 * mods' sections and cards (MOD_CARDS). */
import { memo, useState } from "react";
import { Eye, EyeOff, Globe, Loader2, Pencil, Play, Square } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Tip } from "@/components/ui/tooltip";
import {
  ContextMenu, ContextMenuCheckboxItem, ContextMenuContent, ContextMenuItem, ContextMenuLabel, ContextMenuSeparator, ContextMenuTrigger,
} from "@/components/ui/context-menu";
import { errText } from "../api";
import { useShell } from "../store";
import { api, badgeCls, colorCls, copyText, OV_KEY, useRun, type HeaderRow, type HintRow, type ModCardRow, type ModHeaderRow, type TopologyRow } from "./api";
import { DOT_CLS, useRefresh } from "./Card";
import { confirmYes, deleteGroupFlow, prompt, renameGroupFlow } from "./dialogs";

export function Topology({ r, onEye }: { r: TopologyRow; onEye: () => void }) {
  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border border-dashed bg-card/50 px-3 py-2 text-[13px]" data-testid="ov-topology">
      <span aria-hidden>🧭</span>
      {r.stages.map((s, i) => (
        <span key={i} className="flex items-center gap-1.5">
          {i > 0 && <span className="text-muted-foreground">→</span>}
          <span data-testid={`ov-topo-stage-${i}`}>
            <span className="font-medium">{s.title}</span> <span className={cn("tabular", colorCls(s.color))}>{s.value}</span>
          </span>
          {i === 0 && r.eye && (
            <Tip text={r.eye_open ? "Скрыть IP" : "Показать IP (только на эту сессию)"}>
              <button type="button" className="text-muted-foreground hover:text-foreground" data-testid="ov-topo-eye" data-open={r.eye_open || undefined} onClick={onEye}>
                {r.eye_open ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
              </button>
            </Tip>
          )}
        </span>
      ))}
      <span className="ml-auto text-xs text-muted-foreground">{r.note}</span>
    </div>
  );
}

export function Hint({ r }: { r: HintRow }) {
  return (
    <div data-testid="ov-hint" className={cn("px-2 py-1.5 text-[13px] text-muted-foreground", r.italic && "italic", r.big && "py-10 text-center text-base")}>{r.text}</div>
  );
}

interface HeaderProps { r: HeaderRow; selectMode: boolean; selected: Set<string>; setSel: (sids: string[], on: boolean) => void; workspaces: { id: string; name: string }[] }

export function SectionHeader({ r, selectMode, selected, setSel, workspaces }: HeaderProps) {
  const refresh = useRefresh();
  const run = useRun();
  const [edit, setEdit] = useState<string | null>(null);
  const t = `ov-sec-${r.key}`;
  const allSel = r.members.length > 0 && r.members.every((s) => selected.has(s));
  const save = async (blur: boolean) => {
    if (edit === null) return;
    const v = edit;
    if (v.trim() === r.name) return setEdit(null);
    try {
      await api.groupRename(r.key, v);
      setEdit(null);
      refresh();
    } catch (e) {
      if (blur) setEdit(null);
      else toast.error(errText(e));
    }
  };
  const stop = async () => {
    if (r.system_running.length && !(await confirmYes("Остановка группы",
      `Среди запущенных есть SystemProxy (${r.system_running.join(", ")}) - сессии Claude оборвутся. Остановить группу?`, "Остановить", "ov-stop-group", true))) return;
    void run(() => api.stop({ sids: r.members }), (x) => `Остановлено: ${x.stopped}`);
  };
  const body = (
    <div className="mt-2 flex flex-wrap items-center gap-2 border-b px-1 pb-1" data-testid={t} data-menu={r.menu ?? undefined}>
      <span aria-hidden>{r.icon}</span>
      {edit !== null ? (
        <Input autoFocus value={edit} className="h-7 w-56" data-testid={`${t}-input`} onChange={(e) => setEdit(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); void save(false); } if (e.key === "Escape") setEdit(null); }}
          onBlur={() => void save(true)} />
      ) : (
        <span className="font-semibold" onDoubleClick={r.renamable ? () => setEdit(r.name) : undefined}>{r.name}</span>
      )}
      {r.renamable && edit === null && (
        <button type="button" className="text-muted-foreground opacity-60 hover:opacity-100" data-testid={`${t}-rename`} onClick={() => setEdit(r.name)}>
          <Pencil className="size-3.5" />
        </button>
      )}
      <span className="text-xs text-muted-foreground whitespace-pre">{r.count_text}</span>
      <div className="ml-auto flex items-center gap-1">
        {selectMode && r.members.length > 0 && (
          <Button size="xs" variant="ghost" data-testid={`${t}-select`} onClick={() => setSel(r.members, !allSel)}>
            {allSel ? "☐ Снять выделение группы" : "☑ Выделить группу"}
          </Button>
        )}
        {r.actions && (
          <>
            <Tip text="Запустить группу">
              <Button size="icon-xs" variant="ghost" className="text-ok" data-testid={`${t}-start`}
                onClick={() => void run(() => api.start({ sids: r.members }), (x) => `Запуск: ${x.queued}` + (x.reserved.length ? ` · 🔒 резерв: ${x.reserved.length}` : ""))}><Play /></Button>
            </Tip>
            <Tip text="Остановить группу">
              <Button size="icon-xs" variant="ghost" className="text-dead" data-testid={`${t}-stop`} onClick={() => void stop()}><Square /></Button>
            </Tip>
          </>
        )}
      </div>
    </div>
  );
  if (r.menu === "group") return <GroupMenu gid={r.key} name={r.name} workspaces={workspaces} done={refresh}>{body}</GroupMenu>;
  if (r.menu === "apps") return <AppsMenu>{body}</AppsMenu>;
  return body;
}

/** ПКМ заголовка секции / чипа группы (3.6). */
export function GroupMenu({ gid, name, workspaces, done, children }: { gid: string; name: string; workspaces: { id: string; name: string }[]; done: () => void; children: React.ReactNode }) {
  const run = useRun();
  const [open, setOpen] = useState(false);
  const q = useQuery({ queryKey: [...OV_KEY, "ws"], queryFn: () => api.wsList(), enabled: open, staleTime: 0 });
  return (
    <ContextMenu onOpenChange={setOpen}>
      <ContextMenuTrigger asChild>{children}</ContextMenuTrigger>
      <ContextMenuContent data-testid="ov-gctx">
        <ContextMenuLabel className="text-foreground">📁 {name}</ContextMenuLabel>
        <ContextMenuSeparator />
        <ContextMenuItem data-testid="ov-gctx-rename" onSelect={() => renameGroupFlow(gid, name, done)}>✎ Переименовать группу…</ContextMenuItem>
        <ContextMenuItem variant="destructive" data-testid="ov-gctx-delete" onSelect={() => void deleteGroupFlow(gid, name, done)}>🗑 Удалить группу…</ContextMenuItem>
        <ContextMenuSeparator />
        <ContextMenuLabel>🗂 WorkSpace</ContextMenuLabel>
        {(q.data?.workspaces ?? workspaces.map((w) => ({ ...w, groups: [] as string[] }))).map((w) => {
          const on = w.groups.includes(gid);
          return (
            <ContextMenuCheckboxItem key={w.id} checked={on} data-testid={`ov-gctx-ws-${w.id}`}
              onSelect={() => void run(() => api.groupWs(gid, w.id, !on))}>🗂 {w.name}</ContextMenuCheckboxItem>
          );
        })}
        <ContextMenuItem data-testid="ov-gctx-ws-new"
          onSelect={() => void run(() => api.wsCreate({ add_group: gid }), (x) => `🗂 WorkSpace «${x.workspace.name}» создан`)}>+ Новый WorkSpace с этим</ContextMenuItem>
      </ContextMenuContent>
    </ContextMenu>
  );
}

/** Меню приложений (3.5b): subgroups of the mod «Приложения»; a click opens the mod on that application. */
export function AppsMenu({ children }: { children: React.ReactNode }) {
  const [open, setOpen] = useState(false);
  const q = useQuery({ queryKey: [...OV_KEY, "apps"], queryFn: () => api.apps(), enabled: open, staleTime: 0 });
  const go = useShell((s) => s.go);
  return (
    <ContextMenu onOpenChange={setOpen}>
      <ContextMenuTrigger asChild>{children}</ContextMenuTrigger>
      <ContextMenuContent data-testid="ov-apps-menu">
        <ContextMenuLabel>📦 Приложения</ContextMenuLabel>
        <ContextMenuSeparator />
        {(q.data?.apps ?? []).map((a) => (
          <ContextMenuItem key={a.sys} className="flex-col items-start" data-testid={`ov-apps-${a.sys}`} onSelect={() => go("mods", "apps", a.sys)}>
            <span>{a.instance} › {a.app} ({a.n})</span>
            {a.subs.map((s, i) => <span key={i} className="pl-4 text-xs text-muted-foreground">{s.proto}: {s.n}</span>)}
          </ContextMenuItem>
        ))}
        {q.data && !q.data.apps.length && <ContextMenuItem disabled>Приложений пока нет</ContextMenuItem>}
        <ContextMenuSeparator />
        <ContextMenuItem onSelect={() => go("mods", "apps")}>Открыть «Приложения»</ContextMenuItem>
      </ContextMenuContent>
    </ContextMenu>
  );
}

/** What the web does with a mod's kind-"host" action. */
function hostAction(h: { cmd: string; args: string[]; sid?: string; ip?: string }) {
  const go = useShell.getState().go;
  if (h.cmd === "node.copy_ip") { if (h.ip) void copyText(h.ip); else toast.info("IP ещё не известен"); }
  else if ((h.cmd === "node.show" || h.cmd === "node.bridge_setup") && h.sid) go("proxies", h.sid);
  else if (h.cmd === "view.section") toast.info(`Раздел ${h.args[0] ?? ""}`);
  else toast.info(h.cmd);
}

export function useModAction() {
  const run = useRun();
  return (mod: string, b: { ref: string; card?: string; text?: string; keys?: string[] }) =>
    run(() => api.modAction(mod, b)).then((r) => {
      if (r?.host) hostAction(r.host);
      else if (r?.sent) toast.success("Отправлено моду");
      return r;
    });
}

export function ModHeader({ r }: { r: ModHeaderRow }) {
  const run = useRun();
  const act = useModAction();
  const t = `ov-mod-${r.mod}-${r.key}`;
  return (
    <div className="mt-2 flex flex-wrap items-center gap-2 border-b px-1 pb-1" data-testid={t} data-live={r.live || undefined}>
      <span aria-hidden>{r.icon}</span>
      <span className="font-semibold">{r.name}</span>
      <span className="text-xs text-muted-foreground">{r.count_text}</span>
      <div className="ml-auto flex items-center gap-1">
        {r.start && (
          <Button size="xs" variant="success" data-testid={`ov-mod-start-${r.mod}`} onClick={() => void run(() => api.modStart(r.mod), `${r.name}: запускается`)}>▶ Запустить</Button>
        )}
        {r.button && (
          <Button size="xs" variant={r.button.accent ? "default" : "outline"} disabled={!r.button.enabled} data-testid={`ov-mod-btn-${r.mod}`}
            onClick={() => void act(r.mod, { ref: "section_button" })}>{r.button.text}</Button>
        )}
      </div>
    </div>
  );
}

interface ModCardProps {
  r: ModCardRow; selectMode: boolean; selected: boolean; onSelect: (key: string) => void;
  drag?: { draggable: boolean; onDragStart: () => void; onDragOver: (e: React.DragEvent) => void; onDrop: () => void; onDragEnd: () => void; over: boolean; dragging: boolean };
}

export const ModCard = memo(function ModCard({ r, selectMode, selected, onSelect, drag }: ModCardProps) {
  const run = useRun();
  const act = useModAction();
  const t = `ov-mod-${r.mod}-${r.key}`;
  const editBadge = (i: number, value: string, validate: string) =>
    prompt("Изменить значение", validate === "ip" ? "IP-адрес:" : "Значение:", value, async (v) => {
      if (validate === "ip" && v.trim() && !/^(\d{1,3}\.){3}\d{1,3}$|:/.test(v.trim())) return "Неверный IP-адрес";
      try { await act(r.mod, { ref: `edit:${i}`, card: r.key, text: v }); return null; } catch (e) { return errText(e); }
    }, "ov-mod-edit");
  return (
    <div data-testid={t} onContextMenu={r.context ? (e) => { e.preventDefault(); void act(r.mod, { ref: "context", card: r.key }); } : undefined}
      draggable={drag?.draggable} onDragStart={drag?.onDragStart} onDragOver={drag?.onDragOver}
      onDrop={(e) => { e.preventDefault(); drag?.onDrop(); }} onDragEnd={drag?.onDragEnd}
      className={cn("flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-lg border bg-card px-3 py-2 shadow-xs", selected && "border-primary/60 bg-primary/5",
        drag?.over && "border-t-2 border-t-primary", drag?.dragging && "opacity-50")}>
      <div className="flex min-w-0 flex-1 basis-[420px] flex-col gap-1">
        <div className="flex flex-wrap items-center gap-1.5">
          {selectMode && r.select && (
            <input type="checkbox" className="size-4" checked={selected} onChange={() => onSelect(r.select!)} data-testid={`${t}-check`} />
          )}
          <span className={cn("size-2.5 rounded-full", DOT_CLS[r.dot])} data-testid={`${t}-dot`} data-state={r.dot} />
          <button type="button" disabled={!r.order_action} className="text-xs text-muted-foreground tabular enabled:hover:text-primary"
            onClick={() => void act(r.mod, { ref: "order", card: r.key })}>{r.order_text}</button>
          <span className="font-medium" onDoubleClick={r.rename_action ? () => void act(r.mod, { ref: "rename", card: r.key }) : undefined}>{r.name}</span>
          {r.rename_action && (
            <button type="button" className="text-muted-foreground opacity-60 hover:opacity-100" onClick={() => void act(r.mod, { ref: "rename", card: r.key })}><Pencil className="size-3.5" /></button>
          )}
          {r.badges.map((b, i) => (
            <span key={i} data-testid={`${t}-badge-${i}`}
              onClick={b.action ? () => void act(r.mod, { ref: `badge:${i}`, card: r.key }) : undefined}
              onDoubleClick={b.edit ? () => editBadge(i, b.edit!.value, b.edit!.validate) : undefined}
              className={cn("rounded px-1.5 py-0.5 text-[11px] font-medium", badgeCls(b.color), (b.action || b.edit) && "cursor-pointer hover:underline")}>{b.text}</span>
          ))}
        </div>
        <div className="flex flex-wrap items-center gap-x-3 text-xs">
          <span className="text-muted-foreground">{r.ports}</span>
          {r.globe && r.node_sid && (
            <button type="button" onClick={() => void run(() => api.globe(r.node_sid))}
              className={cn(r.globe === "green" ? "text-ok" : r.globe === "red" ? "text-dead" : "text-muted-foreground")}>
              {r.globe_state === "checking" ? <Loader2 className="size-3.5 animate-spin" /> : <Globe className="size-3.5" />}
            </button>
          )}
          {r.geo && <span className={cn(colorCls(r.geo_color), r.ip && "cursor-pointer hover:underline")} onClick={r.ip ? () => void copyText(r.ip) : undefined}>{r.geo}</span>}
          {r.bridge && <span><span className={colorCls(r.bridge)}>🌉</span> <span className="text-muted-foreground">{r.bridge_text}</span></span>}
        </div>
      </div>
      <div className="flex items-center gap-1">
        {r.buttons.map((b) => (
          <Button key={b.name} size="xs" variant={b.accent ? "default" : "ghost"} disabled={!b.enabled} data-testid={`${t}-btn-${b.name}`}
            onClick={() => void act(r.mod, { ref: `button:${b.name}`, card: r.key })}>{b.text}</Button>
        ))}
      </div>
    </div>
  );
});
