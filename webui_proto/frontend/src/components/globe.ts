import { useState } from "react";
import { toast } from "sonner";
import { api } from "@/hooks";
import { scoped } from "@/api";
import { T } from "@/texts";
import type { CheckEvent, Chain } from "@/types";

/** 🌐 of a hop: exit IP through the chain up to this hop. Mock answers at once ({ip}); live starts a CHECK in the
 * background ({started}) and the result comes as the SSE "check" event. */
export function useGlobe(chain: Chain, index: number, role: string) {
  const [busy, setBusy] = useState(false);
  const run = async () => {
    if (busy) return;
    setBusy(true);
    const id = `globe-${chain.id}-${index}`;
    toast.loading(`🌐 ${role}: проверка…`, { id });
    try {
      // a sub-chain view (Chain.unit): hop 1 is that unit's own node - ?unit= (17.11.2026)
      const r = await api.globe(scoped(chain, index), index);
      if (r?.ip) {
        toast.success(T.globe_res(role, r.ip, r.ms), { id });
      } else if (r?.started) {
        await new Promise<void>((done) => {
          const timer = setTimeout(() => { off(); toast(`🌐 ${role}: нет ответа за 45 с`, { id }); done(); }, 45_000);
          const on = (e: Event) => {
            const ev = (e as CustomEvent<CheckEvent>).detail;
            if (!ev || ev.cid !== chain.id || ev.index !== index || ev.state === "running") return;
            off();
            if (ev.state === "ok") toast.success(`🌐 ${role}: работает`, { id });
            else toast.error(`🌐 ${role}: ${ev.error || T.fail}`, { id });
            done();
          };
          const off = () => { clearTimeout(timer); window.removeEventListener("v2s-check", on); };
          window.addEventListener("v2s-check", on);
        });
      } else if (r?.chain) {
        toast.success(`🌐 ${role}: ${r.chain.exit_ip ?? T.ok}`, { id });
      } else if (r?.ok) {                       // live ?unit=: the sub-chain's hop-1 node probed at once
        toast.success(`🌐 ${role}: ${r.ms != null ? `${T.ok} · ${r.ms} мс` : T.ok}`, { id });
      } else {
        toast.error(`🌐 ${role}: ${r?.error ?? T.fail}`, { id });
      }
    } catch (e) {
      toast.error(`🌐 ${role}: ${(e as Error).message}`, { id });
    } finally {
      setBusy(false);
    }
  };
  return { run, busy };
}
