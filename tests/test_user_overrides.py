"""One person's permission override must not change the role or anyone else."""
from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("MBT_DATA_ROOT", tempfile.mkdtemp(prefix="mbt-overrides-"))
os.environ.setdefault("MBT_TEST_INSTANCE", "1")

from desktop.utils.security import (  # noqa: E402
    apply_permission_override,
    effective_actions,
    role_actions,
    user_permission_rows,
)


SUPER = {"id": 1, "role": "superadmin", "username": "owner", "permission_grants": [], "permission_denials": []}
ADMIN = {"id": 2, "role": "admin", "username": "manager", "permission_grants": [], "permission_denials": []}
CASHIER = {"id": 3, "role": "cashier", "username": "till", "permission_grants": [], "permission_denials": []}


def _effective(role, grants, denials):
    return effective_actions({
        "role": role,
        "permission_grants": grants,
        "permission_denials": denials,
    })


class UserOverrideTests(unittest.TestCase):
    def test_three_cashiers_stay_independent(self):
        role_default = set(role_actions("cashier"))
        people = {
            "A": {"grants": [], "denials": []},
            "B": {"grants": [], "denials": []},
            "C": {"grants": [], "denials": []},
        }
        changed = apply_permission_override(
            SUPER, "cashier", people["A"]["grants"], people["A"]["denials"], "sales.void", "off",
        )
        people["A"]["grants"] = changed["permission_grants"]
        people["A"]["denials"] = changed["permission_denials"]
        changed = apply_permission_override(
            SUPER, "cashier", people["A"]["grants"], people["A"]["denials"], "inventory.receive", "on",
        )
        people["A"]["grants"] = changed["permission_grants"]
        people["A"]["denials"] = changed["permission_denials"]
        changed = apply_permission_override(
            SUPER, "cashier", people["B"]["grants"], people["B"]["denials"], "sales.void", "on",
        )
        people["B"]["grants"] = changed["permission_grants"]
        people["B"]["denials"] = changed["permission_denials"]

        self.assertNotIn("sales.void", _effective("cashier", people["A"]["grants"], people["A"]["denials"]))
        self.assertIn("inventory.receive", _effective("cashier", people["A"]["grants"], people["A"]["denials"]))
        self.assertIn("sales.void", _effective("cashier", people["B"]["grants"], people["B"]["denials"]))
        self.assertNotIn("inventory.receive", _effective("cashier", people["B"]["grants"], people["B"]["denials"]))
        self.assertEqual(_effective("cashier", people["C"]["grants"], people["C"]["denials"]), role_default)
        self.assertNotIn("sales.void", role_default)

    def test_role_default_is_labelled_separately_from_an_override(self):
        rows = {row["key"]: row for row in user_permission_rows("cashier", ["sales.void"], ["sales.create"])}
        self.assertEqual(rows["sales.create"]["state"], "off")
        self.assertEqual(rows["sales.void"]["state"], "on")
        self.assertEqual(rows["sales.refund"]["state"], "inherited")
        self.assertEqual(rows["inventory.adjust_stock"]["state"], "restricted")

    def test_inherit_removes_only_that_override(self):
        changed = apply_permission_override(SUPER, "cashier", ["sales.void"], ["sales.create"], "sales.create", "inherit")
        self.assertEqual(changed["permission_grants"], ["sales.void"])
        self.assertEqual(changed["permission_denials"], [])
        self.assertIn("sales.create", _effective("cashier", changed["permission_grants"], changed["permission_denials"]))

    def test_an_admin_can_change_one_manager_without_changing_the_role(self):
        changed = apply_permission_override(ADMIN, "manager", [], [], "sales.void", "off")
        self.assertNotIn("error", changed)
        self.assertNotIn("sales.void", _effective("manager", changed["permission_grants"], changed["permission_denials"]))
        self.assertIn("sales.create", _effective("manager", changed["permission_grants"], changed["permission_denials"]))
        enabled = apply_permission_override(
            ADMIN, "manager", changed["permission_grants"], changed["permission_denials"], "inventory.direct_price", "on",
        )
        self.assertIn("inventory.direct_price", _effective("manager", enabled["permission_grants"], enabled["permission_denials"]))
        self.assertNotIn("sales.void", _effective("manager", enabled["permission_grants"], enabled["permission_denials"]))
        untouched = _effective("manager", [], [])
        self.assertIn("sales.void", untouched)
        self.assertNotIn("inventory.direct_price", untouched)

    def test_a_lower_role_cannot_unlock_a_protected_permission(self):
        blocked = apply_permission_override(SUPER, "cashier", [], [], "inventory.adjust_stock", "on")
        self.assertEqual(blocked.get("status"), 400)
        blocked = apply_permission_override(ADMIN, "cashier", [], [], "license.manage", "on")
        self.assertIn(blocked.get("status"), (400, 403))
        blocked = apply_permission_override(CASHIER, "cashier", [], [], "sales.void", "on")
        self.assertEqual(blocked.get("status"), 403)
        blocked = apply_permission_override(SUPER, "viewer", [], [], "sales.create", "on")
        self.assertEqual(blocked.get("status"), 400)
        blocked = apply_permission_override(SUPER, "superadmin", [], [], "sales.void", "off")
        self.assertEqual(blocked.get("status"), 400)


if __name__ == "__main__":
    unittest.main()
