import { createFileRoute } from "@tanstack/react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { MonitorSmartphone, RefreshCw, Wifi } from "lucide-react";
import { toast } from "sonner";
import { PageShell, PageHeader } from "@/components/layout/PageShell";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { GET, issueCloudCommand, type CloudDevice } from "@/lib/api";
import { QueryNotice } from "@/components/portal/QueryNotice";

export const Route = createFileRoute("/_admin/admin/devices")({
  component: Page,
  head: () => ({ meta: [{ title: "Devices | MugoByte" }] }),
});

function Page() {
  const qc = useQueryClient();
  const devicesQ = useQuery({
    queryKey: ["cloud-devices-admin"],
    queryFn: () => GET<{ devices?: CloudDevice[]; error?: string }>("/cloud/admin/devices"),
    retry: false,
  });
  const deviceError = devicesQ.data?.error || "";
  const devices: CloudDevice[] = devicesQ.data?.devices || [];
  const online = devices.filter((d) => d.is_active !== false).length;

  const cmdMut = useMutation({
    mutationFn: ({ deviceId, command }: { deviceId: string; command: string }) =>
      issueCloudCommand(deviceId, command, {}, devices.find((row) => (row.device_id || row.id) === deviceId)?.org_id),
    onSuccess: (res, vars) => {
      if (res?.error) {
        toast.error(res.error);
        return;
      }
      toast.success("Command queued", {
        description: vars.command === "run_backup"
          ? "The till has not uploaded a backup yet. A queued command is not a completed backup."
          : "The till will apply it on its next check.",
      });
      qc.invalidateQueries({ queryKey: ["cloud-devices-admin"] });
    },
  });

  return (
    <PageShell>
      <PageHeader
        eyebrow="Admin"
        title="Devices"
        description="Tills across organizations. Hardware fingerprints are not included in this list."
        actions={
          <Button variant="outline" onClick={() => devicesQ.refetch()}>
            <RefreshCw className="mr-1.5 h-4 w-4" />Refresh
          </Button>
        }
      />

      <div className="mb-4 grid gap-4 sm:grid-cols-3">
        <Card><CardContent className="p-5"><div className="text-xs uppercase text-muted-foreground">Total</div><div className="mt-1 font-display text-2xl font-semibold">{devices.length}</div></CardContent></Card>
        <Card><CardContent className="p-5"><div className="text-xs uppercase text-muted-foreground">Active</div><div className="mt-1 font-display text-2xl font-semibold">{online}</div></CardContent></Card>
        <Card><CardContent className="p-5"><div className="text-xs uppercase text-muted-foreground">Inactive</div><div className="mt-1 font-display text-2xl font-semibold">{devices.length - online}</div></CardContent></Card>
      </div>

      <QueryNotice loading={devicesQ.isLoading} error={deviceError} loadingLabel="Loading devices…" />
      <Card>
        <CardHeader>
          <CardTitle className="font-display">Device roster</CardTitle>
          <CardDescription>OS, version, last seen — remote commands poll every 30s on desktop.</CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          {devicesQ.isLoading || deviceError ? null : devices.length === 0 ? (
            <p className="text-sm text-muted-foreground">No devices registered yet.</p>
          ) : devices.map((d) => (
            <div key={d.id || d.device_id} className="flex flex-wrap items-start gap-3 rounded-xl border border-border/70 p-4">
              <div className="grid h-9 w-9 place-items-center rounded-lg bg-primary/10 text-primary">
                <MonitorSmartphone className="h-4 w-4" />
              </div>
              <div className="min-w-0 flex-1">
                <div className="font-medium">{d.computer_name || d.hostname || "Device"}</div>
                <div className="truncate font-mono text-xs text-muted-foreground">{d.device_id}</div>
                <div className="mt-1 text-xs text-muted-foreground">
                  {d.os_info || d.platform || "—"} · v{d.mbt_version || "—"} · last seen {d.last_seen_at ? new Date(d.last_seen_at).toLocaleString() : "never"}
                </div>
              </div>
              <Badge variant={d.is_active === false ? "secondary" : "default"}>
                {d.is_active === false ? "Offline" : "Online"}
              </Badge>
              <div className="flex w-full flex-wrap gap-1.5 sm:w-auto">
                <Button
                  size="sm"
                  variant="outline"
                  disabled={!d.device_id || cmdMut.isPending}
                  onClick={() => cmdMut.mutate({ deviceId: d.device_id!, command: "force_validate" })}
                >
                  <Wifi className="mr-1 h-3.5 w-3.5" />Force online
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={!d.device_id || cmdMut.isPending}
                  onClick={() => cmdMut.mutate({ deviceId: d.device_id!, command: "refresh_license" })}
                >
                  Refresh license
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={!d.device_id || cmdMut.isPending}
                  onClick={() => cmdMut.mutate({ deviceId: d.device_id!, command: "run_backup" })}
                >
                  Queue backup on this device
                </Button>
              </div>
            </div>
          ))}
        </CardContent>
      </Card>
    </PageShell>
  );
}
