import { useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { PaymentBreakdown, type SalePayments } from "@/components/payment-breakdown";
import { Button, Card, Input, Table } from "@/components/ui-kit";
import { GET, POST } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { KES } from "@/lib/format";

type SaleLine = {
  id?: number;
  returned_qty?: number;
  product_name?: string;
  sku?: string;
  product_sku?: string;
  barcode?: string;
  category?: string;
  unit?: string;
  quantity?: number;
  unit_price?: number;
  discount?: number;
  total?: number;
  product_price?: number;
  cost_price?: number;
  current_stock?: number;
};

type SaleDetail = {
  receipt_number?: string;
  status?: string;
  sale_date?: string;
  created_at?: string;
  cashier_name?: string;
  payment_method?: string;
  customer_name?: string;
  customer_phone?: string;
  subtotal?: number;
  discount?: number;
  tax?: number;
  total?: number;
  amount_paid?: number;
  notes?: string;
  payments?: SalePayments;
  items?: SaleLine[];
  debt?: {
    invoice_number?: string;
    status?: string;
    balance?: number;
  };
  error?: string;
};

function money(value: unknown, currency: string) {
  return KES(Number(value || 0), currency);
}

function field(label: string, value: string) {
  return (
    <div key={label}>
      <div className="text-xs text-text2">{label}</div>
      <div className="mt-1 font-semibold text-text">{value}</div>
    </div>
  );
}

export function SaleReceiptDialog({
  saleId,
  currency = "KES",
  banner,
  onClose,
}: {
  saleId: number | null;
  currency?: string;
  banner?: string;
  onClose: () => void;
}) {
  const { user } = useAuth();
  const qc = useQueryClient();
  const tokenRef = useRef("");
  const [reason, setReason] = useState("");
  const [qtyByLine, setQtyByLine] = useState<Record<number, string>>({});
  const [returnMsg, setReturnMsg] = useState("");
  const [voidOpen, setVoidOpen] = useState(false);
  const [voidReason, setVoidReason] = useState("");
  const [voidMsg, setVoidMsg] = useState("");
  const [voiding, setVoiding] = useState(false);
  const [confirmCredit, setConfirmCredit] = useState(false);
  const [printMsg, setPrintMsg] = useState("");
  const [goods, setGoods] = useState("sellable");
  const [pinUser, setPinUser] = useState("");
  const [pin, setPin] = useState("");
  const role = String(user?.role || "").toLowerCase();
  const heldActions = Array.isArray(user?.effective_permissions) ? user.effective_permissions.map(String) : null;
  const canReturnDirect = heldActions ? heldActions.includes("sales.refund") : ["admin", "superadmin", "manager"].includes(role);
  const canReturn = canReturnDirect || role === "cashier";
  const canVoidNow = role === "superadmin";
  const detailQ = useQuery({
    queryKey: ["sale-detail", saleId],
    enabled: saleId != null,
    queryFn: () => GET<SaleDetail>(`/sales/${saleId}`),
  });

  async function submitReturn(withPin: boolean) {
    setReturnMsg("");
    if (!tokenRef.current) tokenRef.current = crypto.randomUUID();
    const lines = Object.entries(qtyByLine)
      .map(([id, qty]) => ({ sale_item_id: Number(id), quantity: Number(qty) }))
      .filter((row) => row.quantity > 0);
    const res = await POST<any>(`/sales/${saleId}/return`, {
      items: lines,
      reason,
      refund_method: "cash",
      client_token: tokenRef.current,
      condition: goods,
      pin: withPin ? pin : "",
      pin_username: withPin ? pinUser : "",
    });
    if (res?.pending_approval) {
      tokenRef.current = "";
      setPin("");
      setReturnMsg(res.message || "Return request sent. Stock and money are unchanged.");
      return;
    }
    if (res?.success && res?.executed) {
      tokenRef.current = "";
      setReason("");
      setQtyByLine({});
      setPin("");
      setReturnMsg(res.duplicate ? "That return was already saved." : `Return saved. Refund ${res.refund_total}.`);
      await qc.invalidateQueries({ queryKey: ["sale-detail", saleId] });
      return;
    }
    setReturnMsg(res?.error || "Could not save the return.");
  }

  if (saleId == null) return null;
  const sale = detailQ.data || {};
  const items = Array.isArray(sale.items) ? sale.items : [];
  const status = String(sale.status || "completed");
  const voided = status.toLowerCase() === "void" || status.toLowerCase() === "voided";
  const saleDay = String(sale.sale_date || sale.created_at || "").slice(0, 10);
  const recorded = String(sale.created_at || "").replace("T", " ").slice(0, 19);
  const customer = sale.customer_name
    ? `${sale.customer_name}${sale.customer_phone ? ` · ${sale.customer_phone}` : ""}`
    : "Walk-in";

  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-black/60 p-4" onClick={onClose}>
      <div className="max-h-[90dvh] w-full max-w-3xl overflow-y-auto" onClick={(e) => e.stopPropagation()}>
        <Card className="overflow-hidden">
          <div className="flex items-start justify-between gap-3 border-b border-border px-5 py-4">
            <div>
              <div className="text-xs font-semibold uppercase tracking-wide text-text2">Receipt</div>
              <div className="mt-1 text-lg font-extrabold text-text">
                {sale.receipt_number || `Sale ${saleId}`}
              </div>
              <div className={voided ? "text-sm font-semibold text-err" : "text-sm text-text2"}>
                {status.toUpperCase()} · {saleDay || "—"} · {sale.cashier_name || "—"}
              </div>
              {banner ? <div className="mt-2 text-sm text-text">{banner}</div> : null}
            </div>
            <div className="flex flex-wrap justify-end gap-2">
              <Button
                onClick={async () => {
                  const result = await POST<any>("/print/direct", { kind: "sale", id: saleId, reprint: true });
                  setPrintMsg(result?.message || result?.error || "Print did not start.");
                }}
              >
                Print
              </Button>
              <Button variant="ghost" onClick={onClose}>
                Close
              </Button>
            </div>
          </div>
          {detailQ.isLoading ? (
            <div className="px-5 py-8 text-sm text-text2">Loading receipt…</div>
          ) : detailQ.isError || sale.error ? (
            <div className="px-5 py-8 text-sm text-err">Could not load that receipt.</div>
          ) : (
            <>
              <div className="grid grid-cols-2 gap-3 px-5 py-4 text-sm sm:grid-cols-3">
                {field("Recorded", recorded || "—")}
                {field("Recorded as", String(sale.payment_method || "—"))}
                {field("Customer", customer)}
                {field("Subtotal", money(sale.subtotal, currency))}
                {field("Discount", money(sale.discount, currency))}
                {field("Tax", money(sale.tax, currency))}
                {field("Total", money(sale.total, currency))}
                {field("Paid", money(sale.amount_paid, currency))}
              </div>
              <div className="border-t border-border px-5 py-4">
                <PaymentBreakdown payments={sale.payments} />
              </div>
              {sale.notes ? (
                <div className="border-t border-border px-5 py-3 text-sm">
                  <div className="text-xs text-text2">Notes</div>
                  <div className="mt-1 text-text">{sale.notes}</div>
                </div>
              ) : null}
              {printMsg ? <div className="px-5 pb-2 text-sm text-text">{printMsg}</div> : null}
              <div className="border-t border-border px-5 pt-4 text-xs font-semibold uppercase tracking-wide text-text2">
                Products
              </div>
              {items.length === 0 ? (
                <div className="px-5 py-4 text-sm text-text2">No line items on this receipt.</div>
              ) : (
                <>
                  <div className="hidden md:block">
                    <Table head={["Product", "Qty", "Unit", "Unit price", "Total"]}>
                      {items.map((item, index) => (
                        <tr key={`${item.product_name}-${index}`}>
                          <td className="px-4 py-2.5">
                            <div className="font-semibold text-text">{item.product_name || "—"}</div>
                            <div className="text-xs text-text2">{item.sku || item.product_sku || item.category || ""}</div>
                          </td>
                          <td className="px-4 py-2.5 text-right tabular-nums">{Number(item.quantity || 0)}</td>
                          <td className="px-4 py-2.5 text-right">{item.unit || "pcs"}</td>
                          <td className="px-4 py-2.5 text-right tabular-nums">{money(item.unit_price, currency)}</td>
                          <td className="px-4 py-2.5 text-right font-semibold tabular-nums text-gold">{money(item.total, currency)}</td>
                        </tr>
                      ))}
                    </Table>
                  </div>
                  <div className="divide-y divide-border md:hidden">
                    {items.map((item, index) => (
                      <div key={`narrow-${index}`} className="px-5 py-3">
                        <div className="font-semibold text-text">{item.product_name || "—"}</div>
                        <div className="mt-1 text-sm text-text2">
                          {Number(item.quantity || 0)} {item.unit || "pcs"} · {money(item.unit_price, currency)}
                        </div>
                        <div className="mt-1 text-right font-semibold tabular-nums text-gold">{money(item.total, currency)}</div>
                      </div>
                    ))}
                  </div>
                </>
              )}
              {canVoidNow && !voided ? (
                <div className="border-t border-border px-5 py-4">
                  <Button variant="secondary" onClick={() => { setVoidOpen(true); setVoidMsg(""); }}>
                    Void Receipt
                  </Button>
                  {voidOpen ? (
                    <div className="mt-3 rounded-lg border border-err/40 bg-err/10 p-3">
                      <div className="text-sm font-semibold text-text">Void this receipt now</div>
                      <p className="mt-1 text-xs text-text2">
                        {sale.receipt_number || `Sale ${saleId}`} · {money(sale.total, currency)} · {status}. This does not send a request.
                      </p>
                      <Input
                        className="mt-2"
                        aria-label="Reason for voiding this receipt"
                        placeholder="Reason"
                        value={voidReason}
                        onChange={(e) => setVoidReason(e.target.value)}
                      />
                      {voidMsg ? <div className="mt-2 text-sm text-text">{voidMsg}</div> : null}
                      <div className="mt-2 flex gap-2">
                        <Button
                          disabled={voiding}
                          onClick={async () => {
                            if (voidReason.trim().length < 3) {
                              setVoidMsg("Enter a reason before voiding this receipt.");
                              return;
                            }
                            setVoiding(true);
                            try {
                              const data = await POST<any>(`/sales/${saleId}/void-now`, {
                                reason: voidReason.trim(),
                                confirm_credit_payments: confirmCredit,
                              });
                              if (data?.credit_payments_exist || data?.error === "credit_payments_exist") {
                                setConfirmCredit(true);
                                setVoidMsg(data?.message || "This sale already has money collected. Confirm to void it. The collected money is not refunded automatically.");
                                return;
                              }
                              if (!data || data.error || data.success === false) {
                                setVoidMsg(data?.message || data?.error || "The receipt was not voided.");
                                return;
                              }
                              setVoidMsg("Receipt voided.");
                              setVoidOpen(false);
                              qc.invalidateQueries({ queryKey: ["sale-detail", saleId] });
                              qc.invalidateQueries({ queryKey: ["sales"] });
                              qc.invalidateQueries({ queryKey: ["receipts"] });
                            } finally {
                              setVoiding(false);
                            }
                          }}
                        >
                          {voiding ? "Voiding…" : confirmCredit ? "Void anyway" : "Confirm void"}
                        </Button>
                        <Button variant="ghost" onClick={() => setVoidOpen(false)}>Cancel</Button>
                      </div>
                    </div>
                  ) : null}
                </div>
              ) : null}
              {canReturn && !voided ? (
                <div className="border-t border-border px-5 py-4">
                  <div className="text-sm font-semibold text-text">Return items</div>
                  <p className="mt-1 text-xs text-text2">
                    Enter a quantity only for the lines to return. A second save with the same request does not return them twice.
                  </p>
                  <div className="mt-3 space-y-2">
                    {items.map((item) => {
                      const lineId = Number(item.id || 0);
                      const already = Number(item.returned_qty || 0);
                      const left = Number(item.quantity || 0) - already;
                      if (!lineId || left <= 0) return null;
                      return (
                        <label key={lineId} className="flex items-center justify-between gap-3 text-sm">
                          <span className="text-text">{item.product_name} · {left} left</span>
                          <Input
                            className="w-24"
                            value={qtyByLine[lineId] || ""}
                            placeholder="0"
                            onChange={(e) => setQtyByLine((prev) => ({ ...prev, [lineId]: e.target.value }))}
                          />
                        </label>
                      );
                    })}
                  </div>
                  <Input className="mt-3" value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Return reason" />
                  <label className="mt-3 block text-xs text-text2">
                    Goods
                    <select
                      className="mt-1 w-full rounded-md border border-border bg-transparent px-3 py-2 text-sm text-text"
                      value={goods}
                      onChange={(e) => setGoods(e.target.value)}
                    >
                      <option value="sellable">Can be sold again</option>
                      <option value="damaged">Damaged — do not restock</option>
                    </select>
                  </label>
                  {!canReturnDirect ? (
                    <div className="mt-3 grid gap-2 sm:grid-cols-2">
                      <Input value={pinUser} onChange={(e) => setPinUser(e.target.value)} placeholder="Super Admin username" />
                      <Input type="password" value={pin} onChange={(e) => setPin(e.target.value)} placeholder="That Super Admin PIN" />
                    </div>
                  ) : null}
                  <div className="mt-3 flex flex-wrap gap-2">
                    {!canReturnDirect ? (
                      <Button variant="ghost" onClick={() => submitReturn(false)}>Send Request</Button>
                    ) : null}
                    <Button onClick={() => submitReturn(canReturnDirect ? false : true)}>
                      {canReturnDirect ? "Save return" : "Super Admin Authorisation"}
                    </Button>
                  </div>
                  {returnMsg ? <div className="mt-2 text-sm text-text2">{returnMsg}</div> : null}
                </div>
              ) : null}
              {sale.debt ? (
                <div className="border-t border-border px-5 py-4 text-sm text-text2">
                  Linked debt: {sale.debt.invoice_number || "—"} · {sale.debt.status || "—"} · balance{" "}
                  {money(sale.debt.balance, currency)}
                </div>
              ) : null}
            </>
          )}
        </Card>
      </div>
    </div>
  );
}
