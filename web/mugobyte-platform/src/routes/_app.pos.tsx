import { createFileRoute, Link } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import {
  BarChart3,
  CloudUpload,
  Download,
  KeyRound,
  MonitorSmartphone,
  Store,
} from "lucide-react";
import { PageShell, PageHeader } from "@/components/layout/PageShell";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { ProductSection } from "@/components/portal/ProductSection";
import { QueryNotice } from "@/components/portal/QueryNotice";
import { GET, listCloudDevices, listCloudLicenses } from "@/lib/api";

export const Route = createFileRoute("/_app/pos")({
  component: PosHome,
  head: () => ({ meta: [{ title: "MBT POS | MugoByte" }] }),
});

const links = [
  { title: "Shops", detail: "Organizations on this account", url: "/businesses", icon: Store },
  { title: "Tills & devices", detail: "Installations registered to your shops", url: "/devices", icon: MonitorSmartphone },
  { title: "Licences", detail: "POS seats, claim and transfer", url: "/license", icon: KeyRound },
  { title: "Reports", detail: "Cloud sales, stock and finance history", url: "/reports", icon: BarChart3 },
  { title: "Downloads", detail: "Windows installer and release notes", url: "/downloads", icon: Download },
  { title: "Sync & backups", detail: "Backup status from the shop service", url: "/backups", icon: CloudUpload },
];

function PosHome() {
  return (
    <ProductSection productId="mbt-pos">
      {() => <PosBody />}
    </ProductSection>
  );
}

function PosBody() {
  const devicesQ = useQuery({
    queryKey: ["pos-devices"],
    queryFn: () => listCloudDevices(),
    retry: false,
  });
  const licensesQ = useQuery({
    queryKey: ["pos-licenses"],
    queryFn: () => listCloudLicenses(),
    retry: false,
  });
  const updatesQ = useQuery({
    queryKey: ["pos-updates"],
    queryFn: () => GET<{ latest?: { version?: string }; error?: string; release_feed?: boolean }>("/cloud/updates"),
    retry: false,
  });
  const posLicences = (licensesQ.data?.licenses || []).filter(
    (row) => (row.product_id || "mbt-pos").toLowerCase() === "mbt-pos",
  );
  const deviceError = devicesQ.data?.error || "";
  const licenceError = licensesQ.data?.error || "";
  const updateError = updatesQ.data?.error || "";

  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-3">
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>POS licences</CardDescription>
            <CardTitle className="font-display text-2xl">
              {licensesQ.isLoading ? "…" : licenceError ? "—" : String(posLicences.length)}
            </CardTitle>
          </CardHeader>
          <CardContent className="text-xs text-muted-foreground">
            {licenceError || "Held seats with product MBT POS."}
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Tills</CardDescription>
            <CardTitle className="font-display text-2xl">
              {devicesQ.isLoading ? "…" : deviceError ? "—" : String(devicesQ.data?.devices?.length || 0)}
            </CardTitle>
          </CardHeader>
          <CardContent className="text-xs text-muted-foreground">
            {deviceError || "Devices returned for this organization."}
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Latest POS release</CardDescription>
            <CardTitle className="font-display text-2xl">
              {updatesQ.isLoading ? "…" : updatesQ.data?.latest?.version || "—"}
            </CardTitle>
          </CardHeader>
          <CardContent className="text-xs text-muted-foreground">
            {updateError || "From the MBT POS release feed."}
          </CardContent>
        </Card>
      </div>
      <QueryNotice error={deviceError && licenceError ? "Some POS data could not be loaded. The cards above say which." : ""} />
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {links.map((item) => (
          <Card key={item.url}>
            <CardHeader className="pb-2">
              <CardTitle className="flex items-center gap-2 text-base">
                <item.icon className="h-4 w-4 text-primary" aria-hidden />
                {item.title}
              </CardTitle>
              <CardDescription>{item.detail}</CardDescription>
            </CardHeader>
            <CardContent>
              <Button asChild variant="outline" className="w-full">
                <Link to={item.url as "/businesses"}>Open</Link>
              </Button>
            </CardContent>
          </Card>
        ))}
      </div>
    </div>
  );
}
