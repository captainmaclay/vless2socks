/** Tab "Обзор" (req_overview.md): header, Watcher, view bar (modes / ⇅ / filter / group tabs), actions, selection,
 * the rows the host builds (topology, sections, cards, mods' sections). State: GET /overview/state; SSE
 * "nodes.states" patches the cards, "overview.changed" refetches. */
import { useEffect, useMemo, useState } from "react";
import { errText } from "../api";
import { api, useOverview, useOverviewEvents, useRun, type Row } from "./api";
import { ActionsBar, OverviewHeader, SelectionBar, ViewBar, WatcherBar } from "./Bars";
import { ProxyCard } from "./Card";
import { DialogHost } from "./dialogs";
import { Hint, ModCard, ModHeader, SectionHeader, Topology, useModAction } from "./Rows";

export default function OverviewPage() {
  const [reveal, setReveal] = useState(false);
  const q = useOverview(reveal);
  useOverviewEvents();
  const run = useRun();
  const act = useModAction();
  const [selectMode, setSelectModeRaw] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [modSel, setModSel] = useState<Set<string>>(new Set());
  const [flash, setFlash] = useState("");
  const [drag, setDrag] = useState<{ key: string; section: string } | null>(null);
  const [over, setOver] = useState<string | null>(null);
  const s = q.data;

  const setSelectMode = (on: boolean) => { setSelectModeRaw(on); setSelected(new Set()); setModSel(new Set()); };
  // drop selected proxies that are gone
  useEffect(() => {
    if (!s) return;
    const all = new Set(s.rows.flatMap((r) => (r.kind === "card" ? [r.sid] : [])).concat(s.visible));
    setSelected((cur) => { const next = new Set([...cur].filter((x) => all.has(x))); return next.size === cur.size ? cur : next; });
  }, [s]);

  const sections = useMemo(() => {
    const m = new Map<string, string[]>();
    for (const r of s?.rows ?? []) {
      if (r.kind === "card") m.set(r.section, [...(m.get(r.section) ?? []), r.sid]);
      if (r.kind === "mod_card") m.set(r.section, [...(m.get(r.section) ?? []), r.key]);
    }
    return m;
  }, [s]);
  const fixed = useMemo(() => new Set((s?.rows ?? []).flatMap((r) => (r.kind === "header" && r.fixed_order ? [r.section] : []))), [s]);
  const modReorder = useMemo(() => new Set((s?.rows ?? []).flatMap((r) => (r.kind === "mod_header" && r.reorder ? [r.section] : []))), [s]);

  if (q.isLoading) return <div className="p-6 text-muted-foreground">Загрузка...</div>;
  if (q.isError || !s) return <div className="p-6 text-destructive" data-testid="ov-error">{errText(q.error)}</div>;

  const toggleSel = (sid: string) => setSelected((cur) => { const n = new Set(cur); if (n.has(sid)) n.delete(sid); else n.add(sid); return n; });
  const toggleMod = (k: string) => setModSel((cur) => { const n = new Set(cur); if (n.has(k)) n.delete(k); else n.add(k); return n; });
  const setSel = (sids: string[], on: boolean) => setSelected((cur) => { const n = new Set(cur); sids.forEach((x) => (on ? n.add(x) : n.delete(x))); return n; });

  const dragProps = (key: string, section: string, mod?: string) => {
    const keys = sections.get(section) ?? [];
    const can = keys.length > 1 && !fixed.has(section) && (!mod || modReorder.has(section));
    return {
      draggable: can,
      onDragStart: () => setDrag({ key, section }),
      onDragOver: (e: React.DragEvent) => { if (drag && drag.section === section) { e.preventDefault(); setOver(key); } },
      onDrop: () => {
        if (drag && drag.section === section && drag.key !== key) {
          const ids = keys.filter((k) => k !== drag.key);
          const from = keys.indexOf(drag.key);
          const to = keys.indexOf(key);
          const at = ids.indexOf(key);
          ids.splice(from < to ? at + 1 : at, 0, drag.key);
          if (mod) void act(mod, { ref: "reorder", keys: ids });
          else void run(() => api.reorder(ids), "📦 порядок карточек сохранён");
        }
        setDrag(null); setOver(null);
      },
      onDragEnd: () => { setDrag(null); setOver(null); },
      over: over === key && drag?.key !== key && drag?.section === section,
      dragging: drag?.key === key,
    };
  };

  const row = (r: Row, i: number) => {
    switch (r.kind) {
      case "topology": return <Topology key={`t${i}`} r={r} onEye={() => setReveal(!reveal)} />;
      case "hint": return <Hint key={`h${i}`} r={r} />;
      case "header": return <SectionHeader key={`s${r.section}${i}`} r={r} selectMode={selectMode} selected={selected} setSel={setSel} workspaces={s.workspaces} />;
      case "mod_header": return <ModHeader key={`m${r.mod}${i}`} r={r} />;
      case "mod_card": return <ModCard key={`mc${r.mod}${r.key}`} r={r} selectMode={selectMode} selected={!!r.select && modSel.has(r.select)} onSelect={toggleMod} drag={dragProps(r.key, r.section, r.mod)} />;
      case "card": return <ProxyCard key={`c${r.section}${r.sid}`} r={r} selectMode={selectMode} selected={selected.has(r.sid)} onSelect={toggleSel} drag={dragProps(r.sid, r.section)} />;
    }
  };

  return (
    <div className="flex flex-col gap-2.5 p-4" data-testid="ov-page" data-mode={s.view.mode}>
      <OverviewHeader />
      <WatcherBar w={s.watcher} />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <ViewBar s={s} />
        <ActionsBar selectMode={selectMode} setSelectMode={setSelectMode} />
      </div>
      {selectMode && <SelectionBar s={s} selected={selected} modSel={modSel} setSelected={setSelected} setModSel={setModSel} flash={flash} setFlash={setFlash} />}
      <div className="flex flex-col gap-1.5" data-testid="ov-rows">{s.rows.map(row)}</div>
      <DialogHost />
    </div>
  );
}
