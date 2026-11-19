/** 19.11.2026 (CPU): live streams (SSE) close while the page stays hidden (minimized / in the tray / another tab) for
 * HIDDEN_PAUSE_MS and reopen when it is visible again - the backend then stops its pollers (no open stream). The
 * resume callback re-reads what may have changed meanwhile. */
export const HIDDEN_PAUSE_MS = 20_000;

/** Calls pause() after the page stayed hidden for `ms`, resume() when it becomes visible after a pause.
 * Returns the unsubscribe function. */
export function onHiddenPause(pause: () => void, resume: () => void, ms = HIDDEN_PAUSE_MS): () => void {
  if (typeof document === "undefined") return () => {};
  let timer: number | null = null;
  let paused = false;
  const on = () => {
    if (document.hidden) {
      if (timer === null && !paused) timer = window.setTimeout(() => { timer = null; paused = true; pause(); }, ms);
    } else {
      if (timer !== null) { window.clearTimeout(timer); timer = null; }
      if (paused) { paused = false; resume(); }
    }
  };
  document.addEventListener("visibilitychange", on);
  on();
  return () => {
    document.removeEventListener("visibilitychange", on);
    if (timer !== null) window.clearTimeout(timer);
  };
}
