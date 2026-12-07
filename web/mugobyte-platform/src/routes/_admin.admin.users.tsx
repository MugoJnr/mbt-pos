import { createFileRoute } from "@tanstack/react-router";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { RefreshCw, ShieldCheck } from "lucide-react";
import { PageShell, PageHeader } from "@/components/layout/PageShell";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { GET } from "@/lib/api";

export const Route = createFileRoute("/_admin/admin/users")({
  component: AdminUsersPage,
  head: () => ({ meta: [{ title: "Users | MugoByte" }] }),
});

export type PortalUser = {
  id: string;
  email: string;
  full_name?: string;
  platform_role: string;
  email_confirmed?: boolean;
  banned?: boolean;
  created_at?: string;
  last_sign_in_at?: string;
};

type PortalUsersResponse = {
  users?: PortalUser[];
  platform_admin_count?: number;
  error?: string;
};

/**
 * Portal accounts come from the cloud (/api/cloud/admin/users).
 * The old page read the shop-local /api/users, which is a single shop's till
 * accounts and is not served by the cloud Portal. Shop staff are managed in
 * each shop's own dashboard under Users.
 */
function AdminUsersPage() {
  const [q, setQ] = useState("");

  const usersQ = useQuery({
    queryKey: ["admin-portal-users"],
    queryFn: () => GET<PortalUsersResponse>("/cloud/admin/users"),
  });

  const data = usersQ.data;
  const users = Array.isArray(data?.users) ? data!.users : [];
  const needle = q.trim().toLowerCase();
  const filtered = needle
    ? users.filter(
        (u) =>
          (u.email || "").toLowerCase().includes(needle) ||
          (u.full_name || "").toLowerCase().includes(needle) ||
          (u.platform_role || "").toLowerCase().includes(needle),
      )
    : users;
  const admins = data?.platform_admin_count ?? users.filter((u) => u.platform_role === "platform_admin").length;

  return (
    <PageShell>
      <PageHeader
        eyebrow="Admin"
        title="Portal users"
        description="Every MugoByte Portal account and its platform role. Only Platform Admin opens this console; a shop's POS Admin role does not."
        actions={
          <Button variant="outline" onClick={() => usersQ.refetch()}>
            <RefreshCw className="mr-1.5 h-4 w-4" />Refresh
          </Button>
        }
      />

      <Card>
        <CardHeader>
          <div className="flex items-center justify-between gap-3">
            <div>
              <CardTitle className="font-display">All Portal accounts</CardTitle>
              <CardDescription>
                {users.length} total · {admins} platform admin{admins === 1 ? "" : "s"}
              </CardDescription>
            </div>
            <Input className="h-9 w-60" placeholder="Search users…" value={q} onChange={(e) => setQ(e.target.value)} />
          </div>
        </CardHeader>
        <CardContent className="p-0">
          {usersQ.isLoading ? (
            <div className="py-12 text-center text-sm text-muted-foreground">Loading users…</div>
          ) : usersQ.error || data?.error ? (
            <div className="py-8 text-center text-sm text-destructive">
              {data?.error || "Could not load Portal users."}
            </div>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>User</TableHead>
                  <TableHead>Platform role</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Created</TableHead>
                  <TableHead>Last sign in</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {filtered.map((u) => (
                  <TableRow key={u.id}>
                    <TableCell>
                      <div className="font-medium">{u.full_name || u.email}</div>
                      <div className="text-xs text-muted-foreground">{u.email || "-"}</div>
                    </TableCell>
                    <TableCell>
                      {u.platform_role === "platform_admin" ? (
                        <Badge variant="destructive"><ShieldCheck className="mr-1 h-3 w-3" />Platform Admin</Badge>
                      ) : (
                        <Badge variant="outline">{u.platform_role || "member"}</Badge>
                      )}
                    </TableCell>
                    <TableCell>
                      <Badge variant={u.banned ? "secondary" : u.email_confirmed ? "default" : "outline"}>
                        {u.banned ? "Blocked" : u.email_confirmed ? "Active" : "Email not confirmed"}
                      </Badge>
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">{u.created_at?.slice(0, 10) || "-"}</TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      {u.last_sign_in_at?.slice(0, 16).replace("T", " ") || "Never"}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>
    </PageShell>
  );
}
