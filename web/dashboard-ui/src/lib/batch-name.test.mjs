import assert from "node:assert/strict";
import { splitBatchName } from "./batch-name.ts";

assert.deepEqual(splitBatchName({ product_name: "Maize Flour 2kg · B002", batch_priced: true }), { name: "Maize Flour 2kg", batch: "B002" });
assert.deepEqual(splitBatchName({ product_name: "Rice · B010", fifo_override: true }), { name: "Rice", batch: "B010" });
assert.deepEqual(splitBatchName({ product_name: "Rice · B3", layer_id: 7 }), { name: "Rice", batch: "B3" });
// A single-batch line, or a plain product, is untouched.
assert.deepEqual(splitBatchName({ product_name: "Soap" }), { name: "Soap", batch: "" });
assert.deepEqual(splitBatchName({ product_name: "Soap", batch_priced: true }), { name: "Soap", batch: "" });
// A product whose own name ends like a batch tag is not split unless it is batch priced.
assert.deepEqual(splitBatchName({ product_name: "Part · B12" }), { name: "Part · B12", batch: "" });
assert.deepEqual(splitBatchName({ product_name: "" }), { name: "Item", batch: "" });
console.log("batch-name ok");
