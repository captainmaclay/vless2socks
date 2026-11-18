/** Tab "Локализация" (Tk "🌐 Локализация", gui._build_localization_tab): the app language (Tk window, tray, mods'
 * rows) via the host (PUT /localization = localization.set -> app._apply_language). The SPA texts stay Russian
 * (SPEC 2.11). */
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Check, Globe2 } from "lucide-react";
import { cn } from "@/lib/utils";
import { errText, mget, mput } from "../api";
import { QK } from "../settings/api";

interface Lang { lang: string; languages: { code: string; label: string }[] }

export default function Page() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: QK.lang, queryFn: () => mget<Lang>("/localization") });
  const [busy, setBusy] = useState("");

  const pick = async (code: string) => {
    if (!q.data || code === q.data.lang || busy) return;
    setBusy(code);
    try {
      const r = await mput<Lang>("/localization", { lang: code });
      qc.setQueryData(QK.lang, r);
      qc.invalidateQueries({ queryKey: QK.app });
      qc.invalidateQueries({ queryKey: QK.tray });
      qc.invalidateQueries({ queryKey: ["main", "mods"] });   // mod titles / about follow the app language
      const label = r.languages.find((l) => l.code === r.lang)?.label ?? r.lang;
      toast.success(`Язык приложения: ${label}`, { id: "lang" });
    } catch (e) {
      toast.error(errText(e));
    } finally {
      setBusy("");
    }
  };

  return (
    <div className="mx-auto w-full max-w-3xl px-4 py-5 max-sm:px-3" data-testid="localization-page">
      <h2 className="flex items-center gap-2 text-lg font-semibold"><Globe2 className="size-5" />Язык / Localization</h2>
      <p className="mb-4 text-[13px] text-muted-foreground">
        Выберите язык интерфейса приложения: окно vless2socks, меню трея и подписи модов. Choose the application language.
        Тексты этого веб-вида остаются русскими.
      </p>
      {q.error && <div className="rounded-md bg-destructive/10 p-3 text-sm text-destructive" data-testid="lang-error">{errText(q.error)}</div>}
      {!q.data && !q.error && <div className="text-muted-foreground">Загрузка...</div>}
      {q.data && (
        <div role="radiogroup" aria-label="Язык" className="flex flex-col gap-2" data-testid="lang-group" data-lang={q.data.lang}>
          {q.data.languages.map((l) => {
            const on = l.code === q.data!.lang;
            return (
              <button key={l.code} type="button" role="radio" aria-checked={on} data-testid={`lang-${l.code}`}
                data-state={on ? "checked" : "unchecked"} disabled={!!busy}
                onClick={() => pick(l.code)}
                className={cn("flex items-center gap-3 rounded-xl border bg-card px-4 py-3 text-left text-[14px] shadow-xs transition-colors hover:bg-accent",
                  on && "border-primary ring-1 ring-primary", busy && "opacity-70")}>
                <span className={cn("flex size-4 shrink-0 items-center justify-center rounded-full border-2",
                  on ? "border-primary bg-primary text-primary-foreground" : "border-muted-foreground/50")}>
                  {on && <Check className="size-2.5" strokeWidth={4} />}
                </span>
                <span className="flex-1 font-medium">{l.label}</span>
                {busy === l.code && <span className="text-xs text-muted-foreground">применяю…</span>}
              </button>
            );
          })}
        </div>
      )}
      <p className="mt-4 text-[12.5px] text-muted-foreground" data-testid="lang-note">
        ✓ Применяется сразу: приложение перестраивает окно и меню трея на выбранном языке; язык сохраняется в settings.json.
      </p>
    </div>
  );
}
