/** Dialogs of one node: IP history, On-Bridge via a chain (OnBridgeDialog), migration of the classic On-Bridge,
 * strict delete (delete_proxies_flow: preview, protected refused, the shown WorkSpace), a new group. */
import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { errText } from "../api";
import { openChain } from "../mods/api";
import { api, QK, type Detail, type ObView } from "./api";
import { ErrorLine } from "./ui";

const fmt = (t: number) => (t ? new Date(t * 1000).toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", year: "2-digit", hour: "2-digit", minute: "2-digit" }) : "");

export function IpHistoryDialog({ sid, name, onClose }: { sid: string; name: string; onClose: () => void }) {
  const q = useQuery({ queryKey: [...QK.node(sid), "iphist"], queryFn: () => api.ipHistory(sid), staleTime: 0 });
  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent className="sm:max-w-3xl" data-testid="iphist-dialog">
        <DialogHeader>
          <DialogTitle>История соединений - {name}</DialogTitle>
          <DialogDescription data-testid="iphist-head">{q.data?.head ?? "…"}{q.data ? ` · хранится ${q.data.days} дн.` : ""}</DialogDescription>
        </DialogHeader>
        {q.isError && <ErrorLine testid="iphist-error" text={errText(q.error)} />}
        {q.data && (q.data.rows.length === 0 ? (
          <div className="py-6 text-center text-sm text-muted-foreground" data-testid="iphist-empty">История пуста: проверок IP ещё не было</div>
        ) : (
          <div className="max-h-[60vh] overflow-auto">
            <table className="w-full text-xs" data-testid="iphist-table">
              <thead className="sticky top-0 bg-popover text-left text-muted-foreground">
                <tr><th className="p-1.5">С</th><th className="p-1.5">По</th><th className="p-1.5">Проверок</th><th className="p-1.5">Итог</th><th className="p-1.5">IP</th><th className="p-1.5">Страна / ошибка</th></tr>
              </thead>
              <tbody>
                {q.data.rows.map((r, i) => (
                  <tr key={i} className="border-t" data-testid={`iphist-row-${i}`} data-kind={r.kind}>
                    <td className="p-1.5 tabular">{fmt(r.from)}</td><td className="p-1.5 tabular">{fmt(r.to)}</td>
                    <td className="p-1.5 tabular">{r.n || ""}</td>
                    <td className={cn("p-1.5", r.result.includes("✓") ? "text-ok" : r.result.includes("✗") ? "text-dead" : "")}>{r.result}</td>
                    <td className="p-1.5 font-mono">{r.ip}</td><td className="p-1.5">{r.info}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}
        <DialogFooter><Button variant="secondary" onClick={onClose}>Закрыть</Button></DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function OnBridgeDialog({ sid, onClose }: { sid: string; onClose: () => void }) {
  const qc = useQueryClient();
  const [v, setV] = useState<ObView | null>(null);
  const [pref, setPref] = useState("");
  const [excl, setExcl] = useState<string[]>([]);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const take = (x: ObView) => {
    setV(x);
    setPref(x.pref);
    setExcl(x.bridges.filter((b) => !b.in_pool).map((b) => b.sid));
  };
  useEffect(() => { api.obGet(sid).then(take).catch((e) => setErr(errText(e))); }, [sid]);
  const run = async (fn: () => Promise<ObView>, ok?: string) => {
    setBusy(true); setErr("");
    try { take(await fn()); if (ok) toast.success(ok); void qc.invalidateQueries({ queryKey: QK.node(sid) }); return true; }
    catch (e) { setErr(errText(e)); return false; } finally { setBusy(false); }
  };
  const pool = v ? v.bridges.filter((b) => !excl.includes(b.sid)) : [];
  const toggleSet = (id: string, on: boolean) => {
    if (!v) return;
    const ids = v.sets.filter((s) => (s.id === id ? on : s.checked)).map((s) => s.id);
    void run(() => api.obSource(sid, "sets", ids));
  };
  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent className="sm:max-w-2xl" data-testid="ob-dialog">
        <DialogHeader>
          <DialogTitle>On-Bridge через цепочку - {v?.node.name ?? sid}</DialogTitle>
          <DialogDescription data-testid="ob-now">
            {v ? `Цепочка «${v.chain.name}». Мост сейчас: ${v.now_text || "не выбран"}` : "Загрузка…"}
          </DialogDescription>
        </DialogHeader>
        {v && (
          <div className="grid gap-3 text-sm">
            <div className="flex flex-wrap items-center gap-3">
              <span className="text-muted-foreground">Мосты из:</span>
              <label className="flex items-center gap-1.5"><input type="radio" name="ob-src" data-testid="ob-source-group" checked={v.source === "group"} disabled={busy}
                onChange={() => void run(() => api.obSource(sid, "group", []))} />🌉 группы Bridge</label>
              <label className="flex items-center gap-1.5"><input type="radio" name="ob-src" data-testid="ob-source-sets" checked={v.source === "sets"} disabled={busy || !v.sets.length}
                onChange={() => void run(() => api.obSource(sid, "sets", v.sets[0] ? [v.sets[0].id] : []))} />⭐ наборов избранного</label>
            </div>
            {v.source === "sets" && (
              <div className="flex flex-wrap gap-3 pl-4">
                {v.sets.map((s) => (
                  <label key={s.id} className="flex items-center gap-1.5" title={s.why}>
                    <input type="checkbox" data-testid={`ob-set-${s.id}`} checked={s.checked} disabled={busy} onChange={(e) => toggleSet(s.id, e.target.checked)} />
                    {s.name} <span className="text-muted-foreground">({s.n})</span>
                  </label>
                ))}
              </div>
            )}
            <table className="w-full text-xs" data-testid="ob-bridges">
              <thead className="text-left text-muted-foreground"><tr><th className="p-1">В пуле</th><th className="p-1">Первым</th><th className="p-1">Мост</th><th className="p-1">IP</th></tr></thead>
              <tbody>
                <tr className="border-t"><td /><td className="p-1"><input type="radio" name="ob-pref" data-testid="ob-pref-auto" checked={!pref} onChange={() => setPref("")} /></td>
                  <td className="p-1" colSpan={2}>Авто (живой с наименьшим пингом)</td></tr>
                {v.bridges.map((b) => {
                  const inPool = !excl.includes(b.sid);
                  return (
                    <tr key={b.sid} className="border-t" data-testid={`ob-row-${b.sid}`} data-now={b.now || undefined}>
                      <td className="p-1"><input type="checkbox" data-testid={`ob-pool-${b.sid}`} checked={inPool}
                        onChange={(e) => { setExcl((o) => (e.target.checked ? o.filter((x) => x !== b.sid) : [...o, b.sid])); if (!e.target.checked && pref === b.sid) setPref(""); }} /></td>
                      <td className="p-1"><input type="radio" name="ob-pref" data-testid={`ob-pref-${b.sid}`} checked={pref === b.sid} disabled={!inPool} onChange={() => setPref(b.sid)} /></td>
                      <td className="p-1"><span className={cn("mr-1", b.state === "up" ? "text-ok" : "text-muted-foreground")}>●</span>{b.name} :{b.port}{b.now && <span className="ml-1 text-primary">(сейчас)</span>}</td>
                      <td className="p-1 font-mono">{b.ip}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {v.bridges.length === 0 && <div className="text-xs text-muted-foreground">Мостов нет: отметьте узлы флагом 🌉 Bridge или выберите набор избранного.</div>}
            {v.bridges.length > 0 && pool.length === 0 && <div className="text-xs text-destructive" data-testid="ob-all-off">Все мосты сняты: отметьте хотя бы один мост</div>}
          </div>
        )}
        <ErrorLine testid="ob-error" text={err} />
        <DialogFooter className="sm:justify-between">
          <div className="flex gap-2">
            <Button variant="ghost" size="sm" data-testid="ob-advanced" disabled={!v} onClick={() => { onClose(); openChain(v?.chain.id); }}>Расширенно…</Button>
            <Button variant="ghost" size="sm" data-testid="ob-drop" disabled={!v || busy || !v.now || pool.length <= 1}
              onClick={() => void run(() => api.obDrop(sid), "Текущий мост исключён из пула")}>Удалить текущий мост</Button>
          </div>
          <div className="flex gap-2">
            <Button variant="secondary" onClick={onClose}>Отмена</Button>
            <Button data-testid="ob-save" disabled={!v || busy || (v.bridges.length > 0 && pool.length === 0)}
              onClick={async () => { if (await run(() => api.obPool(sid, pref, excl), "Пул мостов сохранён")) onClose(); }}>Сохранить</Button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function MigrateDialog({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: [...QK.all, "migrate"], queryFn: api.migratePlan, staleTime: 0 });
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  const [err, setErr] = useState("");
  const plan = q.data?.plan ?? [];
  const n = plan.filter((p) => p.action === "chain").length;
  const go = async () => {
    setBusy(true); setErr("");
    try {
      const r = await api.migrate();
      setDone(`Перенесено: ${r.done.length}, пропущено: ${r.skip.length}. Бэкап: ${r.backup}`);
      void qc.invalidateQueries({ queryKey: QK.all });
    } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  };
  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent className="sm:max-w-2xl" data-testid="ob-migrate-dialog">
        <DialogHeader>
          <DialogTitle>Перенос On-Bridge на цепочки</DialogTitle>
          <DialogDescription>Каждый узел с классическим On-Bridge получит служебную цепочку. Перед переносом делается бэкап instances.json и settings.json.</DialogDescription>
        </DialogHeader>
        {q.isLoading && <div className="text-sm text-muted-foreground">Загрузка плана…</div>}
        {q.isError && <ErrorLine testid="ob-migrate-error" text={errText(q.error)} />}
        {q.data && (plan.length === 0 ? <div className="text-sm text-muted-foreground" data-testid="ob-migrate-empty">Нечего переносить</div> : (
          <ul className="grid gap-1 text-sm">
            {plan.map((p) => (
              <li key={p.sid} data-testid={`ob-migrate-row-${p.sid}`} data-action={p.action} className="flex gap-2">
                <span>{p.action === "chain" ? "⛓" : "⏭"}</span><span className="font-medium">{p.name}</span>
                <span className="text-muted-foreground">:{p.port} {p.proto}</span>
                {p.why && <span className="text-muted-foreground">- {p.why}</span>}
              </li>
            ))}
          </ul>
        ))}
        {done && <div className="rounded-md bg-ok/10 px-2 py-1.5 text-xs text-ok" data-testid="ob-migrate-result">{done}</div>}
        <ErrorLine testid="ob-migrate-err" text={err} />
        <DialogFooter>
          <Button variant="secondary" onClick={onClose}>{done ? "Закрыть" : "Отмена"}</Button>
          {!done && <Button data-testid="ob-migrate-go" disabled={busy || n === 0} onClick={() => void go()}>{busy && <Loader2 className="animate-spin" />}Перенести ({n})</Button>}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Strict delete (delete_proxies_flow / NODE_DELETE): preview, protected / reserved refused, the last proxy stays;
 * with a shown WorkSpace - "Убрать из WorkSpace" or "Удалить полностью". */
export function DeleteDialog({ sids, onClose, onDeleted }: { sids: string[]; onClose: () => void; onDeleted: (deleted: string[]) => void }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: [...QK.all, "delete_check", ...sids], queryFn: () => api.deleteCheck(sids), staleTime: 0 });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const d = q.data;
  const lockedIds = new Set(d?.locked.map((l) => l.sid));
  const free = d ? d.names.filter((x) => !lockedIds.has(x.sid)) : [];
  const blocked = !d || d.last || free.length === 0;
  const del = async () => {
    setBusy(true); setErr("");
    try {
      const r = await api.del(free.map((x) => x.sid));
      if (r.refused.length) toast.error(`Не удалены: ${r.refused.map((x) => `${x.sid} (${x.reason})`).join(", ")}`);
      if (r.deleted.length) toast.success(`Удалено: ${r.deleted.length}`);
      void qc.invalidateQueries({ queryKey: QK.list });
      onDeleted(r.deleted);
      onClose();
    } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  };
  const wsRemove = async () => {
    setBusy(true); setErr("");
    try {
      const r = await api.wsRemove(free.map((x) => x.sid));
      toast.success(`Убрано из WorkSpace «${r.workspace.name}»: ${r.removed}`);
      void qc.invalidateQueries({ queryKey: QK.all });
      onClose();
    } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  };
  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent data-testid="del-dialog">
        <DialogHeader>
          <DialogTitle>Удалить прокси?</DialogTitle>
          <DialogDescription>{d?.workspace ? `Показан WorkSpace «${d.workspace.name}»: прокси можно только убрать из него (останутся в программе) или удалить полностью.` : "Узел удаляется из программы вместе с его настройками."}</DialogDescription>
        </DialogHeader>
        {q.isLoading && <div className="text-sm text-muted-foreground">Проверка…</div>}
        {q.isError && <ErrorLine testid="del-error" text={errText(q.error)} />}
        {d && (
          <div className="grid gap-2 text-sm" data-testid="del-preview">
            {free.map((x) => <div key={x.sid} data-testid={`del-item-${x.sid}`}>🗑 {x.name} <span className="text-muted-foreground">:{x.port}</span></div>)}
            {d.locked.map((l) => (
              <div key={l.sid} className="text-destructive" data-testid={`del-locked-${l.sid}`}>🔒 {l.name}: нельзя удалить - {l.reason}</div>
            ))}
            {d.last && <div className="text-destructive" data-testid="del-last">Нельзя удалить последний прокси</div>}
          </div>
        )}
        <ErrorLine testid="del-err" text={err} />
        <DialogFooter>
          <Button variant="secondary" data-testid="del-cancel" onClick={onClose}>Отмена</Button>
          {d?.workspace && <Button variant="secondary" data-testid="del-ws-remove" disabled={busy || free.length === 0} onClick={() => void wsRemove()}>Убрать из WorkSpace</Button>}
          <Button variant="destructive" data-testid={d?.workspace ? "del-full" : "del-confirm"} disabled={busy || blocked} onClick={() => void del()}>
            {busy && <Loader2 className="animate-spin" />}{d?.workspace ? "Удалить полностью" : "Удалить"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function NewGroupDialog({ sid, onClose, onDone }: { sid: string; onClose: () => void; onDone: (n?: Detail) => void }) {
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [err, setErr] = useState("");
  const ok = async () => {
    if (!name.trim()) { setErr("Имя группы не может быть пустым"); return; }
    try {
      const r = await api.groupCreate(name.trim(), sid);
      void qc.invalidateQueries({ queryKey: QK.groups });
      toast.success(`Группа «${r.group.name}» создана`);
      onDone(r.node);
      onClose();
    } catch (e) { setErr(errText(e)); }
  };
  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent data-testid="group-new-dialog">
        <DialogHeader><DialogTitle>Новая группа</DialogTitle><DialogDescription>Узел будет добавлен в неё.</DialogDescription></DialogHeader>
        <Input autoFocus data-testid="group-new-name" value={name} onChange={(e) => setName(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") void ok(); }} placeholder="Имя группы" />
        <ErrorLine testid="group-new-error" text={err} />
        <DialogFooter>
          <Button variant="secondary" onClick={onClose}>Отмена</Button>
          <Button data-testid="group-new-ok" onClick={() => void ok()}>Создать</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
