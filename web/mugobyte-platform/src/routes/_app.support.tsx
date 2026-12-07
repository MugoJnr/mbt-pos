import { createFileRoute } from "@tanstack/react-router";
import { PageShell, PageHeader } from "@/components/layout/PageShell";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { BRAND } from "@/lib/brand";

export const Route = createFileRoute("/_app/support")({
  component: Page,
  head: () => ({ meta: [{ title: "Support | MugoByte" }] }),
});

function Page() {
  return (
    <PageShell>
      <PageHeader
        eyebrow="Account"
        title="Support"
        description="The portal does not have a ticket inbox yet. Use the docs, or write to MugoByte from the address on your licence."
      />
      <Card>
        <CardHeader>
          <CardTitle className="font-display text-base">Documentation</CardTitle>
        </CardHeader>
        <CardContent>
          <Button asChild>
            <a href={BRAND.docsUrl} target="_blank" rel="noreferrer">
              Open docs.mugobyte.com
            </a>
          </Button>
        </CardContent>
      </Card>
    </PageShell>
  );
}
