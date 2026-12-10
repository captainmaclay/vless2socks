/** Пульт профилей: dialogs (one host for the section) - text prompts with retry, confirmations, and the windows of the
 * Tk mod that build prompts for an agent (Смена SystemProxy + Выбор SystemProxy, Удалить профиль, Хвосты) and the
 * progress windows of long jobs (⬆ GUI_WSL, WSL-Restart). None of the prompt windows changes anything itself. */
import { Fragment, useEffect, useState } from "react";
import { create } from "zustand";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { errText } from "../../api";
import {
  api, copyText, ENV_COMPONENTS, PROF_KEY,
  type Candidate, type EnvComponent, type EnvInstallPrompt, type JobBrief, type ProfilesBackupImportResult, type Row,
} from "./api";

type Spec =
  | { kind: "prompt"; title: string; text?: string; value: string; testid: string; submit: (v: string) => Promise<string | null> }
  | { kind: "confirm"; title: string; text: string; yes: string; destructive?: boolean; testid: string; resolve: (v: boolean) => void }
  | { kind: "info"; title: string; text: string; testid: string }
  | { kind: "repin"; id: number }
  | { kind: "env_builder"; row: Row }
  | { kind: "picker"; title?: string; onPick: (c: Candidate) => void }
  | { kind: "delete"; ids: number[] }
  | { kind: "tails" }
  | { kind: "job"; job: JobBrief }
  | { kind: "backup_export" }
  | { kind: "backup_import" };

interface DlgState { stack: Spec[]; push: (s: Spec) => void; pop: () => void }
const useDlg = create<DlgState>((set) => ({
  stack: [],
  push: (s) => set((st) => ({ stack: [...st.stack, s] })),
  pop: () => set((st) => ({ stack: st.stack.slice(0, -1) })),
}));

export const dlg = {
  prompt: (title: string, text: string, value: string, submit: (v: string) => Promise<string | null>, testid = "prof-prompt") =>
    useDlg.getState().push({ kind: "prompt", title, text, value, submit, testid }),
  confirm: (title: string, text: string, yes = "Да", destructive = false, testid = "prof-confirm") =>
    new Promise<boolean>((resolve) => useDlg.getState().push({ kind: "confirm", title, text, yes, destructive, testid, resolve })),
  info: (title: string, text: string, testid = "prof-info") => useDlg.getState().push({ kind: "info", title, text, testid }),
  repin: (id: number) => useDlg.getState().push({ kind: "repin", id }),
  envBuilder: (row: Row) => useDlg.getState().push({ kind: "env_builder", row }),
  picker: (onPick: (c: Candidate) => void, title?: string) => useDlg.getState().push({ kind: "picker", onPick, title }),
  remove: (ids: number[]) => useDlg.getState().push({ kind: "delete", ids }),
  tails: () => useDlg.getState().push({ kind: "tails" }),
  job: (job: JobBrief) => useDlg.getState().push({ kind: "job", job }),
  backupExport: () => useDlg.getState().push({ kind: "backup_export" }),
  backupImport: () => useDlg.getState().push({ kind: "backup_import" }),
};

export function ProfilesDialogs() {
  const { stack, pop } = useDlg();
  // every spec of the stack stays mounted (a picker opens over the repin window)
  return <>{stack.map((s, i) => <One key={i} spec={s} top={i === stack.length - 1} close={pop} />)}</>;
}

function One({ spec, top, close }: { spec: Spec; top: boolean; close: () => void }) {
  const onOpen = (o: boolean) => {
    if (o || !top) return;
    if (spec.kind === "confirm") spec.resolve(false);
    close();
  };
  return (
    <Dialog open onOpenChange={onOpen}>
      {spec.kind === "prompt" ? <PromptBody spec={spec} close={close} />
        : spec.kind === "confirm" ? <ConfirmBody spec={spec} close={close} />
          : spec.kind === "info" ? (
            <DialogContent data-testid={spec.testid}>
              <DialogHeader><DialogTitle>{spec.title}</DialogTitle>
                <DialogDescription className="whitespace-pre-line">{spec.text}</DialogDescription></DialogHeader>
              <DialogFooter><Button onClick={close} data-testid={`${spec.testid}-ok`}>OK</Button></DialogFooter>
            </DialogContent>
          ) : spec.kind === "repin" ? <RepinBody id={spec.id} close={close} />
            : spec.kind === "env_builder" ? <EnvBuilderBody row={spec.row} close={close} />
            : spec.kind === "picker" ? <PickerBody title={spec.title} onPick={spec.onPick} close={close} />
              : spec.kind === "delete" ? <DeleteBody ids={spec.ids} close={close} />
                : spec.kind === "tails" ? <TailsBody close={close} />
                  : spec.kind === "backup_export" ? <BackupExportBody close={close} />
                    : spec.kind === "backup_import" ? <BackupImportBody close={close} />
                      : <JobBody job={spec.job} close={close} />}
    </Dialog>
  );
}

function PromptBody({ spec, close }: { spec: Extract<Spec, { kind: "prompt" }>; close: () => void }) {
  const [val, setVal] = useState(spec.value);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const e = await spec.submit(val);
      if (e) setErr(e);
      else close();
    } catch (e) {
      setErr(errText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <DialogContent data-testid={spec.testid}>
      <DialogHeader>
        <DialogTitle>{spec.title}</DialogTitle>
        {spec.text && <DialogDescription className="whitespace-pre-line">{spec.text}</DialogDescription>}
      </DialogHeader>
      <form onSubmit={(e) => { e.preventDefault(); void submit(); }} className="grid gap-2">
        <Input autoFocus value={val} onChange={(e) => { setVal(e.target.value); setErr(""); }} data-testid={`${spec.testid}-input`} />
        {err && <div className="text-[13px] whitespace-pre-line text-destructive" data-testid={`${spec.testid}-error`}>{err}</div>}
        <DialogFooter>
          <Button type="button" variant="outline" onClick={close} data-testid={`${spec.testid}-cancel`}>Отмена</Button>
          <Button type="submit" disabled={busy} data-testid={`${spec.testid}-ok`}>OK</Button>
        </DialogFooter>
      </form>
    </DialogContent>
  );
}

function ConfirmBody({ spec, close }: { spec: Extract<Spec, { kind: "confirm" }>; close: () => void }) {
  const done = (v: boolean) => { spec.resolve(v); close(); };
  return (
    <DialogContent data-testid={spec.testid} onOpenAutoFocus={(e) => e.preventDefault()}>
      <DialogHeader>
        <DialogTitle>{spec.title}</DialogTitle>
        <DialogDescription className="whitespace-pre-line">{spec.text}</DialogDescription>
      </DialogHeader>
      <DialogFooter>
        <Button variant="outline" onClick={() => done(false)} data-testid={`${spec.testid}-no`}>Отмена</Button>
        <Button variant={spec.destructive ? "destructive" : "default"} onClick={() => done(true)} data-testid={`${spec.testid}-yes`}>{spec.yes}</Button>
      </DialogFooter>
    </DialogContent>
  );
}

const Pre = ({ text, testid, className, mark }: { text: string; testid: string; className?: string; mark?: string }) => (
  <pre data-testid={testid} className={cn("max-h-[34vh] min-h-16 overflow-auto rounded-md border bg-muted/60 p-2.5 font-mono text-[11.5px] leading-relaxed whitespace-pre-wrap break-words", className)}>
    {mark && text.includes(mark)
      ? text.split(mark).map((part, i, all) => (
        <Fragment key={i}>{part}{i < all.length - 1 && <mark data-testid={`${testid}-todo`} className="rounded bg-slow/80 px-0.5 text-black">{mark}</mark>}</Fragment>))
      : text}
  </pre>
);

/** "Смена SystemProxy" (SPEC 8.4): the repin prompt (needs a picked free running SystemProxy) + the set install prompt. */
function RepinBody({ id, close }: { id: number; close: () => void }) {
  const [port, setPort] = useState<number | null>(null);
  const [now] = useState(() => {
    const d = new Date();
    const p = (n: number) => String(n).padStart(2, "0");
    return `${p(d.getDate())}.${p(d.getMonth() + 1)}.${d.getFullYear()} ${p(d.getHours())}:${p(d.getMinutes())}`;
  });
  const [copied, setCopied] = useState({ repin: false, install: false });
  const q = useQuery({ queryKey: [...PROF_KEY, "repin", id, port, now], queryFn: () => api.repin(id, port, now), staleTime: Infinity, gcTime: 0 });
  const r = q.data;
  return (
    <DialogContent data-testid="prof-repin" className="sm:max-w-3xl max-h-[92vh] overflow-y-auto">
      <DialogHeader>
        <DialogTitle data-testid="prof-repin-title">{r?.title ?? "Смена SystemProxy"}</DialogTitle>
        {r && (
          <DialogDescription className="whitespace-pre-line" data-testid="prof-repin-now">
            {`Сейчас закреплён: ${r.current}\nАккаунт: ${r.email}\nРучной IP: ${r.manual_ip}`}
          </DialogDescription>
        )}
      </DialogHeader>
      {q.isError && <div className="text-sm text-destructive">{errText(q.error)}</div>}
      {r && (
        <div className="grid min-w-0 gap-3">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="font-medium">Новый SystemProxy:</span>
            <Button size="sm" data-testid="prof-repin-pick" onClick={() => dlg.picker((c) => { setPort(c.port); setCopied((s) => ({ ...s, repin: false })); })}>🧭 Выбрать прокси…</Button>
            <span data-testid="prof-repin-choice" className={cn("min-w-0 break-words", r.target ? "text-foreground" : "text-muted-foreground")}>{r.target || "не выбран"}</span>
          </div>
          <Pre text={r.prompt} testid="prof-repin-prompt" mark={r.placeholder} />
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" disabled={!r.target} data-testid="prof-repin-copy"
              onClick={() => { void copyText(r.prompt, "Промпт смены SystemProxy"); setCopied((s) => ({ ...s, repin: true })); }}>
              {copied.repin ? "✓ Промпт смены SystemProxy скопирован" : "📋 Скопировать промпт смены SystemProxy"}
            </Button>
            {!r.target && <span className="text-xs text-muted-foreground" data-testid="prof-repin-copy-hint">сначала выберите новый SystemProxy выше</span>}
          </div>
          <div className="text-sm font-medium">{r.install_head}</div>
          <Pre text={r.install_text} testid="prof-repin-install" className="max-h-[22vh]" />
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" disabled={!r.install_prompt} data-testid="prof-repin-install-copy"
              onClick={() => { void copyText(r.install_prompt, "Промпт установки набора"); setCopied((s) => ({ ...s, install: true })); }}>
              {copied.install ? "✓ Промпт установки набора скопирован" : "📋 Скопировать промпт установки набора"}
            </Button>
            {!r.install_prompt && <span className="text-xs text-muted-foreground">сначала закрепите SystemProxy</span>}
          </div>
          <p className="text-[13px] text-peach">{r.warning}</p>
        </div>
      )}
      <DialogFooter><Button variant="outline" onClick={close} data-testid="prof-repin-close">Закрыть</Button></DialogFooter>
    </DialogContent>
  );
}

function isEnvInstalled(row: Row, k: EnvComponent): boolean {
  if (k === "claude_win") return row.installed.cli;
  if (k === "claude_gui_wsl") return row.installed.gui;
  if (k === "claude_cli_wsl") return row.installed.wslcli;
  if (k === "agy") return row.agy;
  return row.installed.chrome;
}

function envStatusLabel(row: Row, k: EnvComponent): { text: string; ok: boolean } {
  const ok = isEnvInstalled(row, k);
  if (k === "agy") return { text: ok ? "включён ✓" : "не включён", ok };
  if (k === "chrome") return { text: ok ? "готов ✓" : "нужен SystemProxy", ok };
  return { text: ok ? "установлен ✓" : "не установлен", ok };
}

function nowStamp(): string {
  const d = new Date();
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(d.getDate())}.${p(d.getMonth() + 1)}.${d.getFullYear()} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

/** ⚙ Environment install prompt builder for a SystemProfile: checkboxes -> Apply -> Prompt modal with Back to Builder. */
function EnvBuilderBody({ row, close }: { row: Row; close: () => void }) {
  const missingKeys = ENV_COMPONENTS.filter((c) => !isEnvInstalled(row, c.key)).map((c) => c.key);
  const [selected, setSelected] = useState<Set<EnvComponent>>(
    () => new Set(missingKeys.length > 0 ? missingKeys : ENV_COMPONENTS.map((c) => c.key)),
  );
  const [picked, setPicked] = useState<Candidate | null>(null);
  const [step, setStep] = useState<"builder" | "prompt">("builder");
  const [result, setResult] = useState<EnvInstallPrompt | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [copied, setCopied] = useState(false);

  const toggle = (k: EnvComponent) => {
    setErr("");
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(k)) next.delete(k);
      else next.add(k);
      return next;
    });
  };

  const orderedSelected = ENV_COMPONENTS.map((c) => c.key).filter((k) => selected.has(k));

  const apply = async () => {
    if (busy || orderedSelected.length === 0) return;
    setBusy(true);
    setErr("");
    try {
      const res = await api.installPrompt(row.id, {
        components: orderedSelected,
        port: row.port == null ? (picked?.port ?? null) : null,
        now: nowStamp(),
      });
      setResult(res);
      setCopied(false);
      setStep("prompt");
    } catch (e) {
      setErr(errText(e));
    } finally {
      setBusy(false);
    }
  };

  const curProxyText = row.port != null
    ? `${row.node_sid ? `${row.node_sid} ` : ""}${row.node ? `"${row.node}" ` : ""}:${row.port}${row.ip ? ` (${row.ip})` : ""}`
    : "не закреплён";

  if (step === "prompt" && result) {
    return (
      <DialogContent data-testid="prof-env-modal" data-step="prompt" className="sm:max-w-3xl max-h-[92vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle data-testid="prof-env-prompt-title">{`📋 ${result.title}`}</DialogTitle>
          <DialogDescription className="whitespace-pre-line" data-testid="prof-env-prompt-meta">
            {`Сейчас закреплён: ${result.current}${result.target ? `\nВыбран SystemProxy: ${result.target}` : ""}\nАккаунт: ${result.email}`}
          </DialogDescription>
        </DialogHeader>
        <div className="grid min-w-0 gap-3">
          <div className="flex flex-wrap items-center gap-1.5" data-testid="prof-env-badges">
            {result.labels.map((lbl, i) => (
              <span key={result.components[i] ?? lbl}
                className="rounded-md border bg-secondary/70 px-2 py-0.5 text-xs font-semibold text-foreground">
                {lbl}
              </span>
            ))}
          </div>
          <Pre text={result.prompt} testid="prof-env-prompt" mark={result.placeholder} className="max-h-[42vh]" />
          {!result.ready && (
            <div className="text-xs text-slow" data-testid="prof-env-unpinned-hint">
              Профиль не закреплён за SystemProxy — вернитесь в билдер и выберите прокси кнопкой «Выбрать прокси…».
            </div>
          )}
          <p className="text-[13px] text-peach">{result.warning}</p>
        </div>
        <DialogFooter className="flex-row flex-wrap justify-between gap-2">
          <Button type="button" variant="outline" data-testid="prof-env-back"
            onClick={() => { setStep("builder"); setCopied(false); setErr(""); }}>
            ← Назад в билдер
          </Button>
          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" disabled={!result.ready} data-testid="prof-env-copy"
              onClick={() => { void copyText(result.prompt, "Промпт установки окружения"); setCopied(true); }}>
              {copied ? "✓ Промпт скопирован" : "📋 Скопировать промпт"}
            </Button>
            <Button type="button" variant="outline" onClick={close} data-testid="prof-env-close">Закрыть</Button>
          </div>
        </DialogFooter>
      </DialogContent>
    );
  }

  return (
    <DialogContent data-testid="prof-env-modal" data-step="builder" className="sm:max-w-xl max-h-[92vh] overflow-y-auto">
      <DialogHeader>
        <DialogTitle data-testid="prof-env-title">{`⚙ Билдер окружения — {${row.logical}} · ${row.name}`}</DialogTitle>
        <DialogDescription className="whitespace-pre-line" data-testid="prof-env-meta">
          {`Выберите компоненты, которые нужно установить для ${row.sid}.\nSystemProxy: ${curProxyText}${row.email ? `\nАккаунт: ${row.email}` : ""}`}
        </DialogDescription>
      </DialogHeader>
      <div className="grid min-w-0 gap-3">
        {row.port == null && (
          <div className="flex flex-wrap items-center gap-2 rounded-md border bg-muted/40 p-2 text-sm">
            <span className="font-medium">SystemProxy:</span>
            <Button type="button" size="xs" data-testid="prof-env-pick"
              onClick={() => dlg.picker((c) => { setPicked(c); setErr(""); })}>
              🧭 Выбрать прокси…
            </Button>
            <span data-testid="prof-env-choice" className={cn("min-w-0 break-words text-xs", picked ? "text-foreground" : "text-muted-foreground")}>
              {picked ? picked.target : "не выбран (нужен для закрепления)"}
            </span>
          </div>
        )}
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          <span className="text-muted-foreground">Компоненты:</span>
          <Button type="button" size="xs" variant="ghost" data-testid="prof-env-all"
            onClick={() => { setSelected(new Set(ENV_COMPONENTS.map((c) => c.key))); setErr(""); }}>Выбрать все</Button>
          {missingKeys.length > 0 && missingKeys.length < ENV_COMPONENTS.length && (
            <Button type="button" size="xs" variant="ghost" data-testid="prof-env-missing"
              onClick={() => { setSelected(new Set(missingKeys)); setErr(""); }}>Недостающие</Button>
          )}
          <Button type="button" size="xs" variant="ghost" data-testid="prof-env-none"
            onClick={() => { setSelected(new Set()); setErr(""); }}>Снять все</Button>
        </div>
        <div className="grid gap-1.5" role="group" aria-label="Компоненты окружения">
          {ENV_COMPONENTS.map((item) => {
            const checked = selected.has(item.key);
            const st = envStatusLabel(row, item.key);
            return (
              <label key={item.key} data-testid={`prof-env-item-${item.key}`}
                className={cn("flex cursor-pointer items-start gap-2.5 rounded-md border px-3 py-2 transition-colors",
                  checked ? "border-primary/60 bg-primary/5" : "hover:bg-muted/40")}>
                <input type="checkbox" className="mt-0.5 size-4 shrink-0 accent-[var(--primary)]"
                  checked={checked} onChange={() => toggle(item.key)}
                  data-testid={`prof-env-chk-${item.key}`} />
                <span className="min-w-0 flex-1">
                  <span className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-semibold">{item.label}</span>
                    <span className={cn("rounded px-1.5 py-0.5 text-[11px]",
                      st.ok ? "bg-ok/15 text-ok" : "bg-muted text-muted-foreground")}>
                      {st.text}
                    </span>
                  </span>
                  <span className="mt-0.5 block text-xs text-muted-foreground">{item.desc}</span>
                </span>
              </label>
            );
          })}
        </div>
        {orderedSelected.length === 0 && (
          <div className="text-xs text-muted-foreground" data-testid="prof-env-empty-hint">
            Отметьте хотя бы один компонент, чтобы сформировать промпт.
          </div>
        )}
        {err && <div className="text-[13px] whitespace-pre-line text-destructive" data-testid="prof-env-error">{err}</div>}
      </div>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={close} data-testid="prof-env-cancel">Отмена</Button>
        <Button type="button" disabled={orderedSelected.length === 0 || busy} data-testid="prof-env-apply"
          onClick={() => void apply()}>
          {busy ? "Формирование…" : "Применить"}
        </Button>
      </DialogFooter>
    </DialogContent>
  );
}

const PAGE = 6;

/** "Выбор SystemProxy": free System_Proxy nodes; a stopped one is shown but cannot be picked; pages of 6. */
function PickerBody({ title, onPick, close }: { title?: string; onPick: (c: Candidate) => void; close: () => void }) {
  const q = useQuery({ queryKey: [...PROF_KEY, "candidates"], queryFn: api.candidates, staleTime: 0, gcTime: 0 });
  const [sel, setSel] = useState<number | null>(null);
  const [page, setPage] = useState(0);
  const nodes = q.data?.nodes ?? [];
  const pages = Math.max(1, Math.ceil(nodes.length / PAGE));
  const chosen = nodes.find((n) => n.port === sel);
  const pick = (c?: Candidate) => {
    if (!c || !c.running) return;
    close();
    onPick(c);
  };
  return (
    <DialogContent data-testid="prof-picker" className="sm:max-w-md">
      <DialogHeader>
        <DialogTitle className="flex items-center justify-between gap-2">
          <span>🧭 {title ?? "Выбор SystemProxy"}</span>
          {pages > 1 && <span className="text-xs font-normal text-muted-foreground" data-testid="prof-picker-page">Страница {page + 1} / {pages}</span>}
        </DialogTitle>
        <DialogDescription>{q.isError ? errText(q.error) : q.data?.hint ?? "Загрузка..."}</DialogDescription>
      </DialogHeader>
      <div className="grid gap-1" role="radiogroup">
        {nodes.slice(page * PAGE, page * PAGE + PAGE).map((n) => (
          <label key={n.port} data-testid={`prof-picker-${n.port}`} data-running={n.running || undefined}
            onDoubleClick={() => pick(n)}
            className={cn("flex cursor-pointer items-start gap-2 rounded-md border px-2.5 py-1.5", !n.running && "cursor-not-allowed opacity-55",
              sel === n.port && "border-primary/60 bg-primary/5")}>
            <input type="radio" name="prof-pick" className="mt-1 accent-[var(--primary)]" disabled={!n.running} checked={sel === n.port}
              onChange={() => setSel(n.port)} />
            <span className="min-w-0">
              <span className="block text-sm font-semibold">{n.sid ? `${n.sid} · ${n.name}` : n.name}</span>
              <span className="block text-xs text-muted-foreground">
                {[`:${n.port}`, n.running ? "работает" : "остановлен", n.ip, n.country].filter(Boolean).join(" · ")}
              </span>
            </span>
          </label>
        ))}
      </div>
      <DialogFooter className="flex-row flex-wrap justify-between gap-2">
        <Button variant="outline" onClick={close} data-testid="prof-picker-cancel">Отмена</Button>
        <div className="flex gap-1.5">
          {pages > 1 && (
            <>
              <Button variant="secondary" size="icon-sm" disabled={page === 0} onClick={() => setPage((p) => p - 1)} data-testid="prof-picker-prev">◄</Button>
              <Button variant="secondary" size="icon-sm" disabled={page >= pages - 1} onClick={() => setPage((p) => p + 1)} data-testid="prof-picker-next">►</Button>
            </>
          )}
          <Button disabled={!chosen?.running} onClick={() => pick(chosen)} data-testid="prof-picker-ok">Выбрать ►</Button>
        </div>
      </DialogFooter>
    </DialogContent>
  );
}

/** 🗑 Удалить профиль (SPEC 7.10): the prompt for an agent of ANOTHER profile; nothing is deleted here. */
function DeleteBody({ ids, close }: { ids: number[]; close: () => void }) {
  const q = useQuery({ queryKey: [...PROF_KEY, "delete", ids.join(",")], queryFn: () => api.deletePrompt(ids), staleTime: Infinity, gcTime: 0 });
  const [copied, setCopied] = useState(false);
  return (
    <DialogContent data-testid="prof-delete" className="sm:max-w-3xl max-h-[92vh] overflow-y-auto">
      <DialogHeader>
        <DialogTitle className="text-destructive" data-testid="prof-delete-head">{q.data?.head ?? "🗑 Удалить профиль"}</DialogTitle>
        <DialogDescription>
          Окно ничего не удаляет само. Скопируйте промпт и запустите его в Claude Code ДРУГОГО профиля: агент составит опись,
          покажет план и после вашего "да" удалит профиль(и), наборы CLI / GUI / WSL-CLI и все их части с бэкапом.
        </DialogDescription>
      </DialogHeader>
      {q.isError ? <div className="text-sm whitespace-pre-line text-destructive" data-testid="prof-delete-error">{errText(q.error)}</div>
        : <Pre text={q.data?.prompt ?? "Загрузка..."} testid="prof-delete-prompt" />}
      <p className="text-[13px] text-peach">
        Удаляются: профиль в vless2socks, %USERPROFILE%\.claude-N, C:\Vendor-C-Profiles\Cli-Profile-N, лаунчеры и ярлыки набора,
        ключ Claude Code, WSL: claude-gui-N / claude-cli-N и дом /home/&lt;user&gt;/.claude-N. Прокси (SystemProxy) остаётся.
      </p>
      <DialogFooter className="flex-row justify-between">
        <Button variant="destructive" disabled={!q.data} data-testid="prof-delete-copy"
          onClick={() => { if (q.data) { void copyText(q.data.prompt, "Промпт удаления"); setCopied(true); } }}>
          {copied ? "✓ Промпт скопирован" : "📋 Скопировать промпт"}
        </Button>
        <Button variant="outline" onClick={close} data-testid="prof-delete-close">Закрыть</Button>
      </DialogFooter>
    </DialogContent>
  );
}

/** 🧹 Хвосты удалённых профилей (SPEC 23): locked numbers, the log, the cleanup prompt. */
function TailsBody({ close }: { close: () => void }) {
  const qc = useQueryClient();
  const key = [...PROF_KEY, "tails"];
  const q = useQuery({ queryKey: key, queryFn: api.tails, refetchInterval: 3000, gcTime: 0 });
  const [copied, setCopied] = useState(false);
  const t = q.data;
  return (
    <DialogContent data-testid="prof-tails" className="sm:max-w-3xl max-h-[92vh] overflow-y-auto">
      <DialogHeader>
        <DialogTitle>🧹 Хвосты удалённых SystemProfile</DialogTitle>
        <DialogDescription>
          При удалении SystemProfile его части на диске сохраняются в бэкап и удаляются в фоне. Номер остаётся заблокированным,
          пока проверка не найдёт пустоту; то, что удалить не удалось, подробно описано в журнале ниже. Промпт ниже - для
          безопасной очистки таких хвостов моделью.
        </DialogDescription>
      </DialogHeader>
      {q.isError && <div className="text-sm text-destructive">{errText(q.error)}</div>}
      {t && (
        <div className="grid min-w-0 gap-2">
          <div data-testid="prof-tails-status" className={cn("text-sm whitespace-pre-line", t.lines.length ? "" : "text-ok")}>
            {t.lines.length ? t.lines.join("\n") : t.none}
          </div>
          <div>
            <Button size="sm" variant="outline" data-testid="prof-tails-recheck"
              onClick={async () => {
                try { await api.tailsRecheck(); toast.success("Проверка хвостов запущена"); } catch (e) { toast.error(errText(e)); }
                void qc.invalidateQueries({ queryKey: key });
              }}>Проверить снова</Button>
          </div>
          <div className="text-xs font-semibold break-all text-muted-foreground">Журнал хвостов: {t.log_path}</div>
          <Pre text={t.log || "Журнал хвостов пуст."} testid="prof-tails-log" className="max-h-[22vh]" />
          <div className="text-xs font-semibold text-muted-foreground">Промпт для модели (безопасная очистка хвостов):</div>
          <Pre text={t.prompt} testid="prof-tails-prompt" className="max-h-[22vh]" />
        </div>
      )}
      <DialogFooter className="flex-row justify-between">
        <Button variant="outline" onClick={close} data-testid="prof-tails-close">Закрыть</Button>
        <Button disabled={!t?.prompt} data-testid="prof-tails-copy"
          onClick={() => { if (t) { void copyText(t.prompt, "Промпт очистки хвостов"); setCopied(true); } }}>{copied ? "Скопировано ✓" : "Скопировать промпт"}</Button>
      </DialogFooter>
    </DialogContent>
  );
}

/** Progress of a long job (⬆ GUI_WSL update / WSL-Restart): its log until done, then the result. */
function JobBody({ job, close }: { job: JobBrief; close: () => void }) {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: [...PROF_KEY, "job", job.id], queryFn: () => api.job(job.id), gcTime: 0,
    refetchInterval: (qq) => (qq.state.data?.job.done ? false : 1000),
  });
  const j = q.data?.job ?? { ...job, lines: [] };
  useEffect(() => { if (j.done) void qc.invalidateQueries({ queryKey: [...PROF_KEY, "state"] }); }, [j.done, qc]);
  const text = [...j.lines, ...(j.done ? ["", ...j.result] : [])].join("\n");
  return (
    <DialogContent data-testid="prof-job" data-done={j.done || undefined} data-ok={j.ok ?? undefined} className="sm:max-w-2xl">
      <DialogHeader>
        <DialogTitle data-testid="prof-job-title" className={cn(j.done && (j.ok ? "text-ok" : "text-destructive"))}>
          {j.done ? `${j.ok ? "✓" : "✗"} ${j.title.replace(/^⬆ /, "")}: ${j.ok ? "готово" : "ошибка"}` : `${j.title}…`}
        </DialogTitle>
        <DialogDescription>{j.done ? "Задача завершена." : "Выполняется в фоне мода - окно можно закрыть."}</DialogDescription>
      </DialogHeader>
      <Pre text={text || "…"} testid="prof-job-log" />
      <DialogFooter><Button variant="outline" onClick={close} data-testid="prof-job-close">Закрыть</Button></DialogFooter>
    </DialogContent>
  );
}

function downloadBase64File(filename: string, dataB64: string) {
  const bin = atob(dataB64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
  const blob = new Blob([bytes], { type: "application/octet-stream" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("Не удалось прочитать файл"));
    reader.onload = () => {
      const buf = reader.result as ArrayBuffer;
      const bytes = new Uint8Array(buf);
      let bin = "";
      for (let i = 0; i < bytes.length; i += 1) bin += String.fromCharCode(bytes[i]);
      resolve(btoa(bin));
    };
    reader.readAsArrayBuffer(file);
  });
}

function BackupExportBody({ close }: { close: () => void }) {
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const submit = async () => {
    if (busy) return;
    setBusy(true);
    setErr("");
    try {
      const res = await api.backupExport(password);
      downloadBase64File(res.filename, res.data_b64);
      toast.success(
        `Экспортировано профилей: ${res.profiles_count} (${res.encrypted ? "V2SBAK1 шифрование" : "JSON без пароля"})`
      );
      close();
    } catch (e) {
      setErr(errText(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <DialogContent data-testid="prof-backup-export-dlg">
      <DialogHeader>
        <DialogTitle>Экспорт профилей (.v2sprof)</DialogTitle>
        <DialogDescription>
          Переносимый бэкап профилей для vless2socks и vless2socksLite. Секреты, токены и ссылки прокси не экспортируются (Zero-Export).
        </DialogDescription>
      </DialogHeader>
      <form onSubmit={(e) => { e.preventDefault(); void submit(); }} className="grid gap-3">
        <div className="grid gap-1">
          <label className="text-xs font-medium text-muted-foreground" htmlFor="prof-bkp-exp-pwd">
            Пароль шифрования (необязательно — оставьте пустым для обычного JSON)
          </label>
          <Input id="prof-bkp-exp-pwd" type="password" value={password} placeholder="Без пароля"
            onChange={(e) => { setPassword(e.target.value); setErr(""); }} data-testid="prof-backup-export-password" />
        </div>
        {err && <div className="text-[13px] whitespace-pre-line text-destructive" data-testid="prof-backup-export-error">{err}</div>}
        <DialogFooter>
          <Button type="button" variant="outline" onClick={close} data-testid="prof-backup-export-cancel">Отмена</Button>
          <Button type="submit" disabled={busy} data-testid="prof-backup-export-submit">
            {busy ? "Экспорт…" : "Скачать .v2sprof"}
          </Button>
        </DialogFooter>
      </form>
    </DialogContent>
  );
}

function BackupImportBody({ close }: { close: () => void }) {
  const qc = useQueryClient();
  const [file, setFile] = useState<File | null>(null);
  const [mode, setMode] = useState<"merge" | "replace">("merge");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [result, setResult] = useState<ProfilesBackupImportResult | null>(null);

  const submit = async () => {
    if (busy) return;
    if (!file) {
      setErr("Выберите файл .v2sprof");
      return;
    }
    setBusy(true);
    setErr("");
    try {
      const data_b64 = await fileToBase64(file);
      const res = await api.backupImport({ data_b64, password, mode });
      setResult(res);
      void qc.invalidateQueries({ queryKey: [...PROF_KEY, "state"] });
      toast.success(`Импорт завершён: добавлено ${res.imported}, пропущено ${res.skipped}`);
    } catch (e) {
      setErr(errText(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <DialogContent data-testid="prof-backup-import-dlg" className="sm:max-w-lg">
      <DialogHeader>
        <DialogTitle>Импорт профилей (.v2sprof)</DialogTitle>
        <DialogDescription>
          Совместим с бэкапами из vless2socks и vless2socksLite. Перед изменением автоматически сохраняется резервная копия system_profiles.pre_import.json.
        </DialogDescription>
      </DialogHeader>
      {result ? (
        <div className="grid gap-2 text-sm" data-testid="prof-backup-import-result">
          <div className="rounded-md border bg-muted/40 p-2.5 text-xs">
            <div>Источник: <b>{result.source_app || "неизвестно"}</b></div>
            <div>Импортировано: <b>{result.imported}</b> · Пропущено: <b>{result.skipped}</b> · Заменено: <b>{result.replaced}</b></div>
            {result.unbound_proxies.length > 0 && (
              <div className="mt-1 text-amber-600 dark:text-amber-400">
                Профили без найденного прокси на этом хосте: {result.unbound_proxies.map((id) => `Profile-${id}`).join(", ")}
              </div>
            )}
          </div>
          {result.warnings.length > 0 && (
            <Pre text={result.warnings.join("\n")} testid="prof-backup-import-warnings" className="max-h-[26vh]" />
          )}
          <DialogFooter>
            <Button onClick={close} data-testid="prof-backup-import-done">Готово</Button>
          </DialogFooter>
        </div>
      ) : (
        <form onSubmit={(e) => { e.preventDefault(); void submit(); }} className="grid gap-3">
          <div className="grid gap-1">
            <label className="text-xs font-medium text-muted-foreground" htmlFor="prof-bkp-imp-file">Файл бэкапа (.v2sprof)</label>
            <Input id="prof-bkp-imp-file" type="file" accept=".v2sprof,.json"
              onChange={(e) => { setFile(e.target.files?.[0] ?? null); setErr(""); }}
              data-testid="prof-backup-import-file" />
          </div>
          <div className="flex items-center gap-2">
            <Button type="button" size="xs" variant={mode === "merge" ? "secondary" : "outline"}
              onClick={() => setMode("merge")} data-testid="prof-backup-import-mode-merge">Объединить (merge)</Button>
            <Button type="button" size="xs" variant={mode === "replace" ? "destructive" : "outline"}
              onClick={() => setMode("replace")} data-testid="prof-backup-import-mode-replace">Заменить (replace)</Button>
          </div>
          <div className="grid gap-1">
            <label className="text-xs font-medium text-muted-foreground" htmlFor="prof-bkp-imp-pwd">
              Пароль (только если файл зашифрован V2SBAK1)
            </label>
            <Input id="prof-bkp-imp-pwd" type="password" value={password} placeholder="Оставьте пустым для обычного JSON"
              onChange={(e) => { setPassword(e.target.value); setErr(""); }} data-testid="prof-backup-import-password" />
          </div>
          {err && <div className="text-[13px] whitespace-pre-line text-destructive" data-testid="prof-backup-import-error">{err}</div>}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={close} data-testid="prof-backup-import-cancel">Отмена</Button>
            <Button type="submit" disabled={busy || !file} data-testid="prof-backup-import-submit">
              {busy ? "Импорт…" : "Импортировать"}
            </Button>
          </DialogFooter>
        </form>
      )}
    </DialogContent>
  );
}
