import { PageShell, PageHeader } from "@/components/layout/PageShell";
import { Card, CardContent } from "@/components/ui/card";

export function Unavailable({
  eyebrow,
  title,
  detail,
}: {
  eyebrow: string;
  title: string;
  detail: string;
}) {
  return (
    <PageShell>
      <PageHeader eyebrow={eyebrow} title={title} description={detail} />
      <Card>
        <CardContent className="p-6 text-sm text-muted-foreground">
          This section is not connected. Nothing here is live data.
        </CardContent>
      </Card>
    </PageShell>
  );
}
