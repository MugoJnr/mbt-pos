// A cart line sold from a named batch is called "Product · B001". The web and
// the till show the product name and the batch tag apart, so the tag is never
// cut off the end of a narrow name. The stored product_name is not changed.
export type BatchNameLine = {
  product_name: string;
  batch_priced?: boolean;
  fifo_override?: boolean;
  layer_id?: number;
};

const BATCH_NAME = /^(.*\S)\s+\u00b7\s+(B\d+)$/;

export function splitBatchName(line: BatchNameLine): { name: string; batch: string } {
  const name = String(line.product_name || "").trim() || "Item";
  // Only a line that really carries batch pricing or a chosen batch is split,
  // so a product whose own name ends like that is left alone.
  if (!(line.batch_priced || line.fifo_override || line.layer_id)) return { name, batch: "" };
  const m = BATCH_NAME.exec(name);
  return m ? { name: m[1], batch: m[2] } : { name, batch: "" };
}
