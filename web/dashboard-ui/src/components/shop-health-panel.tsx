import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { toast } from "sonner";
import { Button, Card } from "@/components/ui-kit";
import { GET } from "@/lib/api";
import { KES } from "@/lib/format";

type Health = {
  date?: string;
  sales_total?: number;
  receipt_count?: number;
  tenders?: Record<string, number>;
  gross_profit?: number;
  expenses?: number;
  expected_cash_in_drawer?: number;
  alerts?: { key: string; label: string; href: string; count: number }[];
  whatsapp_summary?: string;
  error?: string;
};

export function ShopHealthPanel() {
  const q = useQuery({
    queryKey: ["shop-health"],
    queryFn: () => GET<Health>("/shop/health-summary"),
    refetchInterval: 30_000,
  });
  const data = q.data;
  if (q.isError || data?.error) return null;
  if (!data) return null;
  return (
    <Card className="mb-4 p-4">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-base font-bold text-text">Today’s shop health</h2>
          <p className="text-xs text-text2">{data.date}</p>
        </div>
        <Button
          variant="secondary"
          onClick={async () => {
            try {
              await navigator.clipboard.writeText(data.whatsapp_summary || "");
              toast.success("WhatsApp summary copied.");
            } catch {
              toast.error("Could not copy the summary.");
            }
          }}
        >
          Copy WhatsApp Summary
        </Button>
      </div>
      <div className="grid gap-2 text-sm sm:grid-cols-3">
        <div>Sales {KES(data.sales_total || 0)} · {data.receipt_count || 0} receipts</div>
        <div>Gross profit {KES(data.gross_profit || 0)}</div>
        <div>Expenses {KES(data.expenses || 0)}</div>
        <div>Expected cash {KES(data.expected_cash_in_drawer || 0)}</div>
        {Object.entries(data.tenders || {}).map(([name, amount]) => (
          <div key={name}>{name} {KES(amount || 0)}</div>
        ))}
      </div>
      <div className="mt-3 flex flex-wrap gap-2">
        {(data.alerts || []).length === 0 ? (
          <span className="text-xs text-ok">No health alerts.</span>
        ) : (data.alerts || []).map((alert) => (
          <Link key={alert.key} to={alert.href.split("?")[0]} className="text-xs font-semibold text-gold">
            {alert.label}
          </Link>
        ))}
      </div>
    </Card>
  );
}
