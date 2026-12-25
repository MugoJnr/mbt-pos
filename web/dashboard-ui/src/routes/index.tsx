import { createFileRoute, Link } from "@tanstack/react-router";
import {
  ShoppingCart,
  DollarSign,
  LineChart,
  AlertTriangle,
  Plus,
  Package,
  BarChart3,
  TrendingUp,
  Wallet,
  Landmark,
  Sparkles,
  HeartPulse,
  Activity,
  Banknote,
  Smartphone,
  Building2,
  RefreshCw,
  HardDrive,
  Users,
  FileText,
  Bell,
  Settings,
  Search,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { AppShell, ThemeToggle } from "@/components/app-shell";
import { ShopHealthPanel } from "@/components/shop-health-panel";
import { SaleReceiptDialog } from "@/components/sale-receipt-dialog";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  Input,
  KpiCard,
  SectionTitle,
  Select,
  Skeleton,
  Table,
} from "@/components/ui-kit";
import { useAuth } from "@/lib/auth";
import { GET, POST } from "@/lib/api";
import { KES, localISO, rangeForPreset, shopTodayISO } from "@/lib/format";
import { loadPrefs, prefsRefreshMs, type DashboardPrefs } from "@/lib/prefs";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/")({
  component: Dashboard,
});

function HealthRing({ score, overall }: { score: number; overall: string }) {
  const color =
    overall === "healthy" ? "stroke-ok" : overall === "warn" ? "stroke-warn" : "stroke-err";
  return (
    <Link to="/health" className="relative h-16 w-16 shrink-0 block" title="Open System Health">
      <svg className="h-full w-full -rotate-90" viewBox="0 0 100 100">
        <circle cx="50" cy="50" r="40" fill="none" className="stroke-border" strokeWidth="10" />
        <circle
          cx="50"
          cy="50"
          r="40"
          fill="none"
          className={color}
          strokeWidth="10"
          strokeLinecap="round"
          strokeDasharray={`${(score / 100) * 251} 251`}
        />
      </svg>
      <span className="absolute inset-0 grid place-items-center text-sm font-extrabold text-text tabular-nums">
        {score}
      </span>
    </Link>
  );
}

function ChartTooltip({ active, payload, label }: any) {
  if (!active || !payload?.length) return null;
  return (
    <div className="rounded-lg border border-border bg-card px-3 py-2 shadow-md text-xs">
      <div className="text-text2 mb-1">{label}</div>
      {payload.map((p: any) => (
        <div key={p.dataKey} className="font-semibold text-gold tabular-nums">
          {KES(p.value)}
        </div>
      ))}
    </div>
  );
}

function can(perms: string[], ...need: string[]) {
  if (!perms.length) return true; // admin payloads may omit; UI still gated by API
  return need.some((n) => perms.includes(n));
}

function Dashboard() {
  const { user } = useAuth();
  const queryClient = useQueryClient();
  const [voidFor, setVoidFor] = useState<any>(null);
  const [openSaleId, setOpenSaleId] = useState<number | null>(null);
  const [voidReason, setVoidReason] = useState("");
  const [voidMsg, setVoidMsg] = useState("");
  const [prefs, setPrefs] = useState<DashboardPrefs>(() => loadPrefs());
  useEffect(() => {
    const onChange = (e: Event) => {
      const detail = (e as CustomEvent<DashboardPrefs>).detail;
      if (detail) setPrefs(detail);
      else setPrefs(loadPrefs());
    };
    window.addEventListener("mbt-prefs-changed", onChange);
    return () => window.removeEventListener("mbt-prefs-changed", onChange);
  }, []);

  const refreshMs = prefsRefreshMs(prefs);
  const today = new Date().toLocaleDateString("en-GB", {
    weekday: "long",
    day: "numeric",
    month: "long",
    year: "numeric",
  });
  const [weekday, ...rest] = today.split(" ");
  const name = user?.full_name || user?.username || "Staff";
  const [preset, setPreset] = useState("Today");
  const [customStart, setCustomStart] = useState(localISO());
  const [customEnd, setCustomEnd] = useState(localISO());
  const roleEarly = String(user?.role || "").toLowerCase();
  const cashierDay = roleEarly === "cashier";
  const grantedBusinessDay = Array.isArray(user?.effective_permissions)
    && user.effective_permissions.map(String).includes("sales.business_day");
  const lockedToToday = cashierDay && !grantedBusinessDay;
  const range = useMemo(() => {
    if (cashierDay) {
      if (preset === "Choose a day") return { start: customStart, end: customStart };
      return { start: shopTodayISO(), end: shopTodayISO() };
    }
    if (preset === "Choose a day") return { start: customStart, end: customStart };
    if (preset === "Custom") {
      const end = customEnd < customStart ? customStart : customEnd;
      return { start: customStart, end };
    }
    return rangeForPreset(preset);
  }, [cashierDay, preset, customStart, customEnd]);
  const d = range.start;
  const rangeEnd = range.end;
  const rangeLabel = d === rangeEnd ? d : `${d} to ${rangeEnd}`;
  const role = String(user?.role || "").toLowerCase();
  const isAdmin = ["admin", "superadmin", "manager"].includes(role);
  const heldActions = Array.isArray(user?.effective_permissions) ? user.effective_permissions.map(String) : null;
  const canRequestVoid = heldActions ? heldActions.includes("sales.request_void") : ["cashier", "manager", "admin"].includes(role);

  const summaryQ = useQuery({
    queryKey: ["reports-summary", d, rangeEnd],
    queryFn: async () => {
      const data = await GET<any>("/reports/summary", { start: d, end: rangeEnd });
      if (!data || data.error) throw new Error(data?.error || "Could not load this period");
      return data;
    },
    refetchInterval: refreshMs,
  });
  const ccQ = useQuery({
    queryKey: ["cc-summary"],
    queryFn: async () => {
      const data = await GET<any>("/command-center/summary");
      if (!data || data.error) throw new Error(data?.error || "Could not load shop status");
      return data;
    },
    refetchInterval: refreshMs,
  });
  const productsQ = useQuery({
    queryKey: ["products"],
    queryFn: () => GET<any>("/products"),
    refetchInterval: refreshMs * 1.5,
  });
  const salesQ = useQuery({
    queryKey: ["sales-range", d, rangeEnd],
    queryFn: async () => {
      const data = await GET<any>("/sales", { start: d, end: rangeEnd });
      if (!data || (data as { error?: string }).error) {
        throw new Error((data as { error?: string })?.error || "Could not load sales");
      }
      return data;
    },
    refetchInterval: refreshMs,
  });
  const voidSale = useMutation({
    mutationFn: async () => {
      const reason = voidReason.trim();
      if (!reason) throw new Error("Enter a reason before requesting this void.");
      const res = await POST<any>(`/sales/${voidFor.id}/void`, { reason });
      if (!res || res.error) throw new Error(res?.message || res?.error || "The void request was not sent.");
      return res;
    },
    onSuccess: async () => {
      setVoidMsg(voidFor?.receipt_number
        ? `${voidFor.receipt_number} was sent for approval. The sale is still completed.`
        : "The void request was sent. The sale is still completed.");
      setVoidFor(null);
      setVoidReason("");
      await queryClient.invalidateQueries({ queryKey: ["sales-range"] });
      await queryClient.invalidateQueries({ queryKey: ["approvals"] });
    },
    onError: (err: Error) => setVoidMsg(err.message || "The void request was not sent."),
  });
  const canManage = ["manager", "admin", "superadmin"].includes(role);
  const canHealth = ["admin", "superadmin"].includes(role);
  const insightsQ = useQuery({
    queryKey: ["ai-insights-dash"],
    queryFn: () => GET<any>("/ai/insights"),
    enabled: canManage,
    refetchInterval: Math.max(refreshMs, 90_000),
  });
  const healthQ = useQuery({
    queryKey: ["health-detail-dash"],
    queryFn: () => GET<any>("/health/detail"),
    enabled: canHealth,
    refetchInterval: refreshMs,
  });
  const notifQ = useQuery({
    queryKey: ["notifications-dash"],
    queryFn: () => GET<any>("/notifications", { limit: "8" }),
    enabled: canManage && prefs.notificationsEnabled,
    refetchInterval: prefs.notificationsEnabled ? refreshMs : false,
  });
  const liveQ = useQuery({
    queryKey: ["live-dash"],
    queryFn: () => GET<any>("/live"),
    enabled: canManage,
    refetchInterval: refreshMs,
  });
  const syncQ = useQuery({
    queryKey: ["sync-status"],
    queryFn: () => GET<any>("/sync/status"),
    refetchInterval: refreshMs,
  });

  const wrap = summaryQ.data || {};
  const s = wrap.summary || wrap;
  const cc = ccQ.data || {};
  const perms: string[] = Array.isArray(cc.permissions) ? cc.permissions : [];
  const products = Array.isArray(productsQ.data)
    ? productsQ.data
    : productsQ.data?.products || [];
  const sales = Array.isArray(salesQ.data) ? salesQ.data : salesQ.data?.sales || [];
  const finance = wrap.finance || {};
  const lowFromProducts = products.filter((p: any) => {
    const stock = Number(p.stock || 0);
    const min = Number(p.min_stock || 0);
    return stock > 0 && min > 0 && stock <= min;
  }).length;
  const lowStock = Number(finance.low_stock ?? lowFromProducts);
  const outOfStock = Number(
    finance.out_of_stock ??
      products.filter((p: any) => Number(p.stock || 0) <= 0).length,
  );
  const uncostedLines = Number(finance.uncosted_lines ?? s.uncosted_lines ?? 0);

  const actions = Array.isArray(user?.effective_permissions) ? user.effective_permissions.map(String) : null;
  const canFinance = actions
    ? actions.includes("reports.view_all") || actions.includes("accounting.view")
    : ["viewer", "manager", "admin", "superadmin"].includes(role);
  const revenue = Number(finance.total_sales ?? s.total_revenue ?? 0);
  const paidSales = Number(finance.paid_sales ?? s.paid_sales ?? 0);
  const grossProfit = Number(finance.gross_profit ?? s.gross_profit ?? 0);
  const realized = Number(finance.realized_gross_profit ?? s.realized_gross_profit ?? 0);
  const unrealized = Number(finance.unrealized_gross_profit ?? s.unrealized_gross_profit ?? 0);
  const newCredit = Number(finance.new_credit ?? s.new_credit ?? 0);
  const collected = Number(finance.total_collected ?? s.collected_revenue ?? 0);
  const repayments = Number(finance.debt_repayments ?? s.debt_repayments ?? 0);
  const outstanding = Number(finance.outstanding_debt ?? s.outstanding_debt ?? 0);
  const inventoryCost = Number(finance.inventory_cost_value ?? 0);
  const operatingExpenses = finance.expenses == null ? null : Number(finance.expenses);
  const netResult = finance.net_operating_result;
  const txns = Number(s.total_transactions ?? sales.length ?? 0);
  const avgSale = Number(s.avg_transaction ?? 0);
  const discounts = Number(s.total_discounts ?? 0);
  const tax = Number(s.total_tax ?? 0);
  const expenses = Number(cc.expenses ?? 0);
  const showInventoryValue = (actions ? actions.includes("inventory.view_cost") : ["manager", "admin", "superadmin"].includes(role)) && cc.inventory_value != null;
  const debts = Number(cc.outstanding_debts ?? 0);
  const cashFlow = revenue;
  const payRows = Array.isArray(wrap.by_payment) ? wrap.by_payment : [];
  const payOf = (names: string[]) =>
    payRows
      .filter((p: any) => names.includes(String(p.payment_method || "").toLowerCase().replace(/\s+/g, "")))
      .reduce((sum: number, p: any) => sum + Number(p.total || 0), 0);
  const hasTenderRollup = s.cash_collected != null || s.mpesa_collected != null;
  const cashCollected = hasTenderRollup ? Number(s.cash_collected || 0) : payOf(["cash"]);
  const mpesaCollected = hasTenderRollup ? Number(s.mpesa_collected || 0) : payOf(["mpesa", "m-pesa"]);
  const cash = finance.cash_on_hand != null ? Number(finance.cash_on_hand) : cashCollected;
  const mpesa = finance.mpesa_on_hand != null ? Number(finance.mpesa_on_hand) : mpesaCollected;
  const bank = hasTenderRollup
    ? Number(s.card_collected || 0) + Number(s.bank_collected || 0)
    : payOf(["bank", "card", "bank/card"]);
  const businessHealth = Number(cc.business_health ?? healthQ.data?.score ?? 0);
  const topProducts = Array.isArray(wrap.top_products) && wrap.top_products.length
    ? wrap.top_products
    : Array.isArray(cc.top_products)
      ? cc.top_products
      : [];
  const topCategories = Array.isArray(cc.top_categories) ? cc.top_categories : [];
  const bak = liveQ.data?.backup || {};
  const syncPending = Number(syncQ.data?.pending_upload ?? 0);
  const syncFailed = Number(syncQ.data?.failed ?? 0);
  const liveOffline = liveQ.isError || (!liveQ.isLoading && !liveQ.data);
  const bakLabel = liveOffline
    ? "OFFLINE"
    : String(bak.status || "—").toUpperCase();
  const bakTone = liveOffline
    ? "warn"
    : bak.status === "ok"
      ? "ok"
      : bak.status === "error"
        ? "err"
        : "warn";

  const healthScore = healthQ.data?.score != null ? Number(healthQ.data.score) : businessHealth;
  const healthOverall =
    healthQ.data?.overall ||
    (healthQ.isLoading
      ? "…"
      : businessHealth >= 70
        ? "healthy"
        : businessHealth >= 45
          ? "warn"
          : "err");
  const insights = insightsQ.data || {};
  const activity = Array.isArray(notifQ.data?.notifications)
    ? notifQ.data.notifications
    : [];

  const peakCashier = useMemo(() => {
    const list = Array.isArray(liveQ.data?.cashiers) ? liveQ.data.cashiers : [];
    return list[0] || null;
  }, [liveQ.data]);

  const hourly = useMemo((): { hour: string; total: number }[] => {
    const raw = Array.isArray(wrap.hourly) ? wrap.hourly : [];
    if (raw.length) {
      return raw.map((h: { hour?: string | number; label?: string; total?: number }) => ({
        hour: `${String(h.hour ?? h.label ?? "").padStart(2, "0")}:00`,
        total: Number(h.total || 0),
      }));
    }
    const buckets: Record<number, number> = {};
    for (let i = 0; i < 24; i++) buckets[i] = 0;
    for (const row of sales) {
      const t = row.created_at || row.sold_at || row.timestamp;
      if (!t) continue;
      const hr = new Date(t).getHours();
      if (!Number.isNaN(hr)) buckets[hr] += Number(row.total || 0);
    }
    const entries = Object.entries(buckets)
      .map(([h, total]) => ({ hour: `${String(h).padStart(2, "0")}:00`, total }))
      .filter((e) => e.total > 0);
    return entries.length
      ? entries
      : Object.entries(buckets)
          .slice(8, 20)
          .map(([h, total]) => ({ hour: `${String(h).padStart(2, "0")}:00`, total }));
  }, [wrap.hourly, sales]);

  const byPayment = useMemo(() => {
    const summary = wrap.summary || {};
    if (summary.cash_collected != null || summary.mpesa_collected != null) {
      return [
        ["Cash", summary.cash_collected],
        ["M-Pesa", summary.mpesa_collected],
        ["Card", summary.card_collected],
        ["Bank", summary.bank_collected],
        ["Other", summary.other_collected],
      ]
        .map(([name, total]) => ({ name: String(name), total: Number(total || 0) }))
        .filter((row) => row.total > 0.009);
    }
    const raw = Array.isArray(wrap.by_payment)
      ? wrap.by_payment
      : Array.isArray(cc.by_payment)
        ? cc.by_payment
        : [];
    const map: Record<string, number> = {};
    const order: string[] = [];
    const pretty = (rawName: string) => {
      const key = rawName.toLowerCase().replace(/\s+/g, "");
      if (key === "mpesa" || key === "m-pesa") return "M-Pesa";
      return rawName.replace(/\b\w/g, (c) => c.toUpperCase());
    };
    const ingest = (name: string, total: number) => {
      if (total <= 0.009) return;
      const label = pretty(String(name || "Other").trim() || "Other");
      if (!(label in map)) {
        map[label] = 0;
        order.push(label);
      }
      map[label] += total;
    };
    if (raw.length) {
      for (const p of raw as any[]) {
        ingest(String(p.method || p.payment_method || p.name || "Other"), Number(p.total || 0));
      }
    } else {
      for (const row of sales) {
        ingest(String(row.payment_method || "Cash"), Number(row.total || 0));
      }
    }
    return order.map((name) => ({ name, total: map[name] }));
  }, [cc.by_payment, wrap.by_payment, wrap.summary, sales]);

  const peakHour = useMemo(() => {
    if (!hourly.length) return null;
    return hourly.reduce((a, b) => (b.total > a.total ? b : a), hourly[0]);
  }, [hourly]);

  const loading = summaryQ.isLoading && ccQ.isLoading;
  const dense = prefs.tableDensity === "compact" || prefs.layout === "dense";

  const quickActions = [
    { to: "/pos", label: "New Sale", icon: Plus, need: ["sales", "dashboard"], show: actions ? actions.includes("sales.create") : role !== "viewer" },
    { to: "/inventory", label: "Inventory", icon: Package, need: ["inventory"], show: true },
    { to: "/debt", label: "Debts", icon: Landmark, need: ["debt"], show: true },
    { to: "/reports", label: "Reports", icon: FileText, need: ["reports"], show: actions ? actions.includes("reports.view_all") : role !== "cashier" },
    { to: "/backup", label: "Backup", icon: HardDrive, need: ["backup", "settings"], show: canHealth },
    { to: "/notifications", label: "Alerts", icon: Bell, need: ["dashboard"], show: canManage },
    { to: "/health", label: "Health", icon: HeartPulse, need: ["dashboard"], show: canHealth },
    { to: "/settings", label: "Settings", icon: Settings, need: ["settings"], show: isAdmin },
    { to: "/live", label: "Refresh Live", icon: RefreshCw, need: ["dashboard"], show: canManage },
  ].filter((a) => a.show && (isAdmin || can(perms, ...a.need)));

  return (
    <AppShell title="Dashboard">
      {canManage ? <ShopHealthPanel /> : null}
      <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-3 mb-5">
        <div className="min-w-0">
          <div className="text-xs text-text2">
            <span className="text-gold font-semibold">{weekday}</span>{" "}
            <span className="mx-1 text-muted-fg">·</span>
            <span>{rest.join(" ")}</span>
          </div>
          <h2 className="text-display text-text mt-1">How is business for {rangeLabel}?</h2>
          {summaryQ.isError ? (
            <div className="mt-2 rounded-lg border border-err/40 bg-err/10 px-3 py-2 text-sm text-err">
              Could not load sales for {rangeLabel}. {summaryQ.error instanceof Error ? summaryQ.error.message : "Refresh and sign in again."}
            </div>
          ) : null}
          <div className="text-sm text-text2 mt-0.5">
            Welcome back, {name} · Live Dashboard · refreshes every {prefs.refreshIntervalSec}s
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <label className="block text-xs font-semibold text-text2">
            Period
            <Select
              value={preset}
              onChange={(e) => setPreset(e.target.value)}
              className="mt-1 min-h-[44px] min-w-[160px]"
            >
              {(cashierDay
                ? ["Today", "Choose a day"]
                : ["Today", "Yesterday", "Choose a day", "This Week", "This Month", "Last Month", "Custom"]
              ).map((p) => (
                <option key={p}>{p}</option>
              ))}
            </Select>
          </label>
          {(preset === "Choose a day" || (!cashierDay && preset === "Custom")) ? (
            <label className="block text-xs font-semibold text-text2">
              {preset === "Choose a day" ? "Day" : "From"}
              <Input type="date" value={customStart} onChange={(e) => setCustomStart(e.target.value)} className="mt-1 min-h-[44px]" />
            </label>
          ) : null}
          {!cashierDay && preset === "Custom" ? (
            <label className="block text-xs font-semibold text-text2">
              To
              <Input type="date" value={customEnd} onChange={(e) => setCustomEnd(e.target.value)} className="mt-1 min-h-[44px]" />
            </label>
          ) : null}
          {prefs.widgets.health ? (
            <div className="flex items-center gap-2.5 rounded-xl border border-border bg-card px-3 py-2 shadow-card">
              <HealthRing
                score={healthScore}
                overall={healthOverall}
              />
              <div className="leading-tight">
                <div className="text-eyebrow">System</div>
                <div className="text-sm font-semibold text-text capitalize">{healthOverall}</div>
                <div className="text-[11px] text-text2">
                  Health score <span className="text-gold font-semibold">{healthScore}</span>
                </div>
              </div>
            </div>
          ) : null}
          <ThemeToggle />
          {role !== "viewer" ? (
            <Link to="/pos">
              <Button variant="primary" size="touch">
                <Plus className="h-4 w-4" /> New Sale
              </Button>
            </Link>
          ) : null}
        </div>
      </div>

      {/* Attention strip */}
      <div className="flex flex-wrap gap-2 mb-4">
        {ccQ.isError ? (
          <Badge tone="err">Could not load shop status</Badge>
        ) : lowStock > 0 ? (
          <Link to="/inventory">
            <Badge tone="warn">{lowStock} low stock — needs attention</Badge>
          </Link>
        ) : outOfStock > 0 ? (
          <Link to="/inventory">
            <Badge tone="warn">{outOfStock} out of stock</Badge>
          </Link>
        ) : (
          <Badge tone="ok">Inventory healthy</Badge>
        )}
        {canFinance ? (
          outstanding > 0 ? (
            <Link to="/debt">
              <Badge tone="warn">Customer outstanding {KES(outstanding)}</Badge>
            </Link>
          ) : (
            <Badge tone="ok">No open credit</Badge>
          )
        ) : null}
        {syncFailed > 0 ? (
          <Link to="/diagnostics">
            <Badge tone="err">{syncFailed} sync failed — open Diagnostics</Badge>
          </Link>
        ) : syncPending > 0 ? (
          <Link to="/diagnostics">
            <Badge tone="info">{syncPending} changes not sent</Badge>
          </Link>
        ) : null}
        <Badge tone={bakTone}>
          Backup {bakLabel}
        </Badge>
      </div>

      {loading ? (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 sm:gap-4 mb-6">
          {Array.from({ length: 4 }).map((_, i) => (
            <Card key={i} className="p-4 space-y-3">
              <Skeleton className="h-3 w-20" />
              <Skeleton className="h-8 w-28" />
              <Skeleton className="h-3 w-16" />
            </Card>
          ))}
        </div>
      ) : (
        <>
          <div
            className={cn(
              "grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-3 mb-3",
              dense ? "sm:gap-3" : "sm:gap-4",
            )}
          >
            <KpiCard
              label={canFinance ? "Total sales" : "Shop sales"}
              value={KES(revenue)}
              sub={canFinance
                ? `Including credit sales · ${txns} receipts · ${rangeLabel}`
                : `${txns} shop receipt${txns === 1 ? "" : "s"} · all cashiers`}
              accent="gold"
              icon={<ShoppingCart className="h-5 w-5" />}
            />
            {canFinance ? (
              <KpiCard
                label="Paid sales"
                value={KES(paidSales)}
                sub="Paid against these sales. Unpaid credit is excluded."
                accent="ok"
                icon={<DollarSign className="h-5 w-5" />}
              />
            ) : null}
            {canFinance ? (
              <KpiCard
                label={uncostedLines > 0 ? "Verified gross profit" : "Gross profit"}
                value={KES(grossProfit)}
                sub={finance.profit_note || "Net sales less the cost recorded on the sale."}
                accent="info"
                icon={<LineChart className="h-5 w-5" />}
              />
            ) : null}
            {canFinance ? (
              <KpiCard
                label="Customer outstanding"
                value={KES(outstanding)}
                sub="Money customers owe the shop. Not supplier bills."
                accent={outstanding > 0 ? "warn" : "ok"}
                icon={<Landmark className="h-5 w-5" />}
              />
            ) : (
              <KpiCard
                label="Low stock"
                value={String(lowStock)}
                sub="Products at or below the minimum"
                accent={lowStock ? "warn" : "ok"}
                icon={<AlertTriangle className="h-5 w-5" />}
              />
            )}
          </div>

          {canFinance ? (
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 mb-3">
            <KpiCard label="Realized gross profit" value={KES(realized)} sub="Profit on the paid portion. Not cash profit." accent="ok" icon={<TrendingUp className="h-5 w-5" />} />
            <KpiCard label="Unrealized gross profit" value={KES(unrealized)} sub="Profit on unpaid credit. It has not been collected." accent="warn" icon={<LineChart className="h-5 w-5" />} />
            <KpiCard label="New credit" value={KES(newCredit)} sub="Unpaid portion of sales in this period." accent="gold" icon={<Landmark className="h-5 w-5" />} />
            <KpiCard label="Money collected" value={KES(collected)} sub={`Includes debt repayments ${KES(repayments)}. Not sales.`} accent="ok" icon={<Banknote className="h-5 w-5" />} />
          </div>
          ) : null}

          {canFinance ? (
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 mb-3">
            <Link to="/debt">
              <KpiCard label="Supplier outstanding" value={KES(Number(finance.supplier_outstanding || 0))} sub="Money the shop owes suppliers." accent={Number(finance.supplier_outstanding || 0) > 0 ? "warn" : "ok"} icon={<Landmark className="h-5 w-5" />} />
            </Link>
            <KpiCard label="Supplier invoices" value={KES(Number(finance.supplier_invoiced || 0))} sub="Deliveries recorded in this period. Not sales." accent="info" icon={<ShoppingCart className="h-5 w-5" />} />
            <KpiCard label="Supplier payments" value={KES(Number(finance.supplier_paid || 0))} sub="Paid to suppliers in this period. Not collections." accent="ok" icon={<Banknote className="h-5 w-5" />} />
            <Link to="/debt">
              <KpiCard label="Overdue supplier invoices" value={KES(Number(finance.supplier_overdue || 0))} sub="Outstanding past the due date." accent={Number(finance.supplier_overdue || 0) > 0 ? "warn" : "ok"} icon={<AlertTriangle className="h-5 w-5" />} />
            </Link>
          </div>
          ) : null}

          {canFinance ? (
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 mb-3">
            <KpiCard
              label="Cash"
              value={KES(cash)}
              sub="Ledger cash after supplier payments and expenses"
              accent="ok"
              icon={<Banknote className="h-5 w-5" />}
            />
            <KpiCard
              label="M-Pesa"
              value={KES(mpesa)}
              sub="Ledger M-Pesa after expenses paid from M-Pesa"
              accent="gold"
              icon={<Smartphone className="h-5 w-5" />}
            />
            <KpiCard
              label="Bank / Card"
              value={KES(bank)}
              sub={rangeLabel}
              accent="info"
              icon={<Building2 className="h-5 w-5" />}
            />
          </div>
          ) : null}

          {canFinance ? (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 mb-5">
            <KpiCard
              label="Operating expenses"
              value={operatingExpenses == null ? "—" : KES(operatingExpenses)}
              sub={rangeLabel}
              accent="warn"
              icon={<Wallet className="h-5 w-5" />}
            />
            <KpiCard
              label="Net operating result"
              value={netResult == null ? "—" : KES(Number(netResult))}
              sub={netResult == null ? "Shown when every sale has a recorded cost." : "Gross profit less operating expenses."}
              accent="info"
              icon={<TrendingUp className="h-5 w-5" />}
            />
            <KpiCard
              label="Inventory cost"
              value={KES(inventoryCost)}
              sub={`${finance.product_count ?? products.length} products · cost, not selling price`}
              accent="info"
              icon={<Package className="h-5 w-5" />}
            />
            <KpiCard
              label="Low stock"
              value={String(finance.low_stock ?? lowStock)}
              sub={`${finance.out_of_stock ?? 0} out of stock`}
              accent={lowStock ? "warn" : "ok"}
              icon={<AlertTriangle className="h-5 w-5" />}
            />
          </div>
          ) : null}
        </>
      )}

      {prefs.widgets.quickActions ? (
        <Card className="p-3 sm:p-4 mb-4">
          <SectionTitle>Quick actions</SectionTitle>
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-2">
            {quickActions.map((a) => {
              const Icon = a.icon;
              return (
                <Link
                  key={a.to + a.label}
                  to={a.to}
                  className="min-h-[48px] inline-flex items-center justify-center gap-2 rounded-lg border border-border bg-panel/60 px-3 py-2.5 text-sm font-semibold text-text hover:bg-hover hover:border-gold/40 transition-ui"
                >
                  <Icon className="h-4 w-4 text-gold shrink-0" />
                  <span className="truncate">{a.label}</span>
                </Link>
              );
            })}
          </div>
        </Card>
      ) : null}

      {prefs.showCharts ? (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-4 mb-4">
          <Card className="p-4 lg:col-span-2">
            <SectionTitle
              action={
                <span className="text-xs text-text2">
                  {peakHour ? `Peak ${peakHour.hour}` : "Today · hourly"}
                </span>
              }
            >
              Revenue pulse
            </SectionTitle>
            <div className="h-[200px] w-full mt-1">
              {hourly.some((h) => h.total > 0) ? (
                <ResponsiveContainer width="100%" height="100%">
                  <AreaChart data={hourly} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
                    <defs>
                      <linearGradient id="mbtGoldFill" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="0%" stopColor="var(--gold)" stopOpacity={0.35} />
                        <stop offset="100%" stopColor="var(--gold)" stopOpacity={0} />
                      </linearGradient>
                    </defs>
                    <CartesianGrid stroke="var(--border)" strokeDasharray="3 3" vertical={false} />
                    <XAxis
                      dataKey="hour"
                      tick={{ fill: "var(--text2)", fontSize: 11 }}
                      axisLine={false}
                      tickLine={false}
                      interval="preserveStartEnd"
                    />
                    <YAxis
                      tick={{ fill: "var(--text2)", fontSize: 11 }}
                      axisLine={false}
                      tickLine={false}
                      width={48}
                      tickFormatter={(v) => (v >= 1000 ? `${(v / 1000).toFixed(0)}k` : String(v))}
                    />
                    <Tooltip content={<ChartTooltip />} />
                    <Area
                      type="monotone"
                      dataKey="total"
                      stroke="var(--gold)"
                      strokeWidth={2}
                      fill="url(#mbtGoldFill)"
                    />
                  </AreaChart>
                </ResponsiveContainer>
              ) : (
                <EmptyState
                  icon={<BarChart3 className="h-6 w-6" />}
                  title="No hourly data yet"
                  description="Sales today will populate this chart."
                  className="py-8"
                />
              )}
            </div>
          </Card>

          {canFinance && prefs.widgets.paymentMix ? (
            <Card className="p-4">
              <SectionTitle>By payment</SectionTitle>
              <div className="h-[200px] w-full mt-1">
                {byPayment.length > 0 ? (
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart data={byPayment} margin={{ top: 8, right: 4, left: 0, bottom: 0 }}>
                      <CartesianGrid stroke="var(--border)" strokeDasharray="3 3" vertical={false} />
                      <XAxis
                        dataKey="name"
                        tick={{ fill: "var(--text2)", fontSize: 11 }}
                        axisLine={false}
                        tickLine={false}
                      />
                      <YAxis hide />
                      <Tooltip content={<ChartTooltip />} />
                      <Bar dataKey="total" fill="var(--gold)" radius={[6, 6, 0, 0]} />
                    </BarChart>
                  </ResponsiveContainer>
                ) : (
                  <EmptyState title="No payments yet" className="py-8" />
                )}
              </div>
            </Card>
          ) : null}
        </div>
      ) : null}

      {prefs.showWidgets ? (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4 mb-4">
          {canFinance && prefs.widgets.bestSellers ? (
            <Card className="p-4">
              <SectionTitle>Best sellers · {rangeLabel}</SectionTitle>
              {topProducts.length === 0 ? (
                <p className="text-sm text-text2 py-3">No product sales for {rangeLabel}.</p>
              ) : (
                <ul className="space-y-2">
                  {topProducts.slice(0, 6).map((p: any, i: number) => (
                    <li
                      key={p.name || i}
                      className="flex items-center justify-between gap-2 py-1.5 border-b border-border/40 last:border-0"
                    >
                      <span className="text-sm font-medium text-text truncate">
                        {i + 1}. {p.name || p.product_name}
                      </span>
                      <span className="text-xs text-text2 tabular-nums shrink-0">
                        {p.qty || p.qty_sold || 0} ·{" "}
                        <span className="text-gold font-semibold">{KES(p.revenue)}</span>
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          ) : null}

          {canFinance && prefs.widgets.topCategories ? (
            <Card className="p-4">
              <SectionTitle>Top categories</SectionTitle>
              {topCategories.length === 0 ? (
                <p className="text-sm text-text2 py-3">No category mix yet today.</p>
              ) : (
                <ul className="space-y-2">
                  {topCategories.slice(0, 6).map((c: any, i: number) => (
                    <li
                      key={c.name || i}
                      className="flex items-center justify-between gap-2 py-1.5 border-b border-border/40 last:border-0"
                    >
                      <span className="text-sm font-medium text-text truncate">{c.name}</span>
                      <span className="text-gold font-semibold text-sm tabular-nums">
                        {KES(c.revenue)}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          ) : null}

          <Card className="p-4 border-gold/20 bg-gradient-to-b from-gold/[0.06] to-card">
            <SectionTitle
              action={
                <Link to="/ai" className="text-sm text-gold font-semibold inline-flex items-center gap-1">
                  <Sparkles className="h-3.5 w-3.5" /> AI
                </Link>
              }
            >
              Insights
            </SectionTitle>
            <p className="text-sm text-text mb-3 leading-relaxed">
              {insights.summary || "Loading insights from live SQLite…"}
            </p>
            <ul className="space-y-1.5 mb-3">
              {(insights.alerts || insights.recommendations || [])
                .slice(0, 4)
                .map((line: string, i: number) => (
                  <li
                    key={i}
                    className="text-xs text-text2 pl-2.5 border-l-2 border-gold/40 leading-snug"
                  >
                    {line}
                  </li>
                ))}
            </ul>
            <div className="text-[11px] text-text2 space-y-1">
              {peakCashier ? (
                <div className="flex items-center gap-1.5">
                  <Users className="h-3.5 w-3.5 text-gold" />
                  Top cashier:{" "}
                  <strong className="text-text">{peakCashier.name}</strong> (
                  {KES(peakCashier.revenue)})
                </div>
              ) : null}
              {peakHour ? (
                <div className="flex items-center gap-1.5">
                  <Activity className="h-3.5 w-3.5 text-gold" />
                  Peak hour: <strong className="text-text">{peakHour.hour}</strong>
                </div>
              ) : null}
            </div>
          </Card>
        </div>
      ) : null}

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4 mb-4">
        <Card className="lg:col-span-2 overflow-hidden">
          <div className="p-4 border-b border-border">
            <SectionTitle
              action={
                lockedToToday ? null : (
                <Link to="/reports" className="text-sm text-gold font-semibold">
                  Reports
                </Link>
                )
              }
            >
              {cashierDay ? `Your receipts · ${sales.length}` : `Sales · ${rangeLabel}`}
            </SectionTitle>
          </div>
          {cashierDay ? (
            <p className="px-4 pt-3 text-xs text-text2">
              {sales.length} receipt{sales.length === 1 ? "" : "s"} for this login.
              The shop sold {KES(revenue)} across {txns} receipt{txns === 1 ? "" : "s"}.
            </p>
          ) : null}
          {voidFor ? (
            <div className="mx-4 mt-3 rounded-lg border border-err/40 bg-err/10 p-3">
              <div className="text-sm font-semibold text-text">
                Request void {voidFor.receipt_number || voidFor.id}
              </div>
              <p className="mt-1 text-xs text-text2">
                This sends the sale to Approvals. It stays completed until a manager approves it with the Super-Admin PIN.
              </p>
              <Input
                value={voidReason}
                onChange={(e) => setVoidReason(e.target.value)}
                placeholder="Reason"
                className="mt-2"
              />
              {voidMsg ? <div className="mt-2 text-sm text-err">{voidMsg}</div> : null}
              <div className="mt-2 flex gap-2">
                <Button
                  variant="primary"
                  size="touch"
                  disabled={voidSale.isPending}
                  onClick={() => voidSale.mutate()}
                >
                  {voidSale.isPending ? "Sending…" : "Send void request"}
                </Button>
                <Button variant="secondary" size="touch" onClick={() => setVoidFor(null)}>
                  Cancel
                </Button>
              </div>
            </div>
          ) : null}
          {voidMsg && !voidFor ? (
            <div className="mx-4 mt-3 rounded-lg border border-border bg-card px-3 py-2 text-sm text-text">{voidMsg}</div>
          ) : null}
          {salesQ.isError ? (
            <div className="px-4 py-3 text-sm text-err">
              {salesQ.error instanceof Error ? salesQ.error.message : "Could not load the sales list."}
            </div>
          ) : null}
          {sales.length === 0 && !salesQ.isError ? (
            <EmptyState
              icon={<BarChart3 className="h-6 w-6" />}
              title={cashierDay ? `No receipts of yours for ${rangeLabel}` : `No sales for ${rangeLabel}`}
              description={cashierDay
                ? "This list is only your receipts. The shop total above still counts every cashier."
                : "Sales, voids, and totals on this page follow the period you picked."}
            />
          ) : (
            <>
              <div className="hidden sm:block">
                <Table head={["Receipt", "Total", "Pay", "Status", "Cashier", ""]}>
                  {sales.slice(0, 40).map((row: any) => (
                    <tr key={row.id || row.receipt_number}>
                      <td className={cn("px-4 font-mono text-text", dense ? "py-1.5" : "py-2.5")}>
                        <button
                          type="button"
                          className="font-semibold text-gold hover:underline"
                          onClick={() => setOpenSaleId(Number(row.id))}
                        >
                          {row.receipt_number || row.id}
                        </button>
                      </td>
                      <td
                        className={cn(
                          "px-4 tabular-nums font-semibold text-gold",
                          dense ? "py-1.5" : "py-2.5",
                        )}
                      >
                        {KES(row.total)}
                      </td>
                      <td className={cn("px-4 text-text2", dense ? "py-1.5" : "py-2.5")}>
                        {String(row.payment_method || "—")}
                      </td>
                      <td className={cn("px-4 text-text2", dense ? "py-1.5" : "py-2.5")}>
                        {String(row.status || "completed")}
                      </td>
                      <td className={cn("px-4 text-text2", dense ? "py-1.5" : "py-2.5")}>
                        {String(row.cashier_name || "—")}
                      </td>
                      <td className={cn("px-4 text-right", dense ? "py-1.5" : "py-2.5")}>
                        {role === "superadmin" && String(row.status || "completed").toLowerCase() !== "voided" ? (
                          <button
                            type="button"
                            className="text-xs font-semibold text-err hover:underline"
                            onClick={() => setOpenSaleId(Number(row.id))}
                          >
                            Void receipt
                          </button>
                        ) : canRequestVoid && String(row.status || "completed").toLowerCase() !== "voided" ? (
                          <button
                            type="button"
                            className="text-xs font-semibold text-err hover:underline"
                            onClick={(e) => {
                              e.stopPropagation();
                              setVoidFor(row);
                              setVoidReason("");
                              setVoidMsg("");
                            }}
                          >
                            Request void
                          </button>
                        ) : null}
                      </td>
                    </tr>
                  ))}
                </Table>
              </div>
              <div className="sm:hidden divide-y divide-border">
                {sales.slice(0, 6).map((row: any) => (
                  <button
                    type="button"
                    key={row.id || row.receipt_number}
                    className="block w-full px-4 py-3 text-left"
                    onClick={() => setOpenSaleId(Number(row.id))}
                  >
                    <div className="flex justify-between gap-2">
                      <span className="font-mono text-sm font-semibold text-gold">
                        {row.receipt_number || row.id}
                      </span>
                      <span className="font-bold text-gold tabular-nums">{KES(row.total)}</span>
                    </div>
                    <div className="text-xs text-text2 mt-0.5">
                      {row.payment_method || "—"} · {row.status || "completed"} · {row.cashier_name || "—"}
                    </div>
                  </button>
                ))}
              </div>
            </>
          )}
        </Card>
        <SaleReceiptDialog saleId={openSaleId} onClose={() => setOpenSaleId(null)} />

        {prefs.widgets.activity ? (
          <Card className="p-4">
            <SectionTitle
              action={
                <Link to="/notifications" className="text-sm text-gold font-semibold">
                  All
                </Link>
              }
            >
              Recent Activity
            </SectionTitle>
            {activity.length === 0 ? (
              <div className="flex items-center gap-2 text-sm text-text2 py-4">
                <Activity className="h-4 w-4 text-gold" /> No recent events
              </div>
            ) : (
              <ul className="space-y-2">
                {activity.slice(0, 6).map((n: any) => (
                  <li
                    key={n.id}
                    className="flex items-start justify-between gap-2 py-1.5 border-b border-border/40 last:border-0"
                  >
                    <div className="min-w-0">
                      <div className="text-sm font-medium text-text truncate">{n.title}</div>
                      <div className="text-[11px] text-text2 truncate">{n.body}</div>
                    </div>
                    <Badge tone={n.severity === "warn" || n.severity === "err" ? "warn" : "muted"}>
                      {n.type}
                    </Badge>
                  </li>
                ))}
              </ul>
            )}
            <div className="mt-4 flex flex-wrap gap-2">
              <Link to="/live">
                <Button variant="secondary" size="touch">
                  <Activity className="h-4 w-4" /> Live
                </Button>
              </Link>
              <button
                type="button"
                className="md:hidden min-h-[44px] inline-flex items-center gap-2 rounded-lg border border-border bg-card px-3 text-sm font-semibold"
                onClick={() => window.dispatchEvent(new CustomEvent("mbt-open-search"))}
              >
                <Search className="h-4 w-4 text-gold" /> Search
              </button>
            </div>
          </Card>
        ) : null}
      </div>
    </AppShell>
  );
}
