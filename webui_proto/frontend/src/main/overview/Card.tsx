/** Обзор: the proxy card (CardModel of Tk) + its menus: right click (3.4), 📁 groups (3.7), "…" service names (3.1). */
import { memo, useState } from "react";
import { Globe, Link2, Loader2, MoreHorizontal, Pencil, Folder, Compass, Settings2 } from "lucide-react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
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
import { ApiError, errText } from "../api";
import { useShell } from "../store";
import { openChain } from "../mods/api";
import { api, badgeCls, colorCls, copyText, OV_KEY, useRun, type CardRow, type Click, type Dot } from "./api";
import { confirmYes, deleteProxiesFlow, newGroupFlow, prompt } from "./dialogs";
import { TUN_BYPASS, TUN_BYPASS_OFF_NOTE, TunBypassMark, useSysTunOn } from "../shared/systun";

export const DOT_CLS: Record<Dot, string> = { up: "bg-ok", starting: "bg-slow", unhealthy: "bg-destructive ring-2 ring-destructive/30", down: "bg-dead" };

export function useRefresh() {
  const qc = useQueryClient();
  return () => void qc.invalidateQueries({ queryKey: [...OV_KEY, "state"] });
}

/** Where a badge / bridge click goes: chains -> the built-in chains section; bridge setup / On-Bridge -> the proxy page. */
export function followClick(c: Click | null | undefined) {
  if (!c) return;
  if (c.kind === "chain") openChain(c.chain || undefined);
  else if (c.sid) useShell.getState().go("proxies", c.sid);
}

export function renameProxy(sid: string, port: number, name: string, done: () => void) {
  prompt("Переименование прокси", `Введите новое название для прокси (порт ${port}):`, name, async (v) => {
    try { await api.set([sid], { name: v }); done(); return null; } catch (e) { return errText(e); }
  }, "ov-rename");
}

export function reorderProxy(sid: string, name: string, order: string, done: () => void) {
  prompt("Изменение номера порядка", `Новый номер порядка для «${name}» (можно дробный, например 1.5):`, order, async (v) => {
    const t = v.trim().replace(",", ".");
    if (t === "" || Number.isNaN(Number(t))) return "Пожалуйста, введите корректное число (например: 0, 1, 1.5).";
    if (Number(t) < 0) return "Номер порядка не может быть отрицательным (минимум 0).";
    try { await api.set([sid], { order: t }); done(); return null; } catch (e) { return errText(e); }
  }, "ov-order");
}

export async function toggleNode(r: CardRow, done: () => void) {
  try {
    if (r.running) await api.nodeStop(r.sid);
    else await api.nodeStart(r.sid);
  } catch (e) {
    // the chain-reserve hint only for that refusal (not for "no link" and the like)
    toast.error(e instanceof ApiError && e.code === "reserved"
      ? `${r.name}: ${errText(e)}.\nПока цепочка держит этот выход, прокси нельзя запустить.` : `${r.name}: ${errText(e)}`);
  }
  done();
}

interface CardProps {
  r: CardRow; selectMode: boolean; selected: boolean; onSelect: (sid: string) => void;
  drag?: { draggable: boolean; onDragStart: () => void; onDragOver: (e: React.DragEvent) => void; onDrop: () => void; onDragEnd: () => void; over: boolean; dragging: boolean };
}

/** Read-only card for a Chain marked as Telegram Proxy in Overview -> TelegramProxy service group.
 * No node context menu, drag, select checkbox, order/rename/toggle/groups/sid/chrome/proxies/globe actions. */
const ChainTelegramCard = memo(function ChainTelegramCard({ r }: { r: CardRow }) {
  const cid = r.chain_id || (r.sid.startsWith("chain:") ? r.sid.slice(6) : r.sid);
  const badges = r.badges?.length
    ? r.badges
    : [
        { text: "⛓ Цепочка", color: "blue", kind: "chain", click: { kind: "chain" as const, chain: cid } },
        { text: "✈ TelegramProxy", color: "peach", kind: "telegram" },
      ];
  return (
    <div
      data-testid={`ov-chain-card-${cid}`}
      data-chain={cid}
      data-is-chain="1"
      data-section={r.section}
      data-running={r.running || undefined}
      className="flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-lg border bg-card px-3 py-2 shadow-xs transition-colors"
    >
      <div className="flex min-w-0 flex-1 basis-[420px] flex-col gap-1">
        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
          <span className={cn("size-2.5 shrink-0 rounded-full", DOT_CLS[r.dot])} data-state={r.dot} />
          <span aria-hidden className="text-xs text-muted-foreground">⛓</span>
          <span className="truncate font-medium">{r.name}</span>
          {badges.map((b, i) => (
            <span
              key={i}
              onClick={b.click?.kind === "chain" ? () => openChain(b.click?.chain || cid) : undefined}
              className={cn(
                "rounded px-1.5 py-0.5 text-[11px] font-medium whitespace-nowrap",
                badgeCls(b.color),
                b.click?.kind === "chain" && "cursor-pointer hover:underline",
              )}
            >
              {b.text}
            </span>
          ))}
        </div>
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-0.5 text-xs">
          {r.ports && <span className="text-muted-foreground">{r.ports}</span>}
          {r.geo ? <span className={colorCls(r.geo_color)}>{r.geo}</span>
            : r.ip ? <span className="font-mono text-muted-foreground">{r.ip}</span> : null}
        </div>
      </div>
      <div className="flex shrink-0 items-center gap-1">
        <Button size="xs" variant="outline" data-testid={`ov-chain-open-${cid}`} onClick={() => openChain(cid)}>
          <Link2 />Открыть цепочку
        </Button>
      </div>
    </div>
  );
});

/** 19.11.2026 (CPU): memo - with stable props from the page only the card whose row changed re-renders */
export const ProxyCard = memo(function ProxyCard(props: CardProps) {
  if (props.r.is_chain) return <ChainTelegramCard r={props.r} />;
  return <NodeProxyCard {...props} />;
});

const NodeProxyCard = memo(function NodeProxyCard({ r, selectMode, selected, onSelect, drag }: CardProps) {
  const refresh = useRefresh();
  const run = useRun();
  const go = useShell((st) => st.go);
  const [menuOpen, setMenuOpen] = useState(false);
  const t = `ov-card-${r.sid}`;
  const toggleCls = r.toggle.state === "stop" ? "destructive" : r.toggle.state === "busy" ? "secondary" : "success";
  const ip = r.ip;
  const isUnhealthy = r.dot === "unhealthy" || !!r.unhealthy;
  return (
    <ContextMenu onOpenChange={setMenuOpen}>
      <ContextMenuTrigger asChild>
        <div data-testid={t} data-section={r.section} data-running={r.running || undefined}
          draggable={drag?.draggable} onDragStart={drag?.onDragStart} onDragOver={drag?.onDragOver}
          onDrop={(e) => { e.preventDefault(); drag?.onDrop(); }} onDragEnd={drag?.onDragEnd}
          className={cn("group/card flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-lg border bg-card px-3 py-2 shadow-xs transition-colors",
            selected && "border-primary/60 bg-primary/5", !selected && isUnhealthy && "border-destructive/40", drag?.over && "border-t-2 border-t-primary", drag?.dragging && "opacity-50")}>
          <div className="flex min-w-0 flex-1 basis-[420px] flex-col gap-1">
            <div className="flex min-w-0 flex-wrap items-center gap-1.5">
              {selectMode && (
                <input type="checkbox" className="size-4 accent-[var(--primary)]" checked={selected} onChange={() => onSelect(r.sid)}
                  data-testid={`${t}-check`} aria-label="Выбрать" />
              )}
              <Tip text={isUnhealthy ? (r.upstream_reason || "Нет подключения") : undefined}>
                <span className={cn("size-2.5 shrink-0 rounded-full", DOT_CLS[r.dot])} data-testid={`${t}-dot`} data-state={r.dot} />
              </Tip>
              <button type="button" className="text-xs text-muted-foreground tabular hover:text-primary" data-testid={`${t}-order`}
                onClick={() => reorderProxy(r.sid, r.name, String(r.order), refresh)}>{r.order_text}</button>
              <span className="truncate font-medium" data-testid={`${t}-name`} onDoubleClick={() => renameProxy(r.sid, r.port, r.name, refresh)}>{r.name}</span>
              {r.tun_bypass && <TunBypassMark testid={`${t}-direct`} />}
              <Tip text="Переименовать">
                <button type="button" className="text-muted-foreground opacity-60 hover:opacity-100" data-testid={`${t}-rename`}
                  onClick={() => renameProxy(r.sid, r.port, r.name, refresh)}><Pencil className="size-3.5" /></button>
              </Tip>
              {r.awg_active_engine && (
                <span data-testid={`${t}-awg-engine`} className="rounded bg-secondary px-1.5 py-0.5 font-mono text-[10px] text-secondary-foreground whitespace-nowrap">
                  {r.awg_active_engine}
                </span>
              )}
              {r.badges.map((b, i) => (
                <span key={i} data-testid={`${t}-badge-${b.kind}`} onClick={b.click ? () => followClick(b.click) : undefined}
                  className={cn("rounded px-1.5 py-0.5 text-[11px] font-medium whitespace-nowrap", badgeCls(b.color), b.click && "cursor-pointer hover:underline")}>
                  {b.text}
                </span>
              ))}
            </div>
            <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-0.5 text-xs">
              <span className="text-muted-foreground" data-testid={`${t}-ports`}>{r.ports}</span>
              <span className="flex items-center gap-1">
                <Tip text="Проверить доступность (generate_204 через этот прокси)">
                  <button type="button" data-testid={`${t}-globe`} data-state={r.globe_state === "checking" ? "checking" : r.globe}
                    onClick={() => void run(() => api.globe(r.sid))}
                    className={cn(r.globe === "green" ? "text-ok" : r.globe === "red" ? "text-dead" : "text-muted-foreground")}>
                    {r.globe_state === "checking" ? <Loader2 className="size-3.5 animate-spin" /> : <Globe className="size-3.5" />}
                  </button>
                </Tip>
                <span data-testid={`${t}-geo`} className={cn(colorCls(r.geo_color), ip && "cursor-pointer hover:underline")}
                  onClick={ip ? () => void copyText(ip) : undefined}>{r.geo}</span>
              </span>
              {r.bridge && (
                <span data-testid={`${t}-bridge`} className="cursor-pointer hover:underline" onClick={() => followClick(r.bridge_click)}>
                  <span className={colorCls(r.bridge)}>🌉</span> <span className="text-muted-foreground">{r.bridge_text}</span>
                </span>
              )}
            </div>
            {isUnhealthy && (
              <div data-testid={`${t}-unhealthy`} className="truncate text-[11px] font-medium text-destructive" title={r.upstream_reason || "Нет подключения"}>
                ⚠ Нет подключения{r.upstream_reason ? `: ${r.upstream_reason}` : ""}
              </div>
            )}
          </div>
          <div className="flex shrink-0 items-center gap-1">
            <Tip text={r.reserved || undefined}>
              <Button size="xs" variant={toggleCls} className="min-w-[78px]" disabled={r.toggle.state === "busy"} data-testid={`${t}-toggle`}
                data-state={r.toggle.state} onClick={() => void toggleNode(r, refresh)}>{r.toggle.label.trim()}</Button>
            </Tip>
            <CardGroupsMenu sid={r.sid} testid={`${t}-groups`} />
            <ServiceNamesMenu sid={r.sid} testid={`${t}-sid`} />
            <Tip text="Открыть Chrome через этот прокси">
              <Button size="xs" variant="ghost" data-testid={`${t}-chrome`}
                onClick={() => void run(() => api.chrome(r.sid), `◎ Chrome для «${r.name}» запускается`)}><Compass />Chrome</Button>
            </Tip>
            <Tip text="Настроить на вкладке «Прокси»">
              <Button size="xs" variant="ghost" data-testid={`${t}-view`} onClick={() => go("proxies", r.sid)}><Settings2 />Настроить</Button>
            </Tip>
          </div>
        </div>
      </ContextMenuTrigger>
      {menuOpen && <CardContextMenu r={r} />}
    </ContextMenu>
  );
});

function CardContextMenu({ r }: { r: CardRow }) {
  const refresh = useRefresh();
  const run = useRun();
  const q = useQuery({ queryKey: [...OV_KEY, "menu", r.sid], queryFn: () => api.menu(r.sid), staleTime: 0, gcTime: 0 });
  const m = q.data;
  const sids = [r.sid];
  const sysOn = useSysTunOn();
  return (
    <ContextMenuContent data-testid="ov-ctx" className="max-h-[min(80vh,var(--radix-context-menu-content-available-height))] min-w-[min(260px,var(--radix-context-menu-content-available-width),calc(100vw-16px))]">
      <ContextMenuLabel className="text-foreground">{r.name}</ContextMenuLabel>
      <ContextMenuSeparator />
      {!m ? (
        <ContextMenuItem disabled>{q.isError ? errText(q.error) : "Загрузка..."}</ContextMenuItem>
      ) : (
        <>
          <ContextMenuCheckboxItem checked={m.killswitch} data-testid="ov-ctx-killswitch"
            onSelect={() => void run(() => api.set(sids, { killswitch: !m.killswitch }))}>🛡️ Killswitch</ContextMenuCheckboxItem>
          <ContextMenuCheckboxItem checked={!!m.tun_bypass} data-testid="ov-ctx-tun-bypass"
            onSelect={() => void run(() => api.set(sids, { tun_bypass: !m.tun_bypass }))}>
            <span className="flex flex-col">
              <span>↗ {TUN_BYPASS}</span>
              {sysOn === false && <span data-testid="ov-ctx-tun-bypass-note" className="text-[11px] text-muted-foreground">{TUN_BYPASS_OFF_NOTE}</span>}
            </span>
          </ContextMenuCheckboxItem>
          <ContextMenuCheckboxItem checked={m.onbridge.on} disabled={m.onbridge.disabled} data-testid="ov-ctx-onbridge"
            onSelect={() => void run(() => api.onbridge(sids, !m.onbridge.on)).then((x) => {
              if (x?.errors.length) toast.error(x.errors.map((e) => `${e.name}: ${e.reason}`).join("\n"));
            })}>
            {m.onbridge.why ? `⛓ On-Bridge через цепочку - ${m.onbridge.why}` : "⛓ On-Bridge через цепочку"}
          </ContextMenuCheckboxItem>
          <ContextMenuItem data-testid="ov-ctx-check-ip"
            onSelect={() => void run(() => api.checkIp(sids), (x) => x.checked ? "🌐 Проверка IP запущена" : "Прокси остановлен - проверка пропущена")}>🌐 Check IP</ContextMenuItem>
          <ContextMenuLabel>📦 Приложения</ContextMenuLabel>
          {m.apps.length ? m.apps.map((a) => (
            <ContextMenuItem key={a.app_sys} className="pl-5" data-testid={`ov-ctx-app-${a.app_sys}`}
              onSelect={() => useShell.getState().go("mods", "apps", a.app_sys)}>{a.title} (#{a.position})</ContextMenuItem>
          )) : <ContextMenuItem disabled className="pl-5">Не входит в приложения</ContextMenuItem>}
          <ContextMenuItem className="pl-5" onSelect={() => useShell.getState().go("mods", "apps")}>Открыть «Приложения»</ContextMenuItem>
          {m.shows_bridge && (
            <>
              <ContextMenuItem data-testid="ov-ctx-check-ip-bridge"
                onSelect={() => void run(() => api.checkIp(sids, true), "🌐🌉 Проверка IP + Bridge запущена")}>🌐🌉 Check IP + Bridge</ContextMenuItem>
              <ContextMenuItem data-testid="ov-ctx-bridge-setup" onSelect={() => useShell.getState().go("proxies", r.sid)}>🌉 Настройка bridge…</ContextMenuItem>
            </>
          )}
          {m.classic_migrate_n > 0 && (
            <ContextMenuItem data-testid="ov-ctx-migrate" onSelect={() => void migrateFlow(refresh)}>⛓ Перенести On-Bridge на цепочки ({m.classic_migrate_n})…</ContextMenuItem>
          )}
          <ContextMenuLabel>🗂 WorkSpace</ContextMenuLabel>
          {m.workspaces.map((w) => (
            <ContextMenuCheckboxItem key={w.id} checked={w.member} className="pl-5" data-testid={`ov-ctx-ws-${w.id}`}
              onSelect={() => void run(() => api.wsProxies(w.id, sids, !w.member))}>🗂 {w.name}</ContextMenuCheckboxItem>
          ))}
          <ContextMenuItem className="pl-5" data-testid="ov-ctx-ws-new"
            onSelect={() => void run(() => api.wsCreate({ add_sids: sids }), (x) => `🗂 WorkSpace «${x.workspace.name}» создан`)}>+ Новый WorkSpace с этим</ContextMenuItem>
          <ContextMenuSeparator />
          <ContextMenuLabel>Системные категории</ContextMenuLabel>
          {m.flags.map((f) => (
            <ContextMenuCheckboxItem key={f.id} checked={f.on} data-testid={`ov-ctx-flag-${f.id.slice(4)}`}
              onSelect={() => void run(() => api.set(sids, { [flagField(f.id)]: !f.on })).then((x) => {
                if (x?.refused.length) toast.error(x.refused.map((e) => e.reason).join("\n"));
              })}>{f.icon} {f.name}</ContextMenuCheckboxItem>
          ))}
          {m.mod_items.length > 0 && <ContextMenuSeparator />}
          {m.mod_items.map((it) => (
            <ContextMenuItem key={it.idx} data-testid={`ov-ctx-mod-${it.idx}`}
              onSelect={() => void run(() => api.modMenu(r.sid, it.idx), "Отправлено моду")}>{it.text}</ContextMenuItem>
          ))}
          <ContextMenuSeparator />
          <ContextMenuLabel>Мои группы</ContextMenuLabel>
          {m.groups.map((g) => (
            <ContextMenuCheckboxItem key={g.id} checked={g.member} data-testid={`ov-ctx-group-${g.id}`}
              onSelect={() => void run(() => api.set(sids, { group: { id: g.id, member: !g.member } }))}>📁 {g.name}</ContextMenuCheckboxItem>
          ))}
          <ContextMenuItem data-testid="ov-ctx-new-group" onSelect={() => void newGroupFlow(sids, refresh)}>➕ Новая группа…</ContextMenuItem>
          <ContextMenuSeparator />
          <ContextMenuItem variant="destructive" data-testid="ov-ctx-delete" onSelect={() => void deleteProxiesFlow(sids, refresh)}>🗑 Удалить прокси…</ContextMenuItem>
        </>
      )}
    </ContextMenuContent>
  );
}

export const flagField = (id: string) =>
  ({ "sys:system": "system_proxy", "sys:telegram": "telegram_proxy", "sys:work": "work_proxy", "sys:bridge": "bridge" } as Record<string, string>)[id] ?? id;

export async function migrateFlow(done: () => void) {
  try {
    const p = await api.migratePlan();
    if (!p.plan.length) { toast.info("Классических On-Bridge нет"); return; }
    const list = p.plan.slice(0, 15).map((x) => `• ${p.names[x.sid] ?? x.sid} → ${x.chain}`).join("\n");
    if (!(await confirmYes("Перенос On-Bridge на цепочки", `Будут созданы служебные цепочки (${p.plan.length}):\n${list}\n\nПеред переносом делается бэкап.`, "Перенести", "ov-migrate"))) return;
    const r = await api.migrateRun();
    toast.success(`Перенесено: ${r.done.length}${r.backup ? ` · бэкап ${r.backup}` : ""}`);
  } catch (e) {
    toast.error(errText(e));
  }
  done();
}

function CardGroupsMenu({ sid, testid }: { sid: string; testid: string }) {
  const [open, setOpen] = useState(false);
  const refresh = useRefresh();
  const run = useRun();
  const q = useQuery({ queryKey: [...OV_KEY, "menu", sid], queryFn: () => api.menu(sid), enabled: open, staleTime: 0, gcTime: 0 });
  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <Tip text="Группы">
        <DropdownMenuTrigger asChild>
          <Button size="icon-xs" variant="ghost" data-testid={testid}><Folder /></Button>
        </DropdownMenuTrigger>
      </Tip>
      <DropdownMenuContent align="end" data-testid="ov-card-groups-menu">
        {(q.data?.groups ?? []).map((g) => (
          <DropdownMenuCheckboxItem key={g.id} checked={g.member} data-testid={`ov-cg-${g.id}`}
            onSelect={() => void run(() => api.set([sid], { group: { id: g.id, member: !g.member } }))}>📁 {g.name}</DropdownMenuCheckboxItem>
        ))}
        {q.isLoading && <DropdownMenuItem disabled>Загрузка...</DropdownMenuItem>}
        <DropdownMenuSeparator />
        <DropdownMenuItem data-testid="ov-cg-clear" onSelect={() => void run(() => api.set([sid], { clear_groups: true }))}>📂 Убрать из всех групп (Unsorted)</DropdownMenuItem>
        <DropdownMenuItem data-testid="ov-cg-new" onSelect={() => void newGroupFlow([sid], refresh)}>➕ Новая группа…</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function ServiceNamesMenu({ sid, testid }: { sid: string; testid: string }) {
  const [open, setOpen] = useState(false);
  const q = useQuery({ queryKey: [...OV_KEY, "names", sid], queryFn: () => api.names(sid), enabled: open, staleTime: 0, gcTime: 0 });
  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <Tip text="Служебные имена">
        <DropdownMenuTrigger asChild>
          <Button size="icon-xs" variant="ghost" data-testid={testid}><MoreHorizontal /></Button>
        </DropdownMenuTrigger>
      </Tip>
      <DropdownMenuContent align="end" data-testid="ov-names-menu">
        {(q.data?.lines ?? []).map((l, i) => (
          <DropdownMenuItem key={i} data-testid={`ov-names-${i}`} onSelect={() => void copyText(l.value.split(" (")[0])}>
            {l.label}: <span className="font-mono">{l.value}</span>
          </DropdownMenuItem>
        ))}
        {q.data && <><DropdownMenuSeparator /><DropdownMenuLabel>{q.data.hint}</DropdownMenuLabel></>}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
