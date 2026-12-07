import type { ComponentType } from "react";
import { Link, useRouterState } from "@tanstack/react-router";
import {
  LayoutDashboard,
  BarChart3,
  MonitorSmartphone,
  KeyRound,
  CloudUpload,
  Settings,
  LifeBuoy,
  Store,
  Users,
  ScrollText,
  Activity,
  Download,
  Building2,
  CreditCard,
  User,
  LayoutGrid,
  GraduationCap,
  LineChart,
  HelpCircle,
} from "lucide-react";

import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  useSidebar,
} from "@/components/ui/sidebar";
import { Badge } from "@/components/ui/badge";
import { BrandLogo } from "@/components/brand/BrandLogo";
import { useEntitlements, type ProductEntitlement } from "@/lib/entitlements";

type NavItem = {
  title: string;
  url: string;
  icon: ComponentType<{ className?: string }>;
  badge?: string;
};
type NavGroup = { label: string; items: NavItem[] };

const adminNav: NavGroup[] = [
  {
    label: "Admin console",
    items: [
      { title: "Overview", url: "/admin", icon: LayoutDashboard },
      { title: "Users", url: "/admin/users", icon: Users },
      { title: "Organizations", url: "/admin/organizations", icon: Building2 },
      { title: "Licences", url: "/admin/licenses", icon: KeyRound },
      { title: "Devices", url: "/admin/devices", icon: MonitorSmartphone },
      { title: "Releases", url: "/admin/updates", icon: Download },
      { title: "Audit logs", url: "/admin/audit-logs", icon: ScrollText },
      { title: "System health", url: "/admin/system-health", icon: Activity },
    ],
  },
  {
    label: "MBT POS tools",
    items: [{ title: "Password recovery", url: "/admin/mbt-pos/password-recovery", icon: KeyRound }],
  },
];

function customerNav(products: ProductEntitlement[], loading: boolean): NavGroup[] {
  const owned = new Set(products.filter((product) => product.entitled).map((product) => product.id));
  const groups: NavGroup[] = [
    {
      label: "Overview",
      items: [{ title: "Home", url: "/dashboard", icon: LayoutDashboard }],
    },
  ];
  if (loading) {
    groups.push({
      label: "Products",
      items: [{ title: "Loading products…", url: "/dashboard", icon: LayoutGrid }],
    });
  }
  if (owned.has("mbt-pos")) {
    groups.push({
      label: "MBT POS",
      items: [
        { title: "Overview", url: "/pos", icon: Store },
        { title: "Shops", url: "/businesses", icon: Building2 },
        { title: "Tills & devices", url: "/devices", icon: MonitorSmartphone },
        { title: "Licences", url: "/license", icon: KeyRound },
        { title: "Reports", url: "/reports", icon: BarChart3 },
        { title: "Downloads", url: "/downloads", icon: Download },
        { title: "Sync & backups", url: "/backups", icon: CloudUpload },
      ],
    });
  }
  if (owned.has("pulse")) {
    groups.push({
      label: "MBT Pulse",
      items: [{ title: "Licence & downloads", url: "/pulse", icon: Activity }],
    });
  }
  if (owned.has("exam-hub")) {
    groups.push({
      label: "ExamHub Kenya",
      items: [{ title: "Licence", url: "/examhub", icon: GraduationCap }],
    });
  }
  if (owned.has("trading")) {
    groups.push({
      label: "MBT Trading",
      items: [{ title: "Trading", url: "/trading", icon: LineChart }],
    });
  }
  groups.push({
    label: "Account",
    items: [
      { title: "Account", url: "/account", icon: User },
      { title: "Billing", url: "/billing", icon: CreditCard, badge: "Soon" },
      { title: "Support", url: "/support", icon: LifeBuoy },
      { title: "Settings", url: "/settings", icon: Settings },
    ],
  });
  if (!loading && products.some((product) => !product.entitled)) {
    groups.push({
      label: "Explore",
      items: [{ title: "Other products", url: "/explore", icon: LayoutGrid }],
    });
  }
  return groups;
}

export function AppSidebar({ variant = "customer" }: { variant?: "customer" | "admin" }) {
  const { state } = useSidebar();
  const collapsed = state === "collapsed";
  const pathname = useRouterState({ select: (r) => r.location.pathname });
  const { products, isLoading } = useEntitlements();
  const groups = variant === "admin" ? adminNav : customerNav(products, isLoading);

  const isActive = (item: NavItem) => {
    if (item.url === "/admin") return pathname === "/admin";
    if (item.url === "/dashboard") return pathname === "/dashboard";
    return pathname === item.url || pathname.startsWith(item.url + "/");
  };

  return (
    <Sidebar collapsible="icon" className="border-r border-sidebar-border">
      <SidebarHeader className="border-b border-sidebar-border">
        <div className="px-2 py-2">
          <BrandLogo
            to={variant === "admin" ? "/admin" : "/dashboard"}
            variant="wordmark"
            title={variant === "admin" ? "Admin console" : "MugoByte Workspace"}
            collapsed={collapsed}
            imgClassName={collapsed ? undefined : "h-9 max-w-[172px]"}
          />
          {!collapsed && variant === "admin" ? (
            <Badge className="mt-2" variant="secondary">
              Admin console
            </Badge>
          ) : null}
        </div>
      </SidebarHeader>

      <SidebarContent>
        {groups.map((group) => (
          <SidebarGroup key={group.label}>
            {!collapsed && <SidebarGroupLabel>{group.label}</SidebarGroupLabel>}
            <SidebarGroupContent>
              <SidebarMenu>
                {group.items.map((item) => (
                  <SidebarMenuItem key={`${group.label}-${item.url}-${item.title}`}>
                    <SidebarMenuButton asChild isActive={isActive(item)} tooltip={item.title}>
                      <Link
                        to={item.url as "/dashboard"}
                        className="flex min-h-10 items-center gap-2"
                        aria-label={item.title}
                        aria-current={isActive(item) ? "page" : undefined}
                      >
                        <item.icon className="h-4 w-4 shrink-0" aria-hidden />
                        {!collapsed && <span className="flex-1 truncate">{item.title}</span>}
                        {!collapsed && item.badge ? (
                          <Badge variant="secondary" className="h-5 px-1.5 text-[10px]">
                            {item.badge}
                          </Badge>
                        ) : null}
                      </Link>
                    </SidebarMenuButton>
                  </SidebarMenuItem>
                ))}
              </SidebarMenu>
            </SidebarGroupContent>
          </SidebarGroup>
        ))}
      </SidebarContent>

      <SidebarFooter className="border-t border-sidebar-border p-2">
        {!collapsed && (
          <div className="flex items-start gap-2 rounded-lg bg-muted/40 px-2 py-2 text-[10px] text-muted-foreground">
            <HelpCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
            <span>
              {variant === "admin"
                ? "Platform-wide tools. Your own products stay in My account."
                : "Live shop ops stay on your shop tunnel. This portal is the account."}
            </span>
          </div>
        )}
      </SidebarFooter>
    </Sidebar>
  );
}
