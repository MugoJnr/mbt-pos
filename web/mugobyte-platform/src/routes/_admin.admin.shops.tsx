import { createFileRoute, redirect } from "@tanstack/react-router";

export const Route = createFileRoute("/_admin/admin/shops")({
  beforeLoad: () => {
    throw redirect({ to: "/admin/organizations" });
  },
});
