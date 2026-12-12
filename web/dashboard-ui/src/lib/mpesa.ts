// Shared M-Pesa helpers for the Web Dashboard (3.1.114). No secrets are ever kept here.

export type MpesaState =
  | "not_configured"
  | "configuration_incomplete"
  | "testing"
  | "connected"
  | "production_active"
  | "connection_error"
  | "credentials_invalid";

export type ChecklistItem = { key: string; label: string; done: boolean; note?: string };

export type MpesaStatus = {
  state: MpesaState;
  label: string;
  message: string;
  next_steps: string[];
  missing: string[];
  profile: MpesaProfile | null;
  environment: string | null;
  callback_urls?: { stk_callback_url?: string; c2b_validation_url?: string; c2b_confirmation_url?: string };
  go_live_checklist?: ChecklistItem[];
  stk_available: boolean;
  manual_checkout: boolean;
  error?: string;
};

export type MpesaProfile = {
  id: string;
  name: string;
  merchant_type: string;
  till_number?: string;
  paybill_number?: string;
  shortcode?: string;
  business_name?: string;
  account_reference_label?: string;
  public_base_url?: string;
  status?: string;
  is_default?: boolean;
  environment?: string;
  mode?: string;
  key_hint?: string;
  credentials_state?: string;
  credentials_stored?: boolean;
  go_live_confirmed?: boolean;
  c2b_registered?: boolean;
  last_auth_ok?: boolean | null;
  last_test_ok?: boolean | null;
  last_error?: string | null;
  stk_callback_url?: string;
  c2b_validation_url?: string;
  c2b_confirmation_url?: string;
  error?: string;
};

export type MpesaPayment = {
  id: string;
  kind?: string;
  state?: string;
  verification?: string;
  amount_shillings?: number;
  phone_masked?: string;
  receipt_code?: string;
  sale_reference?: string;
  sale_receipt?: string;
  customer_message?: string;
  simulated?: boolean;
  created_at?: string;
  updated_at?: string;
  pending?: boolean;
  final?: boolean;
  retry_allowed?: boolean;
  next_poll_after_sec?: number;
  late_paid_alert?: boolean;
  late_paid_resolved?: boolean;
  released?: number | boolean;
  error?: string;
};

export const STATE_TONE: Record<MpesaState, "muted" | "ok" | "warn" | "err" | "info" | "gold"> = {
  not_configured: "muted",
  configuration_incomplete: "warn",
  testing: "info",
  connected: "ok",
  production_active: "gold",
  connection_error: "err",
  credentials_invalid: "err",
};

export const STATE_LABEL: Record<MpesaState, string> = {
  not_configured: "Not configured",
  configuration_incomplete: "Configuration incomplete",
  testing: "Testing",
  connected: "Connected",
  production_active: "Production active",
  connection_error: "Connection error",
  credentials_invalid: "Credentials invalid",
};

export const MISSING_LABEL: Record<string, string> = {
  shortcode: "Store / Head Office or Paybill number (shortcode)",
  till_number: "Till number",
  paybill_number: "Paybill number",
  credentials: "Consumer Key, Consumer Secret and Passkey",
  credentials_unreadable: "Daraja keys (cannot be read on this computer: re-enter them)",
  callback_url: "Public HTTPS address Safaricom calls back",
  go_live_confirmed: "Go-Live confirmation (production only)",
};

export const CALLBACK_PATHS = {
  stk: "/api/payments/mobile/stk/callback/",
  validate: "/api/payments/mobile/c2b/validate/",
  confirm: "/api/payments/mobile/c2b/confirm/",
};

export const FORBIDDEN_URL_WORDS = ["m-pesa", "mpesa", "safaricom", "exe", "exec", "cmd", "sql", "query"];

export const SANDBOX_TEST_PHONE = "254708374149";

export const PENDING_STATES = ["sending", "prompt_sent", "waiting", "preparing"];
export const RETRY_STATES = ["failed", "cancelled", "timeout", "rejected"];

/** Same rules as backend.mpesa_service.normalize_phone. */
export function checkKenyanPhone(raw: string): { ok: true; msisdn: string } | { ok: false; error: string } {
  const text = String(raw || "").trim();
  if (!text) return { ok: false, error: "Enter the customer's M-Pesa phone number, for example 0712 345 678." };
  const compact = text.replace(/[\s\-().]/g, "");
  if (!/^\+?\d+$/.test(compact)) return { ok: false, error: "The phone number can only contain digits (and a leading +)." };
  const digits = compact.replace(/^\+/, "");
  if (compact.startsWith("+") && !digits.startsWith("254")) {
    return { ok: false, error: "Only Kenyan (+254) M-Pesa numbers can receive a phone prompt." };
  }
  let local = "";
  if (digits.startsWith("254")) local = digits.slice(3);
  else if (digits.startsWith("0")) local = digits.slice(1);
  else if (digits.length === 9) local = digits;
  else return { ok: false, error: "Enter the phone as 07XXXXXXXX, 01XXXXXXXX or +2547XXXXXXXX." };
  if (local.length < 9) return { ok: false, error: "That phone number is too short. Example: 0712 345 678." };
  if (local.length > 9) return { ok: false, error: "That phone number is too long. Example: 0712 345 678." };
  if (local[0] !== "7" && local[0] !== "1") {
    return { ok: false, error: "That is not a Kenyan mobile number. It must start with 07 or 01 (or 2547 / 2541)." };
  }
  return { ok: true, msisdn: "254" + local };
}

/** Plain-English problems with the public base address (mirrors daraja_client.url_problems). */
export function baseUrlProblems(base: string): string[] {
  const text = String(base || "").trim();
  if (!text) return ["Enter the shop's public web address (https://…). Safaricom calls it to confirm payments."];
  let url: URL;
  try {
    url = new URL(text);
  } catch {
    return ["That is not a web address. It should look like https://shop.example.com"];
  }
  const out: string[] = [];
  if (url.protocol !== "https:") out.push("The address must start with https:// .");
  const host = url.hostname.toLowerCase();
  if (host === "localhost" || host.endsWith(".local") || /^(127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(host)) {
    out.push("Safaricom cannot reach this computer's local address. Use the shop's public remote-access address.");
  }
  if (["ngrok", "mockbin", "requestbin"].some((w) => host.includes(w))) out.push("Safaricom blocks ngrok, mockbin and requestbin addresses.");
  const words = FORBIDDEN_URL_WORDS.filter((w) => text.toLowerCase().includes(w));
  if (words.length) out.push("Safaricom refuses C2B addresses containing: " + words.join(", ") + ". Choose an address without them.");
  return out;
}

export function previewCallbackUrls(base: string, token = "<token>") {
  const b = String(base || "").trim().replace(/\/+$/, "");
  return {
    stk: b + CALLBACK_PATHS.stk + token,
    validate: b + CALLBACK_PATHS.validate + token,
    confirm: b + CALLBACK_PATHS.confirm + token,
  };
}

/** Seconds to wait before the next poll, honouring the server's next_poll_after_sec. */
export function pollDelayMs(payment: { next_poll_after_sec?: number } | null | undefined): number {
  const sec = Number(payment?.next_poll_after_sec ?? 0);
  if (!Number.isFinite(sec) || sec <= 0) return 2000;
  return Math.min(30, Math.max(1, sec)) * 1000;
}

export function paymentTone(state?: string): "muted" | "ok" | "warn" | "err" | "info" | "gold" {
  if (state === "verified") return "ok";
  if (state === "late_paid_review" || state === "unknown") return "warn";
  if (state && RETRY_STATES.includes(state)) return "err";
  if (state && PENDING_STATES.includes(state)) return "info";
  return "muted";
}
