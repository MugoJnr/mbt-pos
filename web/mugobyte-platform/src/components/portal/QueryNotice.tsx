import { AlertTriangle, Loader2 } from "lucide-react";

export function QueryNotice({
  loading,
  error,
  loadingLabel = "Loading…",
}: {
  loading?: boolean;
  error?: string;
  loadingLabel?: string;
}) {
  if (loading) {
    return (
      <div className="flex items-center gap-2 rounded-xl border border-border bg-card px-4 py-6 text-sm text-muted-foreground" role="status">
        <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
        {loadingLabel}
      </div>
    );
  }
  if (error) {
    return (
      <div className="flex items-start gap-2 rounded-xl border border-destructive/40 bg-destructive/10 px-4 py-4 text-sm text-foreground" role="alert">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" aria-hidden />
        <span>{error}</span>
      </div>
    );
  }
  return null;
}
