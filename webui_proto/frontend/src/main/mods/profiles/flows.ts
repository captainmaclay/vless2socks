/** Пульт профилей: the user flows of the Tk console / its dialogs over the section API (prompts with retry,
 * confirmations, the running-set check before unpin, jobs with a progress window). */
import { toast } from "sonner";
import { errText } from "../../api";
import { api, type Kind, type Row } from "./api";
import { dlg } from "./dialogs";

type Done = () => void;
const title = (r: Row) => `{${r.logical}} · ${r.name}`;

export function renameFlow(r: Row, done: Done) {
  dlg.prompt("Переименовать", `Имя Profile-${r.id} для показа (пусто: Profile-${r.id}). Папки и ярлыки не меняются.`, r.user_name,
    async (v) => { try { await api.edit(r.id, { name: v }); done(); return null; } catch (e) { return errText(e); } }, "prof-rename");
}

export function logicalFlow(r: Row, done: Done) {
  dlg.prompt("Номер {L}", `Номер {L} у Profile-${r.id} (порядок и префикс ярлыков). Номер другого профиля - обмен.`, String(r.logical),
    async (v) => { try { await api.edit(r.id, { logical: v }); done(); return null; } catch (e) { return errText(e); } }, "prof-logical");
}

export function emailFlow(r: Row, done: Done) {
  const found = r.email_detected ? `найденную (${r.email_detected})` : "найденную";
  dlg.prompt("Почта профиля", `Своя метка почты для Profile-${r.id}. Пусто или найденная почта - вернуть ${found}.`, r.email,
    async (v) => { try { await api.edit(r.id, { email: v }); done(); return null; } catch (e) { return errText(e); } }, "prof-email");
}

export function manualIpFlow(r: Row, done: Done) {
  dlg.prompt("Ручной IP", `IP, заданный вручную для Profile-${r.id} (пусто - убрать).`, r.manual_ip,
    async (v) => { try { await api.edit(r.id, { manual_ip: v }); done(); return null; } catch (e) { return errText(e); } }, "prof-ip");
}

export async function unpinFlow(r: Row, done: Done) {
  try {
    const c = await api.unpinCheck(r.id);
    if (c.running.length) {
      dlg.info("Профиль (SystemProfile)", `${c.text}\n\n${c.running.join("\n")}`, "prof-running");
      return;
    }
    if (!(await dlg.confirm("Открепить от SystemProfile", c.text, "Открепить", true, "prof-unpin"))) return;
    await api.unpin(r.id);
    toast.success(`Profile-${r.id} откреплён от :${c.port}`);
  } catch (e) {
    toast.error(errText(e));
  }
  done();
}

export function pinFlow(r: Row, done: Done) {
  dlg.picker(async (c) => {
    try {
      await api.pin(r.id, c.port);
      toast.success(`Profile-${r.id} закреплён за ${c.sid || ""} :${c.port}`);
    } catch (e) {
      toast.error(errText(e));
    }
    done();
  }, `SystemProxy для ${title(r)}`);
}

export async function createFlow(done: Done) {
  try {
    const p = await api.create();
    toast.success(`Создан Profile-${p.profile.id} (№ ${p.profile.logical})`);
  } catch (e) {
    toast.error(errText(e));
  }
  done();
}

export function createPinFlow(done: Done) {
  dlg.picker(async (c) => {
    try {
      const p = await api.create(c.port);
      toast.success(`Создан Profile-${p.profile.id}, закреплён за :${c.port}`);
    } catch (e) {
      toast.error(errText(e));
    }
    done();
  }, "+ Новый SystemProfile и закрепить");
}

export async function wslGuiFlow(ids: number[], done: Done) {
  try {
    const c = await api.wslGuiConfirm(ids);
    if (!c.ok_to_run) { dlg.info("Обновить GUI_WSL версию", c.text, "prof-wslgui-none"); return; }
    if (!(await dlg.confirm("Обновить GUI_WSL версию", c.text, "Обновить", false, "prof-wslgui"))) return;
    const r = await api.wslGuiUpdate(ids);
    dlg.job(r.job);
  } catch (e) {
    toast.error(errText(e));
  }
  done();
}

export async function wslRestartFlow(done: Done) {
  if (!(await dlg.confirm("WSL-Restart", "Перезапустить WSL?\n\nЗакроются все WSL-окна (GUI-профили) и сессии WSL-CLI.", "Перезапустить", true, "prof-wsl"))) return;
  try {
    const r = await api.wslRestart();
    dlg.job(r.job);
  } catch (e) {
    toast.error(errText(e));
  }
  done();
}

const KIND_NAME: Record<Kind, string> = { cli: "CLI", gui: "GUI", wslcli: "WSL-CLI", chrome: "Chrome", agy: "agy" };

export async function launch(r: Row, kind: Kind) {
  try {
    const x = await api.launch(r.id, kind);
    toast.success(`▶ ${x.started || KIND_NAME[kind]} - ${title(r)}${x.mock ? " (песочница: не запускается)" : " запускается"}`);
  } catch (e) {
    toast.error(`${KIND_NAME[kind]}: ${errText(e)}`);
  }
}

export async function checkIp(r: Row, bridge: boolean, done: Done) {
  try {
    const x = await api.checkIp(r.id, bridge);
    toast.success(`${bridge ? "🌐🌉 Check IP + Bridge" : "🌐 Check IP"} запущен (узел :${x.port})`);
  } catch (e) {
    toast.error(errText(e));
  }
  done();
}

export async function onBridge(r: Row, on: boolean, done: Done) {
  try {
    await api.onBridge(r.node_sid, on);
    toast.success(`⛓ On-Bridge ${r.node_sid}: ${on ? "включён" : "выключен"}`);
  } catch (e) {
    toast.error(errText(e));
  }
  done();
}
