/** "Моды -> Приложения" (#/mods/apps[/<app sys>] | #/mods/apps/chain/<cid>): the web view of the mod «Приложения»
 * (TUN для приложений, mods/apps/apps_console.py) built into the main window: the Watcher and the TUN, the rights
 * (scheduler task), the instances with their programs and subgroups (fallback in order), the chain of an application,
 * the journal. #/mods/apps/<sys> lights the program up (FOCUS of the host); .../chain/<cid> - the page "+ App.exe". */
import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Plus, RefreshCw, ScrollText, Settings2, ShieldCheck } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Switch } from "@/components/ui/switch";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { errText } from "../../api";
import { type ModInfo } from "../api";
import { ModStatus } from "../ModPage";
import { act, api, bindQc, refresh, taskText, tunLines, useAppsEvents, useAppsState, useAppsUi, type AppsState } from "./api";
import { CappsPage } from "./CappsPage";
import { AppsDialogs, ask } from "./dialogs";
import { InstanceCard } from "./Instance";

const FOCUS_MS = 4000;

export function AppsSection({ m, sub }: { m: ModInfo; sub: string[] }) {
  const qc = useQueryClient();
  bindQc(qc);
  useAppsEvents();
  const q = useAppsState();
  const [lit, setLit] = useState("");
  const focus = sub[0] && sub[0] !== "chain" ? sub[0] : "";
  useEffect(() => {
    if (!focus) return;
    setLit(focus);
    const t = window.setTimeout(() => setLit((x) => (x === focus ? "" : x)), FOCUS_MS);
    return () => window.clearTimeout(t);
  }, [focus]);

  return (
    <div className="min-h-0 flex-1 overflow-auto" data-testid="mods-section-apps">
      <div className="mx-auto flex max-w-[980px] flex-col gap-3 p-3 sm:p-4">
        {q.isLoading ? <div className="p-6 text-muted-foreground">Загрузка…</div>
          : q.isError ? <div className="p-6 text-destructive" data-testid="apps-error">{errText(q.error)}</div>
          : q.data && (sub[0] === "chain" && sub[1]
            ? <CappsPage cid={sub[1]} />
            : <Main st={q.data} m={m} lit={lit} />)}
      </div>
      <AppsDialogs />
    </div>
  );
}

function Main({ st, m, lit }: { st: AppsState; m: ModInfo; lit: string }) {
  return (
    <>
      <div data-testid={`mod-page-${m.id}`}><Header st={st} m={m} /></div>
      {!st.instances.length && (
        <div className="rounded-xl border border-dashed p-4 text-sm text-muted-foreground" data-testid="apps-empty">
          Приложений пока нет. Нажмите «+ Приложение», затем «+ программа».
        </div>
      )}
      {st.instances.map((inst) => <InstanceCard key={inst.id} inst={inst} st={st} lit={lit} />)}
      <div>
        <Button variant="success" onClick={() => void act("instance_add")} data-testid="apps-add-instance"><Plus />Приложение</Button>
      </div>
      <Journal />
    </>
  );
}

function Header({ st, m }: { st: AppsState; m: ModInfo }) {
  const rt = st.runtime;
  const on = st.watcher;
  const tun = tunLines(rt.snapshot, on);
  const [ttext, ttone] = taskText(rt.available ? rt.task : undefined);
  const stale = !!(rt.code_stale ?? m.code_stale);
  const status = rt.status?.at(-1)?.text;
  const setJournal = useAppsUi((s) => s.setJournal);
  const hostUp = rt.available ? (rt.host ?? st.host_up) : st.host_up;

  const toggleWatcher = async () => {
    if (!on && rt.available && (rt.task === "missing" || rt.task === "outdated")) {
      if (await ask("Приложения", "Установить задачу, чтобы TUN поднимался без окон UAC?\n\nОкно UAC появится один раз - сейчас. Без задачи UAC будет спрашивать при каждом подъёме TUN.", "Установить"))
        await act("task", { do: "install" });
    }
    await act("watcher", { on: !on });
  };
  const removeTask = async () => {
    if (await ask("Приложения", "Удалить задачу планировщика?\n\nПосле этого каждый подъём TUN будет спрашивать UAC.", "Удалить", true))
      await act("task", { do: "remove" });
  };
  const update = async () => {
    if (await ask("Обновить сейчас", "Обновить мод «Приложения» сейчас?\n\nTUN приложений переподнимется: соединения программ прервутся на несколько секунд.", "Обновить"))
      await act("update");
  };
  return (
    <section className="rounded-xl border bg-card p-3 shadow-xs" data-testid="apps-header">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-[15px] font-semibold"><span aria-hidden>{m.icon || "📦"}</span> <span data-testid="mod-title">{m.title}</span></h2>
        <Tip text={hostUp ? "vless2socks отвечает" : "vless2socks не отвечает - список прокси недоступен"}>
          <span className={cn("size-2 rounded-full", hostUp ? "bg-ok" : "bg-muted-foreground/40")} data-testid="apps-link" data-up={hostUp || undefined} />
        </Tip>
        {st.mode === "sandbox" && <Badge variant="slow" data-testid="apps-mode">песочница</Badge>}
        <div className="ml-auto flex flex-wrap items-center gap-1">
          <Tip text="Перечитать данные"><Button size="icon-xs" variant="ghost" onClick={() => void refresh()} data-testid="apps-refresh" aria-label="Обновить"><RefreshCw /></Button></Tip>
          <Button size="xs" variant="ghost" onClick={() => setJournal(true)} data-testid="apps-journal-open"><ScrollText />Журнал</Button>
          <AppsGear st={st} />
        </div>
      </div>
      <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-muted-foreground">
        <span className="min-w-0 flex-1 basis-[260px] line-clamp-2" data-testid="mod-about" title={m.about}>{m.about}</span>
        <span data-testid="mod-version">Версия {m.version}</span>
        <ModStatus m={m} />
      </div>
      <div className="mt-2 flex flex-wrap items-start gap-3">
        <Tip text="Нажата - TUN поднят для инстансов с флагом «Автоподъём» и переподнимается сам; отжата - TUN выключен">
          <button type="button" onClick={() => void toggleWatcher()} aria-pressed={on} data-testid="apps-watcher" data-on={on || undefined}
            className={cn("shrink-0 rounded-md border-2 px-3 py-1.5 text-[13px] font-bold transition-colors",
              on ? "border-ok/50 bg-ok/15 text-ok shadow-inner" : "border-border bg-secondary text-muted-foreground shadow-xs hover:bg-accent")}>
            Watcher: {on ? "вкл" : "выкл"}
          </button>
        </Tip>
        <div className="min-w-0 flex-1">
          <div className={cn("text-[14px] font-semibold", tun.tone === "ok" ? "text-ok" : tun.tone === "slow" ? "text-slow" : tun.tone === "dead" ? "text-dead" : "text-muted-foreground")}
            data-testid="apps-tun" data-tun={rt.snapshot?.tun ?? "unknown"}>{rt.available ? tun.line : "TUN: нет данных"}</div>
          <div className={cn("text-[12px] break-words", rt.snapshot?.net_wait && on ? "text-slow" : rt.snapshot?.error && on ? "text-dead" : "text-muted-foreground")} data-testid="apps-tun-info">
            {rt.available ? tun.info : rt.text}
          </div>
        </div>
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 border-t pt-2" data-testid="apps-rights">
        <span className="flex items-center gap-1 text-[13px] font-semibold text-muted-foreground"><ShieldCheck className="size-4" />Права:</span>
        <span className={cn("min-w-0 flex-1 basis-[220px] text-[12px]", ttone === "ok" ? "text-ok" : ttone === "slow" ? "text-slow" : "text-muted-foreground")} data-testid="apps-task" data-task={rt.task ?? "unknown"}>
          {rt.available ? ttext : "состояние задачи доступно, когда мод запущен"}
        </span>
        {rt.available && (
          <span className="flex gap-1">
            {rt.task === "missing" && <Button size="xs" variant="secondary" className="text-peach" onClick={() => void act("task", { do: "install" })} data-testid="apps-task-install">Установить (UAC один раз)</Button>}
            {(rt.task === "ok" || rt.task === "mihomo_old" || rt.task === "outdated") && (
              <>
                <Button size="xs" variant="secondary" className={rt.task === "ok" ? "" : "text-peach"} onClick={() => void act("task", { do: "install" })} data-testid="apps-task-reinstall">Переустановить</Button>
                <Button size="xs" variant="destructive" onClick={() => void removeTask()} data-testid="apps-task-remove">Удалить</Button>
              </>
            )}
          </span>
        )}
      </div>
      {!rt.available && (
        <div className="mt-2 flex items-start gap-2 rounded-md border border-slow/40 bg-slow/10 px-2 py-1.5 text-[12px] text-slow" data-testid="apps-runtime-off" data-reason={rt.reason}>
          <AlertTriangle className="mt-0.5 size-4 shrink-0" />
          <span>{rt.reason === "old" ? "Мод «Приложения» запущен старой версией: состояние TUN, права и журнал появятся после его перезапуска. Редактирование приложений работает." : rt.text}</span>
        </div>
      )}
      {stale && rt.available && (
        <div className="mt-2 flex flex-wrap items-center gap-2 rounded-md border border-slow/40 bg-slow/10 px-2 py-1.5 text-[12px]" data-testid="apps-update">
          <span className="min-w-0 flex-1 text-slow">Код мода обновлён. Работающий TUN не трогаю: новый код применится при следующем запуске мода или по кнопке (TUN переподнимется, разрыв на несколько секунд).</span>
          <Button size="xs" variant="secondary" onClick={() => void update()} data-testid="apps-update-now">Обновить сейчас</Button>
        </div>
      )}
      {status && <div className="mt-2 truncate text-[12px] text-muted-foreground" data-testid="apps-status" title={status}>{status}</div>}
    </section>
  );
}

const NOCLONE_TEXT = "Подключать к цепочке без дубля";
const NOCLONE_HINT = "Включено - приложение подключается к самой выбранной цепочке, без копии, и делит её с другими. Выключено - для приложения создаётся дубль цепочки со своим портом; повторный выбор той же цепочки берёт уже созданный дубль. Служебные цепочки On-Bridge копируются всегда.";
const IPCHECK_TEXT = "Проверять IP при запуске приложений";
const IPCHECK_HINT = "При запуске любого настроенного приложения проверяет выходной IP его прокси/цепочки и активность TUN, показывая уведомление в правом нижнем углу (с дедупликацией дочерних процессов).";

/** ⚙ of the section -> the dialog «Настройки мода Приложения»: «Подключать к цепочке без дубля» = !settings apps_chain_clone
 * (on by default; GET/PUT /mod/apps/chain_clone) and «Проверять IP при запуске приложений» (apps_launch_ip_check, on by default). */
function AppsGear({ st }: { st: AppsState }) {
  const [open, setOpen] = useState(false);
  const [clone, setClone] = useState<boolean | null>(null);
  const [ipCheck, setIpCheck] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [ipBusy, setIpBusy] = useState(false);
  const noclone = !(clone ?? !!st.chain_clone);
  const launchIpOn = ipCheck ?? (st.launch_ip_check !== false);
  const show = async () => {
    setOpen(true);
    try {
      const [c, ip] = await Promise.all([api.getChainClone(), api.getLaunchIpCheck()]);
      setClone(c.enabled);
      setIpCheck(ip.enabled);
    } catch (e) { toast.error(errText(e)); }
  };
  const flip = async (v: boolean) => {
    setBusy(true);
    setClone(!v);
    try {
      const r = await api.putChainClone(!v);
      setClone(r.enabled);
      toast.success(r.enabled ? "Без дубля: выключено - для приложения будет создаваться дубль цепочки" : "Без дубля: включено - приложение подключается к самой цепочке");
    } catch (e) {
      setClone(v);
      toast.error(errText(e));
    } finally {
      setBusy(false);
      void refresh();
    }
  };
  const flipIpCheck = async (v: boolean) => {
    setIpBusy(true);
    setIpCheck(v);
    try {
      const r = await api.putLaunchIpCheck(v);
      setIpCheck(r.enabled);
      toast.success(r.enabled ? "Проверка IP при запуске приложений включена" : "Проверка IP при запуске приложений выключена");
    } catch (e) {
      setIpCheck(!v);
      toast.error(errText(e));
    } finally {
      setIpBusy(false);
      void refresh();
    }
  };
  return (
    <>
      <Tip text="Настройки мода «Приложения»">
        <Button size="icon-xs" variant="ghost" onClick={() => void show()} data-testid="apps-gear" aria-label="Настройки мода"><Settings2 /></Button>
      </Tip>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent data-testid="apps-settings-dlg" className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Настройки мода «Приложения»</DialogTitle>
            <DialogDescription className="sr-only">Настройки мода «Приложения»</DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-2.5">
            <label className="flex cursor-pointer items-start gap-3 rounded-md border p-3" data-testid="apps-settings-noclone-row" data-on={noclone ? "1" : "0"}>
              <span className="flex-1">
                <span className="block text-[13px] font-medium">{NOCLONE_TEXT}</span>
                <span className="mt-1 block text-xs text-muted-foreground" data-testid="apps-settings-noclone-hint">{NOCLONE_HINT}</span>
              </span>
              <Switch data-testid="apps-settings-noclone" checked={noclone} disabled={busy} aria-label={NOCLONE_TEXT}
                onCheckedChange={(v) => void flip(v)} />
            </label>
            <label className="flex cursor-pointer items-start gap-3 rounded-md border p-3" data-testid="apps-settings-ipcheck-row" data-on={launchIpOn ? "1" : "0"}>
              <span className="flex-1">
                <span className="block text-[13px] font-medium">{IPCHECK_TEXT}</span>
                <span className="mt-1 block text-xs text-muted-foreground" data-testid="apps-settings-ipcheck-hint">{IPCHECK_HINT}</span>
              </span>
              <Switch data-testid="apps-settings-ipcheck" checked={launchIpOn} disabled={ipBusy} aria-label={IPCHECK_TEXT}
                onCheckedChange={(v) => void flipIpCheck(v)} />
            </label>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)} data-testid="apps-settings-close">Закрыть</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

function Journal() {
  const { journal, setJournal } = useAppsUi();
  const q = useQuery({ queryKey: ["main", "mod_apps", "log"], queryFn: () => api.log(0), enabled: journal, refetchInterval: journal ? 3000 : false, retry: false });
  if (!journal) return null;
  const lines = q.data?.lines ?? [];
  return (
    <section className="rounded-xl border bg-card p-3 shadow-xs" data-testid="apps-journal">
      <div className="mb-2 flex items-center gap-2">
        <ScrollText className="size-4 text-muted-foreground" />
        <span className="text-sm font-medium">Журнал мода</span>
        <span className="text-xs text-muted-foreground tabular">{lines.length}</span>
        <Button size="xs" variant="ghost" className="ml-auto" onClick={() => setJournal(false)} data-testid="apps-journal-close">Скрыть</Button>
      </div>
      <div className="max-h-[320px] overflow-auto font-mono text-[12px] leading-5">
        {q.isError && <div className="text-muted-foreground" data-testid="apps-journal-error">{errText(q.error)}</div>}
        {!q.isError && !lines.length && <div className="py-3 text-center text-muted-foreground" data-testid="apps-journal-empty">Строк пока нет</div>}
        {[...lines].reverse().map((l) => (
          <div key={l.seq} className="flex gap-2 whitespace-pre-wrap break-words" data-testid="apps-journal-line" data-kind={l.kind}>
            <span className="shrink-0 text-muted-foreground tabular">{l.ts}</span>
            <span className={cn("min-w-0", l.kind === "status" && "text-primary")}>{l.text}</span>
          </div>
        ))}
      </div>
    </section>
  );
}
