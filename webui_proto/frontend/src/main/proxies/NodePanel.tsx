/** Panel of one node (Tk ProxyInstance.build_tab_ui): status + Старт/Стоп + delete, name / order, geo / globe / IP,
 * host / port, Killswitch, flags + On-Bridge, groups, upstream (VLESS field masked; other protocols - summary + editor),
 * "Сохранить и перезапустить", log. Drafts (host/port/link) live on the page until Apply (req 9.14). */
import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ChevronDown, Globe, History, Loader2, Pencil, Play, Save, Search, ShieldCheck, Square, Trash2, Unplug } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { errText, useMainEvent } from "../api";
import { openChain } from "../mods/api";
import { api, askConfirm, HOLD_TIP, isCode, PROTOS, QK, STATUS_TEXT, useGroups, useNode, useSetNode, withPinned, type AwgEngineChoice, type Detail, type HoldAction, type NodeState, type Proto } from "./api";
import { DeleteDialog, IpHistoryDialog, NewGroupDialog, OnBridgeDialog } from "./NodeDialogs";
import { UpstreamEditor, type EditorKind } from "./UpstreamDialogs";
import { ErrorLine, MENU_ITEM, Section, SecretField, StatusDot, listenError } from "./ui";
import { TUN_BYPASS, TUN_BYPASS_OFF_NOTE, TUN_BYPASS_TIP, TunBypassMark, useSysTunOn } from "../shared/systun";

type DialogName = null | "iphist" | "onbridge" | "delete" | "group" | EditorKind;

export function NodePanel({ sid, onDeleted, onMigrate }: { sid: string; onDeleted: (sids: string[]) => void; onMigrate: () => void }) {
  const q = useNode(sid);
  const [dlg, setDlg] = useState<DialogName>(null);
  if (q.isLoading) return <div className="p-6 text-muted-foreground">Загрузка...</div>;
  if (q.isError || !q.data) return <div className="p-6 text-destructive" data-testid="proxies-node-error">{errText(q.error)}</div>;
  const n = q.data;
  return (
    <div className="mx-auto flex w-full max-w-4xl flex-col gap-3 p-3 sm:p-4" data-testid={`proxies-tabpanel-${sid}`}>
      <Header n={n} onDelete={() => setDlg("delete")} />
      <div className="grid gap-3 lg:grid-cols-2">
        <GeoCard n={n} onHistory={() => setDlg("iphist")} />
        <Listen n={n} />
        <Killswitch n={n} />
        <Flags n={n} onOnBridge={() => setDlg("onbridge")} onMigrate={onMigrate} onNewGroup={() => setDlg("group")} />
      </div>
      {n.proto === "amneziawg" && <AwgSection n={n} />}
      <Upstream n={n} onEdit={(k) => setDlg(k)} />
      <NodeLog sid={sid} />
      {dlg === "iphist" && <IpHistoryDialog sid={sid} name={n.name} onClose={() => setDlg(null)} />}
      {dlg === "onbridge" && <OnBridgeDialog sid={sid} onClose={() => setDlg(null)} />}
      {dlg === "delete" && <DeleteDialog sids={[sid]} onClose={() => setDlg(null)} onDeleted={onDeleted} />}
      <DialogsTail sid={sid} dlg={dlg} close={() => setDlg(null)} />
    </div>
  );
}

function DialogsTail({ sid, dlg, close }: { sid: string; dlg: DialogName; close: () => void }) {
  const setNode = useSetNode();
  if (dlg === "group") return <NewGroupDialog sid={sid} onClose={close} onDone={setNode} />;
  if (dlg === "socks5" || dlg === "wireguard" || dlg === "amneziawg" || dlg === "openvpn")
    return <UpstreamEditor kind={dlg} sid={sid} onClose={close} onSaved={setNode} />;
  return null;
}

// ── header: status, Старт/Стоп, delete; name and order (inline editors) ──
function Header({ n, onDelete }: { n: Detail; onDelete: () => void }) {
  const setNode = useSetNode();
  const [busy, setBusy] = useState(false);
  const toggle = async () => {
    setBusy(true);
    try {
      const r = await api.toggle(n.sid);
      setNode(r.node);
    } catch (e) {
      toast.error(errText(e));
      if (isCode(e, "reserved")) setNode({ ...n, state: "reserved" });
    } finally { setBusy(false); }
  };
  const on = n.running || n.state === "starting";
  const effectiveState: NodeState = n.state === "error" || (n.unhealthy && n.state !== "stopped" && n.state !== "stopping") ? "error" : n.state;
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-lg border bg-card/40 p-3">
      <div className="flex min-w-0 flex-1 flex-col gap-1.5">
        <div className="flex items-center gap-2">
          <StatusDot state={effectiveState} testid="node-status-dot" />
          <span className={cn("text-sm font-medium", effectiveState === "error" && "text-destructive")} data-testid="node-status-text" data-state={effectiveState}>{STATUS_TEXT(n)}</span>
        </div>
        {(effectiveState === "error" || n.unhealthy) && n.upstream_reason && (
          <div className="text-xs text-destructive" data-testid="node-awg-error">{n.upstream_reason}</div>
        )}
        {n.reserve_reason && <div className="text-xs text-peach" data-testid="node-reserve-reason">{n.reserve_reason}</div>}
        <HoldLine n={n} />
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <NameEditor n={n} />
          <OrderEditor n={n} />
          <span className="text-xs text-muted-foreground">{n.sid}</span>
        </div>
      </div>
      <Button data-testid="node-toggle" data-on={on || undefined} variant={on ? "secondary" : "success"} disabled={busy || n.transitioning || n.state === "stopping"} onClick={() => void toggle()}>
        {busy || n.transitioning ? <Loader2 className="animate-spin" /> : on ? <Square /> : <Play />}{on ? "Стоп" : "Старт"}
      </Button>
      <Tip text="Удалить прокси…">
        <Button size="icon" variant="ghost" data-testid="node-delete" aria-label="Удалить прокси" onClick={onDelete}><Trash2 /></Button>
      </Tip>
    </div>
  );
}

// ── Watcher stop-list / back-off pause (node_backoff.py): mark + put on / take off ──
function HoldLine({ n }: { n: Detail }) {
  const setNode = useSetNode();
  const [busy, setBusy] = useState(false);
  const run = async (action: HoldAction, done: string) => {
    setBusy(true);
    try {
      setNode((await api.hold(n.sid, action)).node);
      toast.success(done);
    } catch (e) { toast.error(errText(e)); } finally { setBusy(false); }
  };
  const btn = (action: HoldAction, text: string, done: string, testid: string) => (
    <Button size="xs" variant="ghost" data-testid={testid} disabled={busy} onClick={() => void run(action, done)}>{text}</Button>
  );
  return (
    <div className="flex flex-wrap items-center gap-1.5 text-xs" data-testid="node-hold" data-hold={n.hold || "none"}>
      {n.hold === "stop" && (
        <>
          <Tip text={HOLD_TIP.stop}><span className="rounded bg-destructive/15 px-1.5 py-0.5 text-destructive" data-testid="node-hold-text">⛔ В стоп-листе Watcher</span></Tip>
          {btn("unstop", "Убрать из стоп-листа", `${n.name}: снова под Watcher`, "node-hold-unstop")}
        </>
      )}
      {n.hold === "pause" && (
        <>
          <Tip text={HOLD_TIP.pause}><span className="rounded bg-slow/15 px-1.5 py-0.5 text-slow" data-testid="node-hold-text">⏸ Пауза Watcher до {n.hold_text}</span></Tip>
          {btn("unpause", "Снять паузу", `${n.name}: пауза снята`, "node-hold-unpause")}
          {btn("stop", "В стоп-лист", `${n.name}: в стоп-листе Watcher`, "node-hold-stop")}
        </>
      )}
      {!n.hold && (
        <Tip text="Watcher и авторотация перестанут запускать, поднимать и останавливать этот узел (ручной старт работает)">
          <span>{btn("stop", "⛔ В стоп-лист Watcher", `${n.name}: в стоп-листе Watcher`, "node-hold-stop")}</span>
        </Tip>
      )}
    </div>
  );
}

function InlineEdit({ value, label, testid, onSave, validate, display }: {
  value: string; label: string; testid: string; display: React.ReactNode; onSave: (v: string) => Promise<void>; validate?: (v: string) => string;
}) {
  const [ed, setEd] = useState<string | null>(null);
  const [err, setErr] = useState("");
  const save = async () => {
    if (ed === null) return;
    const e = validate?.(ed) ?? "";
    if (e) { setErr(e); return; }
    try { await onSave(ed); setEd(null); setErr(""); } catch (x) { setErr(errText(x)); }
  };
  return (
    <div className="flex items-center gap-1.5 text-sm">
      <span className="text-muted-foreground">{label}</span>
      {ed === null ? (
        <>
          <span className="font-semibold" data-testid={testid}>{display}</span>
          <Tip text="Изменить"><Button size="icon-xs" variant="ghost" data-testid={`${testid}-edit`} aria-label={`Изменить: ${label}`} onClick={() => { setEd(value); setErr(""); }}><Pencil /></Button></Tip>
        </>
      ) : (
        <>
          <Input autoFocus data-testid={`${testid}-input`} className="h-7 w-44 text-sm" value={ed} onChange={(e) => setEd(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") void save(); if (e.key === "Escape") { setEd(null); setErr(""); } }} />
          <Button size="xs" data-testid={`${testid}-save`} onClick={() => void save()}>OK</Button>
          <Button size="xs" variant="ghost" onClick={() => { setEd(null); setErr(""); }}>Отмена</Button>
          {err && <span className="text-xs text-destructive" data-testid={`${testid}-error`}>{err}</span>}
        </>
      )}
    </div>
  );
}

function NameEditor({ n }: { n: Detail }) {
  const setNode = useSetNode();
  return <InlineEdit label="Имя:" testid="node-name" value={n.name} display={n.name}
    onSave={async (v) => setNode((await api.patch(n.sid, { name: v })).node)} />;
}

export function orderError(v: string): string {
  const s = v.trim().replace(",", ".");
  if (!s || Number.isNaN(Number(s))) return "Введите число";
  if (Number(s) < 0) return "Номер не может быть отрицательным";
  return "";
}

function OrderEditor({ n }: { n: Detail }) {
  const setNode = useSetNode();
  return <InlineEdit label="Номер:" testid="node-order" value={n.order_text} display={`#${n.order_text}`} validate={orderError}
    onSave={async (v) => setNode((await api.patch(n.sid, { order: v.trim().replace(",", ".") })).node)} />;
}

// ── geo / globe / IP ──
function GeoCard({ n, onHistory }: { n: Detail; onHistory: () => void }) {
  const setNode = useSetNode();
  const globeState = n.globe === "checking" ? "checking" : n.globe === "fail" ? "fail" : n.ip.confirmed || n.globe === "ok" ? "ok" : "idle";
  const run = async (fn: () => Promise<{ node: Detail; started: boolean }>, fail?: string) => {
    try { const r = await fn(); setNode(r.node); if (!r.started && fail) toast.info(fail); } catch (e) { toast.error(errText(e)); }
  };
  const copyIp = async () => {
    if (!n.ip.ip) return;
    try { await navigator.clipboard.writeText(n.ip.ip); toast.success(`IP ${n.ip.ip} скопирован`); } catch (e) { toast.error(errText(e)); }
  };
  return (
    <Section title="Гео-зона / Страна" testid="node-geo">
      <div className="text-sm" data-testid="node-geo-text">{n.geo_text}</div>
      <div className="mt-2 flex items-center gap-2 text-sm">
        <Tip text="Щелчок - проверить доступность узла">
          <button type="button" data-testid="node-globe" data-state={globeState} onClick={() => void run(() => api.globe(n.sid))} aria-label="Проверить доступность узла"
            className={cn("rounded-full p-0.5 transition-colors", { idle: "text-muted-foreground", checking: "animate-spin text-primary", ok: "text-ok", fail: "text-dead" }[globeState])}>
            <Globe className="size-5" />
          </button>
        </Tip>
        <Tip text={n.ip.ip ? "Щелчок - копировать IP" : "IP появится после проверки работающего узла"}>
          <button type="button" data-testid="node-ip-line" onClick={() => void copyIp()} className="truncate text-left font-mono text-xs">
            {n.ip.ip ? `IP ${n.ip.summary || n.ip.ip}` : "IP ещё не подтверждён"}
          </button>
        </Tip>
      </div>
      <div className="mt-2 flex flex-wrap gap-2">
        <Button size="sm" variant="secondary" data-testid="node-ip-history" onClick={onHistory}><History />История соединений</Button>
        <Button size="sm" variant="secondary" data-testid="node-check-geo" onClick={() => void run(() => api.checkGeo(n.sid), "SOCKS5 — остановлен: запустите прокси для проверки IP")}><Search />Проверить IP и гео</Button>
      </div>
    </Section>
  );
}

// ── host / port (strict validation, saved by its own button; locked for a protected node) ──
function Listen({ n }: { n: Detail }) {
  const setNode = useSetNode();
  const [host, setHost] = useState(n.host);
  const [port, setPort] = useState(String(n.port));
  const [err, setErr] = useState("");
  useEffect(() => { setHost(n.host); setPort(String(n.port)); setErr(""); }, [n.sid, n.host, n.port]);
  const local = listenError(host, port);
  const dirty = host.trim() !== n.host || port.trim() !== String(n.port);
  const locked = !!n.route_lock;
  const save = async () => {
    if (local) { setErr(local); return; }
    try { setNode((await api.patch(n.sid, { host: host.trim(), port: Number(port) })).node); setErr(""); toast.success("Адрес сохранён - заработает после перезапуска"); }
    catch (e) { setErr(errText(e)); }
  };
  const free = async () => {
    if (!await askConfirm({ title: "Освободить порт?", text: `Будут завершены процессы, занявшие порты ${n.port} и ${n.http_port}${n.running ? ", узел будет остановлен" : ""}.`, ok: "Освободить", danger: true })) return;
    try { const r = await api.freePort(n.sid); setNode(r.node); (r.ok_kill ? toast.success : toast.warning)(r.message); } catch (e) { toast.error(errText(e)); }
  };
  return (
    <Section title="Адрес" testid="node-listen">
      <div className="flex flex-wrap items-end gap-2">
        <label className="flex flex-col gap-1 text-xs"><span className="text-muted-foreground">Host</span>
          <Input data-testid="node-host" className="h-8 w-36" disabled={locked} value={host} aria-invalid={!!local || undefined} onChange={(e) => { setHost(e.target.value); setErr(""); }} /></label>
        <label className="flex flex-col gap-1 text-xs"><span className="text-muted-foreground">Port</span>
          <Input data-testid="node-port" className="h-8 w-24" inputMode="numeric" disabled={locked} value={port} aria-invalid={!!local || undefined} onChange={(e) => { setPort(e.target.value); setErr(""); }} /></label>
        <Button size="sm" data-testid="node-listen-save" disabled={locked || !dirty || !!local} onClick={() => void save()}><Save />Сохранить</Button>
        <Tip text="Завершить процессы на порту и порту + 10000">
          <Button size="sm" variant="ghost" data-testid="node-free-port" onClick={() => void free()}><Unplug />Освободить порт</Button>
        </Tip>
      </div>
      <div className="mt-1 text-xs text-muted-foreground">HTTP-порт: {/^\d+$/.test(port) ? Number(port) + 10000 : "—"}</div>
      {locked && <div className="mt-1 text-xs text-peach" data-testid="node-route-lock">🔒 {n.route_lock}</div>}
      <ErrorLine testid="node-listen-error" text={err || (dirty ? local : "")} />
    </Section>
  );
}

/** "Напрямую, мимо TUN": instances.json "tun_bypass" (PATCH /proxies/{sid}); without the main node - a note. */
function TunBypass({ n }: { n: Detail }) {
  const setNode = useSetNode();
  const sysOn = useSysTunOn();
  const set = async (on: boolean) => {
    try { setNode((await api.patch(n.sid, { tun_bypass: on })).node); } catch (e) { toast.error(errText(e)); }
  };
  return (
    <div className="mt-2 flex flex-col gap-0.5 text-sm" data-testid="node-tun-bypass-box">
      <Tip text={TUN_BYPASS_TIP}>
        <label className="flex w-fit items-center gap-2">
          <Switch data-testid="node-tun-bypass" checked={!!n.tun_bypass} onCheckedChange={(v) => void set(v)} />
          {TUN_BYPASS}{n.tun_bypass && <TunBypassMark testid="node-tun-bypass-mark" />}
        </label>
      </Tip>
      {sysOn === false && <span data-testid="node-tun-bypass-note" className="text-xs text-muted-foreground">{TUN_BYPASS_OFF_NOTE}</span>}
    </div>
  );
}

function Killswitch({ n }: { n: Detail }) {
  const setNode = useSetNode();
  const set = async (on: boolean) => {
    try { setNode((await api.patch(n.sid, { killswitch: on })).node); } catch (e) { toast.error(errText(e)); }
  };
  const verify = async () => {
    try { setNode((await api.verifyKs(n.sid)).node); toast.info("Проверка защиты от утечек запущена"); } catch (e) { toast.error(errText(e)); }
  };
  const ks = n.ks_check;
  return (
    <Section title="Killswitch" testid="node-ks">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <label className="flex items-center gap-2"><Switch data-testid="node-killswitch" checked={n.killswitch} onCheckedChange={(v) => void set(v)} />Killswitch (Защита от утечки IP)</label>
        <Badge data-testid="node-ks-badge" variant={n.killswitch ? "ok" : "outline"}>{n.killswitch ? "АКТИВЕН" : "ВЫКЛ"}</Badge>
      </div>
      <TunBypass n={n} />
      <Button className="mt-2" size="sm" variant="secondary" data-testid="node-verify-ks" onClick={() => void verify()}><ShieldCheck />Проверить Killswitch</Button>
      {ks && (ks.text || ks.state === "running") && (
        <div data-testid="node-ks-result" data-state={ks.state} className={cn("mt-2 text-xs", ks.state === "ok" ? "text-ok" : ks.state === "running" ? "text-muted-foreground" : "text-dead")}>
          {ks.state === "running" && !ks.text ? "Проверка утечки…" : ks.text}
        </div>
      )}
    </Section>
  );
}

// ── flags / roles, On-Bridge, groups ──
function Flags({ n, onOnBridge, onMigrate, onNewGroup }: { n: Detail; onOnBridge: () => void; onMigrate: () => void; onNewGroup: () => void }) {
  const setNode = useSetNode();
  const patch = async (body: Record<string, unknown>) => {
    try { setNode((await api.patch(n.sid, body)).node); } catch (e) { toast.error(errText(e)); setNode(undefined); }
  };
  const ob = async (on: boolean) => {
    try { setNode((await api.onbridge(n.sid, on)).node); toast.success(on ? "On-Bridge через цепочку включён" : "On-Bridge выключен"); } catch (e) { toast.error(errText(e)); }
  };
  const obOn = !!n.onbridge_chain;
  const obWhy = n.bridge ? "Мост не может ходить через мост" : !obOn ? n.onbridge_refusal : "";
  const flag = (key: "system_proxy" | "work_proxy" | "telegram_proxy" | "bridge", label: string, testid: string, disabled = false, tip?: string) => {
    const el = (
      <label className={cn("flex items-center gap-2", disabled && "opacity-60")}>
        <Switch data-testid={testid} checked={n[key]} disabled={disabled} onCheckedChange={(v) => void patch({ [key]: v })} />{label}
      </label>
    );
    return tip ? <Tip text={tip}><span>{el}</span></Tip> : el;
  };
  return (
    <Section title="Флаги / роли" testid="node-flags" right={<GroupMenu n={n} onNew={onNewGroup} />}>
      <div className="grid gap-2 text-sm sm:grid-cols-2">
        {flag("system_proxy", "System_Proxy", "node-flag-system", !!n.route_lock && n.system_proxy, n.route_lock ? `Не снимается: ${n.route_lock}` : undefined)}
        {flag("work_proxy", "Work_Proxy", "node-flag-work")}
        {flag("telegram_proxy", "TelegramProxy", "node-flag-telegram")}
        {flag("bridge", "🌉 Bridge", "node-flag-bridge")}
        <Tip text={obWhy || "Служебная цепочка «On-Bridge · имя»: узел ходит через мост"}>
          <label className={cn("flex items-center gap-2 sm:col-span-2", obWhy && "opacity-60")}>
            <Switch data-testid="node-onbridge" checked={obOn} disabled={!!obWhy} onCheckedChange={(v) => void ob(v)} />⛓ On-Bridge через цепочку
          </label>
        </Tip>
      </div>
      {obWhy && !obOn && <div className="mt-1 text-xs text-muted-foreground" data-testid="node-onbridge-why">{obWhy}</div>}
      <div className="mt-2 flex flex-wrap items-center gap-2">
        {n.tag_label.text && <span data-testid="node-tag-label" className="rounded px-1.5 py-0.5 text-xs" style={{ color: n.tag_label.color || undefined, background: n.tag_label.color ? `${n.tag_label.color}22` : undefined }}>{n.tag_label.text}</span>}
        {n.onbridge_chain && (
          <button type="button" data-testid="node-chain-bridge" className="text-xs text-primary underline-offset-2 hover:underline" onClick={onOnBridge}>{n.onbridge_chain.text || `⛓ ${n.onbridge_chain.name}`}</button>
        )}
        {!n.onbridge_chain && n.chain_bridge && (
          <button type="button" data-testid="node-chain-bridge" className="text-xs text-primary underline-offset-2 hover:underline" onClick={() => openChain(n.chain_bridge?.chain)}>{n.chain_bridge.text || `→ :${n.chain_bridge.port}`}</button>
        )}
      </div>
      {n.on_bridge_classic && (
        <div className="mt-2 flex flex-wrap items-center gap-2 rounded-md bg-slow/10 px-2 py-1.5 text-xs" data-testid="node-onbridge-classic">
          Классический On-Bridge (старый способ).
          <Button size="xs" variant="secondary" data-testid="node-migrate" onClick={onMigrate}>Перенести на цепочки…</Button>
        </div>
      )}
    </Section>
  );
}

function GroupMenu({ n, onNew }: { n: Detail; onNew: () => void }) {
  const setNode = useSetNode();
  const groups = useGroups();
  const [open, setOpen] = useState(false);
  const gl = groups.data ?? [];
  const mine = gl.filter((g) => n.groups.includes(g.id));
  const set = async (ids: string[]) => {
    try { setNode((await api.patch(n.sid, { groups: ids })).node); } catch (e) { toast.error(errText(e)); }
  };
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button size="xs" variant="outline" data-testid="node-groups" className="max-w-56 normal-case tracking-normal">
          <span className="truncate">{mine.length ? `📁 ${mine.map((g) => g.name).join(", ")}` : "📂 Unsorted"}</span><ChevronDown className="opacity-60" />
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-60 p-1 text-sm" data-testid="node-groups-menu">
        {gl.map((g) => (
          <label key={g.id} className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 hover:bg-accent">
            <input type="checkbox" data-testid={`node-group-item-${g.id}`} checked={n.groups.includes(g.id)}
              onChange={(e) => void set(e.target.checked ? [...n.groups, g.id] : n.groups.filter((x) => x !== g.id))} />{g.name}
          </label>
        ))}
        {gl.length > 0 && <div className="my-1 h-px bg-border" />}
        <button type="button" className={MENU_ITEM} data-testid="node-group-clear" onClick={() => { setOpen(false); void set([]); }}>📂 Убрать из всех групп (Unsorted)</button>
        <button type="button" className={MENU_ITEM} data-testid="node-group-new" onClick={() => { setOpen(false); onNew(); }}>➕ Новая группа…</button>
      </PopoverContent>
    </Popover>
  );
}

// ── AmneziaWG: engine selector, active backend badge, real HTTP/TLS/UDP probe strip ──
function AwgSection({ n }: { n: Detail }) {
  const setNode = useSetNode();
  const [busy, setBusy] = useState(false);
  const probe = n.awg_probe;
  const changeEngine = async (val: AwgEngineChoice) => {
    setBusy(true);
    try {
      const r = await api.patch(n.sid, { awg_engine: val });
      setNode(r.node);
      if (n.running) toast.info("Движок сохранён — перезапустите узел для применения");
    } catch (e) {
      toast.error(errText(e));
    } finally {
      setBusy(false);
    }
  };
  const probeBadge = (label: string, ok: boolean | null, testid: string) => {
    const val = ok === true ? "1" : ok === false ? "0" : "na";
    const cls = ok === true
      ? "bg-ok/15 text-ok"
      : ok === false
        ? "bg-destructive/15 text-destructive"
        : "bg-muted text-muted-foreground";
    const mark = ok === true ? "✓" : ok === false ? "✕" : "—";
    return (
      <span data-testid={testid} data-ok={val} className={cn("rounded px-1.5 py-0.5 font-mono text-[11px] font-medium", cls)}>
        {label} {mark}
      </span>
    );
  };
  return (
    <Section title="AmneziaWG" testid="node-awg-block">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <label className="flex flex-wrap items-center gap-2 text-xs">
          <span className="text-muted-foreground">Движок:</span>
          <select data-testid="node-awg-engine" value={n.awg_engine ?? ""} disabled={busy}
            onChange={(e) => void changeEngine(e.target.value as AwgEngineChoice)}
            className="h-8 max-w-full rounded-md border bg-background px-2 text-xs outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40">
            <option value="">По умолчанию (из настроек)</option>
            <option value="auto">Авто (подбор и резерв)</option>
            <option value="mihomo">Mihomo (Clash Meta)</option>
            <option value="xray-native">Xray Native</option>
            <option value="awg-wireproxy">amneziawg-go (awg-wireproxy)</option>
          </select>
        </label>
        {n.running && n.awg_active_engine && (
          <Badge variant="secondary" data-testid="node-awg-active-engine" className="font-mono text-xs">
            движок: {n.awg_active_engine}
          </Badge>
        )}
      </div>
      {probe && (
        <div className="mt-2.5 flex flex-wrap items-center gap-1.5" data-testid="node-awg-probe" data-ok={probe.ok ? "1" : "0"}>
          {probeBadge("HTTP", probe.tcp_http_ok, "node-awg-probe-http")}
          {probeBadge("TLS", probe.tls_ok, "node-awg-probe-tls")}
          {probeBadge("UDP", probe.udp_ok, "node-awg-probe-udp")}
          {probe.ms != null && (
            <span className="font-mono text-xs text-muted-foreground" data-testid="node-awg-probe-ms">{probe.ms} мс</span>
          )}
          {!probe.ok && probe.error && (
            <span className="text-xs text-destructive" data-testid="node-awg-probe-error">{probe.error}</span>
          )}
        </div>
      )}
    </Section>
  );
}

// ── upstream: protocol radios, VLESS field (SecretField) / summary + editor, apply ──
function Upstream({ n, onEdit }: { n: Detail; onEdit: (k: EditorKind) => void }) {
  const setNode = useSetNode();
  const qc = useQueryClient();
  const [proto, setProto] = useState<Proto>((n.proto || "vless") as Proto);
  const [url, setUrl] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => { setProto((n.proto || "vless") as Proto); setUrl(""); setErr(""); }, [n.sid, n.proto]);
  const pick = (p: Proto) => {
    setProto(p);
    setErr("");
    if (p !== "vless" && p !== n.proto) onEdit(p);   // Tk: a protocol without its link opens its dialog at once
  };
  const secret = async () => (await api.secret(n.sid)).url;
  const apply = async () => {
    setBusy(true); setErr("");
    const body: Record<string, unknown> = {};
    if (proto === "vless" && url.trim()) body.url = url.trim();
    try {
      const r = await withPinned((confirm) => api.apply(n.sid, { ...body, confirm_pinned: confirm }));
      if (!r) { setUrl(""); return; }       // "Нет" on a protected node: the saved link stays
      setNode(r.node);
      setUrl("");
      toast.success(r.action === "restart" ? "Сохранено, узел перезапускается" : "Сохранено, узел запускается");
      void qc.invalidateQueries({ queryKey: QK.node(n.sid) });
    } catch (e) {
      setErr(isCode(e, "no_url") ? "Введите ссылку VLESS (или выберите протокол и настройте его)" : errText(e));
    } finally { setBusy(false); }
  };
  const isVlessField = proto === "vless";
  return (
    <Section title="Протокол" testid="node-upstream">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-sm" role="radiogroup">
        {PROTOS.map((p) => (
          <label key={p.key} className="flex cursor-pointer items-center gap-1.5">
            <input type="radio" name={`proto-${n.sid}`} data-testid={`node-proto-${p.key}`} checked={proto === p.key} onChange={() => pick(p.key)} />{p.title}
          </label>
        ))}
        <Tip text="Старт и подписки принимают только vless, socks5, wireguard, amneziawg, openvpn">
          <span className="text-xs text-muted-foreground" data-testid="node-proto-unsupported">vmess / trojan / ss - не поддерживается</span>
        </Tip>
      </div>
      <div className="mt-3">
        {isVlessField ? (
          <div className="grid gap-1">
            <span className="text-xs text-muted-foreground">VLESS URL {n.proto && n.proto !== "vless" ? "(вставка ссылки другого типа или WireGuard .conf заменит текущий upstream)" : ""}</span>
            <SecretField testid="node-url" multiline rows={2} value={url} onChange={setUrl} saved={n.has_url && n.proto === "vless"}
              placeholder="vless://… (также wireguard:// amneziawg:// socks5:// или текст .conf)"
              reveal={n.proto === "vless" ? secret : undefined} copy={n.has_url ? secret : undefined} />
          </div>
        ) : (
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs text-muted-foreground">Исходящий {PROTOS.find((p) => p.key === proto)?.title}:</span>
            <span className="min-w-0 flex-1 truncate font-mono text-xs" data-testid="node-upstream-summary">
              {n.proto === proto ? (n.upstream_summary || "—") : "не настроен"}
            </span>
            <Button size="sm" variant="secondary" data-testid="node-upstream-edit" onClick={() => onEdit(proto as EditorKind)}>⚙️ Настроить {PROTOS.find((p) => p.key === proto)?.title}</Button>
            {proto !== "openvpn" && n.has_url && n.proto === proto && (
              <Button size="sm" variant="ghost" data-testid="node-url-copy" onClick={async () => {
                try { await navigator.clipboard.writeText(await secret()); toast.success("Ссылка скопирована"); } catch (e) { toast.error(errText(e)); }
              }}>📋</Button>
            )}
          </div>
        )}
        {isVlessField && n.proto === "vless" && n.upstream_summary && (
          <div className="mt-1 text-xs text-muted-foreground" data-testid="node-upstream-summary">{n.upstream_summary}</div>
        )}
      </div>
      <ErrorLine testid="node-apply-error" text={err} />
      <div className="mt-3 flex justify-end">
        <Button data-testid="node-apply" disabled={busy} onClick={() => void apply()}>{busy ? <Loader2 className="animate-spin" /> : <Save />}Сохранить и перезапустить</Button>
      </div>
    </Section>
  );
}

// ── log: GET once, then SSE "proxies.log" (watched for 30 s, renewed every 20 s); autoscroll only at the bottom ──
function NodeLog({ sid }: { sid: string }) {
  const [lines, setLines] = useState<string[]>([]);
  const seq = useRef(0);
  const box = useRef<HTMLDivElement>(null);
  const atBottom = useRef(true);
  useEffect(() => {
    let alive = true;
    setLines([]);
    api.log(sid).then((d) => { if (alive) { seq.current = d.seq; setLines(d.lines.slice(-500)); } }).catch(() => {});
    const t = setInterval(() => void api.watch(sid).catch(() => {}), 20_000);
    return () => { alive = false; clearInterval(t); };
  }, [sid]);
  useMainEvent("proxies.log", (d: { sid?: string; seq?: number; lines?: string[]; reset?: boolean }) => {
    if (d?.sid !== sid || !d.lines) return;
    seq.current = d.seq ?? seq.current;
    setLines((o) => (d.reset ? d.lines! : [...o, ...d.lines!]).slice(-500));
  });
  useEffect(() => {
    const el = box.current;
    if (el && atBottom.current) el.scrollTop = el.scrollHeight;
  }, [lines]);
  return (
    <Section title="Лог подключения">
      <div ref={box} data-testid="node-log" data-lines={lines.length}
        onScroll={(e) => { const el = e.currentTarget; atBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24; }}
        className="h-44 overflow-auto rounded-md bg-background/60 p-2 font-mono text-[11px] leading-relaxed">
        {lines.length === 0 ? <span className="text-muted-foreground">Пусто</span> : lines.map((l, i) => <div key={i} className="whitespace-pre-wrap break-all">{l}</div>)}
      </div>
    </Section>
  );
}
