/** Motion gate (19.11.2026): decorative animations (the traffic flow of the chain graph, the breathing status dots)
 * run ONLY while the page is shown. The webview window minimized / in the tray reports visibilityState "hidden"
 * (app_window.py, "page: visibility hidden" in the log) - then:
 * - <html data-motion="off">: CSS pauses every animation (index.css, animation-play-state: paused);
 * - every running Web Animation (the particles of FlowEdge) is paused at once, and useMotion() turns false, so the
 *   components drop their animated elements - nothing is drawn or ticked while hidden;
 * prefers-reduced-motion: reduce -> "reduce" (no decorative motion at all, a static picture).
 * The live streams follow their own, slower pause (lib/visibility.ts, 20 s). */
import { useSyncExternalStore } from "react";

export type Motion = "on" | "off" | "reduce";

const subs = new Set<() => void>();
let state: Motion = "on";

const reducedMq = typeof window !== "undefined" && window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;

function compute(): Motion {
  if (typeof document === "undefined") return "on";
  if (document.visibilityState === "hidden") return "off";
  return reducedMq?.matches ? "reduce" : "on";
}

function apply(): void {
  const next = compute();
  if (next === state && document.documentElement.dataset.motion === next) return;
  const was = state;
  state = next;
  document.documentElement.dataset.motion = next;
  // Web Animations are not touched by animation-play-state: pause / resume them here (CSS ones follow the attribute)
  try {
    for (const a of document.getAnimations()) {
      if (a instanceof CSSAnimation || a instanceof CSSTransition) continue;
      if (next === "off" && a.playState === "running") a.pause();
      else if (next !== "off" && was === "off" && a.playState === "paused") a.play();
    }
  } catch { /* getAnimations unsupported */ }
  subs.forEach((f) => f());
}

if (typeof document !== "undefined") {
  document.addEventListener("visibilitychange", apply);
  window.addEventListener("pagehide", apply);
  window.addEventListener("pageshow", apply);
  reducedMq?.addEventListener?.("change", apply);
  state = compute();
  document.documentElement.dataset.motion = state;
}

const subscribe = (f: () => void) => { subs.add(f); return () => { subs.delete(f); }; };
const snap = () => state;

/** The motion gate now: "on" - animate, "off" - the page is hidden (draw nothing animated), "reduce" - the user asked
 * for less motion (static). */
export function useMotion(): Motion {
  return useSyncExternalStore(subscribe, snap, () => "on" as Motion);
}

export const motionNow = (): Motion => state;
