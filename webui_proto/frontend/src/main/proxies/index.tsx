/** Tab "Прокси" (req_proxies.md, SPEC decision 4): instead of Tk's pages of 10 notebook tabs - a side list with search
 * + the panel of the chosen node (#/proxies/<sid>). Actions of the tab reachable from anywhere by route:
 * #/proxies/_add (new empty VLESS node), _add_socks5 / _add_wireguard / _add_amneziawg / _add_openvpn, _batch (.conf),
 * _sub (subscription), _migrate (classic On-Bridge -> chains). */
import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, Link2, Package, Plus, Search } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { errText, useMainEvent } from "../api";
import { useShell, type TabKey } from "../store";
import { api, HOLD_TIP, holdLabel, useList, useProxiesEvents, useSetNode, type Row } from "./api";
import { ConfBatchDialog, SubscriptionDialog } from "./ImportDialogs";
import { MigrateDialog } from "./NodeDialogs";
import { NodePanel } from "./NodePanel";
import { UpstreamEditor, type EditorKind } from "./UpstreamDialogs";
import { TunBypassMark } from "../shared/systun";
import { ConfirmHost, MENU_ITEM, StatusDot } from "./ui";

type Modal = null | "batch" | "sub" | "migrate" | { add: EditorKind };
const PROTO_BADGE: Record<string, string> = { vless: "VLESS", socks5: "SOCKS", wireguard: "WG", amneziawg: "AWG", openvpn: "OVPN" };

export default function ProxiesTab() {
  const { sub, go } = useShell();
  const q = useList();
  const setNode = useSetNode();
  const [search, setSearch] = useState("");
  const [modal, setModal] = useState<Modal>(null);
  const [addOpen, setAddOpen] = useState(false);
  const items = useMemo(() => [...(q.data?.items ?? [])].sort((a, b) => a.order - b.order || a.sid.localeCompare(b.sid, "en", { numeric: true })), [q.data]);
  const wanted = sub[0];
  const action = wanted?.startsWith("_") ? wanted : undefined;
  const cur = items.find((n) => n.sid === wanted) ?? (action ? undefined : items[0]);
  const lastSid = useRef<string | undefined>(undefined);
  if (cur) lastSid.current = cur.sid;
  useProxiesEvents(cur?.sid);
  useMainEvent("navigate", (d: { tab?: string; sub?: string[] }) => { if (d?.tab) go(d.tab as TabKey, ...(d.sub ?? [])); });

  const addEmpty = async () => {
    try {
      const r = await api.add();
      setNode(r.node);
      go("proxies", r.node.sid);
      toast.success(`Добавлен ${r.node.name} :${r.node.port}`);
    } catch (e) { toast.error(errText(e)); }
  };

  useEffect(() => {   // route actions: run once, then show the node that was open
    if (!action) return;
    const back = () => history.replaceState(null, "", lastSid.current ? `#/proxies/${encodeURIComponent(lastSid.current)}` : "#/proxies");
    if (action === "_batch") setModal("batch");
    else if (action === "_sub") setModal("sub");
    else if (action === "_migrate") setModal("migrate");
    else if (action === "_add") void addEmpty();
    else if (action.startsWith("_add_")) setModal({ add: action.slice(5) as EditorKind });
    back();
    useShell.getState().sync();
  }, [action]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {   // #/proxies -> the first node (no history entry)
    if (!action && !wanted && cur && q.data) history.replaceState(null, "", `#/proxies/${encodeURIComponent(cur.sid)}`);
  }, [cur, wanted, q.data, action]);

  const s = search.trim().toLowerCase();
  const shown = s ? items.filter((n) => `${n.name} ${n.sid} ${n.port} ${n.country} ${n.proto} #${n.order}`.toLowerCase().includes(s)) : items;
  const afterDelete = (deleted: string[]) => {
    if (!cur || !deleted.includes(cur.sid)) return;
    const i = items.findIndex((n) => n.sid === cur.sid);
    const next = items.filter((n) => !deleted.includes(n.sid))[Math.max(0, i - 1)];
    go("proxies", ...(next ? [next.sid] : []));
  };
  const created = (sids: string[]) => { if (sids[0]) go("proxies", sids[0]); };

  if (q.isLoading) return <div className="p-6 text-muted-foreground">Загрузка...</div>;
  if (q.isError) return <div className="p-6 text-destructive" data-testid="proxies-error">{errText(q.error)}</div>;

  return (
    <div className="flex h-full min-h-0 max-md:flex-col" data-testid="proxies-page">
      <aside className="flex min-h-0 shrink-0 flex-col border-r bg-card/30 max-md:max-h-[38vh] max-md:border-r-0 max-md:border-b md:w-72">
        <div className="flex flex-wrap gap-1.5 p-2">
          <Popover open={addOpen} onOpenChange={setAddOpen}>
            <PopoverTrigger asChild>
              <Button size="sm" data-testid="proxies-add"><Plus />Добавить<ChevronDown className="opacity-60" /></Button>
            </PopoverTrigger>
            <PopoverContent align="start" className="w-56 p-1 text-sm" data-testid="proxies-add-menu">
              {([["socks5", "SOCKS5"], ["wireguard", "WireGuard"], ["amneziawg", "AmneziaWG"], ["openvpn", "OpenVPN"]] as const).map(([k, t]) => (
                <button key={k} type="button" className={MENU_ITEM} data-testid={`proxies-add-${k}`} onClick={() => { setAddOpen(false); setModal({ add: k }); }}>＋ {t}…</button>
              ))}
              <div className="my-1 h-px bg-border" />
              <button type="button" className={MENU_ITEM} data-testid="proxies-add-vless" onClick={() => { setAddOpen(false); void addEmpty(); }}>＋ Пустой узел (VLESS)</button>
            </PopoverContent>
          </Popover>
          <Button size="sm" variant="secondary" data-testid="proxies-conf-batch" onClick={() => setModal("batch")}><Package />Пакет .conf</Button>
          <Button size="sm" variant="secondary" data-testid="proxies-subscription" onClick={() => setModal("sub")}><Link2 />Подписка</Button>
          {(q.data?.classic_onbridge ?? 0) > 0 && (
            <Button size="sm" variant="ghost" className="text-slow" data-testid="proxies-migrate" onClick={() => setModal("migrate")}>Перенести On-Bridge ({q.data?.classic_onbridge})</Button>
          )}
        </div>
        <div className="relative px-2 pb-2">
          <Search className="pointer-events-none absolute top-2 left-4 size-4 text-muted-foreground" />
          <Input data-testid="proxies-search" className="h-8 pl-8" placeholder="Поиск: имя, порт, страна, протокол" value={search} onChange={(e) => setSearch(e.target.value)} />
        </div>
        <div className="px-3 pb-1 text-xs text-muted-foreground" data-testid="proxies-count">{s ? `${shown.length} из ${items.length}` : `Прокси: ${items.length}`}
          {q.data?.workspace && <span> · WorkSpace «{q.data.workspace.name}»</span>}</div>
        <nav className="min-h-0 flex-1 overflow-y-auto px-1.5 pb-2" role="tablist" aria-label="Прокси">
          {shown.map((n) => <Item key={n.sid} n={n} active={n.sid === cur?.sid} onClick={() => go("proxies", n.sid)} />)}
          {shown.length === 0 && <div className="p-3 text-center text-sm text-muted-foreground" data-testid="proxies-empty">{items.length ? "Ничего не найдено" : "Прокси нет - добавьте первый"}</div>}
        </nav>
      </aside>
      <main className="min-h-0 min-w-0 flex-1 overflow-y-auto">
        {cur ? <NodePanel key={cur.sid} sid={cur.sid} onDeleted={afterDelete} onMigrate={() => setModal("migrate")} />
          : <div className="p-6 text-muted-foreground">Выберите прокси слева</div>}
      </main>
      {modal === "batch" && <ConfBatchDialog onClose={() => setModal(null)} onCreated={created} />}
      {modal === "sub" && <SubscriptionDialog onClose={() => setModal(null)} onCreated={created} />}
      {modal === "migrate" && <MigrateDialog onClose={() => setModal(null)} />}
      {modal && typeof modal === "object" && (
        <UpstreamEditor kind={modal.add} onClose={() => setModal(null)} onSaved={(n) => { setNode(n); go("proxies", n.sid); }} />
      )}
      <ConfirmHost />
    </div>
  );
}

function Item({ n, active, onClick }: { n: Row; active: boolean; onClick: () => void }) {
  const dotState = n.state === "error" || (n.unhealthy && n.state !== "stopped" && n.state !== "stopping") ? "error" : n.state;
  return (
    <button type="button" role="tab" aria-selected={active} data-testid={`proxies-tab-${n.sid}`} data-active={active || undefined} onClick={onClick}
      className={cn("flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm transition-colors hover:bg-accent",
        active && "bg-primary/10 font-medium text-primary")}>
      <StatusDot state={dotState} />
      <span className="w-5 shrink-0 text-center" aria-hidden>{n.flag || "🌐"}</span>
      <span className="shrink-0 text-xs text-muted-foreground tabular">#{n.order}</span>
      <span className="min-w-0 flex-1 truncate" title={n.name}>{n.name}</span>
      {n.tun_bypass && <TunBypassMark testid={`proxies-direct-${n.sid}`} />}
      {n.hold && (
        <span title={HOLD_TIP[n.hold]} data-testid={`proxies-hold-${n.sid}`} data-hold={n.hold}
          className={cn("shrink-0 rounded px-1 text-[10px]", n.hold === "stop" ? "bg-destructive/15 text-destructive" : "bg-slow/15 text-slow")}>
          {n.hold === "stop" ? "⛔ стоп" : `⏸ ${n.hold_text ?? ""}`}<span className="sr-only"> {holdLabel(n)}</span>
        </span>
      )}
      <span className="shrink-0 text-xs text-muted-foreground tabular">:{n.port}</span>
      {n.proto && <span className="shrink-0 rounded bg-secondary px-1 text-[10px] text-secondary-foreground">{PROTO_BADGE[n.proto]}</span>}
    </button>
  );
}
