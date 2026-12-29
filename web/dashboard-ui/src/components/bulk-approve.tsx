import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Input } from "@/components/ui-kit";
import { POST, getUser } from "@/lib/api";
import { notifyError, notifySuccess, refreshShopQueries } from "@/lib/action-feedback";

/** Approve all pending (N) and Approve filtered (M), 3.1.113.
 * Every request still goes through its own single-approval checks on the
 * server. The confirmation lists what is included by type and warns on
 * high-risk work before anything runs.
 */
export type BulkFilters = Record<string, string>;
type Preview = {
  total: number;
  by_type: { type: string; label: string; count: number }[];
  high_risk: string[];
  items: { source: string; id: number; type: string; type_label: string; reference: string }[];
  error?: string;
};
type BulkResult = {
  success?: boolean;
  error?: string;
  approved_count?: number;
  failed_count?: number;
  total?: number;
  failed?: { id: number; kind: string; label: string; type_label?: string; error: string }[];
};

const PIN_TYPES = new Set(["void", "stock_adjust", "stock_adjustment", "supplier_void", "refund"]);

export const BULK_REFRESH_KEYS = [["requests-centre"], ["requests-centre-item"], ["pending-requests"], ["approvals"], ["backdate"], ["products"], ["sale-detail"]];

export function BulkApproveBar({ baseFilters, filters, filterLabel }: { baseFilters?: BulkFilters; filters: BulkFilters; filterLabel?: string }) {
  const qc = useQueryClient();
  const role = String(getUser()?.role || "").toLowerCase();
  const canReview = ["manager", "admin", "superadmin"].includes(role);
  const base = baseFilters || {};
  const narrowed = Object.entries(filters).some(([key, value]) => String(value || "").trim() && !(key in base && base[key] === value));
  const allQ = useQuery({
    queryKey: ["requests-centre", "bulk-preview", "all", base],
    queryFn: () => POST<Preview>("/requests-centre/bulk-preview", { filters: base }),
    enabled: canReview,
    refetchInterval: 20_000,
  });
  const filteredQ = useQuery({
    queryKey: ["requests-centre", "bulk-preview", "filtered", { ...base, ...filters }],
    queryFn: () => POST<Preview>("/requests-centre/bulk-preview", { filters: { ...base, ...filters } }),
    enabled: canReview && narrowed,
    refetchInterval: 20_000,
  });
  const [confirming, setConfirming] = useState<{ scope: "all" | "filtered"; preview: Preview } | null>(null);
  const [pin, setPin] = useState("");
  const [pinUser, setPinUser] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<BulkResult | null>(null);

  if (!canReview) return null;
  const total = Number(allQ.data?.total || 0);
  const filtered = Number(filteredQ.data?.total || 0);
  const showFiltered = narrowed && filtered > 0 && filtered < total;
  const needsPin = role !== "superadmin" && Boolean(confirming?.preview.items.some((item) => PIN_TYPES.has(item.type) || item.source === "stock"));

  async function run() {
    if (!confirming || busy) return;
    setBusy(true);
    try {
      const body: Record<string, unknown> = {
        items: confirming.preview.items.map((item) => ({ source: item.source, id: item.id })),
      };
      if (pin.trim()) {
        body.pin = pin.trim();
        // 3.1.116: whose Super Admin PIN this is.
        body.pin_username = pinUser.trim();
      }
      const res = (await POST<BulkResult>("/requests-centre/bulk-approve", body)) ?? { error: "Nothing was approved." };
      setResult(res);
      setConfirming(null);
      setPin("");
      if (res.error) notifyError(res.error);
      else if (res.failed_count) notifyError(`Approved ${res.approved_count || 0} of ${res.total || 0}. Some requests were not saved.`);
      else notifySuccess(`Approved ${res.approved_count || 0} of ${res.total || 0}.`);
    } catch (err) {
      const reason = err instanceof Error ? err.message : "Nothing was approved.";
      setResult({ error: reason });
      notifyError(reason);
    } finally {
      setBusy(false);
      // Refresh lists and the pending badge right away, even after a partial failure.
      await Promise.all(BULK_REFRESH_KEYS.map((queryKey) => qc.invalidateQueries({ queryKey, refetchType: "all" })));
      await refreshShopQueries(qc);
    }
  }

  return (
    <div className="mb-4 space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="primary" disabled={!total || busy} onClick={() => allQ.data && setConfirming({ scope: "all", preview: allQ.data })}>
          Approve all pending ({total})
        </Button>
        {showFiltered ? (
          <Button size="sm" variant="secondary" disabled={busy} onClick={() => filteredQ.data && setConfirming({ scope: "filtered", preview: filteredQ.data })}>
            Approve filtered ({filtered}){filterLabel ? ` · ${filterLabel}` : ""}
          </Button>
        ) : null}
      </div>
      {result ? (
        <div className={`rounded-lg border px-3 py-2 text-sm ${result.error || result.failed_count ? "border-err/40 bg-err/10" : "border-ok/40 bg-ok/10"}`} role="status">
          {result.error ? result.error : `Approved ${result.approved_count || 0} of ${result.total || 0}.`}
          {(result.failed || []).length ? (
            <ul className="mt-1 list-disc pl-5">
              {(result.failed || []).map((item) => (
                <li key={`${item.kind}-${item.id}-${item.label}`}>{item.label}{item.type_label ? ` (${item.type_label})` : ""}: {item.error}</li>
              ))}
            </ul>
          ) : null}
          <button type="button" className="mt-1 block text-xs font-semibold text-gold" onClick={() => setResult(null)}>Dismiss</button>
        </div>
      ) : null}
      {confirming ? (
        <div className="fixed inset-0 z-[90] flex items-center justify-center bg-black/50 p-4" role="dialog" aria-modal="true" aria-label="Confirm bulk approve">
          <div className="w-full max-w-lg space-y-3 rounded-2xl border border-border bg-card p-5 shadow-xl">
            <div className="text-lg font-extrabold text-text">
              {confirming.scope === "all" ? `Approve all pending (${confirming.preview.total})` : `Approve filtered (${confirming.preview.total})`}
            </div>
            <p className="text-sm text-text2">
              {confirming.preview.by_type.map((row) => `${row.count} ${row.label}`).join(", ") || "Nothing to approve."}
            </p>
            {confirming.preview.high_risk.length ? (
              <div className="rounded-lg border border-err/50 bg-err/10 px-3 py-2 text-sm font-semibold text-err">
                High risk: this batch includes {confirming.preview.high_risk.join(", ")}. Each one posts or reverses money, stock, or sales once approved.
              </div>
            ) : null}
            {needsPin ? (
              <>
                <Input autoComplete="off" value={pinUser} onChange={(e) => setPinUser(e.target.value)} placeholder="Super Admin username" aria-label="Super Admin username for bulk approve" />
                <Input type="password" autoComplete="off" value={pin} onChange={(e) => setPin(e.target.value)} placeholder="Super-Admin PIN (needed for voids and stock changes)" aria-label="Super-Admin PIN for bulk approve" />
              </>
            ) : null}
            <p className="text-xs text-text2">Each request is approved on its own with the same checks as the single Approve button. One failure does not undo the others. Voids over collected credit payments must be approved one at a time.</p>
            <div className="flex justify-end gap-2">
              <Button variant="ghost" disabled={busy} onClick={() => { setConfirming(null); setPin(""); }}>Cancel</Button>
              <Button variant="primary" busy={busy} disabled={busy || !confirming.preview.total} onClick={() => void run()}>{busy ? "Approving…" : "Confirm approve"}</Button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}
