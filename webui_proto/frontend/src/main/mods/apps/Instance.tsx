/** The card of an instance ("Приложение1": its programs, the "Автоподъём (Watcher)" flag) with the blocks of its
 * programs (apps_console._instance_card / _app_block / _sub_row / _add_sub_row). */
import { useEffect, useRef, useState } from "react";
import { ArrowDown, ArrowUp, ChevronDown, GripVertical, Link2, Pencil, Plus, Search, Trash2, X } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { act, protoTitle, useAppsUi, type AppRow, type AppsState, type Instance, type Sub } from "./api";
import { ChainEditor } from "./ChainEditor";
import { Globe } from "./ChainBits";
import { ask, askText, pickProxies, showInfo } from "./dialogs";

/** The name with inline rename (double click or ✎; Enter / leaving the field saves, Esc cancels). */
export function InlineName({ value, onSave, className, testid }: { value: string; onSave: (v: string) => void; className?: string; testid: string }) {
  const [edit, setEdit] = useState(false);
  const [v, setV] = useState(value);
  const done = useRef(false);
  useEffect(() => { if (edit) { setV(value); done.current = false; } }, [edit, value]);
  const finish = (save: boolean) => {
    if (done.current) return;
    done.current = true;
    setEdit(false);
    if (save && v.split(/\s+/).join(" ").trim() && v !== value) onSave(v);
  };
  if (edit)
    return (
      <Input autoFocus value={v} onChange={(e) => setV(e.target.value)} onFocus={(e) => e.currentTarget.select()} data-testid={`${testid}-input`}
        onKeyDown={(e) => { if (e.key === "Enter") finish(true); if (e.key === "Escape") { e.stopPropagation(); finish(false); } }}
        onBlur={() => finish(true)} className={cn("h-7 w-[min(260px,60vw)] px-2", className)} />
    );
  return (
    <span className="group/name inline-flex min-w-0 items-center gap-1">
      <Tip text="Переименовать (двойной щелчок)">
        <span className={cn("min-w-0 cursor-text truncate", className)} onDoubleClick={() => setEdit(true)} data-testid={testid}>{value}</span>
      </Tip>
      <button type="button" onClick={() => setEdit(true)} data-testid={`${testid}-edit`} aria-label="Переименовать"
        className="inline-flex size-5 shrink-0 items-center justify-center rounded text-muted-foreground opacity-60 hover:bg-accent hover:opacity-100 sm:opacity-0 sm:group-hover/name:opacity-100">
        <Pencil className="size-3" />
      </button>
    </span>
  );
}

/** "+ программа": a file (.exe, only its name reaches the page) or a typed name. */
function AddProgram({ onAdd, testid, label = "+ программа" }: { onAdd: (exe: string) => void; testid: string; label?: string }) {
  const file = useRef<HTMLInputElement>(null);
  return (
    <>
      <input ref={file} type="file" accept=".exe" className="hidden" data-testid={`${testid}-file`}
        onChange={(e) => { const f = e.target.files?.[0]; if (f) onAdd(f.name); e.target.value = ""; }} />
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button size="xs" variant="ghost" className="text-primary" data-testid={testid}>{label}<ChevronDown /></Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuItem onSelect={() => file.current?.click()} data-testid={`${testid}-pick`}>Выбрать .exe…</DropdownMenuItem>
          <DropdownMenuItem data-testid={`${testid}-typed`} onSelect={async () => {
            const v = await askText("Приложения", "Имя программы (например Discord.exe):");
            if (v && v.trim()) onAdd(v.trim());
          }}>Ввести имя программы…</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </>
  );
}
export { AddProgram };

export function InstanceCard({ inst, st, lit }: { inst: Instance; st: AppsState; lit: string }) {
  return (
    <section className="rounded-xl border bg-card p-3 shadow-xs" data-testid={`apps-inst-${inst.id}`}>
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        <InlineName value={inst.name} className="text-[15px] font-semibold" testid={`apps-inst-name-${inst.id}`}
          onSave={(v) => void act("instance_rename", { iid: inst.id, name: v })} />
        <div className="ml-auto flex items-center gap-1">
          <AddProgram testid={`apps-inst-add-${inst.id}`} onAdd={(exe) => void act("app_add", { iid: inst.id, exe })} />
          <Tip text="Удалить приложение со всеми программами">
            <Button size="icon-xs" variant="ghost" className="text-destructive" data-testid={`apps-inst-del-${inst.id}`}
              onClick={async () => { if (await ask("Приложения", `Удалить «${inst.name}» со всеми программами?`, "Удалить", true)) void act("instance_delete", { iid: inst.id }); }}>
              <Trash2 />
            </Button>
          </Tip>
        </div>
      </div>
      <label className="mt-1 flex w-fit cursor-pointer items-center gap-2 text-[13px] text-muted-foreground">
        <Switch checked={inst.auto} onCheckedChange={(v) => void act("instance_auto", { iid: inst.id, on: v })} data-testid={`apps-inst-auto-${inst.id}`} />
        Автоподъём (Watcher)
      </label>
      {!inst.apps.length && <div className="mt-2 text-[13px] text-muted-foreground" data-testid="apps-no-programs">нет программ - нажмите «+ программа»</div>}
      <div className="mt-2 space-y-2">
        {inst.apps.map((a) => <AppBlock key={a.sys} app={a} st={st} lit={lit === a.sys} />)}
      </div>
    </section>
  );
}

function AppBlock({ app, st, lit }: { app: AppRow; st: AppsState; lit: boolean }) {
  const { open, toggleChain, pending, setPending } = useAppsUi();
  const opened = !!open[app.sys];
  const box = useRef<HTMLDivElement>(null);
  const [drag, setDrag] = useState<string | null>(null);
  useEffect(() => { if (lit) box.current?.scrollIntoView({ block: "center", behavior: "smooth" }); }, [lit]);
  const sys = app.sys;
  const pend = pending[sys];
  const pick = async (proto: string) => {
    const sub = app.subs.find((x) => x.proto === proto);
    const res = await pickProxies({
      title: `Выбор прокси: ${protoTitle(proto)} - ${app.name} (${sys}.${proto})`, proto, nodes: st.nodes, legacy: st.legacy,
      selected: sub ? sub.items.map((x) => x.id) : [], groups: st.groups, workspaces: st.workspaces,
    });
    if (res === null) return;
    setPending(sys, null);
    if (!sub && !res.length) return;
    await act("sub_set", { sys, proto, proxies: res });
  };
  const traffic = async () => {
    const r = await act("traffic", { sys }, { quiet: true });
    if (r?.ok) await showInfo(String(r.title || `Трафик: ${app.name}`), String(r.text || ""));
  };
  const dropOn = (target: string) => {
    if (!drag || drag === target) return;
    const order = app.subs.map((x) => x.proto).filter((p) => p !== drag);
    order.splice(order.indexOf(target), 0, drag);
    void act("sub_order", { sys, order });
  };
  return (
    <div ref={box} className={cn("rounded-lg border bg-muted/30 p-2 transition-shadow", lit && "ring-2 ring-peach")} data-testid={`apps-app-${sys}`} data-lit={lit || undefined}>
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        <InlineName value={app.name} className="text-[14px] font-semibold" testid={`apps-app-name-${sys}`} onSave={(v) => void act("app_rename", { sys, name: v })} />
        <Tip text="Служебное имя - не меняется, по нему связаны прокси"><span><Badge variant="secondary" data-testid={`apps-app-sys-${sys}`}>{sys}</Badge></span></Tip>
        <span className="min-w-0 truncate text-[12px] text-muted-foreground" data-testid={`apps-app-exe-${sys}`}>{app.exe}</span>
        <div className="ml-auto flex items-center gap-0.5">
          <Tip text="Цепочка прокси для этого приложения: bridge1 -> ... -> выход. Мини-редактор под строкой">
            <Button size="xs" variant={opened ? "secondary" : "ghost"} className="text-peach" aria-pressed={opened} onClick={() => toggleChain(sys)} data-testid={`apps-app-chain-${sys}`}><Link2 />Цепочка</Button>
          </Tip>
          <Tip text="Отчёт трафика: что TUN отправил в прокси этого приложения">
            <Button size="icon-xs" variant="ghost" className="text-[var(--ok)]" onClick={() => void traffic()} data-testid={`apps-app-traffic-${sys}`} aria-label="Трафик"><Search /></Button>
          </Tip>
          <Tip text="Удалить программу">
            <Button size="icon-xs" variant="ghost" className="text-destructive" data-testid={`apps-app-del-${sys}`} aria-label="Удалить программу"
              onClick={async () => { if (await ask("Приложения", `Удалить программу «${app.name}» (${app.exe})?`, "Удалить", true)) void act("app_delete", { sys }); }}>
              <Trash2 />
            </Button>
          </Tip>
        </div>
      </div>
      {app.dup_others.length > 0 && (
        <div className="mt-1 text-[12px] text-slow" data-testid={`apps-app-dup-${sys}`}>⚠ {app.exe} есть и в другом приложении ({app.dup_others.join(", ")}) - TUN возьмёт только первое</div>
      )}
      {opened && <ChainEditor app={app} st={st} />}
      <div className="mt-1.5 space-y-1">
        {app.subs.map((sub, i) => (
          <SubRow key={sub.proto} app={app} sub={sub} first={i === 0} last={i === app.subs.length - 1} onPick={() => void pick(sub.proto)}
            dragging={drag === sub.proto} onDragStart={() => setDrag(sub.proto)} onDragEnd={() => setDrag(null)}
            onDrop={() => { dropOn(sub.proto); setDrag(null); }} canDrop={!!drag && drag !== sub.proto} />
        ))}
      </div>
      {(app.free_protos.length > 0 || app.can_chain) && (
        <div className="mt-1.5 flex flex-wrap items-center gap-2" data-testid={`apps-addsub-row-${sys}`}>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button size="xs" variant="ghost" className="text-[var(--ok)]" data-testid={`apps-addsub-${sys}`}><Plus />подгруппа<ChevronDown /></Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start">
              {app.free_protos.map((p) => (
                <DropdownMenuItem key={p.proto} onSelect={() => setPending(sys, p.proto)} data-testid={`apps-addsub-${sys}-${p.proto}`}>{p.title}</DropdownMenuItem>
              ))}
              {app.can_chain && <DropdownMenuItem onSelect={() => toggleChain(sys, true)} data-testid={`apps-addsub-${sys}-chain`}>⛓ Цепочка…</DropdownMenuItem>}
            </DropdownMenuContent>
          </DropdownMenu>
          {pend && app.free_protos.some((p) => p.proto === pend) && (
            <span className="flex items-center gap-1" data-testid={`apps-pending-${sys}`}>
              <span className="text-[12px] font-semibold text-purple">Тип: {protoTitle(pend)}</span>
              <Button size="xs" variant="secondary" className="text-primary" onClick={() => void pick(pend)} data-testid={`apps-pending-pick-${sys}`}>Выбрать…</Button>
              <Button size="icon-xs" variant="ghost" onClick={() => setPending(sys, null)} data-testid={`apps-pending-cancel-${sys}`} aria-label="Отменить"><X /></Button>
            </span>
          )}
        </div>
      )}
    </div>
  );
}

function SubRow({ app, sub, first, last, onPick, dragging, onDragStart, onDragEnd, onDrop, canDrop }: {
  app: AppRow; sub: Sub; first: boolean; last: boolean; onPick: () => void; dragging: boolean;
  onDragStart: () => void; onDragEnd: () => void; onDrop: () => void; canDrop: boolean;
}) {
  const { toggleChain } = useAppsUi();
  const [over, setOver] = useState(false);
  const sys = app.sys;
  const remove = async () => {
    if (sub.items.length && !(await ask("Приложения", `Удалить подгруппу ${sub.title} у «${app.name}»?`, "Удалить", true))) return;
    void act("sub_remove", { sys, proto: sub.proto });
  };
  return (
    <div data-testid={`apps-sub-${sub.key}`} onDragOver={(e) => { if (canDrop) { e.preventDefault(); setOver(true); } }}
      onDragLeave={() => setOver(false)} onDrop={(e) => { e.preventDefault(); setOver(false); onDrop(); }}
      className={cn("rounded-md border border-transparent bg-card/70 px-2 py-1.5", dragging && "opacity-50", over && "border-primary/60")}>
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        <Badge variant="outline" className="font-mono" data-testid={`apps-sub-key-${sub.key}`}>{sub.key}</Badge>
        <span className={cn("text-[13px] font-semibold", sub.chain ? "text-peach" : "text-purple")}>{sub.chain ? `⛓ ${sub.title}` : sub.title}</span>
        <div className="ml-auto flex items-center gap-0.5">
          <Button size="xs" variant="ghost" className="text-primary" data-testid={`apps-sub-pick-${sub.key}`}
            onClick={() => (sub.chain ? toggleChain(sys, true) : onPick())}>{sub.chain ? "Изменить…" : "Выбрать…"}</Button>
          <Tip text="Перетащите, чтобы изменить порядок подгрупп - это порядок резерва">
            <span draggable onDragStart={(e) => { e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", sub.proto); onDragStart(); }} onDragEnd={onDragEnd}
              className="inline-flex size-7 cursor-grab items-center justify-center text-muted-foreground max-sm:hidden" data-testid={`apps-sub-grip-${sub.key}`}>
              <GripVertical className="size-4" />
            </span>
          </Tip>
          <Button size="icon-xs" variant="ghost" disabled={first} onClick={() => void act("sub_move", { sys, proto: sub.proto, delta: -1 })} data-testid={`apps-sub-up-${sub.key}`} aria-label="Выше"><ArrowUp /></Button>
          <Button size="icon-xs" variant="ghost" disabled={last} onClick={() => void act("sub_move", { sys, proto: sub.proto, delta: 1 })} data-testid={`apps-sub-down-${sub.key}`} aria-label="Ниже"><ArrowDown /></Button>
          <Tip text="Удалить подгруппу">
            <Button size="icon-xs" variant="ghost" className="text-destructive" onClick={() => void remove()} data-testid={`apps-sub-rm-${sub.key}`} aria-label="Удалить подгруппу"><X /></Button>
          </Tip>
        </div>
      </div>
      <div className="mt-1 flex flex-wrap gap-1">
        {!sub.items.length && <span className="text-[12px] text-muted-foreground">прокси не выбраны</span>}
        {sub.items.map((it, n) => (
          <span key={it.id} data-testid={`apps-item-${sub.key}-${it.id}`} data-known={it.known || undefined}
            className="inline-flex max-w-full min-w-0 items-center gap-1 rounded-md bg-secondary py-0.5 pr-2 pl-1.5 text-[12px]">
            <span className="text-[10px] text-muted-foreground tabular">{n + 1}</span>
            <Globe tone={!it.known ? "dead" : (sub.chain ? it.ok : it.running) ? "ok" : "muted"} testid={`apps-item-globe-${sub.key}-${it.id}`}
              probe={sub.chain ? { kind: "chain", cid: it.id } : { kind: "proxy", sid: it.id }} />
            {sub.chain ? (
              <Tip text={`Служебный id: ${it.id}. Щелчок - мини-редактор цепочки`}>
                <button type="button" className={cn("min-w-0 truncate", !it.known && "text-muted-foreground")} onClick={() => toggleChain(sys, true)}>
                  {it.known ? it.name : `${it.id} (нет в Цепочках)`}
                </button>
              </Tip>
            ) : <span className={cn("min-w-0 truncate", !it.known && "text-muted-foreground")}>{it.name}</span>}
          </span>
        ))}
      </div>
    </div>
  );
}
