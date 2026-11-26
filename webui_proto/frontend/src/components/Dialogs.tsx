import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, Loader2, ShieldCheck, Star } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Command, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList } from "@/components/ui/command";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { api, useAct } from "@/hooks";
import { useUi } from "@/store";
import { HOP_TYPES, protoTitle, roleOf, T } from "@/texts";
import { type AppState, type Chain, type HopRef } from "@/types";
import { CountryChip, STATE_TEXT } from "./bits";
import { isRsvSid, rcText, reserveOf, sidSlot } from "./ReserveChain";
import { isBuiltin } from "./Sets";

/** "Add hop / pick node": chains_picker - KindChooser (one proxy / favorites sets), search, type filter. */
export function NodePicker({ state }: { state: AppState }) {
  const { picker, openPicker, select } = useUi();
  const act = useAct();
  const [type, setType] = useState<string>("");
  const [kind, setKind] = useState<"proxy" | "sets">("proxy");
  const [chosenSets, setChosenSets] = useState<string[]>([]);
  useEffect(() => { if (picker) { setType(""); setKind("proxy"); setChosenSets([]); } }, [picker]);
  // a scoped id "cid#uid" (the reserve list of hop 1 of failover unit `uid`) names the chain before "#"
  const chain = picker && picker.mode !== "new" ? state.chains.find((c) => c.id === picker.cid.split("#")[0]) : undefined;
  const parUnit = picker?.mode === "parallel" && picker.cid.includes("#") ? chain?.units?.find((u) => u.id === picker.cid.split("#")[1]) : undefined;
  const parUnitName = parUnit ? (parUnit.main ? T.unit_main : T.unit_sub((chain?.units ?? []).filter((u) => !u.main).indexOf(parUnit) + 1)) : "";
  const unit = picker?.mode === "unit" ? chain?.units?.find((u) => u.id === picker.uid) : undefined;

  const title = useMemo(() => {
    if (!picker) return "";
    if (picker.mode === "new") return T.pick_title_new;
    if (picker.mode === "unit") return `${T.pick_title_replace("bridge1")} · ${T.unit_hop_note(picker.n)}`;
    const n = chain?.hops.length ?? 0;
    if (picker.mode === "replace") return T.pick_title_replace(roleOf(picker.index, n));
    if (picker.mode === "parallel") return parUnit ? T.rsv_pick_title_unit(parUnitName) : T.rsv_pick_title(roleOf(picker.index, n));
    const role = picker.index === 0 ? "bridge1" : picker.index >= n ? T.exit_role : `bridge${picker.index + 1}`;
    return T.pick_title_insert(role);
  }, [picker, chain, parUnit, parUnitName]);

  const place = picker ? (picker.mode === "new" || picker.mode === "unit" ? 0 : picker.index) : 0;
  const cmode = picker?.mode === "parallel" ? "parallel" : picker?.mode === "replace" || picker?.mode === "unit" ? "replace" : "insert";
  const cand = useQuery({
    queryKey: ["cand", picker],
    enabled: !!picker,
    queryFn: () => api.candidates(picker && picker.mode === "unit" ? `${picker.cid}#${picker.uid}` : picker && picker.mode !== "new" ? picker.cid : "new", place, cmode),
    staleTime: 0,
    retry: false,
  });
  const problems = useMemo(() => new Map((cand.data ?? []).map((n) => [n.id ?? n.sid ?? "", n.problem])), [cand.data]);
  // "＋ резерв": "‖ Резервный узел" and "‖ Резервный узел 2" (the reserve service chains) first - candidates?mode=parallel
  // gives them as {sid: "@reserve"} / {sid: "@reserve2"}; one of each slot per level (the one taken - with its problem)
  const rsvCands = picker?.mode === "parallel"
    ? (cand.data ?? []).filter((n) => isRsvSid(n.sid ?? n.id)).map((n) => ({ n, slot: (n.slot === 2 ? 2 : n.slot === 1 ? 1 : sidSlot(n.sid ?? n.id) || 1) as 1 | 2 }))
      .sort((a, b) => a.slot - b.slot)
    : [];

  const current = picker?.mode === "parallel" && parUnit ? parUnit.ref ?? undefined
    : picker?.mode === "replace" || picker?.mode === "parallel" ? chain?.hops[picker.index]?.ref : unit?.ref ?? undefined;
  const nodes = state.nodes.filter((n) => !type || n.proto === type);
  const sets = state.sets.filter((s) => !type || s.type === type || (s.types ?? []).includes(type));
  const setsAllowed = picker?.mode !== "unit";

  const run = (r: HopRef, setIds: string[]) => {
    if (!picker) return;
    openPicker(null);
    const bind = (c: unknown) => {
      const ch = c as Chain;
      if (!setIds.length || !ch?.id || !picker) return c;
      const idx = picker.mode === "new" || picker.mode === "unit" ? 0 : picker.index;
      return api.bindSets(ch.id, idx, setIds);
    };
    const setNames = state.sets.filter((s) => setIds.includes(s.id)).map((s) => s.name).join(", ");
    const what = setIds.length ? T.sets_bound(place + 1, setNames, setIds.length) : undefined;
    if (picker.mode === "new") {
      void act(() => api.createChain(undefined, [r]).then(bind), (res) => {
        const c = res as Chain;
        if (c?.id) select(c.id);
        return T.created(c?.name ?? "");
      });
    } else if (picker.mode === "unit") {
      void act(() => api.unitHop(picker.cid, picker.uid, r.ref), T.unit_hop_saved(picker.n));
    } else if (picker.mode === "parallel") {
      useUi.getState().setRsvPick(null);              // the add mode of the header ends with the first reserve node
      const msg = setIds.length
        ? (parUnit ? T.rsv_unit_sets_added(parUnitName, setNames) : T.rsv_sets_added(roleOf(picker.index, chain?.hops.length ?? 0), setNames))
        : (parUnit ? T.rsv_unit_added(parUnitName) : T.rsv_added(roleOf(picker.index, chain?.hops.length ?? 0)));
      void act(() => api.addParallel(picker.cid, picker.index, r.ref || undefined, setIds.length ? setIds : undefined), msg);
    } else if (picker.mode === "insert") {
      void act(() => api.insertHop(picker.cid, picker.index, r).then(bind), what ?? "Звено добавлено");
    } else {
      void act(() => api.replaceHop(picker.cid, picker.index, r).then(bind), what ?? "Звено заменено");
    }
  };
  const chooseProxy = (id: string) => run({ kind: "proxy", ref: id }, []);
  const chooseSets = () => {
    // the real backend puts a proxy into the hop, then binds the sets (POST .../hops/{i}/sets)
    // for parallel reserves, POST .../hops/{i}/parallel accepts {sid?, sets} directly
    const ids = chosenSets;
    // a set keeps the ids of proxies deleted from vless2socks: only the proxies that still exist may take the hop
    // (live bug 16.11.2026: the first proxy of the set was a deleted one - "нет такого прокси")
    const known = new Set(state.nodes.map((n) => n.id));
    const proxies = state.sets.filter((s) => ids.includes(s.id))
      .flatMap((s) => s.proxies ?? state.nodes.filter((n) => n.proto === s.type).map((n) => n.id))
      .filter((p) => known.has(p));
    const valid = proxies.filter((p) => !problems.get(p));
    const runningMap = new Map(state.nodes.map((n) => [n.id, !!n.running]));
    const first = (picker?.mode === "parallel" && place === 0
      ? valid.find((p) => runningMap.get(p))
      : undefined) ?? valid[0] ?? proxies[0];
    if (!first) { toast.error(T.sets_pick_no_proxy); return; }
    run({ kind: "proxy", ref: picker?.mode === "parallel" && !valid.length ? "" : first }, ids);
  };

  return (
    <Dialog open={!!picker} onOpenChange={(o) => !o && openPicker(null)}>
      <DialogContent data-testid="dlg-picker" className="gap-3 p-0 sm:max-w-[600px]">
        <DialogHeader className="px-5 pt-5">
          <DialogTitle className="leading-snug">{title}</DialogTitle>
          <DialogDescription>{picker?.mode === "parallel" ? (kind === "sets" ? T.rsv_pick_sets_sub : T.rsv_pick_sub) : kind === "proxy" ? T.kind_proxy_sub : T.kind_sets_sub}</DialogDescription>
        </DialogHeader>
        {setsAllowed && (
          <div className="mx-5 grid grid-cols-2 gap-1 rounded-lg bg-secondary p-1 text-[13px]">
            {(["proxy", "sets"] as const).map((k) => (
              <button
                key={k}
                data-testid={`picker-kind-${k}`}
                onClick={() => setKind(k)}
                className={cn("cursor-pointer rounded-md px-2 py-1.5 font-medium transition-colors", kind === k ? "bg-card shadow-sm" : "text-muted-foreground hover:text-foreground")}
              >
                {k === "proxy" ? T.kind_proxy : T.kind_sets_title}
              </button>
            ))}
          </div>
        )}
        <div className="flex flex-wrap gap-1 px-5">
          {["", ...HOP_TYPES].map((t) => (
            <button
              key={t || "all"}
              onClick={() => setType(t)}
              className={cn(
                "cursor-pointer rounded-full border px-2.5 py-0.5 text-xs transition-colors",
                type === t ? "border-primary bg-primary/15 text-primary" : "text-muted-foreground hover:text-foreground",
              )}
            >
              {t ? protoTitle(t) : T.all_types}
            </button>
          ))}
        </div>
        {kind === "proxy" ? (
          <Command className="border-t" loop>
            <CommandInput placeholder={T.pick_search} autoFocus />
            <CommandList className="max-h-[min(360px,45vh)]">
              <CommandEmpty>{T.pick_none}</CommandEmpty>
              {rsvCands.length > 0 && (
                <CommandGroup heading={T.rc_pick_group} data-testid="picker-rsv-group">
                  {rsvCands.map(({ n: rc, slot }) => {
                    const sid = rc.sid ?? rc.id;
                    const rch = reserveOf(state, slot).chain;
                    const tx = rcText(slot);
                    return (
                      <CommandItem
                        key={sid}
                        data-testid="picker-node"
                        data-reserve-chain={slot}
                        data-why={rc.problem ?? undefined}
                        value={`${tx.name} ${rc.name ?? ""} ${sid}`}
                        disabled={!!rc.problem}
                        onSelect={() => !rc.problem && chooseProxy(sid)}
                        className={cn(rc.problem && "opacity-45")}
                      >
                        <ShieldCheck className="text-primary" />
                        <div className="min-w-0 flex-1">
                          <div className="truncate font-medium">{tx.card}</div>
                          <div className="truncate text-[11px] text-muted-foreground">
                            {rc.problem ?? `${rch?.name ?? rc.name ?? tx.name} · ${tx.pickSub}${rch?.local_socks ? ` :${rch.local_socks}` : ""}`}
                          </div>
                        </div>
                        {rch && <span className="w-[74px] text-right text-[11px] text-muted-foreground">{STATE_TEXT[rch.state ?? "unknown"]}</span>}
                      </CommandItem>
                    );
                  })}
                </CommandGroup>
              )}
              {nodes.length > 0 && (
                <CommandGroup heading={T.pick_proxies}>
                  {nodes.map((n) => {
                    const why = problems.get(n.id);
                    return (
                      <CommandItem
                        key={n.id}
                        data-testid="picker-node"
                        value={`${n.name} ${n.host} ${n.proto} ${n.country ?? ""}`}
                        disabled={!!why}
                        onSelect={() => !why && chooseProxy(n.id)}
                        className={cn(why && "opacity-45")}
                      >
                        <CountryChip cc={n.country} />
                        <div className="min-w-0 flex-1">
                          <div className="truncate">{n.name}</div>
                          {why && <div className="truncate text-[11px] text-muted-foreground">{why}</div>}
                        </div>
                        {current === n.id && <span className="text-[11px] text-primary">сейчас</span>}
                        <span className="hidden font-mono text-[11px] text-muted-foreground sm:inline">{n.host}</span>
                        <span className="w-[74px] text-right text-[11px] text-purple">{protoTitle(n.proto)}</span>
                      </CommandItem>
                    );
                  })}
                </CommandGroup>
              )}
            </CommandList>
          </Command>
        ) : (
          <div className="border-t">
            <p className="px-5 pt-2.5 text-xs text-muted-foreground">{T.sets_pick_hint}</p>
            <ul className="max-h-[min(340px,45vh)] overflow-y-auto px-3 py-2">
              {sets.length === 0 && <li className="p-3 text-sm text-muted-foreground">{T.sets_pick_empty}</li>}
              {sets.map((s) => (
                <li key={s.id}>
                  <label className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-[13px] hover:bg-accent/50">
                    <input
                      type="checkbox"
                      data-testid="picker-set"
                      className="size-3.5 accent-[var(--primary)]"
                      checked={chosenSets.includes(s.id)}
                      onChange={() => setChosenSets((c) => (c.includes(s.id) ? c.filter((x) => x !== s.id) : [...c, s.id]))}
                    />
                    <Star className={cn("size-3.5", isBuiltin(s) ? "text-muted-foreground" : "text-slow")} />
                    <span className="min-w-0 flex-1 truncate">{s.name}</span>
                    {isBuiltin(s) && <span className="text-[11px] text-muted-foreground">{T.sets_pick_builtin}</span>}
                    <span className="text-[11px] text-muted-foreground">{T.sets_pick_count(s.size)}</span>
                    <span className="w-[74px] text-right text-[11px] text-purple">{protoTitle(s.type)}</span>
                  </label>
                </li>
              ))}
            </ul>
          </div>
        )}
        <div className="flex items-center justify-between gap-2 border-t px-5 py-2.5 text-[11px] text-muted-foreground">
          {kind === "proxy" ? (
            <>
              <span className="hidden sm:inline">↑↓ - выбор · Enter - поставить · Esc - {T.pick_cancel.toLowerCase()}</span>
              <span>{cand.isFetching && <Loader2 className="mr-1 inline size-3 animate-spin" />}{nodes.length} прокси</span>
            </>
          ) : (
            <>
              <span>{T.sets_pick_chosen(chosenSets.length, state.sets.filter((s) => chosenSets.includes(s.id)).reduce((n, s) => n + s.size, 0))}</span>
              <Button size="sm" data-testid="btn-picker-sets-ok" disabled={!chosenSets.length} onClick={chooseSets}>Поставить</Button>
            </>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}

export function RenameDialog({ chains }: { chains: Chain[] }) {
  const { renameId, openRename } = useUi();
  const chain = chains.find((c) => c.id === renameId);
  const [name, setName] = useState("");
  const act = useAct();
  useEffect(() => { if (chain) setName(chain.name); }, [chain?.id]); // eslint-disable-line react-hooks/exhaustive-deps
  const save = () => {
    if (!chain) return;
    const v = name.trim();
    openRename(null);
    if (v && v !== chain.name) void act(() => api.renameChain(chain.id, v), `Цепочка переименована: ${v}`);
  };
  return (
    <Dialog open={!!chain} onOpenChange={(o) => !o && openRename(null)}>
      <DialogContent data-testid="dlg-rename" className="sm:max-w-[420px]">
        <DialogHeader>
          <DialogTitle>{T.rename_title}</DialogTitle>
          <DialogDescription>Служебный id: {chain?.id}</DialogDescription>
        </DialogHeader>
        <Input data-testid="rename-input" value={name} maxLength={40} autoFocus onChange={(e) => setName(e.target.value)} onKeyDown={(e) => e.key === "Enter" && save()} />
        <DialogFooter>
          <Button variant="secondary" onClick={() => openRename(null)}>{T.cancel}</Button>
          <Button data-testid="btn-rename-save" onClick={save}>{T.save}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function ConfirmDialog() {
  const { confirm, ask } = useUi();
  return (
    <Dialog open={!!confirm} onOpenChange={(o) => !o && ask(null)}>
      <DialogContent data-testid={confirm?.testid ?? "dlg-confirm"} data-dialog="confirm" className="sm:max-w-[480px]">
        <DialogHeader>
          <DialogTitle className="flex items-start gap-2 leading-snug">
            {!confirm?.safe && <AlertTriangle className="mt-0.5 size-4 shrink-0 text-destructive" />}
            <span>{confirm?.title}</span>
          </DialogTitle>
          {confirm?.text && <DialogDescription className="whitespace-pre-line">{confirm.text}</DialogDescription>}
        </DialogHeader>
        {confirm?.lines && confirm.lines.length > 0 && (
          <ul className="max-h-[240px] overflow-y-auto rounded-lg border bg-background/50 px-3 py-2 text-[13px]">
            {confirm.lines.map((l, i) => <li key={i} className="py-0.5 break-words">• {l}</li>)}
          </ul>
        )}
        <DialogFooter>
          <Button variant="secondary" data-testid="btn-confirm-cancel" onClick={() => ask(null)}>{T.cancel}</Button>
          <Button
            data-testid="btn-confirm-ok"
            className={confirm?.safe ? undefined : "bg-destructive text-white hover:bg-destructive/90"}
            onClick={() => { const f = confirm?.onOk; ask(null); f?.(); }}
          >
            {confirm?.action}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** 🛡 reserve: ask with the nodes that would be stopped (GET .../reserve_preview). */
export function ReserveDialog({ state }: { state: AppState }) {
  const { reserveAsk, askReserve } = useUi();
  const act = useAct();
  const chain = reserveAsk ? state.chains.find((c) => c.id === reserveAsk.cid) : undefined;
  const q = useQuery({
    queryKey: ["reserve", reserveAsk],
    enabled: !!reserveAsk,
    queryFn: () => api.reservePreview(reserveAsk!.cid, reserveAsk!.index),
    staleTime: 0,
    retry: false,
  });
  const n = (reserveAsk?.index ?? 0) + 1;
  const nodes = q.data?.nodes_to_stop ?? [];
  const ok = () => {
    if (!reserveAsk) return;
    const { cid, index } = reserveAsk;
    askReserve(null);
    void act(() => api.patchHop(cid, index, { reserve: true }), T.reserve_on(index + 1));
  };
  return (
    <Dialog open={!!reserveAsk} onOpenChange={(o) => !o && askReserve(null)}>
      <DialogContent data-testid="dlg-reserve" className="sm:max-w-[480px]">
        <DialogHeader>
          <DialogTitle>{T.reserve_ask_title(n)}</DialogTitle>
          <DialogDescription>{chain?.name} · {T.reserve_tip}</DialogDescription>
        </DialogHeader>
        {q.isLoading ? (
          <div className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="size-4 animate-spin" />проверка узлов…</div>
        ) : q.isError ? (
          <p className="text-sm text-destructive">{(q.error as Error).message}</p>
        ) : q.data?.problem ? (
          <p className="text-sm text-destructive">{q.data.problem}</p>
        ) : nodes.length ? (
          <div className="flex flex-col gap-2 text-[13px]">
            <span>{T.reserve_ask_text}</span>
            <ul data-testid="reserve-nodes" className="max-h-[220px] overflow-y-auto rounded-lg border bg-background/50 px-3 py-2">
              {nodes.map((x, i) => (
                <li key={x.sid ?? i} className="flex items-center gap-2 py-0.5">
                  <span className="min-w-0 flex-1 truncate">• {x.name}</span>
                  {x.port ? <span className="font-mono text-[11px] text-muted-foreground">:{x.port}</span> : null}
                </li>
              ))}
            </ul>
          </div>
        ) : (
          <p className="text-[13px] text-muted-foreground">{T.reserve_none}</p>
        )}
        <DialogFooter>
          <Button variant="secondary" onClick={() => askReserve(null)}>{T.cancel}</Button>
          <Button data-testid="btn-reserve-ok" disabled={q.isLoading || !!q.data?.problem || q.isError} onClick={ok}>Включить резерв</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
