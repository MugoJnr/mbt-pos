/** Decide whether a shop write actually succeeded. Never treat a missing reply as saved. */

const CONFIRM_KEYS = [
  "success",
  "id",
  "status",
  "approved",
  "approved_count",
  "reference",
  "receipt_number",
  "sale_id",
  "payment_number",
  "expense_number",
  "transfer_number",
  "entry_number",
  "updated",
  "config_version",
  "collection_receipt",
  "request_number",
];

export function actionFailed(data: unknown): string | null {
  if (data == null) return "The shop did not confirm this change.";
  if (typeof data !== "object" || Array.isArray(data)) return "The shop did not confirm this change.";
  const row = data as Record<string, unknown>;
  if (row.error) return String(row.error);
  if (row.success === false) return String(row.message || "The change was not saved.");
  if (Object.keys(row).length === 0) return "The shop did not confirm this change.";
  if (row.success === true) return null;
  if (CONFIRM_KEYS.some((key) => row[key] !== undefined && row[key] !== null && row[key] !== "")) {
    return null;
  }
  return "The shop did not confirm this change.";
}

export function bulkOutcome(data: unknown): { ok: boolean; partial: boolean; message: string } {
  const failed = actionFailed(data);
  if (failed) return { ok: false, partial: false, message: failed };
  const row = data as { approved_count?: number; failed_count?: number; total?: number; failed?: { label?: string; error?: string }[] };
  const approved = Number(row.approved_count || 0);
  const failedCount = Number(row.failed_count || 0);
  const total = Number(row.total || 0);
  if (total <= 0 && approved <= 0) {
    return { ok: false, partial: false, message: "Nothing was approved." };
  }
  if (failedCount > 0 || approved < total) {
    const reasons = (row.failed || []).map((item) => `${item.label || "Request"}: ${item.error || "not saved"}`).join(" · ");
    return {
      ok: false,
      partial: approved > 0,
      message: `Approved ${approved} of ${total}.${reasons ? ` ${reasons}` : ""}`,
    };
  }
  return { ok: true, partial: false, message: `Approved ${approved} of ${total}.` };
}
