import { createFileRoute } from "@tanstack/react-router";
import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, X, Plus, Filter } from "lucide-react";
import { AppShell } from "@/components/app-shell";
import { BulkApproveBar } from "@/components/bulk-approve";
import { Badge, Button, Card, EmptyState, Input, PageHeader, Select } from "@/components/ui-kit";
import { POST } from "@/lib/api";
import { confirmShopAction, notifyError } from "@/lib/action-feedback";
import { useAuth } from "@/lib/auth";
import { RequestReceiptDialog } from "@/components/request-receipt-dialog";
import { KES } from "@/lib/format";
import { loadQueue, requestQueueQuery } from "@/lib/queue-sync";

export const Route = createFileRoute("/approvals")({
  component: ApprovalsPage,
});

const TYPES = [
  "refund",
  "large_discount",
  "price_override",
  "expense",
  "credit",
] as const;

// 3.1.116: an approved refund pays cash out, so it asks for the PIN too.
const EXECUTABLE = new Set(["void", "stock_adjust", "refund"]);

type Approval = {
  id: number;
  type: string;
  title: string;
  details?: string;
  amount?: number;
  status: string;
  requested_by?: string;
  reviewed_by?: string;
  review_note?: string;
  created_at?: string;
  meta_json?: string;
};

function linkedMeta(row: Approval): { saleId: number | null; consumptionId: number | null } {
  try {
    const meta = JSON.parse(row.meta_json || "{}");
    const saleId = Number(meta.sale_id || 0);
    const consumptionId = Number(meta.consumption_id || 0);
    return {
      saleId: saleId > 0 ? saleId : null,
      consumptionId: consumptionId > 0 ? consumptionId : null,
    };
  } catch {
    return { saleId: null, consumptionId: null };
  }
}

function ApprovalsPage() {
  const qc = useQueryClient();
  const [status, setStatus] = useState("pending");
  const [showNew, setShowNew] = useState(false);
  const [form, setForm] = useState({
    type: "refund",
    title: "",
    details: "",
    amount: "",
  });
  const [pin, setPin] = useState("");
  // 3.1.116: the server checks a Super Admin's own PIN, so it needs whose PIN it is.
  const [pinUser, setPinUser] = useState("");
  // 3.1.116: Reject sends this note so the person who asked sees why.
  const [rejectNote, setRejectNote] = useState("");
  const [actionError, setActionError] = useState("");
  const [receiptFor, setReceiptFor] = useState<Approval | null>(null);
  const [voidReceipt, setVoidReceipt] = useState("");
  const [voidReason, setVoidReason] = useState("");
  const [voidNote, setVoidNote] = useState("");
  const [sendingVoid, setSendingVoid] = useState(false);
  const [creditConfirm, setCreditConfirm] = useState<{ id: number; type: string } | null>(null);
  const { user } = useAuth();
  const role = String(user?.role || "").toLowerCase();
  const sessionSuper = role === "superadmin";
  const canReview = ["manager", "admin", "superadmin"].includes(role);
  const canRequest = ["cashier", "manager", "admin", "superadmin"].includes(role);

  const q = useQuery({
    queryKey: ["approvals", status],
    queryFn: () => loadQueue<{ approvals: Approval[]; error?: string }>(
      "/approvals",
      status === "all" ? undefined : { status },
    ),
    ...requestQueueQuery,
  });

  const approveM = useMutation({
    mutationFn: async (item: { id: number; type: string; confirm?: boolean }) => {
      if (EXECUTABLE.has(item.type) && !sessionSuper && (!pin.trim() || !pinUser.trim())) {
        return {
          error: "Enter the Super Admin username and PIN. The server checks them before anything changes.",
        };
      }
      return await POST<{ success?: boolean; error?: string; message?: string; credit_payments_exist?: boolean } | null>(
        `/approvals/${item.id}/approve`,
        {
          ...(EXECUTABLE.has(item.type) ? { pin, pin_username: pinUser.trim() } : {}),
          ...(item.confirm ? { confirm_credit_payments: true } : {}),
        },
      );
    },
    onSuccess: (data, item) => {
      if (data?.credit_payments_exist) {
        setCreditConfirm({ id: item.id, type: item.type });
        setActionError(data.message || data.error || "This sale already has money collected.");
        return;
      }
      setCreditConfirm(null);
      if (!data || data.error || data.success === false) {
        const reason = data?.error || "The approval was not completed.";
        setActionError(reason);
        notifyError(reason);
        return;
      }
      setActionError("");
      void confirmShopAction(qc, data, "Approved. The change was saved.");
    },
  });
  const rejectM = useMutation({
    mutationFn: (id: number) => POST<{ success?: boolean; error?: string }>(`/approvals/${id}/reject`, rejectNote.trim() ? { note: rejectNote.trim() } : {}),
    onSuccess: (data) => {
      if (!data || data.error || data.success === false) {
        const reason = data?.error || "The request was not rejected.";
        setActionError(reason);
        notifyError(reason);
        return;
      }
      setRejectNote("");
      setActionError("");
      void confirmShopAction(qc, data, "Rejected. The sale and stock were left unchanged.");
    },
  });
  const escalateM = useMutation({
    mutationFn: (id: number) => POST<{ success?: boolean; error?: string }>(`/approvals/${id}/escalate`, {}),
    onSuccess: (data) => {
      if (!data || data.error || data.success === false) {
        const reason = data?.error || "The request was not escalated.";
        setActionError(reason);
        notifyError(reason);
        return;
      }
      setActionError("");
      void confirmShopAction(qc, data, "Escalated.");
    },
  });
  const createM = useMutation({
    mutationFn: () =>
      POST("/approvals", {
        type: form.type,
        title: form.title || form.type.replace(/_/g, " "),
        details: form.details,
        amount: Number(form.amount) || 0,
      }),
    onSuccess: (data) => {
      if (!data || (data as { error?: string }).error || (data as { success?: boolean }).success === false) {
        const reason = (data as { error?: string } | null)?.error || "The request was not created.";
        setActionError(reason);
        notifyError(reason);
        return;
      }
      setShowNew(false);
      setForm({ type: "refund", title: "", details: "", amount: "" });
      void confirmShopAction(qc, data, "Request sent.");
    },
  });

  const rows = useMemo(() => {
    const list = q.data?.approvals || [];
    return Array.isArray(list) ? list : [];
  }, [q.data]);

  const tone = (s: string) =>
    s === "approved" ? "ok" : s === "rejected" ? "err" : s === "pending" ? "warn" : "muted";

  return (
    <AppShell title="Remote Approvals">
      <PageHeader
        eyebrow="Overview"
        title="Approvals Queue"
        description="A signed-in Super Admin approves a void or stock change without entering the PIN again. A manager still enters the Super-Admin PIN, and the action runs once. An approved expense is recorded and paid from cash. An approved refund is recorded as cash leaving the shop. A discount, price change, or credit request records the decision until it names a receipt. Rejected and expired requests do not change the sale or the stock."
        actions={
        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex items-center gap-1.5">
            <Filter className="h-3.5 w-3.5 text-text2" />
            <Select value={status} onChange={(e) => setStatus(e.target.value)}>
              <option value="pending">Pending</option>
              <option value="escalated">Escalated</option>
              <option value="approved">Approved</option>
              <option value="rejected">Rejected</option>
              <option value="expired">Expired</option>
              <option value="all">All</option>
            </Select>
          </div>
          {canRequest ? (
            <Button variant="primary" onClick={() => setShowNew((v) => !v)}>
              <Plus className="h-4 w-4" /> New Request
            </Button>
          ) : null}
        </div>
        }
      />

      <BulkApproveBar
        baseFilters={{ source: "approval" }}
        filters={status === "escalated" ? { status: "escalated" } : {}}
        filterLabel={status === "escalated" ? "Escalated" : ""}
      />
      <div className="mb-4 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm text-text">
        Approving a void or stock change runs that action once. A missing or incorrect
        Super-Admin PIN does not change the sale or the stock. The server checks the PIN.
      </div>
      {canRequest ? (
        <Card className="mb-4 p-4">
          <div className="text-sm font-semibold text-text">{sessionSuper ? "Void a receipt" : "Request a void"}</div>
          <p className="mt-1 text-xs text-text2">
            {sessionSuper
              ? "This voids the receipt now. It does not wait in this queue."
              : "Enter the receipt number. The sale stays completed until a manager approves it."}
          </p>
          <div className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-[1fr_1fr_auto]">
            <Input
              value={voidReceipt}
              placeholder="Receipt number"
              onChange={(e) => setVoidReceipt(e.target.value)}
            />
            <Input
              value={voidReason}
              placeholder="Reason"
              onChange={(e) => setVoidReason(e.target.value)}
            />
            <Button
              variant="primary"
              disabled={sendingVoid}
              onClick={async () => {
                if (!voidReceipt.trim() || !voidReason.trim()) {
                  setVoidNote("Enter the receipt number and a reason.");
                  return;
                }
                setSendingVoid(true);
                try {
                  const data = await POST<{ success?: boolean; error?: string; duplicate?: boolean; executed?: boolean; sale_status?: string }>(
                    "/sales/void-request",
                    { receipt_number: voidReceipt.trim(), reason: voidReason.trim() },
                  );
                  if (!data || data.error) {
                    setVoidNote(data?.error || "The void request was not sent.");
                    return;
                  }
                  setVoidNote(
                    data.executed || data.sale_status === "voided"
                      ? "Voided. The receipt is no longer completed, and no approval request was created."
                      : data.duplicate
                        ? "That sale is already waiting for approval. It is still completed."
                        : "Request sent. The sale is still completed.",
                  );
                  setVoidReceipt("");
                  setVoidReason("");
                  qc.invalidateQueries({ queryKey: ["approvals"] });
                } finally {
                  setSendingVoid(false);
                }
              }}
            >
              {sendingVoid ? "Sending…" : sessionSuper ? "Void now" : "Send request"}
            </Button>
          </div>
          {voidNote ? <div className="mt-2 text-sm text-text">{voidNote}</div> : null}
        </Card>
      ) : null}
      {canReview && !sessionSuper ? (
      <div className="mb-4 max-w-xs">
        <div className="text-[10px] tracking-[0.16em] font-semibold text-text2 uppercase mb-1">
          Super-Admin PIN
        </div>
        <Input
          aria-label="Super Admin username"
          autoComplete="off"
          value={pinUser}
          placeholder="Super Admin username"
          onChange={(e) => setPinUser(e.target.value)}
          className="mb-2"
        />
        <Input
          type="password"
          autoComplete="off"
          value={pin}
          placeholder="Required for void, refund and stock"
          onChange={(e) => setPin(e.target.value)}
        />
      </div>
      ) : null}
      {canReview ? (
        <div className="mb-4 max-w-md">
          <Input
            aria-label="Reason sent with Reject"
            value={rejectNote}
            placeholder="Reason sent with Reject (optional)"
            onChange={(e) => setRejectNote(e.target.value)}
          />
        </div>
      ) : null}
      {actionError ? (
        <div className="mb-4 rounded-xl border border-red-500/40 bg-red-500/10 px-4 py-3 text-sm text-text">
          {actionError}
          {creditConfirm && sessionSuper ? (
            <div className="mt-3">
              <Button
                variant="primary"
                disabled={approveM.isPending}
                onClick={() => approveM.mutate({ ...creditConfirm, confirm: true })}
              >
                Void anyway. The collected money stays collected.
              </Button>
            </div>
          ) : null}
          {creditConfirm && !sessionSuper ? (
            <p className="mt-2">A Super Admin has to confirm this void. The sale is still completed.</p>
          ) : null}
        </div>
      ) : null}
      {q.isError ? (
        <div className="mb-4 rounded-xl border border-red-500/40 bg-red-500/10 px-4 py-3 text-sm text-text">
          Could not refresh approvals. Do not treat the list on screen as current.
        </div>
      ) : null}
      {showNew ? (
        <Card className="p-4 mb-4 space-y-3">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <div className="text-[10px] tracking-[0.16em] font-semibold text-text2 uppercase mb-1">
                Type
              </div>
              <Select
                value={form.type}
                onChange={(e) => setForm((f) => ({ ...f, type: e.target.value }))}
                className="w-full"
              >
                {TYPES.map((t) => (
                  <option key={t} value={t}>
                    {t.replace(/_/g, " ")}
                  </option>
                ))}
              </Select>
            </div>
            <div>
              <div className="text-[10px] tracking-[0.16em] font-semibold text-text2 uppercase mb-1">
                Amount
              </div>
              <Input
                type="number"
                placeholder="0"
                value={form.amount}
                onChange={(e) => setForm((f) => ({ ...f, amount: e.target.value }))}
              />
            </div>
            <div className="sm:col-span-2">
              <div className="text-[10px] tracking-[0.16em] font-semibold text-text2 uppercase mb-1">
                Title
              </div>
              <Input
                placeholder="Short description"
                value={form.title}
                onChange={(e) => setForm((f) => ({ ...f, title: e.target.value }))}
              />
            </div>
            <div className="sm:col-span-2">
              <div className="text-[10px] tracking-[0.16em] font-semibold text-text2 uppercase mb-1">
                Details
              </div>
              <Input
                placeholder="Reason / context"
                value={form.details}
                onChange={(e) => setForm((f) => ({ ...f, details: e.target.value }))}
              />
            </div>
          </div>
          <div className="flex gap-2">
            <Button
              variant="primary"
              disabled={createM.isPending}
              onClick={() => createM.mutate()}
            >
              Submit
            </Button>
            <Button variant="ghost" onClick={() => setShowNew(false)}>
              Cancel
            </Button>
          </div>
        </Card>
      ) : null}

      {q.isLoading ? (
        <div className="py-12 text-center text-sm text-text2">Loading approvals…</div>
      ) : q.isError ? (
        <Card>
          <EmptyState
            title="Approvals unavailable"
            description="The latest request failed. This screen is not showing a current queue."
          />
        </Card>
      ) : rows.length === 0 ? (
        <Card>
          <EmptyState
            title="No approvals"
            description={
              status === "pending"
                ? "No pending requests. Create one or wait for remote cashier actions."
                : "Nothing in this filter."
            }
          />
        </Card>
      ) : (
        <>
          {/* Desktop table */}
          <Card className="hidden md:block overflow-hidden">
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-left border-b border-border bg-panel/40">
                    {["Type", "Title", "Amount", "By", "Status", "Actions"].map((h) => (
                      <th
                        key={h}
                        className="px-4 py-2.5 text-[10px] tracking-[0.16em] font-semibold text-text2 uppercase"
                      >
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {rows.map((a) => (
                    <tr key={a.id} className="border-b border-border/60 hover:bg-hover/40">
                      <td className="px-4 py-3 text-text2 capitalize">
                        {a.type.replace(/_/g, " ")}
                      </td>
                      <td className="px-4 py-3">
                        <button type="button" className="text-left" onClick={() => setReceiptFor(a)}>
                          <div className="font-medium text-text">{a.title}</div>
                          {a.details ? (
                            <div className="mbt-wrap text-xs text-text2 max-w-xs">{a.details}</div>
                          ) : null}
                          <div className="text-xs font-semibold text-gold">View receipt</div>
                        </button>
                      </td>
                      <td className="px-4 py-3 tabular-nums text-gold font-semibold">
                        {KES(Number(a.amount || 0))}
                      </td>
                      <td className="px-4 py-3 text-text2">{a.requested_by || "—"}</td>
                      <td className="px-4 py-3">
                        <Badge tone={tone(a.status) as any}>{a.status}</Badge>{(a as any).expired ? <span className="ml-1 text-xs text-err" title="Older than 24 hours. Approving it will be refused; ask for a new request.">expired</span> : null}
                      </td>
                      <td className="px-4 py-3">
                        {a.status === "pending" || a.status === "escalated" ? (
                          canReview ? (
                          <div className="flex flex-wrap gap-2">
                            <Button
                              size="sm"
                              variant="success"
                              disabled={approveM.isPending}
                              onClick={() => approveM.mutate({ id: a.id, type: a.type })}
                            >
                              <Check className="h-3.5 w-3.5" /> Approve
                            </Button>
                            <Button
                              size="sm"
                              variant="danger"
                              disabled={rejectM.isPending}
                              onClick={() => rejectM.mutate(a.id)}
                            >
                              <X className="h-3.5 w-3.5" /> Reject
                            </Button>
                            {a.status === "pending" ? (
                              <Button
                                size="sm"
                                variant="secondary"
                                disabled={escalateM.isPending}
                                onClick={() => escalateM.mutate(a.id)}
                              >
                                Escalate
                              </Button>
                            ) : null}
                          </div>
                          ) : (
                            <span className="text-xs text-text2">Waiting for a manager</span>
                          )
                        ) : (
                          <span className="text-xs text-text2">
                            {a.reviewed_by || "—"}
                          </span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>

          {/* Mobile cards */}
          <div className="md:hidden space-y-3">
            {rows.map((a) => (
              <Card key={a.id} className="p-4">
                <button type="button" className="w-full text-left" onClick={() => setReceiptFor(a)}>
                <div className="flex items-start justify-between gap-2 mb-2">
                  <div>
                    <div className="text-[10px] tracking-[0.16em] uppercase text-text2 font-semibold">
                      {a.type.replace(/_/g, " ")}
                    </div>
                    <div className="font-semibold text-text">{a.title}</div>
                    <div className="text-xs font-semibold text-gold">View receipt</div>
                  </div>
                  <Badge tone={tone(a.status) as any}>{a.status}</Badge>{(a as any).expired ? <span className="ml-1 text-xs text-err" title="Older than 24 hours. Approving it will be refused; ask for a new request.">expired</span> : null}
                </div>
                {a.details ? <p className="text-sm text-text2 mb-2">{a.details}</p> : null}
                <div className="flex items-center justify-between text-sm mb-3">
                  <span className="text-gold font-bold tabular-nums">
                    {KES(Number(a.amount || 0))}
                  </span>
                  <span className="text-text2 text-xs">{a.requested_by || "—"}</span>
                </div>
                </button>
                {(a.status === "pending" || a.status === "escalated") && canReview ? (
                  <div className="flex gap-2">
                    <Button
                      className="flex-1 min-h-[44px]"
                      variant="success"
                      busy={approveM.isPending}
                      disabled={approveM.isPending}
                      onClick={() => approveM.mutate({ id: a.id, type: a.type })}
                    >
                      <Check className="h-4 w-4" /> Approve
                    </Button>
                    <Button
                      className="flex-1 min-h-[44px]"
                      variant="danger"
                      busy={rejectM.isPending}
                      disabled={rejectM.isPending}
                      onClick={() => rejectM.mutate(a.id)}
                    >
                      <X className="h-4 w-4" /> Reject
                    </Button>
                  </div>
                ) : null}
              </Card>
            ))}
          </div>
        </>
      )}
      {receiptFor ? (
        <RequestReceiptDialog
          title={receiptFor.title || "Request"}
          status={receiptFor.status}
          reason={receiptFor.details}
          requester={receiptFor.requested_by}
          submittedAt={receiptFor.created_at}
          receipt={linkedMeta(receiptFor).saleId ? { id: linkedMeta(receiptFor).saleId || undefined, receipt_number: receiptFor.title, total: receiptFor.amount } : null}
          consumptionId={linkedMeta(receiptFor).consumptionId}
          onClose={() => setReceiptFor(null)}
        />
      ) : null}
    </AppShell>
  );
}
