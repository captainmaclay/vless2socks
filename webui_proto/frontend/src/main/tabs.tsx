/** The tabs of the main window shell. Each tab agent owns src/main/<tab>/ and exports `default` from index.tsx. */
import { lazy } from "react";
import { Boxes, Globe2, HardDriveDownload, LayoutGrid, Network, RefreshCw, Settings, Terminal } from "lucide-react";
import type { TabKey } from "./store";

export interface TabDef { key: TabKey; title: string; icon: typeof Boxes; Page: React.LazyExoticComponent<React.ComponentType> }

export const TABS: TabDef[] = [
  { key: "overview", title: "Обзор", icon: LayoutGrid, Page: lazy(() => import("./overview")) },
  { key: "proxies", title: "Прокси", icon: Network, Page: lazy(() => import("./proxies")) },
  { key: "mods", title: "Моды", icon: Boxes, Page: lazy(() => import("./mods")) },
  { key: "settings", title: "Настройки", icon: Settings, Page: lazy(() => import("./settings")) },
  { key: "backup", title: "Бэкап", icon: HardDriveDownload, Page: lazy(() => import("./backup")) },
  { key: "wsl", title: "WSL-изоляция", icon: Terminal, Page: lazy(() => import("./wsl")) },
  { key: "localization", title: "Локализация", icon: Globe2, Page: lazy(() => import("./localization")) },
  { key: "update", title: "Обновление", icon: RefreshCw, Page: lazy(() => import("./update")) },
];
