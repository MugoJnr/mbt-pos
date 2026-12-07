import { createFileRoute } from "@tanstack/react-router";
import { ProductSection } from "@/components/portal/ProductSection";

export const Route = createFileRoute("/_app/pulse")({
  component: PulsePage,
  head: () => ({ meta: [{ title: "MBT Pulse | MugoByte" }] }),
});

function PulsePage() {
  return <ProductSection productId="pulse" />;
}
