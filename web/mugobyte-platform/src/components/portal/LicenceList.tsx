import { useQuery } from "@tanstack/react-query";
import { listCloudLicenses, type CloudLicense } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { QueryNotice } from "@/components/portal/QueryNotice";

export function LicenceList({ productId, productName }: { productId: string; productName: string }) {
  const query = useQuery({
    queryKey: ["product-licences", productId],
    queryFn: () => listCloudLicenses(),
    retry: false,
  });
  const error = query.data?.error || (query.error instanceof Error ? query.error.message : "");
  const rows = (query.data?.licenses || []).filter(
    (row) => (row.product_id || "mbt-pos").toLowerCase() === productId,
  );

  return (
    <Card>
      <CardHeader>
        <CardTitle className="font-display text-base">{productName} licences</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        <QueryNotice loading={query.isLoading} error={error} loadingLabel="Loading licences…" />
        {!query.isLoading && !error && rows.length === 0 ? (
          <p className="text-sm text-muted-foreground">No {productName} licence on this account.</p>
        ) : null}
        {rows.map((row) => (
          <LicenceRow key={row.id || row.license_key} row={row} />
        ))}
      </CardContent>
    </Card>
  );
}

function LicenceRow({ row }: { row: CloudLicense }) {
  return (
    <div className="rounded-lg border border-border/70 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-sm">{row.license_key || "Licence"}</span>
        <Badge variant={row.status === "active" || row.status === "trial" ? "default" : "secondary"}>
          {row.status || "unknown"}
        </Badge>
      </div>
      <p className="mt-1 text-xs text-muted-foreground">
        {row.plan || "plan not set"}
        {row.expires_at ? ` · expires ${new Date(row.expires_at).toLocaleDateString()}` : ""}
      </p>
    </div>
  );
}
