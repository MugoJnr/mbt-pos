import { toast } from "sonner";
import { Link, useLocation, useNavigate } from "@tanstack/react-router";
import {
  LayoutDashboard,
  ShoppingCart,
  Package,
  Banknote,
  BarChart3,
  NotebookPen,
  Users,
  Settings,
  ShieldCheck,
  KeyRound,
  Wrench,
  Moon,
  Sun,
  RefreshCw,
  LogOut,
  Circle,
  Menu,
  X,
  Bell,
  Activity,
  ClipboardCheck,
  Inbox,
  Ban,
  CalendarClock,
  ClipboardList,
  ListChecks,
  AlertTriangle,
  Receipt,
  HeartPulse,
  HardDrive,
  GitBranch,
  Sparkles,
  MoreHorizontal,
  Search,
  PanelLeft,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useTheme } from "./theme";
import { useAuth } from "@/lib/auth";
import { GET, POST } from "@/lib/api";
import { installWheelScroll, scrollInterval } from "@/lib/wheel-scroll";
import { updateSessionCopy } from "@/lib/update-session";
import { KES } from "@/lib/format";
import { cn } from "@/lib/utils";
import { BrandLogo } from "@/components/brand/BrandLogo";
import { DashboardRefreshControl } from "@/components/dashboard-release";
import { useDocumentTitle } from "@/hooks/use-document-title";
import { LIVE_PRODUCT, pageTitle } from "@/lib/brand";

type NavItem = {
  to: string;
  label: string;
  icon: typeof LayoutDashboard;
  super?: boolean;
  group?: string;
  roles?: string[];
};

const ROUTE_TAB: Record<string, string> = {
  "/": "dashboard",
  "/requests": "sales",
  "/live": "dashboard",
  "/approvals": "dashboard",
  "/void-requests": "sales",
  "/backdating": "sales",
  "/pos": "sales",
  "/receipts": "receipts",
  "/inventory": "inventory",
  "/bulk-products": "inventory",
  "/restock": "inventory",
  "/issues": "inventory",
  "/consumption": "consumption",
  "/debt": "debt",
  "/reports": "reports",
  "/finance": "accounting",
  "/mpesa": "sales",
  "/notifications": "dashboard",
  "/health": "diagnostics",
  "/backup": "settings",
  "/branches": "settings",
  "/ai": "ai_ops",
  "/notes": "notes",
  "/users": "admin",
  "/settings": "settings",
  "/security": "security",
  "/license": "license",
  "/diagnostics": "diagnostics",
};

const ALL_TABS = [
  "dashboard", "sales", "receipts", "inventory", "consumption", "debt", "accounting",
  "reports", "notes", "settings", "admin", "license", "diagnostics", "security", "ai_ops",
];

function grantedTabs(user: { role?: string; tab_permissions?: unknown } | null): Set<string> {
  const role = String(user?.role || "").toLowerCase();
  if (role === "superadmin") return new Set(ALL_TABS);
  const raw = Array.isArray(user?.tab_permissions) ? user.tab_permissions.map(String) : [];
  const blocked = new Set(role === "cashier" || role === "viewer" ? ["security", "license", "ai_ops"] : ["security", "license"]);
  return new Set(raw.filter((tab) => !blocked.has(tab)));
}

function routeTab(path: string): string | undefined {
  if (ROUTE_TAB[path]) return ROUTE_TAB[path];
  const match = Object.keys(ROUTE_TAB)
    .filter((key) => key !== "/" && path.startsWith(key))
    .sort((a, b) => b.length - a.length)[0];
  return match ? ROUTE_TAB[match] : undefined;
}

function inventoryView(user: { effective_permissions?: unknown } | null): boolean | null {
  const actions = Array.isArray(user?.effective_permissions) ? user.effective_permissions.map(String) : null;
  if (!actions) return null;
  return actions.includes("inventory.view");
}

function pageAllowed(user: { role?: string; tab_permissions?: unknown; effective_permissions?: unknown } | null, path: string): boolean {
  const role = String(user?.role || "").toLowerCase();
  const actions = Array.isArray(user?.effective_permissions) ? user.effective_permissions.map(String) : null;
  if (path === "/inventory" || path === "/issues") {
    const view = inventoryView(user);
    if (role === "cashier" || role === "viewer") return view === true;
    if (view === false) return false;
  }
  // License is Super Admin only. Security cannot be stored on a lower role,
  // but a shop manager who may read the audit trail still reaches it.
  if (path === "/users") {
    if (actions) return actions.includes("users.view");
    return role === "manager" || role === "admin" || role === "superadmin";
  }
  if (path === "/license") return role === "superadmin";
  if (path === "/security") return role === "superadmin" || !!(actions && actions.includes("audit.view"));
  const tab = routeTab(path);
  if (tab && !grantedTabs(user).has(tab)) return false;
  if (["/live", "/approvals", "/notifications"].includes(path) && !["manager", "admin", "superadmin"].includes(role)) return false;
  if (["/health", "/backup", "/branches"].includes(path) && !["admin", "superadmin"].includes(role)) return false;
  if (path === "/restock") {
    const restockOk = actions
      ? actions.some((action) => ["restock.view", "restock.create", "restock.manage", "restock.purchase"].includes(action))
      : ["viewer", "manager", "admin", "superadmin"].includes(role);
    if (!restockOk) return false;
  }
  if (path === "/mpesa" && role === "cashier") return false;
  if (path === "/reports" && actions && !actions.includes("reports.view_all")) return false;
  return true;
}

const NAV: NavItem[] = [
  { to: "/", label: "Dashboard", icon: LayoutDashboard, group: "Overview", roles: ["cashier", "viewer", "manager", "admin", "superadmin"] },
  { to: "/requests", label: "Requests Centre", icon: Inbox, group: "Overview", roles: ["cashier", "manager", "admin", "superadmin"] },
  { to: "/live", label: "Live", icon: Activity, group: "Overview", roles: ["manager", "admin", "superadmin"] },
  { to: "/approvals", label: "Approvals", icon: ClipboardCheck, group: "Overview", roles: ["manager", "admin", "superadmin"] },
  { to: "/void-requests", label: "Void Requests", icon: Ban, group: "Overview", roles: ["cashier", "manager", "admin", "superadmin"] },
  { to: "/backdating", label: "Backdating Requests", icon: CalendarClock, group: "Overview", roles: ["cashier", "manager", "admin", "superadmin"] },
  { to: "/pos", label: "Point of Sale", icon: ShoppingCart, group: "Operations", roles: ["cashier", "manager", "admin", "superadmin"] },
  { to: "/receipts", label: "All Receipts", icon: Receipt, group: "Operations", roles: ["cashier", "viewer", "manager", "admin", "superadmin"] },
  { to: "/inventory", label: "Inventory", icon: Package, group: "Operations", roles: ["cashier", "viewer", "manager", "admin", "superadmin"] },
  { to: "/bulk-products", label: "Bulk Prices", icon: Package, group: "Operations", roles: ["admin", "superadmin"] },
  { to: "/restock", label: "Restock Lists", icon: ListChecks, group: "Operations", roles: ["viewer", "manager", "admin", "superadmin"] },
  { to: "/issues", label: "Issues", icon: AlertTriangle, group: "Operations", roles: ["cashier", "viewer", "manager", "admin", "superadmin"] },
  { to: "/consumption", label: "Internal Consumption", icon: ClipboardList, group: "Operations", roles: ["cashier", "viewer", "manager", "admin", "superadmin"] },
  { to: "/debt", label: "Debt Management", icon: Banknote, group: "Operations", roles: ["cashier", "viewer", "manager", "admin", "superadmin"] },
  { to: "/reports", label: "Reports", icon: BarChart3, group: "Operations", roles: ["viewer", "manager", "admin", "superadmin"] },
  { to: "/finance", label: "Finance", icon: Banknote, group: "Operations", roles: ["cashier", "viewer", "manager", "admin", "superadmin"] },
  { to: "/mpesa", label: "M-Pesa", icon: Banknote, group: "Operations", roles: ["manager", "admin", "superadmin"] },
  { to: "/notifications", label: "Notifications", icon: Bell, group: "Command", roles: ["manager", "admin", "superadmin"] },
  { to: "/health", label: "System Health", icon: HeartPulse, group: "Command", roles: ["admin", "superadmin"] },
  { to: "/backup", label: "Backup", icon: HardDrive, group: "Command", roles: ["admin", "superadmin"] },
  { to: "/branches", label: "Branches", icon: GitBranch, group: "Command", roles: ["admin", "superadmin"] },
  { to: "/ai", label: "AI Center", icon: Sparkles, group: "Command", roles: ["manager", "admin", "superadmin"] },
  { to: "/notes", label: "Notes", icon: NotebookPen, group: "Admin", roles: ["cashier", "viewer", "manager", "admin", "superadmin"] },
  { to: "/users", label: "Users & Access", icon: Users, group: "Admin", roles: ["manager", "admin", "superadmin"] },
  { to: "/settings", label: "Settings", icon: Settings, group: "Admin", roles: ["manager", "admin", "superadmin"] },
  { to: "/security", label: "Security", icon: ShieldCheck, group: "Admin", roles: ["admin", "superadmin"] },
  { to: "/license", label: "License", icon: KeyRound, super: true, group: "Admin", roles: ["superadmin"] },
  { to: "/diagnostics", label: "Diagnostics", icon: Wrench, group: "Admin", roles: ["admin", "superadmin"] },
];

const MOBILE_NAV = [
  { to: "/", label: "Home", icon: LayoutDashboard },
  { to: "/pos", label: "POS", icon: ShoppingCart },
  { to: "/inventory", label: "Stock", icon: Package },
  { to: "/reports", label: "Reports", icon: BarChart3 },
] as const;

function useClock() {
  const [now, setNow] = useState<Date | null>(null);
  useEffect(() => {
    setNow(new Date());
    const i = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(i);
  }, []);
  return now;
}

export function ThemeToggle({ compact = false }: { compact?: boolean }) {
  const { theme, toggle } = useTheme();
  const Icon = theme === "dark" ? Sun : Moon;
  const label = theme === "dark" ? "Light" : "Dark";
  return (
    <button
      onClick={toggle}
      className="inline-flex items-center gap-2 rounded-lg border border-border bg-card px-2.5 py-1.5 text-sm font-medium text-text hover:bg-hover transition-ui min-h-[44px] sm:min-h-0"
      aria-label="Toggle theme"
    >
      <Icon className="h-4 w-4 text-gold" />
      {!compact && <span className="hidden sm:inline">{label}</span>}
    </button>
  );
}

function SidebarContent({
  onNavigate,
  showTodaySummary = false,
  todaySales = 0,
  todayOrders = 0,
  todayProfit = 0,
  versionLabel,
  collapsed = false,
}: {
  onNavigate?: () => void;
  showTodaySummary?: boolean;
  todaySales?: number;
  todayOrders?: number;
  todayProfit?: number;
  collapsed?: boolean;
  versionLabel?: string;
}) {
  const location = useLocation();
  const { user, logout } = useAuth();
  const qc = useQueryClient();
  const displayName = user?.full_name || user?.username || "Staff";
  const role = String(user?.role || "cashier").toUpperCase();
  const groups = ["Overview", "Operations", "Command", "Admin"] as const;

  return (
    <>
      <div className="px-4 py-5 border-b border-border">
        <BrandLogo to="/" title="MBT POS" subtitle="Live Dashboard" />
      </div>

      <nav className="flex-1 overflow-y-auto scrollbar-thin py-3 px-2.5">
        {groups.map((group) => {
          const roleKey = String(user?.role || "").toLowerCase();
          const actions = Array.isArray(user?.effective_permissions) ? user.effective_permissions.map(String) : null;
          const items = NAV.filter((n) => {
            if (n.group !== group) return false;
            if (!pageAllowed(user, n.to)) return false;
            if (actions) {
              if (n.to === "/restock") return actions.some((action) => ["restock.view", "restock.create", "restock.manage", "restock.purchase"].includes(action));
              if (n.to === "/users") return actions.includes("users.view");
              if (n.to === "/reports") return actions.includes("reports.view_all");
              if (n.to === "/finance") {
                return actions.includes("accounting.view") || actions.includes("accounting.create_expenses") || actions.includes("reports.view_all");
              }
            }
            if (n.roles && !n.roles.includes(roleKey)) return false;
            if (n.super && roleKey !== "superadmin") return false;
            return true;
          });
          if (!items.length) return null;
          return (
            <div key={group} className="mb-3">
              {collapsed ? null : <div className="px-3 pt-1.5 pb-1.5 text-eyebrow text-muted-fg">{group}</div>}
              <div className="space-y-0.5">
                {items.map((item) => {
                  const active =
                    item.to === "/"
                      ? location.pathname === "/"
                      : location.pathname.startsWith(item.to);
                  const Icon = item.icon;
                  return (
                    <Link
                      key={item.to}
                      to={item.to}
                      onClick={onNavigate}
                      className={cn(
                        "group relative flex items-center gap-3 rounded-lg px-3 py-2.5 text-sm transition-ui min-h-[40px]",
                        active
                          ? showTodaySummary
                            ? "bg-info/15 text-info font-semibold shadow-sm"
                            : "bg-hover text-gold font-semibold shadow-sm"
                          : "text-text2 hover:text-text hover:bg-hover/50",
                      )}
                    >
                      <span
                        className={cn(
                          "absolute left-0 top-2 bottom-2 w-[3px] rounded-r transition-ui",
                          active
                            ? showTodaySummary
                              ? "bg-info"
                              : "bg-gold"
                            : "bg-transparent group-hover:bg-border2",
                        )}
                      />
                      <Icon
                        className={cn(
                          "h-4 w-4 shrink-0",
                          active && (showTodaySummary ? "text-info" : "text-gold"),
                        )}
                      />
                      {collapsed ? <span className="sr-only">{item.label}</span> : <span className="truncate">{item.label}</span>}
                    </Link>
                  );
                })}
              </div>
            </div>
          );
        })}
      </nav>

      {showTodaySummary ? (
        <div className="mx-2.5 mb-2 rounded-xl border border-border bg-card/80 p-3 space-y-1.5">
          <div className="text-[11px] font-semibold uppercase tracking-wide text-muted-fg">
            Today&apos;s Summary
          </div>
          <div className="flex justify-between text-[12px]">
            <span className="text-text2">Sales</span>
            <span className="font-semibold text-text tabular-nums">{KES(todaySales)}</span>
          </div>
          <div className="flex justify-between text-[12px]">
            <span className="text-text2">Orders</span>
            <span className="font-semibold text-text tabular-nums">{todayOrders}</span>
          </div>
          {["manager", "admin", "superadmin"].includes(String(user?.role || "").toLowerCase()) ? (
          <div className="flex justify-between text-[12px]">
            <span className="text-text2">Profit</span>
            <span className="font-semibold text-ok tabular-nums">{KES(todayProfit)}</span>
          </div>
          ) : null}
        </div>
      ) : null}

      <div className="px-3 py-3.5 border-t border-border bg-panel/50">
        {versionLabel ? (
          <div className="text-[10px] font-mono text-muted-fg mb-2">{versionLabel}</div>
        ) : null}
        <div className="text-sm font-semibold text-text truncate">{displayName}</div>
        <div className="text-eyebrow text-gold mb-2.5 mt-0.5">{role}</div>
        <button
          type="button"
          onClick={() => {
            qc.clear();
            logout();
          }}
          className="w-full inline-flex items-center justify-center gap-2 rounded-lg border border-border bg-card px-3 py-2 text-sm text-text hover:bg-hover hover:border-err/40 hover:text-err transition-ui min-h-[44px]"
        >
          <LogOut className="h-3.5 w-3.5" /> Sign Out
        </button>
      </div>
    </>
  );
}

function HwDot({ label, state, ready = false }: { label: string; state: string; ready?: boolean }) {
  return (
    <span className="inline-flex items-center gap-1.5">
      <Circle className={cn("h-2 w-2", ready ? "fill-ok text-ok" : "fill-text2 text-text2")} />
      <span>
        {label}: <span className={ready ? "text-ok" : "text-text"}>{state}</span>
      </span>
    </span>
  );
}

function OnlineBadge() {
  const healthQ = useQuery({
    queryKey: ["health-ping"],
    queryFn: async () => {
      const t0 = performance.now();
      const r = await fetch("/api/health");
      const ms = Math.round(performance.now() - t0);
      const data = await r.json().catch(() => ({}));
      return { ok: r.ok && (data as any)?.status === "ok", ms };
    },
    refetchInterval: 30_000,
    retry: 1,
  });
  const online = healthQ.data?.ok !== false && !healthQ.isError;
  return (
    <div
      className={cn(
        "hidden sm:inline-flex items-center gap-1.5 font-medium text-xs px-2 py-1 rounded-md border",
        online ? "text-ok border-ok/25 bg-ok/10" : "text-err border-err/25 bg-err/10",
      )}
      title={online ? `API ~${healthQ.data?.ms ?? "—"} ms` : "API unreachable"}
    >
      <Circle className={cn("h-2 w-2 fill-current", online && "animate-pulse")} />
      {online ? "Online" : "Offline"}
    </div>
  );
}

function SearchResultsList({
  results,
  fetching,
  onPick,
}: {
  results: any[];
  fetching: boolean;
  onPick: (href: string) => void;
}) {
  if (fetching) return <div className="px-3 py-3 text-xs text-text2">Searching…</div>;
  if (!results.length) return <div className="px-3 py-3 text-xs text-text2">No matches</div>;
  return (
    <ul className="py-1">
      {results.map((r: any) => (
        <li key={`${r.type}-${r.id}`}>
          <button
            type="button"
            className="w-full text-left px-3 py-2.5 min-h-[48px] hover:bg-hover transition-ui"
            onClick={() => onPick(r.href || "/")}
          >
            <div className="flex items-center justify-between gap-2">
              <span className="text-sm font-medium text-text truncate">{r.title}</span>
              <span className="text-[10px] uppercase tracking-wide text-muted-fg shrink-0">
                {r.type}
              </span>
            </div>
            <div className="text-xs text-text2 truncate">
              {r.subtitle}
              {r.meta != null && r.type !== "user" && r.type !== "setting"
                ? ` · ${KES(r.meta)}`
                : ""}
            </div>
          </button>
        </li>
      ))}
    </ul>
  );
}

function GlobalSearch({ wide = false }: { wide?: boolean }) {
  const navigate = useNavigate();
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const mobileInputRef = useRef<HTMLInputElement>(null);
  const wrapRef = useRef<HTMLDivElement>(null);

  const searchQ = useQuery({
    queryKey: ["global-search", q],
    queryFn: () => GET<{ results: any[] }>("/search", { q }),
    enabled: q.trim().length >= 2,
  });
  const results = searchQ.data?.results || [];

  useEffect(() => {
    const onDoc = (e: MouseEvent) => {
      if (!wrapRef.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, []);

  useEffect(() => {
    const openMobile = () => {
      setMobileOpen(true);
      setTimeout(() => mobileInputRef.current?.focus(), 50);
    };
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || (e.target as HTMLElement)?.isContentEditable) {
        if (e.key === "Escape") {
          setOpen(false);
          setMobileOpen(false);
          (e.target as HTMLElement).blur();
        }
        return;
      }
      if (e.key === "/" && !e.metaKey && !e.ctrlKey) {
        e.preventDefault();
        if (window.matchMedia("(max-width: 767px)").matches) openMobile();
        else {
          setOpen(true);
          inputRef.current?.focus();
        }
      }
      if ((e.key === "k" || e.key === "K") && (e.metaKey || e.ctrlKey)) {
        e.preventDefault();
        if (window.matchMedia("(max-width: 767px)").matches) openMobile();
        else {
          setOpen(true);
          inputRef.current?.focus();
        }
      }
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("mbt-open-search", openMobile);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("mbt-open-search", openMobile);
    };
  }, []);

  const pick = (href: string) => {
    setOpen(false);
    setMobileOpen(false);
    setQ("");
    navigate({ to: href });
  };

  return (
    <>
      <button
        type="button"
        className="md:hidden inline-flex items-center justify-center h-11 w-11 rounded-lg border border-border bg-card text-text hover:bg-hover transition-ui"
        aria-label="Search"
        onClick={() => {
          setMobileOpen(true);
          setTimeout(() => mobileInputRef.current?.focus(), 50);
        }}
      >
        <Search className="h-4 w-4" />
      </button>
      <div
        ref={wrapRef}
        className={cn(
          "relative hidden md:block",
          wide ? "w-[280px] lg:w-[380px]" : "w-[220px] lg:w-[280px]",
        )}
      >
        <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-text2 pointer-events-none" />
        <input
          ref={inputRef}
          value={q}
          onChange={(e) => {
            setQ(e.target.value);
            setOpen(true);
            if (wide) {
              window.dispatchEvent(
                new CustomEvent("mbt-pos-query", { detail: e.target.value }),
              );
            }
          }}
          onFocus={() => setOpen(true)}
          placeholder={wide ? "Search products by name, barcode or SKU…" : "Search…  /"}
          className="h-9 w-full rounded-lg bg-input border border-border pl-8 pr-14 text-sm text-text placeholder:text-muted-fg focus:outline-none focus:border-gold/60 focus:ring-2 focus:ring-gold/25"
        />
        <kbd className="absolute right-2 top-1/2 -translate-y-1/2 hidden lg:inline-flex items-center rounded border border-border bg-card2 px-1.5 py-0.5 text-[10px] font-mono text-muted-fg">
          Ctrl K
        </kbd>
        {open && q.trim().length >= 2 && !wide ? (
          <div className="absolute top-full left-0 right-0 mt-1.5 z-50 rounded-lg border border-border bg-card shadow-lg max-h-[360px] overflow-y-auto">
            <SearchResultsList
              results={results}
              fetching={searchQ.isFetching}
              onPick={pick}
            />
          </div>
        ) : null}
      </div>

      {mobileOpen ? (
        <div className="fixed inset-0 z-[60] md:hidden flex flex-col bg-app/95 backdrop-blur-sm">
          <div className="flex items-center gap-2 p-3 border-b border-border bg-panel">
            <div className="relative flex-1">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-text2" />
              <input
                ref={mobileInputRef}
                value={q}
                onChange={(e) => setQ(e.target.value)}
                placeholder="Search products, receipts, debts…"
                className="h-12 w-full rounded-xl bg-input border border-border pl-10 pr-3 text-base text-text"
              />
            </div>
            <button
              type="button"
              className="min-h-12 px-3 rounded-xl border border-border bg-card text-sm font-semibold"
              onClick={() => {
                setMobileOpen(false);
                setQ("");
              }}
            >
              Close
            </button>
          </div>
          <div className="flex-1 overflow-y-auto">
            {q.trim().length < 2 ? (
              <p className="px-4 py-6 text-sm text-text2">
                Type at least 2 characters. Try products, customers, receipts, debts, or settings.
              </p>
            ) : (
              <SearchResultsList
                results={results}
                fetching={searchQ.isFetching}
                onPick={pick}
              />
            )}
          </div>
        </div>
      ) : null}
    </>
  );
}

function TillUpdateNotice() {
  const { user } = useAuth();
  const role = String(user?.role || "").toLowerCase();
  const canInstall = role === "admin" || role === "superadmin";
  const [installing, setInstalling] = useState(false);
  const updateQ = useQuery({
    queryKey: ["update-status"],
    queryFn: () => GET<{
      state?: string;
      message?: string;
      installed_version?: string;
      available_version?: string;
      action?: string;
      download_url?: string;
      can_install?: boolean;
      till_download?: {
        state?: string;
        percent?: number | null;
        message?: string;
        version?: string;
      };
    }>("/updates/status"),
    staleTime: 3_000,
    refetchInterval: 3_000,
    retry: 0,
  });
  const data = updateQ.data;
  const download = data?.till_download;
  const downloadState = download?.state || "idle";
  const active = ["downloading", "verifying", "failed", "complete", "installing", "waiting_idle", "restarting", "requested"].includes(downloadState);
  const available = data?.state === "available" && !active;
  const state = active ? downloadState : available ? "available" : "idle";
  const version = download?.version || data?.available_version || "";
  const view = updateSessionCopy(state, version, download?.percent, download?.message || data?.action || "");
  if (!view.visible && !(canInstall && data?.state === "available")) return null;
  return (
    <div
      role="status"
      className="border-b border-gold/50 bg-gold/10 px-4 py-2.5"
    >
      <div className="flex items-center justify-between gap-3">
        <p className="text-sm font-semibold text-text">{view.title || `Update v${version} found`}</p>
        <div className="flex items-center gap-2">
          {view.bar === "percent" && view.percent != null ? (
            <span className="font-mono text-xs font-semibold text-text">{view.percent}%</span>
          ) : null}
          {canInstall && data?.state === "available" && !["installing", "restarting", "downloading", "verifying", "waiting_idle"].includes(downloadState) ? (
            <button
              type="button"
              disabled={installing}
              className="rounded-md bg-gold px-3 py-1 text-xs font-bold text-black"
              onClick={async () => {
                setInstalling(true);
                try {
                  const res = await POST<{ success?: boolean; error?: string }>("/updates/install", {});
                  if (!res?.success) toast.error(res?.error || "The update was not started.");
                  else toast.success("The till will install the update when it is safe.");
                } finally {
                  setInstalling(false);
                }
              }}
            >
              {installing ? "Starting…" : "Update Now"}
            </button>
          ) : null}
        </div>
      </div>
      <p className="mt-0.5 text-xs text-text2">{view.detail || data?.action}</p>
      {view.bar !== "hidden" ? (
        <div
          className="mt-2 h-2 overflow-hidden rounded-full bg-panel"
          role="progressbar"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={view.bar === "percent" ? view.percent ?? 0 : undefined}
        >
          <div
            className={view.bar === "busy" ? "h-full w-1/3 animate-pulse bg-gold" : "h-full bg-gold"}
            style={view.bar === "percent" ? { width: `${view.percent ?? 0}%` } : undefined}
          />
        </div>
      ) : null}
    </div>
  );
}

export function AppShell({
  title,
  children,
  density = "default",
}: {
  title: string;
  children: ReactNode;
  /** POS floor uses full-bleed panels + hardware strip */
  density?: "default" | "pos";
}) {
  const now = useClock();
  const location = useLocation();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { user } = useAuth();
  const [mobileOpen, setMobileOpen] = useState(false);
  const [sidebar, setSidebar] = useState(() => {
    try {
      const saved = JSON.parse(localStorage.getItem("mbt-sidebar") || "{}");
      const width = Number(saved.width);
      return {
        collapsed: Boolean(saved.collapsed),
        width: Number.isFinite(width) ? Math.min(420, Math.max(180, width)) : 240,
      };
    } catch {
      return { collapsed: false, width: 240 };
    }
  });
  function saveSidebar(next: { collapsed: boolean; width: number }) {
    setSidebar(next);
    localStorage.setItem("mbt-sidebar", JSON.stringify(next));
  }
  const isPos = density === "pos";
  const roleKey = String(user?.role || "").toLowerCase();

  useEffect(() => {
    if (!user) return;
    const path = location.pathname;
    const inventoryPage = path === "/inventory" || path === "/issues";
    const blocked = (inventoryPage || path === "/restock" || path === "/mpesa") && !pageAllowed(user, path);
    if (!blocked) return;
    if (roleKey === "cashier") {
      toast.message(path === "/mpesa" ? "M-Pesa is not on this cashier account." : "Inventory is not on this cashier account.");
      navigate({ to: "/pos" });
      return;
    }
    if (roleKey === "viewer" && inventoryPage) {
      toast.message("Inventory is not on this account.");
      navigate({ to: "/" });
    }
  }, [location.pathname, navigate, roleKey, user]);

  const scrollQ = useQuery({
    queryKey: ["account-scroll"],
    queryFn: () => GET<{ wheel_scroll_interval?: number }>("/account/scroll"),
    enabled: Boolean(user),
    staleTime: 30_000,
  });
  useEffect(() => {
    return installWheelScroll(scrollInterval(scrollQ.data?.wheel_scroll_interval));
  }, [scrollQ.data?.wheel_scroll_interval]);
  const versionQ = useQuery({
    queryKey: ["app-version"],
    queryFn: () => GET<{ version?: string; build?: string; exe?: string }>("/version"),
    staleTime: 60_000 * 10,
  });
  const canNotify = ["manager", "admin", "superadmin"].includes(roleKey);
  const notifQ = useQuery({
    queryKey: ["notifications-badge"],
    queryFn: () => GET<{ unread?: number }>("/notifications", { limit: "1" }),
    enabled: canNotify,
    refetchInterval: 45_000,
  });
  const todayQ = useQuery({
    queryKey: ["sales-today"],
    queryFn: () => {
      const d = new Date().toISOString().slice(0, 10);
      return GET<{
        sales_total?: number;
        orders?: number;
        profit?: number;
        total?: number;
        count?: number;
        revenue?: number;
        summary?: { total_revenue?: number; total_sales?: number; total_transactions?: number; profit?: number };
      }>("/reports/summary", { start: d, end: d });
    },
    enabled: isPos,
    refetchInterval: 60_000,
    retry: 0,
  });
  const pendingQ = useQuery({
    queryKey: ["pending-requests"],
    queryFn: () => GET<{ pending?: number }>("/requests-centre/pending-count"),
    enabled: canNotify,
    refetchInterval: 30_000,
  });
  const pendingReviews = Number(pendingQ.data?.pending || 0);
  const unread = Number(notifQ.data?.unread || 0);
  const ver = versionQ.isLoading ? "…" : versionQ.data?.version || "unavailable";
  const build = versionQ.data?.build || "";
  const exe = versionQ.data?.exe || "";
  const displayName = user?.full_name || user?.username || "Staff";
  const initials = displayName
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0]?.toUpperCase() || "")
    .join("") || "MB";
  const todaySummary = todayQ.data?.summary;
  const todaySales = Number(
    todayQ.data?.sales_total ?? todayQ.data?.total ?? todayQ.data?.revenue
      ?? todaySummary?.total_revenue ?? todaySummary?.total_sales ?? 0,
  );
  const todayOrders = Number(
    todayQ.data?.orders ?? todayQ.data?.count ?? todaySummary?.total_transactions ?? 0,
  );
  const todayProfit = Number(todayQ.data?.profit ?? todaySummary?.profit ?? 0);

  useDocumentTitle(pageTitle(LIVE_PRODUCT, title));

  const dateStr = now
    ? now.toLocaleDateString("en-GB", { weekday: "short", day: "2-digit", month: "short" })
    : "";
  const timeStr = now ? now.toLocaleTimeString("en-GB", { hour12: false }) : "--:--:--";

  const refresh = useCallback(() => {
    qc.invalidateQueries();
  }, [qc]);

  useEffect(() => {
    let pendingG = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || (e.target as HTMLElement)?.isContentEditable) {
        return;
      }
      if (e.key === "g" || e.key === "G") {
        pendingG = true;
        clearTimeout(timer);
        timer = setTimeout(() => {
          pendingG = false;
        }, 800);
        return;
      }
      if (pendingG && (e.key === "d" || e.key === "D")) {
        pendingG = false;
        navigate({ to: "/" });
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      clearTimeout(timer);
    };
  }, [navigate]);

  // Close mobile drawer on route change
  useEffect(() => {
    setMobileOpen(false);
  }, [location.pathname]);

  return (
    <div className={cn("flex flex-col bg-app text-text", isPos ? "h-dvh overflow-hidden" : "min-h-screen")}>
      <div className="flex flex-1 min-h-0">
        {/* Desktop Sidebar */}
        <aside
          className="hidden lg:flex relative shrink-0 flex-col bg-sidebar border-r border-border"
          style={{ width: sidebar.collapsed ? 72 : sidebar.width }}
        >
          <button
            type="button"
            aria-label={sidebar.collapsed ? "Expand sidebar" : "Collapse sidebar"}
            className="absolute right-2 top-2 z-10 inline-flex h-8 w-8 items-center justify-center rounded-lg text-text2 hover:bg-hover"
            onClick={() => saveSidebar({ ...sidebar, collapsed: !sidebar.collapsed })}
          >
            <PanelLeft className="h-4 w-4" />
          </button>
          {!sidebar.collapsed ? (
            <div
              role="separator"
              aria-orientation="vertical"
              aria-label="Resize sidebar"
              className="absolute right-0 top-0 z-10 h-full w-1.5 cursor-col-resize"
              onMouseDown={(event) => {
                event.preventDefault();
                const startX = event.clientX;
                const startW = sidebar.width;
                const move = (ev: MouseEvent) => {
                  const width = Math.min(420, Math.max(180, startW + ev.clientX - startX));
                  setSidebar((cur) => ({ ...cur, width }));
                };
                const up = (ev: MouseEvent) => {
                  const width = Math.min(420, Math.max(180, startW + ev.clientX - startX));
                  saveSidebar({ collapsed: false, width });
                  window.removeEventListener("mousemove", move);
                  window.removeEventListener("mouseup", up);
                };
                window.addEventListener("mousemove", move);
                window.addEventListener("mouseup", up);
              }}
            />
          ) : null}
          <SidebarContent
            collapsed={sidebar.collapsed}
            showTodaySummary={isPos}
            todaySales={todaySales}
            todayOrders={todayOrders}
            todayProfit={todayProfit}
            versionLabel={`MBT POS v${ver}`}
          />
        </aside>

        {/* Mobile drawer */}
        {mobileOpen && (
          <div className="lg:hidden fixed inset-0 z-50 flex">
            <div
              className="absolute inset-0 bg-black/65 backdrop-blur-[2px] transition-ui"
              onClick={() => setMobileOpen(false)}
            />
            <aside className="relative w-[300px] max-w-[88vw] flex flex-col bg-sidebar border-r border-border shadow-lg animate-in slide-in-from-left duration-200">
              <button
                onClick={() => setMobileOpen(false)}
                className="absolute right-2 top-2 z-10 inline-flex items-center justify-center h-11 w-11 rounded-lg text-text2 hover:bg-hover transition-ui"
                aria-label="Close menu"
              >
                <X className="h-4 w-4" />
              </button>
              <SidebarContent
                onNavigate={() => setMobileOpen(false)}
                showTodaySummary={isPos}
                todaySales={todaySales}
                todayOrders={todayOrders}
                todayProfit={todayProfit}
                versionLabel={`MBT POS v${ver}`}
              />
            </aside>
          </div>
        )}

        {/* Main */}
        <div className="flex-1 min-w-0 flex flex-col bg-surface">
          <header className="h-14 shrink-0 flex items-center justify-between gap-2 sm:gap-4 px-3 sm:px-5 border-b border-border bg-panel/70 backdrop-blur-sm sticky top-0 z-20">
            <div className="flex items-center gap-2.5 min-w-0">
              <button
                onClick={() => setMobileOpen(true)}
                className="lg:hidden inline-flex items-center justify-center h-11 w-11 rounded-lg border border-border bg-card text-text hover:bg-hover transition-ui"
                aria-label="Open menu"
              >
                <Menu className="h-4 w-4" />
              </button>
              <div className="min-w-0">
                <h1 className="text-[15px] font-semibold text-text truncate tracking-tight">{title}</h1>
              </div>
            </div>
            <div className="flex items-center gap-1.5 sm:gap-2.5 text-sm">
              <GlobalSearch wide={isPos} />
              <OnlineBadge />
              {isPos ? (
                <div className="hidden md:inline-flex items-center gap-2 rounded-lg border border-border bg-card px-2.5 py-1.5">
                  <div className="h-7 w-7 rounded-full bg-info/20 text-info text-[10px] font-bold grid place-items-center">
                    {initials}
                  </div>
                  <span className="text-xs font-medium text-text max-w-[100px] truncate">
                    {displayName}
                  </span>
                </div>
              ) : null}
              {canNotify ? (
              <Link
                to="/notifications"
                className="relative inline-flex items-center justify-center h-11 w-11 sm:h-9 sm:w-9 rounded-lg border border-border bg-card text-text hover:bg-hover transition-ui"
                aria-label="Notifications"
              >
                <Bell className="h-4 w-4" />
                {unread > 0 ? (
                  <span className="absolute -top-0.5 -right-0.5 min-w-[16px] h-4 px-1 rounded-full bg-err text-[10px] font-bold text-white grid place-items-center shadow-sm">
                    {unread > 9 ? "9+" : unread}
                  </span>
                ) : null}
              </Link>
              ) : null}
              <DashboardRefreshControl />
              <button
                type="button"
                onClick={refresh}
                className="hidden md:inline-flex items-center gap-2 rounded-lg border border-border bg-card px-3 py-1.5 hover:bg-hover text-text transition-ui"
              >
                <RefreshCw className="h-3.5 w-3.5" /> Refresh
              </button>
              <ThemeToggle />
              <div className="hidden md:block text-text2 tabular-nums text-xs pl-2.5 border-l border-border">
                <span className="mr-3">{dateStr}</span>
                <span className="font-mono text-text">{timeStr}</span>
              </div>
            </div>
          </header>
          <TillUpdateNotice />

          <main
            className={cn(
              "flex-1 min-h-0 overflow-x-hidden",
              isPos
                ? "overflow-hidden pb-[76px] lg:pb-0"
                : "overflow-y-auto scrollbar-thin pb-[76px] lg:pb-0",
            )}
          >
            <div
              key={location.pathname}
              className={cn(
                "page-enter",
                isPos ? "flex h-full min-h-0 flex-col p-2 sm:p-2.5 max-w-none" : "p-3 sm:p-6 max-w-[1400px]",
              )}
            >
              {canNotify && pendingReviews > 0 ? (
                <Link
                  to="/requests"
                  className="mb-3 block rounded-xl border border-gold/40 bg-gold/10 px-4 py-3 text-sm font-semibold text-text"
                >
                  {pendingReviews} request{pendingReviews === 1 ? "" : "s"} waiting. Open Request Centre.
                </Link>
              ) : null}
              <div className={isPos ? "min-h-0 flex-1" : undefined}>
                {pageAllowed(user, location.pathname) ? children : (
                  <div className="rounded-xl border border-border bg-card p-6 text-sm text-text">
                    You cannot open this page. It is not in this account&apos;s tabs.
                  </div>
                )}
              </div>
            </div>
          </main>

          {isPos ? (
            <footer className="hidden lg:flex min-h-9 shrink-0 items-center justify-between gap-3 px-4 py-1.5 border-t border-border bg-panel/80 text-[11px] text-text2">
              <div className="flex items-center gap-4">
                <HwDot label="Barcode scanner" state="Search box" ready />
                <HwDot label="Receipt printer" state="Main till" />
                <HwDot label="Cash drawer" state="Main till" />
              </div>
              <span className="font-mono truncate">
                Last Sync: just now · v{ver}
              </span>
            </footer>
          ) : (
            <footer className="hidden lg:flex min-h-9 shrink-0 items-center justify-between gap-1 px-3 sm:px-6 py-1.5 border-t border-border bg-panel/60 text-[11px] text-text2">
              <span>MugoByte Technologies · Live Dashboard · © {new Date().getFullYear()}</span>
              <span className="font-mono truncate" title="Press / to search · g then d for dashboard">
                v{ver} · {build} · EXE:{exe}
              </span>
            </footer>
          )}
        </div>
      </div>

      {/* Mobile bottom navigation */}
      <nav className="lg:hidden fixed bottom-0 inset-x-0 z-40 border-t border-border bg-panel/95 backdrop-blur-md safe-bottom shadow-[0_-8px_24px_-12px_rgba(0,0,0,0.4)]">
        <div className="grid grid-cols-5">
          {(roleKey === "viewer"
            ? [
                { to: "/", label: "Home", icon: LayoutDashboard },
                { to: "/receipts", label: "Receipts", icon: Receipt },
                { to: "/inventory", label: "Stock", icon: Package },
                { to: "/reports", label: "Reports", icon: BarChart3 },
              ]
            : roleKey === "cashier"
              ? [
                  { to: "/", label: "Home", icon: LayoutDashboard },
                  { to: "/pos", label: "POS", icon: ShoppingCart },
                  { to: "/inventory", label: "Stock", icon: Package },
                  { to: "/notes", label: "Notes", icon: NotebookPen },
                ]
              : MOBILE_NAV
          ).filter((item) => pageAllowed(user, item.to)).map((item) => {
            const active =
              item.to === "/"
                ? location.pathname === "/"
                : location.pathname.startsWith(item.to);
            const Icon = item.icon;
            return (
              <Link
                key={item.to}
                to={item.to}
                className={cn(
                  "relative flex flex-col items-center justify-center gap-0.5 min-h-[60px] text-[10px] font-semibold transition-ui",
                  active ? "text-gold" : "text-text2",
                )}
              >
                {active ? (
                  <span className="absolute top-0 inset-x-4 h-0.5 rounded-b bg-gold" />
                ) : null}
                <span
                  className={cn(
                    "inline-flex items-center justify-center h-8 w-8 rounded-xl transition-ui",
                    active && "bg-gold/15",
                  )}
                >
                  <Icon className={cn("h-5 w-5", active && "text-gold")} />
                </span>
                {item.label}
              </Link>
            );
          })}
          <button
            type="button"
            onClick={() => setMobileOpen(true)}
            className="flex flex-col items-center justify-center gap-0.5 min-h-[60px] text-[10px] font-semibold text-text2 transition-ui"
          >
            <span className="inline-flex items-center justify-center h-8 w-8 rounded-xl">
              <MoreHorizontal className="h-5 w-5" />
            </span>
            More
          </button>
        </div>
      </nav>
    </div>
  );
}
