import { createFileRoute } from "@tanstack/react-router";
import { Unavailable } from "@/components/portal/Unavailable";

export const Route = createFileRoute("/_admin/admin/settings")({
  component: Page,
  head: () => ({ meta: [{ title: "Settings | MugoByte" }] }),
});

function Page() {
  return (
    <Unavailable
      eyebrow="Admin console"
      title="System settings"
      detail="Global platform settings are not exposed here. Shop receipt settings live on the till."
    />
  );
}
