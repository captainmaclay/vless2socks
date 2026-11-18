/** Tab "Бэкап": master password (only has_password + fingerprint come back), folder + auto-backup, export,
 * restore (path field / file upload / list row - danger op), factory reset with typed DELETE. */
import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Eye, EyeOff, FolderOpen, Loader2, PackageOpen, RefreshCw, Save, ShieldAlert, Trash2, Upload, Zap } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { errText, mget, mpatch, mpost, mput, useMainEvent } from "../api";
import { Card, Field, PageHead } from "./ui";

export interface BackupState {
  dir: string; default_dir: string; auto_enabled: boolean; interval_hours: number; last_backup_time: string;
  has_password: boolean; fingerprint: string; mock?: boolean;
}
interface Item { filename: string; path: string; size_kb: number; modified: string }

const K = ["main", "backup"] as const;
const SHOWN = 12;

export async function fingerprint(pwd: string): Promise<string> {
  if (!pwd) return "";
  try {
    const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(pwd));
    const hex = [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
    return `${hex.slice(0, 4)} ${hex.slice(4, 8)} ${hex.slice(8, 12)} ${hex.slice(12, 16)}`.toUpperCase();
  } catch {
    return (await mpost<{ fingerprint: string }>("/backup/fingerprint", { password: pwd })).fingerprint;
  }
}

const fmtHours = (h: number) => String(h);

export default function BackupTab() {
  const qc = useQueryClient();
  const st = useQuery({ queryKey: [...K, "state"], queryFn: () => mget<BackupState>("/backup") });
  const list = useQuery({ queryKey: [...K, "list"], queryFn: () => mget<{ dir: string; items: Item[] }>("/backup/list") });
  const refresh = () => { void qc.invalidateQueries({ queryKey: [...K] }); };
  useMainEvent("backup", refresh);

  const [restore, setRestore] = useState<{ path?: string; open: boolean }>({ open: false });
  const [wipe, setWipe] = useState(false);
  const [askPwd, setAskPwd] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [all, setAll] = useState(false);

  const doExport = async (password?: string) => {
    setExporting(true);
    try {
      const r = await mpost<{ path: string; filename: string; last_backup_time: string }>("/backup/export", password ? { password } : {});
      toast.success(`Зашифрованный снимок успешно экспортирован: ${r.path}`);
      refresh();
    } catch (e) {
      toast.error(`Экспорт не удался: ${errText(e)}`);
    } finally {
      setExporting(false);
    }
  };
  const onExport = () => (st.data?.has_password ? void doExport() : setAskPwd(true));

  const items = list.data?.items ?? [];
  const shown = all ? items : items.slice(0, SHOWN);

  return (
    <div className="mx-auto max-w-[980px] space-y-4 p-4 sm:p-6" data-testid="bk-tab">
      <PageHead title="Зашифрованный бэкап и безопасность (AES-256-GCM)"
        sub="Экспорт зашифрованных снимков, защита мастер-паролем или заводской сброс чувствительных данных" />
      {st.isError && <div className="rounded-md border border-dead/40 p-3 text-sm text-dead" data-testid="bk-error">{errText(st.error)}</div>}

      {st.data && <PasswordCard st={st.data} onSaved={refresh} />}
      {st.data && (
        <FolderCard st={st.data} onChanged={refresh} exporting={exporting} onExport={onExport}
          onRestoreFile={() => setRestore({ open: true })} />
      )}

      <Card testid="bk-list" tone="ok" title="Доступные снимки в папке:"
        desc={list.data?.dir ? <span className="font-mono text-[12px] break-all">{list.data.dir}</span> : undefined}
        right={
          <Button size="xs" variant="outline" data-testid="bk-list-refresh" onClick={refresh}>
            <RefreshCw className={list.isFetching ? "animate-spin" : ""} />Обновить список
          </Button>
        }>
        {items.length === 0 ? (
          <p className="py-4 text-center text-[13px] text-muted-foreground" data-testid="bk-list-empty">
            {list.isLoading ? "Загрузка..." : "В этой папке пока нет файлов .hbak. Нажмите «Экспортировать снимок (.hbak)» для создания."}
          </p>
        ) : (
          <div className="divide-y rounded-md border">
            {shown.map((b) => (
              <div key={b.path} data-testid="bk-list-row" data-file={b.filename}
                className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 text-[13px] odd:bg-muted/30">
                <PackageOpen className="size-4 shrink-0 text-muted-foreground" />
                <span className="min-w-0 flex-1 font-mono text-[12.5px] font-medium break-all">{b.filename}</span>
                <span className="w-20 text-right text-muted-foreground tabular-nums">{b.size_kb} KB</span>
                <span className="w-36 text-muted-foreground tabular-nums">{b.modified}</span>
                <Button size="xs" variant="outline" data-testid="bk-list-restore" onClick={() => setRestore({ open: true, path: b.path })}>
                  <Zap />Восстановить
                </Button>
              </div>
            ))}
          </div>
        )}
        {items.length > SHOWN && (
          <Button size="xs" variant="ghost" className="mt-2" data-testid="bk-list-more" onClick={() => setAll((v) => !v)}>
            {all ? "Показать первые 12" : `Показать все (${items.length})`}
          </Button>
        )}
      </Card>

      <Card testid="bk-danger" tone="danger" title="⚠️ Опасная зона: Заводской сброс"
        desc="Принудительно останавливает все процессы SOCKS5 и удаляет все VLESS ссылки, аккаунты, сохранённые пароли и историю.">
        <Button variant="destructive" data-testid="bk-wipe" onClick={() => setWipe(true)}><Trash2 />Полная очистка / Заводской сброс</Button>
      </Card>

      <PasswordPrompt open={askPwd} onClose={() => setAskPwd(false)} onOk={(p) => { setAskPwd(false); void doExport(p); }} />
      <RestoreDialog open={restore.open} path={restore.path} hasPassword={!!st.data?.has_password}
        onClose={() => setRestore({ open: false })}
        onDone={(count) => {
          setRestore({ open: false });
          toast.success(`Восстановление успешно завершено! Загружено ${count} прокси-аккаунтов.`);
          void qc.invalidateQueries({ queryKey: ["main"] });
        }} />
      <WipeDialog open={wipe} onClose={() => setWipe(false)}
        onDone={() => {
          setWipe(false);
          toast.success("Все аккаунты и конфиденциальные данные успешно стёрты. Настройки сброшены.");
          void qc.invalidateQueries({ queryKey: ["main"] });
        }} />
    </div>
  );
}

function PasswordCard({ st, onSaved }: { st: BackupState; onSaved: () => void }) {
  const [pwd, setPwd] = useState("");
  const [show, setShow] = useState(false);
  const [fp, setFp] = useState("");
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    let live = true;
    void fingerprint(pwd.trim()).then((f) => { if (live) setFp(f); }).catch(() => { if (live) setFp(""); });
    return () => { live = false; };
  }, [pwd]);
  const save = async () => {
    if (!pwd.trim()) { toast.warning("Введите пароль перед сохранением"); return; }
    setSaving(true);
    try {
      await mput("/backup/password", { password: pwd.trim() });
      toast.success("Мастер-пароль успешно сохранён!");
      setPwd("");
      onSaved();
    } catch (e) {
      toast.error(errText(e));
    } finally {
      setSaving(false);
    }
  };
  return (
    <Card testid="bk-password" tone="info" title="🔑 Мастер-пароль шифрования"
      desc="Используется для генерации AES-256-GCM ключа через PBKDF2-HMAC-SHA256 (600 000 итераций). Нужен для бэкапов.">
      <div className="space-y-3">
        <Field label="Сохранённый пароль:">
          {st.has_password
            ? <Badge variant="ok" data-testid="bk-has-password">задан</Badge>
            : <Badge variant="dead" data-testid="bk-has-password">не задан</Badge>}
          <span className="text-[12.5px] text-muted-foreground">SHA-256 отпечаток:</span>
          <span className={`font-mono text-[13px] font-semibold ${st.fingerprint ? "text-ok" : "text-muted-foreground"}`} data-testid="bk-fingerprint">
            {st.fingerprint || "—"}
          </span>
        </Field>
        <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); void save(); }}>
          <span className="text-[12.5px] font-medium text-muted-foreground">{st.has_password ? "Новый пароль:" : "Пароль:"}</span>
          <div className="relative w-full max-w-[300px]">
            <Input data-testid="bk-pwd" type={show ? "text" : "password"} autoComplete="new-password" value={pwd}
              onChange={(e) => setPwd(e.target.value)} placeholder={st.has_password ? "пароль не показывается" : "введите пароль"}
              className="pr-9 font-mono" />
            <button type="button" data-testid="bk-pwd-eye" aria-label={show ? "Скрыть пароль" : "Показать пароль"}
              className="absolute top-1/2 right-2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
              onClick={() => setShow((v) => !v)}>{show ? <EyeOff className="size-4" /> : <Eye className="size-4" />}</button>
          </div>
          <Button type="submit" size="sm" variant="outline" data-testid="bk-pwd-save" disabled={saving}>
            {saving ? <Loader2 className="animate-spin" /> : <Save />}Сохранить пароль
          </Button>
          {pwd && (
            <span className="text-[12px] text-muted-foreground">
              отпечаток нового: <span className="font-mono font-semibold text-foreground" data-testid="bk-pwd-fp">{fp || "—"}</span>
            </span>
          )}
        </form>
      </div>
    </Card>
  );
}

function FolderCard({ st, onChanged, exporting, onExport, onRestoreFile }: {
  st: BackupState; onChanged: () => void; exporting: boolean; onExport: () => void; onRestoreFile: () => void;
}) {
  const [dir, setDir] = useState(st.dir);
  const [hours, setHours] = useState(fmtHours(st.interval_hours));
  const [hErr, setHErr] = useState("");
  useEffect(() => setDir(st.dir), [st.dir]);
  useEffect(() => setHours(fmtHours(st.interval_hours)), [st.interval_hours]);
  const patch = async (body: Partial<Record<"dir" | "auto_enabled" | "interval_hours", unknown>>, ok?: string) => {
    try {
      await mpatch("/backup", body);
      if (ok) toast.success(ok);
      onChanged();
      return true;
    } catch (e) {
      if (body.interval_hours !== undefined) setHErr(errText(e));
      else toast.error(errText(e));
      return false;
    }
  };
  const sentHours = useRef<string | null>(null);         // Enter then blur must not send the same value twice
  useEffect(() => { sentHours.current = null; }, [st.interval_hours]);
  const saveHours = async () => {
    const h = hours.trim();
    if (h === fmtHours(st.interval_hours) || h === sentHours.current) return;
    setHErr("");
    sentHours.current = h;
    await patch({ interval_hours: h }, `Интервал: ${h} ч`);
  };
  const dirty = dir.trim() !== st.dir;
  return (
    <Card testid="bk-folder" tone="info" title="Папка для бэкапов и автоматический бэкап">
      <div className="space-y-3">
        <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); if (dirty) void patch({ dir: dir.trim() }, "Папка сохранена"); }}>
          <span className="text-[12.5px] font-medium text-muted-foreground">Папка для бэкапов:</span>
          <Input data-testid="bk-dir" value={dir} onChange={(e) => setDir(e.target.value)} className="min-w-[220px] flex-1 font-mono text-[12.5px]" />
          <Button type="submit" size="sm" variant="outline" data-testid="bk-dir-save" disabled={!dirty || !dir.trim()}><FolderOpen />Сохранить папку</Button>
          {st.dir !== st.default_dir && (
            <Button type="button" size="sm" variant="ghost" data-testid="bk-dir-default" onClick={() => void patch({ dir: st.default_dir }, "Папка по умолчанию")}>По умолчанию</Button>
          )}
        </form>
        <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
          <label className="flex cursor-pointer items-center gap-2 text-[13px] font-medium">
            <Switch data-testid="bk-auto" checked={st.auto_enabled}
              onCheckedChange={(v) => void patch({ auto_enabled: v }, v ? "Автоматический бэкап включён" : "Автоматический бэкап выключен")} />
            Автоматический бэкап
          </label>
          <form className="flex items-center gap-2" onSubmit={(e) => { e.preventDefault(); void saveHours(); }}>
            <span className="text-[12.5px] font-medium text-muted-foreground">Интервал (часов):</span>
            <Input data-testid="bk-interval" value={hours} inputMode="decimal" onChange={(e) => { setHours(e.target.value); setHErr(""); sentHours.current = null; }}
              onBlur={() => void saveHours()} className="h-8 w-20 font-mono" aria-invalid={!!hErr} />
          </form>
          <span className={`text-[12.5px] ${st.last_backup_time !== "-" ? "text-ok" : "text-muted-foreground"}`} data-testid="bk-last">
            Последний бэкап: {st.last_backup_time || "-"}
          </span>
        </div>
        {hErr && <p className="text-[12.5px] text-dead" data-testid="bk-interval-err">{hErr}</p>}
        <p className="text-[12px] text-muted-foreground">
          Автоматически создавать зашифрованные снимки каждые N часов в фоновом режиме (требуется сохранённый пароль).
          {st.auto_enabled && !st.has_password && <span className="ml-1 text-slow" data-testid="bk-auto-nopwd">Пароль не сохранён - автобэкап не сработает.</span>}
        </p>
        <div className="flex flex-wrap gap-2 pt-1">
          <Button variant="success" data-testid="bk-export" disabled={exporting} onClick={onExport}>
            {exporting ? <Loader2 className="animate-spin" /> : <Save />}Экспортировать снимок (.hbak)
          </Button>
          <Button variant="outline" className="border-slow/50 text-slow hover:text-slow" data-testid="bk-restore-file" onClick={onRestoreFile}>
            <Upload />Выбрать и восстановить (.hbak)
          </Button>
        </div>
      </div>
    </Card>
  );
}

function PasswordPrompt({ open, onClose, onOk }: { open: boolean; onClose: () => void; onOk: (p: string) => void }) {
  const [v, setV] = useState("");
  useEffect(() => { if (open) setV(""); }, [open]);
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent data-testid="pwd-prompt" className="sm:max-w-[420px]">
        <DialogHeader>
          <DialogTitle>Мастер-пароль</DialogTitle>
          <DialogDescription>Пароль не сохранён. Введите пароль для этого снимка (он не будет сохранён).</DialogDescription>
        </DialogHeader>
        <form onSubmit={(e) => { e.preventDefault(); if (v.trim()) onOk(v.trim()); }} className="space-y-4">
          <Input data-testid="pwd-prompt-input" type="password" autoFocus value={v} onChange={(e) => setV(e.target.value)} className="font-mono" />
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={onClose}>Отмена</Button>
            <Button type="submit" data-testid="pwd-prompt-ok" disabled={!v.trim()}>Экспортировать</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

const toB64 = (buf: ArrayBuffer) => {
  const bytes = new Uint8Array(buf);
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
};

function RestoreDialog({ open, path, hasPassword, onClose, onDone }: {
  open: boolean; path?: string; hasPassword: boolean; onClose: () => void; onDone: (count: number) => void;
}) {
  const [p, setP] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [pwd, setPwd] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  useEffect(() => { if (open) { setP(path ?? ""); setFile(null); setPwd(""); setErr(""); } }, [open, path]);
  const fixed = !!path;
  const ready = (file || p.trim()) && (hasPassword || pwd.trim());
  const go = async () => {
    setBusy(true);
    setErr("");
    try {
      const extra = pwd.trim() ? { password: pwd.trim() } : {};
      const r = file
        ? await mpost<{ count: number }>("/backup/restore_upload", { filename: file.name, data_b64: toB64(await file.arrayBuffer()), ...extra })
        : await mpost<{ count: number }>("/backup/restore", { path: p.trim(), ...extra });
      onDone(r.count);
    } catch (e) {
      setErr(errText(e));
    } finally {
      setBusy(false);
    }
  };
  const name = useMemo(() => (file ? file.name : p.trim().split(/[\\/]/).pop() || ""), [file, p]);
  return (
    <Dialog open={open} onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent data-testid="bk-restore-dialog" className="sm:max-w-[560px]">
        <DialogHeader>
          <DialogTitle>Восстановить из снимка{name ? `: ${name}` : ""}</DialogTitle>
          <DialogDescription>
            Все прокси будут остановлены; instances.json, config.json, settings.json, история IP и файлы модов заменятся
            содержимым снимка. Отменить нельзя.
          </DialogDescription>
        </DialogHeader>
        <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); if (ready && !busy) void go(); }}>
          {!fixed && (
            <div className="space-y-2">
              <label className="block text-[12.5px] font-medium text-muted-foreground">Путь к файлу .hbak</label>
              <Input data-testid="bk-restore-path" value={file ? "" : p} disabled={!!file} placeholder="C:\\...\\vless2socks_backup_....hbak"
                onChange={(e) => setP(e.target.value)} className="font-mono text-[12.5px]" />
              <div className="flex flex-wrap items-center gap-2 text-[12.5px] text-muted-foreground">
                или
                <input ref={fileRef} type="file" accept=".hbak" className="hidden" data-testid="bk-restore-upload"
                  onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
                <Button type="button" size="xs" variant="outline" data-testid="bk-restore-pick" onClick={() => fileRef.current?.click()}>
                  <Upload />Загрузить файл...
                </Button>
                {file && (
                  <span data-testid="bk-restore-file-name" className="font-mono">{file.name} ({Math.round(file.size / 102.4) / 10} KB)
                    <button type="button" className="ml-1 underline" onClick={() => { setFile(null); if (fileRef.current) fileRef.current.value = ""; }}>убрать</button>
                  </span>
                )}
              </div>
            </div>
          )}
          {fixed && <p className="font-mono text-[12px] break-all text-muted-foreground" data-testid="bk-restore-target">{path}</p>}
          <div className="space-y-1">
            <label className="block text-[12.5px] font-medium text-muted-foreground">
              Мастер-пароль {hasPassword ? "(пусто - сохранённый)" : "(не сохранён - обязателен)"}
            </label>
            <Input data-testid="bk-restore-pwd" type="password" value={pwd} onChange={(e) => setPwd(e.target.value)} className="font-mono" />
          </div>
          {err && <p className="rounded-md bg-dead/10 p-2 text-[12.5px] text-dead" data-testid="bk-restore-err">{err}</p>}
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={onClose} disabled={busy}>Отмена</Button>
            <Button type="submit" variant="destructive" data-testid="bk-restore-confirm" disabled={!ready || busy}>
              {busy ? <Loader2 className="animate-spin" /> : <Zap />}Восстановить
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function WipeDialog({ open, onClose, onDone }: { open: boolean; onClose: () => void; onDone: () => void }) {
  const [v, setV] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (open) setV(""); }, [open]);
  const go = async () => {
    setBusy(true);
    try {
      await mpost("/backup/wipe", { confirm: "DELETE" });
      onDone();
    } catch (e) {
      toast.error(errText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open={open} onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent data-testid="wipe-dialog" className="sm:max-w-[480px]">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 text-dead"><ShieldAlert className="size-5" />Заводской сброс</DialogTitle>
          <DialogDescription>
            Вы уверены, что хотите сбросить все настройки прокси и удалить все аккаунты? Останется один System Proxy
            127.0.0.1:1015, мастер-пароль будет удалён.
          </DialogDescription>
        </DialogHeader>
        <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); if (v === "DELETE" && !busy) void go(); }}>
          <label className="block text-[13px]">ФИНАЛЬНОЕ ПОДТВЕРЖДЕНИЕ: введите слово <b className="font-mono">DELETE</b> для безвозвратного удаления:</label>
          <Input data-testid="wipe-input" value={v} onChange={(e) => setV(e.target.value)} autoFocus className="font-mono" autoComplete="off" />
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={onClose} disabled={busy}>Отмена</Button>
            <Button type="submit" variant="destructive" data-testid="wipe-confirm" disabled={v !== "DELETE" || busy}>
              {busy ? <Loader2 className="animate-spin" /> : <Trash2 />}Стереть всё
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
