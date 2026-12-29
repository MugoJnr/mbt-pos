import assert from "node:assert/strict";
import { actionFailed, bulkOutcome } from "./action-result.ts";

assert.equal(actionFailed({ success: true }), null);
assert.equal(actionFailed({ id: 4, status: "approved" }), null);
assert.equal(actionFailed({ error: "PIN was not accepted." }), "PIN was not accepted.");
assert.equal(actionFailed({ success: false, message: "Stock was not changed." }), "Stock was not changed.");
assert.equal(actionFailed(null), "The shop did not confirm this change.");
assert.equal(actionFailed(undefined), "The shop did not confirm this change.");
assert.equal(actionFailed({}), "The shop did not confirm this change.");
assert.equal(actionFailed({ message: "maybe" }), "The shop did not confirm this change.");
assert.equal(bulkOutcome({}).ok, false);
assert.equal(bulkOutcome({ success: true, approved_count: 0, failed_count: 0, total: 0 }).message, "Nothing was approved.");
assert.equal(bulkOutcome({ success: true, approved_count: 3, failed_count: 2, total: 5 }).ok, false);
assert.equal(bulkOutcome({ success: true, approved_count: 3, failed_count: 2, total: 5 }).partial, true);
assert.equal(bulkOutcome({ success: true, approved_count: 5, failed_count: 0, total: 5 }).ok, true);
console.log("action-feedback ok");
