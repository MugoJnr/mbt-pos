/**
 * Fixture responses for `npm run dev` on localhost with ?preview=.
 * Not used in production builds (the caller is behind import.meta.env.DEV).
 */
import { previewPersona } from "@/preview/boot";

type License = {
  id: string;
  org_id: string;
  license_key: string;
  plan: string;
  status: string;
  product_id: string;
  max_devices: number;
  activated_devices: number;
  expires_at: string;
};

const ORG = {
  id: "org-preview",
  name: "Edmus Shop (preview)",
  slug: "edmus-preview",
  role: "owner",
  is_primary: true,
  plan: "annual",
  status: "active",
};

function lic(id: string, product: string, plan = "annual"): License {
  return {
    id,
    org_id: ORG.id,
    license_key: `PREVIEW-${product.toUpperCase()}-${id}`,
    plan,
    status: "active",
    product_id: product,
    max_devices: 3,
    activated_devices: 1,
    expires_at: "2027-06-01T00:00:00Z",
  };
}

function entitlements(ids: string[]) {
  const catalog = [
    {
      id: "mbt-pos",
      name: "MBT POS",
      summary: "Shops, tills, licences, reports, downloads and backups.",
      placeholder: "",
      product_api: true,
      release_feed: true,
      site_url: "",
      portal_path: "/pos",
    },
    {
      id: "pulse",
      name: "MBT Pulse",
      summary: "Desktop monitor for CPU, GPU and memory. Separate Pulse licence.",
      placeholder:
        "Pulse licences can sit on this account. There is no Pulse release feed or product API in the portal yet.",
      product_api: false,
      release_feed: false,
      site_url: "",
      portal_path: "/pulse",
    },
    {
      id: "exam-hub",
      name: "ExamHub Kenya",
      summary: "Exams, classes and results.",
      placeholder:
        "ExamHub Kenya has no portal API, and no product site is configured here. A licence on the account is the only record.",
      product_api: false,
      release_feed: false,
      site_url: "",
      portal_path: "/examhub",
    },
    {
      id: "trading",
      name: "MBT Trading",
      summary: "Trading desk at trading.mugobyte.com.",
      placeholder: "MBT Trading is not connected to the portal. There is no trading API here.",
      product_api: false,
      release_feed: false,
      site_url: "https://trading.mugobyte.com",
      portal_path: "/trading",
    },
  ];
  return {
    cloud_configured: true,
    products: catalog.map((product) => {
      const entitled = ids.includes(product.id);
      return {
        ...product,
        entitled,
        sources: entitled ? (product.id === "mbt-pos" ? ["organization", "license"] : ["license"]) : [],
        license_count: entitled ? 1 : 0,
        license_total: entitled ? 1 : 0,
        organization_count: entitled && product.id === "mbt-pos" ? 1 : 0,
        organizations: entitled && product.id === "mbt-pos" ? [ORG] : [],
      };
    }),
  };
}

const DEVICES = [
  {
    id: "dev-1",
    org_id: ORG.id,
    device_id: "MBT-PC-PREVIEW1",
    computer_name: "Till 1 (preview)",
    hostname: "till-1",
    platform: "Windows",
    mbt_version: "3.1.93",
    os_info: "Windows 11",
    last_seen_at: "2026-12-07T08:00:00Z",
    approval_status: "approved",
    is_active: true,
  },
  {
    id: "dev-2",
    org_id: "org-other",
    device_id: "MBT-PC-PREVIEW2",
    computer_name: "Till 2 (preview)",
    hostname: "till-2",
    platform: "Windows",
    mbt_version: "3.1.90",
    os_info: "Windows 10",
    last_seen_at: "2026-11-02T08:00:00Z",
    approval_status: "pending",
    is_active: false,
  },
];

function bundle(persona: string) {
  if (persona === "none") {
    return {
      products: [] as string[],
      orgs: [] as typeof ORG[],
      licenses: [] as License[],
      devices: [] as typeof DEVICES,
    };
  }
  if (persona === "pos") {
    return {
      products: ["mbt-pos"],
      orgs: [ORG],
      licenses: [lic("pos", "mbt-pos")],
      devices: [DEVICES[0]],
    };
  }
  if (persona === "multi") {
    return {
      products: ["mbt-pos", "pulse", "exam-hub"],
      orgs: [ORG],
      licenses: [lic("pos", "mbt-pos"), lic("pulse", "pulse"), lic("exam", "exam-hub")],
      devices: [DEVICES[0]],
    };
  }
  return {
    products: ["mbt-pos"],
    orgs: [ORG, { ...ORG, id: "org-other", name: "Harbor Grocers (preview)", slug: "harbor" }],
    licenses: [
      lic("pos", "mbt-pos"),
      lic("pulse", "pulse"),
      lic("exam", "exam-hub", "trial"),
      { ...lic("trade", "trading"), org_id: "org-other", status: "suspended" },
    ],
    devices: DEVICES,
  };
}

export function previewResponse(method: string, path: string): unknown | undefined {
  const persona = previewPersona();
  if (!persona || method !== "GET") return undefined;
  const [pathname, query = ""] = path.split("?");
  const params = new URLSearchParams(query);
  const data = bundle(persona);
  const user = {
    id: `preview-${persona}`,
    username: persona,
    full_name: persona === "admin" ? "Platform admin" : persona === "none" ? "New account" : "Preview customer",
    email: `${persona}.preview@example.test`,
    role: persona === "admin" ? "platform_admin" : "member",
  };

  if (pathname === "/platform/entitlements") return entitlements(data.products);
  if (pathname === "/platform/organizations") return { organizations: data.orgs };
  if (pathname === "/cloud/auth/me") return { user };
  if (pathname === "/cloud/licenses") return { licenses: data.licenses, scope: persona === "admin" ? "all" : "org" };
  if (pathname === "/cloud/devices") return { devices: data.devices.slice(0, 1), org_id: ORG.id };
  if (pathname === "/cloud/updates") {
    const product = params.get("product_id") || params.get("product") || "mbt-pos";
    if (product !== "mbt-pos") {
      return {
        updates: [],
        latest: null,
        product_id: product,
        release_feed: false,
        message: `${product} has no release feed in the portal yet.`,
      };
    }
    return {
      updates: [
        {
          version: "3.1.93",
          download_url: "https://github.com/MugoJnr/mbt-pos-releases/releases/latest",
          release_notes: "Preview release row",
          is_active: true,
          published_at: "2026-12-01T00:00:00Z",
        },
      ],
      latest: { version: "3.1.93" },
      product_id: "mbt-pos",
      release_feed: true,
    };
  }
  if (pathname === "/cloud/admin/users") {
    if (persona !== "admin") return { error: "Platform admin only" };
    return {
      platform_admin_count: 1,
      users: [
        { id: "u-admin", email: "admin.preview@example.test", full_name: "Platform admin", platform_role: "platform_admin", email_confirmed: true, banned: false, created_at: "2026-01-01", last_sign_in_at: "2026-12-07" },
        { id: "u-pos", email: "pos.preview@example.test", full_name: "Preview customer", platform_role: "member", email_confirmed: true, banned: false, created_at: "2026-04-01", last_sign_in_at: "2026-12-06" },
      ],
    };
  }
  if (pathname === "/cloud/admin/organizations") {
    if (persona !== "admin") return { error: "Platform admin only" };
    return {
      count: 2,
      organizations: [
        { id: ORG.id, name: ORG.name, slug: ORG.slug, plan: "annual", status: "active", created_at: "2026-03-01T00:00:00Z" },
        { id: "org-other", name: "Harbor Grocers (preview)", slug: "harbor", plan: "monthly", status: "active", created_at: "2026-08-12T00:00:00Z" },
      ],
    };
  }
  if (pathname === "/cloud/admin/devices") {
    if (persona !== "admin") return { error: "Platform admin only" };
    return { devices: DEVICES, count: DEVICES.length, scope: "all" };
  }
  if (pathname === "/cloud/admin/health") {
    if (persona !== "admin") return { error: "Platform admin only" };
    return {
      score: 100,
      overall: "healthy",
      scope: "portal",
      time: "2026-12-07T12:00:00Z",
      version: { version: "3.1.93" },
      checks: [
        { id: "api", name: "Portal API", ok: true, detail: "Preview process.", weight: 40 },
        { id: "cloud", name: "Cloud connection", ok: true, detail: "Preview cloud flag.", weight: 30 },
        { id: "service_role", name: "Admin data access", ok: true, detail: "Preview admin access.", weight: 30 },
      ],
    };
  }
  if (pathname === "/license/status" || pathname === "/version" || pathname === "/settings" || pathname === "/backup/status" || pathname === "/audit") {
    return { error: "Forbidden" };
  }
  if (pathname === "/cloud/v1/notifications") return { notifications: [], unread: 0 };
  if (pathname === "/cloud/security-events") return { audit_logs: [], license_history: [] };
  if (pathname.startsWith("/cloud/analytics")) return { error: "Preview has no shop analytics." };
  return { error: "Preview has no data for this request." };
}
