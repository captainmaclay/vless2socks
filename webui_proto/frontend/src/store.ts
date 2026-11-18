import { create } from "zustand";

export type PickerMode =
  | { mode: "new" }
  | { mode: "insert"; cid: string; index: number }
  | { mode: "replace"; cid: string; index: number }
  /** "＋ параллельно": a parallel reserve node of hop `index` ("Резервный узел") */
  | { mode: "parallel"; cid: string; index: number }
  /** hop 1 of a failover sub-chain */
  | { mode: "unit"; cid: string; uid: string; n: number };

interface Confirm {
  title: string;
  text?: string;
  lines?: string[];
  action: string;
  /** not destructive: the OK button is primary */
  safe?: boolean;
  testid?: string;
  onOk: () => void;
}

export interface SetsPick {
  title: string;
  hint?: string;
  initial: string[];
  /** only these set ids are allowed; others are grey with `why` */
  allowed?: string[];
  why?: string;
  min?: number;
  ok?: string;
  onOk: (ids: string[]) => void;
}

interface UiState {
  selectedId: string | null;
  theme: "dark" | "light";
  picker: PickerMode | null;
  renameId: string | null;
  setsOpen: boolean;
  confirm: Confirm | null;
  hopMenu: { cid: string; index: number } | null;
  modUp: boolean | null;
  selectMode: boolean;
  checked: string[];
  settingsOpen: boolean;
  setEdit: { id?: string; type?: string } | null;
  setsPick: SetsPick | null;
  reserveAsk: { cid: string; index: number } | null;
  appsPage: string | null;
  /** the failover sub-chain shown on the chain page for its hop 1 setup ("сабцепочка N · настройка"); null - the main */
  unitView: { cid: string; uid: string } | null;
  /** "Резервный узел" add mode of a chain (the header switch / button): every "＋" of the scheme is highlighted */
  rsvPick: string | null;
  select: (id: string | null) => void;
  toggleTheme: () => void;
  openPicker: (p: PickerMode | null) => void;
  openRename: (id: string | null) => void;
  openSets: (v: boolean) => void;
  ask: (c: Confirm | null) => void;
  openHopMenu: (m: { cid: string; index: number } | null) => void;
  setModUp: (v: boolean | null) => void;
  setSelectMode: (v: boolean) => void;
  toggleChecked: (id: string) => void;
  setChecked: (ids: string[]) => void;
  openSettings: (v: boolean) => void;
  editSet: (v: { id?: string; type?: string } | null) => void;
  pickSets: (v: SetsPick | null) => void;
  askReserve: (v: { cid: string; index: number } | null) => void;
  openApps: (cid: string | null) => void;
  viewUnit: (v: { cid: string; uid: string } | null) => void;
  setRsvPick: (cid: string | null) => void;
}

const savedTheme = (() => {
  try { return localStorage.getItem("v2s-theme") === "light" ? "light" : "dark"; } catch { return "dark"; }
})() as "dark" | "light";

export const useUi = create<UiState>((set, get) => ({
  selectedId: null,
  theme: savedTheme,
  picker: null,
  renameId: null,
  setsOpen: false,
  confirm: null,
  hopMenu: null,
  modUp: null,
  selectMode: false,
  checked: [],
  settingsOpen: false,
  setEdit: null,
  setsPick: null,
  reserveAsk: null,
  appsPage: null,
  unitView: null,
  rsvPick: null,
  select: (id) => set({ selectedId: id, ...(id !== get().rsvPick ? { rsvPick: null } : {}) }),
  toggleTheme: () => {
    const theme = get().theme === "dark" ? "light" : "dark";
    try { localStorage.setItem("v2s-theme", theme); } catch { /* private mode */ }
    document.documentElement.classList.toggle("dark", theme === "dark");
    document.documentElement.style.background = theme === "dark" ? "#111318" : "#f6f7f9";
    set({ theme });
  },
  openPicker: (picker) => set({ picker }),
  openRename: (renameId) => set({ renameId }),
  openSets: (setsOpen) => set({ setsOpen }),
  ask: (confirm) => set({ confirm }),
  openHopMenu: (hopMenu) => set({ hopMenu }),
  setModUp: (modUp) => set({ modUp }),
  setSelectMode: (selectMode) => set({ selectMode, checked: selectMode ? get().checked : [] }),
  toggleChecked: (id) => set({ checked: get().checked.includes(id) ? get().checked.filter((x) => x !== id) : [...get().checked, id] }),
  setChecked: (checked) => set({ checked }),
  openSettings: (settingsOpen) => set({ settingsOpen }),
  editSet: (setEdit) => set({ setEdit }),
  pickSets: (setsPick) => set({ setsPick }),
  askReserve: (reserveAsk) => set({ reserveAsk }),
  openApps: (appsPage) => set({ appsPage }),
  viewUnit: (unitView) => set({ unitView }),
  setRsvPick: (rsvPick) => set({ rsvPick }),
}));
