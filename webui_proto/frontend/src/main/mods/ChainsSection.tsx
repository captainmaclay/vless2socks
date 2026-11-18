/** "Моды -> Цепочки": the chains window (src/App.tsx) built into the shell at #/mods/chains[/<cid>].
 * It keeps its own API and SSE (/api/events - open only while this section is mounted) and its state key ["state"]
 * in the shared QueryClient; inside the shell it hides its "⌂ vless2socks" and theme buttons (the shell has them). */
import { useEffect } from "react";
import ChainsApp from "@/App";
import { useUi } from "@/store";

export function ChainsSection({ focus }: { focus?: string }) {
  useEffect(() => {
    if (!focus) return;
    useUi.getState().openApps(null);
    useUi.getState().select(focus);                     // App keeps a selection that exists in its state
  }, [focus]);
  return (
    <div className="min-h-0 flex-1" data-testid="mods-section-chains">
      <ChainsApp embedded />
    </div>
  );
}
