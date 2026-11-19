import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Toaster } from "sonner";
import { TooltipProvider } from "@/components/ui/tooltip";
import { lazy, Suspense } from "react";
import App from "./App";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { useUi } from "./store";
import "./index.css";
import "./lib/motion";           // <html data-motion>: decorative animations only while the page is shown

/** The main window shell: /main or ?app=main (the chains window stays at /). */
const isMainShell = () => location.pathname.startsWith("/main") || new URLSearchParams(location.search).get("app") === "main";
const MainApp = lazy(() => import("./main/MainApp"));
/** The separate Пульт профилей window: /profiles or ?app=profiles (app_window.py --app profiles). */
const isProfilesWindow = () => location.pathname.startsWith("/profiles") || new URLSearchParams(location.search).get("app") === "profiles";
const ProfilesWindow = lazy(() => import("./main/ProfilesWindow"));

/** A lazy chunk of an older build is gone (dist rebuilt while the window stayed open): reload once to the current
 * build instead of an error / an empty dark window (16.11.2026). Not more than once per 30 s - a really missing
 * chunk then reaches the ErrorBoundary. */
const RELOAD_KEY = "v2s-preload-reload";
window.addEventListener("vite:preloadError", (e) => {
  let last = 0;
  try { last = Number(sessionStorage.getItem(RELOAD_KEY) || 0); } catch { /* storage off */ }
  if (Date.now() - last < 30_000) return;
  try { sessionStorage.setItem(RELOAD_KEY, String(Date.now())); } catch { /* storage off */ }
  e.preventDefault();
  location.reload();
});

/** While the lazy window chunk loads: a visible line, not an empty dark window. */
const loading = (testid: string) => (
  <div className="p-4 text-sm text-muted-foreground" data-testid={testid}>Загрузка...</div>
);

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });

function ThemedToaster() {
  const theme = useUi((s) => s.theme);
  return <Toaster theme={theme} position="bottom-right" richColors closeButton />;
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={qc}>
      <TooltipProvider delayDuration={350}>
        <ErrorBoundary scope="page">
          {isProfilesWindow() ? <Suspense fallback={loading("profiles-window-loading")}><ProfilesWindow /></Suspense>
            : isMainShell() ? <Suspense fallback={null}><MainApp /></Suspense> : <App />}
        </ErrorBoundary>
        <ThemedToaster />
      </TooltipProvider>
    </QueryClientProvider>
  </StrictMode>,
);
