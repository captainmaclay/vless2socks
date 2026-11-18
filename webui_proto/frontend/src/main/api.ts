/** Main window web API client (/api/main/..., docs/main/API_MAIN.md). No in-browser mock: the e2e "main" project
 * runs against the sandbox backend. */
import { useEffect, useRef } from "react";
import { ApiError as BaseApiError } from "@/mock";

/** ApiError with the host's refusal code (pinned / no_url / locked / not_found / ...), when the backend sent one. */
export class ApiError extends BaseApiError {
  code?: string;
  constructor(status: number, detail: string, code?: string) {
    super(status, detail);
    this.code = code;
  }
}

export async function mreq<T = unknown>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(`/api/main${path}`, {
    method,
    headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    let code: string | undefined;
    try {
      const j = await res.json();
      const d = j?.detail;
      detail = typeof d === "string" ? d : typeof d?.detail === "string" ? d.detail : JSON.stringify(d ?? j);
      const c = d?.code ?? j?.code;
      if (typeof c === "string") code = c;
    } catch { /* not json */ }
    throw new ApiError(res.status, detail, code);
  }
  const text = await res.text();
  return (text ? JSON.parse(text) : {}) as T;
}

export const mget = <T = unknown>(p: string) => mreq<T>("GET", p);
export const mpost = <T = unknown>(p: string, b?: unknown) => mreq<T>("POST", p, b ?? {});
export const mput = <T = unknown>(p: string, b?: unknown) => mreq<T>("PUT", p, b ?? {});
export const mpatch = <T = unknown>(p: string, b?: unknown) => mreq<T>("PATCH", p, b ?? {});
export const mdel = <T = unknown>(p: string) => mreq<T>("DELETE", p);

type Handler = (data: any) => void; // eslint-disable-line @typescript-eslint/no-explicit-any
const handlers = new Map<string, Set<Handler>>();
let es: EventSource | null = null;

function ensure() {
  if (es) return;
  es = new EventSource("/api/main/events");
  es.onerror = () => { /* EventSource reconnects by itself */ };
}

function attach(name: string) {
  ensure();
  es!.addEventListener(name, (ev) => {
    let data: unknown = null;
    try { data = JSON.parse((ev as MessageEvent).data); } catch { /* keep null */ }
    handlers.get(name)?.forEach((h) => h(data));
  });
}

/** Subscribe to one SSE event of /api/main/events (shared EventSource). */
export function useMainEvent(name: string, handler: Handler) {
  const ref = useRef(handler);
  ref.current = handler;
  useEffect(() => {
    let set = handlers.get(name);
    if (!set) { set = new Set(); handlers.set(name, set); attach(name); }
    const h: Handler = (d) => ref.current(d);
    set.add(h);
    return () => { set!.delete(h); };
  }, [name]);
}

export const errText = (e: unknown) => (e instanceof Error ? e.message : String(e));
