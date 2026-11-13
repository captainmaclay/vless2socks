import { useState } from "react";
import { Loader2, ShieldCheck, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { api, useAct } from "@/hooks";
import { useUi } from "@/store";
import { T } from "@/texts";
import type { AppState } from "@/types";

/** ⚙ "Настройки цепочек": Bridge отказоустойчивости (failover sets) + "Удалить копии AmneziaWG". */
export function SettingsDialog({ state }: { state: AppState }) {
  const { settingsOpen, openSettings, pickSets, ask } = useUi();
  const act = useAct();
  const [busy, setBusy] = useState(false);
  const fo = state.failover_sets ?? [];
  const names = state.sets.filter((s) => fo.includes(s.id)).map((s) => s.name);
  const choose = () =>
    pickSets({
      title: T.fo_sets_title,
      hint: T.fo_sets_hint,
      initial: fo,
      ok: T.save,
      onOk: (ids) => {
        const nm = state.sets.filter((s) => ids.includes(s.id)).map((s) => s.name).join(", ") || "-";
        void act(() => api.putFailover(ids), T.fo_sets_saved(nm));
      },
    });
  const dedupe = async () => {
    setBusy(true);
    try {
      const p = await api.awgPreview();
      const plan = p.plan ?? [];
      const n = plan.reduce((s, g) => s + g.drop.length, 0);
      if (!n) { toast(T.dd_none); return; }
      ask({
        title: T.dd_ask_title(plan.length, n),
        text: T.dd_ask_text,
        lines: plan.map((g) => T.dd_line(g.keep_name || g.keep, g.drop.length, (g.drop_names?.length ? g.drop_names : g.drop).join(", "))),
        action: T.dd_button,
        testid: "dlg-confirm-awg",
        onOk: () =>
          act(() => api.awgDedupe(), (r) => {
            const x = r as { deleted?: number | string[]; text?: string };
            const d = Array.isArray(x?.deleted) ? x.deleted.length : x?.deleted ?? n;
            return x?.text && !x.deleted ? x.text : T.dd_done(d);
          }),
      });
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open={settingsOpen} onOpenChange={openSettings}>
      <DialogContent data-testid="dlg-settings" className="sm:max-w-[520px]">
        <DialogHeader>
          <DialogTitle>{T.settings_title}</DialogTitle>
        </DialogHeader>
        <section className="flex flex-col gap-2 rounded-xl border bg-card p-4">
          <h3 className="flex items-center gap-2 text-sm font-semibold"><ShieldCheck className="size-4 text-ok" />{T.fo_sets_head}</h3>
          <div className="flex items-center gap-2">
            <span data-testid="fo-sets-now" className="min-w-0 flex-1 text-[13px] break-words">{names.length ? T.fo_sets_now(names.join(", ")) : T.fo_sets_none}</span>
            <Button size="sm" variant="outline" data-testid="btn-fo-choose" onClick={choose}>{T.fo_sets_choose}</Button>
          </div>
          <DialogDescription className="text-xs">{T.fo_sets_hint}</DialogDescription>
        </section>
        <section className="flex flex-col gap-2 rounded-xl border bg-card p-4">
          <h3 className="text-sm font-semibold">{T.dd_head}</h3>
          <p className="text-xs text-muted-foreground">{T.dd_hint}</p>
          <div>
            <Button size="sm" variant="destructive" data-testid="btn-awg-dedupe" disabled={busy} onClick={() => void dedupe()}>
              {busy ? <Loader2 className="animate-spin" /> : <Trash2 />}{T.dd_button}
            </Button>
          </div>
        </section>
        <DialogFooter>
          <Button variant="secondary" onClick={() => openSettings(false)}>{T.sets_close}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
