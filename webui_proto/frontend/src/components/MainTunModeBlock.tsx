import { useQueryClient } from "@tanstack/react-query";
import { Layers, TriangleAlert } from "lucide-react";
import { toast } from "sonner";
import { api, reserveKey, useAct } from "@/hooks";
import { cn } from "@/lib/utils";
import { T } from "@/texts";
import type {
  AppState,
  ReserveInfo,
  ReserveSlot,
  SetInfo,
  SystemTun,
  SystemTunMode,
  SystemTunModeInfo,
  SystemTunModeSlotNode,
} from "@/types";

const MODES: SystemTunMode[] = [
  "dual_awg",
  "triple_vless_plus_awg",
  "manual",
  "triple_vless_awg",
  "triple_awg_awg",
  "dual_awg_dual_awg",
];

function reportModeResult(
  mode: SystemTunMode,
  savedText: string,
  info?: SystemTunModeInfo,
  applyWarnings?: string[],
): string {
  const parts: string[] = [];
  if (applyWarnings?.length) {
    parts.push(...applyWarnings);
  }
  if (mode !== "manual") {
    const opt = info?.modes?.[mode];
    if (info?.warning) {
      parts.push(info.warning);
    } else if (opt && !opt.ready) {
      parts.push(opt.note || T.systun_mode_not_ready_toast);
    }
  }
  if (parts.length > 0) {
    toast.warning(`${savedText} — ${parts.join("; ")}`);
    return "";
  }
  return savedText;
}

function matchesProto(s: SetInfo, proto: string): boolean {
  if (s.types && s.types.length > 0) return s.types.includes(proto);
  return s.type === proto || s.type === "mixed";
}

function SlotDot({ running }: { running: boolean }) {
  return (
    <span
      className={cn(
        "inline-block size-1.5 shrink-0 rounded-full",
        running ? "bg-ok" : "bg-muted-foreground/50",
      )}
    />
  );
}

function SlotLine({ label, nodes, testid }: { label: string; nodes: SystemTunModeSlotNode[]; testid: string }) {
  if (!nodes.length) return null;
  const [primary, ...reserves] = nodes;
  return (
    <div data-testid={testid} className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs">
      <span className="font-medium text-muted-foreground">{label}</span>
      <span className="inline-flex items-center gap-1 font-medium text-foreground">
        <SlotDot running={primary.running} />
        <span className="truncate">{primary.name}</span>
      </span>
      {reserves.length > 0 && (
        <span className="inline-flex flex-wrap items-center gap-x-1 text-muted-foreground">
          <span>(+ {T.systun_mode_reserve}:</span>
          {reserves.map((r, i) => (
            <span key={r.sid || `${r.name}-${i}`} className="inline-flex items-center gap-1">
              <SlotDot running={r.running} />
              <span className="truncate">{r.name}{i < reserves.length - 1 ? "," : ""}</span>
            </span>
          ))}
          <span>)</span>
        </span>
      )}
    </div>
  );
}

function SetChipsRow({
  title,
  testid,
  options,
  selected,
  onChange,
}: {
  title: string;
  testid: string;
  options: SetInfo[];
  selected: string[];
  onChange: (next: string[]) => void;
}) {
  const isAuto = selected.length === 0;
  const toggle = (id: string) => {
    const next = selected.includes(id) ? selected.filter((x) => x !== id) : [...selected, id];
    onChange(next);
  };
  return (
    <div data-testid={testid} className="flex flex-col gap-1">
      <span className="text-[11.5px] font-medium text-muted-foreground">{title}</span>
      <div className="flex flex-wrap items-center gap-1">
        <button
          type="button"
          data-testid={`${testid}-auto`}
          data-active={isAuto ? "1" : "0"}
          aria-pressed={isAuto}
          title={T.systun_mode_auto_sets_tip}
          onClick={() => { if (!isAuto) onChange([]); }}
          className={cn(
            "cursor-pointer rounded-md border px-2 py-0.5 text-[11.5px] transition-colors",
            isAuto
              ? "border-primary bg-primary/15 font-medium text-primary"
              : "border-border bg-background/60 text-muted-foreground hover:bg-accent hover:text-foreground",
          )}
        >
          {T.systun_mode_auto_sets}
        </button>
        {options.map((s) => {
          const on = selected.includes(s.id);
          return (
            <button
              key={s.id}
              type="button"
              data-testid={`${testid}-item`}
              data-set-id={s.id}
              data-active={on ? "1" : "0"}
              aria-pressed={on}
              onClick={() => toggle(s.id)}
              className={cn(
                "cursor-pointer rounded-md border px-2 py-0.5 text-[11.5px] transition-colors",
                on
                  ? "border-primary bg-primary/15 font-medium text-primary"
                  : "border-border bg-background/60 text-foreground/85 hover:bg-accent",
              )}
            >
              {s.name}
              <span className="ml-1 text-[10.5px] text-muted-foreground tabular">{s.size}</span>
            </button>
          );
        })}
      </div>
    </div>
  );
}

function ChainTopologyModeBlock({
  title,
  prefix,
  slot,
  cur,
  defaultMode = "dual_awg",
  isMain = false,
  info,
  entrySets,
  exitSets,
  sets,
  onMode,
  onSets,
  onClearSets,
  compact,
}: {
  title: string;
  prefix: string;
  slot: 1 | 2;
  cur: SystemTunMode;
  defaultMode?: SystemTunMode;
  isMain?: boolean;
  info?: SystemTunModeInfo;
  entrySets: string[];
  exitSets: string[];
  sets: SetInfo[];
  onMode: (m: SystemTunMode) => void;
  onSets: (kind: "entry" | "exit", next: string[]) => void;
  onClearSets: () => void;
  compact?: boolean;
}) {
  const entryProto = (cur === "triple_vless_awg" || cur === "triple_vless_plus_awg") ? "vless" : "amneziawg";
  const showExitsLine = cur !== "triple_vless_plus_awg" && (cur !== "dual_awg" || (info?.exits?.length ?? 0) > 0);
  const isMainViaReserve = Boolean(isMain && cur === "dual_awg" && (info?.exits?.length ?? 0) > 0);
  const userSets = sets.filter((s) => !s.builtin);
  const entryOptions = userSets.filter((s) => (s.size > 0 && matchesProto(s, entryProto)) || entrySets.includes(s.id));
  const exitOptions = userSets.filter((s) => (s.size > 0 && matchesProto(s, "amneziawg")) || exitSets.includes(s.id));

  return (
    <div
      data-testid={`${prefix}-mode-block`}
      data-slot={String(slot)}
      data-mode={cur}
      className={cn(
        "flex flex-col gap-2",
        compact ? "rounded-xl border bg-card px-4 py-3" : "mt-1 border-t pt-2",
      )}
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="inline-flex items-center gap-1.5 text-[13px] font-semibold">
          <Layers className="size-3.5 shrink-0 text-primary" />
          {title}
        </span>
        {info && (
          <span
            data-testid={`${prefix}-mode-counts`}
            className="ml-auto font-mono text-[11.5px] text-muted-foreground tabular"
          >
            {T.systun_mode_counts(info.vless_count, info.awg_count)}
          </span>
        )}
      </div>

      <div className="grid grid-cols-2 gap-1.5">
        {MODES.map((m) => {
          const active = cur === m;
          const opt = info?.modes?.[m];
          const notReady = !!opt && !opt.ready;
          const badge = m === defaultMode
            ? "По умолчанию"
            : (m === "dual_awg" || m === "triple_vless_plus_awg")
              ? undefined
              : T.systun_mode_badges[m];
          const label = (isMain ? T.systun_main_mode_labels[m] : undefined) ?? T.systun_mode_labels[m] ?? m;
          const sub = (isMain ? T.systun_main_mode_subs[m] : undefined) ?? T.systun_mode_subs[m] ?? "";
          return (
            <button
              key={m}
              type="button"
              data-testid={`${prefix}-mode-${m}`}
              data-active={active ? "1" : "0"}
              aria-pressed={active}
              title={opt?.note || sub}
              onClick={() => onMode(m)}
              className={cn(
                "flex cursor-pointer flex-col items-start gap-0.5 rounded-lg border px-2.5 py-2 text-left transition-colors",
                active
                  ? "border-primary bg-primary/10 text-foreground ring-1 ring-primary/30"
                  : "border-border bg-background/60 text-foreground/90 hover:bg-accent/60",
              )}
            >
              <div className="flex w-full flex-wrap items-center gap-1">
                <span className={cn("text-[12.5px] leading-4 font-semibold", active && "text-primary")}>
                  {label}
                </span>
                {badge && (
                  <span className="rounded bg-primary/15 px-1 py-px text-[10px] leading-tight font-medium text-primary">
                    {badge}
                  </span>
                )}
                {notReady && (
                  <span
                    data-testid={`${prefix}-mode-${m}-not-ready`}
                    className="rounded bg-slow/15 px-1 py-px text-[10px] leading-tight font-medium text-slow"
                  >
                    {T.systun_mode_not_ready}
                  </span>
                )}
              </div>
              <span className="text-[11px] leading-tight text-muted-foreground">
                {sub}
              </span>
            </button>
          );
        })}
      </div>

      {cur === "manual" && (entrySets.length > 0 || exitSets.length > 0) && (
        <div
          data-testid={`${prefix}-manual-sets-hint`}
          className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border/70 bg-background/40 px-2.5 py-1.5 text-[11.5px] text-muted-foreground"
        >
          <span className="min-w-0 break-words">
            {T.systun_mode_saved_sets_hint(
              entrySets.map((id) => sets.find((s) => s.id === id)?.name ?? id),
              exitSets.map((id) => sets.find((s) => s.id === id)?.name ?? id),
            )}
          </span>
          <button
            type="button"
            data-testid={`${prefix}-manual-sets-clear`}
            onClick={onClearSets}
            className="shrink-0 cursor-pointer rounded-md border border-border bg-background/80 px-2 py-0.5 text-[11px] font-medium text-foreground/85 transition-colors hover:bg-accent hover:text-foreground"
          >
            {T.systun_mode_clear_sets}
          </button>
        </div>
      )}

      {cur !== "manual" && (
        <div className="flex flex-col gap-2 pt-0.5">
          {info && (info.entries.length > 0 || (showExitsLine && info.exits.length > 0)) && (
            <div className="flex flex-col gap-1 rounded-lg border bg-background/50 px-2.5 py-2">
              <SlotLine
                label={isMainViaReserve ? T.systun_mode_entry_reserves : T.systun_mode_entry}
                nodes={info.entries}
                testid={`${prefix}-mode-entries`}
              />
              {showExitsLine && (
                <SlotLine
                  label={isMainViaReserve ? T.systun_mode_exit_awg : T.systun_mode_exit}
                  nodes={info.exits}
                  testid={`${prefix}-mode-exits`}
                />
              )}
            </div>
          )}

          {info?.warning && (
            <p
              data-testid={`${prefix}-mode-warning`}
              className="flex items-start gap-1.5 rounded-lg border border-slow/40 bg-slow/10 px-2.5 py-1.5 text-xs text-slow"
            >
              <TriangleAlert className="mt-0.5 size-3.5 shrink-0" />
              <span className="min-w-0 break-words">{info.warning}</span>
            </p>
          )}

          <div className="flex flex-col gap-2">
            <SetChipsRow
              title={isMainViaReserve ? T.systun_mode_awg_sets : T.systun_mode_entry_sets}
              testid={`${prefix}-entry-sets`}
              options={entryOptions}
              selected={entrySets}
              onChange={(next) => onSets("entry", next)}
            />
            {cur !== "dual_awg" && (
              <SetChipsRow
                title={cur === "triple_vless_plus_awg" ? T.systun_mode_extra_awg_sets : T.systun_mode_exit_sets}
                testid={`${prefix}-exit-sets`}
                options={exitOptions}
                selected={exitSets}
                onChange={(next) => onSets("exit", next)}
              />
            )}
          </div>
        </div>
      )}
    </div>
  );
}

export function MainTunModeBlock({
  st,
  sets,
  slot,
  compact,
}: {
  st: SystemTun;
  sets: SetInfo[];
  slot: 1 | 2;
  compact?: boolean;
}) {
  const act = useAct();
  const cur: SystemTunMode = (slot === 2 ? st.mode2 : st.mode) ?? "dual_awg";
  const info = slot === 2 ? st.mode_info2 : st.mode_info;
  const entrySets = (slot === 2 ? st.entry_sets2 : st.entry_sets) ?? [];
  const exitSets = (slot === 2 ? st.exit_sets2 : st.exit_sets) ?? [];
  const prefix = slot === 2 ? "systun2" : "systun";

  const setMode = (m: SystemTunMode) => {
    if (m === cur) return;
    const payload = slot === 2 ? { mode2: m } : { mode: m };
    const saved = T.systun_mode_saved(slot, T.systun_main_mode_labels[m] ?? T.systun_mode_labels[m] ?? m);
    void act(
      () => api.putSystemTun(payload),
      (r) => {
        const res = r as SystemTun | undefined;
        const nextInfo = slot === 2 ? res?.mode_info2 : res?.mode_info;
        return reportModeResult(m, saved, nextInfo, res?.apply_warnings);
      },
    );
  };

  const setSets = (kind: "entry" | "exit", next: string[]) => {
    const payload =
      slot === 2
        ? kind === "entry" ? { entry_sets2: next } : { exit_sets2: next }
        : kind === "entry" ? { entry_sets: next } : { exit_sets: next };
    const names = next.map((id) => sets.find((s) => s.id === id)?.name ?? id).join(", ");
    const saved = T.systun_mode_sets_saved(slot, kind, names);
    void act(
      () => api.putSystemTun(payload),
      (r) => {
        const res = r as SystemTun | undefined;
        const nextInfo = slot === 2 ? res?.mode_info2 : res?.mode_info;
        return reportModeResult(cur, saved, nextInfo, res?.apply_warnings);
      },
    );
  };

  const clearSets = () => {
    const payload = slot === 2 ? { entry_sets2: [], exit_sets2: [] } : { entry_sets: [], exit_sets: [] };
    void act(() => api.putSystemTun(payload), T.systun_mode_sets_cleared(slot));
  };

  return (
    <ChainTopologyModeBlock
      title={T.systun_mode_head(slot)}
      prefix={prefix}
      slot={slot}
      cur={cur}
      defaultMode="dual_awg"
      isMain
      info={info}
      entrySets={entrySets}
      exitSets={exitSets}
      sets={sets}
      onMode={setMode}
      onSets={setSets}
      onClearSets={clearSets}
      compact={compact}
    />
  );
}

export function ReserveModeBlock({
  state,
  sets,
  slot,
  compact,
}: {
  state: AppState;
  sets: SetInfo[];
  slot: ReserveSlot;
  compact?: boolean;
}) {
  const act = useAct();
  const qc = useQueryClient();
  const rm = state.reserve_modes?.[String(slot)];
  const cur: SystemTunMode = rm?.mode ?? "triple_vless_plus_awg";
  const info = rm?.mode_info;
  const entrySets = rm?.entry_sets ?? [];
  const exitSets = rm?.exit_sets ?? [];
  const prefix = slot === 2 ? "rsv2" : "rsv1";

  const save = (
    payload: { chain_mode?: SystemTunMode; entry_sets?: string[]; exit_sets?: string[] },
    targetMode: SystemTunMode,
    toastText: string,
  ) =>
    void act(
      async () => {
        const res = await api.putReserve(payload, slot);
        await qc.invalidateQueries({ queryKey: reserveKey(slot) });
        return res;
      },
      (r) => {
        const res = r as ReserveInfo | undefined;
        return reportModeResult(targetMode, toastText, res?.mode_info, res?.apply_warnings);
      },
    );

  const setMode = (m: SystemTunMode) => {
    if (m === cur) return;
    save({ chain_mode: m }, m, T.rsv_mode_saved(slot, T.systun_mode_labels[m] ?? m));
  };

  const setSets = (kind: "entry" | "exit", next: string[]) => {
    const names = next.map((id) => sets.find((s) => s.id === id)?.name ?? id).join(", ");
    save(
      kind === "entry" ? { entry_sets: next } : { exit_sets: next },
      cur,
      T.rsv_mode_sets_saved(slot, kind, names),
    );
  };

  const clearSets = () => {
    save({ entry_sets: [], exit_sets: [] }, cur, T.rsv_mode_sets_cleared(slot));
  };

  return (
    <ChainTopologyModeBlock
      title={T.rsv_mode_head(slot)}
      prefix={prefix}
      slot={slot}
      cur={cur}
      defaultMode="triple_vless_plus_awg"
      isMain={false}
      info={info}
      entrySets={entrySets}
      exitSets={exitSets}
      sets={sets}
      onMode={setMode}
      onSets={setSets}
      onClearSets={clearSets}
      compact={compact}
    />
  );
}
