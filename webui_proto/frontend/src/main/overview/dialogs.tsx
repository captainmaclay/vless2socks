/** Обзор: imperative prompt / choice dialogs (one host for the tab) + the flows built on them
 * (new group, delete proxies, delete group). */
import { useEffect, useState } from "react";
import { create } from "zustand";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { errText } from "../api";
import { api } from "./api";

export interface Choice { value: string; label: string; variant?: "default" | "destructive" | "outline" | "secondary"; testid?: string }
interface PromptSpec {
  kind: "prompt"; title: string; text?: string; value?: string; testid: string;
  /** null = ok (close), string = error text (the dialog stays open, as the Tk prompts with retry) */
  submit: (v: string) => Promise<string | null>;
}
interface ChoiceSpec { kind: "choice"; title: string; text: string; choices: Choice[]; testid: string; resolve: (v: string | null) => void }
type Spec = PromptSpec | ChoiceSpec;

const useDlg = create<{ spec: Spec | null; set: (s: Spec | null) => void }>((set) => ({ spec: null, set: (spec) => set({ spec }) }));

/** Ask with buttons; resolves the chosen value or null (Esc / close / cancel). */
export function choose(title: string, text: string, choices: Choice[], testid = "ov-confirm"): Promise<string | null> {
  return new Promise((resolve) => useDlg.getState().set({ kind: "choice", title, text, choices, testid, resolve }));
}
export const confirmYes = (title: string, text: string, yes = "Да", testid = "ov-confirm", destructive = false) =>
  choose(title, text, [
    { value: "no", label: "Отмена", variant: "outline", testid: `${testid}-no` },
    { value: "yes", label: yes, variant: destructive ? "destructive" : "default", testid: `${testid}-yes` },
  ], testid).then((v) => v === "yes");

/** Text prompt; `submit` returns an error text to keep the dialog open. */
export function prompt(title: string, text: string, value: string, submit: PromptSpec["submit"], testid = "ov-prompt") {
  useDlg.getState().set({ kind: "prompt", title, text, value, submit, testid });
}

export function DialogHost() {
  const { spec, set } = useDlg();
  const [val, setVal] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => { setVal(spec?.kind === "prompt" ? spec.value ?? "" : ""); setErr(""); setBusy(false); }, [spec]);
  const close = (v: string | null) => {
    if (spec?.kind === "choice") spec.resolve(v);
    set(null);
  };
  const submit = async () => {
    if (spec?.kind !== "prompt" || busy) return;
    setBusy(true);
    try {
      const e = await spec.submit(val);
      if (e) setErr(e);
      else set(null);
    } catch (e) {
      setErr(errText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open={!!spec} onOpenChange={(o) => { if (!o) close(null); }}>
      {spec && (
        <DialogContent data-testid={spec.testid} onOpenAutoFocus={(e) => { if (spec.kind === "choice") e.preventDefault(); }}>
          <DialogHeader>
            <DialogTitle>{spec.title}</DialogTitle>
            {spec.text && <DialogDescription className="whitespace-pre-line">{spec.text}</DialogDescription>}
          </DialogHeader>
          {spec.kind === "prompt" ? (
            <form onSubmit={(e) => { e.preventDefault(); void submit(); }} className="grid gap-2">
              <Input autoFocus value={val} onChange={(e) => { setVal(e.target.value); setErr(""); }} data-testid={`${spec.testid}-input`} />
              {err && <div className="text-[13px] text-destructive" data-testid={`${spec.testid}-error`}>{err}</div>}
              <DialogFooter>
                <Button type="button" variant="outline" onClick={() => close(null)} data-testid={`${spec.testid}-cancel`}>Отмена</Button>
                <Button type="submit" disabled={busy} data-testid={`${spec.testid}-ok`}>OK</Button>
              </DialogFooter>
            </form>
          ) : (
            <DialogFooter className="flex-wrap">
              {spec.choices.map((c) => (
                <Button key={c.value} variant={c.variant ?? "default"} onClick={() => close(c.value)} data-testid={c.testid}>{c.label}</Button>
              ))}
            </DialogFooter>
          )}
        </DialogContent>
      )}
    </Dialog>
  );
}

/** "➕ Новая группа…": create (+ add the proxies); name errors keep the prompt open. */
export async function newGroupFlow(sids: string[], done: () => void) {
  const { suggest } = await api.groups().catch(() => ({ suggest: "Группа 1" }));
  const text = sids.length > 1 ? `Создать новую группу для выбранных прокси (${sids.length} шт.).\nНазвание группы:` : "Название группы:";
  prompt("Новая группа", text, suggest, async (name) => {
    try {
      const r = await api.groupCreate(name, sids);
      toast.success(sids.length ? `Добавлено в «${r.group.name}»: ${r.added}` : `Группа «${r.group.name}» создана`);
      done();
      return null;
    } catch (e) {
      return errText(e);
    }
  }, "ov-new-group");
}

export function renameGroupFlow(gid: string, cur: string, done: () => void) {
  prompt("Переименование группы", "Новое название группы:", cur, async (name) => {
    try {
      await api.groupRename(gid, name);
      done();
      return null;
    } catch (e) {
      return errText(e);
    }
  }, "ov-rename-group");
}

/** delete_group_flow: confirm; empty - delete; else "with proxies" / "only the section" / cancel. */
export async function deleteGroupFlow(gid: string, name: string, done: () => void) {
  if (!(await confirmYes("Удаление группы", `Вы уверены, что хотите удалить группу «${name}»?`, "Удалить", "ov-del-group", true))) return;
  try {
    const p = await api.groupDeletePreview(gid);
    let mode: "only" | "with_proxies" = "only";
    if (p.members) {
      const c = await choose("Удаление группы", `В группе «${name}» прокси: ${p.members}. Что сделать?`, [
        { value: "with", label: "🗑 Удалить вместе со всеми прокси", variant: "destructive", testid: "ov-del-group-with" },
        { value: "only", label: "📂 Удалить только раздел, прокси → в Unsorted", testid: "ov-del-group-only" },
        { value: "no", label: "Отмена", variant: "outline", testid: "ov-del-group-cancel" },
      ], "ov-del-group-mode");
      if (c !== "with" && c !== "only") return;
      if (c === "with") {
        if (p.exclusive.length) {
          const list = p.exclusive.slice(0, 15).map((n) => `• ${n.name} (:${n.port})`).join("\n");
          const kept = p.shared.length ? `\n\nПрокси, которые есть в других группах (${p.shared.length}), только покинут эту группу.` : "";
          if (!(await confirmYes("Удаление прокси", `Удалить эти прокси безвозвратно (${p.exclusive.length} шт.)?\n${list}${kept}`, "Удалить", "ov-del-group-proxies", true))) return;
        }
        mode = "with_proxies";
      }
    }
    const r = await api.groupDelete(gid, mode);
    toast.success(r.deleted_proxies.length ? `Группа «${name}» удалена вместе с прокси: ${r.deleted_proxies.length}` : `Группа «${name}» удалена`);
  } catch (e) {
    toast.error(errText(e));
  }
  done();
}

/** delete_proxies_flow: WorkSpace -> 3 buttons; protected -> refuse all; the last -> refuse; else confirm. */
export async function deleteProxiesFlow(sids: string[], done: () => void) {
  try {
    const p = await api.deletePreview(sids);
    const list = p.items.slice(0, 15).map((n) => `• ${n.name} (:${n.port})`).join("\n") + (p.items.length > 15 ? `\n… +${p.items.length - 15}` : "");
    if (p.ws) {
      const c = await choose("Удаление прокси", `Прокси в WorkSpace «${p.ws.name}»:\n${list}\n\nУбрать их из WorkSpace или удалить полностью?`, [
        { value: "no", label: "Отмена", variant: "outline", testid: "ov-del-cancel" },
        { value: "full", label: "Удалить полностью", variant: "destructive", testid: "ov-del-full" },
        { value: "ws", label: "Убрать из WorkSpace", testid: "ov-del-ws" },
      ], "ov-del-ws-dialog");
      if (c === "ws") {
        const r = await api.wsRemove(sids);
        toast.success(`Убрано из WorkSpace «${p.ws.name}»: ${r.removed}`);
        return done();
      }
      if (c !== "full") return;
    }
    const blocked = [...p.locked, ...p.reserved];
    if (blocked.length) {
      await choose("Удаление прокси", `Эти прокси нельзя удалить:\n${blocked.map((n) => `• ${n.name} (:${n.port}) - ${n.reason}`).join("\n")}`,
        [{ value: "ok", label: "OK", testid: "ov-del-refused-ok" }], "ov-del-refused");
      return;
    }
    if (p.last) {
      await choose("Удаление прокси", "Нельзя закрыть последнюю вкладку", [{ value: "ok", label: "OK", testid: "ov-del-refused-ok" }], "ov-del-refused");
      return;
    }
    if (!p.ws && !(await confirmYes("Удаление прокси", `Удалить эти прокси безвозвратно (${p.items.length} шт.)?\n${list}`, "Удалить", "ov-del-confirm", true))) return;
    const r = await api.deleteNodes(sids);
    if (r.refused.length) toast.error(`Не удалены: ${r.refused.map((x) => `${x.sid} (${x.reason})`).join(", ")}`);
    if (r.deleted.length) toast.success(`Удалено прокси: ${r.deleted.length}`);
  } catch (e) {
    toast.error(errText(e));
  }
  done();
}
