import { useEffect, useRef, useState } from "react";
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

// 3.1.116: a return being typed survives a sign-in that ends (401 reload).
const DRAFT_PREFIX = "mbt-return-draft-";
type ReturnDraft = { reason: string; qty: Record<number, string>; goods: string };

function readDraft(saleId: number | null): ReturnDraft | null {
  if (saleId == null) return null;
  try {
    const raw = sessionStorage.getItem(DRAFT_PREFIX + saleId);
    return raw ? (JSON.parse(raw) as ReturnDraft) : null;
  } catch {
    return null;
  }
}

function writeDraft(saleId: number | null, draft: ReturnDraft | null) {
  if (saleId == null) return;
  try {
    const empty = !draft || (!draft.reason.trim() && !Object.values(draft.qty).some((q) => String(q).trim()));
    if (empty) sessionStorage.removeItem(DRAFT_PREFIX + saleId);
    else sessionStorage.setItem(DRAFT_PREFIX + saleId, JSON.stringify(draft));
  } catch {
    /* storage unavailable */
  }
}

/** A plain quantity: 1, 2.5. "1kg" or "one" is refused with a message instead of being dropped. */
function parseReturnQty(raw: string): number | null {
  const text = String(raw || "").trim();
  if (!text) return 0;
  if (!/^\d+(\.\d+)?$/.test(text)) return null;
  return Number(text);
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
  const [qtyError, setQtyError] = useState("");
  const [reasonError, setReasonError] = useState("");
  const [sending, setSending] = useState(false);

  // 3.1.116: the dialog stays mounted between receipts. Start each receipt
  // clean (or from its saved draft) so a reason, PIN or message never carries over.
  useEffect(() => {
    const draft = readDraft(saleId);
    setReason(draft?.reason || "");
    setQtyByLine(draft?.qty || {});
    setGoods(draft?.goods || "sellable");
    setReturnMsg("");
    setQtyError("");
    setReasonError("");
    setPin("");
    setPinUser("");
    setVoidOpen(false);
    setVoidReason("");
    setVoidMsg("");
    setConfirmCredit(false);
    setPrintMsg("");
    tokenRef.current = "";
  }, [saleId]);

  useEffect(() => {
    writeDraft(saleId, { reason, qty: qtyByLine, goods });
  }, [saleId, reason, qtyByLine, goods]);

  const returnable = (Array.isArray(detailQ.data?.items) ? (detailQ.data?.items as SaleLine[]) : [])
    .map((item) => ({
      id: Number(item.id || 0),
      name: item.product_name || "this product",
      left: Math.max(0, Number(item.quantity || 0) - Number(item.returned_qty || 0)),
    }))
    .filter((row) => row.id && row.left > 0);

  // One line left to return: fill in what is left so "Select at least one item" cannot happen.
  useEffect(() => {
    if (returnable.length === 1 && !Object.values(qtyByLine).some((q) => String(q).trim())) {
      setQtyByLine({ [returnable[0].id]: String(returnable[0].left) });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detailQ.data]);

  function returnAll() {
    const next: Record<number, string> = {};
    for (const row of returnable) next[row.id] = String(row.left);
    setQtyByLine(next);
    setQtyError("");
  }

  async function submitReturn(withPin: boolean, asRequest = false) {
    setReturnMsg("");
    setQtyError("");
    setReasonError("");
    const lines: { sale_item_id: number; quantity: number }[] = [];
    for (const [id, raw] of Object.entries(qtyByLine)) {
      const row = returnable.find((r) => r.id === Number(id));
      const qty = parseReturnQty(raw);
      if (qty === null) {
        setQtyError(`Type the quantity for ${row?.name || "that line"} as a number, such as 1 or 2.5 (no units).`);
        return;
      }
      if (qty > 0 && row && qty > row.left + 1e-9) {
        setQtyError(`Only ${row.left} of ${row.name} can be returned.`);
        return;
      }
      if (qty > 0) lines.push({ sale_item_id: Number(id), quantity: qty });
    }
    let missing = false;
    if (!lines.length) {
      setQtyError("Type how many to return next to the product, or press Return all.");
      missing = true;
    }
    if (reason.trim().length < 3) {
      setReasonError("Type why the goods are coming back (at least 3 letters).");
      missing = true;
    }
    if (missing) return;
    if (withPin && (!pinUser.trim() || !pin.trim())) {
      setReturnMsg(!pinUser.trim() ? "Enter the Super Admin username." : "Enter that Super Admin's PIN.");
      return;
    }
    if (!tokenRef.current) tokenRef.current = crypto.randomUUID();
    setSending(true);
    let res: any = null;
    try {
      res = await POST<any>(`/sales/${saleId}/return`, {
        items: lines,
        reason: reason.trim(),
        refund_method: "cash",
        client_token: tokenRef.current,
        condition: goods,
        pin: withPin ? pin : "",
        pin_username: withPin ? pinUser.trim() : "",
        // 3.1.116: Send Request means "send it"; the server must not ask again.
        ...(asRequest ? { submit_as_request: true } : {}),
      });
    } finally {
      setSending(false);
    }
    if (res?.pending_approval) {
      tokenRef.current = "";
      setPin("");
      // Clear the form so a second click does not file the same request twice.
      setReason("");
      setQtyByLine({});
      writeDraft(saleId, null);
      setReturnMsg(res.message || "Return request sent. Stock and money are unchanged.");
      return;
    }
    if (res?.success && res?.executed) {
      tokenRef.current = "";
      setReason("");
      setQtyByLine({});
      setPin("");
      writeDraft(saleId, null);
      const debt = Number(res.debt_reduced || 0);
      const cash = Number(res.cash_refund || 0);
      const parts: string[] = [];
      if (debt > 0) parts.push(`Debt reduced by ${money(debt, currency)}`);
      if (cash > 0) parts.push(`cash refunded ${money(cash, currency)}`);
      if (!parts.length) parts.push(`Refund ${money(res.refund_total, currency)}`);
      setReturnMsg(res.duplicate ? "That return was already saved." : `Return saved. ${parts.join(", ")}.`);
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
                        <label key={lineId} className="flex flex-col gap-1 text-sm sm:flex-row sm:items-center sm:justify-between sm:gap-3">
                          <span className="text-text">{item.product_name} · {left} left</span>
                          <Input
                            className="w-full sm:w-28"
                            inputMode="decimal"
                            aria-label={`Quantity to return of ${item.product_name || "this product"}`}
                            value={qtyByLine[lineId] || ""}
                            placeholder={`Qty, up to ${left}`}
                            onChange={(e) => {
                              const value = e.target.value;
                              setQtyByLine((prev) => ({ ...prev, [lineId]: value }));
                              setQtyError("");
                            }}
                          />
                        </label>
                      );
                    })}
                  </div>
                  {returnable.length > 1 ? (
                    <Button variant="ghost" className="mt-2" onClick={returnAll}>Return all</Button>
                  ) : null}
                  {qtyError ? <div className="mt-1 text-sm text-err" role="alert">{qtyError}</div> : null}
                  <Input
                    className="mt-3"
                    aria-label="Return reason"
                    value={reason}
                    onChange={(e) => { setReason(e.target.value); setReasonError(""); }}
                    placeholder="Return reason"
                  />
                  {reasonError ? <div className="mt-1 text-sm text-err" role="alert">{reasonError}</div> : null}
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
                      <Button variant="secondary" disabled={sending} onClick={() => submitReturn(false, true)}>Send Request</Button>
                    ) : null}
                    <Button disabled={sending} onClick={() => submitReturn(canReturnDirect ? false : true)}>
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
