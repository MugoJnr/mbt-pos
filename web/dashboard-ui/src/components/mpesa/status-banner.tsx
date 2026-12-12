import { Badge, Button, Card } from "@/components/ui-kit";
import { MISSING_LABEL, STATE_LABEL, STATE_TONE, type MpesaState, type MpesaStatus } from "@/lib/mpesa";

const BORDER: Record<string, string> = {
  muted: "border-border",
  ok: "border-ok/40",
  warn: "border-warn/40",
  err: "border-err/40",
  info: "border-info/40",
  gold: "border-gold/40",
};

export function MpesaStatusBanner({
  status,
  loading,
  onSetup,
  onCheck,
  compact = false,
}: {
  status?: MpesaStatus | null;
  loading?: boolean;
  onSetup?: () => void;
  onCheck?: () => void;
  compact?: boolean;
}) {
  if (loading && !status) {
    return <Card className="mb-4"><div className="p-4 text-sm text-text2">Checking the M-Pesa connection…</div></Card>;
  }
  if (!status || status.error) {
    return (
      <Card className="mb-4 border-err/40">
        <div className="p-4 text-sm" data-testid="mpesa-status-banner" data-state="unavailable">
          <Badge tone="err">Status unavailable</Badge>
          <p className="mt-2 text-text2">{status?.error || "The M-Pesa status could not be loaded. Manual M-Pesa codes still work."}</p>
        </div>
      </Card>
    );
  }
  const state = (status.state || "not_configured") as MpesaState;
  const tone = STATE_TONE[state] || "muted";
  const profile = status.profile;
  return (
    <Card className={"mb-4 " + (BORDER[tone] || "")}>
      <div className="p-4 space-y-2 text-sm" data-testid="mpesa-status-banner" data-state={state}>
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-semibold">M-Pesa connection</span>
          <Badge tone={tone}>{STATE_LABEL[state] || status.label}</Badge>
          {status.environment ? <Badge tone={status.environment === "production" ? "gold" : "muted"}>{status.environment === "production" ? "Production (real money)" : "Sandbox (test money)"}</Badge> : null}
          {profile ? <span className="text-text2">{profile.name}{profile.till_number ? " · Till " + profile.till_number : ""}{profile.paybill_number ? " · Paybill " + profile.paybill_number : ""}{profile.key_hint ? " · key " + profile.key_hint : ""}</span> : null}
        </div>
        <p className="text-text">{status.message}</p>
        {status.missing?.length ? (
          <div>
            <div className="font-semibold text-warn">Still missing:</div>
            <ul className="list-disc pl-5 text-text2">
              {status.missing.map((m) => <li key={m}>{MISSING_LABEL[m] || m}</li>)}
            </ul>
          </div>
        ) : null}
        {!compact && status.next_steps?.length ? (
          <div>
            <div className="font-semibold">Next steps</div>
            <ol className="list-decimal pl-5 text-text2">
              {status.next_steps.map((s, i) => <li key={i}>{s}</li>)}
            </ol>
          </div>
        ) : null}
        {!compact && status.go_live_checklist?.length ? (
          <details>
            <summary className="cursor-pointer text-text2">Go-live checklist</summary>
            <ul className="mt-1 space-y-0.5">
              {status.go_live_checklist.map((item) => (
                <li key={item.key} className={item.done ? "text-ok" : "text-text2"}>
                  {item.done ? "✓" : "○"} {item.label}{item.note ? " (" + item.note + ")" : ""}
                </li>
              ))}
            </ul>
          </details>
        ) : null}
        <p className="text-xs text-text2">Manual M-Pesa (customer pays your Till/Paybill, cashier types the code) always keeps working.</p>
        {onSetup || onCheck ? (
          <div className="flex flex-wrap gap-2 pt-1">
            {onSetup ? <Button type="button" variant="primary" onClick={onSetup}>{profile ? "Edit / reconnect" : "Start M-Pesa setup"}</Button> : null}
            {onCheck && profile ? <Button type="button" variant="secondary" onClick={onCheck}>Check connection</Button> : null}
          </div>
        ) : null}
      </div>
    </Card>
  );
}
