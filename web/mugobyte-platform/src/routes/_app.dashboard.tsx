import { createFileRoute, Link } from "@tanstack/react-router";
import { ArrowUpRight, LayoutGrid } from "lucide-react";
import { PageShell, PageHeader, EmptyState } from "@/components/layout/PageShell";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { QueryNotice } from "@/components/portal/QueryNotice";
import { useAuth } from "@/lib/auth";
import { useEntitlements, type ProductEntitlement } from "@/lib/entitlements";

export const Route = createFileRoute("/_app/dashboard")({
  component: WorkspaceHome,
  head: () => ({ meta: [{ title: "Overview | MugoByte" }] }),
});

function displayName(user: { full_name?: string; username?: string; email?: string } | null) {
  if (!user) return "there";
  return user.full_name || user.username || (user.email || "").split("@")[0] || "there";
}

function sourceLabel(product: ProductEntitlement) {
  if (product.sources.includes("organization") && product.sources.includes("license")) {
    return `${product.organization_count} shop${product.organization_count === 1 ? "" : "s"} · ${product.license_count} licence${product.license_count === 1 ? "" : "s"}`;
  }
  if (product.sources.includes("organization") || product.sources.includes("local_shop")) {
    return `${product.organization_count} shop${product.organization_count === 1 ? "" : "s"}`;
  }
  if (product.license_count) {
    return `${product.license_count} licence${product.license_count === 1 ? "" : "s"}`;
  }
  return "On this account";
}

function WorkspaceHome() {
  const { user } = useAuth();
  const { products, isLoading, error, reload } = useEntitlements();
  const owned = products.filter((product) => product.entitled);
  const explore = products.filter((product) => !product.entitled);
  const name = displayName(user as { full_name?: string; username?: string; email?: string } | null);

  return (
    <PageShell>
      <PageHeader
        eyebrow="MugoByte"
        title={`Hello, ${name}`}
        description="Products on this account. Anything you do not have stays under Explore."
        actions={
          <Button variant="outline" onClick={reload}>
            Refresh
          </Button>
        }
      />

      <QueryNotice loading={isLoading} error={error} loadingLabel="Loading your products…" />

      {!isLoading && !error && owned.length === 0 ? (
        <EmptyState
          icon={LayoutGrid}
          title="No products on this account yet"
          description="When a shop or a licence is added, it shows up here. Explore lists the products MugoByte sells."
        />
      ) : null}

      {owned.length > 0 ? (
        <section className="grid gap-4 md:grid-cols-2" aria-label="Your products">
          {owned.map((product) => (
            <Card key={product.id} className="flex flex-col">
              <CardHeader>
                <CardTitle className="font-display text-xl">{product.name}</CardTitle>
                <CardDescription>{product.summary}</CardDescription>
              </CardHeader>
              <CardContent className="mt-auto space-y-3">
                <Badge variant="secondary">{sourceLabel(product)}</Badge>
                {!product.product_api && product.placeholder ? (
                  <p className="text-sm text-muted-foreground">{product.placeholder}</p>
                ) : null}
                <Button asChild>
                  <Link to={product.portal_path as "/dashboard"}>
                    Open {product.name}
                    <ArrowUpRight className="ml-1.5 h-4 w-4" aria-hidden />
                  </Link>
                </Button>
              </CardContent>
            </Card>
          ))}
        </section>
      ) : null}

      {!isLoading && !error && explore.length > 0 ? (
        <section className="space-y-3" aria-label="Explore products">
          <div>
            <h2 className="font-display text-lg font-semibold">Explore products</h2>
            <p className="text-sm text-muted-foreground">Not on your account yet.</p>
          </div>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {explore.map((product) => (
              <Card key={product.id}>
                <CardHeader className="pb-2">
                  <CardTitle className="text-base">{product.name}</CardTitle>
                  <CardDescription>Not on your account yet</CardDescription>
                </CardHeader>
                <CardContent className="flex flex-wrap gap-2">
                  {product.site_url ? (
                    <Button asChild variant="outline" size="sm">
                      <a href={product.site_url} target="_blank" rel="noreferrer">
                        Open site
                      </a>
                    </Button>
                  ) : (
                    <Button asChild variant="outline" size="sm">
                      <Link to="/explore">Details</Link>
                    </Button>
                  )}
                </CardContent>
              </Card>
            ))}
          </div>
        </section>
      ) : null}
    </PageShell>
  );
}
