/** Dialogs of the section «Приложения»: questions (messagebox), the program name (simpledialog), the traffic report,
 * the proxy picker of a subgroup (apps_picker.ProxyPicker), the hop picker (HopPicker), the chain chooser
 * (apps_chain_chooser.ChainChooser), a step of "⚡ Цепочка из избранного…" (SetChoice) and the favorites dialog
 * (chains_picker.SetPicker). One host, promise API: each opener resolves the answer (null = cancelled). */
import { useEffect, useMemo, useRef, useState } from "react";
import { create } from "zustand";
import { ArrowDown, ArrowUp, Check, GripVertical, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { protoTitle, type ChooserItem, type HopRef, type HopRow, type NodeInfo } from "./api";
import { MiniChain } from "./ChainBits";

type Spec =
  | { kind: "confirm"; title: string; text: string; yes: string; danger: boolean; resolve: (v: boolean) => void }
  | { kind: "prompt"; title: string; text: string; value: string; resolve: (v: string | null) => void }
  | { kind: "info"; title: string; text: string; resolve: (v: null) => void }
  | { kind: "proxies"; title: string; proto: string; nodes: NodeInfo[]; legacy: boolean; selected: string[]; groups: Opt[]; workspaces: Opt[]; resolve: (v: string[] | null) => void }
  | { kind: "hop"; title: string; rows: HopRow[]; current: HopRef | null; protos: string[]; groups: Opt[]; workspaces: Opt[]; legacy: boolean; resolve: (v: HopRef | null) => void }
  | { kind: "chooser"; title: string; items: ChooserItem[]; current: string; resolve: (v: string | null) => void }
  | { kind: "step"; title: string; head: string; items: { id: string; name: string; n: number }[]; newLabel: string; resolve: (v: string | null) => void }
  | { kind: "set"; title: string; types: string[]; rows: (NodeInfo & { reason: string })[]; resolve: (v: { name: string; proxies: string[]; types: string[] } | null) => void };
interface Opt { id: string; name: string }

const useDlg = create<{ spec: Spec | null; set: (s: Spec | null) => void }>((set) => ({ spec: null, set: (spec) => set({ spec }) }));
const open = <T,>(make: (resolve: (v: T) => void) => Spec) => new Promise<T>((resolve) => useDlg.getState().set(make(resolve)));

export const NEW_SET = "+new";
export const ask = (title: string, text: string, yes = "Да", danger = false) =>
  open<boolean>((resolve) => ({ kind: "confirm", title, text, yes, danger, resolve }));
export const askText = (title: string, text: string, value = "") =>
  open<string | null>((resolve) => ({ kind: "prompt", title, text, value, resolve }));
export const showInfo = (title: string, text: string) => open<null>((resolve) => ({ kind: "info", title, text, resolve }));
export const pickProxies = (p: Omit<Extract<Spec, { kind: "proxies" }>, "kind" | "resolve">) =>
  open<string[] | null>((resolve) => ({ kind: "proxies", ...p, resolve }));
export const pickHop = (p: Omit<Extract<Spec, { kind: "hop" }>, "kind" | "resolve">) =>
  open<HopRef | null>((resolve) => ({ kind: "hop", ...p, resolve }));
export const pickChain = (p: Omit<Extract<Spec, { kind: "chooser" }>, "kind" | "resolve">) =>
  open<string | null>((resolve) => ({ kind: "chooser", ...p, resolve }));
export const pickStep = (p: Omit<Extract<Spec, { kind: "step" }>, "kind" | "resolve">) =>
  open<string | null>((resolve) => ({ kind: "step", ...p, resolve }));
export const pickSet = (p: Omit<Extract<Spec, { kind: "set" }>, "kind" | "resolve">) =>
  open<{ name: string; proxies: string[]; types: string[] } | null>((resolve) => ({ kind: "set", ...p, resolve }));

export function AppsDialogs() {
  const { spec, set } = useDlg();
  const done = (v: unknown) => {
    if (spec) (spec.resolve as (x: unknown) => void)(v);
    set(null);
  };
  const cancel = () => done(spec?.kind === "confirm" ? false : null);
  const wide = spec && ["proxies", "hop", "chooser", "set"].includes(spec.kind);
  return (
    <Dialog open={!!spec} onOpenChange={(o) => { if (!o) cancel(); }}>
      {spec && (
        <DialogContent data-testid={`apps-dlg-${spec.kind}`}
          className={cn(wide && "flex max-h-[min(88vh,760px)] flex-col sm:max-w-2xl", spec.kind === "chooser" && "sm:max-w-3xl")}
          onOpenAutoFocus={(e) => { if (spec.kind === "confirm" || spec.kind === "info") e.preventDefault(); }}>
          <DialogHeader>
            <DialogTitle className="leading-snug">{spec.title}</DialogTitle>
            {(spec.kind === "confirm" || spec.kind === "prompt") && spec.text && (
              <DialogDescription className="whitespace-pre-line">{spec.text}</DialogDescription>
            )}
            {spec.kind !== "confirm" && spec.kind !== "prompt" && <DialogDescription className="sr-only">{spec.title}</DialogDescription>}
          </DialogHeader>
          {spec.kind === "confirm" && (
            <DialogFooter>
              <Button variant="outline" onClick={() => done(false)} data-testid="apps-dlg-no">Отмена</Button>
              <Button variant={spec.danger ? "destructive" : "default"} onClick={() => done(true)} data-testid="apps-dlg-yes">{spec.yes}</Button>
            </DialogFooter>
          )}
          {spec.kind === "prompt" && <PromptBody spec={spec} done={done} />}
          {spec.kind === "info" && (
            <>
              <pre className="max-h-[50vh] overflow-auto rounded-md border bg-muted/40 p-3 font-mono text-[12px] whitespace-pre-wrap" data-testid="apps-info-text">{spec.text}</pre>
              <DialogFooter><Button onClick={() => done(null)} data-testid="apps-dlg-ok">OK</Button></DialogFooter>
            </>
          )}
          {spec.kind === "proxies" && <ProxyPicker spec={spec} done={done} />}
          {spec.kind === "hop" && <HopPicker spec={spec} done={done} />}
          {spec.kind === "chooser" && <Chooser spec={spec} done={done} />}
          {spec.kind === "step" && <StepBody spec={spec} done={done} />}
          {spec.kind === "set" && <SetBody spec={spec} done={done} />}
        </DialogContent>
      )}
    </Dialog>
  );
}

function PromptBody({ spec, done }: { spec: Extract<Spec, { kind: "prompt" }>; done: (v: unknown) => void }) {
  const [v, setV] = useState(spec.value);
  return (
    <form className="grid gap-3" onSubmit={(e) => { e.preventDefault(); if (v.trim()) done(v); }}>
      <Input autoFocus value={v} onChange={(e) => setV(e.target.value)} data-testid="apps-prompt-input" />
      <DialogFooter>
        <Button type="button" variant="outline" onClick={() => done(null)} data-testid="apps-dlg-no">Отмена</Button>
        <Button type="submit" disabled={!v.trim()} data-testid="apps-prompt-ok">OK</Button>
      </DialogFooter>
    </form>
  );
}

function SearchBox({ value, onChange, label, testid, onKey }: { value: string; onChange: (v: string) => void; label: string; testid: string; onKey?: (e: React.KeyboardEvent) => void }) {
  return (
    <label className="grid gap-1 text-xs text-muted-foreground">
      {label}
      <span className="relative">
        <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
        <Input autoFocus value={value} onChange={(e) => onChange(e.target.value)} onKeyDown={onKey} className="pl-8" data-testid={testid} />
      </span>
    </label>
  );
}

function Select({ value, onChange, items, all, testid, disabled }: { value: string; onChange: (v: string) => void; items: Opt[]; all: string; testid: string; disabled?: boolean }) {
  return (
    <select value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)} data-testid={testid}
      className="h-8 min-w-0 rounded-md border bg-card px-2 text-[13px] disabled:opacity-50">
      <option value="">{all}</option>
      {items.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
    </select>
  );
}

const norm = (s: string) => s.toLowerCase().split(/\s+/).filter(Boolean).join(" ");
const nodeText = (n: NodeInfo) => `${n.name} ${n.sid} ${n.port ?? ""}`.toLowerCase();

/** apps_picker.suggest: names starting with the text first, then the ones containing it. */
export function suggest(nodes: NodeInfo[], text: string, proto: string, limit = 8): string[] {
  const q = norm(text);
  if (!q) return [];
  const starts: string[] = [], contains: string[] = [], seen = new Set<string>();
  for (const n of nodes) {
    if (proto && n.proto !== null && n.proto !== proto) continue;
    const key = n.name.toLowerCase();
    if (!n.name || seen.has(key)) continue;
    if (key.startsWith(q)) { starts.push(n.name); seen.add(key); }
    else if (key.includes(q) || n.sid.toLowerCase().includes(q)) { contains.push(n.name); seen.add(key); }
  }
  return [...starts, ...contains].slice(0, limit);
}

/** apps_picker.filter_nodes: the chosen first (in their order), then the proxies of the type passing the filters. */
export function filterNodes(nodes: NodeInfo[], proto: string, query: string, ws: string, group: string, selected: string[]): NodeInfo[] {
  const by = new Map(nodes.map((n) => [n.sid, n]));
  const out = selected.map((s) => by.get(s)).filter(Boolean) as NodeInfo[];
  const q = norm(query);
  for (const n of nodes) {
    if (selected.includes(n.sid)) continue;
    if (proto && n.proto !== null && n.proto !== proto) continue;
    if (ws && n.workspaces !== null && !n.workspaces.includes(ws)) continue;
    if (group && n.groups !== null && !n.groups.includes(group)) continue;
    if (q && !nodeText(n).includes(q)) continue;
    out.push(n);
  }
  return out;
}

function useSuggest(nodes: NodeInfo[], proto: string) {
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const [at, setAt] = useState(-1);
  const items = useMemo(() => suggest(nodes, query, proto), [nodes, query, proto]);
  const exact = items.length === 1 && items[0].toLowerCase() === query.trim().toLowerCase();
  const shown = open && items.length > 0 && !exact;
  const change = (v: string) => { setQuery(v); setOpen(true); setAt(-1); };
  const pick = (i: number) => { if (items[i] !== undefined) setQuery(items[i]); setOpen(false); };
  const onKey = (e: React.KeyboardEvent, cancel: () => void) => {
    if (e.key === "ArrowDown" && shown) { e.preventDefault(); setAt((a) => Math.min(items.length - 1, a + 1)); }
    else if (e.key === "ArrowUp" && shown) { e.preventDefault(); setAt((a) => Math.max(0, a < 0 ? items.length - 1 : a - 1)); }
    else if (e.key === "Enter" && shown) { e.preventDefault(); pick(at < 0 ? 0 : at); }
    else if (e.key === "Escape") {
      e.preventDefault(); e.stopPropagation();
      if (shown) setOpen(false); else if (query) setQuery(""); else cancel();
    }
  };
  return { query, change, items, shown, at, pick, onKey };
}

function Suggestions({ s }: { s: ReturnType<typeof useSuggest> }) {
  if (!s.shown) return null;
  return (
    <div className="absolute inset-x-0 top-full z-10 mt-1 overflow-hidden rounded-md border border-primary/60 bg-popover shadow-lg" data-testid="apps-suggest" role="listbox">
      {s.items.map((name, i) => (
        <button key={name} type="button" role="option" aria-selected={i === s.at} onMouseDown={(e) => e.preventDefault()} onClick={() => s.pick(i)}
          className={cn("block w-full truncate px-3 py-1.5 text-left text-[13px] hover:bg-accent", i === s.at && "bg-accent")} data-testid="apps-suggest-item">{name}</button>
      ))}
    </div>
  );
}

function ProxyPicker({ spec, done }: { spec: Extract<Spec, { kind: "proxies" }>; done: (v: unknown) => void }) {
  const s = useSuggest(spec.nodes, spec.legacy ? "" : spec.proto);
  const [ws, setWs] = useState("");
  const [group, setGroup] = useState("");
  const [sel, setSel] = useState<string[]>(() => [...new Set(spec.selected.filter(Boolean))]);
  const [drag, setDrag] = useState<string | null>(null);
  const known = new Set(spec.nodes.map((n) => n.sid));
  const shown = filterNodes(spec.nodes, spec.proto, s.query, spec.legacy ? "" : ws, spec.legacy ? "" : group, sel);
  const toggle = (sid: string) => setSel((x) => (x.includes(sid) ? x.filter((y) => y !== sid) : [...x, sid]));
  const move = (sid: string, d: number) => setSel((x) => {
    const i = x.indexOf(sid), j = i + d;
    if (i < 0 || j < 0 || j >= x.length) return x;
    const o = [...x];
    [o[i], o[j]] = [o[j], o[i]];
    return o;
  });
  const dropBefore = (sid: string, before: string) => setSel((x) => {
    if (sid === before) return x;
    const o = x.filter((y) => y !== sid);
    o.splice(o.indexOf(before) < 0 ? o.length : o.indexOf(before), 0, sid);
    return o;
  });
  const row = (n: NodeInfo | { sid: string; name: string; unknown: true }) => {
    const sid = n.sid;
    const chosen = sel.includes(sid);
    const unknown = "unknown" in n;
    return (
      <div key={sid} data-testid={`apps-pick-row-${sid}`} data-chosen={chosen || undefined}
        draggable={chosen} onDragStart={() => setDrag(sid)} onDragEnd={() => setDrag(null)}
        onDragOver={(e) => { if (drag && chosen) e.preventDefault(); }} onDrop={(e) => { e.preventDefault(); if (drag) dropBefore(drag, sid); setDrag(null); }}
        className={cn("flex min-w-0 items-center gap-2 rounded-md px-2 py-1.5 text-[13px]", chosen ? "bg-accent/70" : "hover:bg-accent/40", drag === sid && "opacity-50")}>
        <input type="checkbox" checked={chosen} onChange={() => toggle(sid)} className="size-4 shrink-0 accent-[var(--primary)]" data-testid={`apps-pick-check-${sid}`} aria-label={n.name} />
        <span className={cn("size-2 shrink-0 rounded-full", !unknown && (n as NodeInfo).running ? "bg-ok" : "bg-muted-foreground/40")} aria-hidden />
        <button type="button" className={cn("min-w-0 truncate text-left", chosen && "font-semibold")} onClick={() => toggle(sid)}>{n.name}</button>
        <span className="shrink-0 text-muted-foreground tabular">{unknown ? "(нет в vless2socks)" : (n as NodeInfo).port ? `:${(n as NodeInfo).port}` : ""}</span>
        <span className="hidden min-w-0 truncate text-[11px] text-muted-foreground/80 sm:inline">{sid}</span>
        {chosen && (
          <span className="ml-auto flex shrink-0 items-center gap-0.5">
            <GripVertical className="size-4 cursor-grab text-muted-foreground" aria-label="Перетащите, чтобы изменить порядок" />
            <Button size="icon-xs" variant="ghost" onClick={() => move(sid, -1)} data-testid={`apps-pick-up-${sid}`} aria-label="Выше"><ArrowUp /></Button>
            <Button size="icon-xs" variant="ghost" onClick={() => move(sid, 1)} data-testid={`apps-pick-down-${sid}`} aria-label="Ниже"><ArrowDown /></Button>
          </span>
        )}
      </div>
    );
  };
  return (
    <>
      <div className="grid gap-2">
        <div className="relative">
          <SearchBox value={s.query} onChange={s.change} label="Поиск по названию" testid="apps-pick-search" onKey={(e) => s.onKey(e, () => done(null))} />
          <Suggestions s={s} />
        </div>
        <div className="flex flex-wrap gap-2">
          <Select value={ws} onChange={setWs} items={spec.workspaces} all="Все WorkSpace" testid="apps-pick-ws" disabled={spec.legacy} />
          <Select value={group} onChange={setGroup} items={spec.groups} all="Все группы" testid="apps-pick-group" disabled={spec.legacy} />
        </div>
        {spec.legacy && <div className="text-xs text-slow" data-testid="apps-pick-legacy">vless2socks старой версии: у прокси нет типа и групп - показаны все прокси, фильтры недоступны</div>}
      </div>
      <div className="-mx-1 min-h-[160px] flex-1 overflow-auto px-1" data-testid="apps-pick-list">
        {sel.filter((x) => !known.has(x)).map((sid) => row({ sid, name: sid, unknown: true }))}
        {shown.map((n) => row(n))}
        {!shown.length && !sel.length && <div className="py-6 text-center text-sm text-muted-foreground">Нет прокси этого типа</div>}
      </div>
      <DialogFooter className="items-center sm:justify-between">
        <span className="text-[13px] text-muted-foreground" data-testid="apps-pick-count">Выбрано: {sel.length}</span>
        <div className="flex gap-2">
          <Button variant="outline" onClick={() => done(null)} data-testid="apps-dlg-no">Отмена</Button>
          <Button onClick={() => done(sel)} data-testid="apps-pick-ok">OK</Button>
        </div>
      </DialogFooter>
    </>
  );
}

function HopPicker({ spec, done }: { spec: Extract<Spec, { kind: "hop" }>; done: (v: unknown) => void }) {
  const nodes = useMemo(() => spec.rows.map((r) => r.node).filter(Boolean) as NodeInfo[], [spec.rows]);
  const s = useSuggest(nodes, "");
  const [ws, setWs] = useState("");
  const [group, setGroup] = useState("");
  const [proto, setProto] = useState("");
  const order = [...spec.protos, ...["vless", "wireguard", "amneziawg", "socks5", "openvpn"].filter((p) => !spec.protos.includes(p))];
  const q = norm(s.query);
  const rows = spec.rows.filter((r) => {
    if (r.node === null) {
      if (q && !`${r.title} ${r.hop.ref}`.toLowerCase().includes(q)) return false;
      return !proto || r.proto === proto;
    }
    const n = r.node;
    if (proto && n.proto !== null && n.proto !== proto) return false;
    if (!spec.legacy && ws && n.workspaces !== null && !n.workspaces.includes(ws)) return false;
    if (!spec.legacy && group && n.groups !== null && !n.groups.includes(group)) return false;
    return !q || nodeText(n).includes(q);
  });
  const cur = (h: HopRef) => spec.current?.kind === h.kind && spec.current?.ref === h.ref;
  return (
    <>
      <div className="grid gap-2">
        <div className="relative">
          <SearchBox value={s.query} onChange={s.change} label="Поиск по названию" testid="apps-hop-search" onKey={(e) => s.onKey(e, () => done(null))} />
          <Suggestions s={s} />
        </div>
        <div className="flex flex-wrap gap-2">
          <Select value={ws} onChange={setWs} items={spec.workspaces} all="Все WorkSpace" testid="apps-hop-ws" disabled={spec.legacy} />
          <Select value={group} onChange={setGroup} items={spec.groups} all="Все группы" testid="apps-hop-group" disabled={spec.legacy} />
          <Select value={proto} onChange={setProto} items={order.map((p) => ({ id: p, name: protoTitle(p) }))} all="Все типы" testid="apps-hop-proto" />
        </div>
      </div>
      <div className="-mx-1 min-h-[160px] flex-1 overflow-auto px-1" data-testid="apps-hop-list">
        {rows.map((r) => {
          const key = `${r.hop.kind}:${r.hop.ref}`;
          const blocked = !!r.reason;
          return (
            <button key={key} type="button" disabled={blocked} onClick={() => done(r.hop)} data-testid={`apps-hop-row-${key}`} data-blocked={blocked || undefined}
              className={cn("flex w-full min-w-0 flex-col rounded-md px-2 py-1.5 text-left text-[13px]", cur(r.hop) ? "bg-accent" : "hover:bg-accent/50", blocked && "cursor-not-allowed opacity-60 hover:bg-transparent")}>
              <span className="flex min-w-0 items-center gap-2">
                {r.node === null ? <span className="shrink-0 text-purple" aria-hidden>▣</span>
                  : <span className={cn("size-2 shrink-0 rounded-full", r.node.running ? "bg-ok" : "bg-muted-foreground/40")} aria-hidden />}
                <span className={cn("min-w-0 truncate", cur(r.hop) && "font-semibold", blocked && "text-muted-foreground")}>{r.title}</span>
                {r.node && <span className="shrink-0 text-[11px] text-purple">{[protoTitle(r.node.proto), r.node.port ? `:${r.node.port}` : ""].filter(Boolean).join(" · ")}</span>}
                <span className="hidden min-w-0 truncate text-[11px] text-muted-foreground/80 sm:inline">{r.hop.ref}</span>
              </span>
              {blocked && <span className="pl-4 text-[11px] text-muted-foreground" data-testid="apps-hop-reason">{r.reason}</span>}
            </button>
          );
        })}
        {!rows.length && <div className="py-6 text-center text-sm text-muted-foreground">Нет подходящих прокси</div>}
      </div>
      <DialogFooter className="items-center sm:justify-between">
        <span className="text-[13px] text-muted-foreground">Щелчок по строке - выбрать</span>
        <Button variant="outline" onClick={() => done(null)} data-testid="apps-dlg-no">Отмена</Button>
      </DialogFooter>
    </>
  );
}

/** apps_chain_chooser.info_line */
export function infoLine(it: ChooserItem): string {
  const parts: string[] = [];
  if (it.owner) parts.push(`для: ${it.owner}`);
  parts.push(it.users.length ? `используют: ${it.users.join(", ")}` : "пока никто не использует");
  let text = parts.join(" · ");
  if (it.service) text = (it.clone ? `служебная On-Bridge · у приложения уже есть копия ${it.clone} - будет выбрана она` : "служебная On-Bridge · будет создана копия для приложения") + " · " + text;
  else if (it.copy) text = copyLine(it) + " · " + text;
  if (it.problem) text += ` · нельзя: ${it.problem}`;
  return text;
}

/** ⚙ «Создавать дубль цепочки»: what choosing an ordinary chain gives the app (its copy - the existing one or a new one). */
export const copyLine = (it: ChooserItem) =>
  it.clone ? `у приложения уже есть дубль ${it.clone} - будет выбран он` : "будет создан дубль цепочки для приложения (свой порт)";

function Chooser({ spec, done }: { spec: Extract<Spec, { kind: "chooser" }>; done: (v: unknown) => void }) {
  const [query, setQuery] = useState("");
  const [sel, setSel] = useState(spec.items.some((i) => i.id === spec.current) ? spec.current : "");
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  const shown = spec.items.filter((it) => words.every((w) => `${it.name} ${it.search} ${it.id}`.toLowerCase().includes(w)));
  const okSel = !!sel && shown.some((i) => i.id === sel) && !spec.items.find((i) => i.id === sel)?.problem;
  const curRef = useRef<HTMLDivElement>(null);
  useEffect(() => { curRef.current?.scrollIntoView({ block: "nearest" }); }, []);
  return (
    <>
      <SearchBox value={query} onChange={setQuery} label="Поиск по имени" testid="apps-chooser-search"
        onKey={(e) => { if (e.key === "Enter" && okSel) { e.preventDefault(); done(sel); } }} />
      <div className="-mx-1 min-h-[160px] flex-1 space-y-2 overflow-auto px-1" data-testid="apps-chooser-list">
        {shown.map((it) => (
          <div key={it.id} ref={it.id === spec.current ? curRef : undefined} role="button" tabIndex={0} data-testid={`apps-chooser-card-${it.id}`}
            data-selected={it.id === sel || undefined} data-blocked={it.problem ? true : undefined}
            onClick={() => { if (!it.problem) setSel(it.id); }} onDoubleClick={() => { if (!it.problem) done(it.id); }}
            className={cn("cursor-pointer rounded-lg border-2 bg-card p-2 transition-colors", it.id === sel ? "border-primary" : it.id === spec.current ? "border-peach" : "border-border hover:border-primary/40", it.problem && "cursor-not-allowed")}>
            <MiniChain view={it.view} readOnly />
            <div className="mt-1 flex flex-wrap items-baseline gap-x-2 text-[11px]">
              {it.id === spec.current && <span className="font-semibold text-peach">✓ сейчас у приложения</span>}
              {it.copy && !it.service && <span className="font-semibold text-primary" data-testid={`apps-chooser-copy-${it.id}`} data-clone={it.clone || undefined}>⧉ дубль</span>}
              <span className={cn("min-w-0", it.problem ? "text-slow" : "text-muted-foreground")}>{infoLine(it)}</span>
            </div>
          </div>
        ))}
        {!spec.items.length && <div className="py-6 text-sm text-muted-foreground">Собранных цепочек пока нет. Создайте цепочку в моде «Цепочки» или справа ( + ) в мини-редакторе приложения</div>}
        {spec.items.length > 0 && !shown.length && <div className="py-6 text-center text-sm text-muted-foreground">Ничего не найдено</div>}
      </div>
      <DialogFooter className="items-center sm:justify-between">
        <span className="text-[12px] text-muted-foreground" data-testid="apps-chooser-count">{spec.items.length ? `Цепочек: ${shown.length} из ${spec.items.length}. Щелчок - выделить, двойной щелчок - выбрать` : ""}</span>
        <div className="flex gap-2">
          <Button variant="outline" onClick={() => done(null)} data-testid="apps-dlg-no">Отмена</Button>
          <Button disabled={!okSel} onClick={() => done(sel)} data-testid="apps-chooser-ok">Выбрать</Button>
        </div>
      </DialogFooter>
    </>
  );
}

function StepBody({ spec, done }: { spec: Extract<Spec, { kind: "step" }>; done: (v: unknown) => void }) {
  const [v, setV] = useState(spec.items[0]?.id ?? "");
  return (
    <>
      <div className="text-sm font-medium">{spec.head}</div>
      <div className="grid max-h-[50vh] gap-1 overflow-auto" role="radiogroup" data-testid="apps-step-list">
        {spec.items.map((it) => (
          <label key={it.id} className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-[13px] hover:bg-accent/50" onDoubleClick={() => done(it.id)}>
            <input type="radio" name="apps-step" checked={v === it.id} onChange={() => setV(it.id)} className="accent-[var(--primary)]" data-testid={`apps-step-${it.id}`} />
            {it.name} ({it.n})
          </label>
        ))}
        {!spec.items.length && <div className="text-[13px] text-muted-foreground">Избранного этого типа пока нет - создайте новое</div>}
      </div>
      <DialogFooter className="sm:justify-between">
        <Button variant="secondary" onClick={() => done(NEW_SET)} data-testid="apps-step-new">{spec.newLabel}</Button>
        <div className="flex gap-2">
          <Button variant="outline" onClick={() => done(null)} data-testid="apps-dlg-no">Отмена</Button>
          <Button disabled={!v} onClick={() => done(v)} data-testid="apps-step-next">Далее</Button>
        </div>
      </DialogFooter>
    </>
  );
}

function SetBody({ spec, done }: { spec: Extract<Spec, { kind: "set" }>; done: (v: unknown) => void }) {
  const [name, setName] = useState("");
  const [types, setTypes] = useState<string[]>(spec.types);
  const [sel, setSel] = useState<string[]>([]);
  const [q, setQ] = useState("");
  const rows = spec.rows.filter((r) => (!r.proto || types.includes(r.proto)) && (!q || nodeText(r).includes(norm(q))));
  return (
    <>
      <div className="grid gap-2">
        <label className="grid gap-1 text-xs text-muted-foreground">Название
          <Input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="Избранное" data-testid="apps-set-name" />
        </label>
        {spec.types.length > 1 && (
          <div className="flex flex-wrap gap-3 text-[13px]">
            {spec.types.map((tp) => (
              <label key={tp} className="flex items-center gap-1.5">
                <input type="checkbox" checked={types.includes(tp)} className="accent-[var(--primary)]" data-testid={`apps-set-type-${tp}`}
                  onChange={() => setTypes((x) => (x.includes(tp) ? (x.length > 1 ? x.filter((y) => y !== tp) : x) : [...x, tp]))} />
                {protoTitle(tp)}
              </label>
            ))}
          </div>
        )}
        <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Поиск" data-testid="apps-set-search" />
      </div>
      <div className="-mx-1 min-h-[140px] flex-1 overflow-auto px-1" data-testid="apps-set-list">
        {rows.map((r) => (
          <label key={r.sid} className={cn("flex min-w-0 items-center gap-2 rounded-md px-2 py-1.5 text-[13px] hover:bg-accent/40", r.reason && "opacity-60")}>
            <input type="checkbox" disabled={!!r.reason} checked={sel.includes(r.sid)} className="accent-[var(--primary)]" data-testid={`apps-set-check-${r.sid}`}
              onChange={() => setSel((x) => (x.includes(r.sid) ? x.filter((y) => y !== r.sid) : [...x, r.sid]))} />
            <span className={cn("size-2 shrink-0 rounded-full", r.running ? "bg-ok" : "bg-muted-foreground/40")} aria-hidden />
            <span className="min-w-0 truncate">{r.name}</span>
            <span className="shrink-0 text-[11px] text-purple">{protoTitle(r.proto)}{r.port ? ` · :${r.port}` : ""}</span>
            {r.reason && <span className="min-w-0 truncate text-[11px] text-muted-foreground">{r.reason}</span>}
          </label>
        ))}
        {!rows.length && <div className="py-6 text-center text-sm text-muted-foreground">Нет подходящих прокси</div>}
      </div>
      <DialogFooter className="items-center sm:justify-between">
        <span className="text-[13px] text-muted-foreground">Выбрано: {sel.length}</span>
        <div className="flex gap-2">
          <Button variant="outline" onClick={() => done(null)} data-testid="apps-dlg-no">Отмена</Button>
          <Button disabled={!sel.length} onClick={() => done({ name: name.trim(), proxies: sel, types })} data-testid="apps-set-ok"><Check />Сохранить</Button>
        </div>
      </DialogFooter>
    </>
  );
}
