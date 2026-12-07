/** Dev-only preview personas. Production builds never call this. */

const PERSONAS = new Set(["pos", "multi", "none", "admin"]);

export function previewPersona(): string {
  if (!import.meta.env.DEV || typeof window === "undefined") return "";
  const host = window.location.hostname;
  if (host !== "localhost" && host !== "127.0.0.1") return "";
  return sessionStorage.getItem("mbt_preview") || "";
}

export function bootPreview() {
  if (!import.meta.env.DEV || typeof window === "undefined") return;
  const host = window.location.hostname;
  if (host !== "localhost" && host !== "127.0.0.1") return;
  const requested = new URLSearchParams(window.location.search).get("preview");
  if (requested === "off") {
    sessionStorage.removeItem("mbt_preview");
    sessionStorage.removeItem("mbt_token");
    sessionStorage.removeItem("mbt_user");
    return;
  }
  if (requested && PERSONAS.has(requested)) {
    sessionStorage.setItem("mbt_preview", requested);
  }
  const persona = sessionStorage.getItem("mbt_preview") || "";
  if (!PERSONAS.has(persona)) return;
  const admin = persona === "admin";
  const user = {
    id: `preview-${persona}`,
    username: persona,
    full_name: admin ? "Platform admin" : persona === "none" ? "New account" : "Preview customer",
    email: `${persona}.preview@example.test`,
    role: admin ? "platform_admin" : "member",
  };
  sessionStorage.setItem("mbt_token", "preview-token");
  sessionStorage.setItem("mbt_user", JSON.stringify(user));
  sessionStorage.setItem("mbt_auth_provider", "preview");
  localStorage.setItem("mbt-theme", "dark");
  document.documentElement.classList.add("dark");
  document.documentElement.style.colorScheme = "dark";
}
