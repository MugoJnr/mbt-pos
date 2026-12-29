/** MBT POS web API client — same contract as legacy dashboard.html */

const TOKEN_KEY = "mbt_token";
const USER_KEY = "mbt_user";

export type MbtUser = {
  id?: number;
  username?: string;
  full_name?: string;
  role?: string;
  tab_permissions?: string[];
  [key: string]: unknown;
};

export function getToken(): string {
  return localStorage.getItem(TOKEN_KEY) || "";
}

export function getUser(): MbtUser | null {
  try {
    return JSON.parse(localStorage.getItem(USER_KEY) || "null");
  } catch {
    return null;
  }
}

export function setSession(token: string, user: MbtUser) {
  localStorage.setItem(TOKEN_KEY, token);
  localStorage.setItem(USER_KEY, JSON.stringify(user));
}

export const SIGNED_OUT_KEY = "mbt-signed-out-notice";

/** The message saved when a 401 sent the person back to the login screen (read once). */
export function takeSignedOutNotice(): string {
  try {
    const msg = sessionStorage.getItem(SIGNED_OUT_KEY) || "";
    sessionStorage.removeItem(SIGNED_OUT_KEY);
    return msg;
  } catch {
    return "";
  }
}

export function clearSession() {
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(USER_KEY);
}

/** Admin PIN or Request (3.1.113): what the person chose when the server asked. */
export type CapabilityChoice = { pin: string; pin_username: string } | { queue: true };
export type CapabilityPromptInfo = { message: string; action?: string; error?: string; pinOnly?: boolean };
type ChoiceHandler = (info: CapabilityPromptInfo) => Promise<CapabilityChoice | null>;
let choiceHandler: ChoiceHandler | null = null;

/** The app mounts one prompt and registers it here. */
export function registerCapabilityChoiceHandler(handler: ChoiceHandler | null) {
  choiceHandler = handler;
}

export function isChoiceRequired(data: unknown): boolean {
  // 3.1.117: "admin_pin" asks for a Super Admin PIN only (no Send to Requests).
  const kind = data && typeof data === "object" ? (data as { choice_required?: string }).choice_required : "";
  return kind === "pin_or_request" || kind === "admin_pin";
}

export async function api<T = any>(
  method: string,
  path: string,
  body?: unknown,
  noAuth = false,
  timeoutMs?: number,
  extraHeaders?: Record<string, string>,
): Promise<T | null> {
  const headers: Record<string, string> = { "Content-Type": "application/json", ...(extraHeaders || {}) };
  const token = getToken();
  if (!noAuth && token) headers.Authorization = `Bearer ${token}`;
  const opts: RequestInit = { method, headers };
  if (timeoutMs) opts.signal = AbortSignal.timeout(timeoutMs);
  if (body !== undefined) opts.body = JSON.stringify(body);
  const mutating = method !== "GET" && method !== "HEAD";
  let r: Response;
  try {
    r = await fetch("/api" + path, opts);
  } catch (err) {
    const name = err instanceof Error ? err.name : "";
    if (name === "TimeoutError" || name === "AbortError") {
      const longJob = Boolean(timeoutMs && timeoutMs > 30_000);
      return {
        error: longJob
          ? "The result is unknown. Refresh to check whether it saved."
          : "The shop did not answer in time. The change was not confirmed.",
        success: false,
        unknown: longJob,
      } as T;
    }
    return { error: "The shop could not be reached. The change was not confirmed.", success: false } as T;
  }
  const raw = await r.text();
  let data: (T & { error?: string; success?: boolean; http_status?: number }) | null = null;
  if (raw.trim()) {
    try {
      data = JSON.parse(raw) as T & { error?: string; success?: boolean };
    } catch {
      data = null;
    }
  }
  if (mutating) {
    if (!r.ok) {
      return {
        ...((data && typeof data === "object" ? data : {}) as object),
        error: (data && typeof data === "object" && (data as { error?: string }).error) || `The shop returned HTTP ${r.status}. Nothing was confirmed.`,
        success: false,
        http_status: r.status,
      } as T;
    }
    if (!data || typeof data !== "object" || Array.isArray(data) || Object.keys(data as object).length === 0) {
      return { error: "The shop did not confirm this change.", success: false, http_status: r.status } as T;
    }
  } else if (!data) {
    data = (r.ok ? {} : { error: `The shop returned HTTP ${r.status}.` }) as T & { error?: string };
  }
  if (r.status === 401 && !noAuth) {
    clearSession();
    // 3.1.116: say why the login screen appeared. Forms that keep a draft
    // (the return dialog) restore it after the person signs in again.
    try {
      sessionStorage.setItem(
        SIGNED_OUT_KEY,
        "Your sign-in ended (for example your account was changed). Sign in again. Any return you were typing is kept.",
      );
    } catch {
      /* storage unavailable: still reload */
    }
    if (typeof window !== "undefined") window.location.reload();
    return null;
  }
  // Admin PIN or Request: nothing ran and nothing was queued. Ask, then send the
  // same request once more with the PIN or with Send to Requests (3.1.113).
  if (!noAuth && isChoiceRequired(data) && choiceHandler) {
    let info: CapabilityPromptInfo = {
      message: String((data as { error?: string }).error || "Enter a Super Admin PIN or send this to Requests."),
      action: String((data as { action?: string }).action || ""),
      pinOnly: (data as { can_queue?: boolean }).can_queue === false,
    };
    for (let attempt = 0; attempt < 3; attempt += 1) {
      const choice = await choiceHandler(info);
      if (!choice) return data;
      if ("queue" in choice && info.pinOnly) return data;
      const retryHeaders: Record<string, string> = "queue" in choice
        ? { "X-MBT-Capability-Choice": "request" }
        : { "X-MBT-Admin-Pin": choice.pin, "X-MBT-Admin-Pin-User": choice.pin_username };
      const again = await api<T>(method, path, body, noAuth, timeoutMs, { ...(extraHeaders || {}), ...retryHeaders });
      const failed = again as (T & { error?: string; status?: number }) | null;
      // A wrong PIN never becomes a request; let the person try again or send it.
      if (failed && !("queue" in choice) && failed.error && !isChoiceRequired(failed) && /pin/i.test(String(failed.error))) {
        info = { ...info, error: String(failed.error) };
        continue;
      }
      return again;
    }
    return data;
  }
  return data;
}

export const GET = <T = any>(path: string, q?: Record<string, string>, timeoutMs?: number) =>
  api<T>("GET", path + (q ? "?" + new URLSearchParams(q) : ""), undefined, false, timeoutMs);

const MUTATION_TIMEOUT_MS = 30_000;
export const LONG_JOB_TIMEOUT_MS = 120_000;
export const POST = <T = any>(path: string, body?: unknown, timeoutMs = MUTATION_TIMEOUT_MS) =>
  api<T>("POST", path, body, false, timeoutMs);
export const PUT = <T = any>(path: string, body?: unknown, timeoutMs = MUTATION_TIMEOUT_MS) =>
  api<T>("PUT", path, body, false, timeoutMs);
export const DEL = <T = any>(path: string, timeoutMs = MUTATION_TIMEOUT_MS) =>
  api<T>("DELETE", path, undefined, false, timeoutMs);
export const POST_LONG = <T = any>(path: string, body?: unknown) => POST<T>(path, body, LONG_JOB_TIMEOUT_MS);

export async function login(username: string, password: string) {
  return api<{ token?: string; user?: MbtUser; error?: string }>(
    "POST",
    "/auth/login",
    { username, password },
    true,
  );
}
