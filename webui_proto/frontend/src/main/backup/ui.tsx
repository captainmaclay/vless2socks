/** Small layout pieces shared by the Backup, WSL and Update tabs (owned by this tab folder). */
import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

export function PageHead({ title, sub }: { title: string; sub?: string }) {
  return (
    <div className="mb-4">
      <h2 className="text-lg font-semibold tracking-tight">{title}</h2>
      {sub && <p className="mt-0.5 text-[13px] text-muted-foreground">{sub}</p>}
    </div>
  );
}

type Tone = "default" | "ok" | "danger" | "info";

export function Card({ title, desc, tone = "default", right, children, testid, className }: {
  title: ReactNode; desc?: ReactNode; tone?: Tone; right?: ReactNode; children?: ReactNode; testid?: string; className?: string;
}) {
  return (
    <section data-testid={testid}
      className={cn("rounded-xl border bg-card/70 p-4 shadow-xs", tone === "danger" && "border-dead/40 bg-dead/[0.04]", className)}>
      <div className="mb-2 flex flex-wrap items-start gap-2">
        <div className="min-w-0 flex-1">
          <h3 className={cn("text-[14px] font-semibold", tone === "danger" && "text-dead", tone === "ok" && "text-ok", tone === "info" && "text-primary")}>{title}</h3>
          {desc && <p className={cn("mt-0.5 text-[12.5px] text-muted-foreground", tone === "danger" && "text-dead/90")}>{desc}</p>}
        </div>
        {right}
      </div>
      {children}
    </section>
  );
}

/** label: value row that wraps on narrow screens. */
export function Field({ label, children, className }: { label: string; children: ReactNode; className?: string }) {
  return (
    <div className={cn("flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1", className)}>
      <span className="text-[12.5px] font-medium text-muted-foreground">{label}</span>
      {children}
    </div>
  );
}

export type Mood = "ok" | "bad" | "warn" | "muted" | "busy";

export function StatusText({ mood, children, testid, ...rest }: { mood: Mood; children: ReactNode; testid?: string } & Record<`data-${string}`, string | undefined>) {
  return (
    <span data-testid={testid} data-mood={mood} {...rest}
      className={cn("text-[13px] font-medium", mood === "ok" && "text-ok", mood === "bad" && "text-dead",
        mood === "warn" && "text-slow", mood === "busy" && "text-slow", mood === "muted" && "text-muted-foreground")}>
      {children}
    </span>
  );
}

/** localStorage that never throws (private windows, blocked storage). */
export const store = {
  get(k: string): string | null { try { return localStorage.getItem(k); } catch { return null; } },
  set(k: string, v: string) { try { localStorage.setItem(k, v); } catch { /* ignore */ } },
};
