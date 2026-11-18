/** Tab "Обновление": installed / latest version, check (GitHub through the host), "Обновить версию" - a danger op:
 * from the source tree it only gives the release page, the .exe downloads, swaps itself and restarts the host. */
import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowUpCircle, ExternalLink, Loader2, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { errText, mget, mpost, useMainEvent } from "../api";
import { Card, PageHead } from "../backup/ui";

type Phase = "not_checked" | "checking" | "up_to_date" | "available" | "error" | "downloading" | "failed" | "restarting";
export interface UpdateState {
  current: string; latest: { version: string; tag: string; page_url: string; notes: string } | null; available: boolean;
  checked_at: number | null; checking: boolean; downloading: boolean; pct: number; phase: Phase; status_text: string;
  error: string; frozen: boolean; mock?: boolean;
}

const K = ["main", "update"] as const;
type BV = "ok" | "slow" | "dead" | "outline" | "default";
const BADGE: Record<Phase, [BV, string]> = {
  not_checked: ["outline", "не проверялось"], checking: ["slow", "проверка"], up_to_date: ["ok", "актуально"],
  available: ["default", "есть обновление"], error: ["dead", "ошибка"], downloading: ["slow", "скачивание"],
  failed: ["dead", "сбой"], restarting: ["slow", "перезапуск"],
};

function phaseText(s: UpdateState): string {
  switch (s.phase) {
    case "not_checked": return "Ещё не проверялось.";
    case "checking": return "Проверяю GitHub…";
    case "up_to_date": return "У вас последняя версия.";
    case "available": return `Вышла версия ${s.latest?.version ?? "?"}.`;
    case "error": return `Проверка не удалась: ${s.error}`;
    case "downloading": return `Скачиваю новую версию… ${s.pct}%`;
    case "failed": return `Обновить не удалось: ${s.error}`;
    case "restarting": return "Скачано. Перезапускаю в новой версии…";
    default: return s.status_text;
  }
}

const hhmm = (t: number | null) => (t ? new Date(t * 1000).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" }) : "—");

export default function UpdateTab() {
  const qc = useQueryClient();
  const st = useQuery({
    queryKey: [...K],
    queryFn: () => mget<UpdateState>("/update"),
    refetchInterval: (q) => (q.state.data && (q.state.data.checking || q.state.data.downloading) ? 1000 : false),
  });
  useMainEvent("update", (d: UpdateState) => { if (d && d.phase) qc.setQueryData([...K], d); });
  const [confirm, setConfirm] = useState(false);
  const [openUrl, setOpenUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [notes, setNotes] = useState(false);
  const s = st.data;
  useEffect(() => { if (s?.phase === "checking") setOpenUrl(""); }, [s?.phase]);

  const check = async () => {
    setBusy(true);
    try {
      const r = await mpost<UpdateState & { started: boolean }>("/update/check");
      qc.setQueryData([...K], r);
    } catch (e) {
      toast.error(errText(e));
    } finally {
      setBusy(false);
    }
  };
  const start = async () => {
    setConfirm(false);
    setBusy(true);
    try {
      const r = await mpost<{ frozen: boolean; open_url?: string; version?: string }>("/update/start", { confirm: true });
      if (!r.frozen && r.open_url) {
        setOpenUrl(r.open_url);                       // a link to click: no automatic browser / network
      } else {
        toast(`Скачиваю версию ${r.version ?? ""}… после загрузки vless2socks перезапустится`);
      }
      void qc.invalidateQueries({ queryKey: [...K] });
    } catch (e) {
      toast.error(errText(e));
    } finally {
      setBusy(false);
    }
  };

  const [bv, bt]: [BV, string] = s ? BADGE[s.phase] ?? ["outline", s.phase] : ["outline", ""];
  const canStart = !!s?.available && !s.downloading;
  return (
    <div className="mx-auto max-w-[980px] space-y-4 p-4 sm:p-6" data-testid="upd-tab">
      <PageHead title="Обновление"
        sub="vless2socks раз в 15 минут проверяет GitHub Releases на новый .exe. Когда он вышел, здесь и в шапке появляется кнопка «Обновить версию»." />
      {st.isError && <div className="rounded-md border border-dead/40 p-3 text-sm text-dead" data-testid="upd-error">{errText(st.error)}</div>}
      {s && (
        <Card testid="upd-card" title={<span className="flex items-center gap-2">Версия
          <span data-testid="upd-phase" data-phase={s.phase}><Badge variant={bv}>{bt}</Badge></span></span>}
          right={canStart ? (
            <Button data-testid="upd-start" disabled={busy} onClick={() => setConfirm(true)}
              className="bg-[#8b5cf6] text-white hover:bg-[#7c3aed]"><ArrowUpCircle />Обновить версию</Button>
          ) : (
            <Button variant="secondary" data-testid="upd-check" disabled={busy || s.checking || s.downloading} onClick={() => void check()}>
              {s.checking ? <Loader2 className="animate-spin" /> : <RefreshCw />}Проверить обновления
            </Button>
          )}>
          <div className="space-y-1.5 text-[13.5px]">
            <div className="font-semibold" data-testid="upd-current">Установлена версия: {s.current}</div>
            <div data-testid="upd-latest">Последний релиз: {s.latest?.version ?? "—"} (проверено в {hhmm(s.checked_at)})</div>
            <div className={s.phase === "error" || s.phase === "failed" ? "text-dead" : s.phase === "available" ? "text-primary" : "text-muted-foreground"}
              data-testid="upd-status">{phaseText(s)}</div>
            {(s.phase === "downloading" || s.phase === "restarting") && (
              <div className="mt-2 h-2 w-full max-w-[420px] overflow-hidden rounded-full bg-muted" data-testid="upd-progress" data-pct={s.pct}>
                <div className="h-full bg-primary transition-[width]" style={{ width: `${s.phase === "restarting" ? 100 : s.pct}%` }} />
              </div>
            )}
            {canStart && s.latest && (
              <div className="flex flex-wrap items-center gap-3 pt-1 text-[12.5px]">
                <a href={s.latest.page_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-primary underline-offset-2 hover:underline" data-testid="upd-page">
                  <ExternalLink className="size-3.5" />Страница релиза {s.latest.tag}
                </a>
                <Button size="xs" variant="ghost" data-testid="upd-check" disabled={busy || s.checking} onClick={() => void check()}>
                  <RefreshCw />Проверить ещё раз
                </Button>
                {s.latest.notes && <Button size="xs" variant="ghost" data-testid="upd-notes-toggle" onClick={() => setNotes((v) => !v)}>{notes ? "Скрыть заметки" : "Заметки к релизу"}</Button>}
              </div>
            )}
            {notes && s.latest?.notes && (
              <pre className="mt-1 max-h-60 overflow-auto rounded-md border bg-muted/40 p-2 text-[12px] whitespace-pre-wrap" data-testid="upd-notes">{s.latest.notes}</pre>
            )}
            {openUrl && (
              <div className="mt-2 rounded-md border border-primary/40 bg-primary/5 p-3 text-[13px]" data-testid="upd-open-url">
                Эта копия запущена из исходного кода: обновите её через git pull или скачайте релиз:{" "}
                <a href={openUrl} target="_blank" rel="noreferrer" className="break-all text-primary underline">{openUrl}</a>
              </div>
            )}
            {s.mock && <div className="pt-1 text-[11.5px] text-muted-foreground" data-testid="upd-mock">песочница: GitHub не запрашивается, ничего не скачивается</div>}
          </div>
        </Card>
      )}

      <Dialog open={confirm} onOpenChange={setConfirm}>
        <DialogContent data-testid="upd-confirm-dialog" className="sm:max-w-[500px]">
          <DialogHeader>
            <DialogTitle>Обновить до версии {s?.latest?.version}?</DialogTitle>
            <DialogDescription className="whitespace-pre-line">
              {s?.frozen
                ? "Новый vless2socks.exe будет скачан и проверен, программа закроется (прокси остановятся) и запустится уже в новой версии. Старый файл сохранится как vless2socks.exe.old."
                : "Эта копия запущена из исходного кода, заменять .exe некому: обновите её через git pull или скачайте релиз.\n\nОткрыть страницу релиза?"}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="ghost" onClick={() => setConfirm(false)}>Отмена</Button>
            <Button data-testid="upd-confirm" onClick={() => void start()} className="bg-[#8b5cf6] text-white hover:bg-[#7c3aed]">
              {s?.frozen ? "Скачать и перезапустить" : "Да, к странице релиза"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
