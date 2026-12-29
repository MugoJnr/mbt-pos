import { useEffect, useRef, useState } from "react";
import { Badge, Button, Card, Input } from "@/components/ui-kit";
import { POST, PUT } from "@/lib/api";
import { notifyError, notifySuccess } from "@/lib/action-feedback";
import {
  SANDBOX_TEST_PHONE,
  baseUrlProblems,
  checkKenyanPhone,
  paymentTone,
  pollDelayMs,
  previewCallbackUrls,
  type MpesaPayment,
  type MpesaProfile,
} from "@/lib/mpesa";

export const WIZARD_STEPS = [
  "Integration mode",
  "Payment arrangement",
  "What you need from Safaricom",
  "Daraja keys",
  "Till / Paybill numbers",
  "Callback address",
  "Sandbox or Production",
  "Check connection",
  "KES 1 test payment",
  "Turn on",
] as const;

const GO_LIVE_ITEMS = [
  ["approved", "Safaricom approved my Go Live (the business administrator accepted it on the M-Pesa Org Portal)."],
  ["emailed", "Safaricom emailed me the production Consumer Key, Consumer Secret and Lipa na M-Pesa Online passkey."],
  ["https", "My public HTTPS callback address is reachable from the internet (remote access is on)."],
  ["limits", "I understand M-Pesa limits: KES 250,000 per transaction and KES 500,000 per day per customer."],
] as const;

type Form = {
  mode: "manual" | "direct";
  merchant_type: "till" | "paybill";
  name: string;
  business_name: string;
  till_number: string;
  shortcode: string;
  till_same_as_shortcode: boolean;
  paybill_number: string;
  account_reference_label: string;
  consumer_key: string;
  consumer_secret: string;
  passkey: string;
  public_base_url: string;
  environment: "sandbox" | "production";
};

function initialForm(p?: MpesaProfile | null): Form {
  return {
    mode: "direct",
    merchant_type: (p?.merchant_type === "paybill" ? "paybill" : "till"),
    name: p?.name || "",
    business_name: p?.business_name || "",
    till_number: p?.till_number || "",
    shortcode: p?.merchant_type === "till" ? (p?.shortcode || "") : "",
    till_same_as_shortcode: !!p && p.merchant_type === "till" && !!p.till_number && p.till_number === p.shortcode,
    paybill_number: p?.paybill_number || "",
    account_reference_label: p?.account_reference_label || "",
    consumer_key: "",
    consumer_secret: "",
    passkey: "",
    public_base_url: p?.public_base_url || "",
    environment: p?.environment === "production" ? "production" : "sandbox",
  };
}

function Help({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <details className="rounded-lg border border-border bg-card2 p-2 text-sm">
      <summary className="cursor-pointer font-semibold text-gold">{title}</summary>
      <div className="mt-2 space-y-1 text-text2">{children}</div>
    </details>
  );
}

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block space-y-1 text-sm">
      <span className="font-semibold">{label}</span>
      {children}
      {hint ? <span className="block text-xs text-text2">{hint}</span> : null}
    </label>
  );
}

export function MpesaSetupWizard({
  profile,
  onDone,
  onClose,
}: {
  profile?: MpesaProfile | null;
  onDone: () => void;
  onClose: () => void;
}) {
  const [step, setStep] = useState(profile ? 3 : 0);
  const [form, setForm] = useState<Form>(() => initialForm(profile));
  const [saved, setSaved] = useState<MpesaProfile | null>(profile || null);
  const [goLive, setGoLive] = useState<Record<string, boolean>>({});
  const [busy, setBusy] = useState("");
  const [authMsg, setAuthMsg] = useState("");
  const [testPhone, setTestPhone] = useState("");
  const [testPayment, setTestPayment] = useState<MpesaPayment | null>(null);
  const timer = useRef<number | undefined>(undefined);
  const editing = !!saved;

  useEffect(() => () => window.clearTimeout(timer.current), []);

  // Poll the KES 1 test payment, waiting as long as the server asks (next_poll_after_sec).
  useEffect(() => {
    window.clearTimeout(timer.current);
    if (!testPayment?.id || !testPayment.pending) return;
    timer.current = window.setTimeout(async () => {
      const next = await POST<MpesaPayment>("/mpesa/payments/" + testPayment.id + "/poll", {});
      if (next && !next.error) setTestPayment(next);
    }, pollDelayMs(testPayment));
    return () => window.clearTimeout(timer.current);
  }, [testPayment]);

  const set = <K extends keyof Form>(key: K, value: Form[K]) => setForm((f) => ({ ...f, [key]: value }));
  const goLiveOk = GO_LIVE_ITEMS.every(([k]) => goLive[k]);
  const baseProblems = baseUrlProblems(form.public_base_url);
  const urls = saved?.stk_callback_url
    ? { stk: saved.stk_callback_url, validate: saved.c2b_validation_url || "", confirm: saved.c2b_confirmation_url || "" }
    : previewCallbackUrls(form.public_base_url || "https://your-shop-address");

  function stepError(i: number): string {
    if (i === 3 && !editing && (!form.consumer_key.trim() || !form.consumer_secret.trim() || !form.passkey.trim())) {
      return "Enter the Consumer Key, Consumer Secret and Passkey.";
    }
    if (i === 4) {
      if (form.merchant_type === "till") {
        if (!/^\d{5,8}$/.test(form.till_number.trim())) return "Enter the Till number (5 to 8 digits, on the green Lipa na M-Pesa sticker).";
        if (!form.till_same_as_shortcode && !/^\d{5,8}$/.test(form.shortcode.trim())) {
          return "Enter the Store / Head Office number (5 to 8 digits), or tick 'My Till number is also my shortcode'.";
        }
      } else if (!/^\d{5,8}$/.test(form.paybill_number.trim())) return "Enter the Paybill number (5 to 8 digits).";
    }
    if (i === 5 && baseProblems.length && !(editing && !form.public_base_url)) return baseProblems[0];
    if (i === 6 && form.environment === "production" && !goLiveOk) return "Tick every Go-Live item before choosing Production.";
    return "";
  }

  function next() {
    const err = stepError(step);
    if (err) {
      notifyError(err);
      return;
    }
    setStep((s) => Math.min(WIZARD_STEPS.length - 1, s + 1));
  }

  function payload() {
    const body: Record<string, unknown> = {
      mode: "direct",
      merchant_type: form.merchant_type,
      name: form.name.trim() || undefined,
      business_name: form.business_name.trim() || undefined,
      account_reference_label: form.account_reference_label.trim() || undefined,
      environment: form.environment,
    };
    if (form.merchant_type === "till") {
      body.till_number = form.till_number.trim();
      body.shortcode = form.till_same_as_shortcode ? form.till_number.trim() : form.shortcode.trim();
      body.till_same_as_shortcode = form.till_same_as_shortcode;
    } else {
      body.paybill_number = form.paybill_number.trim();
    }
    if (form.public_base_url.trim()) body.public_base_url = form.public_base_url.trim();
    if (form.environment === "production") body.go_live_confirmed = goLiveOk;
    // Secrets are write-only. Blank on edit keeps the saved ones.
    for (const k of ["consumer_key", "consumer_secret", "passkey"] as const) {
      if (form[k].trim()) body[k] = form[k].trim();
    }
    return body;
  }

  async function save() {
    for (let i = 3; i <= 6; i++) {
      const err = stepError(i);
      if (err) {
        setStep(i);
        notifyError(err);
        return;
      }
    }
    setBusy("save");
    const result = saved
      ? await PUT<MpesaProfile>("/mpesa/profiles/" + saved.id, payload())
      : await POST<MpesaProfile>("/mpesa/profiles", payload());
    setBusy("");
    // Clear the secret inputs right away: they are never kept in the browser.
    setForm((f) => ({ ...f, consumer_key: "", consumer_secret: "", passkey: "" }));
    if (!result || result.error) {
      notifyError(result?.error || "The profile was not saved.");
      return;
    }
    setSaved(result);
    notifySuccess("Saved. The keys are stored encrypted on the shop computer and are not shown again.");
    setStep(7);
    onDone();
  }

  async function act(kind: "auth" | "test" | "activate" | "c2b" | "rotate") {
    if (!saved) return;
    setBusy(kind);
    try {
      if (kind === "auth") {
        const r = await POST<Record<string, any>>("/mpesa/profiles/" + saved.id + "/authenticate", {});
        setAuthMsg(r?.error ? "✗ " + r.error : "✓ " + (r?.message || "Safaricom accepted the keys."));
        if (r?.error) notifyError(r.error);
        else notifySuccess(r?.message || "Connection OK");
      } else if (kind === "test") {
        let phone = testPhone.trim();
        if (phone) {
          const check = checkKenyanPhone(phone);
          if (!check.ok) {
            notifyError(check.error);
            return;
          }
          phone = check.msisdn;
        } else if (saved.environment === "production") {
          notifyError("Enter your own phone number for the KES 1 production test.");
          return;
        }
        const r = await POST<MpesaPayment>("/mpesa/profiles/" + saved.id + "/test-stk", { phone, idempotency_key: crypto.randomUUID() });
        if (!r || r.error) notifyError(r?.error || "The test prompt was not sent.");
        else setTestPayment(r);
      } else if (kind === "activate") {
        const r = await POST<MpesaProfile>("/mpesa/profiles/" + saved.id + "/activate", { make_default: true });
        if (!r || r.error) notifyError(r?.error || "Not turned on.");
        else {
          setSaved(r);
          notifySuccess("M-Pesa phone prompts are on for this shop.");
        }
      } else if (kind === "c2b") {
        const force = saved.environment === "production" && saved.c2b_registered
          ? window.confirm("Production C2B addresses can be registered once. Only continue if you deleted them in the Daraja portal first.")
          : false;
        const r = await POST<Record<string, any>>("/mpesa/profiles/" + saved.id + "/register-c2b", { response_type: "Completed", force });
        if (!r || r.error) notifyError(r?.error || "C2B addresses were not registered.");
        else notifySuccess("C2B addresses registered with Safaricom.");
      } else if (kind === "rotate") {
        if (!window.confirm("Make a new secret callback address? Register C2B again afterwards (production: delete the old URLs in the Daraja portal first).")) return;
        const r = await PUT<MpesaProfile>("/mpesa/profiles/" + saved.id, { rotate_callback_token: true });
        if (!r || r.error) notifyError(r?.error || "Not changed.");
        else {
          setSaved(r);
          notifySuccess("New callback address made.");
        }
      }
      onDone();
    } finally {
      setBusy("");
    }
  }

  const body = (() => {
    switch (step) {
      case 0:
        return (
          <div className="space-y-2">
            <p>How do you want to take M-Pesa?</p>
            <label className="flex gap-2"><input type="radio" checked={form.mode === "manual"} onChange={() => set("mode", "manual")} />
              <span><b>Manual M-Pesa code only.</b> The customer pays your Till or Paybill from their phone and the cashier types the M-Pesa code. No Safaricom developer account needed. A manager checks the codes against the statement.</span></label>
            <label className="flex gap-2"><input type="radio" checked={form.mode === "direct"} onChange={() => set("mode", "direct")} />
              <span><b>Phone prompt (Safaricom Daraja STK Push, recommended).</b> The till sends the "Enter M-Pesa PIN" prompt to the customer's phone and Safaricom confirms the payment automatically. Optional C2B also records customers who pay without a prompt.</span></label>
            <Help title="Advanced: legacy payment gateway">
              <p>Only for shops already using the separate MugoByte payment gateway. Its address lives in Settings → M-Pesa → Advanced. New shops should use the phone prompt above.</p>
            </Help>
          </div>
        );
      case 1:
        return (
          <div className="space-y-2">
            <p>Which M-Pesa business number do you have?</p>
            <label className="flex gap-2"><input type="radio" checked={form.merchant_type === "till"} onChange={() => set("merchant_type", "till")} />
              <span><b>Buy Goods Till</b> (most shops). The number on your green Lipa na M-Pesa sticker. Safaricom also gives a <b>Store / Head Office number</b> (the shortcode used at Go Live) — sometimes it is the same as the Till.</span></label>
            <label className="flex gap-2"><input type="radio" checked={form.merchant_type === "paybill"} onChange={() => set("merchant_type", "paybill")} />
              <span><b>Paybill</b>. Customers enter a business number and an account number.</span></label>
            <p className="text-xs text-text2">Pochi la Biashara or a personal number cannot receive phone prompts. Use Manual M-Pesa for those.</p>
          </div>
        );
      case 2:
        return (
          <div className="space-y-2 text-sm">
            <p>Checklist before you continue:</p>
            <ol className="list-decimal pl-5 space-y-1 text-text2">
              <li>Create a free Daraja account at <a className="text-gold" href="https://developer.safaricom.co.ke" target="_blank" rel="noreferrer">developer.safaricom.co.ke</a>.</li>
              <li>Under <b>My Apps</b>, create an app and tick <b>M-Pesa Express (Lipa na M-Pesa Online)</b> and <b>M-Pesa Sandbox / C2B</b>.</li>
              <li>Open the app: copy the <b>Consumer Key</b> and <b>Consumer Secret</b>.</li>
              <li>For testing, the sandbox shortcode is <b>174379</b> and its passkey is on the Daraja <b>Test Credentials / Simulator</b> page.</li>
              <li>For real money: on the Daraja portal choose <b>Go Live</b>, verify with the OTP sent to the M-Pesa business administrator, and wait for Safaricom to email the <b>production keys and Lipa na M-Pesa Online passkey</b>.</li>
              <li>The shop needs a public HTTPS address (Settings → Remote access) so Safaricom can call back.</li>
            </ol>
          </div>
        );
      case 3:
        return (
          <div className="grid gap-2 md:grid-cols-3">
            <Field label="Consumer Key" hint={editing && saved?.key_hint ? "Saved " + saved.key_hint + ". Leave blank to keep it." : "From your Daraja app page."}>
              <Input type="password" autoComplete="off" value={form.consumer_key} onChange={(e) => set("consumer_key", e.target.value)} placeholder={editing ? "Leave blank to keep" : ""} />
            </Field>
            <Field label="Consumer Secret" hint={editing ? "Leave blank to keep the saved secret." : "Shown next to the key. Never shared."}>
              <Input type="password" autoComplete="off" value={form.consumer_secret} onChange={(e) => set("consumer_secret", e.target.value)} placeholder={editing ? "Leave blank to keep" : ""} />
            </Field>
            <Field label="Lipa na M-Pesa Online Passkey" hint={editing ? "Leave blank to keep the saved passkey." : "Sandbox: Test Credentials page. Production: emailed after Go Live."}>
              <Input type="password" autoComplete="off" value={form.passkey} onChange={(e) => set("passkey", e.target.value)} placeholder={editing ? "Leave blank to keep" : ""} />
            </Field>
            <p className="md:col-span-3 text-xs text-text2">These are sent once, stored encrypted on the shop computer, and never shown again in any browser or report.</p>
          </div>
        );
      case 4:
        return (
          <div className="grid gap-2 md:grid-cols-2">
            {form.merchant_type === "till" ? (
              <>
                <Field label="Till number" hint="On the green Lipa na M-Pesa sticker.">
                  <Input inputMode="numeric" value={form.till_number} onChange={(e) => set("till_number", e.target.value)} />
                </Field>
                <Field label="Store / Head Office number (shortcode)" hint="The shortcode Safaricom used at Go Live. Sandbox: 174379.">
                  <Input inputMode="numeric" disabled={form.till_same_as_shortcode} value={form.till_same_as_shortcode ? form.till_number : form.shortcode} onChange={(e) => set("shortcode", e.target.value)} />
                </Field>
                <label className="md:col-span-2 flex items-center gap-2 text-sm"><input type="checkbox" checked={form.till_same_as_shortcode} onChange={(e) => set("till_same_as_shortcode", e.target.checked)} />My Till number is also my shortcode</label>
              </>
            ) : (
              <>
                <Field label="Paybill number"><Input inputMode="numeric" value={form.paybill_number} onChange={(e) => set("paybill_number", e.target.value)} /></Field>
                <Field label="Account reference label" hint="What customers see as the account (max 12 characters on the prompt), e.g. Invoice."><Input value={form.account_reference_label} onChange={(e) => set("account_reference_label", e.target.value)} /></Field>
              </>
            )}
            <Field label="Receipt name" hint="Business name printed on receipts."><Input value={form.business_name} onChange={(e) => set("business_name", e.target.value)} /></Field>
            <Field label="Profile name (optional)"><Input value={form.name} onChange={(e) => set("name", e.target.value)} placeholder="e.g. Main shop till" /></Field>
          </div>
        );
      case 5:
        return (
          <div className="space-y-2 text-sm">
            <Field label="Public HTTPS address of this shop" hint={editing ? "Leave as is to keep the saved address." : "Your remote-access address from Settings → Remote access, e.g. https://shop.example.com"}>
              <Input value={form.public_base_url} onChange={(e) => set("public_base_url", e.target.value)} placeholder="https://shop.example.com" />
            </Field>
            {form.public_base_url && baseProblems.length ? <ul className="list-disc pl-5 text-warn">{baseProblems.map((p) => <li key={p}>{p}</li>)}</ul> : null}
            <div className="rounded-lg border border-border bg-card2 p-2 font-mono text-xs break-all space-y-1">
              <div>STK callback: {urls.stk}</div>
              <div>C2B validation: {urls.validate}</div>
              <div>C2B confirmation: {urls.confirm}</div>
            </div>
            <p className="text-xs text-text2">The token at the end is secret and unique to this profile. Safaricom refuses C2B addresses containing words like "mpesa" or "safaricom", so MBT's addresses never use them.</p>
            {saved ? (
              <div className="flex flex-wrap gap-2">
                <Button type="button" variant="secondary" disabled={!!busy} onClick={() => void act("c2b")}>Register C2B URLs</Button>
                <Button type="button" variant="ghost" disabled={!!busy} onClick={() => void act("rotate")}>Rotate callback token</Button>
              </div>
            ) : <p className="text-xs text-text2">Register C2B URLs and Rotate callback token become available after the profile is saved.</p>}
          </div>
        );
      case 6:
        return (
          <div className="space-y-2 text-sm">
            <label className="flex gap-2"><input type="radio" checked={form.environment === "sandbox"} onChange={() => set("environment", "sandbox")} /><span><b>Sandbox</b> — test money only. Use the sandbox keys and shortcode 174379.</span></label>
            <label className="flex gap-2"><input type="radio" checked={form.environment === "production"} onChange={() => set("environment", "production")} /><span><b>Production</b> — real customers, real money.</span></label>
            {form.environment === "production" ? (
              <div className="rounded-lg border border-gold/40 p-2 space-y-1" data-testid="go-live-checklist">
                <div className="font-semibold">Go-Live checklist (all required)</div>
                {GO_LIVE_ITEMS.map(([k, label]) => (
                  <label key={k} className="flex gap-2"><input type="checkbox" checked={!!goLive[k]} onChange={(e) => setGoLive((g) => ({ ...g, [k]: e.target.checked }))} />{label}</label>
                ))}
              </div>
            ) : null}
            <Button type="button" variant="primary" disabled={!!busy} onClick={() => void save()}>{busy === "save" ? "Saving…" : editing ? "Save changes" : "Save profile"}</Button>
          </div>
        );
      case 7:
        return (
          <div className="space-y-2 text-sm">
            <p>Ask Safaricom to sign in with these keys. This does not move money.</p>
            <Button type="button" variant="primary" disabled={!saved || !!busy} onClick={() => void act("auth")}>{busy === "auth" ? "Checking…" : "Check connection"}</Button>
            {authMsg ? <p className={authMsg.startsWith("✓") ? "text-ok" : "text-err"}>{authMsg}</p> : null}
            {!saved ? <p className="text-warn">Save the profile first (step 7).</p> : null}
          </div>
        );
      case 8:
        return (
          <div className="space-y-2 text-sm">
            <p>Send a KES 1 prompt and complete it on the phone. It proves the passkey, shortcode, callback and status check all work. It never creates a sale.</p>
            <Field label="Phone for the test" hint={saved?.environment === "production" ? "Your own Safaricom number (required in production)." : "Leave blank to use the sandbox test number " + SANDBOX_TEST_PHONE + "."}>
              <Input value={testPhone} onChange={(e) => setTestPhone(e.target.value)} placeholder="07XX XXX XXX" />
            </Field>
            <Button type="button" variant="primary" disabled={!saved || !!busy || !!testPayment?.pending} onClick={() => void act("test")}>Send KES 1 test payment</Button>
            {testPayment ? (
              <div className="flex items-center gap-2"><Badge tone={paymentTone(testPayment.state)}>{testPayment.state}</Badge><span>{testPayment.customer_message}</span></div>
            ) : null}
          </div>
        );
      default:
        return (
          <div className="space-y-2 text-sm">
            <p>Turn the profile on and make it this shop's default. The receipt Till / Paybill numbers update to match.</p>
            <Button type="button" variant="success" disabled={!saved || !!busy} onClick={() => void act("activate")}>Activate integration</Button>
            {saved?.status === "active" ? <p className="text-ok">✓ Active{saved.is_default ? " and default" : ""}.</p> : null}
            <p className="text-xs text-text2">Optional: register C2B URLs (step 6) so payments made straight to the Till/Paybill are recorded too.</p>
          </div>
        );
    }
  })();

  const manualDone = step === 0 && form.mode === "manual";

  return (
    <Card className="mb-4" id="mpesa-setup">
      <div className="p-4 space-y-3" data-testid="mpesa-wizard">
        <div className="flex items-center justify-between gap-2">
          <div className="font-semibold">{editing ? "Edit / reconnect M-Pesa profile" : "M-Pesa setup"}</div>
          <Button type="button" variant="ghost" onClick={onClose}>Close</Button>
        </div>
        <ol className="flex flex-wrap gap-1 text-[11px]">
          {WIZARD_STEPS.map((label, i) => (
            <li key={label}>
              <button type="button" onClick={() => setStep(i)} className={"rounded-md border px-2 py-0.5 " + (i === step ? "border-gold bg-gold/15 text-gold" : i < step ? "border-ok/40 text-ok" : "border-border text-text2")}>
                {i + 1}. {label}
              </button>
            </li>
          ))}
        </ol>
        <div className="font-semibold">Step {step + 1} of {WIZARD_STEPS.length}: {WIZARD_STEPS[step]}</div>
        {body}
        <div className="flex justify-between pt-2">
          <Button type="button" variant="secondary" disabled={step === 0} onClick={() => setStep((s) => Math.max(0, s - 1))}>Back</Button>
          {manualDone ? (
            <Button type="button" variant="primary" onClick={() => { notifySuccess("Manual M-Pesa is ready. Set the receipt Till/Paybill in Settings."); onClose(); }}>Finish (manual only)</Button>
          ) : step < WIZARD_STEPS.length - 1 ? (
            <Button type="button" variant="primary" onClick={next}>Next</Button>
          ) : (
            <Button type="button" variant="primary" onClick={onClose}>Done</Button>
          )}
        </div>
      </div>
    </Card>
  );
}
