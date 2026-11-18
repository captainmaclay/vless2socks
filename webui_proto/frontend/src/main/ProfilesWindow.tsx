/** The separate "Пульт профилей" window (/profiles or ?app=profiles; app_window.py --app profiles): the same
 * ProfilesSection as #/mods/profiles, full window, without the shell header / navigation. Theme - index.html + useUi
 * (as in MainApp); the mod's ModInfo - GET /api/main/mods (MODS_KEY) with the mods SSE patches. */
import { useEffect } from "react";
import { ErrorBoundary } from "@/components/ErrorBoundary";
import { errText } from "./api";
import { useMods, useModsEvents } from "./mods/api";
import { ProfilesSection } from "./mods/profiles";

export default function ProfilesWindow() {
  const q = useMods();
  useModsEvents();
  const m = q.data?.mods.find((x) => x.id === "profiles");

  useEffect(() => { document.title = "Пульт профилей - vless2socks"; }, []);

  return (
    <div className="flex h-full min-w-0 flex-col overflow-hidden" data-testid="profiles-window">
      <ErrorBoundary scope="panel" testid="profiles-window-error">
        {m ? <ProfilesSection m={m} sub={[]} standalone />
          : q.error ? <div className="p-4 text-sm text-destructive" data-testid="profiles-window-err">{errText(q.error)}</div>
          : q.data ? <div className="p-4 text-sm text-muted-foreground" data-testid="profiles-window-err">Мод «Профиль» не найден</div>
          : <div className="p-4 text-muted-foreground">Загрузка...</div>}
      </ErrorBoundary>
    </div>
  );
}
