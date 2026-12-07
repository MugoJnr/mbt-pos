import type { ComponentType } from "react";
import { createFileRoute, Link } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  Building2,
  Download,
  KeyRound,
  MonitorSmartphone,
  ScrollText,
  Users,
} from "lucide-react";
import { PageShell, PageHeader } from "@/components/layout/PageShell";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { QueryNotice } from "@/components/portal/QueryNotice";
import { GET, listCloudLicenses } from "@/lib/api";
import { LICENSE_PRODUCTS } from "@/lib/platform";

export const Route = createFileRoute("/_admin/admin/")({
  component: AdminDashboard,
  head: () => ({ meta: [{ title: "Admin console | MugoByte" }] }),
});

const sections: { title: string; detail: string; url: "/admin/users"; icon: ComponentType<{ className?: string }> }[] = [
  { title: "Users", detail: "Portal accounts and platform roles", url: "/admin/users", icon: Users },
  { title: "Organizations", detail: "Shops across the platform", url: "/admin/organizations" as "/admin/users", icon: Building2 },
  { title: "Licences", detail: "Seats grouped by product", url: "/admin/licenses" as "/admin/users", icon: KeyRound },
  { title: "Devices", detail: "Tills on every organization", url: "/admin/devices" as "/admin/users", icon: MonitorSmartphone },
  { title: "Releases", detail: "POS feed. Other products have none yet", url: "/admin/updates" as "/admin/users", icon: Download },
  { title: "Audit logs", detail: "Cloud security and licence history", url: "/admin/audit-logs" as "/admin/users", icon: ScrollText },
  { title: "System health", detail: "Portal process, cloud, admin access", url: "/admin/system-health" as "/admin/users", icon: Activity },
];

function AdminDashboard() {
  const licensesQ = useQuery({
    queryKey: ["admin-home-licenses"],
    queryFn: () => listCloudLicenses(),
    retry: false,
  });
  const healthQ = useQuery({
    queryKey: ["admin-home-health"],
    queryFn: () => GET<{ score?: number; overall?: string; error?: string }>("/cloud/admin/health"),
    retry: false,
  });
  const licenses = licensesQ.data?.licenses || [];
  const licenceError = licensesQ.data?.error || "";
  const healthError = healthQ.data?.error || "";

  return (
    <PageShell>
      <PageHeader
        eyebrow="Admin console"
        title="Platform overview"
        description="Users, organizations, licences, devices, releases, audit and health. Your own products are under My account."
      />
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {LICENSE_PRODUCTS.map((product) => {
          const count = licenses.filter((row) => (row.product_id || "mbt-pos").toLowerCase() === product.id).length;
          return (
            <Card key={product.id}>
              <CardHeader className="pb-2">
                <CardDescription>{product.name} licences</CardDescription>
                <CardTitle className="font-display text-3xl">
                  {licensesQ.isLoading ? "…" : licenceError ? "—" : String(count)}
                </CardTitle>
              </CardHeader>
              <CardContent className="text-xs text-muted-foreground">
                {licenceError || "Rows in the platform licence list."}
              </CardContent>
            </Card>
          );
        })}
      </div>
      <Card>
        <CardHeader>
          <CardDescription>Portal health</CardDescription>
          <CardTitle className="font-display text-3xl">
            {healthQ.isLoading ? "…" : healthQ.data?.score != null && !healthError ? `${healthQ.data.score}%` : "—"}
          </CardTitle>
        </CardHeader>
        <CardContent className="text-sm text-muted-foreground">
          {healthError || healthQ.data?.overall || "Portal checks, not a shop database."}
        </CardContent>
      </Card>
      <QueryNotice error={licenceError || healthError} />
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {sections.map((section) => (
          <Card key={section.title}>
            <CardHeader className="pb-2">
              <CardTitle className="flex items-center gap-2 text-base">
                <section.icon className="h-4 w-4 text-primary" aria-hidden />
                {section.title}
              </CardTitle>
              <CardDescription>{section.detail}</CardDescription>
            </CardHeader>
            <CardContent>
              <Button asChild variant="outline" className="w-full">
                <Link to={section.url}>Open</Link>
              </Button>
            </CardContent>
          </Card>
        ))}
      </div>
    </PageShell>
  );
}
