import { Link } from "@tanstack/react-router";
import { Boxes, ArrowUpRight } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useEntitlements } from "@/lib/entitlements";

/** Switch among products this account actually has. */
export function ProductSwitcher() {
  const { products, isLoading, error } = useEntitlements();
  const owned = products.filter((product) => product.entitled);

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="outline"
          size="icon"
          aria-label="Switch product"
          className="brand-interactive h-9 w-9"
        >
          <Boxes className="h-4 w-4" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="max-h-[70vh] w-72 overflow-y-auto">
        <DropdownMenuLabel>Your products</DropdownMenuLabel>
        <DropdownMenuSeparator />
        {isLoading ? (
          <DropdownMenuItem disabled>Loading…</DropdownMenuItem>
        ) : error ? (
          <DropdownMenuItem disabled>{error}</DropdownMenuItem>
        ) : owned.length === 0 ? (
          <DropdownMenuItem disabled>No products on this account yet</DropdownMenuItem>
        ) : (
          owned.map((product) => (
            <DropdownMenuItem key={product.id} asChild>
              <Link to={product.portal_path as "/dashboard"} className="flex items-center justify-between gap-2">
                <span className="truncate font-medium">{product.name}</span>
                <ArrowUpRight className="h-3.5 w-3.5 text-muted-foreground" aria-hidden />
              </Link>
            </DropdownMenuItem>
          ))
        )}
        <DropdownMenuSeparator />
        <DropdownMenuItem asChild>
          <Link to="/dashboard">Overview</Link>
        </DropdownMenuItem>
        <DropdownMenuItem asChild>
          <Link to="/explore" className="flex items-center justify-between">
            Explore products
            <Badge variant="outline" className="text-[10px]">
              {products.filter((product) => !product.entitled).length || ""}
            </Badge>
          </Link>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
