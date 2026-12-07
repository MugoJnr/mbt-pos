import assert from "node:assert/strict";
import {
  batchTitle,
  buildGroupRepair,
  chosenIssueIds,
  emptyDraft,
  fixButtonText,
  flagLabel,
  qtyText,
  resultMessage,
} from "./issue-groups.ts";

const uncosted = {
  rule_code: "SALE-UNCOSTED",
  issue_ids: [11, 12, 13],
  bulk: { supported: true, fields: ["unit_cost", "reason"], override: "unit_cost", level: "line", label: "" },
};

// A typo never produces a request.
let draft = emptyDraft();
assert.deepEqual(buildGroupRepair(uncosted, draft), { error: "Enter the buying price, above zero." });
draft.unit_cost = "0";
assert.ok("error" in buildGroupRepair(uncosted, draft));
draft.unit_cost = "abc";
assert.ok("error" in buildGroupRepair(uncosted, draft));
draft.unit_cost = "30";
assert.ok("error" in buildGroupRepair(uncosted, draft), "reason is required");
draft.reason = "Invoice 14";
let built = buildGroupRepair(uncosted, draft);
assert.deepEqual(built.body, { rule_code: "SALE-UNCOSTED", unit_cost: 30, reason: "Invoice 14" });

// Everything ticked sends no issue_ids, so a receipt that appears later is not missed or double counted.
assert.equal("issue_ids" in built.body, false);

// One receipt overridden, one left out.
draft.overrides = { 12: "45", 13: "  " };
draft.excluded = [13];
built = buildGroupRepair(uncosted, draft);
assert.deepEqual(chosenIssueIds(uncosted, draft), [11, 12]);
assert.deepEqual(built.body, {
  rule_code: "SALE-UNCOSTED",
  unit_cost: 30,
  reason: "Invoice 14",
  overrides: { 12: 45 },
  issue_ids: [11, 12],
});

// An override on a line the user unticked is ignored; a bad override stops the request.
draft.overrides = { 13: "oops" };
assert.equal("overrides" in buildGroupRepair(uncosted, draft).body, false);
draft.overrides = { 11: "oops" };
assert.ok("error" in buildGroupRepair(uncosted, draft));

// Nothing ticked.
draft = { ...emptyDraft(), unit_cost: "30", reason: "Invoice 14", excluded: [11, 12, 13] };
assert.deepEqual(buildGroupRepair(uncosted, draft), { error: "Tick at least one line to fix." });

// Return fix needs confirmation and allows zero.
const over = {
  rule_code: "RETURN-OVER",
  issue_ids: [5, 6],
  bulk: { supported: true, fields: ["confirm"], override: "returned_qty", level: "line", label: "" },
};
assert.deepEqual(buildGroupRepair(over, emptyDraft()), { error: "Tick the box to confirm." });
draft = { ...emptyDraft(), confirm: true, overrides: { 6: "0" } };
assert.deepEqual(buildGroupRepair(over, draft).body, {
  rule_code: "RETURN-OVER",
  confirm: true,
  overrides: { 6: 0 },
});

// A problem with no whole-product fix.
assert.ok("error" in buildGroupRepair({ rule_code: "INV-NEGATIVE-STOCK", issue_ids: [1], bulk: null }, emptyDraft()));

// Labels.
assert.equal(fixButtonText(uncosted, emptyDraft()), "Cost 3 receipts");
assert.equal(
  fixButtonText({ rule_code: "BATCH-NO-COST", issue_ids: [1], bulk: { level: "batch" } }, emptyDraft()),
  "Set the price on 1 batch",
);
assert.equal(batchTitle(null), "No batch (nothing was in stock to cost against)");
assert.equal(
  batchTitle({ label: "Batch 7 (FEB)", supplier: "Agro Ltd", received: "2026-11-01" }),
  "Batch 7 (FEB) · Agro Ltd · received 2026-11-01",
);
assert.equal(flagLabel("no_cost"), "No buying price");
assert.equal(flagLabel("negative"), "Negative stock in batch");
assert.equal(qtyText(2.00001), "2");
assert.equal(qtyText(1.25), "1.25");

// Repeating a fix reads as a clean no-op, not an error.
assert.deepEqual(resultMessage({ applied: [], skipped: [{ reason: "x" }] }), {
  ok: true,
  text: "Nothing left to fix. These were already corrected.",
});
assert.equal(resultMessage({ error: "No." }).ok, false);

console.log("issue-groups: ok");
