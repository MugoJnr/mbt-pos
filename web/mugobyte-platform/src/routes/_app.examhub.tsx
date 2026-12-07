import { createFileRoute } from "@tanstack/react-router";
import { ProductSection } from "@/components/portal/ProductSection";

export const Route = createFileRoute("/_app/examhub")({
  component: ExamHubPage,
  head: () => ({ meta: [{ title: "ExamHub Kenya | MugoByte" }] }),
});

function ExamHubPage() {
  return <ProductSection productId="exam-hub" />;
}
