import assert from "node:assert/strict";
import { allowsFraction, nextSaleQuantity, parseQuantity, quantityStep } from "./quantity.ts";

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
// New product on a delivery: the form's Decimal quantities select.
const formChoice = (value) => (value === "" ? null : Number(value));
assert.deepEqual(parseQuantity("2.5", "pcs", { allowZero: false, decimalQty: formChoice("1") }), { quantity: 2.5 });
assert.ok("error" in parseQuantity("2.5", "pcs", { allowZero: false, decimalQty: formChoice("") }));
assert.ok("error" in parseQuantity("1.5", "kg", { allowZero: false, decimalQty: formChoice("0") }));
assert.deepEqual(parseQuantity("1.5", "kg", { allowZero: false, decimalQty: formChoice("") }), { quantity: 1.5 });

// Single receive and backdated sale lines pass the saved product choice.
const pellet = { unit: "pcs", allow_decimal_qty: 1 };
const soap = { unit: "pcs", allow_decimal_qty: null };
assert.deepEqual(parseQuantity("0.25", pellet.unit, { decimalQty: pellet.allow_decimal_qty }), { quantity: 0.25 });
assert.ok("error" in parseQuantity("0.25", soap.unit, { decimalQty: soap.allow_decimal_qty }));

// Less than one unit left: the tap adds what is left, never more than the stock.
assert.equal(nextSaleQuantity(0, 0.5, 0.25, "kg"), 0.5);
assert.equal(nextSaleQuantity(0, 0.25, 0.25, "l"), 0.25);
assert.equal(nextSaleQuantity(0, 0.5, 0.25, "pcs", 1), 0.5);
assert.equal(nextSaleQuantity(0, 5, 0.25, "kg"), 1);
assert.equal(nextSaleQuantity(2, 2.5, 0.25, "kg"), 2.25);
assert.equal(nextSaleQuantity(2.5, 2.6, 0.25, "kg"), 2.6);
// All of it is already in the cart: the request stays above the stock so the caller refuses it.
assert.ok(nextSaleQuantity(0.5, 0.5, 0.25, "kg") > 0.5);
// Whole-number products never get a fraction.
assert.equal(nextSaleQuantity(0, 0.5, 1, "pcs"), 1);
assert.equal(nextSaleQuantity(2, 2.5, 1, "pcs"), 3);
assert.equal(nextSaleQuantity(0, 0.5, 1, "kg", 0), 1);
console.log("quantity.test.mjs ok");
