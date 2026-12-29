import { createFileRoute } from "@tanstack/react-router";
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Smartphone } from "lucide-react";
import { toast } from "sonner";
import { AppShell } from "@/components/app-shell";
import { Badge, Button, Card, Input, PageHeader } from "@/components/ui-kit";
import { MpesaStatusBanner } from "@/components/mpesa/status-banner";
import { MpesaSetupWizard } from "@/components/mpesa/setup-wizard";
import { MpesaMonitoring } from "@/components/mpesa/monitoring";
import { GET, POST, PUT } from "@/lib/api";
import { notifySuccess } from "@/lib/action-feedback";
import { useAuth } from "@/lib/auth";
import type { MpesaProfile, MpesaStatus } from "@/lib/mpesa";

export const Route = createFileRoute("/mpesa")({
  component: MpesaCentre,
});

function MpesaCentre() {
  const { user } = useAuth();
  const role = String(user?.role || "");
  const canConfigure = role === "admin" || role === "superadmin";
  const canReview = canConfigure || role === "manager";
  const blocked = role === "cashier" || role === "viewer";
  const qc = useQueryClient();
  const [wizard, setWizard] = useState<{ open: boolean; profile: MpesaProfile | null }>({ open: false, profile: null });
  const [token, setToken] = useState("");

  const status = useQuery({
    queryKey: ["mpesa-status"],
    queryFn: () => GET<MpesaStatus>("/mpesa/status"),
    enabled: !blocked,
    refetchInterval: 30000,
  });
  const profiles = useQuery({
    queryKey: ["mpesa-profiles"],
    queryFn: () => GET<{ profiles?: MpesaProfile[] }>("/mpesa/profiles"),
    enabled: !blocked,
  });
  const summary = useQuery({
    queryKey: ["mpesa-summary"],
    queryFn: () => GET<Record<string, any>>("/mpesa/summary"),
    enabled: canReview,
  });
  const diagnostics = useQuery({
    queryKey: ["mpesa-diagnostics"],
    queryFn: () => GET<Record<string, any>>("/mpesa/diagnostics"),
    enabled: canConfigure,
  });

  const refresh = () => {
    for (const key of ["mpesa-status", "mpesa-profiles", "mpesa-summary", "mpesa-diagnostics"]) void qc.invalidateQueries({ queryKey: [key] });
  };
  const rows = profiles.data?.profiles || [];
  const totals = summary.data || {};

  const check = async (id: string) => {
    const r = await POST<Record<string, any>>("/mpesa/profiles/" + id + "/authenticate", {});
    if (r?.error) toast.error(r.error);
    else notifySuccess(r?.message || "Safaricom accepted the keys.");
    refresh();
  };

  if (blocked) {
    return (
      <AppShell title="M-Pesa">
        <PageHeader eyebrow="Payments" title="M-Pesa" icon={<Smartphone className="h-4 w-4" />} description="A manager or admin manages M-Pesa. Cashiers send phone prompts from the POS screen." />
      </AppShell>
    );
  }

  return (
    <AppShell title="M-Pesa">
      <PageHeader
        eyebrow="Payments"
        title="M-Pesa"
        icon={<Smartphone className="h-4 w-4" />}
        description="Connect your Till or Paybill so customers get the M-Pesa PIN prompt on their phone. A sale is only paid once Safaricom confirms it."
        actions={canConfigure && !wizard.open ? <Button type="button" variant="primary" onClick={() => setWizard({ open: true, profile: null })}>New M-Pesa setup</Button> : undefined}
      />

      <MpesaStatusBanner
        status={status.data}
        loading={status.isLoading}
        onSetup={canConfigure ? () => setWizard({ open: true, profile: status.data?.profile ? (rows.find((p) => p.id === status.data?.profile?.id) || status.data.profile) : null }) : undefined}
        onCheck={canReview && status.data?.profile ? () => void check(String(status.data?.profile?.id)) : undefined}
      />

      {wizard.open && canConfigure ? (
        <MpesaSetupWizard
          key={wizard.profile?.id || "new"}
          profile={wizard.profile}
          onDone={refresh}
          onClose={() => { setWizard({ open: false, profile: null }); refresh(); }}
        />
      ) : null}

      {canReview ? (
        <div className="grid gap-3 md:grid-cols-5 mb-4">
          {([["verified_daraja", "Confirmed by Safaricom"], ["pending", "Waiting"], ["unknown", "Unknown"], ["late_paid", "Late paid"], ["failed", "Failed / cancelled"]] as const).map(([k, label]) => (
            <Card key={k}><div className="p-3"><div className="text-xs text-text2">{label}</div><div className="text-xl font-bold">{totals[k]?.count ?? 0}</div></div></Card>
          ))}
        </div>
      ) : null}

      <Card className="mb-4">
        <div className="p-4 space-y-2">
          <div className="font-semibold">Merchant profiles</div>
          {rows.length === 0 ? <p className="text-sm text-text2">No M-Pesa profile yet. Manual Till/Paybill numbers in Settings still print on receipts.</p> : null}
          {rows.map((row) => (
            <div key={row.id} className="flex flex-wrap items-center justify-between gap-2 border-t border-border py-2 text-sm">
              <div>
                <div className="flex flex-wrap items-center gap-2 font-semibold">
                  {row.name}
                  <Badge tone={row.status === "active" ? "ok" : "muted"}>{row.status === "active" ? "On" : row.status || "draft"}</Badge>
                  {row.is_default ? <Badge tone="gold">Default</Badge> : null}
                  <Badge tone={row.environment === "production" ? "gold" : "muted"}>{row.environment}</Badge>
                  {row.last_auth_ok ? <Badge tone="ok">Keys OK</Badge> : null}
                  {row.last_test_ok ? <Badge tone="ok">Test paid</Badge> : null}
                  {row.c2b_registered ? <Badge tone="info">C2B</Badge> : null}
                </div>
                <div className="text-text2">
                  {row.merchant_type === "paybill" ? "Paybill " + (row.paybill_number || "") : "Till " + (row.till_number || "") + " · Store " + (row.shortcode || "")}
                  {row.key_hint ? " · key " + row.key_hint : ""} · keys {row.credentials_state || "missing"}
                  {row.last_error ? " · last error: " + row.last_error : ""}
                </div>
              </div>
              <div className="flex flex-wrap gap-2">
                {canReview ? <Button type="button" variant="secondary" onClick={() => void check(row.id)}>Check connection</Button> : null}
                {canConfigure ? <Button type="button" variant="secondary" onClick={() => setWizard({ open: true, profile: row })}>Edit / troubleshoot</Button> : null}
                {canConfigure && row.status === "active" ? (
                  <Button type="button" variant="ghost" onClick={() => void POST("/mpesa/profiles/" + row.id + "/deactivate", {}).then((r) => { if (r?.error) toast.error(r.error); else toast.success("Turned off."); refresh(); })}>Turn off</Button>
                ) : null}
              </div>
            </div>
          ))}
        </div>
      </Card>

      <MpesaMonitoring canReview={canReview} />

      {canConfigure && (diagnostics.data?.service_address_set || rows.some((r) => r.mode === "gateway")) ? (
        <Card className="mb-4">
          <details className="p-4 text-sm">
            <summary className="cursor-pointer font-semibold">Advanced: legacy payment gateway</summary>
            <p className="text-text2 mt-2">{diagnostics.data?.message || ""}</p>
            <div className="flex flex-wrap gap-2 mt-2">
              <Input type="password" value={token} placeholder="Payment service token" onChange={(e) => setToken(e.target.value)} className="max-w-sm" />
              <Button type="button" variant="secondary" onClick={() => void PUT("/mpesa/service-token", { service_token: token }).then((r) => { setToken(""); if (!r || r.error) toast.error(r?.error || "Token was not saved"); else toast.success("Token saved. It is not shown again."); refresh(); })}>Save token</Button>
            </div>
          </details>
        </Card>
      ) : null}
    </AppShell>
  );
}
