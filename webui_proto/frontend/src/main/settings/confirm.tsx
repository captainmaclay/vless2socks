/** A yes/no question (askyesno of the Tk window): confirm-dialog, confirm-yes, confirm-no. */
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";

export interface Ask {
  title: string;
  text: string;
  yes: string;
  danger?: boolean;
  onYes: () => void;
}

export function ConfirmDialog({ ask, onClose }: { ask: Ask | null; onClose: () => void }) {
  return (
    <Dialog open={!!ask} onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent data-testid="confirm-dialog" className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{ask?.title}</DialogTitle>
          <DialogDescription className="whitespace-pre-line">{ask?.text}</DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="secondary" data-testid="confirm-no" onClick={onClose} autoFocus>Нет</Button>
          <Button variant={ask?.danger ? "destructive" : "default"} data-testid="confirm-yes"
            onClick={() => { const a = ask; onClose(); a?.onYes(); }}>{ask?.yes}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
