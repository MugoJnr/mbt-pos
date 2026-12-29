import { createFileRoute } from "@tanstack/react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { AlertTriangle, ChevronDown, ChevronRight } from "lucide-react";
import { AppShell } from "@/components/app-shell";
import { Badge, Button, Card, EmptyState, Input, PageHeader } from "@/components/ui-kit";
import { GET, POST, POST_LONG } from "@/lib/api";
import { actionFailed, notifyError, notifyPartial, notifySuccess } from "@/lib/action-feedback";
import { useAuth } from "@/lib/auth";
import { KES } from "@/lib/format";
import {
  batchTitle,
  buildGroupRepair,
  chosenIssueIds,
  emptyDraft,
  fixButtonText,
  flagLabel,
  qtyText,
  resultMessage,
  type Batch,
  type BatchGroup,
  type FixDraft,
  type GroupLine,
  type Problem,
  type ProductRow,
} from "@/lib/issue-groups";

export const Route = createFileRoute("/issues")({
  component: IssuesPage,
});

type Issue = {
  id: number;
  rule_code: string;
  severity: "info" | "attention" | "important" | "critical";
  title: string;
  explanation: string;
  status: string;
  first_detected?: string;
  destination?: { web?: string; product_id?: number; sale_id?: number };
  evidence?: { name?: string; price?: number; cost_price?: number; receipts?: string };
  repair?: { fields?: string[]; label?: string; unsupported?: boolean };
};

type Summary = { open: number; info: number; attention: number; important: number; critical: number };

type GroupedPayload = {
  products: ProductRow[];
  other: Issue[];
  totals: { products: number; receipts: number; issues: number; other: number };
  summary: Summary;
};

const TONE: Record<string, "info" | "warn" | "err" | "ok"> = {
  info: "info",
  attention: "warn",
  important: "err",
  critical: "err",
};

function RepairForm({ issue, onDone }: { issue: Issue; onDone: () => void }) {
  const fields = issue.repair?.fields || [];
  const [values, setValues] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const set = (key: string, value: string) => setValues((current) => ({ ...current, [key]: value }));
  async function submit() {
    const body: Record<string, string | number | boolean> = {};
    for (const field of fields) {
      const raw = (values[field] || "").trim();
      if (field === "action") body.action = raw || "cancel";
      else if (["receipt_id", "sale_id", "original_sale_id", "counted_qty", "cost_price", "price", "unit_cost", "quantity", "amount_paid", "returned_qty"].includes(field)) {
        body[field] = Number(raw);
      } else body[field] = raw;
    }
    if (issue.rule_code === "STOCKTAKE-LEFT-OPEN") body.action = "cancel";
    if (issue.rule_code === "BATCH-EXPIRED") body.action = "write_off";
    if (fields.includes("confirm")) body.confirm = true;
    setBusy(true);
    const result = await POST<{ error?: string; success?: boolean; resolved?: boolean; note?: string }>(
      `/issues/${issue.id}/repair`,
      body,
    );
    setBusy(false);
    if (!result || result.error || result.success === false) {
      notifyError(result?.error || "The correction was not saved.");
      return;
    }
    notifySuccess(result.resolved ? "Corrected. The issue is resolved." : (result.note || "Saved. The issue is being checked again."));
    onDone();
  }
  return (
    <div className="mt-3 flex flex-wrap items-end gap-2">
      <p className="w-full text-xs text-text2">{issue.repair?.label}</p>
      {["cost_price", "unit_cost", "price", "counted_qty", "quantity", "amount_paid"].some((field) => fields.includes(field)) ? (
        <Input
          value={values[fields.find((field) => ["cost_price", "unit_cost", "price", "counted_qty", "quantity", "amount_paid"].includes(field)) || ""] || ""}
          onChange={(event) => {
            const key = fields.find((field) => ["cost_price", "unit_cost", "price", "counted_qty", "quantity", "amount_paid"].includes(field)) || "cost_price";
            set(key, event.target.value);
          }}
          placeholder={
            fields.includes("counted_qty") ? "Counted quantity"
              : fields.includes("quantity") ? "Quantity"
              : fields.includes("amount_paid") ? "Amount paid"
              : fields.includes("price") ? "Selling price"
              : "Buying price"
          }
          className="h-10 w-40"
        />
      ) : null}
      {fields.includes("reason") ? (
        <Input value={values.reason || ""} onChange={(event) => set("reason", event.target.value)} placeholder="Reason" className="h-10 min-w-[180px] flex-1" />
      ) : null}
      {fields.includes("reference") ? (
        <Input value={values.reference || ""} onChange={(event) => set("reference", event.target.value)} placeholder="New reference" className="h-10 min-w-[160px]" />
      ) : null}
      {fields.includes("mpesa_ref") ? (
        <Input value={values.mpesa_ref || ""} onChange={(event) => set("mpesa_ref", event.target.value)} placeholder="Corrected M-Pesa code" className="h-10 min-w-[180px]" />
      ) : null}
      {fields.includes("returned_qty") ? (
        <Input value={values.returned_qty || ""} onChange={(event) => set("returned_qty", event.target.value)} placeholder="Returned quantity" className="h-10 w-40" />
      ) : null}
      {fields.includes("original_sale_id") ? (
        <Input value={values.original_sale_id || ""} onChange={(event) => set("original_sale_id", event.target.value)} placeholder="Original sale id" className="h-10 w-40" />
      ) : null}
      {fields.includes("debit_account") ? (
        <Input value={values.debit_account || ""} onChange={(event) => set("debit_account", event.target.value)} placeholder="Debit account" className="h-10 min-w-[140px]" />
      ) : null}
      {fields.includes("credit_account") ? (
        <Input value={values.credit_account || ""} onChange={(event) => set("credit_account", event.target.value)} placeholder="Credit account" className="h-10 min-w-[140px]" />
      ) : null}
      {fields.includes("receipt_id") || fields.includes("sale_id") ? (
        <Input
          value={values.receipt_id || values.sale_id || ""}
          onChange={(event) => set(fields.includes("sale_id") ? "sale_id" : "receipt_id", event.target.value)}
          placeholder={fields.includes("sale_id") ? "Receipt id" : "Delivery id"}
          className="h-10 w-32"
        />
      ) : null}
      <Button variant="primary" className="min-h-[40px]" disabled={busy} onClick={() => void submit()}>
        {issue.rule_code === "STOCKTAKE-LEFT-OPEN" ? "Cancel count"
          : issue.rule_code === "DEBT-BALANCE" ? "Reconcile balance"
          : issue.rule_code === "BATCH-EXPIRED" ? "Write off this batch"
          : issue.rule_code === "FIFO-SKIPPED" ? "Move to older batch"
          : issue.rule_code === "BACKUP-UNVERIFIED" ? "Mark backup failed"
          : issue.rule_code === "PERM-DRIFT" ? "Remove permission"
          : issue.rule_code === "ACCT-UNBALANCED" ? "Post adjusting journal"
          : issue.rule_code === "ACCT-SALE-NO-JOURNAL" ? "Post sale journal"
          : "Save correction"}
      </Button>
    </div>
  );
}

function FlagBadges({ batch }: { batch: Batch }) {
  const shown = batch.flags.filter((flag) => flag !== "empty");
  if (!shown.length) return null;
  return (
    <>
      {shown.map((flag) => (
        <Badge key={flag} tone={flag === "negative" || flag === "expired" ? "err" : "warn"}>
          {flagLabel(flag)}
        </Badge>
      ))}
    </>
  );
}

function LineTable({
  problem,
  group,
  draft,
  setDraft,
  canFix,
}: {
  problem: Problem;
  group: BatchGroup;
  draft: FixDraft;
  setDraft: (next: FixDraft) => void;
  canFix: boolean;
}) {
  const bulk = problem.bulk;
  const lineLevel = !!bulk && bulk.level === "line" && canFix;
  const overrideLabel =
    bulk?.override === "returned_qty" ? "Returned qty" : bulk?.override === "unit_cost" ? "Own price" : "";
  if (!group.lines.length) return null;
  const toggle = (id: number) =>
    setDraft({
      ...draft,
      excluded: draft.excluded.includes(id) ? draft.excluded.filter((x) => x !== id) : [...draft.excluded, id],
    });
  return (
    <div className="mt-2 overflow-x-auto">
      <table className="w-full min-w-[560px] text-left text-sm">
        <thead className="text-xs uppercase tracking-wide text-text2">
          <tr>
            {lineLevel ? <th className="w-8 py-1 pr-2">Fix</th> : null}
            <th className="py-1 pr-3">Receipt</th>
            <th className="py-1 pr-3">Date</th>
            <th className="py-1 pr-3 text-right">Qty</th>
            <th className="py-1 pr-3 text-right">Price</th>
            <th className="py-1 pr-3 text-right">Cost</th>
            {lineLevel && overrideLabel ? <th className="py-1 text-right">{overrideLabel}</th> : null}
          </tr>
        </thead>
        <tbody>
          {group.lines.map((line: GroupLine, index) => (
            <tr key={`${line.issue_id}-${line.sale_id}-${index}`} className="border-t border-border">
              {lineLevel ? (
                <td className="py-1 pr-2">
                  <input
                    type="checkbox"
                    aria-label={`Include receipt ${line.receipt}`}
                    checked={!draft.excluded.includes(line.issue_id)}
                    onChange={() => toggle(line.issue_id)}
                  />
                </td>
              ) : null}
              <td className="py-1 pr-3 font-medium">
                {line.receipt}
              </td>
              <td className="py-1 pr-3 text-text2">{line.date}</td>
              <td className="py-1 pr-3 text-right tabular-nums">{qtyText(line.qty)}</td>
              <td className="py-1 pr-3 text-right tabular-nums">{KES(line.unit_price)}</td>
              <td className="py-1 pr-3 text-right tabular-nums">
                {line.unit_cost == null ? "No cost" : KES(line.unit_cost)}
              </td>
              {lineLevel && overrideLabel ? (
                <td className="py-1 text-right">
                  <Input
                    value={draft.overrides[line.issue_id] || ""}
                    onChange={(event) =>
                      setDraft({ ...draft, overrides: { ...draft.overrides, [line.issue_id]: event.target.value } })
                    }
                    placeholder="same"
                    className="ml-auto h-8 w-24 text-right"
                  />
                </td>
              ) : null}
            </tr>
          ))}
        </tbody>
      </table>
      {group.lines.some((line) => line.should_use_batch) ? (
        <p className="mt-1 text-xs text-text2">
          These should have used {batchTitle(group.lines[0].should_use_batch)}, which still had stock.
        </p>
      ) : null}
      {group.lines.some((line) => line.informational) ? (
        <p className="mt-1 text-xs text-text2">
          These receipts already sold from this batch at no cost. Setting the batch price fixes new sales and the
          stock value. It does not rewrite past receipts.
        </p>
      ) : null}
    </div>
  );
}

function ProblemBlock({
  product,
  problem,
  canManage,
  onDone,
}: {
  product: ProductRow;
  problem: Problem;
  canManage: boolean;
  onDone: () => void;
}) {
  const [draft, setDraft] = useState<FixDraft>(emptyDraft());
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const bulk = problem.bulk;
  const canFix = canManage && !!bulk?.supported;
  const single = !bulk && problem.issue_ids.length === 1 && !problem.repair?.unsupported;

  async function submit() {
    const built = buildGroupRepair(problem, draft);
    if ("error" in built) {
      notifyError(built.error);
      return;
    }
    setBusy(true);
    const result = await POST<{ error?: string; note?: string; applied?: unknown[] }>(
      `/issues/product/${product.product_id}/repair`,
      built.body,
    );
    setBusy(false);
    const message = resultMessage(result || {});
    if (message.ok) {
      notifySuccess(message.text);
      setDraft(emptyDraft());
      onDone();
    } else notifyError(message.text);
  }

  async function dismissOrSnooze(kind: "dismiss" | "snooze") {
    if (reason.trim().length < 3) {
      notifyError("Enter a reason first.");
      return;
    }
    const result = await POST<{ error?: string; applied?: number[]; skipped?: { reason: string }[] }>(
      `/issues/product/${product.product_id}/${kind}`,
      { rule_code: problem.rule_code, reason, days: 3, issue_ids: chosenIssueIds(problem, draft) },
    );
    if (!result || result.error) {
      notifyError(result?.error || "Not saved.");
      return;
    }
    const skipped = result.skipped?.length || 0;
    const summary =
      `${kind === "dismiss" ? "Dismissed" : "Snoozed for 3 days"} ${result.applied?.length || 0}.` +
      (skipped ? ` ${skipped} left alone because they also affect another product.` : "");
    if (skipped) notifyPartial(summary);
    else notifySuccess(summary);
    setReason("");
    onDone();
  }

  const asIssue: Issue | null = single
    ? {
        id: problem.issue_ids[0],
        rule_code: problem.rule_code,
        severity: problem.severity,
        title: problem.title,
        explanation: problem.description,
        status: "open",
        repair: problem.repair,
      }
    : null;

  return (
    <div className="rounded-lg border border-border p-3">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={TONE[problem.severity] || "info"}>{problem.severity}</Badge>
        <h4 className="font-semibold text-text">{problem.title}</h4>
        <span className="text-xs text-text2">{problem.rule_code}</span>
      </div>
      <p className="mt-1 text-sm text-text2">{problem.description}</p>
      <div className="mt-2 flex flex-wrap gap-x-5 gap-y-1 text-sm">
        {problem.receipt_count ? (
          <span>
            <b className="tabular-nums">{problem.receipt_count}</b> receipt{problem.receipt_count === 1 ? "" : "s"}
          </span>
        ) : null}
        {problem.units ? (
          <span>
            <b className="tabular-nums">{qtyText(problem.units)}</b> {product.unit || "units"}
          </span>
        ) : null}
        {problem.value_impact ? (
          <span>
            {problem.value_impact.label}: <b className="tabular-nums">{KES(problem.value_impact.amount)}</b>
          </span>
        ) : null}
      </div>

      {problem.batch_groups.map((group) => {
        const key = group.batch ? group.batch.layer_id : "none";
        const batchLevel = !!bulk && bulk.level === "batch" && canFix && group.issue_id != null;
        return (
          <div key={key} className="mt-3 rounded-md bg-muted/40 p-2">
            <div className="flex flex-wrap items-center gap-2 text-sm">
              {batchLevel ? (
                <input
                  type="checkbox"
                  aria-label={`Include ${group.batch?.label}`}
                  checked={!draft.excluded.includes(group.issue_id as number)}
                  onChange={() => {
                    const id = group.issue_id as number;
                    setDraft({
                      ...draft,
                      excluded: draft.excluded.includes(id)
                        ? draft.excluded.filter((x) => x !== id)
                        : [...draft.excluded, id],
                    });
                  }}
                />
              ) : null}
              <span className="font-medium">{batchTitle(group.batch)}</span>
              {group.batch ? <FlagBadges batch={group.batch} /> : null}
              {group.batch ? (
                <span className="text-xs text-text2">
                  {qtyText(group.batch.remaining_qty)} left ·{" "}
                  {group.batch.unit_cost ? `cost ${KES(group.batch.unit_cost)}` : "no cost"}
                  {group.batch.expires_on ? ` · expires ${group.batch.expires_on}` : ""}
                </span>
              ) : null}
              {batchLevel && bulk?.override === "unit_cost" ? (
                <Input
                  value={draft.overrides[group.issue_id as number] || ""}
                  onChange={(event) =>
                    setDraft({
                      ...draft,
                      overrides: { ...draft.overrides, [group.issue_id as number]: event.target.value },
                    })
                  }
                  placeholder="This batch's own price"
                  className="ml-auto h-8 w-44 text-right"
                />
              ) : null}
            </div>
            {group.batch || group.lines.length ? (
              <p className="mt-1 text-xs text-text2">
                {group.receipt_count} receipt{group.receipt_count === 1 ? "" : "s"}
                {group.value_impact != null ? ` · ${KES(group.value_impact)}` : ""}
              </p>
            ) : null}
            <LineTable problem={problem} group={group} draft={draft} setDraft={setDraft} canFix={canFix} />
          </div>
        );
      })}

      {canFix && bulk ? (
        <div className="mt-3 flex flex-wrap items-end gap-2">
          <p className="w-full text-xs text-text2">{bulk.label}</p>
          {bulk.fields.includes("unit_cost") ? (
            <Input
              value={draft.unit_cost}
              onChange={(event) => setDraft({ ...draft, unit_cost: event.target.value })}
              placeholder="Buying price"
              className="h-10 w-40"
            />
          ) : null}
          {bulk.fields.includes("reason") ? (
            <Input
              value={draft.reason}
              onChange={(event) => setDraft({ ...draft, reason: event.target.value })}
              placeholder={problem.rule_code === "SALE-UNCOSTED" ? "Reason, e.g. invoice number" : "Reason"}
              className="h-10 min-w-[200px] flex-1"
            />
          ) : null}
          {bulk.fields.includes("confirm") ? (
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={draft.confirm}
                onChange={(event) => setDraft({ ...draft, confirm: event.target.checked })}
              />
              I confirm this change
            </label>
          ) : null}
          <Button variant="primary" className="min-h-[40px]" disabled={busy} onClick={() => void submit()}>
            {busy ? "Saving…" : fixButtonText(problem, draft)}
          </Button>
        </div>
      ) : null}
      {canManage && asIssue ? <RepairForm issue={asIssue} onDone={onDone} /> : null}
      {canManage && !bulk && !asIssue ? (
        <p className="mt-2 text-xs text-text2">{problem.repair?.label}</p>
      ) : null}
      {canManage && problem.severity !== "critical" ? (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <Input
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            placeholder="Reason, if you dismiss or snooze"
            className="h-10 min-w-[220px] flex-1"
          />
          <Button variant="secondary" className="min-h-[40px]" onClick={() => void dismissOrSnooze("snooze")}>
            Snooze 3 days
          </Button>
          <Button variant="secondary" className="min-h-[40px]" onClick={() => void dismissOrSnooze("dismiss")}>
            Dismiss
          </Button>
        </div>
      ) : null}
    </div>
  );
}

function ProductCard({
  product,
  status,
  canManage,
  onDone,
}: {
  product: ProductRow;
  status: string;
  canManage: boolean;
  onDone: () => void;
}) {
  const [open, setOpen] = useState(false);
  const Chevron = open ? ChevronDown : ChevronRight;
  const manage = canManage && status === "open";
  return (
    <Card className="p-0">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className="flex w-full flex-wrap items-center gap-x-4 gap-y-1 p-4 text-left"
      >
        <Chevron className="h-4 w-4 shrink-0 text-text2" />
        <Badge tone={TONE[product.severity] || "info"}>{product.severity}</Badge>
        <span className="min-w-[160px] flex-1">
          <span className="block font-semibold text-text">{product.product_name}</span>
          <span className="block text-sm text-text2">
            {product.headline}
            {product.problem_count > 1 ? ` and ${product.problem_count - 1} more` : ""}
          </span>
        </span>
        <span className="text-sm tabular-nums">
          <b>{product.receipt_count}</b> receipt{product.receipt_count === 1 ? "" : "s"}
        </span>
        {product.units ? (
          <span className="text-sm tabular-nums">
            <b>{qtyText(product.units)}</b> {product.unit || "units"}
          </span>
        ) : null}
        {product.value_impact != null ? (
          <span className="text-sm tabular-nums">
            <b>{KES(product.value_impact)}</b> at stake
          </span>
        ) : null}
      </button>
      {open ? (
        <div className="space-y-3 border-t border-border p-4">
          {product.problems.map((problem) => (
            <ProblemBlock
              key={problem.rule_code}
              product={product}
              problem={problem}
              canManage={manage}
              onDone={onDone}
            />
          ))}
          {product.batches.length ? (
            <details className="text-sm">
              <summary className="cursor-pointer font-medium">Batches of this product ({product.batches.length})</summary>
              <ul className="mt-2 space-y-1">
                {product.batches.map((batch) => (
                  <li key={batch.layer_id} className="flex flex-wrap items-center gap-2">
                    <span>{batchTitle(batch)}</span>
                    <span className="text-xs text-text2">
                      {qtyText(batch.remaining_qty)} left ·{" "}
                      {batch.unit_cost ? `cost ${KES(batch.unit_cost)}` : "no cost"}
                    </span>
                    <FlagBadges batch={batch} />
                  </li>
                ))}
              </ul>
            </details>
          ) : null}
          <div className="flex gap-4 text-sm font-semibold">
            <a href="/inventory" className="text-gold underline">
              Open inventory
            </a>
            {product.receipt_count ? (
              <a href="/receipts" className="text-gold underline">
                Open receipts
              </a>
            ) : null}
          </div>
        </div>
      ) : null}
    </Card>
  );
}

type BulkPreview = {
  eligible_products?: number;
  uncosted_sales?: number;
  uncosted_lines?: number;
  uncosted_units?: number;
  uncosted_revenue?: number;
  stock_without_cost?: number;
  skipped_products?: number;
  skipped_uncosted_sales?: number;
  skipped_no_buying_price?: number;
  can_apply?: boolean;
  error?: string;
};

type BulkResult = {
  success?: boolean;
  error?: string;
  message?: string;
  products_updated?: number;
  sales_updated?: number;
  units_costed?: number;
  stock_costed?: number;
  skipped_products?: number;
  errors?: { product_id?: number; name?: string; error?: string }[];
};

function BulkCostBackfill({ onDone }: { onDone: () => void }) {
  const qc = useQueryClient();
  const previewQ = useQuery({
    queryKey: ["bulk-cost-backfill"],
    queryFn: () => GET<BulkPreview>("/products/cost-backfill/bulk"),
  });
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<BulkResult | null>(null);
  const preview = previewQ.data;
  const eligible = Number(preview?.eligible_products || 0);
  const skipped = Number(preview?.skipped_no_buying_price || preview?.skipped_products || 0);
  if (previewQ.isLoading || preview?.error || (eligible <= 0 && !result)) return null;

  async function apply() {
    const receipts = Number(preview?.uncosted_sales || 0);
    const stock = Number(preview?.stock_without_cost || 0);
    const ok = window.confirm(
      `Use the buying price already saved on ${eligible} product${eligible === 1 ? "" : "s"}?\n\n` +
        `${receipts} receipt${receipts === 1 ? "" : "s"} and ${stock} shelf units will get that cost. ` +
        "Sale totals and stock quantities do not change. Products with no buying price are left alone.",
    );
    if (!ok) return;
    setBusy(true);
    try {
      const res = await POST<BulkResult>("/products/cost-backfill/bulk", {});
      if (!res || res.error || res.success === false) {
        notifyError(res?.error || "The buying prices were not applied.");
        return;
      }
      setResult(res);
      notifySuccess(res.message || "Costs updated.");
      await qc.invalidateQueries({ queryKey: ["bulk-cost-backfill"] });
      await qc.invalidateQueries({ queryKey: ["issues"] });
      await qc.invalidateQueries({ queryKey: ["products"] });
      onDone();
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card className="mb-4 border-amber-300 bg-amber-50 p-4 text-amber-950" data-testid="bulk-cost-backfill">
      <div className="font-semibold">Saved buying prices can fill missing costs</div>
      {eligible > 0 ? (
        <p className="mt-1 text-sm">
          <b className="tabular-nums">{eligible}</b> product{eligible === 1 ? "" : "s"},{" "}
          <b className="tabular-nums">{Number(preview?.uncosted_sales || 0)}</b> receipt
          {Number(preview?.uncosted_sales || 0) === 1 ? "" : "s"},{" "}
          <b className="tabular-nums">{qtyText(Number(preview?.uncosted_units || 0))}</b> sold units
          {Number(preview?.uncosted_revenue || 0) > 0 ? ` (${KES(Number(preview?.uncosted_revenue || 0))})` : ""}
          {Number(preview?.stock_without_cost || 0) > 0 ? (
            <>
              , and <b className="tabular-nums">{qtyText(Number(preview?.stock_without_cost || 0))}</b> shelf units
            </>
          ) : null}{" "}
          can be costed from the buying price already saved on the card.
        </p>
      ) : (
        <p className="mt-1 text-sm">No product with a saved buying price still has uncosted sales or shelf stock.</p>
      )}
      {skipped > 0 ? (
        <p className="mt-1 text-sm">
          {skipped} product{skipped === 1 ? "" : "s"} still {skipped === 1 ? "needs" : "need"} a buying price first
          {Number(preview?.skipped_uncosted_sales || 0) > 0
            ? ` (${preview?.skipped_uncosted_sales} uncosted receipt${Number(preview?.skipped_uncosted_sales) === 1 ? "" : "s"})`
            : ""}
          . Those products are left alone.
        </p>
      ) : null}
      {preview?.can_apply && eligible > 0 ? (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <Button variant="primary" className="min-h-[44px]" disabled={busy} onClick={() => void apply()}>
            {busy ? "Costing saved buying prices…" : "Use saved buying prices"}
          </Button>
          <span className="text-xs">Sale totals and stock quantities do not change. This runs once for every eligible product.</span>
        </div>
      ) : eligible > 0 ? (
        <p className="mt-2 text-xs">An administrator can apply the saved buying prices here.</p>
      ) : null}
      {result ? (
        <p className="mt-2 text-sm font-medium" data-testid="bulk-cost-backfill-result">
          {result.message}
          {result.errors?.length
            ? ` ${result.errors.length} product${result.errors.length === 1 ? "" : "s"} could not be updated.`
            : ""}
        </p>
      ) : null}
    </Card>
  );
}

type SaleJournalPreview = {
  eligible_sales?: number;
  revenue?: number;
  cogs?: number;
  voided_to_reverse?: number;
  skipped_closed?: number;
  can_apply?: boolean;
  error?: string;
};

type RedatePreview = {
  eligible_journals?: number;
  amount?: number;
  skipped_closed?: number;
  can_apply?: boolean;
  error?: string;
};

type DuplicateCogsPreview = {
  eligible_sales?: number;
  amount?: number;
  skipped_closed?: number;
  can_apply?: boolean;
  error?: string;
};

function BulkBooksRepair({ onDone }: { onDone: () => void }) {
  const qc = useQueryClient();
  const salesQ = useQuery({
    queryKey: ["sale-journal-backfill"],
    queryFn: () => GET<SaleJournalPreview>("/finance/sale-journals/backfill"),
  });
  const datesQ = useQuery({
    queryKey: ["cost-correction-redate"],
    queryFn: () => GET<RedatePreview>("/finance/cost-corrections/redate"),
  });
  const dupsQ = useQuery({
    queryKey: ["duplicate-cogs-repair"],
    queryFn: () => GET<DuplicateCogsPreview>("/finance/duplicate-cogs/repair"),
  });
  const [busy, setBusy] = useState<"sales" | "dates" | "cogs" | "">("");
  const [saleMsg, setSaleMsg] = useState("");
  const [dateMsg, setDateMsg] = useState("");
  const [dupMsg, setDupMsg] = useState("");
  const sales = salesQ.data;
  const dates = datesQ.data;
  const dups = dupsQ.data;
  const saleN = Number(sales?.eligible_sales || 0) + Number(sales?.voided_to_reverse || 0);
  const dateN = Number(dates?.eligible_journals || 0);
  const dupN = Number(dups?.eligible_sales || 0);
  if ((salesQ.isLoading && datesQ.isLoading && dupsQ.isLoading) || (saleN <= 0 && dateN <= 0 && dupN <= 0 && !saleMsg && !dateMsg && !dupMsg)) return null;

  async function applySales() {
    const n = Number(sales?.eligible_sales || 0);
    const voids = Number(sales?.voided_to_reverse || 0);
    const ok = window.confirm(
      `Post journals for ${n} completed sale${n === 1 ? "" : "s"}` +
        (voids ? ` and reverse ${voids} voided sale${voids === 1 ? "" : "s"} still in the books` : "") +
        "?\n\nEach journal uses the sale's own business day. Cost already recorded later is not counted twice. Sale totals and stock quantities do not change. Closed months are left alone.",
    );
    if (!ok) return;
    setBusy("sales");
    try {
      const res = await POST_LONG<{ success?: boolean; error?: string; message?: string }>("/finance/sale-journals/backfill", {});
      if (actionFailed(res)) {
        notifyError(actionFailed(res) || "The sale journals were not posted.");
        return;
      }
      setSaleMsg(res?.message || "Journals posted.");
      notifySuccess(res?.message || "Journals posted.");
      await qc.invalidateQueries({ queryKey: ["sale-journal-backfill"] });
      await qc.invalidateQueries({ queryKey: ["issues"] });
      onDone();
    } finally {
      setBusy("");
    }
  }

  async function applyDates() {
    const n = Number(dates?.eligible_journals || 0);
    const ok = window.confirm(
      `Move ${n} cost correction${n === 1 ? "" : "s"} onto the sale day?\n\n` +
        "The original journal is reversed on its own date. The same lines are posted again on the sale day. Posted dates are not edited. Closed months are left alone.",
    );
    if (!ok) return;
    setBusy("dates");
    try {
      const res = await POST_LONG<{ success?: boolean; error?: string; message?: string }>("/finance/cost-corrections/redate", {});
      if (actionFailed(res)) {
        notifyError(actionFailed(res) || "The cost-correction dates were not moved.");
        return;
      }
      setDateMsg(res?.message || "Dates moved.");
      notifySuccess(res?.message || "Dates moved.");
      await qc.invalidateQueries({ queryKey: ["cost-correction-redate"] });
      await qc.invalidateQueries({ queryKey: ["issues"] });
      onDone();
    } finally {
      setBusy("");
    }
  }

  async function applyDups() {
    const n = Number(dups?.eligible_sales || 0);
    const ok = window.confirm(
      `Remove duplicate cost of goods for ${n} sale${n === 1 ? "" : "s"}?\n\n` +
        "Only the extra cost is reversed, on each sale's own business day. Later cost corrections stay, because they match the register. Sale totals and stock quantities do not change. Closed months are left alone.",
    );
    if (!ok) return;
    setBusy("cogs");
    try {
      const res = await POST_LONG<{ success?: boolean; error?: string; message?: string }>("/finance/duplicate-cogs/repair", {});
      if (actionFailed(res)) {
        notifyError(actionFailed(res) || "The duplicate cost of goods was not repaired.");
        return;
      }
      setDupMsg(res?.message || "Duplicate cost repaired.");
      notifySuccess(res?.message || "Duplicate cost repaired.");
      await qc.invalidateQueries({ queryKey: ["duplicate-cogs-repair"] });
      await qc.invalidateQueries({ queryKey: ["issues"] });
      onDone();
    } finally {
      setBusy("");
    }
  }

  return (
    <Card className="mb-4 border-amber-300 bg-amber-50 p-4 text-amber-950" data-testid="bulk-books-repair">
      <div className="font-semibold">Books repairs</div>
      {saleN > 0 ? (
        <p className="mt-1 text-sm">
          <b className="tabular-nums">{Number(sales?.eligible_sales || 0)}</b> completed sale
          {Number(sales?.eligible_sales || 0) === 1 ? "" : "s"}
          {Number(sales?.revenue || 0) > 0 ? ` (${KES(Number(sales?.revenue || 0))})` : ""} are not in the books.
          {Number(sales?.voided_to_reverse || 0) > 0
            ? ` ${sales?.voided_to_reverse} voided sale${Number(sales?.voided_to_reverse) === 1 ? "" : "s"} still in the books will be reversed.`
            : ""}
          {Number(sales?.skipped_closed || 0) > 0 ? ` ${sales?.skipped_closed} in a closed month are left alone.` : ""}
        </p>
      ) : null}
      {dateN > 0 ? (
        <p className="mt-1 text-sm">
          <b className="tabular-nums">{dateN}</b> cost correction{dateN === 1 ? "" : "s"}
          {Number(dates?.amount || 0) > 0 ? ` (${KES(Number(dates?.amount || 0))})` : ""} {dateN === 1 ? "sits" : "sit"} on the wrong day.
          {Number(dates?.skipped_closed || 0) > 0 ? ` ${dates?.skipped_closed} in a closed month are left alone.` : ""}
        </p>
      ) : null}
      {dupN > 0 ? (
        <p className="mt-1 text-sm">
          <b className="tabular-nums">{dupN}</b> sale{dupN === 1 ? "" : "s"}
          {Number(dups?.amount || 0) > 0 ? ` (${KES(Number(dups?.amount || 0))})` : ""} {dupN === 1 ? "has" : "have"} cost of goods counted twice.
          Only the extra cost is reversed, on the sale day. Later cost corrections stay.
          {Number(dups?.skipped_closed || 0) > 0 ? ` ${dups?.skipped_closed} in a closed month are left alone.` : ""}
        </p>
      ) : null}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        {sales?.can_apply && saleN > 0 ? (
          <Button variant="primary" className="min-h-[44px]" disabled={!!busy} onClick={() => void applySales()}>
            {busy === "sales" ? "Posting sale journals…" : "Post missing sale journals"}
          </Button>
        ) : null}
        {dates?.can_apply && dateN > 0 ? (
          <Button variant="primary" className="min-h-[44px]" disabled={!!busy} onClick={() => void applyDates()}>
            {busy === "dates" ? "Moving cost corrections…" : "Move cost corrections to the sale day"}
          </Button>
        ) : null}
        {dups?.can_apply && dupN > 0 ? (
          <Button variant="primary" className="min-h-[44px]" disabled={!!busy} onClick={() => void applyDups()}>
            {busy === "cogs" ? "Repairing duplicate cost…" : "Repair duplicate cost of goods"}
          </Button>
        ) : null}
      </div>
      {saleN > 0 && !sales?.can_apply ? (
        <p className="mt-2 text-xs">An administrator can post the missing sale journals here.</p>
      ) : null}
      {saleMsg ? <p className="mt-2 text-sm font-medium" data-testid="sale-journal-backfill-result">{saleMsg}</p> : null}
      {dateMsg ? <p className="mt-2 text-sm font-medium" data-testid="cost-correction-redate-result">{dateMsg}</p> : null}
      {dupMsg ? <p className="mt-2 text-sm font-medium" data-testid="duplicate-cogs-repair-result">{dupMsg}</p> : null}
    </Card>
  );
}

function IssuesPage() {
  const { user } = useAuth();
  const role = String(user?.role || "").toLowerCase();
  const qc = useQueryClient();
  const [status, setStatus] = useState("open");
  const [reason, setReason] = useState("");
  const q = useQuery({
    queryKey: ["issues", status],
    queryFn: () => GET<GroupedPayload>(`/issues/grouped?status=${status}&scan=1`),
  });
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ["issues"] });
    void qc.invalidateQueries({ queryKey: ["bulk-cost-backfill"] });
    void qc.invalidateQueries({ queryKey: ["sale-journal-backfill"] });
    void qc.invalidateQueries({ queryKey: ["cost-correction-redate"] });
    void qc.invalidateQueries({ queryKey: ["duplicate-cogs-repair"] });
  };
  const dismiss = useMutation({
    mutationFn: (id: number) => POST(`/issues/${id}/dismiss`, { reason }),
    onSuccess: (res: { error?: string; success?: boolean }) => {
      if (res?.error) notifyError(res.error);
      else {
        notifySuccess("Dismissed. It stays dismissed until the evidence changes.");
        setReason("");
        refresh();
      }
    },
  });
  const snooze = useMutation({
    mutationFn: (id: number) => POST(`/issues/${id}/snooze`, { days: 3, reason }),
    onSuccess: (res: { error?: string }) => {
      if (res?.error) notifyError(res.error);
      else {
        notifySuccess("Snoozed for 3 days. It is not resolved.");
        setReason("");
        refresh();
      }
    },
  });
  const products = q.data?.products || [];
  const rows = q.data?.other || [];
  const totals = q.data?.totals;
  const counts = q.data?.summary;
  const canManage = ["manager", "admin", "superadmin"].includes(role);

  return (
    <AppShell title="Issues">
      <PageHeader
        eyebrow="Operations"
        title="Business issues"
        icon={<AlertTriangle className="h-4 w-4" />}
        description="One row per product. Open a row to see every receipt and batch it affects, then fix it once. These warnings do not stop a sale."
        actions={
          <Button variant="secondary" onClick={refresh} className="min-h-[44px]">
            Check again
          </Button>
        }
      />
      <div className="mb-4 grid grid-cols-2 gap-2 sm:grid-cols-4">
        {(["critical", "important", "attention", "info"] as const).map((level) => (
          <Card key={level} className="p-3">
            <div className="text-xs uppercase tracking-wide text-text2">{level}</div>
            <div className="text-2xl font-semibold tabular-nums">{counts?.[level] ?? "—"}</div>
          </Card>
        ))}
      </div>
      {status === "open" ? <BulkCostBackfill onDone={refresh} /> : null}
      {status === "open" ? <BulkBooksRepair onDone={refresh} /> : null}
      <div className="mb-4 flex flex-wrap gap-2">
        {["open", "snoozed", "dismissed", "resolved"].map((item) => (
          <Button
            key={item}
            variant={status === item ? "primary" : "secondary"}
            onClick={() => setStatus(item)}
            className="min-h-[40px] capitalize"
          >
            {item}
          </Button>
        ))}
      </div>
      {q.isLoading ? (
        <div className="py-12 text-center text-sm text-text2">Checking the shop records…</div>
      ) : products.length === 0 && rows.length === 0 ? (
        <Card>
          <EmptyState
            icon={<AlertTriangle className="h-8 w-8 text-muted-fg" />}
            title={`No ${status} issues you can see`}
            description="A cashier does not see buying prices, profit, or journal details."
          />
        </Card>
      ) : (
        <>
          {products.length ? (
            <section className="mb-6">
              <h2 className="mb-1 text-sm font-semibold uppercase tracking-wide text-text2">By product</h2>
              <p className="mb-3 text-xs text-text2">
                {totals?.products ?? products.length} product{products.length === 1 ? "" : "s"} · {totals?.receipts ?? 0}{" "}
                receipt{totals?.receipts === 1 ? "" : "s"} affected · {totals?.issues ?? 0} stored issues
              </p>
              <div className="space-y-3">
                {products.map((product) => (
                  <ProductCard
                    key={product.product_id}
                    product={product}
                    status={status}
                    canManage={canManage}
                    onDone={refresh}
                  />
                ))}
              </div>
            </section>
          ) : null}
          {rows.length ? (
            <section>
              {products.length ? (
                <h2 className="mb-3 text-sm font-semibold uppercase tracking-wide text-text2">
                  Other issues (not tied to one product)
                </h2>
              ) : null}
            <div className="space-y-3">
              {rows.map((issue) => {
                const productId = issue.destination?.product_id;
                const href = issue.destination?.web || "/inventory";
                return (
                  <Card key={issue.id} className="p-4">
                    <div className="mb-2 flex flex-wrap items-center gap-2">
                      <Badge tone={TONE[issue.severity] || "info"}>{issue.severity}</Badge>
                      <span className="text-xs text-text2">{issue.rule_code}</span>
                      <span className="text-xs text-text2">{(issue.first_detected || "").slice(0, 16)}</span>
                    </div>
                    <h3 className="font-semibold text-text">{issue.title}</h3>
                    <p className="mt-1 text-sm text-text2">{issue.explanation}</p>
                    <div className="mt-3 flex flex-wrap items-center gap-2">
                      <a href={href} className="text-sm font-semibold text-gold underline">
                        Open {productId ? "inventory" : "the related screen"}
                      </a>
                      {status === "open" && canManage && !issue.repair?.unsupported ? (
                        <RepairForm issue={issue} onDone={refresh} />
                      ) : null}
                    </div>
                    {status === "open" && canManage && issue.severity !== "critical" ? (
                      <div className="mt-3 flex flex-wrap items-center gap-2">
                        <Input
                          value={reason}
                          onChange={(event) => setReason(event.target.value)}
                          placeholder="Reason, if you dismiss or snooze"
                          className="h-10 min-w-[240px] flex-1"
                        />
                        <Button variant="secondary" className="min-h-[40px]" onClick={() => snooze.mutate(issue.id)}>
                          Snooze 3 days
                        </Button>
                        <Button variant="secondary" className="min-h-[40px]" onClick={() => dismiss.mutate(issue.id)}>
                          Dismiss
                        </Button>
                      </div>
                    ) : null}
                  </Card>
                );
              })}
            </div>
            </section>
          ) : null}
        </>
      )}
    </AppShell>
  );
}
