import { create } from "zustand";

export type TabKey = "overview" | "proxies" | "mods" | "settings" | "backup" | "wsl" | "localization" | "update";

/** Route of the shell = location.hash: #/<tab>[/<sub...>] (e.g. #/proxies/Proxy-3, #/mods/chains). */
function parse(): { tab: TabKey; sub: string[] } {
  const parts = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);
  const tab = (parts[0] || "overview") as TabKey;
  return { tab, sub: parts.slice(1) };
}

interface Shell {
  tab: TabKey;
  sub: string[];
  go: (tab: TabKey, ...sub: string[]) => void;
  sync: () => void;
}

export const useShell = create<Shell>((set) => ({
  ...parse(),
  go: (tab, ...sub) => {
    const h = "#/" + [tab, ...sub].map(encodeURIComponent).join("/");
    if (location.hash !== h) location.hash = h;
    set({ tab, sub });
  },
  sync: () => set(parse()),
}));

window.addEventListener("hashchange", () => useShell.getState().sync());
