/** The host log (gui._log lines: GET /app/log + SSE "log"), a panel sliding in from the right. Owned by the settings
 * agent (header). The store is shared so the header button can show the number of unseen lines. */
import { useEffect, useRef } from "react";
import { create } from "zustand";
import { ScrollText, Trash2, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { mget, useMainEvent } from "../api";

export interface LogLine { seq: number; ts: string; text: string }
const MAX = 1000;

interface LogStore {
  open: boolean;
  lines: LogLine[];
  seen: number;
  cleared: number;
  setOpen: (o: boolean) => void;
  add: (ls: LogLine[]) => void;
  clear: () => void;
}

export const useLog = create<LogStore>((set) => ({
  open: false,
  lines: [],
  seen: 0,
  cleared: 0,
  setOpen: (open) => set((s) => ({ open, seen: open ? (s.lines.at(-1)?.seq ?? s.seen) : s.seen })),
  add: (ls) => set((s) => {
    const last = s.lines.at(-1)?.seq ?? 0;
    let fresh = ls.filter((l) => l.seq > last && l.seq > s.cleared);
    // the host restarted (numbers start again): take the new lines as they come
    if (!fresh.length && ls.length && ls.at(-1)!.seq < last) { fresh = ls; return { lines: fresh.slice(-MAX), seen: 0, cleared: 0 }; }
    if (!fresh.length) return {};
    const lines = [...s.lines, ...fresh].slice(-MAX);
    return { lines, seen: s.open ? lines.at(-1)!.seq : s.seen };
  }),
  clear: () => set((s) => ({ lines: [], cleared: s.lines.at(-1)?.seq ?? s.cleared })),
}));

export const useUnseen = () => useLog((s) => s.lines.filter((l) => l.seq > s.seen).length);

/** Loads the tail once and follows SSE "log"; mount it once (the header does). */
export function useLogFeed() {
  const add = useLog((s) => s.add);
  useEffect(() => {
    let alive = true;
    mget<{ lines: LogLine[] }>("/app/log?after=0&limit=500").then((d) => {
      if (!alive) return;
      add(d.lines ?? []);
      useLog.setState((s) => ({ seen: s.lines.at(-1)?.seq ?? 0 }));      // the history is not "new"
    }).catch(() => {});
    return () => { alive = false; };
  }, [add]);
  useMainEvent("log", (d: { lines?: LogLine[] }) => { if (d?.lines?.length) add(d.lines); });
}

const tone = (t: string) =>
  /⚠️|❌|error|fail/i.test(t) ? "text-destructive" : /✅|connected|done/i.test(t) ? "text-ok" : /🔄|⏳|start/i.test(t) ? "text-primary" : "";

export function LogPanel() {
  const { open, lines, setOpen, clear } = useLog();
  const box = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  useEffect(() => {
    const el = box.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [lines, open]);
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, setOpen]);
  return (
    <aside data-testid="log-panel" data-open={open || undefined} aria-hidden={!open}
      className={cn("fixed top-12 right-0 bottom-0 z-40 flex w-[min(560px,100vw)] flex-col border-l bg-card shadow-2xl transition-transform duration-200",
        open ? "translate-x-0" : "pointer-events-none translate-x-full")}>
      <div className="flex items-center gap-2 border-b px-3 py-2">
        <ScrollText className="size-4 text-muted-foreground" />
        <span className="text-sm font-medium">Журнал приложения</span>
        <span className="text-xs text-muted-foreground tabular">{lines.length}</span>
        <div className="ml-auto flex gap-1">
          <Tip text="Очистить (только в этом окне)">
            <Button size="icon-xs" variant="ghost" data-testid="log-clear" onClick={clear}><Trash2 /></Button>
          </Tip>
          <Button size="icon-xs" variant="ghost" data-testid="log-close" aria-label="Закрыть" onClick={() => setOpen(false)}><X /></Button>
        </div>
      </div>
      <div ref={box} className="min-h-0 flex-1 overflow-auto px-3 py-2 font-mono text-[12px] leading-5"
        onScroll={(e) => { const el = e.currentTarget; stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24; }}>
        {lines.length === 0 && <div className="py-6 text-center text-muted-foreground" data-testid="log-empty">Строк пока нет</div>}
        {lines.map((l) => (
          <div key={l.seq} data-testid="log-line" data-seq={l.seq} className="flex gap-2 whitespace-pre-wrap break-words">
            <span className="shrink-0 text-muted-foreground tabular">{l.ts}</span>
            <span className={cn("min-w-0", tone(l.text))}>{l.text}</span>
          </div>
        ))}
      </div>
    </aside>
  );
}
