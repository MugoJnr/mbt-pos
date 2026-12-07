/** Helpers for the product-grouped Issues page. Pure functions so they can be tested without a browser. */

export type Batch = {
  layer_id: number;
  label: string;
  batch_code?: string;
  supplier?: string;
  received?: string;
  expires_on?: string;
  remaining_qty: number;
  unit_cost: number | null;
  flags: string[];
};

export type GroupLine = {
  issue_id: number;
  sale_id: number;
  receipt: string;
  date: string;
  qty: number;
  unit_price: number;
  line_total: number;
  unit_cost?: number | null;
  note?: string;
  informational?: boolean;
  should_use_batch?: Batch | null;
  cost_difference?: number;
  line_sold_qty?: number;
  returned_qty?: number;
};

export type BatchGroup = {
  batch: Batch | null;
  issue_id: number | null;
  receipt_count: number;
  units: number;
  value_impact: number | null;
  lines: GroupLine[];
};

export type Bulk = {
  supported: boolean;
  fields: string[];
  override: string | null;
  level: "line" | "batch";
  label: string;
};

export type Problem = {
  rule_code: string;
  severity: "info" | "attention" | "important" | "critical";
  title: string;
  description: string;
  issue_ids: number[];
  issue_count: number;
  receipt_count: number;
  line_count: number;
  units: number;
  value_impact: { amount: number; label: string } | null;
  batch_groups: BatchGroup[];
  repair: { fields?: string[]; label?: string; unsupported?: boolean };
  bulk: Bulk | null;
};

export type ProductRow = {
  product_id: number;
  product_name: string;
  sku: string;
  unit: string;
  severity: Problem["severity"];
  headline: string;
  problem_count: number;
  problems: Problem[];
  issue_count: number;
  receipt_count: number;
  units: number;
  value_impact: number | null;
  batches: Batch[];
};

export type FixDraft = {
  unit_cost: string;
  reason: string;
  confirm: boolean;
  /** Per receipt line or per batch, keyed by the stored issue id. Blank means use the main value. */
  overrides: Record<number, string>;
  /** Issue ids left out of the fix. Empty means everything listed is fixed. */
  excluded: number[];
};

export const emptyDraft = (): FixDraft => ({
  unit_cost: "",
  reason: "",
  confirm: false,
  overrides: {},
  excluded: [],
});

const FLAG_TEXT: Record<string, string> = {
  no_cost: "No buying price",
  negative: "Negative stock in batch",
  expired: "Expired",
  empty: "Empty",
  missing: "Batch record missing",
};

export function flagLabel(flag: string): string {
  return FLAG_TEXT[flag] || flag;
}

export function batchTitle(batch: Batch | null | undefined): string {
  if (!batch) return "No batch (nothing was in stock to cost against)";
  const parts = [batch.label];
  if (batch.supplier) parts.push(batch.supplier);
  if (batch.received) parts.push(`received ${batch.received}`);
  return parts.join(" · ");
}

export function qtyText(value: number): string {
  const rounded = Math.round((Number(value) || 0) * 10000) / 10000;
  return String(rounded);
}

function positive(raw: string): number | null {
  const text = String(raw ?? "")
    .trim()
    .replace(/,/g, "");
  if (!/^\d+(\.\d+)?$/.test(text)) return null;
  const value = Number(text);
  return Number.isFinite(value) && value > 0 ? value : null;
}

function nonNegative(raw: string): number | null {
  const text = String(raw ?? "")
    .trim()
    .replace(/,/g, "");
  if (!/^\d+(\.\d+)?$/.test(text)) return null;
  const value = Number(text);
  return Number.isFinite(value) ? value : null;
}

/** Issue ids the fix will touch: everything listed except what the user unticked. */
export function chosenIssueIds(problem: Problem, draft: FixDraft): number[] {
  const out = new Set(draft.excluded);
  return problem.issue_ids.filter((id) => !out.has(id));
}

/**
 * Build the body for POST /issues/product/:id/repair, or say what is missing.
 * Nothing is sent when the main value is bad, so a typo never reaches the till.
 */
export function buildGroupRepair(
  problem: Problem,
  draft: FixDraft,
): { body: Record<string, unknown> } | { error: string } {
  const bulk = problem.bulk;
  if (!bulk?.supported) return { error: "This problem has no whole-product fix." };
  const chosen = chosenIssueIds(problem, draft);
  if (!chosen.length) return { error: "Tick at least one line to fix." };
  const body: Record<string, unknown> = { rule_code: problem.rule_code };
  if (bulk.fields.includes("unit_cost")) {
    const cost = positive(draft.unit_cost);
    if (cost === null) return { error: "Enter the buying price, above zero." };
    body.unit_cost = cost;
  }
  if (bulk.fields.includes("reason")) {
    const reason = draft.reason.trim();
    if (reason.length < 3) return { error: "Enter a reason, for example the supplier invoice." };
    body.reason = reason;
  }
  if (bulk.fields.includes("confirm")) {
    if (!draft.confirm) return { error: "Tick the box to confirm." };
    body.confirm = true;
  }
  const overrides: Record<string, number> = {};
  if (bulk.override) {
    for (const id of chosen) {
      const raw = (draft.overrides[id] ?? "").trim();
      if (!raw) continue;
      const value = bulk.override === "returned_qty" ? nonNegative(raw) : positive(raw);
      if (value === null) return { error: "One of the single-line values is not a valid number." };
      overrides[String(id)] = value;
    }
  }
  if (Object.keys(overrides).length) body.overrides = overrides;
  if (chosen.length !== problem.issue_ids.length) body.issue_ids = chosen;
  return { body };
}

export function fixButtonText(problem: Problem, draft: FixDraft): string {
  const count = chosenIssueIds(problem, draft).length;
  const noun =
    problem.bulk?.level === "batch"
      ? count === 1
        ? "batch"
        : "batches"
      : count === 1
        ? "receipt"
        : "receipts";
  switch (problem.rule_code) {
    case "SALE-UNCOSTED":
      return `Cost ${count} ${noun}`;
    case "FIFO-SKIPPED":
      return `Move ${count} ${noun} to the older batch`;
    case "RETURN-OVER":
      return `Correct ${count} ${noun}`;
    case "BATCH-NO-COST":
      return `Set the price on ${count} ${noun}`;
    case "BATCH-EXPIRED":
      return `Write off ${count} expired ${noun}`;
    default:
      return `Fix ${count} ${noun}`;
  }
}

export function resultMessage(result: {
  error?: string;
  note?: string;
  applied?: unknown[];
  skipped?: { reason?: string }[];
  still_open?: number;
}): { ok: boolean; text: string } {
  if (!result || result.error)
    return { ok: false, text: result?.error || "The correction was not saved." };
  const applied = result.applied?.length ?? 0;
  if (!applied)
    return { ok: true, text: result.note || "Nothing left to fix. These were already corrected." };
  return { ok: true, text: result.note || `Corrected ${applied}.` };
}
