import { createFileRoute } from "@tanstack/react-router";
import { Unavailable } from "@/components/portal/Unavailable";

export const Route = createFileRoute("/_admin/admin/feature-flags")({
  component: Page,
  head: () => ({ meta: [{ title: "Feature flags | MugoByte" }] }),
});

function Page() {
  return (
    <Unavailable
      eyebrow="Admin console"
      title="Feature flags"
      detail="No feature-flag service is connected. This page used to show empty tabs."
    />
  );
}
