import { createFileRoute } from "@tanstack/react-router";
import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { AppShell } from "@/components/app-shell";
import { Button, Card, Input, PageHeader } from "@/components/ui-kit";
import { GET, POST } from "@/lib/api";
import { notifyError, notifySuccess } from "@/lib/action-feedback";
import { useAuth } from "@/lib/auth";

export const Route = createFileRoute("/bulk-products")({
  component: BulkProductsPage,
});

type ProductRow = {
  id: number;
  name: string;
  sku?: string;
  category?: string;
  price: number;
  cost_price: number;
  min_stock: number;
  stock: number;
  is_active: number;
  margin_percent?: number | null;
  warnings?: string[];
};

const FILTERS = [
  ["", "All products"],
  ["missing_price", "Missing selling price"],
  ["missing_cost", "Missing buying price"],
  ["negative_margin", "Negative margin"],
  ["low_stock", "Low stock"],
  ["zero_stock", "Zero stock"],
] as const;

function BulkProductsPage() {
  const { user } = useAuth();
  const role = String(user?.role || "").toLowerCase();
  const allowed = role === "admin" || role === "superadmin";
  const qc = useQueryClient();
  const params = new URLSearchParams(typeof window !== "undefined" ? window.location.search : "");
  const [filter, setFilter] = useState(params.get("filter") || "");
  const [q, setQ] = useState("");
  const [category, setCategory] = useState("");
  const [status, setStatus] = useState("active");
  const [draft, setDraft] = useState<Record<number, Partial<ProductRow>>>({});
  const [selected, setSelected] = useState<number[]>([]);

  const listQ = useQuery({
    queryKey: ["bulk-products", filter, q, category, status],
    enabled: allowed,
    queryFn: () => GET<{ products: ProductRow[]; categories: string[]; error?: string }>("/products/bulk", {
      filter, q, category, status, include_archived: status === "archived" ? "1" : "0",
    }),
  });
  const products = listQ.data?.products || [];
  const categories = listQ.data?.categories || [];

  const dirty = useMemo(() => Object.keys(draft).length, [draft]);

  const save = useMutation({
    mutationFn: () => POST<{ success?: boolean; error?: string; updated?: number }>("/products/bulk", {
      items: Object.entries(draft).map(([id, patch]) => ({ id: Number(id), ...patch })),
    }),
    onSuccess: (res) => {
      if (!res?.success) {
        notifyError(res?.error || "The products were not saved.");
        return;
      }
      notifySuccess(`Saved ${res.updated || 0} product(s).`);
      setDraft({});
      void qc.invalidateQueries({ queryKey: ["bulk-products"] });
    },
  });

  function patch(id: number, field: keyof ProductRow, value: string) {
    setDraft((prev) => ({
      ...prev,
      [id]: { ...prev[id], [field]: field === "is_active" ? Number(value) : Number(value) },
    }));
  }

  async function archive(active: boolean) {
    const res = await POST<{ success?: boolean; error?: string }>("/products/bulk/archive", {
      ids: selected, active,
    });
    if (!res?.success) {
      notifyError(res?.error || "The products were not updated.");
      return;
    }
    notifySuccess(active ? "Products restored." : "Products archived.");
    setSelected([]);
    void qc.invalidateQueries({ queryKey: ["bulk-products"] });
  }

  async function exportCsv() {
    const token = localStorage.getItem("mbt_token") || "";
    const res = await fetch("/api/products/bulk/export", { headers: { Authorization: `Bearer ${token}` } });
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "mbt-products.csv";
    a.click();
    URL.revokeObjectURL(url);
  }

  async function importCsv(file: File) {
    const text = await file.text();
    const res = await POST<{ success?: boolean; error?: string; updated?: number }>("/products/bulk/import", { csv: text });
    if (!res?.success) {
      toast.error(res?.error || "The CSV was not imported.");
      return;
    }
    toast.success(`Imported ${res.updated || 0} product(s).`);
    void qc.invalidateQueries({ queryKey: ["bulk-products"] });
  }

  if (!allowed) {
    return (
      <AppShell title="Bulk prices">
        <Card className="p-6">Only an admin can open the bulk product editor.</Card>
      </AppShell>
    );
  }

  return (
    <AppShell title="Bulk prices">
      <PageHeader title="Bulk Price & Product Editor" description="Change buying price, selling price, reorder level, and archive status. Stock quantity is not edited here." />
      <div className="mb-4 flex flex-wrap gap-2">
        <select className="h-10 rounded-lg border border-border bg-card px-3 text-sm" value={filter} onChange={(e) => setFilter(e.target.value)}>
          {FILTERS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
        <select className="h-10 rounded-lg border border-border bg-card px-3 text-sm" value={category} onChange={(e) => setCategory(e.target.value)}>
          <option value="">All categories</option>
          {categories.map((name) => <option key={name} value={name}>{name}</option>)}
        </select>
        <select className="h-10 rounded-lg border border-border bg-card px-3 text-sm" value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="active">Active</option>
          <option value="archived">Archived</option>
        </select>
        <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search name, SKU, barcode" className="max-w-xs" />
        <Button onClick={() => save.mutate()} disabled={!dirty || save.isPending}>Save changes</Button>
        <Button variant="secondary" onClick={() => void archive(false)} disabled={!selected.length}>Archive selected</Button>
        <Button variant="secondary" onClick={() => void archive(true)} disabled={!selected.length}>Reactivate selected</Button>
        <Button variant="secondary" onClick={() => void exportCsv()}>Export CSV</Button>
        <label className="inline-flex h-10 cursor-pointer items-center rounded-lg border border-border bg-card px-3 text-sm font-semibold">
          Import CSV
          <input type="file" accept=".csv,text/csv" className="hidden" onChange={(e) => {
            const file = e.target.files?.[0];
            if (file) void importCsv(file);
          }} />
        </label>
      </div>
      <Card className="overflow-x-auto p-0">
        <table className="min-w-full text-sm">
          <thead>
            <tr className="border-b border-border text-left text-text2">
              <th className="p-2"></th>
              <th className="p-2">Product</th>
              <th className="p-2">Buying</th>
              <th className="p-2">Selling</th>
              <th className="p-2">Margin</th>
              <th className="p-2">Reorder</th>
              <th className="p-2">Stock</th>
              <th className="p-2">Status</th>
              <th className="p-2">Warnings</th>
            </tr>
          </thead>
          <tbody>
            {products.map((row) => {
              const price = Number(draft[row.id]?.price ?? row.price);
              const cost = Number(draft[row.id]?.cost_price ?? row.cost_price);
              const margin = price ? Math.round(((price - cost) / price) * 1000) / 10 : null;
              const warnings = [
                price <= 0 ? "Selling price is missing or zero." : "",
                cost <= 0 ? "Buying price is missing or zero." : "",
                price < cost ? "Selling price is below buying price." : "",
              ].filter(Boolean);
              return (
                <tr key={row.id} className="border-b border-border/60">
                  <td className="p-2">
                    <input type="checkbox" checked={selected.includes(row.id)} onChange={(e) => {
                      setSelected((prev) => e.target.checked ? [...prev, row.id] : prev.filter((id) => id !== row.id));
                    }} />
                  </td>
                  <td className="p-2 font-semibold">{row.name}<div className="text-xs text-text2">{row.sku}</div></td>
                  <td className="p-2"><Input type="number" defaultValue={row.cost_price} onChange={(e) => patch(row.id, "cost_price", e.target.value)} /></td>
                  <td className="p-2"><Input type="number" defaultValue={row.price} onChange={(e) => patch(row.id, "price", e.target.value)} /></td>
                  <td className="p-2">{margin == null ? "—" : `${margin}%`}</td>
                  <td className="p-2"><Input type="number" defaultValue={row.min_stock} onChange={(e) => patch(row.id, "min_stock", e.target.value)} /></td>
                  <td className="p-2">{row.stock}</td>
                  <td className="p-2">{Number(draft[row.id]?.is_active ?? row.is_active) ? "Active" : "Archived"}</td>
                  <td className="p-2 text-xs text-err">{warnings.join(" ")}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </Card>
    </AppShell>
  );
}
