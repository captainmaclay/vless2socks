/** Tab "WSL-изоляция": status of WSL / the kernel jail / the proxy socket, apply / audit / remove (background jobs
 * of the host, one at a time) and their journal (SSE wsl_log / wsl_done + polling while a job runs). */
import { useCallback, useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Crosshair, FlaskConical, Globe, Loader2, RefreshCw, Rocket, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { errText, mdel, mget, mpost, useMainEvent } from "../api";
import { Card, Field, PageHead, StatusText, store, type Mood } from "../backup/ui";

interface Job { id: string; action: string; state: "running" | "done"; ok: boolean | null; result: any; started: number; finished: number | null; port: number | null } // eslint-disable-line @typescript-eslint/no-explicit-any
interface Status {
  module: boolean | null; installed: boolean | null; distro: string; kernel_isolation: boolean | null;
  port: { port: number; ok: boolean; latency_ms: number } | null; dns_protected: boolean | null; direct_leak: boolean | null;
  verdict: string; checked_at: number | null; busy: Job | null; job: string | null;
}
interface Line { seq: number; ts: string; job: string; level: string; msg: string }
interface LogReply { seq: number; epoch?: string; lines: Line[]; jobs: Job[]; busy: string | null }

const PORT_KEY = "v2s.webui.wsl.port";
const ACTION: Record<string, string> = { apply: "применение изоляции", audit: "аудит", remove: "снятие изоляции", status: "проверка статуса" };

function statusText(s?: Status, checking?: boolean): [string, Mood] {
  if (!s || (s.checked_at == null && s.module == null)) return checking ? ["Проверка...", "busy"] : ["Не проверялся", "muted"];
  if (s.module === false) return ["Модуль не найден", "bad"];
  if (s.installed === false) return ["Не установлен", "bad"];
  return [`OK (${s.distro || "?"})`, "ok"];
}
function kernelText(s?: Status, checking?: boolean): [string, Mood] {
  if (!s || s.kernel_isolation == null) {
    if (s?.installed === false || s?.module === false) return ["Н/Д", "muted"];
    return checking ? ["Проверка...", "busy"] : ["—", "muted"];
  }
  return s.kernel_isolation ? ["🟢 Активна (nftables)", "ok"] : ["⚪ Отключена (Direct IP)", "muted"];
}

export default function WslTab() {
  const qc = useQueryClient();
  const [port, setPort] = useState(() => store.get(PORT_KEY) || "1015");
  const portNum = /^\d+$/.test(port.trim()) && +port >= 1 && +port <= 65535 ? +port : null;
  const st = useQuery({
    queryKey: ["main", "wsl", "status", portNum],
    queryFn: () => mget<Status>(`/wsl/status${portNum ? `?port=${portNum}` : ""}`),
  });
  const [lines, setLines] = useState<Line[]>([]);
  const seqRef = useRef(0);
  const notified = useRef<Set<string>>(new Set());
  const [busy, setBusy] = useState<Job | null>(null);
  const [removeOpen, setRemoveOpen] = useState(false);
  const autoRef = useRef(false);
  const logRef = useRef<HTMLDivElement>(null);

  useEffect(() => { store.set(PORT_KEY, port); }, [port]);

  const addLines = useCallback((ls: Line[]) => {
    if (!ls.length) return;
    setLines((cur) => {
      const have = new Set(cur.map((l) => l.seq));
      const add = ls.filter((l) => !have.has(l.seq));
      if (!add.length) return cur;
      return [...cur, ...add].sort((a, b) => a.seq - b.seq).slice(-1000);
    });
    seqRef.current = Math.max(seqRef.current, ...ls.map((l) => l.seq));
  }, []);

  const refetchStatus = useCallback(() => { void qc.invalidateQueries({ queryKey: ["main", "wsl", "status"] }); }, [qc]);

  const onDone = useCallback((j: { job?: string; id?: string; action?: string; ok?: boolean | null; result?: any }) => { // eslint-disable-line @typescript-eslint/no-explicit-any
    const id = j.job ?? j.id ?? "";
    if (!id || notified.current.has(id)) return;
    notified.current.add(id);
    setBusy((b) => (b && b.id === id ? null : b));
    refetchStatus();
    if (j.action === "apply") {
      if (j.ok) toast.success("Правила сетевой изоляции WSL2 успешно применены!");
      else toast.error("Ошибка применения правил изоляции.");
    } else if (j.action === "remove") {
      if (j.ok) toast.success("Сетевая изоляция WSL2 снята. Прямой доступ к интернету восстановлен.");
      else toast.error("Ошибка при удалении правил.");
    } else if (j.action === "audit") {
      const v = String(j.result?.verdict || "").toUpperCase();
      toast(j.ok ? `Аудит завершён${v ? `: ${v}` : ""}` : "Аудит не выполнен");
    }
  }, [refetchStatus]);

  // initial journal + the jobs that already ended are history (no toasts for them)
  useEffect(() => {
    let live = true;
    void mget<LogReply>("/wsl/log").then((d) => {
      if (!live) return;
      d.jobs.filter((j) => j.state === "done").forEach((j) => notified.current.add(j.id));
      addLines(d.lines);
      seqRef.current = Math.max(seqRef.current, d.seq);
      const b = d.jobs.find((j) => j.id === d.busy);
      if (b) setBusy(b);
    }).catch(() => {});
    return () => { live = false; };
  }, [addLines]);

  useMainEvent("wsl_log", (l: Line) => addLines([l]));
  useMainEvent("wsl_done", (d) => onDone(d));

  // the status job of the host / an already running job
  useEffect(() => {
    const b = st.data?.busy;
    if (b && b.state === "running") setBusy((cur) => cur ?? b);
  }, [st.data?.busy]);

  // fallback polling while a job runs (SSE may be late or absent)
  useEffect(() => {
    if (!busy) return;
    const t = setInterval(() => {
      void mget<LogReply>(`/wsl/log?since=${seqRef.current}`).then((d) => {
        if (d.seq < seqRef.current) seqRef.current = 0;
        addLines(d.lines);
        const j = d.jobs.find((x) => x.id === busy.id);
        if (!j || j.state === "done") onDone(j ?? { id: busy.id, action: busy.action, ok: null });
      }).catch(() => {});
    }, 800);
    return () => clearInterval(t);
  }, [busy, addLines, onDone]);

  // first open in this host session: check the status once (Tk does it when the tab is built)
  useEffect(() => {
    if (autoRef.current || !st.data) return;
    autoRef.current = true;
    if (st.data.checked_at == null && !st.data.busy) void start("status");
  }, [st.data]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const el = logRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [lines.length]);

  async function start(action: "status" | "apply" | "audit" | "remove", fullClean = false) {
    if (action !== "status" && !portNum) { toast.error("Некорректный номер порта."); return; }
    try {
      let r: { job: string | null; action?: string };
      if (action === "status") {
        const s = await mget<Status>(`/wsl/status?refresh=1${portNum ? `&port=${portNum}` : ""}`);
        r = { job: s.job, action: "status" };
        qc.setQueryData(["main", "wsl", "status", portNum], s);
      } else if (action === "remove") {
        r = await mpost("/wsl/remove", { confirm: true, full_clean: fullClean, port: portNum });
      } else {
        r = await mpost(`/wsl/${action}`, { port: portNum });
      }
      if (r.job) setBusy({ id: r.job, action, state: "running", ok: null, result: null, started: Date.now() / 1000, finished: null, port: portNum });
    } catch (e) {
      toast.error(errText(e));
    }
  }

  const pickPort = async () => {
    try {
      const r = await mget<{ port: number; name: string; found: boolean }>("/wsl/active_port");
      setPort(String(r.port));
      if (r.found) toast(`Выбран активный порт SOCKS5 ${r.port} (${r.name})`);
      else toast("Нет активных запущенных прокси. Используется порт по умолчанию: 1015.");
    } catch (e) {
      toast.error(errText(e));
    }
  };

  const clearLog = async () => {
    try {
      await mdel("/wsl/log");
      setLines([]);
    } catch (e) {
      toast.error(errText(e));
    }
  };

  const s = st.data;
  const checking = busy?.action === "status" || s?.busy?.action === "status";
  const [stT, stM] = statusText(s, checking);
  const [kT, kM] = kernelText(s, checking);
  const p = s?.port;
  const isBusy = !!busy;

  return (
    <div className="mx-auto max-w-[980px] space-y-4 p-4 sm:p-6" data-testid="wsl-tab">
      <PageHead title="Сетевая изоляция WSL2 (Ограничение на сокет 1015)"
        sub="Сетевая тюрьма ядра Linux (nftables): изоляция исходящего трафика WSL2 на сокет прокси без утечек DNS" />

      <Card testid="wsl-card" tone="info" title="Состояние и параметры сетевого контура"
        right={busy && (
          <span className="flex items-center gap-1.5 text-[12.5px] text-slow" data-testid="wsl-busy" data-action={busy.action}>
            <Loader2 className="size-3.5 animate-spin" />выполняется: {ACTION[busy.action] ?? busy.action}
          </span>
        )}>
        <div className="grid gap-x-6 gap-y-3 sm:grid-cols-2">
          <Field label="Статус WSL:"><StatusText testid="wsl-status" mood={stM}>{stT}</StatusText></Field>
          <Field label="Тюрьма ядра Linux:"><StatusText testid="wsl-kernel" mood={kM}>{kT}</StatusText></Field>
          <Field label="Порт SOCKS5 прокси:">
            <Input data-testid="wsl-port" value={port} onChange={(e) => setPort(e.target.value)} inputMode="numeric"
              className={cn("h-8 w-24 font-mono", !portNum && "border-dead")} aria-invalid={!portNum} />
            <Button size="xs" variant="outline" data-testid="wsl-pick-port" onClick={() => void pickPort()}><Crosshair />Взять активный порт прокси</Button>
          </Field>
          <Field label="Доступность сокета:">
            <StatusText testid="wsl-port-status" mood={!p ? "muted" : p.ok ? "ok" : "bad"}>
              {!portNum ? "Некорректный порт" : !p ? "—" : p.ok ? `🟢 Доступен (${p.latency_ms} ms)` : "🔴 Закрыт (Offline)"}
            </StatusText>
          </Field>
          <Field label="Делегирование DNS:">
            <StatusText testid="wsl-dns" mood={s?.dns_protected == null ? "muted" : s.dns_protected ? "ok" : "warn"}>
              {s?.dns_protected == null ? "—" : s.dns_protected ? "🟢 Защищен (socks5h)" : "⚠ Не защищен"}
            </StatusText>
          </Field>
          <Field label="Утечка прямого IP:">
            <StatusText testid="wsl-leak" mood={s?.direct_leak == null ? "muted" : s.direct_leak ? "bad" : "ok"}>
              {s?.direct_leak == null ? "—" : s.direct_leak ? "✕ ОБНАРУЖЕНА УТЕЧКА!" : "🛡️ Заблокировано (Zero Leaks)"}
            </StatusText>
          </Field>
        </div>
      </Card>

      <div className="flex flex-wrap gap-2" data-testid="wsl-actions">
        <Button variant="success" data-testid="wsl-apply" disabled={isBusy || !portNum} onClick={() => void start("apply")}><Rocket />Применить изоляцию</Button>
        <Button variant="outline" className="text-primary" data-testid="wsl-audit" disabled={isBusy || !portNum} onClick={() => void start("audit")}><FlaskConical />Провести аудит и тест утечек</Button>
        <Button variant="destructive" data-testid="wsl-remove" disabled={isBusy} onClick={() => setRemoveOpen(true)}><Globe />Снять изоляцию (Direct IP)</Button>
        <Button variant="secondary" data-testid="wsl-refresh" disabled={isBusy} onClick={() => void start("status")}><RefreshCw className={checking ? "animate-spin" : ""} />Обновить статус</Button>
      </div>

      <Card title="Журнал аудита изоляции и сетевых проверок:" testid="wsl-log-card"
        right={<Button size="xs" variant="ghost" data-testid="wsl-log-clear" onClick={() => void clearLog()}><Trash2 />Очистить журнал</Button>}>
        <div ref={logRef} data-testid="wsl-log"
          className="h-[300px] overflow-auto rounded-md border bg-[#11111b] p-2 font-mono text-[12px] leading-[1.55] text-[#cdd6f4] max-sm:h-[240px]">
          {lines.length === 0 && <div className="text-[#6c7086]" data-testid="wsl-log-empty">Журнал пуст. Здесь появятся шаги применения, аудита и снятия изоляции.</div>}
          {lines.map((l) => (
            <div key={l.seq} data-testid="wsl-log-line" data-level={l.level} className="break-words whitespace-pre-wrap">
              <span className="text-[#6c7086]">{l.ts} </span>
              <span className={cn(
                l.level === "SUCCESS" && "text-[#a6e3a1]", l.level === "ERROR" && "text-[#f38ba8]", l.level === "WARN" && "text-[#f9e2af]",
                l.level === "STEP" && "text-[#89b4fa]", l.level === "TIMESTAMP" && "text-[#7f849c]",
              )}>[{l.level.padEnd(7)}] {l.msg}</span>
            </div>
          ))}
        </div>
      </Card>

      <RemoveDialog open={removeOpen} onClose={() => setRemoveOpen(false)}
        onOk={(full) => { setRemoveOpen(false); void start("remove", full); }} />
    </div>
  );
}

function RemoveDialog({ open, onClose, onOk }: { open: boolean; onClose: () => void; onOk: (full: boolean) => void }) {
  const [full, setFull] = useState(false);
  useEffect(() => { if (open) setFull(false); }, [open]);
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent data-testid="wsl-remove-dialog" className="sm:max-w-[500px]">
        <DialogHeader>
          <DialogTitle>Снять изоляцию WSL2</DialogTitle>
          <DialogDescription>
            Вы уверены, что хотите снять сетевую изоляцию WSL2? Подсистема Linux получит прямой доступ в сеть.
          </DialogDescription>
        </DialogHeader>
        <label className="flex cursor-pointer items-start gap-2 rounded-md border p-3 text-[13px]">
          <input type="checkbox" data-testid="wsl-remove-full" checked={full} onChange={(e) => setFull(e.target.checked)} className="mt-0.5 size-4 accent-[var(--dead)]" />
          <span>
            <b>Полная очистка</b>
            <span className="block text-[12px] text-muted-foreground">
              Удалить и автозагрузку: /etc/nftables.conf, /usr/local/bin/herdr_boot_isolation.sh и строку в /etc/wsl.conf.
              Без неё изоляция вернётся после перезапуска WSL.
            </span>
          </span>
        </label>
        <DialogFooter>
          <Button variant="ghost" onClick={onClose}>Отмена</Button>
          <Button variant="destructive" data-testid="wsl-remove-confirm" onClick={() => onOk(full)}><Globe />Снять изоляцию</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
