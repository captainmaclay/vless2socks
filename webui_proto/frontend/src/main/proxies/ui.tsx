/** Small shared pieces of the Прокси tab: SecretField, StatusDot, Field, Section, ConfirmHost. */
import { useEffect, useRef, useState } from "react";
import { Copy, Eye, EyeOff, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { errText } from "../api";
import { useConfirm, type NodeState } from "./api";

/** Secret input: masked; a saved value is never sent to the page - the placeholder says it is kept, an empty field
 * means "leave as it is". 👁 asks the backend explicitly (reveal) when given, otherwise toggles the typed text. */
export function SecretField({ value, onChange, saved, reveal, copy, testid, placeholder, className, multiline, rows = 4 }: {
  value: string; onChange: (v: string) => void; saved?: boolean; testid: string; placeholder?: string; className?: string;
  reveal?: () => Promise<string>; copy?: () => Promise<string>; multiline?: boolean; rows?: number;
}) {
  const [shown, setShown] = useState(false);
  const [busy, setBusy] = useState(false);
  const revealed = useRef<string | null>(null);
  const hide = () => {   // a revealed, untouched saved value leaves the page again
    setShown(false);
    if (revealed.current !== null && value === revealed.current) onChange("");
    revealed.current = null;
  };
  const hideRef = useRef(hide);
  hideRef.current = hide;
  useEffect(() => {   // a revealed secret hides itself after 30 s
    if (!shown) return;
    const t = setTimeout(() => hideRef.current(), 30_000);
    return () => clearTimeout(t);
  }, [shown]);
  const ph = saved ? "•••••••• сохранено (пустое поле = оставить как есть)" : (placeholder ?? "");
  const toggle = async () => {
    if (shown) { hide(); return; }
    if (reveal && !value) {
      setBusy(true);
      try { const v = await reveal(); revealed.current = v; onChange(v); } catch (e) { toast.error(errText(e)); setBusy(false); return; }
      setBusy(false);
    }
    setShown(true);
  };
  const doCopy = async () => {
    try {
      const text = value || (copy ? await copy() : "");
      if (!text) { toast.error("Нечего копировать"); return; }
      await navigator.clipboard.writeText(text);
      toast.success("Скопировано в буфер");
    } catch (e) { toast.error(`Не удалось скопировать: ${errText(e)}`); }
  };
  const common = { "data-testid": testid, "data-secret": "1", "data-shown": shown || undefined, value, placeholder: ph,
    autoComplete: "off", spellCheck: false, onChange: (e: { target: { value: string } }) => onChange(e.target.value) };
  return (
    <div className={cn("flex min-w-0 items-start gap-1", className)}>
      {multiline ? (
        <textarea {...common} rows={rows}
          className={cn(rows > 2 ? "min-h-20" : "min-h-9", "w-full min-w-0 rounded-md border bg-background px-2 py-1.5 font-mono text-xs outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40",
            !shown && "[-webkit-text-security:disc]")} />
      ) : (
        <Input {...common} type={shown ? "text" : "password"} className="min-w-0 flex-1 font-mono text-xs" />
      )}
      <Tip text={shown ? "Скрыть" : reveal ? "Показать сохранённое (отдельный запрос)" : "Показать"}>
        <Button type="button" size="icon-sm" variant="ghost" data-testid={`${testid}-reveal`} aria-label="Показать / скрыть" onClick={() => void toggle()}>
          {busy ? <Loader2 className="animate-spin" /> : shown ? <EyeOff /> : <Eye />}
        </Button>
      </Tip>
      {(copy || value) && (
        <Tip text="Копировать (без показа)">
          <Button type="button" size="icon-sm" variant="ghost" data-testid={`${testid}-copy`} aria-label="Копировать" onClick={() => void doCopy()}><Copy /></Button>
        </Tip>
      )}
    </div>
  );
}

const DOT: Record<string, string> = {
  running: "bg-ok", starting: "bg-slow animate-pulse", stopping: "bg-slow animate-pulse", error: "bg-dead",
  reserved: "bg-peach", stopped: "bg-muted-foreground/40",
};
export function StatusDot({ state, testid, className }: { state: NodeState; testid?: string; className?: string }) {
  return <span data-testid={testid} data-state={state} aria-hidden className={cn("inline-block size-2.5 shrink-0 rounded-full", DOT[state] ?? DOT.stopped, className)} />;
}

export function Section({ title, children, className, testid, right }: { title: string; children: React.ReactNode; className?: string; testid?: string; right?: React.ReactNode }) {
  return (
    <section className={cn("rounded-lg border bg-card/40 p-3", className)} data-testid={testid}>
      <div className="mb-2 flex items-center gap-2 text-xs font-medium uppercase tracking-wide text-muted-foreground">
        <span className="flex-1">{title}</span>{right}
      </div>
      {children}
    </section>
  );
}

export function Field({ label, children, className, error }: { label: string; children: React.ReactNode; className?: string; error?: string }) {
  return (
    <label className={cn("flex min-w-0 flex-col gap-1 text-xs", className)}>
      <span className="text-muted-foreground">{label}</span>
      {children}
      {error && <span className="text-destructive">{error}</span>}
    </label>
  );
}

export function ErrorLine({ text, testid }: { text?: string; testid: string }) {
  if (!text) return null;
  return <div className="rounded-md bg-destructive/10 px-2 py-1.5 text-xs text-destructive" data-testid={testid}>{text}</div>;
}

/** The tab's single confirm dialog (askConfirm). */
export function ConfirmHost() {
  const { req, set } = useConfirm();
  const close = (v: boolean) => { req?.resolve(v); set(null); };
  return (
    <Dialog open={!!req} onOpenChange={(o) => { if (!o) close(false); }}>
      <DialogContent data-testid="confirm-dialog">
        <DialogHeader>
          <DialogTitle>{req?.title}</DialogTitle>
          <DialogDescription className="whitespace-pre-line" data-testid="confirm-text">{req?.text}</DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="secondary" data-testid="confirm-cancel" onClick={() => close(false)}>Отмена</Button>
          <Button variant={req?.danger ? "destructive" : "default"} data-testid="confirm-ok" onClick={() => close(true)}>{req?.ok ?? "OK"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** host / port of the listener: stricter than Tk (SPEC 4): host without spaces, port 1..55535 (HTTP = port + 10000). */
export function listenError(host: string, port: string): string {
  if (/\s/.test(host.trim()) || /[/@?#]/.test(host)) return "Некорректный адрес (host)";
  if (!/^\d+$/.test(port.trim())) return "Порт - целое число 1..55535";
  const p = Number(port);
  if (p < 1 || p > 55535) return "Порт - целое число 1..55535 (HTTP-порт = порт + 10000)";
  return "";
}

export function portError(port: string | number | undefined): string {
  const s = String(port ?? "").trim();
  if (!/^\d+$/.test(s) || Number(s) < 1 || Number(s) > 65535) return "Укажите порт 1-65535";
  return "";
}

/** A row of the tab's small popover menus. */
export const MENU_ITEM = "flex w-full cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-left hover:bg-accent focus-visible:bg-accent outline-none";
