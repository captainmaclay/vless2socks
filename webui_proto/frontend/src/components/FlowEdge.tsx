/** The edge of the chain graph with the traffic drawn on it (19.11.2026):
 * - "live" (the chain is up, the path alive and carrying the traffic now): the line in the status colour over a soft
 *   static glow, and light particles flowing along it in the direction of the traffic (slower on a "slow" path);
 * - "standby" (an alive reserve / donor that does not carry the level now): a thin faint dashed line, still;
 * - "dead": red dashed (the style comes from the builder), still;
 * - "idle" (the chain is not up / no status): the plain line.
 * A switch (failover) is drawn once: an edge that becomes "live" gets a bright pulse travelling along the new path,
 * an edge that loses the traffic ("live" -> dead) flashes red and fades to its new colour.
 * Cost: the particles are a few SVG <g> elements moved by Web Animations on `transform` only (sampled along the
 * path) - no repaint of the edge layer per frame (the react-flow dashdraw of stroke-dashoffset was ~50% of a core).
 * Nothing animated while the page is hidden or with prefers-reduced-motion (lib/motion.ts). */
import { memo, useEffect, useLayoutEffect, useRef, useState } from "react";
import { BaseEdge, getBezierPath, type Edge, type EdgeProps } from "@xyflow/react";
import type { HopStatus } from "@/types";
import { motionNow, useMotion } from "@/lib/motion";

export type FlowRole = "live" | "standby" | "dead" | "idle";
export type FlowData = { st: HopStatus; role: FlowRole };
export type FlowEdgeT = Edge<FlowData, "flow">;

/** px per second of a particle: an ok path, a slow one */
const SPEED = { ok: 95, slow: 45 } as const;
/** the particles change position ~FPS times a second (steps easing): the compositor then draws ~30 frames a second
 * instead of every vsync - half the GPU / CPU of a 60 fps flow, the same look at this speed */
const FPS = 30;
/** a switch: the pulse along the new path / the red flash of the lost one (ms) */
const SURGE_MS = 750;
const DIE_MS = 1100;

type Pt = { x: number; y: number };

/** points along the path (the edge's own <path>), every ~10 px */
function sample(el: SVGPathElement | null): { pts: Pt[]; len: number } | null {
  if (!el) return null;
  let len = 0;
  try { len = el.getTotalLength(); } catch { return null; }
  if (!(len > 4)) return null;
  const n = Math.max(6, Math.min(48, Math.round(len / 10)));
  const pts: Pt[] = [];
  for (let i = 0; i <= n; i++) {
    const p = el.getPointAtLength((len * i) / n);
    pts.push({ x: Math.round(p.x * 10) / 10, y: Math.round(p.y * 10) / 10 });
  }
  return { pts, len };
}

/** transform keyframes along the points; the particle fades in / out at the ends */
function frames(pts: Pt[], fade = 0.14): Keyframe[] {
  const n = pts.length - 1;
  return pts.map((p, i) => {
    const t = i / n;
    const opacity = t < fade ? t / fade : t > 1 - fade ? (1 - t) / fade : 1;
    return { offset: t, transform: `translate(${p.x}px, ${p.y}px)`, opacity: Math.max(0, Math.min(1, opacity)) };
  });
}

function Particles({ path, slow }: { path: string; slow: boolean }) {
  const ref = useRef<SVGPathElement>(null);
  const dots = useRef<(SVGGElement | null)[]>([]);
  const [count, setCount] = useState(0);
  // the number of particles follows the length (measured after the path is in the DOM)
  useLayoutEffect(() => {
    const s = sample(ref.current);
    setCount(!s ? 0 : s.len < 70 ? 1 : s.len < 220 ? 2 : 3);
  }, [path]);
  useEffect(() => {
    const s = sample(ref.current);
    if (!s || !count) return;
    const dur = Math.max(650, (s.len / (slow ? SPEED.slow : SPEED.ok)) * 1000);
    const kf = frames(s.pts);
    const anims = dots.current.slice(0, count).map((el, i) =>
      el?.animate(kf, { duration: dur, iterations: Infinity, easing: `steps(${Math.max(8, Math.round((dur / 1000) * FPS))})`, delay: -(dur * i) / count }));
    return () => anims.forEach((a) => a?.cancel());
  }, [path, slow, count]);
  return (
    <g className="flow-particles" aria-hidden>
      <path ref={ref} d={path} fill="none" stroke="none" />
      {Array.from({ length: count }, (_, i) => (
        <g key={i} ref={(el) => { dots.current[i] = el; }} className="flow-dot" style={{ opacity: 0 }}>
          <circle r={6} className="flow-dot-halo" />
          <circle r={2.7} className="flow-dot-core" />
        </g>
      ))}
    </g>
  );
}

/** the switch to this path: a bright pulse runs once from the source to the target */
function Surge({ path, onDone }: { path: string; onDone: () => void }) {
  const line = useRef<SVGPathElement>(null);
  const head = useRef<SVGGElement>(null);
  useEffect(() => {
    const el = line.current;
    const s = sample(el);
    if (!el || !s) { onDone(); return; }
    el.style.strokeDasharray = `${s.len} ${s.len}`;
    const a1 = el.animate([
      { strokeDashoffset: s.len, opacity: 0.95 },
      { strokeDashoffset: 0, opacity: 0.95, offset: 0.7 },
      { strokeDashoffset: 0, opacity: 0 },
    ], { duration: SURGE_MS, easing: "ease-out", fill: "forwards" });
    const a2 = head.current?.animate(frames(s.pts, 0.08), { duration: SURGE_MS * 0.7, easing: "ease-out", fill: "forwards" });
    a1.onfinish = onDone;
    return () => { a1.cancel(); a2?.cancel(); };
  }, [path, onDone]);
  return (
    <g className="flow-surge" aria-hidden>
      <path ref={line} d={path} fill="none" className="flow-surge-line" />
      <g ref={head} style={{ opacity: 0 }}>
        <circle r={8} className="flow-dot-halo" />
        <circle r={3.4} className="flow-surge-core" />
      </g>
    </g>
  );
}

/** the traffic left this path: a red flash fading out */
function Die({ path, onDone }: { path: string; onDone: () => void }) {
  const ref = useRef<SVGPathElement>(null);
  useEffect(() => {
    const a = ref.current?.animate([{ opacity: 0.75 }, { opacity: 0 }], { duration: DIE_MS, easing: "ease-in", fill: "forwards" });
    if (!a) { onDone(); return; }
    a.onfinish = onDone;
    return () => a.cancel();
  }, [onDone]);
  return <path ref={ref} d={path} fill="none" className="flow-die" aria-hidden />;
}

export const FlowEdge = memo(function FlowEdge(p: EdgeProps<FlowEdgeT>) {
  const [path] = getBezierPath({
    sourceX: p.sourceX, sourceY: p.sourceY, sourcePosition: p.sourcePosition,
    targetX: p.targetX, targetY: p.targetY, targetPosition: p.targetPosition,
  });
  const role = p.data?.role ?? "idle";
  const slow = p.data?.st === "slow";
  const motion = useMotion();
  const prev = useRef<FlowRole | null>(null);
  const [fx, setFx] = useState<"surge" | "die" | null>(null);
  useEffect(() => {
    const was = prev.current;
    prev.current = role;
    if (was === null || was === role) return;            // the first draw: no switch
    if (motionNow() !== "on") return;                    // hidden / reduced motion: no late replay of a switch
    if (role === "live") setFx("surge");
    else if (was === "live" && role === "dead") setFx("die");   // to standby / idle: the CSS fade only
  }, [role]);
  const done = useRef(() => setFx(null)).current;
  const stroke = (p.style?.stroke as string | undefined) ?? "var(--unknown)";
  const anim = motion === "on";
  return (
    <g className={`flow flow-${role}`} style={{ ["--flow-c" as string]: stroke }}>
      {role === "live" && <path d={path} fill="none" className="flow-glow" />}
      <BaseEdge id={p.id} path={path} style={p.style} markerEnd={p.markerEnd} className="flow-base" interactionWidth={0} />
      {anim && role === "live" && <Particles path={path} slow={slow} />}
      {anim && fx === "surge" && <Surge path={path} onDone={done} />}
      {anim && fx === "die" && <Die path={path} onDone={done} />}
    </g>
  );
});

export const edgeTypes = { flow: FlowEdge };
