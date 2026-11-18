/** Page of one mod (gui._build_mod_page): icon, title, about, version, status, "Открыть окно", autostart. */
import { ExternalLink } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { Tip } from "@/components/ui/tooltip";
import { errText } from "../api";
import { MODS_KEY, openMod, setAutostart, type ModInfo, type ModsData } from "./api";

export function ModStatus({ m }: { m: ModInfo }) {
  let v: "ok" | "slow" | "unknown" | "dead" = "unknown";
  let text = "не запущен";
  let tip = "Мод не отвечает на своём порту. «Открыть окно» запустит его.";
  if (!m.enabled) { v = "dead"; text = "выключен"; tip = "Мод выключен в настройках (mods_disabled) - включается правкой настроек и перезапуском vless2socks."; }
  else if (m.running === null) { text = "статус неизвестен"; tip = "У мода нет порта управления или vless2socks не ответил."; }
  else if (m.running && m.code_stale) { v = "slow"; text = "ждёт обновления"; tip = "Код мода на диске новее запущенного. Окно мода предложит «Обновить сейчас» - сам мод не перезапускается."; }
  else if (m.running) { v = "ok"; text = "работает"; tip = `Мод отвечает на порту ${m.control_port ?? ""}.`; }
  return (
    <Tip text={tip}>
      <span data-testid={`mod-status-${m.id}`} data-status={!m.enabled ? "disabled" : m.running === null ? "unknown" : m.running ? (m.code_stale ? "stale" : "running") : "stopped"}>
        <Badge variant={v}>{text}</Badge>
      </span>
    </Tip>
  );
}

export function ModPage({ m }: { m: ModInfo }) {
  const qc = useQueryClient();
  const toggle = async (on: boolean) => {
    qc.setQueryData<ModsData>(MODS_KEY, (old) => old && {
      ...old, mods: old.mods.map((x) => (x.id === m.id && x.autostart ? { ...x, autostart: { ...x.autostart, value: on } } : x)),
    });
    try {
      await setAutostart(m.id, on);
    } catch (e) {
      toast.error(errText(e));
    }
    void qc.invalidateQueries({ queryKey: MODS_KEY });
  };
  return (
    <div className="flex flex-1 items-start justify-center overflow-auto p-6 pt-[10vh]" data-testid={`mod-page-${m.id}`}>
      <div className="flex max-w-[560px] flex-col items-center gap-2 text-center">
        <div className="text-4xl leading-none" aria-hidden>{m.icon}</div>
        <h2 className="text-lg font-semibold" data-testid="mod-title">{m.title}</h2>
        {m.about && <p className="text-sm text-muted-foreground" data-testid="mod-about">{m.about}</p>}
        <div className="mt-1 flex flex-wrap items-center justify-center gap-2 text-xs text-muted-foreground">
          <span data-testid="mod-version">Версия {m.version}</span>
          <ModStatus m={m} />
          {m.service && <Tip text="Служебный мод: стартует вместе с vless2socks в фоне (только трей)"><span><Badge variant="outline">служба</Badge></span></Tip>}
          {m.carries_traffic && <Tip text="Через мод идёт трафик: новая версия кода не перезапускает его сама"><span><Badge variant="outline">держит трафик</Badge></span></Tip>}
        </div>
        <Button className="mt-4" variant="secondary" data-testid={`mod-open-${m.id}`} disabled={!m.enabled}
          onClick={() => void openMod(m.id, m.title, undefined, qc)}>
          <ExternalLink />Открыть окно
        </Button>
        {m.autostart && (
          <label className="mt-3 flex cursor-pointer items-center gap-2 text-sm">
            <Switch data-testid={`mod-autostart-${m.id}`} checked={m.autostart.value} onCheckedChange={(v) => void toggle(v)} />
            Открывать вместе с программой
          </label>
        )}
      </div>
    </div>
  );
}
