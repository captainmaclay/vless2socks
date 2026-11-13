import { useEffect, useMemo, useState } from "react";
import { Pencil, Plus, Search, Star, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { api, useAct } from "@/hooks";
import { useUi } from "@/store";
import { HOP_TYPES, protoTitle, T } from "@/texts";
import type { AppState, SetInfo } from "@/types";
import { CountryChip } from "./bits";

const typesOf = (s: SetInfo) => (s.types?.length ? s.types : [s.type]);
const typesTitle = (s: SetInfo) => typesOf(s).map(protoTitle).join(" + ");
export const isBuiltin = (s: SetInfo) => !!s.builtin || s.id.startsWith("all:");

/** How many hops use a set: backend `users`, else counted from the chains. */
function usersOf(state: AppState, s: SetInfo) {
  if (typeof s.users === "number") return s.users;
  return state.chains.reduce((n, c) => n + c.hops.filter((h) => h.ref === s.id || (h.sets ?? []).includes(s.id)).length, 0);
}

/** "★ Избранное": the sets manager (chains_picker FavoritesManager). */
export function SetsDialog({ state }: { state: AppState }) {
  const { setsOpen, openSets, editSet, ask } = useUi();
  const act = useAct();
  const own = state.sets.filter((s) => !isBuiltin(s));
  const builtin = state.sets.filter(isBuiltin);
  const remove = (s: SetInfo) => {
    const n = usersOf(state, s);
    ask({
      title: T.set_delete_ask(s.name),
      text: n ? T.set_delete_users(n) : undefined,
      action: T.delete,
      testid: "dlg-confirm-set-delete",
      onOk: () => act(() => api.deleteSet(s.id), T.set_deleted(s.name)),
    });
  };
  const row = (s: SetInfo) => (
    <li key={s.id} data-testid="set-row" data-set={s.id} className="flex items-center gap-3 rounded-lg border bg-card px-3 py-2">
      <Star className={cn("size-4 shrink-0", isBuiltin(s) ? "text-muted-foreground" : "text-slow")} />
      <div className="min-w-0 flex-1">
        <div className="truncate text-sm font-medium">{s.name}</div>
        <div className="text-xs text-muted-foreground">
          {T.sets_row(typesTitle(s), s.size, usersOf(state, s))}
          {isBuiltin(s) && ` · ${T.sets_pick_builtin}`}
        </div>
      </div>
      {!isBuiltin(s) && (
        <div className="flex shrink-0 gap-1">
          <Button size="xs" variant="ghost" data-testid="btn-set-edit" onClick={() => editSet({ id: s.id })}><Pencil />Изменить</Button>
          <Button size="icon-xs" variant="ghost" data-testid="btn-set-delete" title={T.sets_delete} onClick={() => remove(s)}><Trash2 className="text-destructive" /></Button>
        </div>
      )}
    </li>
  );
  return (
    <Dialog open={setsOpen} onOpenChange={openSets}>
      <DialogContent data-testid="dlg-sets" className="sm:max-w-[560px]">
        <DialogHeader>
          <DialogTitle>{T.sets_title}</DialogTitle>
          <DialogDescription>{T.sets_hint}</DialogDescription>
        </DialogHeader>
        <ul className="flex max-h-[min(440px,60vh)] flex-col gap-1 overflow-y-auto">
          {own.length === 0 && <li className="p-3 text-sm text-muted-foreground">{T.sets_empty}</li>}
          {own.map(row)}
          {builtin.length > 0 && <li className="px-1 pt-2 text-[11px] tracking-wide text-muted-foreground uppercase">встроенные</li>}
          {builtin.map(row)}
        </ul>
        <DialogFooter className="sm:justify-between">
          <Button data-testid="btn-set-new" onClick={() => editSet({})}><Plus />{T.sets_new.replace("＋ ", "")}</Button>
          <Button variant="secondary" onClick={() => openSets(false)}>{T.sets_close}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** New / edit a set: name, types, the proxies (chains_picker SetEditor). */
export function SetEditor({ state }: { state: AppState }) {
  const { setEdit, editSet } = useUi();
  const act = useAct();
  const editing = setEdit?.id ? state.sets.find((s) => s.id === setEdit.id) : undefined;
  const [name, setName] = useState("");
  const [types, setTypes] = useState<string[]>([]);
  const [chosen, setChosen] = useState<string[]>([]);
  const [q, setQ] = useState("");
  useEffect(() => {
    if (!setEdit) return;
    setName(editing?.name ?? "");
    setTypes(editing ? typesOf(editing).filter((t) => HOP_TYPES.includes(t)) : setEdit.type ? [setEdit.type] : ["vless"]);
    setChosen(editing?.proxies ?? []);
    setQ("");
  }, [setEdit]); // eslint-disable-line react-hooks/exhaustive-deps

  const visible = useMemo(() => {
    const s = q.trim().toLowerCase();
    return state.nodes.filter((n) => (!types.length || types.includes(n.proto)) && (!s || `${n.name} ${n.host} ${n.country ?? ""}`.toLowerCase().includes(s)));
  }, [state.nodes, types, q]);
  const tt = types.map(protoTitle).join(" + ") || "?";
  const title = editing ? T.set_title_edit(editing.name, tt) : T.set_title_new(tt);
  const toggle = (id: string) => setChosen((c) => (c.includes(id) ? c.filter((x) => x !== id) : [...c, id]));
  const save = () => {
    const v = name.trim();
    if (!v) return;
    editSet(null);
    const proxies = chosen.filter((id) => state.nodes.some((n) => n.id === id && (!types.length || types.includes(n.proto))));
    void act(
      () => (editing ? api.updateSet(editing.id, { name: v, proxies, types }) : api.createSet(v, types, proxies)),
      T.set_saved(v, proxies.length),
    );
  };
  return (
    <Dialog open={!!setEdit} onOpenChange={(o) => !o && editSet(null)}>
      <DialogContent data-testid="dlg-set-edit" className="gap-3 sm:max-w-[560px]">
        <DialogHeader>
          <DialogTitle className="leading-snug">{title}</DialogTitle>
        </DialogHeader>
        <label className="flex flex-col gap-1 text-[13px]">
          <span className="text-muted-foreground">{T.set_name}</span>
          <Input data-testid="set-name" value={name} maxLength={40} autoFocus onChange={(e) => setName(e.target.value)} />
        </label>
        <div className="flex flex-wrap gap-1">
          {HOP_TYPES.map((t) => (
            <button
              key={t}
              data-testid={`set-type-${t}`}
              onClick={() => setTypes((x) => (x.includes(t) ? x.filter((y) => y !== t) : [...x, t]))}
              className={cn(
                "cursor-pointer rounded-full border px-2.5 py-0.5 text-xs transition-colors",
                types.includes(t) ? "border-primary bg-primary/15 text-primary" : "text-muted-foreground hover:text-foreground",
              )}
            >
              {protoTitle(t)}
            </button>
          ))}
        </div>
        <div className="flex items-center gap-2">
          <div className="relative flex-1">
            <Search className="absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
            <Input className="pl-8" placeholder={T.pick_search} value={q} onChange={(e) => setQ(e.target.value)} />
          </div>
          <Button size="xs" variant="ghost" onClick={() => setChosen((c) => [...new Set([...c, ...visible.map((n) => n.id)])])}>{T.set_all}</Button>
          <Button size="xs" variant="ghost" onClick={() => setChosen((c) => c.filter((id) => !visible.some((n) => n.id === id)))}>{T.set_none}</Button>
        </div>
        <ul className="flex max-h-[min(300px,40vh)] flex-col overflow-y-auto rounded-lg border">
          {visible.length === 0 && <li className="p-3 text-sm text-muted-foreground">{T.pick_none}</li>}
          {visible.map((n) => (
            <li key={n.id}>
              <label className="flex cursor-pointer items-center gap-2 border-b px-3 py-1.5 text-[13px] last:border-0 hover:bg-accent/50">
                <input type="checkbox" className="size-3.5 accent-[var(--primary)]" checked={chosen.includes(n.id)} onChange={() => toggle(n.id)} />
                <CountryChip cc={n.country} />
                <span className="min-w-0 flex-1 truncate">{n.name}</span>
                <span className="text-[11px] text-purple">{protoTitle(n.proto)}</span>
              </label>
            </li>
          ))}
        </ul>
        <DialogFooter className="items-center sm:justify-between">
          <span className="text-xs text-muted-foreground">{T.set_chosen(chosen.length)}</span>
          <div className="flex gap-2">
            <Button variant="secondary" onClick={() => editSet(null)}>{T.cancel}</Button>
            <Button data-testid="btn-set-save" disabled={!name.trim()} onClick={save}>{T.save}</Button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Multi-choice of sets: a hop's sets, the bridge sets of a service chain, the failover sets (⚙). */
export function SetsPicker({ state }: { state: AppState }) {
  const { setsPick, pickSets, editSet } = useUi();
  const [chosen, setChosen] = useState<string[]>([]);
  useEffect(() => { if (setsPick) setChosen(setsPick.initial); }, [setsPick]);
  const sets = state.sets;
  const total = useMemo(() => {
    const ids = new Set<string>();
    for (const s of sets) if (chosen.includes(s.id)) (s.proxies ?? []).forEach((p) => ids.add(p));
    const builtinN = sets.filter((s) => chosen.includes(s.id) && !s.proxies).reduce((n, s) => n + s.size, 0);
    return ids.size + builtinN;
  }, [sets, chosen]);
  const ok = () => {
    const f = setsPick?.onOk;
    pickSets(null);
    f?.(chosen);
  };
  return (
    <Dialog open={!!setsPick} onOpenChange={(o) => !o && pickSets(null)}>
      <DialogContent data-testid="dlg-sets-pick" className="gap-3 sm:max-w-[520px]">
        <DialogHeader>
          <DialogTitle className="leading-snug">{setsPick?.title}</DialogTitle>
          {setsPick?.hint && <DialogDescription>{setsPick.hint}</DialogDescription>}
        </DialogHeader>
        <ul className="flex max-h-[min(380px,55vh)] flex-col overflow-y-auto rounded-lg border">
          {sets.length === 0 && <li className="p-3 text-sm text-muted-foreground">{T.sets_pick_empty}</li>}
          {sets.map((s) => {
            const off = setsPick?.allowed && !setsPick.allowed.includes(s.id);
            return (
              <li key={s.id}>
                <label className={cn("flex items-center gap-2 border-b px-3 py-2 text-[13px] last:border-0", off ? "cursor-not-allowed opacity-45" : "cursor-pointer hover:bg-accent/50")}>
                  <input
                    type="checkbox"
                    data-testid="sets-pick-item"
                    disabled={!!off}
                    className="size-3.5 accent-[var(--primary)]"
                    checked={chosen.includes(s.id)}
                    onChange={() => setChosen((c) => (c.includes(s.id) ? c.filter((x) => x !== s.id) : [...c, s.id]))}
                  />
                  <Star className={cn("size-3.5", isBuiltin(s) ? "text-muted-foreground" : "text-slow")} />
                  <div className="min-w-0 flex-1">
                    <div className="truncate">{s.name}</div>
                    {off && setsPick?.why && <div className="text-[11px] text-muted-foreground">{setsPick.why}</div>}
                  </div>
                  {isBuiltin(s) && <span className="text-[11px] text-muted-foreground">{T.sets_pick_builtin}</span>}
                  <span className="text-[11px] text-muted-foreground">{T.sets_pick_count(s.size)}</span>
                  <span className="w-[86px] truncate text-right text-[11px] text-purple">{typesTitle(s)}</span>
                </label>
              </li>
            );
          })}
        </ul>
        <DialogFooter className="items-center sm:justify-between">
          <div className="flex items-center gap-2">
            <Button size="xs" variant="ghost" onClick={() => editSet({})}><Plus />{T.sets_new.replace("＋ ", "")}</Button>
            <span className="text-xs text-muted-foreground">{T.sets_pick_chosen(chosen.length, total)}</span>
          </div>
          <div className="flex gap-2">
            <Button variant="secondary" onClick={() => pickSets(null)}>{T.cancel}</Button>
            <Button data-testid="btn-sets-pick-ok" disabled={chosen.length < (setsPick?.min ?? 0)} onClick={ok}>{setsPick?.ok ?? "Выбрать"}</Button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
