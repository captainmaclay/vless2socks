/** "⛓ Цепочка" of an application: the mini editor under the row (apps_console._chain_editor). A created chain is
 * edited in "chains" (shared with the mod Цепочки); a draft (no chain yet: bridge1 = the app's VLESS group) lives in
 * the section until the exit on the right ( + ) creates the chain - it goes FIRST in the app's fallback. */
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronUp, ExternalLink, Zap } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuCheckboxItem, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Tip } from "@/components/ui/tooltip";
import { useShell } from "../../store";
import { act, api, useAppsUi, type AppRow, type AppsState, type HopMenu, type HopRef } from "./api";
import { MiniChain } from "./ChainBits";
import { ask, askText, NEW_SET, pickChain, pickHop, pickSet, pickStep } from "./dialogs";

/** The hop picker for place `index` (replace: the hop there; else a new one inserted there). */
export async function chooseHop(st: AppsState, sys: string, index: number, replace: boolean, hops?: HopRef[]): Promise<HopRef | null> {
  const r = await api.hopCandidates({ sys, index, replace, ...(hops ? { hops } : {}) });
  return pickHop({ title: r.title, rows: r.rows, current: r.current, protos: r.protos, groups: st.groups, workspaces: st.workspaces, legacy: st.legacy });
}

/** An action that may come back with a question (a reserve stops running nodes): asked, then repeated confirmed. */
async function actConfirm(op: string, args: Record<string, unknown>) {
  const r = await act(op, args);
  if (r && !r.ok && r.confirm) {
    if (await ask(r.title || "Резерв цепочки", r.confirm, "Продолжить")) return act(op, { ...args, confirmed: true });
  }
  return r;
}

/** One step of "⚡ Цепочка из избранного…": a set id, or a new set made in the favorites dialog; null - cancelled. */
async function wizardStep(sys: string, step: 1 | 2): Promise<Record<string, unknown> | null> {
  const w = await api.wizard(step, sys);
  for (;;) {
    const sid = await pickStep({ title: w.title, head: w.head, items: w.items, newLabel: w.new_label });
    if (!sid) return null;
    if (sid !== NEW_SET) return { id: sid };
    const rows = (await api.setCandidates({ types: w.types, reserve: w.reserve })).rows;
    const res = await pickSet({ title: w.new_title, types: w.types, rows });
    if (res) return { new: res };
  }
}

export async function favoritesChain(sys: string) {
  const first = await wizardStep(sys, 1);
  if (!first) return;
  const second = await wizardStep(sys, 2);
  if (!second) return;
  const r = await actConfirm("fav_chain", { sys, first, second });
  if (r?.ok) useAppsUi.getState().toggleChain(sys, true);
}

export function ChainEditor({ app, st }: { app: AppRow; st: AppsState }) {
  const sys = app.sys;
  const go = useShell((s) => s.go);
  const { drafts, setDraft, toggleChain } = useAppsUi();
  const chain = app.chain;
  const hops: HopRef[] = drafts[sys] ?? app.draft_default;
  const draftQ = useQuery({
    queryKey: ["main", "mod_apps", "draft", sys, JSON.stringify(hops)],
    queryFn: () => api.draft(sys, hops), enabled: !chain,
  });
  const view = chain ?? draftQ.data;
  const [menu, setMenu] = useState<{ index: number; x: number; y: number; data: HopMenu | null } | null>(null);
  const editable = !!chain && !chain.service;

  const add = async (side: "left" | "right") => {
    if (chain) {
      const index = side === "left" ? 0 : chain.hops.length;
      const h = await chooseHop(st, sys, index, false);
      if (h) await act("chain_insert", { sys, index, hop: h });
      return;
    }
    let cur = [...hops];
    if (side === "right" && !cur.length) {                  // a draft without bridge1: bridge1 first
      const first = await chooseHop(st, sys, 0, false, []);
      if (!first) return;
      cur = [first];
      setDraft(sys, cur);
    }
    const index = side === "left" ? 0 : cur.length;
    const h = await chooseHop(st, sys, index, false, cur);
    if (!h) return;
    if (side === "right") {
      const r = await act("chain_create", { sys, hops: [...cur, h] });
      if (r?.ok) { setDraft(sys, null); toggleChain(sys, true); }
    } else setDraft(sys, [h, ...cur]);
  };
  const replace = async (index: number) => {
    if (chain) {
      if (chain.service) return;
      const h = await chooseHop(st, sys, index, true);
      if (h) await act("chain_replace", { sys, index, hop: h });
      return;
    }
    const h = await chooseHop(st, sys, index, true, hops);
    if (h) setDraft(sys, hops.map((x, i) => (i === index ? h : x)));
  };
  const remove = async (index: number) => {
    if (chain) await act("chain_remove_hop", { sys, index });
    else setDraft(sys, hops.filter((_, i) => i !== index));
  };
  const openMenu = async (index: number, e: React.MouseEvent | null) => {
    const rect = (e?.currentTarget as HTMLElement | undefined)?.getBoundingClientRect();
    const x = e && "clientX" in e && e.clientX ? e.clientX : rect ? rect.left : 100;
    const y = e && "clientY" in e && e.clientY ? e.clientY : rect ? rect.bottom : 100;
    setMenu({ index, x, y, data: null });
    if (chain) {
      try { const data = await api.hopMenu(sys, index); setMenu((m) => (m && m.index === index ? { ...m, data } : m)); } catch { /* menu without favorites */ }
    }
  };
  const newSet = async (index: number, m: HopMenu) => {
    const rows = (await api.setCandidates({ types: m.new_types, reserve: m.reserve, sys, index })).rows;
    const res = await pickSet({ title: `Новое избранное ${m.new_types.map((x) => x).join(" + ")}`, types: m.new_types, rows });
    if (res) await act("chain_new_set", { sys, index, ...res });
  };
  const choose = async () => {
    const c = await api.chooser(sys);
    const cid = await pickChain({ title: c.title, items: c.items, current: c.current });
    if (cid && cid !== c.current) await act("chain_use", { sys, cid });
  };
  const rename = async () => {
    if (!editable || !chain) return;
    const v = await askText("Имя цепочки", "Новое имя цепочки (общее с модом «Цепочки»):", chain.name);
    if (v && v !== chain.name) await act("chain_rename", { sys, name: v });
  };

  const count = chain ? chain.hops.length : hops.length;
  const m = menu?.data;
  return (
    <div className="mt-2 rounded-md border bg-background/60 p-2" data-testid={`apps-chain-editor-${sys}`} data-draft={!chain || undefined}>
      <div className="mb-1.5 flex flex-wrap items-center gap-1">
        <Tip text={editable ? "Двойной щелчок - переименовать" : chain?.service ? "Служебная цепочка On-Bridge: меняется из Обзора" : "Цепочка ещё не создана"}>
          <span className="mr-auto min-w-0 truncate text-[13px] font-semibold" onDoubleClick={rename} data-testid="apps-chain-name">⛓ {view?.name ?? "новая цепочка"}</span>
        </Tip>
        {editable && <Button size="xs" variant="ghost" className="sr-only focus:not-sr-only" onClick={rename} data-testid="apps-chain-rename">Переименовать</Button>}
        <Tip text="Новая цепочка: bridge1 - самый быстрый VLESS из избранного, выход - самый быстрый WireGuard / AmneziaWG из избранного с резервом">
          <Button size="xs" variant="ghost" className="text-slow" onClick={() => void favoritesChain(sys)} data-testid={`apps-chain-fav-${sys}`}><Zap />Из избранного…</Button>
        </Tip>
        <Tip text="Выбрать собранную цепочку (окно с картинками цепочек) - встанет первой в резерве приложения">
          <Button size="xs" variant="ghost" className="text-peach" onClick={() => void choose()} data-testid={`apps-chain-choose-${sys}`}>{chain ? "Другая" : "Выбрать"}<ChevronDown /></Button>
        </Tip>
        <Tip text="Открыть эту цепочку в разделе «Цепочки» - все настройки">
          <Button size="xs" variant="ghost" className="text-primary" onClick={() => (chain ? go("mods", "chains", chain.id) : go("mods", "chains"))} data-testid={`apps-chain-adv-${sys}`}><ExternalLink />Расширенно…</Button>
        </Tip>
        <Button size="xs" variant="ghost" onClick={() => toggleChain(sys, false)} data-testid={`apps-chain-hide-${sys}`}><ChevronUp />Свернуть</Button>
      </div>
      {view ? (
        <MiniChain view={view} sys={sys} onAdd={(s) => void add(s)} onHop={(i) => void replace(i)} onMenu={(i, e) => void openMenu(i, e)}
          totalExtra={chain && !chain.service ? (
            <Tip text={`Программы, которые идут через эту цепочку: список с путями, добавить .exe (прикреплено: ${app.capps_n})`}>
              <Button size="xs" variant="success" onClick={() => go("mods", "apps", "chain", chain.id)} data-testid={`apps-chain-capps-${sys}`}>+ App.exe{app.capps_n ? ` · ${app.capps_n}` : ""}</Button>
            </Tip>
          ) : undefined} />
      ) : <div className="text-xs text-muted-foreground">Загрузка…</div>}
      {!chain && (
        <p className="mt-1 text-[12px] text-muted-foreground" data-testid={`apps-chain-hint-${sys}`}>
          {hops.length ? "Выберите выход справа ( + ) - цепочка создастся и встанет первой в резерве приложения"
            : "Сначала bridge1 слева ( + ) (у приложения нет VLESS-подгруппы), затем выход справа"}
          {st.chains_n > 0 && ". Или возьмите готовую из мода «Цепочки»: «Выбрать ▾»"}
        </p>
      )}
      <DropdownMenu open={!!menu} onOpenChange={(o) => { if (!o) setMenu(null); }}>
        <DropdownMenuTrigger asChild>
          <span aria-hidden style={{ position: "fixed", left: menu?.x ?? 0, top: menu?.y ?? 0, width: 1, height: 1 }} />
        </DropdownMenuTrigger>
        {menu && (
          <DropdownMenuContent align="start" data-testid="apps-hop-menu" className="max-h-[min(70vh,var(--radix-dropdown-menu-content-available-height))]">
            <DropdownMenuItem disabled={!!chain?.service} onSelect={() => void replace(menu.index)} data-testid="apps-hop-menu-replace">Заменить…</DropdownMenuItem>
            {chain && (
              <>
                <DropdownMenuItem disabled={!editable || menu.index <= 0} onSelect={() => void act("chain_move_hop", { sys, index: menu.index, delta: -1 })} data-testid="apps-hop-menu-left">← Левее</DropdownMenuItem>
                <DropdownMenuItem disabled={!editable || menu.index >= count - 1} onSelect={() => void act("chain_move_hop", { sys, index: menu.index, delta: 1 })} data-testid="apps-hop-menu-right">Правее →</DropdownMenuItem>
                <DropdownMenuSeparator />
                <DropdownMenuLabel>{m?.current_name ? `Избранное: ${m.current_name}` : "Избранное"}</DropdownMenuLabel>
                {m ? (
                  <>
                    <DropdownMenuCheckboxItem disabled={!m.sets_ok} checked={!m.current} onSelect={() => void act("chain_bind_set", { sys, index: menu.index, set: "" })} data-testid="apps-hop-set-own">Без избранного (свой пул)</DropdownMenuCheckboxItem>
                    {m.sets.map((x) => (
                      <DropdownMenuCheckboxItem key={x.id} disabled={!m.sets_ok} checked={m.current === x.id}
                        onSelect={() => void act("chain_bind_set", { sys, index: menu.index, set: x.id })} data-testid={`apps-hop-set-${x.id}`}>{x.name} ({x.n})</DropdownMenuCheckboxItem>
                    ))}
                    <DropdownMenuItem disabled={!m.sets_ok || !m.new_types.length} onSelect={() => void newSet(menu.index, m)} data-testid="apps-hop-set-new" className="pl-8">{m.new_label}</DropdownMenuItem>
                    <DropdownMenuSeparator />
                    <DropdownMenuCheckboxItem disabled={!m.fast_ok} checked={m.fast} onSelect={() => void act("chain_fast", { sys, index: menu.index, on: !m.fast })} data-testid="apps-hop-fast">⚡ Самый быстрый (по пингу)</DropdownMenuCheckboxItem>
                    <DropdownMenuCheckboxItem disabled={!m.reserve_ok} checked={m.reserve} onSelect={() => void actConfirm("chain_reserve", { sys, index: menu.index, on: !m.reserve })} data-testid="apps-hop-reserve">🛡 Резерв</DropdownMenuCheckboxItem>
                  </>
                ) : <DropdownMenuItem disabled>…</DropdownMenuItem>}
              </>
            )}
            <DropdownMenuSeparator />
            <DropdownMenuItem variant="destructive" disabled={(!!chain && (count <= 1 || !editable))} onSelect={() => void remove(menu.index)} data-testid="apps-hop-menu-remove">Удалить звено</DropdownMenuItem>
          </DropdownMenuContent>
        )}
      </DropdownMenu>
    </div>
  );
}
