import { createFileRoute } from "@tanstack/react-router";
import { Unavailable } from "@/components/portal/Unavailable";

export const Route = createFileRoute("/_admin/admin/notifications")({
  component: Page,
  head: () => ({ meta: [{ title: "Notifications | MugoByte" }] }),
});

function Page() {
  return (
    <Unavailable
      eyebrow="Admin console"
      title="Platform notifications"
      detail="There is no platform-wide announcement feed. Account notifications stay on My account."
    />
  );
}
