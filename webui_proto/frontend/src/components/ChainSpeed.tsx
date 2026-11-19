import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Gauge, Loader2, RotateCw, TriangleAlert, Zap } from "lucide-react";
import { Button } from "@/components/ui/button";
import { api, useAct } from "@/hooks";
import { cn } from "@/lib/utils";
import { useUi } from "@/store";
import { T } from "@/texts";
import type { AppState, ChainsSpeed, SpeedPreset } from "@/types";

export const SPEED_KEY = ["chains_speed"] as const;

/** seconds -> "38 с" / "2,5 мин" / "10 мин" */
const fmtS = (s: number) => {
  if (s < 120) return `${Math.round(s)} с`;
  const m = Math.round((s / 60) * 10) / 10;
  return `${String(m).replace(".", ",")} мин`;
};

/** ⚙ "Скорость обновлений": a slider of the 4 presets (max -> min) of settings "chains_speed_preset".
 * Moving it previews the summary; the release (native `change`) or a click on a label stores it (PUT).
 * pending_restart: the xray observatory intervals wait for a restart of the stale chains - "Применить сейчас". */
export function ChainSpeedSection({ state }: { state: AppState }) {
  const { settingsOpen, ask } = useUi();
  const qc = useQueryClient();
  const act = useAct();
  const q = useQuery({ queryKey: SPEED_KEY, queryFn: api.getChainsSpeed, enabled: settingsOpen, staleTime: 0 });
  const d = q.data;
  const [preview, setPreview] = useState<number | null>(null);
  const [saving, setSaving] = useState(false);
  const range = useRef<HTMLInputElement>(null);
  const timer = useRef<number | null>(null);
  const presets = d?.presets ?? [];
  const stored = Math.max(0, presets.findIndex((p) => p.id === d?.preset));
  const idx = preview ?? stored;
  const cur: SpeedPreset | undefined = presets[idx];

  const put = (r: ChainsSpeed) => qc.setQueryData(SPEED_KEY, r);
  const commit = async (i: number) => {
    const p = presets[i];
    if (!p || !d) return;
    if (p.id === d.preset) { setPreview(null); return; }
    setSaving(true);
    try {
      await act(() => api.putChainsSpeed(p.id).then((r) => { put(r); return r; }), T.speed_saved(p.label));
    } finally {
      setSaving(false);
      setPreview(null);
    }
  };
  const commitRef = useRef(commit);
  commitRef.current = commit;
  // the native "change" of a range input fires on release (mouse / touch) and per key press
  useEffect(() => {
    const el = range.current;
    if (!el) return;
    const on = () => void commitRef.current(Number(el.value));
    el.addEventListener("change", on);
    return () => el.removeEventListener("change", on);
  }, [d !== undefined]);
  useEffect(() => () => { if (timer.current !== null) window.clearTimeout(timer.current); }, []);

  const names = (d?.stale ?? []).map((cid) => state.chains.find((c) => c.id === cid)?.name ?? cid);
  const apply = () =>
    ask({
      title: T.speed_apply_title(names.length),
      text: T.speed_apply_text,
      lines: names,
      action: T.speed_apply,
      testid: "dlg-confirm-speed-apply",
      onOk: () =>
        void act(() => api.applyChainsSpeed().then((r) => {
          put(r);
          // the restart is asynchronous: pending_restart may stay true for a few seconds
          if (timer.current !== null) window.clearTimeout(timer.current);
          timer.current = window.setTimeout(() => void qc.invalidateQueries({ queryKey: SPEED_KEY }), 3000);
          return r;
        }), (r) => T.speed_applied((r as ChainsSpeed).restarted?.length ?? 0)),
    });

  return (
    <section data-testid="speed-section" data-preset={d?.preset ?? ""} data-preview={cur?.id ?? ""} data-pending={d?.pending_restart ? "1" : "0"}
      className="flex flex-col gap-2 rounded-xl border bg-card p-4">
      <h3 className="flex items-center gap-2 text-sm font-semibold">
        <Gauge className="size-4 text-primary" /><span className="flex-1">{T.speed_head}</span>
        {d && presets[stored] && <span data-testid="speed-current" className="text-xs font-normal text-muted-foreground">{T.speed_current(presets[stored].label)}</span>}
      </h3>
      <p className="text-xs text-muted-foreground">{T.speed_hint}</p>
      {!d ? (
        <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
          {q.isError ? <span data-testid="speed-error" role="alert" className="text-destructive">{(q.error as Error).message}</span> : <Loader2 className="size-3.5 animate-spin" />}
        </div>
      ) : (
        <>
          <div className="px-1 pt-1">
            <input ref={range} type="range" min={0} max={Math.max(0, presets.length - 1)} step={1} value={idx}
              data-testid="speed-slider" aria-label={T.speed_head} aria-valuetext={cur?.label} disabled={saving}
              onChange={(e) => setPreview(Number(e.target.value))}
              className="h-1.5 w-full cursor-pointer accent-primary disabled:cursor-wait" />
            <div className="mt-1 grid text-[11px]" style={{ gridTemplateColumns: `repeat(${presets.length}, minmax(0, 1fr))` }}>
              {presets.map((p, i) => (
                <button key={p.id} type="button" data-testid="speed-label" data-id={p.id} data-on={i === idx ? "1" : "0"} disabled={saving}
                  onClick={() => { setPreview(i); void commit(i); }}
                  className={cn("truncate px-0.5 hover:text-foreground",
                    i === 0 ? "text-left" : i === presets.length - 1 ? "text-right" : "text-center",
                    i === idx ? "font-semibold text-foreground" : "text-muted-foreground")}>
                  {p.label}
                </button>
              ))}
            </div>
          </div>
          {preview !== null && preview !== stored && (
            <p data-testid="speed-preview-note" className="text-[11px] text-primary">{saving ? <Loader2 className="inline size-3 animate-spin" /> : null} {T.speed_preview}</p>
          )}
          {cur && <SpeedSummaryList p={cur} />}
          {d.pending_restart && (
            <div data-testid="speed-pending" className="mt-1 flex flex-col gap-2 rounded-lg border border-slow/40 bg-slow/10 p-2.5">
              <p className="flex gap-1.5 text-xs text-slow">
                <TriangleAlert className="mt-px size-3.5 shrink-0" />
                <span data-testid="speed-pending-text" className="min-w-0 break-words">{T.speed_pending(names.join(", "))}</span>
              </p>
              <div>
                <Button size="sm" variant="outline" data-testid="btn-speed-apply" onClick={apply}><RotateCw />{T.speed_apply}</Button>
              </div>
            </div>
          )}
        </>
      )}
    </section>
  );
}

function SpeedSummaryList({ p }: { p: SpeedPreset }) {
  const s = p.summary;
  const rows: [string, string, string][] = [
    ["probe", T.speed_probe, T.speed_every(fmtS(p.probe_every_s))],
    ["reserve", T.speed_reserve, T.speed_every(fmtS(p.reserve_every_s))],
    ["observatory", T.speed_observatory, T.speed_every(fmtS(p.observatory_s))],
    ["front", T.speed_front, T.speed_every(fmtS(p.front_observatory_s))],
    ["watcher", T.speed_watcher, fmtS(s.watcher_s)],
    ["detect", T.speed_detect, T.speed_range(fmtS(s.detect_silent_min_s), fmtS(s.detect_silent_s))],
    ["stale", T.speed_stale, fmtS(s.reserve_stale_s)],
    ["excl", T.speed_excl, T.speed_excl_val(fmtS(s.observatory_exclusion_s), fmtS(s.front_exclusion_s))],
    ["cpu", T.speed_cpu, T.speed_cpu_val(s.cpu_text)],
  ];
  return (
    <div data-testid="speed-summary" data-id={p.id} className="flex flex-col gap-1.5 border-t pt-2">
      <dl className="grid grid-cols-[minmax(0,1fr)_auto] gap-x-3 gap-y-1 text-xs">
        {rows.map(([k, label, val]) => (
          <div key={k} className="contents">
            <dt className={cn("min-w-0 text-muted-foreground", k === "detect" && "font-medium text-foreground")}>{label}</dt>
            <dd data-testid={`speed-sum-${k}`} className={cn("text-right tabular", k === "detect" && "font-semibold")}>{val}</dd>
          </div>
        ))}
      </dl>
      <p data-testid="speed-instant" className="flex gap-1.5 text-[11px] text-muted-foreground">
        <Zap className="mt-px size-3 shrink-0 text-ok" /><span className="min-w-0 break-words">{T.speed_instant(s.instant)}</span>
      </p>
    </div>
  );
}
