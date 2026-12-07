import { createFileRoute } from "@tanstack/react-router";
import { Unavailable } from "@/components/portal/Unavailable";

export const Route = createFileRoute("/_admin/admin/backups")({
  component: Page,
  head: () => ({ meta: [{ title: "Backups | MugoByte" }] }),
});

function Page() {
  return (
    <Unavailable
      eyebrow="Admin console"
      title="Platform backups"
      detail="There is no platform-wide backup list. A shop's own backup status stays under MBT POS → Sync & backups."
    />
  );
}
