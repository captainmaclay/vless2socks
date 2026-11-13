import { useEffect, useState } from "react";
import { Check, Compass, Copy, CopyPlus, Globe, Layers, Link2, Loader2, MoreHorizontal, Pencil, Play, RotateCw, ShieldCheck, Square, Trash2, AppWindow } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { Tip } from "@/components/ui/tooltip";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";
import { api, useAct, useAppState } from "@/hooks";
import { useUi } from "@/store";
import { protoTitle, roleOf, T } from "@/texts";
import type { Chain, Hop } from "@/types";
import { CountryChip, HopFlags, nestedOf, PingBadge, STATE_TEXT, StateDot, statusText } from "./bits";
import { ChainGraph } from "./ChainGraph";
import { HopPanel } from "./HopMenu";
import { useChainActions } from "./ChainList";
import { useGlobe } from "./globe";
import { UnitsPanel } from "./Units";

function useCheckedAt(chain: Chain) {
  const [at, setAt] = useState<string>("");
  const sig = chain.hops.map((h) => h.ping_ms).join(",");
  useEffect(() => {
    if (chain.state === "up") setAt(new Date().toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit", second: "2-digit" }));
  }, [sig, chain.state]);
  if (chain.checked_at !== undefined) return chain.checked_at ?? "";
  return chain.state === "up" ? at : "";
}

export function ChainDetail({ chain }: { chain: Chain }) {
  const a = useChainActions();
  const act = useAct();
  const ui = useUi();
  const data = useAppState().data;
  const maxSubs = data?.meta?.max_subs ?? 2;
  const nodes = data?.nodes ?? [];
  const running = chain.state === "up" || chain.state === "starting";
  const at = useCheckedAt(chain);
  const total = chain.ping_ms ?? chain.hops.reduce((s, h) => s + (h.ping_ms ?? 0), 0);
  const anyDead = chain.hops.some((h) => h.status === "dead");
  const totalOk = chain.state === "up" && !anyDead;
  const nApps = chain.apps?.length ?? 0;
  const units = chain.units ?? [];
  const subsN = Math.max(0, units.length - 1);
  const serviceNode = chain.service_node ? nodes.find((n) => n.id === chain.service_node)?.name ?? chain.service_node : "";
  const addSub = () =>
    act(() => api.addSub(chain.id), (r) => {
      const c = r as Chain;
      const u = c?.units?.filter((x) => !x.main).at(-1);
      return T.sub_added(u?.bridge ?? u?.ref ?? "");
    });
  const standard = (on: boolean) => {
    if (on) return act(() => api.setStandard(chain.id, true), (r) => T.std_on(chain.name, Math.max(0, ((r as Chain)?.units?.length ?? 1) - 1)));
    ui.ask({
      title: T.ask_std_off(chain.name),
      action: "Удалить сабцепочки",
      testid: "dlg-confirm-std-off",
      onOk: () => act(() => api.setStandard(chain.id, false), T.std_off(chain.name)),
    });
  };
  const stateLabel =
    chain.state === "up" ? (anyDead ? T.fail : T.ok)
      : chain.state === "starting" ? T.starting
        : chain.state === "down" ? T.stopped
          : chain.state === "error" ? T.error : "—";

  return (
    <section data-testid="chain-detail" className="flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto">
      {/* header */}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b px-5 py-3">
        <StateDot state={chain.state} className="size-3" />
        <div className="min-w-0 flex-1 basis-[240px]">
          <Tip text={T.rename_tip.replace("{id}", chain.id)}>
            <h2 data-testid="chain-title" onDoubleClick={() => a.rename(chain)} className="cursor-text text-lg leading-6 font-semibold break-words">{chain.name}</h2>
          </Tip>
          <div className="flex flex-wrap items-center gap-x-2 text-xs text-muted-foreground">
            <span className="font-mono">{chain.id}</span>
            <span>·</span>
            <span>{STATE_TEXT[chain.state ?? "unknown"]}</span>
            {chain.owner && (<><span>·</span><span>{T.owner(chain.owner)}</span></>)}
            {chain.service && (<><span>·</span><Tip text={T.service_tip}><span className="text-peach">{T.service(serviceNode)}</span></Tip></>)}
            {chain.standard && (<><span>·</span><span className="text-ok">{T.std_toggle_n(units.length || maxSubs + 1)}</span></>)}
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {running ? (
            <Tip text={T.stop_tip}>
              <Button size="sm" variant="destructive" data-testid="btn-stop" onClick={() => a.stop(chain)}>
                {chain.state === "starting" ? <Loader2 className="animate-spin" /> : <Square />}{T.stop}
              </Button>
            </Tip>
          ) : (
            <Tip text={T.start_tip}><Button size="sm" variant="success" data-testid="btn-start" onClick={() => a.start(chain)}><Play />{T.start}</Button></Tip>
          )}
          <Tip text={T.auto_tip}>
            <label className="flex h-8 cursor-pointer items-center gap-2 rounded-md border bg-card px-2.5 text-[13px]">
              <Switch data-testid="switch-auto" checked={chain.enabled} onCheckedChange={(v) => act(() => api.setEnabled(chain.id, v), v ? "авто: держать поднятой" : "авто выключено")} />
              {T.auto}
            </label>
          </Tip>
          <Tip text={T.check_tip}><Button size="icon-sm" variant="outline" data-testid="btn-check" onClick={() => a.check(chain)}><RotateCw /></Button></Tip>
          <Tip text={T.chrome_tip}><Button size="sm" variant="outline" data-testid="btn-chrome" onClick={() => act(() => api.chrome(chain.id), `Chrome цепочки ${chain.name}: проверка IP…`)}><Compass />{T.chrome}</Button></Tip>
          <Tip text={T.copy_tip}><Button size="sm" variant="outline" data-testid="btn-clone" onClick={() => a.clone(chain)}><CopyPlus />{T.copy}</Button></Tip>
          <Tip text={T.capps_btn_tip}>
            <Button size="sm" variant="outline" data-testid="btn-apps" onClick={() => ui.openApps(chain.id)}><AppWindow />{nApps ? `App.exe · ${nApps}` : "App.exe"}</Button>
          </Tip>
          <DropdownMenu>
            <DropdownMenuTrigger asChild><Button size="icon-sm" variant="outline" data-testid="btn-chain-menu"><MoreHorizontal /></Button></DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-80">
              <DropdownMenuItem onSelect={() => a.rename(chain)}><Pencil />{T.rename}…</DropdownMenuItem>
              <DropdownMenuItem data-testid="menu-sub-add" disabled={!!chain.service || subsN >= maxSubs || chain.hops.length < 2} onSelect={() => void addSub()}>
                <Layers />{chain.service ? T.sub_add_no(T.service_locked) : subsN >= maxSubs ? T.sub_add_no(`не больше ${maxSubs}`) : T.sub_add}
              </DropdownMenuItem>
              <DropdownMenuItem data-testid="menu-standard" disabled={!!chain.service} onSelect={() => void standard(!chain.standard)}>
                <ShieldCheck className={chain.standard ? "text-ok" : undefined} />
                <span className="flex-1">{T.std_toggle_n(maxSubs + 1)}</span>
                {chain.standard && <Check className="text-ok" />}
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem variant="destructive" data-testid="menu-delete" onSelect={() => a.remove(chain)}><Trash2 />{T.delete_tip}</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>

      <div className="flex flex-col gap-4 px-5 py-4">
        <ChainGraph chain={chain} />

        {/* total line, as chain_strip "Итог:" */}
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5 text-[13px]">
          <span className="text-muted-foreground">{T.total}</span>
          <Globe className={cn("size-4", totalOk ? "text-ok" : chain.state === "up" ? "text-dead" : "text-muted-foreground")} />
          <span data-testid="chain-total" className={cn("font-medium", totalOk ? "text-ok" : chain.state === "up" || chain.state === "error" ? "text-dead" : "text-muted-foreground")}>{stateLabel}</span>
          {chain.state === "up" && total > 0 && (<><span className="text-muted-foreground">·</span><span className="font-mono tabular">{total} мс</span></>)}
          {chain.exit_ip && (<><span className="text-muted-foreground">·</span><CountryChip cc={chain.exit_country} /><span className="font-mono tabular">{chain.exit_ip}</span></>)}
          {at && <span className="text-muted-foreground">· проверено {at}</span>}
          {chain.error && <span className="text-dead">· {chain.error}{chain.retry_in ? ` (повтор через ${chain.retry_in} с)` : ""}</span>}
          {!chain.service && (
            <div className="ml-auto flex flex-wrap items-center gap-2">
              <Tip text={T.std_tip(maxSubs + 1)}>
                <label className="flex cursor-pointer items-center gap-2 text-[12.5px] text-muted-foreground">
                  <Switch data-testid="switch-standard" checked={!!chain.standard} onCheckedChange={(v) => void standard(v)} />
                  {T.std_toggle_n(maxSubs + 1)}
                </label>
              </Tip>
              <Tip text={T.sub_add_tip}>
                <span>
                  <Button size="xs" variant="outline" data-testid="btn-sub-add" disabled={subsN >= maxSubs || chain.hops.length < 2} onClick={() => void addSub()}><Layers />{T.sub_add}</Button>
                </span>
              </Tip>
            </div>
          )}
        </div>

        <UnitsPanel chain={chain} />

        <div className="grid grid-cols-1 gap-4 xl:grid-cols-[1fr_330px]">
          <HopTable chain={chain} />
          <Endpoints chain={chain} />
        </div>
      </div>
    </section>
  );
}

function HopRow({ chain, h }: { chain: Chain; h: Hop }) {
  const exit = h.index === chain.hops.length - 1;
  const role = roleOf(h.index, chain.hops.length);
  const globe = useGlobe(chain, h.index, role);
  const select = useUi((s) => s.select);
  const nested = nestedOf(h);
  return (
    <tr data-testid="hop-row" className="border-b last:border-0 hover:bg-accent/40">
      <td className="px-4 py-2 font-mono text-muted-foreground tabular">{h.index + 1}</td>
      <td className="px-2 py-2">
        <span className={cn("rounded px-1.5 py-px text-[10px] font-bold whitespace-nowrap", exit ? "bg-peach text-background" : "bg-primary text-primary-foreground")}>{role}</span>
      </td>
      <td className="min-w-[180px] px-2 py-2">
        <div className="flex items-center gap-1.5">
          <CountryChip cc={h.country} />
          <span className="line-clamp-2 break-words" title={h.label}>{h.label}</span>
        </div>
        {nested && (
          <button data-testid="hop-row-nested" onClick={() => select(nested.id)} className="mt-0.5 flex cursor-pointer items-center gap-1 text-[11px] text-primary hover:underline" title={T.nested_tip(nested.name, nested.text)}>
            <Link2 className="size-3" />⛓ {nested.name}
          </button>
        )}
        {h.note && <div className="text-[11px] text-muted-foreground">{h.note}</div>}
        {h.error && <div className="text-[11px] text-dead">{h.error}</div>}
      </td>
      <td className="px-2 py-2 whitespace-nowrap text-purple">
        {chain.service && h.index === 0 ? "🌉 мост" : protoTitle(h.type ?? "")}
        {h.socket && h.port ? <span className="ml-1 font-mono text-[11px] text-muted-foreground">:{h.port}</span> : null}
      </td>
      <td className="px-2 py-2"><HopFlags hop={h} /></td>
      <td className="px-2 py-2 whitespace-nowrap text-muted-foreground">{statusText(h.status)}</td>
      <td className="px-2 py-2 text-right"><PingBadge status={h.status} ms={h.ping_ms} /></td>
      <td className="px-1 py-1">
        <Tip text={T.globe_tip}>
          <Button size="icon-xs" variant="ghost" data-testid="hop-row-globe" onClick={() => void globe.run()}>
            {globe.busy || h.checking ? <Loader2 className="animate-spin" /> : <Globe />}
          </Button>
        </Tip>
      </td>
      <td className="px-2 py-1">
        <Popover>
          <PopoverTrigger asChild><Button size="icon-xs" variant="ghost" data-testid="hop-row-menu"><MoreHorizontal /></Button></PopoverTrigger>
          <PopoverContent align="end" className="max-h-[min(640px,var(--radix-popover-content-available-height))] w-[340px] overflow-y-auto" onOpenAutoFocus={(e) => e.preventDefault()}>
            <HopPanel chain={chain} hop={h} />
          </PopoverContent>
        </Popover>
      </td>
    </tr>
  );
}

function HopTable({ chain }: { chain: Chain }) {
  return (
    <div className="min-w-0 overflow-hidden rounded-xl border bg-card">
      <div className="flex flex-wrap items-center justify-between gap-x-3 border-b px-4 py-2.5">
        <h3 className="text-sm font-semibold">Звенья</h3>
        <span className="text-xs text-muted-foreground">щелчок по звену или ⋯ - меню · правая кнопка на схеме - тоже</span>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-[13px]">
          <thead>
            <tr className="border-b text-left text-[11px] tracking-wide text-muted-foreground uppercase">
              <th className="w-10 px-4 py-2 font-medium">#</th>
              <th className="px-2 py-2 font-medium">Роль</th>
              <th className="px-2 py-2 font-medium">Узел</th>
              <th className="px-2 py-2 font-medium">Тип</th>
              <th className="px-2 py-2 font-medium">Флаги</th>
              <th className="px-2 py-2 font-medium">Статус</th>
              <th className="px-2 py-2 text-right font-medium">Пинг</th>
              <th className="w-8 px-1 py-2" />
              <th className="w-10 px-2 py-2" />
            </tr>
          </thead>
          <tbody>
            {chain.hops.map((h) => <HopRow key={h.id} chain={chain} h={h} />)}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function CopyRow({ label, value, disabled }: { label: string; value: string; disabled?: boolean }) {
  const [done, setDone] = useState(false);
  const copy = () => {
    void navigator.clipboard?.writeText(value).catch(() => undefined);
    setDone(true);
    toast(`Скопировано: ${value}`);
    setTimeout(() => setDone(false), 1200);
  };
  return (
    <div className="flex items-center gap-2 rounded-lg border bg-background/50 py-1.5 pr-1.5 pl-3">
      <Badge variant="secondary" className="w-14">{label}</Badge>
      <span className={cn("min-w-0 flex-1 truncate font-mono text-[12.5px] tabular", disabled && "text-muted-foreground")}>{value}</span>
      <Button size="icon-xs" variant="ghost" disabled={disabled} onClick={copy}>{done ? <Check className="text-ok" /> : <Copy />}</Button>
    </div>
  );
}

function Endpoints({ chain }: { chain: Chain }) {
  const s = chain.local_socks, h = chain.local_http;
  return (
    <div className="flex flex-col gap-2 rounded-xl border bg-card p-4">
      <h3 className="text-sm font-semibold">Локальные порты</h3>
      <CopyRow label="SOCKS5" value={s ? `127.0.0.1:${s}` : "127.0.0.1:-"} disabled={!s} />
      <CopyRow label="HTTP" value={h ? `127.0.0.1:${h}` : "127.0.0.1:-"} disabled={!h} />
      <CopyRow label="URL" value={s ? `socks5://127.0.0.1:${s}` : "socks5://-"} disabled={!s} />
      <p className="text-xs text-muted-foreground">{s ? T.port_tip(s, h) : T.port_none_tip}</p>
    </div>
  );
}
