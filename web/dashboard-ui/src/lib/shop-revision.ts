import { useEffect, useRef } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { GET } from "@/lib/api";

/** Poll the shop change counter so a till write shows on the dashboard within ~2s. */
export const SHOP_REVISION_REFRESH_MS = 2_000;

export function useShopRevisionSync(enabled: boolean) {
  const qc = useQueryClient();
  const seen = useRef<number | null>(null);
  const query = useQuery({
    queryKey: ["shop-revision"],
    queryFn: () => GET<{ revision?: number }>("/shop-revision"),
    enabled,
    refetchInterval: enabled ? SHOP_REVISION_REFRESH_MS : false,
    retry: 0,
    refetchIntervalInBackground: false,
    staleTime: 0,
  });
  const revision = Number(query.data?.revision || 0);
  useEffect(() => {
    if (!enabled || !query.isSuccess) return;
    if (seen.current == null) {
      seen.current = revision;
      return;
    }
    if (revision !== seen.current) {
      seen.current = revision;
      void qc.invalidateQueries({
        predicate: (item) => item.queryKey[0] !== "shop-revision",
      });
    }
  }, [enabled, query.isSuccess, revision, qc]);
  return query;
}
