import { createFileRoute } from "@tanstack/react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { AlertTriangle } from "lucide-react";
import { toast } from "sonner";
import { AppShell } from "@/components/app-shell";
import { Badge, Button, Card, EmptyState, Input, PageHeader } from "@/components/ui-kit";
import { GET, POST } from "@/lib/api";
import { useAuth } from "@/lib/auth";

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

type Payload = {
  issues: Issue[];
  summary: { open: number; info: number; attention: number; important: number; critical: number };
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
      toast.error(result?.error || "The correction was not saved.");
      return;
    }
    toast.success(result.resolved ? "Corrected. The issue is resolved." : (result.note || "Saved. The issue is being checked again."));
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
          : "Save correction"}
      </Button>
    </div>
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
    queryFn: () => GET<Payload>(`/issues?status=${status}&scan=1`),
  });
  const refresh = () => qc.invalidateQueries({ queryKey: ["issues"] });
  const dismiss = useMutation({
    mutationFn: (id: number) => POST(`/issues/${id}/dismiss`, { reason }),
    onSuccess: (res: { error?: string; success?: boolean }) => {
      if (res?.error) toast.error(res.error);
      else {
        toast.success("Dismissed. It stays dismissed until the evidence changes.");
        setReason("");
        refresh();
      }
    },
  });
  const snooze = useMutation({
    mutationFn: (id: number) => POST(`/issues/${id}/snooze`, { days: 3, reason }),
    onSuccess: (res: { error?: string }) => {
      if (res?.error) toast.error(res.error);
      else {
        toast.success("Snoozed for 3 days. It is not resolved.");
        setReason("");
        refresh();
      }
    },
  });
  const rows = q.data?.issues || [];
  const counts = q.data?.summary;
  const canManage = ["manager", "admin", "superadmin"].includes(role);

  return (
    <AppShell title="Issues">
      <PageHeader
        eyebrow="Operations"
        title="Business issues"
        icon={<AlertTriangle className="h-4 w-4" />}
        description="These warnings do not stop a sale. Opening a row does not mark it resolved."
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
      ) : rows.length === 0 ? (
        <Card>
          <EmptyState
            icon={<AlertTriangle className="h-8 w-8 text-muted-fg" />}
            title={`No ${status} issues you can see`}
            description="A cashier does not see buying prices, profit, or journal details."
          />
        </Card>
      ) : (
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
      )}
    </AppShell>
  );
}
