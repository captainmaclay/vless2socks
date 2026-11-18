/** The page "Приложения цепочки" ("+ App.exe" of a chain, app_list_page.AppListPage on the whole window): the programs
 * going through the chain with their paths (found / missing / searching), "📂" shows the file in Explorer (live),
 * "Отвязать" detaches the program, "+ App.exe" attaches a new one; "‹ Приложения" - back. */
import { useQuery } from "@tanstack/react-query";
import { ChevronLeft, FolderOpen, Unlink } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { errText } from "../../api";
import { useShell } from "../../store";
import { act, api } from "./api";
import { ask } from "./dialogs";
import { AddProgram } from "./Instance";

const AVATAR = ["bg-primary/20 text-primary", "bg-ok/20 text-ok", "bg-peach/20 text-peach", "bg-purple/20 text-purple", "bg-slow/20 text-slow"];
const avatarOf = (exe: string) => AVATAR[[...exe.toLowerCase()].reduce((a, c) => a + c.charCodeAt(0), 0) % AVATAR.length];

export function CappsPage({ cid }: { cid: string }) {
  const go = useShell((s) => s.go);
  const q = useQuery({ queryKey: ["main", "mod_apps", "capps", cid], queryFn: () => api.capps(cid), refetchInterval: 5000 });
  const back = () => go("mods", "apps");
  const reload = () => void q.refetch();
  const attach = async (exe: string) => { const r = await act("capps_attach", { cid, exe }); if (r?.ok) reload(); };
  const detach = async (sys: string, name: string) => {
    const cname = q.data?.chain.name ?? cid;
    if (!(await ask("Приложения", `Отвязать «${name}» от цепочки «${cname}»?\n\nПрограмма останется в «Приложениях» со своими остальными подгруппами.`, "Отвязать", true))) return;
    const r = await act("capps_detach", { cid, sys });
    if (r?.ok) reload();
  };
  const reveal = async (path: string) => {
    try {
      const r = await api.reveal(path);
      if (!r.ok) toast(r.note || "Проводник не открылся");
    } catch (e) { toast.error(errText(e)); }
  };
  return (
    <section className="rounded-xl border bg-card p-3 shadow-xs" data-testid="apps-capps" data-cid={cid}>
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="ghost" onClick={back} data-testid="apps-capps-back"><ChevronLeft />Приложения</Button>
        <span className="order-last w-full min-w-0 text-[13px] break-words text-muted-foreground sm:order-none sm:w-auto sm:flex-1 sm:truncate" data-testid="apps-capps-sub">{q.data?.subtitle ?? "…"}</span>
        {q.data && !q.data.chain.service && <AddProgram testid="apps-capps-add" label="+ App.exe" onAdd={(exe) => void attach(exe)} />}
      </div>
      {q.isError && <div className="p-4 text-sm text-destructive" data-testid="apps-capps-error">{errText(q.error)}</div>}
      <div className="mt-2 divide-y">
        {q.data?.rows.map((r) => (
          <div key={r.sys} className="flex min-w-0 items-center gap-3 py-2" data-testid={`apps-capps-row-${r.sys}`}>
            <span className={cn("flex size-9 shrink-0 items-center justify-center rounded-lg text-sm font-bold", avatarOf(r.exe))} aria-hidden>
              {(r.name.match(/[\p{L}\p{N}]/u)?.[0] ?? "?").toUpperCase()}
            </span>
            <div className="min-w-0 flex-1">
              <div className="flex min-w-0 flex-wrap items-baseline gap-x-2">
                <span className="truncate text-[14px] font-semibold">{r.name}</span>
                <span className="text-[12px] text-muted-foreground">{r.exe}</span>
                <span className="text-[11px] text-muted-foreground">{r.instance}</span>
                {r.others > 0 && <span className="text-[11px] text-muted-foreground">+ ещё цепочек: {r.others}</span>}
              </div>
              <div className={cn("truncate text-[12px]", r.found ? "text-muted-foreground" : r.path ? "text-dead" : "text-muted-foreground/70")} data-testid="apps-capps-path" title={r.path ?? ""}>
                {r.path ? `${r.path}${r.found === false ? " (файла нет)" : ""}` : "путь не найден"}{r.source ? ` · ${r.source}` : ""}
              </div>
            </div>
            {r.path && r.found && (
              <Tip text="Показать в проводнике">
                <Button size="icon-xs" variant="ghost" onClick={() => void reveal(r.path!)} data-testid={`apps-capps-reveal-${r.sys}`} aria-label="Показать в проводнике"><FolderOpen /></Button>
              </Tip>
            )}
            <Tip text="Отвязать от цепочки">
              <Button size="icon-xs" variant="ghost" className="text-destructive" onClick={() => void detach(r.sys, r.name)} data-testid={`apps-capps-detach-${r.sys}`} aria-label="Отвязать"><Unlink /></Button>
            </Tip>
          </div>
        ))}
        {q.data && !q.data.rows.length && <div className="py-6 text-center text-sm text-muted-foreground" data-testid="apps-capps-empty">Через эту цепочку пока не идёт ни одна программа</div>}
      </div>
    </section>
  );
}
