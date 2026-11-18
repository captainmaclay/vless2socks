/** Batch of .conf (ConfBatchDialog: files / .zip / pasted text -> rows; the links stay on the server under a token,
 * the page never sees a key or a link) and the subscription wizard (SubscriptionDialog, VLESS only). */
import { useMemo, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { FileUp, Loader2, X } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { errText } from "../api";
import { api, fileB64, QK, useGroups, type B64File, type BatchRow, type SubPreview, type SubResult } from "./api";
import { ErrorLine } from "./ui";

export function ConfBatchDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (sids: string[]) => void }) {
  const qc = useQueryClient();
  const [files, setFiles] = useState<B64File[]>([]);
  const [text, setText] = useState("");
  const [token, setToken] = useState("");
  const [rows, setRows] = useState<BatchRow[]>([]);
  const [checked, setChecked] = useState<Record<number, boolean>>({});
  const [names, setNames] = useState<Record<number, string>>({});
  const [removed, setRemoved] = useState<Set<number>>(new Set());
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [over, setOver] = useState(false);
  const pick = useRef<HTMLInputElement>(null);

  /** Every new source re-reads all of them: one token covers the whole list, row numbers stay. */
  const read = async (fs: B64File[], t: string) => {
    setBusy(true); setErr("");
    try {
      const r = await api.batchRead(t, fs);
      setToken(r.token);
      setRows(r.rows);
      setChecked((o) => Object.fromEntries(r.rows.map((x) => [x.i, x.i in o ? o[x.i] : x.checked])));
      setFiles(fs);
    } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  };
  const addFiles = async (list: FileList | File[]) => {
    const fs = [...files];
    for (const f of Array.from(list)) fs.push(await fileB64(f));
    await read(fs, text);
  };
  const shown = rows.filter((r) => !removed.has(r.i));
  const chosen = shown.filter((r) => checked[r.i] && !r.error);
  const status = (r: BatchRow) => (r.error ? `ошибка: ${r.error}` : r.duplicate ? `дубликат${typeof r.duplicate === "string" ? `: ${r.duplicate}` : ""}` : "готово");
  const add = async () => {
    setBusy(true); setErr("");
    try {
      const r = await api.batchAdd(token, chosen.map((x) => ({ i: x.i, name: (names[x.i] ?? x.name).trim() })));
      toast.success(`Добавлено прокси: ${r.created.length} (порты ${r.created.map((c) => c.port).join(", ")})`);
      void qc.invalidateQueries({ queryKey: QK.list });
      onCreated(r.created.map((c) => c.sid));
      onClose();
    } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  };
  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent className="max-h-[92vh] overflow-y-auto sm:max-w-3xl" data-testid="cb-dialog"
        onPaste={(e) => { const fl = e.clipboardData?.files; if (fl && fl.length) { e.preventDefault(); void addFiles(fl); } }}>
        <DialogHeader>
          <DialogTitle>Пакетное добавление .conf</DialogTitle>
          <DialogDescription>WireGuard / AmneziaWG / AirVPN: файлы .conf, архивы .zip или текст конфигурации. Ключи и ссылки в окне не показываются.</DialogDescription>
        </DialogHeader>
        <div data-testid="cb-drop" role="button" tabIndex={0}
          onClick={() => pick.current?.click()} onKeyDown={(e) => { if (e.key === "Enter") pick.current?.click(); }}
          onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)}
          onDrop={(e) => { e.preventDefault(); setOver(false); if (e.dataTransfer.files.length) void addFiles(e.dataTransfer.files); }}
          className={cn("flex cursor-pointer flex-col items-center gap-1 rounded-lg border-2 border-dashed p-5 text-sm text-muted-foreground", over && "border-primary bg-primary/5")}>
          <FileUp className="size-6" />Перетащите сюда файлы .conf / .zip или щёлкните
          <input ref={pick} type="file" multiple accept=".conf,.zip" className="hidden" data-testid="cb-pick"
            onChange={(e) => { const fl = e.target.files; if (fl?.length) void addFiles(Array.from(fl)); e.target.value = ""; }} />
        </div>
        <div className="grid gap-1.5">
          <textarea data-testid="cb-text" rows={3} value={text} onChange={(e) => setText(e.target.value)} placeholder="...или вставьте текст [Interface] / ссылки wireguard:// amneziawg://"
            className="w-full rounded-md border bg-background px-2 py-1.5 font-mono text-xs [-webkit-text-security:disc]" />
          <div className="flex justify-end"><Button size="xs" variant="secondary" data-testid="cb-read-text" disabled={busy || !text.trim()} onClick={() => void read(files, text)}>Разобрать текст</Button></div>
        </div>
        {shown.length > 0 && (
          <div className="max-h-[40vh] overflow-auto rounded-md border">
            <table className="w-full text-xs">
              <tbody>
                {shown.map((r) => (
                  <tr key={r.i} className="border-t first:border-t-0" data-testid={`cb-row-${r.i}`} data-error={!!r.error || undefined} data-dup={!!r.duplicate || undefined}>
                    <td className="p-1.5"><input type="checkbox" data-testid={`cb-row-check-${r.i}`} disabled={!!r.error} checked={!!checked[r.i] && !r.error}
                      onChange={(e) => setChecked((o) => ({ ...o, [r.i]: e.target.checked }))} /></td>
                    <td className="p-1.5"><span className={cn("rounded px-1 font-mono text-[10px]", r.error ? "bg-dead/15 text-dead" : "bg-primary/15 text-primary")}>{r.badge}</span></td>
                    <td className="p-1.5"><Input data-testid={`cb-row-name-${r.i}`} className="h-7 text-xs" disabled={!!r.error} value={names[r.i] ?? r.name} onChange={(e) => setNames((o) => ({ ...o, [r.i]: e.target.value }))} /></td>
                    <td className="p-1.5 text-muted-foreground">{r.type_title}</td>
                    <td className="p-1.5 font-mono">{r.endpoint}</td>
                    <td className={cn("p-1.5", r.error ? "text-dead" : r.duplicate ? "text-slow" : "text-ok")} data-testid={`cb-row-status-${r.i}`}>{status(r)}</td>
                    <td className="p-1.5"><Button size="icon-xs" variant="ghost" data-testid={`cb-row-remove-${r.i}`} aria-label="Убрать из списка"
                      onClick={() => setRemoved((o) => new Set(o).add(r.i))}><X /></Button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <ErrorLine testid="cb-error" text={err} />
        <DialogFooter className="items-center sm:justify-between">
          <span className="text-sm" data-testid="cb-count">Будет добавлено: {chosen.length}</span>
          <div className="flex gap-2">
            <Button variant="secondary" onClick={onClose}>Закрыть</Button>
            <Button data-testid="cb-add" disabled={busy || chosen.length === 0} onClick={() => void add()}>{busy && <Loader2 className="animate-spin" />}Добавить</Button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function SubscriptionDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (sids: string[]) => void }) {
  const qc = useQueryClient();
  const groups = useGroups();
  const [step, setStep] = useState(1);
  const [url, setUrl] = useState("");
  const [pv, setPv] = useState<SubPreview | null>(null);
  const [gmode, setGmode] = useState<"existing" | "new">("existing");
  const [gid, setGid] = useState("");
  const [gname, setGname] = useState("");
  const [startAfter, setStartAfter] = useState(false);
  const [res, setRes] = useState<SubResult | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const gl = useMemo(() => groups.data ?? [], [groups.data]);

  const next = async () => {
    setErr("");
    if (step === 1) { setStep(2); return; }
    if (step === 2) {
      if (!/^https?:\/\//i.test(url.trim())) { setErr("Введите URL, начинающийся с http:// или https://"); return; }
      setBusy(true);
      try { setPv(await api.subPreview(url.trim())); setStep(3); } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
    }
  };
  const add = async () => {
    if (!pv) return;
    if (gmode === "new" && !gname.trim()) { setErr("Имя группы не может быть пустым"); return; }
    setBusy(true); setErr("");
    try {
      const body: Record<string, unknown> = { token: pv.token, start_after: startAfter };
      if (gmode === "new") body.new_group = gname.trim();
      else if (gid) body.group_id = gid;
      const r = await api.subAdd(body);
      setRes(r); setStep(4);
      void qc.invalidateQueries({ queryKey: QK.list });
      void qc.invalidateQueries({ queryKey: QK.groups });
      onCreated(r.created);
    } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  };
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !busy) onClose(); }}>
      <DialogContent data-testid="sub-dialog">
        <DialogHeader>
          <DialogTitle>Добавить подписку</DialogTitle>
          <DialogDescription data-testid="sub-step" data-step={step}>Шаг {Math.min(step, 3)} из 3{step === 4 ? " - готово" : ""}</DialogDescription>
        </DialogHeader>
        {step === 1 && (
          <div className="grid gap-2 text-sm">
            <label className="flex items-center gap-2"><input type="radio" checked readOnly data-testid="sub-type-vless" />Подписка с VLESS-прокси</label>
            <div className="text-xs text-muted-foreground">vmess / trojan / ss и другие типы не поддерживаются - такие ссылки будут пропущены.</div>
          </div>
        )}
        {step === 2 && (
          <div className="grid gap-1.5 text-sm">
            <span className="text-xs text-muted-foreground">URL подписки (загружается напрямую, затем через работающие прокси)</span>
            <Input autoFocus data-testid="sub-url" value={url} type="password" autoComplete="off" placeholder="https://example.org/sub/…"
              onChange={(e) => setUrl(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") void next(); }} />
          </div>
        )}
        {step === 3 && pv && (
          <div className="grid gap-3 text-sm">
            <div data-testid="sub-preview" data-count={pv.count}>
              {pv.url_host}: новых VLESS - <b>{pv.count}</b>; пропущено: дубликатов {pv.duplicates}, других типов {pv.unsupported}, битых {pv.invalid}
              <div className="text-xs text-muted-foreground">Загружено: {pv.route}</div>
            </div>
            {pv.count === 0 ? <div className="text-destructive" data-testid="sub-no-links">Нет новых vless-прокси</div> : (
              <>
                <label className="flex items-center gap-2"><input type="radio" data-testid="sub-group-existing" checked={gmode === "existing"} onChange={() => setGmode("existing")} />Существующая группа
                  <select data-testid="sub-group-select" className="ml-2 h-8 rounded-md border bg-background px-2" value={gid} disabled={gmode !== "existing"} onChange={(e) => setGid(e.target.value)}>
                    <option value="">Unsorted</option>
                    {gl.map((g) => <option key={g.id} value={g.id}>{g.name}</option>)}
                  </select>
                </label>
                <label className="flex items-center gap-2"><input type="radio" data-testid="sub-group-new" checked={gmode === "new"} onChange={() => setGmode("new")} />Новая группа
                  <Input data-testid="sub-group-name" className="ml-2 h-8 flex-1" value={gname} disabled={gmode !== "new"} onChange={(e) => setGname(e.target.value)} />
                </label>
                <label className="flex items-center gap-2"><input type="checkbox" data-testid="sub-start-after" checked={startAfter} onChange={(e) => setStartAfter(e.target.checked)} />Сразу запустить добавленные прокси</label>
              </>
            )}
          </div>
        )}
        {step === 4 && res && (
          <div className="rounded-md bg-ok/10 px-3 py-2 text-sm" data-testid="sub-result">
            Добавлено прокси: <b>{res.created.length}</b> (порты {res.ports.join(", ")}), группа «{res.group_name}».
          </div>
        )}
        <ErrorLine testid="sub-error" text={err} />
        <DialogFooter>
          {step > 1 && step < 4 && <Button variant="ghost" data-testid="sub-back" disabled={busy} onClick={() => { setErr(""); setStep(step - 1); }}>Назад</Button>}
          <Button variant="secondary" disabled={busy} onClick={onClose}>{step === 4 ? "Закрыть" : "Отмена"}</Button>
          {step < 3 && <Button data-testid="sub-next" disabled={busy} onClick={() => void next()}>{busy && <Loader2 className="animate-spin" />}Далее</Button>}
          {step === 3 && <Button data-testid="sub-add" disabled={busy || !pv?.count} onClick={() => void add()}>{busy && <Loader2 className="animate-spin" />}Добавить</Button>}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
