import { useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ChevronLeft, FolderOpen, Loader2, Plus, RotateCw, Unlink } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Tip } from "@/components/ui/tooltip";
import { api, useAct } from "@/hooks";
import { useUi } from "@/store";
import { T } from "@/texts";
import type { Chain, ChainApp } from "@/types";

const COLORS = ["#7aa2f7", "#f5a97f", "#5fd7c4", "#c3a6ff", "#7bd88f", "#f2c55c", "#f07189"];
const colorOf = (s: string) => COLORS[[...s.toLowerCase()].reduce((n, ch) => (n * 31 + ch.charCodeAt(0)) >>> 0, 7) % COLORS.length];
const SOURCE: Record<string, string> = { stored: "выбран при добавлении", running: "по запущенной программе", registry: "из реестра", folder: "найден в папке установки" };

/** "+ App.exe" page of a chain (app_list_page.AppListPage): the programs going through the chain. */
export function AppsPage({ chain }: { chain: Chain }) {
  const { openApps, ask } = useUi();
  const act = useAct();
  const q = useQuery({ queryKey: ["apps", chain.id], queryFn: () => api.apps(chain.id), staleTime: 0 });
  const rows: ChainApp[] = q.data ?? chain.apps ?? [];
  const [typing, setTyping] = useState(false);
  const [exe, setExe] = useState("");
  const file = useRef<HTMLInputElement>(null);
  const refetch = () => void q.refetch();
  const add = (name: string) => {
    const v = name.trim();
    if (!v) return;
    void act(() => api.addApp(chain.id, v), T.capps_attached(v.split(/[\\/]/).pop() ?? v, chain.name)).then(refetch);
  };
  const detach = (a: ChainApp) =>
    ask({
      title: T.capps_ask_detach(a.name || a.label || a.sys, chain.name),
      text: T.capps_ask_detach_text,
      action: "Отвязать",
      testid: "dlg-confirm-app-detach",
      onOk: () => act(() => api.removeApp(chain.id, a.sys), T.capps_detached(a.name || a.sys, chain.name)).then(refetch),
    });
  const reveal = async (a: ChainApp) => {
    if (!a.path) return;
    try {
      const r = await api.openPath(a.path);
      toast(r?.ok ? `Проводник: ${a.path}` : `Песочница: проводник не открывается (${a.path})`);
    } catch (e) {
      toast.error((e as Error).message);
    }
  };
  return (
    <section data-testid="apps-page" className="flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto">
      <div className="flex flex-wrap items-center gap-2 border-b px-4 py-2.5">
        <Button size="sm" variant="ghost" data-testid="btn-apps-back" onClick={() => openApps(null)}><ChevronLeft />{T.capps_back}</Button>
        <div className="ml-auto flex items-center gap-1.5">
          <Tip text="Перечитать список и пути программ">
            <Button size="sm" variant="outline" data-testid="btn-apps-refresh" onClick={refetch}>
              {q.isFetching ? <Loader2 className="animate-spin" /> : <RotateCw />}Обновить
            </Button>
          </Tip>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button size="sm" data-testid="btn-apps-add" disabled={!!chain.service}><Plus />App.exe</Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem onSelect={() => file.current?.click()}>{T.capps_file}</DropdownMenuItem>
              <DropdownMenuItem data-testid="btn-apps-add-name" onSelect={() => { setExe(""); setTyping(true); }}>{T.capps_name}</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
          <input
            ref={file}
            type="file"
            accept=".exe"
            className="hidden"
            onChange={(e) => { const f = e.target.files?.[0]; if (f) add(f.name); e.target.value = ""; }}
          />
        </div>
      </div>
      <div className="mx-auto flex w-full max-w-[860px] flex-col gap-3 px-4 py-5">
        <div>
          <h2 className="text-xl font-semibold">Приложения цепочки</h2>
          <p className="mt-0.5 text-[13px] break-words whitespace-pre-wrap text-muted-foreground">{T.capps_sub(chain.name, chain.local_socks ?? "—", rows.length)}</p>
        </div>
        {chain.service && <p className="rounded-md bg-secondary px-3 py-2 text-xs text-muted-foreground">{T.service_locked}</p>}
        {rows.length === 0 ? (
          <div className="rounded-xl border bg-card p-6 text-center">
            <p className="text-sm">К этой цепочке не прикреплено ни одной программы</p>
            <p className="mt-1 text-xs text-muted-foreground">Нажмите "+ App.exe" - программа пойдёт через цепочку в TUN</p>
          </div>
        ) : (
          <ul className="overflow-hidden rounded-xl border bg-card">
            {rows.map((a) => {
              const title = a.name || a.label?.split("›").pop()?.trim() || a.sys;
              return (
                <li key={a.sys} data-testid="app-row" className="flex items-center gap-3 border-b px-4 py-2.5 last:border-0">
                  <span className="flex size-[34px] shrink-0 items-center justify-center rounded-lg text-sm font-bold text-[#0d1017]" style={{ background: colorOf(a.exe || a.sys) }}>
                    {(title.match(/[\p{L}\p{N}]/u)?.[0] ?? "?").toUpperCase()}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-baseline gap-x-2">
                      <span className="text-sm font-semibold">{title}</span>
                      <span className="text-xs text-muted-foreground">{a.exe || a.sys}{a.instance ? ` · ${a.instance}` : a.label ? ` · ${a.label.split("›")[0].trim()}` : ""}</span>
                      {a.others ? <span className="text-[11px] text-muted-foreground">+{a.others} цеп.</span> : null}
                    </div>
                    <div className="truncate font-mono text-[11px] text-muted-foreground" title={a.path ?? ""} style={{ direction: "rtl", textAlign: "left" }}>
                      {a.path ? (a.found === false ? `файл не найден: ${a.path}` : a.path) : "путь не найден - программа не запущена и не найдена в обычных папках"}
                    </div>
                    {a.source && <div className="text-[10px] text-muted-foreground/80">{SOURCE[a.source] ?? a.source}</div>}
                  </div>
                  <Tip text="Показать файл в Проводнике">
                    <span><Button size="xs" variant="secondary" data-testid="btn-app-reveal" disabled={!a.path} onClick={() => void reveal(a)}><FolderOpen />Папка</Button></span>
                  </Tip>
                  <Tip text={'Программа больше не идёт через эту цепочку (в "Приложениях" она остаётся)'}>
                    <Button size="xs" variant="destructive" data-testid="btn-app-detach" onClick={() => detach(a)}><Unlink />Отвязать</Button>
                  </Tip>
                </li>
              );
            })}
          </ul>
        )}
        <p className="text-xs text-muted-foreground">Через цепочку программы ходят в TUN "Приложений" (Watcher). Путь: из выбранного .exe, иначе - запущенный процесс, реестр, обычные папки установки.</p>
      </div>
      <Dialog open={typing} onOpenChange={setTyping}>
        <DialogContent data-testid="dlg-app-name" className="sm:max-w-[420px]">
          <DialogHeader><DialogTitle>{T.capps_name.replace("…", "")}</DialogTitle></DialogHeader>
          <label className="flex flex-col gap-1 text-[13px]">
            <span className="text-muted-foreground">{T.capps_name_prompt}</span>
            <Input data-testid="app-name-input" autoFocus value={exe} onChange={(e) => setExe(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") { setTyping(false); add(exe); } }} />
          </label>
          <DialogFooter>
            <Button variant="secondary" onClick={() => setTyping(false)}>{T.cancel}</Button>
            <Button data-testid="btn-app-name-ok" disabled={!exe.trim()} onClick={() => { setTyping(false); add(exe); }}>Добавить</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </section>
  );
}
