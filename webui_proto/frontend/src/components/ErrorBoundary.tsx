import { Component, type ErrorInfo, type ReactNode } from "react";
import { AlertTriangle, RotateCw } from "lucide-react";
import { Button } from "@/components/ui/button";

interface Props {
  children: ReactNode;
  /** "page" - the whole window; "panel" - a part of it (the rest of the UI stays) */
  scope?: "page" | "panel";
  /** a change of this key clears the error (e.g. another chain selected) */
  resetKey?: unknown;
  testid?: string;
}
interface State {
  error: Error | null;
  key: unknown;
}

/** A render error must not unmount the whole tree (a blank #111318 window): show the error and a way back. */
export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null, key: this.props.resetKey };

  static getDerivedStateFromError(error: unknown): Partial<State> {
    return { error: error instanceof Error ? error : new Error(String(error)) };
  }

  static getDerivedStateFromProps(p: Props, s: State): Partial<State> | null {
    return p.resetKey !== s.key ? { key: p.resetKey, error: null } : null;
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error("[ErrorBoundary]", error, info.componentStack);
  }

  render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    const page = this.props.scope !== "panel";
    return (
      <div
        role="alert"
        data-testid={this.props.testid ?? (page ? "error-page" : "error-panel")}
        className={
          page
            ? "flex h-full flex-col items-center justify-center gap-3 bg-background p-8 text-center text-foreground"
            : "flex min-w-0 flex-1 flex-col items-center justify-center gap-3 p-6 text-center"
        }
      >
        <AlertTriangle className="size-8 text-destructive" />
        <p className="text-sm font-semibold">{page ? "Окно «Цепочки»: ошибка отображения" : "Ошибка отображения панели"}</p>
        <pre data-testid="error-text" className="max-h-48 max-w-full overflow-auto rounded-md border bg-card px-3 py-2 text-left text-xs whitespace-pre-wrap text-destructive">
          {error.message || String(error)}
        </pre>
        <div className="flex gap-2">
          {!page && (
            <Button size="sm" variant="outline" data-testid="btn-error-retry" onClick={() => this.setState({ error: null })}>
              Повторить
            </Button>
          )}
          <Button size="sm" data-testid="btn-error-reload" onClick={() => location.reload()}>
            <RotateCw />Перезагрузить
          </Button>
        </div>
      </div>
    );
  }
}
