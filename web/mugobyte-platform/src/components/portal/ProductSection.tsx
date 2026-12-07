import type { ReactNode } from "react";
import { Link } from "@tanstack/react-router";
import { PageShell, PageHeader, EmptyState } from "@/components/layout/PageShell";
import { Button } from "@/components/ui/button";
import { LicenceList } from "@/components/portal/LicenceList";
import { QueryNotice } from "@/components/portal/QueryNotice";
import { productById, useEntitlements, type ProductEntitlement } from "@/lib/entitlements";
import { LayoutGrid } from "lucide-react";

export function ProductSection({
  productId,
  children,
}: {
  productId: string;
  children?: (product: ProductEntitlement) => ReactNode;
}) {
  const { products, isLoading, error, reload } = useEntitlements();
  const product = productById(products, productId);

  return (
    <PageShell>
      <PageHeader
        eyebrow="Product"
        title={product?.name || "Product"}
        description={product?.summary || "Loading this product…"}
        actions={
          <Button asChild variant="outline">
            <Link to="/dashboard">Overview</Link>
          </Button>
        }
      />
      <QueryNotice loading={isLoading} error={error} loadingLabel="Loading your account…" />
      {!isLoading && !error && product && !product.entitled ? (
        <EmptyState
          icon={LayoutGrid}
          title="Not on your account yet"
          description={product.placeholder || product.summary}
          actionLabel={product.site_url ? `Open ${product.name}` : undefined}
          onAction={
            product.site_url
              ? () => {
                  window.open(product.site_url, "_blank", "noopener,noreferrer");
                }
              : undefined
          }
        />
      ) : null}
      {!isLoading && !error && !product ? (
        <p className="text-sm text-muted-foreground" role="status">
          This product is not in the portal catalog.
          <Button variant="link" className="px-2" onClick={reload}>
            Retry
          </Button>
        </p>
      ) : null}
      {product?.entitled ? (
        <div className="space-y-4">
          {product.placeholder ? (
            <p className="rounded-xl border border-border bg-muted/40 px-4 py-3 text-sm text-muted-foreground">
              {product.placeholder}
              {product.site_url ? (
                <>
                  {" "}
                  <a className="font-medium text-foreground underline" href={product.site_url} target="_blank" rel="noreferrer">
                    Open {product.name}
                  </a>
                </>
              ) : null}
            </p>
          ) : null}
          {children ? children(product) : <LicenceList productId={product.id} productName={product.name} />}
        </div>
      ) : null}
    </PageShell>
  );
}
