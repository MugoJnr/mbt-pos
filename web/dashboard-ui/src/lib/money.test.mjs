import assert from "node:assert/strict";
import { parseMoney } from "./money.ts";

assert.equal(parseMoney("1500"), 1500);
assert.equal(parseMoney("1,500"), 1500);
assert.equal(parseMoney("KES 500"), 500);
assert.equal(parseMoney("ksh 1,500.50"), 1500.5);
assert.equal(parseMoney(""), 0);
assert.equal(parseMoney("1,00"), null);
assert.equal(parseMoney("1kg"), null);
assert.equal(parseMoney("-5"), null);
console.log("money ok");
