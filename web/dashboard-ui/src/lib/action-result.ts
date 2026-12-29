/** Decide whether a shop write actually succeeded. Never treat a missing reply as saved. */

export function actionFailed(data: unknown): string | null {
  if (data == null) return "The shop did not confirm this change.";
  if (typeof data !== "object") return null;
  const row = data as { error?: unknown; success?: unknown; message?: unknown };
  if (row.error) return String(row.error);
  if (row.success === false) return String(row.message || "The change was not saved.");
  return null;
}
