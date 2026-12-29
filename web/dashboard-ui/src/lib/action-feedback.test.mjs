import assert from "node:assert/strict";
import { actionFailed } from "./action-result.ts";

assert.equal(actionFailed({ success: true }), null);
assert.equal(actionFailed({ id: 4, status: "approved" }), null);
assert.equal(actionFailed({ error: "PIN was not accepted." }), "PIN was not accepted.");
assert.equal(actionFailed({ success: false, message: "Stock was not changed." }), "Stock was not changed.");
assert.equal(actionFailed(null), "The shop did not confirm this change.");
assert.equal(actionFailed(undefined), "The shop did not confirm this change.");
console.log("action-feedback ok");
