/** Upstream editors (Tk: open_socks_dialog / open_socks_manual_dialog / open_wireguard_dialog / openvpn_dialog):
 * forms come with secrets masked (has_* flags), an empty secret field keeps the saved value (sent as null).
 * Opened for an existing node (sid) or for a new one: the node is created only on the first [OK] (no empty node on
 * Cancel), and a failed save keeps using that node. */
import { useEffect, useRef, useState } from "react";
import { Download, FileUp, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { errText } from "../api";
import { api, askConfirm, fileB64, withPinned, type B64File, type Detail, type Proto, type WgFields } from "./api";
import { ErrorLine, Field, SecretField, portError } from "./ui";

export interface EditorProps { sid?: string; onClose: () => void; onSaved: (n: Detail) => void }

/** sid of the node to write: the given one, or a node created on first use. */
function useTarget(sid?: string) {
  const made = useRef<string | undefined>(sid);
  return async () => {
    if (!made.current) made.current = (await api.add()).node.sid;
    return made.current;
  };
}

async function saveUpstream(target: () => Promise<string>, body: Record<string, unknown>) {
  const sid = await target();
  const r = await withPinned((confirm) => api.setUpstream(sid, { ...body, confirm_pinned: confirm }));
  if (r?.needs_restart) toast.info("Узел работает: новая ссылка заработает после «Сохранить и перезапустить»");
  return r?.node ?? null;
}

// ── SOCKS5 ──
export function SocksDialog({ sid, onClose, onSaved }: EditorProps) {
  const [mode, setMode] = useState<"choose" | "manual">("choose");
  const [link, setLink] = useState("");
  const [f, setF] = useState({ name: "", address: "", port: "1080", username: "", password: "" });
  const [hasPass, setHasPass] = useState(false);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const target = useTarget(sid);

  const openManual = async () => {
    setErr("");
    setMode("manual");
    if (!sid) return;
    try {
      const { form } = await api.form(sid);
      if (form.proto === "socks5" && form.valid) {
        const x = form.fields;
        setF({ name: x.name ?? "", address: x.address ?? "", port: String(x.port ?? ""), username: x.username ?? "", password: "" });
        setHasPass(!!x.has_password);
      }
    } catch (e) { setErr(errText(e)); }
  };
  const run = async (body: Record<string, unknown>) => {
    setBusy(true); setErr("");
    try {
      const n = await saveUpstream(target, body);
      if (n) { onSaved(n); toast.success("SOCKS5 сохранён"); onClose(); }
    } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  };
  const applyLink = () => {
    if (!link.trim()) { setErr("Вставьте ссылку socks5://логин:пароль@адрес:порт"); return; }
    void run({ proto: "socks5", link: link.trim() });
  };
  const ok = () => {
    if (!f.address.trim()) { setErr("Укажите адрес"); return; }
    const pe = portError(f.port);
    if (pe) { setErr(pe); return; }
    void run({ proto: "socks5", fields: { ...f, port: Number(f.port), password: f.password === "" && hasPass ? null : f.password } });
  };
  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent data-testid="socks-dialog" onKeyDown={(e) => { if (e.key === "Enter" && !(e.target instanceof HTMLTextAreaElement)) { e.preventDefault(); if (mode === "choose") applyLink(); else ok(); } }}>
        <DialogHeader>
          <DialogTitle>{mode === "choose" ? "SOCKS5: как добавить" : "SOCKS5: параметры"}</DialogTitle>
          <DialogDescription>{mode === "choose" ? "Вставьте ссылку или заполните поля вручную." : "Пароль не показывается; пустое поле - оставить сохранённый."}</DialogDescription>
        </DialogHeader>
        {mode === "choose" ? (
          <div className="grid gap-3">
            <Field label="1. Вставить ссылку (socks5://логин:пароль@адрес:порт)">
              <SecretField testid="socks-link" value={link} onChange={setLink} placeholder="socks5://user:pass@203.0.113.5:1080" />
            </Field>
            <Button data-testid="socks-apply-link" disabled={busy} onClick={applyLink}>{busy && <Loader2 className="animate-spin" />}Применить ссылку</Button>
            <div className="text-xs text-muted-foreground">2. Заполнить поля</div>
            <Button variant="secondary" data-testid="socks-open-manual" onClick={() => void openManual()}>Открыть настройки…</Button>
          </div>
        ) : (
          <div className="grid grid-cols-2 gap-3">
            <Field label="Имя" className="col-span-2"><Input data-testid="socks-name" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
            <Field label="Адрес"><Input data-testid="socks-address" value={f.address} onChange={(e) => setF({ ...f, address: e.target.value })} /></Field>
            <Field label="Порт"><Input data-testid="socks-port" inputMode="numeric" value={f.port} onChange={(e) => setF({ ...f, port: e.target.value })} /></Field>
            <Field label="Версия"><Input value="5" readOnly disabled /></Field>
            <Field label="Логин"><Input data-testid="socks-user" value={f.username} autoComplete="off" onChange={(e) => setF({ ...f, username: e.target.value })} /></Field>
            <Field label="Пароль" className="col-span-2"><SecretField testid="socks-pass" value={f.password} saved={hasPass} onChange={(v) => setF({ ...f, password: v })} /></Field>
          </div>
        )}
        <ErrorLine testid="socks-error" text={err} />
        <DialogFooter>
          {mode === "manual" && <Button variant="ghost" onClick={() => { setMode("choose"); setErr(""); }}>Назад</Button>}
          <Button variant="secondary" onClick={onClose}>Отмена</Button>
          {mode === "manual" && <Button data-testid="socks-ok" disabled={busy} onClick={ok}>{busy && <Loader2 className="animate-spin" />}OK</Button>}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// ── WireGuard / AmneziaWG ──
const WG_EMPTY = { name: "", address: "", port: "51820", public_key: "", local_address: "10.0.0.2/32", allowed_ips: "0.0.0.0/0", dns: "1.1.1.1", mtu: "1420", keepalive: "", awg_text: "", private_key: "", psk: "" };
type WgForm = typeof WG_EMPTY;
const toForm = (x: WgFields): WgForm => ({
  name: x.name ?? "", address: x.address ?? "", port: String(x.port ?? "51820"), public_key: x.public_key ?? "",
  local_address: x.local_address ?? "", allowed_ips: x.allowed_ips ?? "", dns: x.dns ?? "", mtu: String(x.mtu ?? "1420"),
  keepalive: String(x.keepalive ?? ""), awg_text: x.awg_text ?? "", private_key: x.private_key ?? "", psk: x.psk ?? "",
});

export function WireGuardDialog({ sid, kind: kind0, onClose, onSaved }: EditorProps & { kind: "wireguard" | "amneziawg" }) {
  const [kind, setKind] = useState(kind0);
  const [f, setF] = useState<WgForm>(WG_EMPTY);
  const [has, setHas] = useState({ priv: false, psk: false });
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [paste, setPaste] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const target = useTarget(sid);
  const title = kind === "amneziawg" ? "AmneziaWG" : "WireGuard";

  useEffect(() => {
    if (!sid) return;
    api.form(sid).then(({ form }) => {
      if ((form.proto === "wireguard" || form.proto === "amneziawg") && form.valid) {
        setF(toForm(form.fields as WgFields));
        setHas({ priv: !!form.fields.has_private_key, psk: !!form.fields.has_psk });
        if (form.proto !== kind0 && form.proto === "amneziawg") setKind("amneziawg");
      }
    }).catch((e) => setErr(errText(e)));
  }, [sid, kind0]);

  const set = (k: keyof WgForm) => (v: string) => setF((o) => ({ ...o, [k]: v }));
  const fields = () => ({
    ...f, port: f.port, private_key: f.private_key === "" && has.priv ? null : f.private_key,
    psk: f.psk === "" && has.psk ? null : f.psk,
  });
  const check = () => {
    if (!f.private_key.trim() && !has.priv) return "Укажите закрытый ключ (PrivateKey)";
    if (!f.public_key.trim()) return "Укажите публичный ключ сервера (PublicKey)";
    if (!f.address.trim()) return "Укажите адрес";
    return portError(f.port);
  };
  const loadConf = async (text: string) => {
    setErr("");
    try {
      const r = await api.parseConf(text, kind);
      setF(toForm(r.fields));
      setHas({ priv: false, psk: false });
      if (r.kind !== kind) {
        setKind(r.kind as "wireguard" | "amneziawg");
        if (r.switched_to_awg) toast.info("Обнаружен конфиг AmneziaWG - редактор переключён на AmneziaWG");
      }
      toast.success("Конфигурация прочитана");
    } catch (e) { setErr(errText(e)); }
  };
  const exportConf = async () => {
    const e = check();
    if (e) { setErr(e); return; }
    try {
      const s = await target();
      const { text } = await api.exportConf(s, fields(), kind);
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
      a.download = `${(f.name || title).replace(/[^\w.-]+/g, "_")}.conf`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 5000);
      toast.success("Файл .conf сохранён (в нём ключи)");
    } catch (x) { setErr(errText(x)); }
  };
  const ok = async () => {
    const e = check();
    if (e) { setErr(e); return; }
    setBusy(true); setErr("");
    try {
      const n = await saveUpstream(target, { proto: kind, fields: fields() });
      if (n) { onSaved(n); toast.success(`${title} сохранён`); onClose(); }
    } catch (x) { setErr(errText(x)); } finally { setBusy(false); }
  };
  const inp = (k: keyof WgForm, label: string, testid: string, cls = "") => (
    <Field label={label} className={cls}><Input data-testid={testid} value={f[k]} autoComplete="off" onChange={(e) => set(k)(e.target.value)} /></Field>
  );
  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent className="max-h-[92vh] overflow-y-auto sm:max-w-2xl" data-testid="wg-dialog" data-kind={kind}>
        <DialogHeader>
          <DialogTitle>Параметры {title}</DialogTitle>
          <DialogDescription>Ключи не показываются; пустое поле ключа - оставить сохранённый.</DialogDescription>
        </DialogHeader>
        <div className="flex flex-wrap gap-2">
          <input ref={fileRef} type="file" accept=".conf,.txt" className="hidden" data-testid="wg-import-file"
            onChange={async (e) => { const file = e.target.files?.[0]; e.target.value = ""; if (file) await loadConf(await file.text()); }} />
          <Button size="sm" variant="secondary" data-testid="wg-import" onClick={() => fileRef.current?.click()}><FileUp />Импорт .conf файла</Button>
          <Button size="sm" variant="secondary" data-testid="wg-paste" onClick={() => setPaste("")}>📋 Вставить raw .conf / ссылку</Button>
          <Button size="sm" variant="secondary" data-testid="wg-export" onClick={() => void exportConf()}><Download />Сохранить как .conf</Button>
        </div>
        {paste !== null && (
          <div className="grid gap-2 rounded-md border p-2">
            <SecretField multiline testid="wg-paste-text" value={paste} onChange={setPaste} placeholder="[Interface] ... или wireguard:// / amneziawg://" />
            <div className="flex justify-end gap-2">
              <Button size="xs" variant="ghost" onClick={() => setPaste(null)}>Отмена</Button>
              <Button size="xs" data-testid="wg-paste-ok" onClick={() => { void loadConf(paste); setPaste(null); }}>Разобрать</Button>
            </div>
          </div>
        )}
        <div className="grid grid-cols-2 gap-3">
          <div className="col-span-2 text-xs font-medium text-muted-foreground">Интерфейс</div>
          <Field label="Private Key" className="col-span-2"><SecretField testid="wg-private-key" value={f.private_key} saved={has.priv} onChange={set("private_key")} /></Field>
          {inp("local_address", "Address (локальный)", "wg-local")}
          {inp("dns", "DNS", "wg-dns")}
          {inp("mtu", "MTU", "wg-mtu")}
          {inp("name", "Имя", "wg-name")}
          <div className="col-span-2 text-xs font-medium text-muted-foreground">Пир</div>
          {inp("public_key", "PublicKey сервера", "wg-public-key", "col-span-2")}
          {inp("address", "Endpoint (адрес)", "wg-endpoint")}
          {inp("port", "Endpoint (порт)", "wg-port")}
          <Field label="PresharedKey" className="col-span-2"><SecretField testid="wg-psk" value={f.psk} saved={has.psk} onChange={set("psk")} /></Field>
          {inp("allowed_ips", "AllowedIPs", "wg-allowed")}
          {inp("keepalive", "PersistentKeepalive", "wg-keepalive")}
          {kind === "amneziawg" && (
            <Field label="Обфускация AmneziaWG (Jc, Jmin, Jmax, S1, S2, H1..H4, I1..)" className="col-span-2">
              <textarea data-testid="wg-awg-text" rows={4} value={f.awg_text} onChange={(e) => set("awg_text")(e.target.value)}
                className="w-full rounded-md border bg-background px-2 py-1.5 font-mono text-xs" />
            </Field>
          )}
        </div>
        <ErrorLine testid="wg-error" text={err} />
        <DialogFooter>
          <Button variant="secondary" onClick={onClose}>Отмена</Button>
          <Button data-testid="wg-ok" disabled={busy} onClick={() => void ok()}>{busy && <Loader2 className="animate-spin" />}OK</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// ── OpenVPN ──
const ATTS = ["ca", "cert", "key", "pkcs12", "tls-auth", "tls-crypt", "tls-crypt-v2"] as const;

export function OpenVpnDialog({ sid, onClose, onSaved }: EditorProps) {
  const [text, setText] = useState("");
  const [atts, setAtts] = useState<Record<string, B64File>>({});
  const [kd, setKd] = useState("");
  const [f, setF] = useState({ username: "", password: "", key_password: "", name: "", via: "" });
  const [has, setHas] = useState({ profile: false, pass: false, keypass: false, inline: [] as string[], remote: "" });
  const [st, setSt] = useState<{ installed: boolean; install: { state: string; text: string } } | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const target = useTarget(sid);

  useEffect(() => {
    api.ovpnStatus().then(setSt).catch(() => setSt(null));
    if (!sid) return;
    api.form(sid).then(({ form }) => {
      if (form.proto !== "openvpn") return;
      const x = form.fields;
      setF({ username: x.username ?? "", password: "", key_password: "", name: x.name ?? "", via: x.via ?? "" });
      setHas({ profile: !!x.has_profile, pass: !!x.has_password, keypass: !!x.has_key_password, inline: x.inline ?? [],
        remote: x.remote ? `${x.remote}:${x.port}/${x.proto}` : "" });
    }).catch((e) => setErr(errText(e)));
  }, [sid]);

  const install = async () => {
    if (!await askConfirm({ title: "Установить OpenVPN?", text: "Будет запущена установка OpenVPN через winget (нужны права администратора).", ok: "Установить" })) return;
    try { await api.ovpnInstall(); toast.success("Установка OpenVPN запущена"); } catch (e) { toast.error(errText(e)); }
  };
  const save = async () => {
    if (!text.trim() && !has.profile) { setErr("Загрузите или вставьте профиль .ovpn"); return; }
    const via = f.via.trim();
    if (via && !/^[^\s:]+:\d{1,5}$/.test(via)) { setErr("Прокси для подключения - host:port"); return; }
    setBusy(true); setErr("");
    try {
      const s = await target();
      const r = await api.setOpenvpn(s, {
        ovpn_text: text, attachments: atts, key_direction: kd, username: f.username, name: f.name, via,
        password: f.password === "" && has.pass ? null : f.password,
        key_password: f.key_password === "" && has.keypass ? null : f.key_password,
      });
      onSaved(r.node);
      toast.success("Профиль OpenVPN сохранён");
      if (r.needs_restart) toast.info("Узел работает: профиль заработает после «Сохранить и перезапустить»");
      onClose();
    } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  };
  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent className="max-h-[92vh] overflow-y-auto sm:max-w-2xl" data-testid="ovpn-dialog">
        <DialogHeader>
          <DialogTitle>Профиль OpenVPN</DialogTitle>
          <DialogDescription>
            {has.profile ? `Профиль сохранён (${has.remote}${has.inline.length ? `, внутри: ${has.inline.join(", ")}` : ""}). Пустое поле профиля - оставить его.` : "Загрузите или вставьте профиль .ovpn."}
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-2">
          <div className="flex gap-2">
            <input ref={fileRef} type="file" accept=".ovpn,.conf" className="hidden" data-testid="ovpn-file"
              onChange={async (e) => { const file = e.target.files?.[0]; e.target.value = ""; if (file) setText(await file.text()); }} />
            <Button size="sm" variant="secondary" data-testid="ovpn-load" onClick={() => fileRef.current?.click()}><FileUp />Загрузить .ovpn</Button>
          </div>
          <SecretField multiline testid="ovpn-text" value={text} onChange={setText} saved={has.profile} placeholder="client&#10;remote vpn.example.net 1194&#10;..." />
        </div>
        <div className="grid grid-cols-2 gap-2">
          <div className="col-span-2 text-xs font-medium text-muted-foreground">Сертификаты (если не внутри профиля)</div>
          {ATTS.map((t) => (
            <Field key={t} label={`${t}${has.inline.includes(t) ? " (внутри)" : ""}`}>
              <input type="file" data-testid={`ovpn-att-${t}`} className="text-xs"
                onChange={async (e) => {
                  const file = e.target.files?.[0];
                  if (!file) { setAtts(({ [t]: _, ...rest }) => rest); return; }
                  const b = await fileB64(file);
                  setAtts((o) => ({ ...o, [t]: b }));
                }} />
            </Field>
          ))}
          <Field label="key-direction (tls-auth)">
            <select data-testid="ovpn-kd" value={kd} onChange={(e) => setKd(e.target.value)} className="h-9 rounded-md border bg-background px-2 text-sm">
              <option value="">-</option><option value="0">0</option><option value="1">1</option>
            </select>
          </Field>
          <div className="col-span-2 text-xs font-medium text-muted-foreground">Авторизация</div>
          <Field label="Логин"><Input data-testid="ovpn-user" autoComplete="off" value={f.username} onChange={(e) => setF({ ...f, username: e.target.value })} /></Field>
          <Field label="Пароль"><SecretField testid="ovpn-pass" value={f.password} saved={has.pass} onChange={(v) => setF({ ...f, password: v })} /></Field>
          <Field label="Пароль ключа"><SecretField testid="ovpn-keypass" value={f.key_password} saved={has.keypass} onChange={(v) => setF({ ...f, key_password: v })} /></Field>
          <div />
          <div className="col-span-2 text-xs font-medium text-muted-foreground">Подключение</div>
          <Field label="Название"><Input data-testid="ovpn-name" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
          <Field label="Подключаться через SOCKS5 (host:port)"><Input data-testid="ovpn-via" value={f.via} placeholder="127.0.0.1:1080" onChange={(e) => setF({ ...f, via: e.target.value })} /></Field>
        </div>
        <div className="flex items-center gap-2 text-xs" data-testid="ovpn-status">
          {st === null ? <span className="text-muted-foreground">статус OpenVPN неизвестен</span>
            : st.installed ? <span className="text-ok">OpenVPN установлен</span>
              : <><span className="text-slow">OpenVPN не установлен</span>
                <Button size="xs" variant="secondary" data-testid="ovpn-install" onClick={() => void install()}>Установить OpenVPN</Button></>}
          {st?.install?.text && <span className="text-muted-foreground">{st.install.text}</span>}
        </div>
        <ErrorLine testid="ovpn-error" text={err} />
        <DialogFooter>
          <Button variant="secondary" onClick={onClose}>Отмена</Button>
          <Button data-testid="ovpn-save" disabled={busy} onClick={() => void save()}>{busy && <Loader2 className="animate-spin" />}Сохранить</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export type EditorKind = Exclude<Proto, "vless">;
export function UpstreamEditor({ kind, ...p }: EditorProps & { kind: EditorKind }) {
  if (kind === "socks5") return <SocksDialog {...p} />;
  if (kind === "openvpn") return <OpenVpnDialog {...p} />;
  return <WireGuardDialog {...p} kind={kind} />;
}
