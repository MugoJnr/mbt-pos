import { toast } from "sonner";
import type { QueryClient } from "@tanstack/react-query";
import { actionFailed, bulkOutcome } from "@/lib/action-result";

export { actionFailed, bulkOutcome };

/** Shared success / error feedback for every dashboard write (3.1.124). */

export function notifySuccess(message: string) {
  toast.success(message || "Saved.", {
    icon: "✓",
    duration: 4000,
  });
}

export function notifyError(message: string) {
  toast.error(message || "The change was not saved.", {
    icon: "✕",
    duration: 6000,
  });
}

export function notifyPartial(message: string) {
  toast.warning(message || "Some changes were not saved.", {
    icon: "!",
    duration: 7000,
  });
}

export async function refreshShopQueries(qc: QueryClient) {
  await qc.invalidateQueries();
}

export async function confirmShopAction(
  qc: QueryClient,
  data: unknown,
  successMessage: string,
): Promise<boolean> {
  const failed = actionFailed(data);
  if (failed) {
    notifyError(failed);
    return false;
  }
  notifySuccess(successMessage);
  await refreshShopQueries(qc);
  return true;
}
