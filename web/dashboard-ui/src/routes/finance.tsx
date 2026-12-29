import { createFileRoute } from "@tanstack/react-router";
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { AppShell } from "@/components/app-shell";
import { Button, Card, Input, PageHeader, Table } from "@/components/ui-kit";
import { GET, POST, POST_LONG } from "@/lib/api";
import { actionFailed, notifyError, notifySuccess } from "@/lib/action-feedback";
import { useAuth } from "@/lib/auth";
import { BusinessDateField } from "@/components/business-date-field";
import { KES, shopTodayISO } from "@/lib/format";
import { backdateReasonMissing } from "@/lib/backdate-reason";
import { MONEY_HINT, parseMoney } from "@/lib/money";

export const Route = createFileRoute("/finance")({
  component: FinancePage,
});

function localToday() {
  return shopTodayISO();
}

function FinancePage() {
  const qc = useQueryClient();
  const { user } = useAuth();
  const role = String(user?.role || "");
  const actions = Array.isArray(user?.effective_permissions) ? user.effective_permissions.map(String) : null;
  const canRecord = actions ? actions.includes("accounting.create_expenses") : ["cashier", "manager", "admin", "superadmin"].includes(role);
  const canBooks = actions
    ? actions.includes("accounting.view") || actions.includes("accounting.view_reports")
    : ["viewer", "manager", "admin", "superadmin"].includes(role);
  const canJournal = actions ? actions.includes("accounting.create_journal") : ["manager", "admin", "superadmin"].includes(role);
  const today = localToday();
  const [start, setStart] = useState(today.slice(0, 8) + "01");
  const [end, setEnd] = useState(today);
  const [amount, setAmount] = useState("");
  const [description, setDescription] = useState("");
  const [vendor, setVendor] = useState("");
  const [expenseDate, setExpenseDate] = useState(today);
  const [expenseBackdate, setExpenseBackdate] = useState("");
  const [expenseConfirmed, setExpenseConfirmed] = useState(false);
  const [msg, setMsg] = useState("");
  const [journalDesc, setJournalDesc] = useState("");
  const [debit, setDebit] = useState("");
  const [credit, setCredit] = useState("");
  const [journalAmount, setJournalAmount] = useState("");
  const [transferFrom, setTransferFrom] = useState("1000");
  const [transferTo, setTransferTo] = useState("1020");
  const [transferAmount, setTransferAmount] = useState("");
  const [transferNote, setTransferNote] = useState("");
  const [transferDate, setTransferDate] = useState(today);
  const [transferBackdate, setTransferBackdate] = useState("");
  const [transferConfirmed, setTransferConfirmed] = useState(false);
  const [journalDate, setJournalDate] = useState(today);
  const [journalBackdate, setJournalBackdate] = useState("");
  const [journalConfirmed, setJournalConfirmed] = useState(false);

  const summaryQ = useQuery({
    queryKey: ["finance-summary"],
    queryFn: () => GET<any>("/finance/summary"),
    enabled: canBooks,
  });
  const expensesQ = useQuery({
    queryKey: ["finance-expenses", start, end],
    queryFn: () => GET<any>("/finance/expenses", { start, end }),
  });
  const journalsQ = useQuery({
    queryKey: ["finance-journals", start, end],
    queryFn: () => GET<any>("/finance/journals", { start, end }),
    enabled: canJournal,
  });
  const pnlQ = useQuery({
    queryKey: ["finance-pnl", start, end],
    queryFn: () => GET<any>("/finance/reports/pnl", { start, end }),
    enabled: canBooks,
  });
  const tbQ = useQuery({
    queryKey: ["finance-tb", end],
    queryFn: () => GET<any>("/finance/reports/trial-balance", { as_of: end }),
    enabled: canBooks,
  });
  const saleJournalQ = useQuery({
    queryKey: ["sale-journal-backfill"],
    queryFn: () => GET<any>("/finance/sale-journals/backfill"),
    enabled: canBooks,
  });
  const redateQ = useQuery({
    queryKey: ["cost-correction-redate"],
    queryFn: () => GET<any>("/finance/cost-corrections/redate"),
    enabled: canBooks,
  });
  const dupCogsQ = useQuery({
    queryKey: ["duplicate-cogs-repair"],
    queryFn: () => GET<any>("/finance/duplicate-cogs/repair"),
    enabled: canBooks,
  });
  const [booksBusy, setBooksBusy] = useState("");

  const summary = summaryQ.data?.summary || {};
  const currency = summaryQ.data?.currency || "KES";
  const expenses = Array.isArray(expensesQ.data) ? expensesQ.data : [];
  const [expenseQuery, setExpenseQuery] = useState("");
  const shownExpenses = expenses.filter((row: any) => {
    const q = expenseQuery.trim().toLowerCase();
    if (!q) return true;
    return [row.expense_number, row.description, row.vendor, row.category]
      .some((part) => String(part || "").toLowerCase().includes(q));
  });
  const journals = Array.isArray(journalsQ.data) ? journalsQ.data : [];
  const pnl = pnlQ.data && !pnlQ.data.error ? pnlQ.data : null;
  const trial = tbQ.data && !tbQ.data.error ? tbQ.data : null;

  async function saveExpense() {
    setMsg("");
    // 3.1.116: "1,500" or "KES 500" is read as the amount; an expense needs a description.
    const expenseAmount = parseMoney(amount);
    if (expenseAmount === null) {
      setMsg(MONEY_HINT);
      return;
    }
    if (!(expenseAmount > 0)) {
      setMsg("Enter the expense amount.");
      return;
    }
    if (!description.trim()) {
      setMsg("Type what the expense was for.");
      return;
    }
    if (expenseDate < today && !expenseConfirmed && !["manager", "admin", "superadmin"].includes(role)) {
      setMsg("Confirm the backdated date. The expense is not posted until a different administrator approves it.");
      return;
    }
    if (expenseDate < today && !["manager", "admin", "superadmin"].includes(role) && backdateReasonMissing(expenseBackdate)) {
      setMsg("Choose a reason for this past date. If you choose Other, write what happened.");
      return;
    }
    const res = await POST<any>("/finance/expenses", {
      amount: expenseAmount,
      description: description.trim(),
      vendor_name: vendor,
      expense_date: expenseDate,
      backdate_reason: expenseBackdate.trim(),
      account_code: "6000",
      pay_from_code: "1000",
    });
    if (res?.pending_approval) {
      setMsg(`${res.reference} is pending approval. The expense was not posted.`);
      setExpenseDate(today);
      setExpenseConfirmed(false);
      return;
    }
    if (res?.success) {
      setAmount("");
      setDescription("");
      setVendor("");
      setMsg(`Saved ${res.expense_number}.`);
      notifySuccess(`Saved ${res.expense_number}.`);
      await qc.invalidateQueries();
      return;
    }
    const reason = res?.error || "Could not save the expense.";
    setMsg(reason);
    notifyError(reason);
  }

  async function saveTransfer() {
    setMsg("");
    const value = parseMoney(transferAmount);
    if (value === null) {
      setMsg(MONEY_HINT);
      return;
    }
    if (!Number.isFinite(value) || value <= 0) {
      setMsg("Enter a transfer amount greater than zero.");
      return;
    }
    if (transferDate < today && !transferConfirmed) {
      setMsg("Confirm the past transfer date before posting.");
      return;
    }
    if (transferDate < today && backdateReasonMissing(transferBackdate)) {
      setMsg("Choose a reason for this past date. If you choose Other, write what happened.");
      return;
    }
    const res = await POST<any>("/finance/transfers", {
      from_code: transferFrom,
      to_code: transferTo,
      amount: value,
      description: transferNote.trim() || "Cash transfer",
      transfer_date: transferDate,
      backdate_reason: transferBackdate.trim(),
    });
    if (res?.pending_approval) {
      setMsg(`${res.reference || "Request"} is waiting for administrator approval. Nothing was posted.`);
      return;
    }
    if (res?.success) {
      setTransferAmount("");
      setMsg(`Transfer ${res.transfer_number} posted. This is not income.`);
      notifySuccess(`Transfer ${res.transfer_number} posted. This is not income.`);
      await qc.invalidateQueries();
      return;
    }
    const transferError = res?.error || "Could not post the transfer.";
    setMsg(transferError);
    notifyError(transferError);
  }

  async function reverseExpense(id: number) {
    const reason = window.prompt("Reason for reversing this expense");
    if (!reason || !reason.trim()) return;
    const res = await POST<any>(`/finance/expenses/${id}/reverse`, { reason: reason.trim() });
    setMsg(res?.success ? "Expense reversed. The original row stays in the list." : res?.error || "Could not reverse.");
    await qc.invalidateQueries({ queryKey: ["finance-expenses"] });
    await qc.invalidateQueries({ queryKey: ["finance-summary"] });
    await qc.invalidateQueries({ queryKey: ["finance-pnl"] });
  }

  async function postJournal() {
    setMsg("");
    const value = parseMoney(journalAmount);
    if (value === null) {
      setMsg(MONEY_HINT);
      return;
    }
    if (!journalDesc.trim() || !Number.isFinite(value) || value <= 0) {
      setMsg("Enter a description and an amount greater than zero.");
      return;
    }
    if (journalDate < today && !journalConfirmed) {
      setMsg("Confirm the past journal date before posting.");
      return;
    }
    if (journalDate < today && backdateReasonMissing(journalBackdate)) {
      setMsg("Choose a reason for this past date. If you choose Other, write what happened.");
      return;
    }
    const res = await POST<any>("/finance/journals", {
      description: journalDesc.trim(),
      entry_date: journalDate,
      backdate_reason: journalBackdate.trim(),
      lines: [
        { account_code: debit.trim(), debit: value, memo: journalDesc.trim() },
        { account_code: credit.trim(), credit: value, memo: journalDesc.trim() },
      ],
    });
    if (res?.pending_approval) {
      setMsg(`${res.reference || "Request"} is waiting for administrator approval. Nothing was posted.`);
      return;
    }
    if (res?.success) {
      setJournalDesc("");
      setJournalAmount("");
      setMsg("Journal posted. Debits match credits.");
      notifySuccess("Journal posted. Debits match credits.");
      await qc.invalidateQueries();
      return;
    }
    const journalError = res?.error || "Could not post the journal.";
    setMsg(journalError);
    notifyError(journalError);
  }

  function exportExpenses() {
    const header = ["Number", "Date", "Description", "Payee", "Amount", "Status"];
    const lines = expenses.map((row: any) =>
      [row.expense_number, row.expense_date, row.description, row.vendor_name, row.amount, row.status]
        .map((cell) => `"${String(cell ?? "").replaceAll('"', '""')}"`)
        .join(","),
    );
    const blob = new Blob([[header.join(","), ...lines].join("\n")], { type: "text/csv" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `expenses-${start}-to-${end}.csv`;
    link.click();
    URL.revokeObjectURL(url);
  }

  return (
    <AppShell title="Finance">
      <PageHeader
        eyebrow="Accounts"
        title="Finance"
        description={canBooks
          ? "Expenses, journals, and reports use the same books as the till. Amounts are in the shop currency."
          : "Record a shop expense. Journals and the full accounts stay with a manager."}
      />
      {canBooks ? (
      <div className="mb-4 grid gap-3 sm:grid-cols-3">
        <Card className="p-4">
          <div className="text-xs text-text2">
            {Number(summary.register_uncosted_lines || 0) > 0 ? "Verified gross profit" : "Gross profit"}
          </div>
          <div className="mt-1 text-xl font-bold text-text">
            {KES(Number(pnl?.register_gross ?? summary.register_gross ?? summary.month_gross ?? 0), currency)}
          </div>
          <div className="mt-1 text-xs text-text2">
            {summary.register_note || "Sales minus the cost recorded on each sale."}
          </div>
        </Card>
        <Card className="p-4">
          <div className="text-xs text-text2">Sales this month</div>
          <div className="mt-1 text-xl font-bold text-text">
            {KES(Number(summary.register_sales ?? summary.month_revenue ?? 0), currency)}
          </div>
          <div className="mt-1 text-xs text-text2">
            Books income {KES(Number(summary.month_revenue || 0), currency)}
          </div>
        </Card>
        <Card className="p-4">
          <div className="text-xs text-text2">Cash position</div>
          <div className="mt-1 text-xl font-bold text-text">
            {KES(Number(summaryQ.data?.cash?.balance || summaryQ.data?.cash?.net || 0), currency)}
          </div>
        </Card>
      </div>
      ) : null}
      {summaryQ.data?.error ? <div className="mb-3 text-sm text-err">{summaryQ.data.error}</div> : null}
      {canBooks && (Number(saleJournalQ.data?.eligible_sales || 0) + Number(saleJournalQ.data?.voided_to_reverse || 0) > 0
        || Number(redateQ.data?.eligible_journals || 0) > 0
        || Number(dupCogsQ.data?.eligible_sales || 0) > 0) ? (
        <Card className="mb-4 border-amber-300 bg-amber-50 p-4 text-amber-950" data-testid="finance-books-repair">
          <div className="font-semibold">Books repairs</div>
          {Number(saleJournalQ.data?.eligible_sales || 0) > 0 ? (
            <p className="mt-1 text-sm">
              {saleJournalQ.data.eligible_sales} completed sale{saleJournalQ.data.eligible_sales === 1 ? "" : "s"}
              {Number(saleJournalQ.data.revenue || 0) > 0 ? ` (${KES(Number(saleJournalQ.data.revenue || 0), currency)})` : ""} are not in the books.
              Each journal uses the sale's own business day. Cost already recorded later is not counted twice.
            </p>
          ) : null}
          {Number(redateQ.data?.eligible_journals || 0) > 0 ? (
            <p className="mt-1 text-sm">
              {redateQ.data.eligible_journals} cost correction{redateQ.data.eligible_journals === 1 ? "" : "s"}
              {Number(redateQ.data.amount || 0) > 0 ? ` (${KES(Number(redateQ.data.amount || 0), currency)})` : ""} {redateQ.data.eligible_journals === 1 ? "sits" : "sit"} on the wrong day.
              Each one is reversed on its original day and posted again on the sale day.
            </p>
          ) : null}
          {Number(dupCogsQ.data?.eligible_sales || 0) > 0 ? (
            <p className="mt-1 text-sm">
              {dupCogsQ.data.eligible_sales} sale{dupCogsQ.data.eligible_sales === 1 ? "" : "s"}
              {Number(dupCogsQ.data.amount || 0) > 0 ? ` (${KES(Number(dupCogsQ.data.amount || 0), currency)})` : ""} {dupCogsQ.data.eligible_sales === 1 ? "has" : "have"} cost of goods counted twice.
              Only the extra cost is reversed, on each sale's own business day. Later cost corrections stay.
            </p>
          ) : null}
          <div className="mt-3 flex flex-wrap gap-2">
            {saleJournalQ.data?.can_apply && Number(saleJournalQ.data?.eligible_sales || 0) + Number(saleJournalQ.data?.voided_to_reverse || 0) > 0 ? (
              <Button
                variant="primary"
                className="min-h-[44px]"
                disabled={!!booksBusy}
                onClick={async () => {
                  const n = Number(saleJournalQ.data?.eligible_sales || 0);
                  if (!window.confirm(`Post journals for ${n} completed sale${n === 1 ? "" : "s"}? Sale totals and stock quantities do not change.`)) return;
                  setBooksBusy("sales");
                  const res = await POST_LONG<any>("/finance/sale-journals/backfill", {});
                  setBooksBusy("");
                  if (actionFailed(res)) {
                    notifyError(actionFailed(res) || "The sale journals were not posted.");
                    return;
                  }
                  notifySuccess(res.message || "Journals posted.");
                  await qc.invalidateQueries({ queryKey: ["sale-journal-backfill"] });
                  await qc.invalidateQueries({ queryKey: ["finance-journals"] });
                  await qc.invalidateQueries({ queryKey: ["finance-pnl"] });
                  await qc.invalidateQueries({ queryKey: ["finance-tb"] });
                  await qc.invalidateQueries({ queryKey: ["finance-summary"] });
                }}
              >
                {booksBusy === "sales" ? "Posting sale journals…" : "Post missing sale journals"}
              </Button>
            ) : null}
            {redateQ.data?.can_apply && Number(redateQ.data?.eligible_journals || 0) > 0 ? (
              <Button
                variant="primary"
                className="min-h-[44px]"
                disabled={!!booksBusy}
                onClick={async () => {
                  const n = Number(redateQ.data?.eligible_journals || 0);
                  if (!window.confirm(`Move ${n} cost correction${n === 1 ? "" : "s"} onto the sale day? Posted dates are not edited.`)) return;
                  setBooksBusy("dates");
                  const res = await POST_LONG<any>("/finance/cost-corrections/redate", {});
                  setBooksBusy("");
                  if (actionFailed(res)) {
                    notifyError(actionFailed(res) || "The cost-correction dates were not moved.");
                    return;
                  }
                  notifySuccess(res.message || "Dates moved.");
                  await qc.invalidateQueries({ queryKey: ["cost-correction-redate"] });
                  await qc.invalidateQueries({ queryKey: ["finance-journals"] });
                  await qc.invalidateQueries({ queryKey: ["finance-pnl"] });
                  await qc.invalidateQueries({ queryKey: ["finance-tb"] });
                }}
              >
                {booksBusy === "dates" ? "Moving cost corrections…" : "Move cost corrections to the sale day"}
              </Button>
            ) : null}
            {dupCogsQ.data?.can_apply && Number(dupCogsQ.data?.eligible_sales || 0) > 0 ? (
              <Button
                variant="primary"
                className="min-h-[44px]"
                disabled={!!booksBusy}
                onClick={async () => {
                  const n = Number(dupCogsQ.data?.eligible_sales || 0);
                  if (!window.confirm(`Remove duplicate cost of goods for ${n} sale${n === 1 ? "" : "s"}? Sale totals and stock quantities do not change.`)) return;
                  setBooksBusy("cogs");
                  const res = await POST_LONG<any>("/finance/duplicate-cogs/repair", {});
                  setBooksBusy("");
                  if (actionFailed(res)) {
                    notifyError(actionFailed(res) || "The duplicate cost of goods was not repaired.");
                    return;
                  }
                  notifySuccess(res.message || "Duplicate cost repaired.");
                  await qc.invalidateQueries({ queryKey: ["duplicate-cogs-repair"] });
                  await qc.invalidateQueries({ queryKey: ["finance-journals"] });
                  await qc.invalidateQueries({ queryKey: ["finance-pnl"] });
                  await qc.invalidateQueries({ queryKey: ["finance-tb"] });
                  await qc.invalidateQueries({ queryKey: ["finance-summary"] });
                }}
              >
                {booksBusy === "cogs" ? "Repairing duplicate cost…" : "Repair duplicate cost of goods"}
              </Button>
            ) : null}
          </div>
        </Card>
      ) : null}

      {canRecord ? (
      <Card className="mb-4 p-4">
        <div className="mb-3 text-sm font-semibold text-text">Record an expense</div>
        <div className="grid gap-2 sm:grid-cols-2">
          <BusinessDateField
            label="Expense date"
            value={expenseDate}
            onChange={setExpenseDate}
            confirmed={expenseConfirmed}
            onConfirm={setExpenseConfirmed}
            reason={expenseBackdate}
            onReason={setExpenseBackdate}
          />
          <Input value={amount} onChange={(e) => setAmount(e.target.value)} placeholder="Amount" />
          <Input value={description} onChange={(e) => setDescription(e.target.value)} placeholder="Description" />
          <Input value={vendor} onChange={(e) => setVendor(e.target.value)} placeholder="Payee" />
        </div>
        <Button className="mt-3" onClick={() => void saveExpense()}>Save expense</Button>
        {msg ? <div className="mt-2 text-sm text-text2">{msg}</div> : null}
      </Card>
      ) : null}

      {canJournal ? (
      <Card className="mb-4 p-4">
        <div className="mb-3 text-sm font-semibold text-text">Move money between cash accounts</div>
        <p className="mb-2 text-sm text-text2">Cash, M-Pesa, card, and bank only. A transfer is not a sale and not an expense.</p>
        <BusinessDateField label="Transfer date" value={transferDate} onChange={setTransferDate} confirmed={transferConfirmed} onConfirm={setTransferConfirmed} reason={transferBackdate} onReason={setTransferBackdate} />
        <div className="grid gap-2 sm:grid-cols-4">
          <select aria-label="Transfer from" className="h-10 rounded-md border border-border bg-panel px-3 text-text" value={transferFrom} onChange={(e) => setTransferFrom(e.target.value)}>
            <option value="1000">Cash</option>
            <option value="1010">M-Pesa</option>
            <option value="1020">Bank</option>
            <option value="1030">Card</option>
          </select>
          <select aria-label="Transfer to" className="h-10 rounded-md border border-border bg-panel px-3 text-text" value={transferTo} onChange={(e) => setTransferTo(e.target.value)}>
            <option value="1020">Bank</option>
            <option value="1000">Cash</option>
            <option value="1010">M-Pesa</option>
            <option value="1030">Card</option>
          </select>
          <Input value={transferAmount} onChange={(e) => setTransferAmount(e.target.value)} placeholder="Amount" />
          <Input value={transferNote} onChange={(e) => setTransferNote(e.target.value)} placeholder="Note" />
        </div>
        <Button className="mt-3" onClick={saveTransfer}>Post transfer</Button>
      </Card>
      ) : null}

      <Card className="mb-4 p-4">
        <div className="mb-3 flex flex-wrap items-end gap-2">
          <Input value={start} onChange={(e) => setStart(e.target.value)} type="date" />
          <Input value={end} onChange={(e) => setEnd(e.target.value)} type="date" />
          <Input value={expenseQuery} onChange={(e) => setExpenseQuery(e.target.value)} placeholder="Search expense, payee, or number" />
          <Button variant="ghost" onClick={() => setExpenseQuery("")}>Clear</Button>
          <Button variant="ghost" onClick={exportExpenses}>Export expenses</Button>
        </div>
        <Table head={["Number", "Date", "Description", "Amount", "Status", ""]}>
          {shownExpenses.length === 0 ? (
            <tr><td className="px-4 py-4 text-text2" colSpan={6}>No expenses match that search.</td></tr>
          ) : null}
          {shownExpenses.map((row: any) => (
            <tr key={row.id}>
              <td className="px-4 py-2.5 text-text">{row.expense_number}</td>
              <td className="px-4 py-2.5 text-text2">{row.expense_date}</td>
              <td className="mbt-wrap px-4 py-2.5 text-text">{row.description}</td>
              <td className="px-4 py-2.5 text-text">{KES(Number(row.amount || 0), currency)}</td>
              <td className="px-4 py-2.5 text-text2">{row.status}</td>
              <td className="px-4 py-2.5">
                {canJournal && row.status !== "reversed" ? (
                  <Button variant="ghost" onClick={() => reverseExpense(row.id)}>Reverse</Button>
                ) : null}
              </td>
            </tr>
          ))}
        </Table>
        {expenses.length === 0 ? <div className="py-6 text-sm text-text2">No expenses in this period.</div> : null}
        {canBooks && pnl ? (
          <div className="mt-3 text-sm text-text2">
            Profit and loss {start} to {end}: sales register {KES(Number(pnl.register_sales ?? pnl.total_income ?? 0), currency)}, books income {KES(Number(pnl.total_income || 0), currency)}, cost of goods {KES(Number(pnl.register_cogs ?? pnl.total_cogs ?? 0), currency)}, verified gross profit {KES(Number(pnl.register_gross ?? pnl.gross_profit ?? 0), currency)}.
            {Number(pnl.register_uncosted_lines || 0) > 0 ? ` ${pnl.register_note || "Some sales have no recorded cost."}` : " Every sold line in this list has a cost."}
            {Math.abs(Number(pnl.register_sales ?? pnl.total_income ?? 0) - Number(pnl.total_income || 0)) > 0.05
              ? " Some completed sales are still missing from the books."
              : ""}
            {trial?.balanced === false ? " Trial balance does not balance." : " Trial balance is in balance."}
          </div>
        ) : null}
      </Card>

      {canJournal ? (
      <Card className="p-4">
        <div className="mb-3 text-sm font-semibold text-text">Post a balanced journal</div>
        <BusinessDateField label="Journal date" value={journalDate} onChange={setJournalDate} confirmed={journalConfirmed} onConfirm={setJournalConfirmed} reason={journalBackdate} onReason={setJournalBackdate} />
        <div className="grid gap-2 sm:grid-cols-2">
          <Input value={journalDesc} onChange={(e) => setJournalDesc(e.target.value)} placeholder="Description" />
          <Input value={journalAmount} onChange={(e) => setJournalAmount(e.target.value)} placeholder="Amount" />
          <Input value={debit} onChange={(e) => setDebit(e.target.value)} placeholder="Debit account" />
          <Input value={credit} onChange={(e) => setCredit(e.target.value)} placeholder="Credit account" />
        </div>
        <Button className="mt-3" onClick={postJournal}>Post journal</Button>
        <div className="mt-4">
          <Table head={["Number", "Date", "Description", "Status"]}>
            {journals.slice(0, 20).map((row: any) => (
              <tr key={row.id}>
                <td className="px-4 py-2.5 text-text">{row.entry_number}</td>
                <td className="px-4 py-2.5 text-text2">{row.entry_date}</td>
                <td className="mbt-wrap px-4 py-2.5 text-text">{row.description}</td>
                <td className="px-4 py-2.5 text-text2">{row.status}</td>
              </tr>
            ))}
          </Table>
          {journals.length === 0 ? <div className="py-6 text-sm text-text2">No journals in this period.</div> : null}
        </div>
      </Card>
      ) : null}
    </AppShell>
  );
}
