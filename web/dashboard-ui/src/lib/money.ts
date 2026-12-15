/**
 * Typed money amounts (3.1.116). People type 1500, 1,500, 1,500.50 or KES 500.
 * Number("1,500") is NaN, so those used to become "Enter the amount" or were
 * dropped. Ambiguous text such as "1,00" is refused, never guessed.
 */
export const MONEY_HINT = "Type the amount as a number, for example 1500 or 1,500.";

export function parseMoney(raw: unknown): number | null {
  let text = String(raw ?? "").trim();
  if (!text) return 0;
  text = text.replace(/^(?:kes|ksh|kshs|sh)\.?\s*/i, "").replace(/\s+/g, "");
  if (!/^(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$/.test(text)) return null;
  return Number(text.replace(/,/g, ""));
}
