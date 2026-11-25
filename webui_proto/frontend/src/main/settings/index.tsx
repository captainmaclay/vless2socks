/** Tab "Настройки" (Tk "⚙️ Опции", gui._build_options_tab): cards O1-O10 + the tray. Every change goes to the host
 * (PATCH /options = settings.apply with the Tk handlers); the badge on each card says when it takes effect. */
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Copy, Link2, RotateCcw, Save } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { cn } from "@/lib/utils";
import { errText, mget, mpost } from "../api";
import { APPLIED_TEXT, QK, useApplyOptions, useOptions, type Applied, type AwgEngine, type OptionValues, type Options } from "./api";
import { ConfirmDialog, type Ask } from "./confirm";
import { TrayPanel } from "./tray";
import { useQueryClient } from "@tanstack/react-query";

type Status = { tone: "ok" | "err" | "busy"; text: string } | null;

function StatusText({ s, testid }: { s: Status; testid: string }) {
  if (!s) return <span data-testid={testid} />;
  return (
    <span data-testid={testid} data-tone={s.tone}
      className={cn("text-[13px] font-medium", s.tone === "ok" && "text-ok", s.tone === "err" && "text-destructive", s.tone === "busy" && "text-slow")}>
      {s.text}
    </span>
  );
}

function When({ a }: { a?: Applied }) {
  if (!a) return null;
  return <Badge variant={a === "restart" ? "slow" : "outline"} data-testid="opt-applied" data-applied={a}>{APPLIED_TEXT[a]}</Badge>;
}

function Card({ title, desc, when, children, testid }: { title: React.ReactNode; desc?: React.ReactNode; when?: Applied; children?: React.ReactNode; testid?: string }) {
  return (
    <section className="rounded-xl border bg-card p-4 shadow-xs" data-testid={testid}>
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-[14px] font-semibold">{title}</h3>
        <When a={when} />
      </div>
      {desc && <p className="mt-1 text-[12.5px] leading-snug text-muted-foreground">{desc}</p>}
      {children && <div className="mt-3">{children}</div>}
    </section>
  );
}

/** A switch row: title + description on the left, the switch on the right. */
function Toggle({ id, title, desc, checked, onChange, disabled, when }: {
  id: string; title: string; desc?: string; checked: boolean; onChange: (v: boolean) => void; disabled?: boolean; when?: Applied;
}) {
  return (
    <label className={cn("flex cursor-pointer items-start gap-3", disabled && "cursor-not-allowed opacity-60")}>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2 text-[13.5px] font-medium">{title}<When a={when} /></div>
        {desc && <div className="mt-0.5 text-[12.5px] leading-snug text-muted-foreground">{desc}</div>}
      </div>
      <Switch data-testid={id} checked={checked} disabled={disabled} onCheckedChange={onChange} className="mt-0.5" />
    </label>
  );
}

interface Plan { plan: { sid: string; name: string; port: number; proto: string; action: string; why: string; note?: string; result?: string }[]; chain: number; skip: number }

function OnBridgeDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [plan, setPlan] = useState<Plan | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!open) return;
    setPlan(null); setErr("");
    mget<Plan>("/options/onbridge/plan").then(setPlan).catch((e) => setErr(errText(e)));
  }, [open]);
  const go = async () => {
    setBusy(true);
    try {
      const r = await mpost<{ done: number; skip: number; errors: number; backup: string }>("/options/onbridge/migrate", { confirm: true });
      toast.success(`On-Bridge: перенесено ${r.done}, пропущено ${r.skip}, ошибок ${r.errors}${r.backup ? ` · бэкап ${r.backup}` : ""}`);
      onClose();
    } catch (e) { toast.error(errText(e)); } finally { setBusy(false); }
  };
  return (
    <Dialog open={open} onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent className="sm:max-w-xl" data-testid="onb-dialog">
        <DialogHeader>
          <DialogTitle>⛓ Перенести On-Bridge на цепочки</DialogTitle>
          <DialogDescription>Сначала бэкап instances.json и settings.json; прокси не перезапускаются.</DialogDescription>
        </DialogHeader>
        {err && <div className="text-sm text-destructive">{err}</div>}
        {!plan && !err && <div className="text-sm text-muted-foreground">План...</div>}
        {plan && plan.plan.length === 0 && <div className="text-sm text-muted-foreground" data-testid="onb-empty">Нечего переносить: классических On-Bridge прокси нет.</div>}
        {plan && plan.plan.length > 0 && (
          <div className="max-h-72 overflow-auto rounded-md border">
            {plan.plan.map((p) => (
              <div key={p.sid || p.name} data-testid="onb-plan-row" data-action={p.action}
                className="flex items-start gap-2 border-b px-3 py-2 text-[13px] last:border-b-0">
                <Badge variant={p.action === "chain" ? "ok" : "outline"}>{p.action === "chain" ? "перенос" : "пропуск"}</Badge>
                <div className="min-w-0 flex-1">
                  <div className="font-medium">{p.name || p.sid} <span className="text-muted-foreground">:{p.port} · {p.proto}</span></div>
                  {p.why && <div className="text-xs text-muted-foreground">{p.why}</div>}
                  {p.note && <div className="text-xs text-muted-foreground">{p.note}</div>}
                </div>
              </div>
            ))}
          </div>
        )}
        <DialogFooter>
          <Button variant="secondary" data-testid="onb-cancel" onClick={onClose}>Отмена</Button>
          <Button data-testid="onb-confirm" disabled={busy || !plan || plan.chain === 0} onClick={go}>
            Перенести{plan ? ` (${plan.chain})` : ""}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function OptionsBody({ o }: { o: Options }) {
  const apply = useApplyOptions();
  const qc = useQueryClient();
  const v = o.values;
  const m = o.meta;
  const when = (k: keyof OptionValues) => m.applied[k];
  const [ask, setAsk] = useState<Ask | null>(null);
  const [onb, setOnb] = useState(false);

  const set = async (vals: Partial<OptionValues>, extra?: { confirm_geo_off?: boolean }) => {
    try { return await apply(vals, extra); } catch (e) { toast.error(errText(e)); return null; }
  };

  // O4 start port
  const [startPort, setStartPort] = useState(String(v.proxy_start_port));
  const [startSt, setStartSt] = useState<Status>(null);
  const saveStart = async () => {
    try {
      const r = await apply({ proxy_start_port: startPort.trim() as unknown as number });
      setStartPort(String(r.values.proxy_start_port));
      setStartSt({ tone: "ok", text: `✅ Сохранено: ${r.values.proxy_start_port}` });
    } catch (e) { setStartSt({ tone: "err", text: errText(e) }); }
  };

  // O8 reconnect intervals: saved after a typing pause / on blur
  const [intervals, setIntervals] = useState(v.reconnect_intervals);
  const [intSt, setIntSt] = useState<Status>(null);
  const intTimer = useRef<number>(0);
  const saveIntervals = async (text: string) => {
    window.clearTimeout(intTimer.current);
    if (text.trim() === o.values.reconnect_intervals.trim()) return;
    try {
      await apply({ reconnect_intervals: text });
      setIntSt({ tone: "ok", text: "✅ Сохранено" });
    } catch (e) { setIntSt({ tone: "err", text: errText(e) }); }
  };
  const resetIntervals = async () => {
    try {
      const r = await mpost<Options>("/options/reset", { key: "reconnect_intervals" });
      qc.setQueryData(QK.options, r);
      setIntervals(r.values.reconnect_intervals);
      setIntSt({ tone: "ok", text: "✅ По умолчанию" });
    } catch (e) { setIntSt({ tone: "err", text: errText(e) }); }
  };

  // O9 rotation counts: saved on blur / Enter; empty - not written
  const [rot, setRot] = useState({ vless: String(v.auto_rotation_vless_count), awg: String(v.auto_rotation_awg_count) });
  const saveRot = async (kind: "vless" | "awg") => {
    const text = rot[kind].trim();
    const key = kind === "vless" ? "auto_rotation_vless_count" : "auto_rotation_awg_count";
    if (!/^\d+$/.test(text)) { setRot((r) => ({ ...r, [kind]: String(o.values[key]) })); return; }
    const r = await set({ [key]: Number(text) });
    if (r) setRot((x) => ({ ...x, [kind]: String(r.values[key]) }));
  };

  // 16.11.2026 lean startup: spare bridges per chain, saved on blur / Enter (missing - an older host)
  const [spare, setSpare] = useState(String(v.chains_bridge_reserve ?? ""));
  const saveSpare = async () => {
    const text = spare.trim();
    if (!/^\d+$/.test(text)) { setSpare(String(o.values.chains_bridge_reserve ?? "")); return; }
    const r = await set({ chains_bridge_reserve: Number(text) });
    if (r) setSpare(String(r.values.chains_bridge_reserve ?? ""));
  };
  // extra startup reserve beyond the model (from the next start)
  const [extra, setExtra] = useState(String(v.startup_extra_reserve ?? ""));
  const saveExtra = async () => {
    const text = extra.trim();
    if (!/^\d+$/.test(text)) { setExtra(String(o.values.startup_extra_reserve ?? "")); return; }
    const r = await set({ startup_extra_reserve: Number(text) });
    if (r) setExtra(String(r.values.startup_extra_reserve ?? ""));
  };
  const model = `${v.auto_rotation_vless_count}+${v.auto_rotation_awg_count}`;

  // O10 Telegram port: applied after a typing pause (800 ms), Enter, blur
  const [tg, setTg] = useState(String(v.telegram_proxy_port));
  const [tgSt, setTgSt] = useState<Status>(null);
  const tgTimer = useRef<number>(0);
  const tgPoll = useRef<number>(0);
  useEffect(() => () => { window.clearTimeout(tgTimer.current); window.clearTimeout(tgPoll.current); }, []);
  const watchTg = (port: number, tries = 8) => {
    window.clearTimeout(tgPoll.current);
    tgPoll.current = window.setTimeout(async () => {
      try {
        const r = await mget<Options>("/options");
        qc.setQueryData(QK.options, r);
        if (r.tg.listen_port === port || !r.tg.running) setTgSt({ tone: "ok", text: `✅ Применено: ${port}` });
        else if (tries > 0) watchTg(port, tries - 1);
        else setTgSt({ tone: "err", text: `⚠️ Не удалось открыть порт ${port}` });
      } catch { /* keep the status */ }
    }, 600);
  };
  const tgResult = (r: Options) => {
    setTg(String(r.values.telegram_proxy_port));
    const st = r.tg_port?.state;
    if (st === "applying") { setTgSt({ tone: "busy", text: `⏳ Применяю ${r.tg_port!.port}…` }); watchTg(r.tg_port!.port); }
    else if (st === "failed") setTgSt({ tone: "err", text: `⚠️ Не удалось открыть порт ${r.tg_port!.port}` });
    else setTgSt({ tone: "ok", text: `✅ Применено: ${r.values.telegram_proxy_port}` });
  };
  const applyTg = async (text: string) => {
    window.clearTimeout(tgTimer.current);
    if (text.trim() === String(o.values.telegram_proxy_port)) return;
    try { tgResult(await apply({ telegram_proxy_port: text.trim() as unknown as number })); }
    catch (e) { setTgSt({ tone: "err", text: `⚠️ ${errText(e)}` }); }
  };
  const resetTg = async () => {
    window.clearTimeout(tgTimer.current);
    try {
      const r = await mpost<Options>("/options/reset", { key: "telegram_proxy_port" });
      qc.setQueryData(QK.options, r);
      tgResult(r);
    } catch (e) { setTgSt({ tone: "err", text: errText(e) }); }
  };
  const copyLink = async () => {
    try {
      const { url } = await mget<{ url: string }>("/options/tg_link");
      try { await navigator.clipboard.writeText(url); } catch { /* headless / no permission: the toast shows it */ }
      toast.success(`Ссылка для Telegram скопирована: ${url}`, { id: "tg-link" });
    } catch (e) { toast.error(errText(e)); }
  };

  const [awgBind, setAwgBind] = useState(v.awg_bind_interface ?? "");
  const [awgBindSt, setAwgBindSt] = useState<Status>(null);
  useEffect(() => { setAwgBind(v.awg_bind_interface ?? ""); }, [v.awg_bind_interface]);
  const saveAwgBind = async () => {
    try {
      const r = await apply({ awg_bind_interface: awgBind.trim() });
      setAwgBind(r.values.awg_bind_interface ?? "");
      setAwgBindSt({ tone: "ok", text: "✅ Сохранено" });
    } catch (e) { setAwgBindSt({ tone: "err", text: errText(e) }); }
  };

  const geo = (on: boolean) => {
    if (on) { set({ sp_chain_geo_block: true }); return; }
    setAsk({
      title: "Разрешить российские и белорусские IP?",
      text: "Цепочкам узлов SystemProfile будет разрешено ходить через мосты и звенья с российскими и белорусскими IP.\n\nТрафик профилей (Claude и другие) сможет идти через эти страны. Выключить защиту?",
      yes: "Выключить защиту", danger: true,
      onYes: () => set({ sp_chain_geo_block: false }, { confirm_geo_off: true }),
    });
  };

  return (
    <div className="flex flex-col gap-3">
      <Card title="🖥 Окно Tk (старый вид)" when={when("window_aspect_lock")}
        desc="Раскладки окна (пресеты, Ctrl+1…5) относятся к окну Tk; веб-вид подстраивается под размер сам.">
        <Toggle id="opt-aspect-lock" title="Удерживать разумные пропорции окна при растягивании (без узких полосок)"
          checked={v.window_aspect_lock} onChange={(x) => set({ window_aspect_lock: x })} />
      </Card>

      <Card title="🖼 Вид">
        <Toggle id="opt-sp-pin-top" title="SystemProfile - закрепить сверху" when={when("sp_pin_top")}
          desc={'Включено: профили (SystemProfile) показываются над прокси в видах "Списком", "По группам" и WorkSpace. Выключено: только во вкладке своей группы "Профили (SystemProfile)".'}
          checked={v.sp_pin_top} onChange={(x) => set({ sp_pin_top: x })} />
      </Card>

      <Card title="⛓ On-Bridge через цепочки"
        desc="Классические On-Bridge прокси (один мост на прокси, откат напрямую) переносятся на служебные цепочки мода Цепочки: мост подбирается сам из группы 🌉 Bridge, напрямую узел не ходит. Сначала бэкап; откат: python onbridge_migrate.py --rollback <папка>.">
        <Button variant="outline" size="sm" data-testid="opt-onbridge-migrate" onClick={() => setOnb(true)}>⛓ Перенести On-Bridge на цепочки…</Button>
        <div className="mt-3">
          <Toggle id="opt-geo-block" title="Цепочки SystemProfile: никогда не через российские и белорусские IP" when={when("sp_chain_geo_block")}
            desc="Цепочка с узлом System_Proxy (и его служебная цепочка On-Bridge) не берёт мост или звено, чей выходной IP в России или Беларуси (или ещё не проверен): такое звено заменяется разрешённым из пула, без него цепочка ждёт. Включено по умолчанию."
            checked={v.sp_chain_geo_block} onChange={geo} />
        </div>
      </Card>

      <Card title="🛡 AmneziaWG" testid="opt-awg-card" when={when("awg_engine")}
        desc="Движок для туннелей AmneziaWG и привязка к физическому сетевому интерфейсу.">
        <div className="flex flex-col gap-3">
          <label className="flex flex-wrap items-center gap-2 text-[13px] font-medium">
            <span>Движок AmneziaWG:</span>
            <select data-testid="opt-awg-engine"
              className="h-9 max-w-full rounded-md border bg-background px-2.5 text-[13px] font-normal outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40"
              value={v.awg_engine ?? "auto"}
              onChange={(e) => void set({ awg_engine: e.target.value as AwgEngine })}>
              <option value="auto">Авто (подбор и резервный движок)</option>
              <option value="mihomo">Mihomo (Clash Meta — полный AWG)</option>
              <option value="xray-native">Xray Native (без mihomo, для стандартного AWG/WG)</option>
              <option value="awg-wireproxy">amneziawg-go (awg-wireproxy, прямой режим)</option>
            </select>
          </label>
          {m.awg_engines && m.awg_engines.length > 0 && (
            <div className="flex flex-wrap gap-2" data-testid="opt-awg-engines-list">
              {m.awg_engines.map((eng) => (
                <div key={eng.id} data-testid={`opt-awg-engine-badge-${eng.id}`} data-installed={eng.installed ? "1" : "0"}
                  title={eng.note}
                  className={cn("flex min-w-0 max-w-full flex-col gap-0.5 rounded-md border px-2.5 py-1.5 text-xs",
                    eng.installed ? "border-ok/30 bg-ok/5" : "border-border bg-muted/40 opacity-80")}>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-medium">{eng.label}</span>
                    <Badge variant={eng.installed ? "ok" : "outline"} className="text-[10px]">
                      {eng.installed ? "установлен" : "не установлен"}
                    </Badge>
                  </div>
                  <span className="break-words text-[11px] text-muted-foreground">{eng.library}</span>
                </div>
              ))}
            </div>
          )}
          <div className="border-t pt-3">
            <div className="flex flex-wrap items-center gap-2 text-[13px] font-medium">
              <span>Физический интерфейс AmneziaWG</span>
              <When a={when("awg_bind_interface")} />
            </div>
            <div className="mt-1.5 flex flex-wrap items-center gap-2">
              <Input data-testid="opt-awg-bind" className="w-full max-w-xs font-mono"
                placeholder="авто при Главном узле TUN" value={awgBind}
                onChange={(e) => { setAwgBind(e.target.value); setAwgBindSt(null); }}
                onKeyDown={(e) => { if (e.key === "Enter") void saveAwgBind(); }} />
              <Button size="sm" variant="outline" data-testid="opt-awg-bind-save" onClick={() => void saveAwgBind()}><Save />Сохранить</Button>
              <StatusText s={awgBindSt} testid="opt-awg-bind-status" />
            </div>
            <p className="mt-1 text-[12px] leading-snug text-muted-foreground">
              Пустое поле — автовыбор физического адаптера при включённом Главном узле TUN, либо укажите точное имя адаптера (например, Ethernet или Wi-Fi).
            </p>
          </div>
        </div>
      </Card>

      <Card title="Добавлять прокси начиная с порта" when={when("proxy_start_port")}
        desc={`Новые прокси (кнопка «Добавить» и подписки) занимают свободные порты начиная с этого, по возрастанию; HTTP-порт (+10000) тоже должен быть свободен. Диапазон ${m.start_port.min}–${m.start_port.max}. Сохраняется в бэкапах.`}>
        <div className="flex flex-wrap items-center gap-2">
          <Input data-testid="opt-start-port" className="w-24 text-center font-mono" inputMode="numeric" value={startPort}
            onChange={(e) => { setStartPort(e.target.value); setStartSt(null); }}
            onKeyDown={(e) => { if (e.key === "Enter") saveStart(); }} />
          <Button size="sm" variant="outline" data-testid="opt-start-port-save" onClick={saveStart}><Save />Сохранить</Button>
          <StatusText s={startSt} testid="opt-start-port-status" />
        </div>
      </Card>

      <Card title="Запуск и подключение">
        <div className="flex flex-col gap-4">
          <Toggle id="opt-force-port" title="Принудительное подключение" when={when("force_port_takeover")}
            desc="Отнимаем порты, если они заняты. Принудительно очищаем порт, затем запускаем прокси."
            checked={v.force_port_takeover} onChange={(x) => set({ force_port_takeover: x })} />
          <Toggle id="opt-launch-startup" title="Запуск вместе с системой" when={when("launch_at_startup")}
            desc={m.autostart_supported
              ? "Автоматически запускать vless2socks при входе в Windows (для текущего пользователя, права администратора не нужны)."
              : "Недоступно: автозапуск через реестр Windows не поддерживается на этой системе."}
            disabled={!m.autostart_supported} checked={v.launch_at_startup} onChange={(x) => set({ launch_at_startup: x })} />
          <Toggle id="opt-start-tray" title="Запускать в Трее" when={when("start_minimized_tray")}
            desc="Запускать программу сразу свёрнутой в системный трей без открытия главного окна."
            checked={v.start_minimized_tray} onChange={(x) => set({ start_minimized_tray: x })} />
          <Toggle id="opt-webui-default" title="Открывать новый интерфейс по умолчанию" when={when("webui_default")}
            desc={v.webui_default === undefined
              ? "Недоступно: запущенный vless2socks не знает этот ключ - нужен перезапуск vless2socks."
              : "Вкл - основное окно и окна модов (Профиль, Приложения, Цепочки) открываются в новом веб-виде. Выкл - окна открываются в старом виде (Tk). Старый вид всегда можно открыть кнопкой «Старый вид» в шапке."}
            disabled={v.webui_default === undefined} checked={v.webui_default ?? true}
            onChange={(x) => set({ webui_default: x })} />
        </div>
      </Card>

      <Card title="Watcher: паузы между попытками подъёма" when={when("reconnect_intervals")}
        desc="Какие прокси запускаются со стартом программы и поднимаются после падения, выбирается кнопкой Watcher на Обзоре. Здесь — паузы (секунды) между попытками поднять упавший прокси; последнее значение повторяется.">
        <div className="text-[13px] font-medium">Интервалы переподключения (секунды):</div>
        <div className="mt-1.5 flex flex-wrap items-center gap-2">
          <Input data-testid="opt-reconnect" className="w-full max-w-sm font-mono" value={intervals}
            onChange={(e) => {
              const t = e.target.value;
              setIntervals(t); setIntSt(null);
              window.clearTimeout(intTimer.current);
              intTimer.current = window.setTimeout(() => saveIntervals(t), 700);
            }}
            onBlur={() => saveIntervals(intervals)} onKeyDown={(e) => { if (e.key === "Enter") saveIntervals(intervals); }} />
          <Button size="sm" variant="ghost" data-testid="opt-reconnect-reset" onClick={resetIntervals}><RotateCcw />Сбросить по умолчанию</Button>
          <StatusText s={intSt} testid="opt-reconnect-status" />
        </div>
        <div className="mt-2 flex flex-wrap items-center gap-1" data-testid="opt-reconnect-parsed" data-parsed={o.parsed.reconnect_intervals.join(",")}>
          <span className="text-xs text-muted-foreground">Действуют:</span>
          {o.parsed.reconnect_intervals.map((n, i) => <Badge key={i} variant="secondary">{n} с</Badge>)}
        </div>
      </Card>

      <Card title="⟳ Watcher: авто-ротация" when={when("auto_rotation_vless_count")}
        desc="Когда авто-ротация включена (меню Watcher на Обзоре), Watcher поддерживает только столько серверов текущего WorkSpace, выбранных по надёжности и пингу, плюс WorkProxy, SystemProxy, Bridge и TelegramProxy. Переставшие отвечать участники заменяются лучшими из остальных.">
        <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
          {(["vless", "awg"] as const).map((k) => (
            <label key={k} className="flex items-center gap-2 text-[13px] font-medium">
              {k === "vless" ? "Серверов VLESS:" : "Серверов AmneziaWG:"}
              <Input data-testid={`opt-rot-${k}`} type="number" min={m.rotation.min} max={m.rotation.max}
                className="w-20 text-center font-mono" value={rot[k]}
                onChange={(e) => setRot((r) => ({ ...r, [k]: e.target.value }))}
                onBlur={() => saveRot(k)} onKeyDown={(e) => { if (e.key === "Enter") (e.target as HTMLInputElement).blur(); }} />
            </label>
          ))}
          <span className="text-xs text-muted-foreground">0–{m.rotation.max}</span>
        </div>
        <div className="mt-3 space-y-2 border-t pt-3" data-testid="opt-lean">
          <Toggle id="opt-lean-startup" title="Экономный старт цепочек" when={when("lean_startup")}
            desc={v.lean_startup === undefined
              ? "Недоступно: запущенный vless2socks не знает этот ключ - нужен перезапуск vless2socks."
              : "Вкл - из пулов и наборов избранного цепочек Watcher запускает и поднимает только мосты и звенья, на которых цепочки работают сейчас, плюс запасные; остальные цепочки запускают сами, когда живых не осталось. Меньше процессов - меньше нагрузка на ОЗУ (полностью - после перезапуска vless2socks). Выкл - держит запущенными все прокси пулов, как раньше."}
            disabled={v.lean_startup === undefined} checked={v.lean_startup ?? true}
            onChange={(x) => set({ lean_startup: x })} />
          <label className="flex flex-wrap items-center gap-2 text-[13px] font-medium">
            Запасных мостов на цепочку:
            <Input data-testid="opt-lean-reserve" type="number" min={m.chains_reserve?.min ?? 0} max={m.chains_reserve?.max ?? 10}
              className="w-20 text-center font-mono" value={spare}
              disabled={v.chains_bridge_reserve === undefined || v.lean_startup === false}
              onChange={(e) => setSpare(e.target.value)}
              onBlur={saveSpare} onKeyDown={(e) => { if (e.key === "Enter") (e.target as HTMLInputElement).blur(); }} />
            <span className="text-xs text-muted-foreground">0–{m.chains_reserve?.max ?? 10}</span>
          </label>
          <div className="flex flex-wrap items-center gap-2 text-[13px] font-medium">
            <span>Модель запуска:</span>
            <Badge variant="secondary" data-testid="opt-model" className="font-mono"
              title={`${v.auto_rotation_vless_count} VLESS + ${v.auto_rotation_awg_count} AmneziaWG`}>{model}</Badge>
            <label className="flex items-center gap-2">
              Резерв сверх модели:
              <Input data-testid="opt-extra-reserve" type="number" min={m.extra_reserve?.min ?? 0} max={m.extra_reserve?.max ?? 50}
                className="w-20 text-center font-mono" value={extra}
                disabled={v.startup_extra_reserve === undefined}
                onChange={(e) => setExtra(e.target.value)}
                onBlur={saveExtra} onKeyDown={(e) => { if (e.key === "Enter") (e.target as HTMLInputElement).blur(); }} />
            </label>
            <span className="text-xs text-muted-foreground">0–{m.extra_reserve?.max ?? 50}</span>
            <When a={when("startup_extra_reserve")} />
          </div>
          <p className="text-[12.5px] leading-snug text-muted-foreground" data-testid="opt-extra-desc">
            {v.startup_extra_reserve === undefined
              ? "Недоступно: запущенный vless2socks не знает этот ключ - нужен перезапуск vless2socks."
              : `При старте программы запускается модель ${model} и ещё столько прокси - следующие лучшие по надёжности и пингу. Они не входят в набор ротации: упавший участник набора сразу заменяется уже запущенным резервным. 0 - только модель.`}
          </p>
        </div>
      </Card>

      <Card title="✈️ Порт виртуального сокета TelegramProxy" when={when("telegram_proxy_port")}
        desc="Локальный порт, на который настраивается Telegram. Трафик бесшовно перенаправляется на рабочие прокси с флагом TelegramProxy с автоматической ротацией при сбоях.">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-[13px] font-medium">Порт прослушивания:</span>
          <Input data-testid="opt-tg-port" className="w-28 text-center font-mono" inputMode="numeric" value={tg}
            onChange={(e) => {
              const t = e.target.value;
              setTg(t); setTgSt(null);
              window.clearTimeout(tgTimer.current);
              tgTimer.current = window.setTimeout(() => applyTg(t), 800);
            }}
            onBlur={() => applyTg(tg)} onKeyDown={(e) => { if (e.key === "Enter") applyTg(tg); }} />
          <Button size="sm" variant="ghost" data-testid="opt-tg-port-reset" onClick={resetTg}><RotateCcw />Сбросить на {m.tg_port.default}</Button>
          <StatusText s={tgSt} testid="opt-tg-port-status" />
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <Button size="sm" variant="outline" data-testid="opt-tg-link" onClick={copyLink}><Copy />Copy Telegram Proxy Link</Button>
          <span className="flex items-center gap-1 text-xs text-muted-foreground" data-testid="opt-tg-listen">
            <Link2 className="size-3.5" />слушает 127.0.0.1:{o.tg.listen_port}{o.tg.running ? "" : " (диспетчер не запущен)"}
          </span>
        </div>
      </Card>

      <Card title="🖱 Трей" testid="opt-tray-card"
        desc="Меню значка vless2socks в трее: те же галочки и действия (сам значок остаётся у приложения).">
        <TrayPanel />
      </Card>

      <p className="px-1 pb-2 text-[12.5px] text-muted-foreground" data-testid="opt-footer">
        ✓ Изменения сохраняются сразу в settings.json через приложение. Метка у карточки - когда изменение начинает действовать.
      </p>
      <ConfirmDialog ask={ask} onClose={() => setAsk(null)} />
      <OnBridgeDialog open={onb} onClose={() => setOnb(false)} />
    </div>
  );
}

export default function Page() {
  const opts = useOptions();
  return (
    <div className="mx-auto w-full max-w-3xl px-4 py-5 max-sm:px-3" data-testid="settings-page">
      <h2 className="text-lg font-semibold">Параметры и поведение приложения</h2>
      <p className="mb-4 text-[13px] text-muted-foreground">Перехват портов, автозапуск, Watcher, TelegramProxy, трей</p>
      {opts.error && <div className="rounded-md bg-destructive/10 p-3 text-sm text-destructive" data-testid="settings-error">{errText(opts.error)}</div>}
      {!opts.data && !opts.error && <div className="text-muted-foreground">Загрузка...</div>}
      {opts.data && <OptionsBody o={opts.data} />}
    </div>
  );
}
