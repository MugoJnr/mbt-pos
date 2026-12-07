import { createFileRoute, Link } from "@tanstack/react-router";
import { PageShell, PageHeader } from "@/components/layout/PageShell";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { QueryNotice } from "@/components/portal/QueryNotice";
import { useEntitlements } from "@/lib/entitlements";

export const Route = createFileRoute("/_app/explore")({
  component: ExplorePage,
  head: () => ({ meta: [{ title: "Explore products | MugoByte" }] }),
});

function ExplorePage() {
  const { products, isLoading, error } = useEntitlements();
  const missing = products.filter((product) => !product.entitled);

  return (
    <PageShell>
      <PageHeader
        eyebrow="Explore"
        title="Other MugoByte products"
        description="These are not on your account. Nothing here is sample usage or a trial seat."
      />
      <QueryNotice loading={isLoading} error={error} />
      {!isLoading && !error && missing.length === 0 ? (
        <p className="text-sm text-muted-foreground">Every portal product is already on this account.</p>
      ) : null}
      <div className="grid gap-4 md:grid-cols-2">
        {missing.map((product) => (
          <Card key={product.id}>
            <CardHeader>
              <div className="flex items-center justify-between gap-2">
                <CardTitle className="font-display text-lg">{product.name}</CardTitle>
                <Badge variant="outline">Not on your account yet</Badge>
              </div>
              <CardDescription>{product.placeholder || product.summary}</CardDescription>
            </CardHeader>
            <CardContent className="flex flex-wrap gap-2">
              {product.site_url ? (
                <Button asChild>
                  <a href={product.site_url} target="_blank" rel="noreferrer">
                    Open {product.name}
                  </a>
                </Button>
              ) : (
                <p className="text-sm text-muted-foreground">No public product site is configured in the portal.</p>
              )}
              <Button asChild variant="outline">
                <Link to="/support">Ask support</Link>
              </Button>
            </CardContent>
          </Card>
        ))}
      </div>
    </PageShell>
  );
}
