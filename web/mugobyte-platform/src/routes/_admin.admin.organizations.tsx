import { createFileRoute } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { Building2, RefreshCw } from "lucide-react";
import { PageShell, PageHeader, EmptyState } from "@/components/layout/PageShell";
import { Card, CardContent } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { QueryNotice } from "@/components/portal/QueryNotice";
import { GET } from "@/lib/api";

export const Route = createFileRoute("/_admin/admin/organizations")({
  component: OrganizationsPage,
  head: () => ({ meta: [{ title: "Organizations | MugoByte" }] }),
});

type OrgRow = {
  id: string;
  name: string;
  slug?: string;
  plan?: string;
  status?: string;
  created_at?: string;
};

function OrganizationsPage() {
  const query = useQuery({
    queryKey: ["admin-organizations"],
    queryFn: () => GET<{ organizations?: OrgRow[]; error?: string; count?: number }>("/cloud/admin/organizations"),
    retry: false,
  });
  const error = query.data?.error || (query.error instanceof Error ? query.error.message : "");
  const orgs = query.data?.organizations || [];

  return (
    <PageShell>
      <PageHeader
        eyebrow="Admin console"
        title="Organizations"
        description="Every shop organization on the platform. This is not the till settings of one install."
        actions={
          <Button variant="outline" onClick={() => query.refetch()} disabled={query.isFetching}>
            <RefreshCw className={`mr-1.5 h-4 w-4 ${query.isFetching ? "animate-spin" : ""}`} aria-hidden />
            Refresh
          </Button>
        }
      />
      <QueryNotice loading={query.isLoading} error={error} loadingLabel="Loading organizations…" />
      {!query.isLoading && !error && orgs.length === 0 ? (
        <EmptyState icon={Building2} title="No organizations" description="The platform list is empty." />
      ) : null}
      <div className="grid gap-3">
        {orgs.map((org) => (
          <Card key={org.id}>
            <CardContent className="flex flex-col gap-2 p-4 sm:flex-row sm:items-center sm:justify-between">
              <div className="min-w-0">
                <div className="font-medium">{org.name || "Untitled organization"}</div>
                <div className="truncate font-mono text-xs text-muted-foreground">{org.slug || org.id}</div>
              </div>
              <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                <Badge variant="outline">{org.plan || "no plan"}</Badge>
                <Badge variant="secondary">{org.status || "unknown"}</Badge>
                {org.created_at ? <span>{new Date(org.created_at).toLocaleDateString()}</span> : null}
              </div>
            </CardContent>
          </Card>
        ))}
      </div>
    </PageShell>
  );
}
