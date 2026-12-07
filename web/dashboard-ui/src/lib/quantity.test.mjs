import assert from "node:assert/strict";
import { allowsFraction, parseQuantity, quantityStep } from "./quantity.ts";

// JOYMAX FINISHER PELLET 50KG: unit pcs, Allow decimal quantities saved.
assert.deepEqual(parseQuantity("28.75", "pcs", { allowZero: true, decimalQty: 1 }), { quantity: 28.75 });
assert.deepEqual(parseQuantity("28.75", "pcs", { allowZero: true, decimalQty: "1" }), { quantity: 28.75 });
assert.equal(quantityStep("pcs", 0.25, 1), 0.25);

// Follow the unit: pieces stay whole.
assert.ok("error" in parseQuantity("28.75", "pcs", { allowZero: true }));
assert.ok("error" in parseQuantity("28.75", "pcs", { allowZero: true, decimalQty: null }));
assert.deepEqual(parseQuantity("28", "pcs", { allowZero: true }), { quantity: 28 });

// Whole quantities only wins even for kg.
assert.ok("error" in parseQuantity("2.5", "kg", { decimalQty: 0 }));
assert.equal(allowsFraction("kg", 0), false);
assert.equal(allowsFraction("kg"), true);
assert.equal(allowsFraction("bag"), true);

// Zero is only allowed when asked for.
assert.deepEqual(parseQuantity("0", "pcs", { allowZero: true, decimalQty: 1 }), { quantity: 0 });
assert.ok("error" in parseQuantity("0", "pcs", { decimalQty: 1 }));
console.log("quantity.test.mjs ok");
