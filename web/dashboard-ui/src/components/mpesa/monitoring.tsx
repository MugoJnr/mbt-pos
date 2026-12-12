import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Badge, Button, Card, Input } from "@/components/ui-kit";
import { GET, POST } from "@/lib/api";
import { paymentTone, type MpesaPayment } from "@/lib/mpesa";

type Tab = "payments" | "incoming" | "callbacks";

function ask(label: string): string | null {
  const value = window.prompt(label);
  if (value === null) return null;
  if (value.trim().length < 3) {
    toast.error("Enter a short reason (at least 3 characters).");
    return null;
  }
  return value.trim();
}

export function MpesaMonitoring({ canReview }: { canReview: boolean }) {
  const [tab, setTab] = useState<Tab>("payments");
  const [stateFilter, setStateFilter] = useState("");
  const [matchSale, setMatchSale] = useState<Record<string, string>>({});
  const qc = useQueryClient();
  const refresh = () => {
    for (const key of ["mpesa-payments", "mpesa-reconciliation", "mpesa-callbacks", "mpesa-summary", "mpesa-status"]) {
      void qc.invalidateQueries({ queryKey: [key] });
    }
  };

  const payments = useQuery({
    queryKey: ["mpesa-payments", stateFilter],
    queryFn: () => GET<{ payments?: MpesaPayment[] }>("/mpesa/payments", stateFilter === "late" ? { late: "1" } : stateFilter ? { state: stateFilter } : undefined),
  });
  const recon = useQuery({
    queryKey: ["mpesa-reconciliation"],
    queryFn: () => GET<{ unknown?: MpesaPayment[]; late_paid?: MpesaPayment[]; manual_unreconciled?: MpesaPayment[]; incoming_unmatched?: Array<Record<string, any>>; error?: string }>("/mpesa/reconciliation"),
    enabled: canReview,
  });
  const callbacks = useQuery({
    queryKey: ["mpesa-callbacks"],
    queryFn: () => GET<{ callbacks?: Array<Record<string, any>>; errors?: Array<Record<string, any>>; profile_errors?: Array<Record<string, any>>; error?: string }>("/mpesa/callbacks", { limit: "100" }),
    enabled: canReview && tab === "callbacks",
  });

  async function run(path: string, body: Record<string, unknown>, ok: string) {
    const r = await POST<Record<string, any>>(path, body);
    if (!r || r.error) toast.error(r?.error || "Not done.");
    else toast.success(ok);
    refresh();
  }

  const late = recon.data?.late_paid || [];
  const unknown = recon.data?.unknown || [];
  const rows = payments.data?.payments || [];

  const paymentRow = (row: MpesaPayment) => (
    <div key={row.id} className="border-t border-border py-2 text-sm flex flex-wrap items-center justify-between gap-2">
      <div>
        <div className="flex flex-wrap items-center gap-2 font-semibold">
          <Badge tone={paymentTone(row.state)}>{row.state}</Badge>
          {row.kind === "test" ? <Badge tone="muted">KES 1 test</Badge> : null}
          {row.late_paid_alert ? <Badge tone="warn">Late paid</Badge> : null}
          <span>{row.receipt_code || "No code yet"} · KES {row.amount_shillings ?? ""}</span>
        </div>
        <div className="text-text2">{row.customer_message}{row.phone_masked ? " · " + row.phone_masked : ""}{row.created_at ? " · " + row.created_at.replace("T", " ").slice(0, 19) : ""}</div>
      </div>
      {canReview ? (
        <div className="flex flex-wrap gap-1">
          {row.pending || row.state === "unknown" ? (
            <Button type="button" variant="secondary" onClick={() => void run("/mpesa/payments/" + row.id + "/poll", { force: true }, "Checked with Safaricom.")}>Reconcile</Button>
          ) : null}
          {row.state === "unknown" && !row.released ? (
            <Button type="button" variant="secondary" onClick={() => { const reason = ask("Why release this unknown payment? (the customer was not charged / checked SMS)"); if (reason) void run("/mpesa/payments/" + row.id + "/release", { reason }, "Released. A new prompt may be sent."); }}>Release</Button>
          ) : null}
          {row.late_paid_alert ? (
            <>
              <Button type="button" variant="success" onClick={() => { const reason = ask("Reason to accept this late payment"); if (reason) void run("/mpesa/payments/" + row.id + "/resolve", { action: "accept", reason }, "Accepted. It can settle one new sale."); }}>Accept</Button>
              <Button type="button" variant="ghost" onClick={() => { const reason = ask("Reason to dismiss (e.g. refunded the customer)"); if (reason) void run("/mpesa/payments/" + row.id + "/resolve", { action: "dismiss", reason }, "Dismissed."); }}>Dismiss</Button>
            </>
          ) : null}
        </div>
      ) : null}
    </div>
  );

  return (
    <Card className="mb-4">
      <div className="p-4 space-y-3" data-testid="mpesa-monitoring">
        <div className="flex flex-wrap gap-2">
          {([["payments", "Payments & late-paid alerts"], ["incoming", "Incoming C2B & manual codes"], ["callbacks", "Callbacks & error log"]] as const).map(([k, label]) => (
            (k === "payments" || canReview) ? (
              <Button key={k} type="button" variant={tab === k ? "primary" : "secondary"} onClick={() => setTab(k)}>
                {label}{k === "payments" && late.length + unknown.length ? " (" + (late.length + unknown.length) + ")" : ""}
              </Button>
            ) : null
          ))}
        </div>

        {tab === "payments" ? (
          <div>
            {late.length || unknown.length ? (
              <div className="rounded-lg border border-warn/40 p-2 mb-2">
                <div className="font-semibold text-warn">Needs a manager</div>
                {[...late, ...unknown].map(paymentRow)}
              </div>
            ) : null}
            <div className="flex items-center gap-2 mb-1">
              <span className="text-sm text-text2">Show</span>
              <select aria-label="Payment state filter" className="h-8 rounded-md border border-border bg-input px-2 text-sm" value={stateFilter} onChange={(e) => setStateFilter(e.target.value)}>
                <option value="">All</option>
                <option value="waiting">Pending</option>
                <option value="verified">Confirmed</option>
                <option value="failed">Failed</option>
                <option value="cancelled">Cancelled</option>
                <option value="timeout">Timed out</option>
                <option value="unknown">Unknown</option>
                <option value="late">Late paid</option>
              </select>
            </div>
            {rows.map(paymentRow)}
            {rows.length === 0 ? <p className="text-sm text-text2">No phone prompts here yet.</p> : null}
          </div>
        ) : null}

        {tab === "incoming" && canReview ? (
          <div className="space-y-3">
            <div>
              <div className="font-semibold">Incoming C2B payments not matched to a sale</div>
              {(recon.data?.incoming_unmatched || []).map((row) => (
                <div key={row.id} className="border-t border-border py-2 text-sm flex flex-wrap items-center justify-between gap-2">
                  <div>{row.provider_ref} · KES {row.amount_shillings} · {row.phone_masked || ""} · {row.account_reference || ""} <Badge tone="warn">{row.state}</Badge></div>
                  <div className="flex gap-1">
                    <Input placeholder="Sale id" value={matchSale[row.id] || ""} onChange={(e) => setMatchSale({ ...matchSale, [row.id]: e.target.value })} className="max-w-[110px]" />
                    <Button type="button" variant="secondary" onClick={() => { const reason = ask("Why does this payment belong to that sale?"); if (reason) void run("/mpesa/incoming/" + row.id + "/match", { sale_id: Number(matchSale[row.id]), reason }, "Matched to the sale."); }}>Match to sale</Button>
                  </div>
                </div>
              ))}
              {!(recon.data?.incoming_unmatched || []).length ? <p className="text-sm text-text2">Nothing waiting.</p> : null}
            </div>
            <div>
              <div className="font-semibold">Typed-in M-Pesa codes to check against the statement</div>
              {(recon.data?.manual_unreconciled || []).map((row) => (
                <div key={row.id} className="border-t border-border py-2 text-sm flex flex-wrap items-center justify-between gap-2">
                  <div>{row.receipt_code} · {row.sale_receipt || row.sale_reference || ""}</div>
                  <div className="flex gap-1">
                    <Button type="button" variant="success" onClick={() => { const note = ask("Note (e.g. seen on statement 12 Dec)"); if (note) void run("/mpesa/payments/" + row.id + "/reconcile", { found_on_statement: true, note }, "Marked found."); }}>Found</Button>
                    <Button type="button" variant="danger" onClick={() => { const note = ask("Note (what was checked)"); if (note) void run("/mpesa/payments/" + row.id + "/reconcile", { found_on_statement: false, note }, "Marked NOT on statement."); }}>Not found</Button>
                  </div>
                </div>
              ))}
              {!(recon.data?.manual_unreconciled || []).length ? <p className="text-sm text-text2">All typed codes are checked.</p> : null}
            </div>
          </div>
        ) : null}

        {tab === "callbacks" && canReview ? (
          <div className="space-y-2 text-sm">
            {(callbacks.data?.profile_errors || []).map((row) => (
              <div key={row.id} className="text-err">{row.name}: {row.last_error} ({row.last_error_kind || ""} {row.last_error_code || ""})</div>
            ))}
            <div className="font-semibold">Callbacks from Safaricom</div>
            {(callbacks.data?.callbacks || []).map((row) => (
              <div key={row.id} className="border-t border-border py-1 flex flex-wrap gap-2">
                <Badge tone={row.matched ? "ok" : "muted"}>{row.kind || "stk"}</Badge>
                <span>{row.result || ""}</span>
                <span className="text-text2">{row.reference || ""} · {row.detail || ""} · {String(row.created_at || "").replace("T", " ").slice(0, 19)}</span>
              </div>
            ))}
            {!(callbacks.data?.callbacks || []).length ? <p className="text-text2">No callbacks received yet.</p> : null}
            <div className="font-semibold">Errors</div>
            {(callbacks.data?.errors || []).map((row, i) => (
              <div key={i} className="border-t border-border py-1 text-text2">{row.action}: {row.detail} · {String(row.created_at || "").replace("T", " ").slice(0, 19)}</div>
            ))}
            {!(callbacks.data?.errors || []).length ? <p className="text-text2">No errors.</p> : null}
          </div>
        ) : null}
      </div>
    </Card>
  );
}
