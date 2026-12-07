import { createContext, useContext, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { GET, getToken } from "@/lib/api";

export type AccountOrg = {
  id: string;
  name: string;
  role?: string;
  source?: string;
};

export type ProductEntitlement = {
  id: string;
  name: string;
  summary: string;
  placeholder: string;
  entitled: boolean;
  sources: string[];
  license_count: number;
  license_total: number;
  organization_count: number;
  organizations: AccountOrg[];
  product_api: boolean;
  release_feed: boolean;
  site_url: string;
  portal_path: string;
};

export type EntitlementsPayload = {
  cloud_configured?: boolean;
  products?: ProductEntitlement[];
  error?: string;
};

type EntitlementsState = {
  products: ProductEntitlement[];
  cloudConfigured: boolean;
  isLoading: boolean;
  error: string;
  reload: () => void;
};

const EntitlementsContext = createContext<EntitlementsState | null>(null);

export function EntitlementsProvider({ children }: { children: ReactNode }) {
  const query = useQuery({
    queryKey: ["portal-entitlements"],
    queryFn: () => GET<EntitlementsPayload>("/platform/entitlements"),
    enabled: Boolean(getToken()),
    retry: false,
  });
  const payload = query.data;
  const error =
    query.error instanceof Error
      ? query.error.message
      : payload?.error
        ? String(payload.error)
        : "";
  const value: EntitlementsState = {
    products: payload?.products || [],
    cloudConfigured: Boolean(payload?.cloud_configured),
    isLoading: query.isLoading,
    error,
    reload: () => {
      void query.refetch();
    },
  };
  return <EntitlementsContext.Provider value={value}>{children}</EntitlementsContext.Provider>;
}

export function useEntitlements(): EntitlementsState {
  const ctx = useContext(EntitlementsContext);
  if (!ctx) {
    return {
      products: [],
      cloudConfigured: false,
      isLoading: false,
      error: "",
      reload: () => undefined,
    };
  }
  return ctx;
}

export function productById(products: ProductEntitlement[], id: string) {
  return products.find((product) => product.id === id);
}
