import { createFileRoute } from "@tanstack/react-router";
import { ProductSection } from "@/components/portal/ProductSection";

export const Route = createFileRoute("/_app/trading")({
  component: TradingPage,
  head: () => ({ meta: [{ title: "MBT Trading | MugoByte" }] }),
});

function TradingPage() {
  return <ProductSection productId="trading" />;
}
