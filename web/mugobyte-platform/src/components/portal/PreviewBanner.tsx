function previewPersona(): string {
  if (!import.meta.env.DEV || typeof window === "undefined") return "";
  const host = window.location.hostname;
  if (host !== "localhost" && host !== "127.0.0.1") return "";
  return sessionStorage.getItem("mbt_preview") || "";
}

export function PreviewBanner() {
  if (!import.meta.env.DEV) return null;
  const persona = previewPersona();
  if (!persona) return null;
  const label =
    persona === "admin"
      ? "platform admin"
      : persona === "none"
        ? "account with no products"
        : persona === "multi"
          ? "POS, Pulse and ExamHub"
          : "POS only";
  return (
    <p className="border-b border-primary/30 bg-primary/10 px-4 py-1.5 text-center text-xs text-foreground" role="status">
      Preview data ({label}). This is not a live account.
    </p>
  );
}
