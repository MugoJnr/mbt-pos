import { GET } from "./api";
import type { Organization } from "./auth";

export type PlatformApp = {
  id: string;
  name: string;
  description: string;
  icon: string;
  status: "active" | "disabled" | "coming_soon" | "read_only";
  launch_url: string;
  permission: string;
  category: string;
  /** Visual grouping for My Products (separate sections, not a flat mixed list). */
  section: string;
  company?: string;
  version?: string;
  download_url?: string;
};

export type MarketplaceEntry = PlatformApp & {
  installed: boolean;
  update_available?: boolean;
};

export type AppSectionGroup = {
  section: string;
  apps: PlatformApp[];
};

/** Canonical section order — Point of Sale and Desktop utilities stay distinct. */
export const SECTION_ORDER = [
  "Point of Sale",
  "Desktop utilities",
  "Education",
  "Business operations",
  "Finance",
  "Industry",
  "Marketing & insights",
  "Platform",
] as const;


const SECTION_FALLBACK: Record<string, string> = {
  "mbt-pos": "Point of Sale",
  pulse: "Desktop utilities",
  "exam-hub": "Education",
  school: "Education",
  erp: "Business operations",
  crm: "Business operations",
  hr: "Business operations",
  inventory: "Business operations",
  accounting: "Finance",
  payroll: "Finance",
  hospital: "Industry",
  farm: "Industry",
  trading: "Industry",
  media: "Marketing & insights",
  ai: "Marketing & insights",
  marketplace: "Platform",
  developer: "Platform",
};

export function resolveAppSection(app: PlatformApp): string {
  if (app.section?.trim()) return app.section.trim();
  return SECTION_FALLBACK[app.id] || app.category || "Other";
}

export function groupAppsBySection(apps: PlatformApp[]): AppSectionGroup[] {
  const buckets = new Map<string, PlatformApp[]>();
  for (const app of apps) {
    const section = resolveAppSection(app);
    const list = buckets.get(section) || [];
    list.push(app);
    buckets.set(section, list);
  }
  const ordered: AppSectionGroup[] = [];
  const seen = new Set<string>();
  for (const section of SECTION_ORDER) {
    const list = buckets.get(section);
    if (list?.length) {
      ordered.push({ section, apps: list });
      seen.add(section);
    }
  }
  for (const [section, list] of buckets) {
    if (!seen.has(section) && list.length) ordered.push({ section, apps: list });
  }
  return ordered;
}

export async function fetchOrganizations(): Promise<Organization[]> {
  const res = await GET<{ organizations?: Organization[]; error?: string }>("/platform/organizations");
  if (res?.error && !res.organizations) {
    throw new Error(res.error);
  }
  return res?.organizations ?? [];
}

export async function fetchApplications(orgId?: string): Promise<PlatformApp[]> {
  const res = await GET<{ applications?: PlatformApp[]; error?: string }>(
    "/platform/applications",
    orgId ? { org_id: orgId } : undefined,
  );
  if (res?.error && !res.applications) {
    throw new Error(res.error);
  }
  return res?.applications ?? [];
}

export async function fetchMarketplace(orgId?: string): Promise<MarketplaceEntry[]> {
  const res = await GET<{ marketplace?: MarketplaceEntry[]; error?: string }>(
    "/platform/marketplace",
    orgId ? { org_id: orgId } : undefined,
  );
  if (res?.error && !res.marketplace) {
    throw new Error(res.error);
  }
  return res?.marketplace ?? [];
}

export function canLaunch(app: PlatformApp): boolean {
  return app.status === "active" || app.status === "read_only";
}

/** Product ids that can be issued from Admin → Licenses. */
export const LICENSE_PRODUCTS = [
  { id: "mbt-pos", name: "MBT POS", section: "Point of Sale" },
  { id: "pulse", name: "MBT Pulse", section: "Desktop utilities" },
  { id: "exam-hub", name: "ExamHub Kenya", section: "Education" },
  { id: "trading", name: "MBT Trading", section: "Trading" },
] as const;
