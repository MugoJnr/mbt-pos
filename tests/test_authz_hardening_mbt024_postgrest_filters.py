"""MBT-024 regression: user input cannot add or change PostgREST filters.

Original weakness: filters were built as text, e.g.
f"license_key=eq.{clean_key}&is_active=eq.true" with the key unescaped, so
'&' added filters; values inside or=(...) were URL-encoded only, and PostgREST
decodes before parsing, so a ',' added a condition.
"""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import unquote


class Mbt024LicenceResetQuery(unittest.TestCase):
    def _run(self, key):
        import desktop.utils.api_client as ac
        calls = []

        def _select(table, query, *a, **k):
            calls.append((table, query))
            return []

        engine = MagicMock()
        engine.get_status_dict.return_value = {"license_key": ""}
        engine.store.get.return_value = ""
        with patch("licensing.license_engine.LicenseEngine", return_value=engine), \
                patch("backend.cloud.platform_service.service_select", side_effect=_select), \
                patch.object(ac, "_db", MagicMock()), \
                patch.object(ac, "_recovery_lockout_status", return_value=None), \
                patch.object(ac, "_record_recovery_attempt", MagicMock()), \
                patch.object(ac, "_audit", MagicMock()):
            api = ac.APIClient.__new__(ac.APIClient)
            result = api.reset_admin_via_license_key(key, "admin", "new-pass-123")
        return result, calls

    def test_ampersand_in_key_cannot_add_filters(self):
        result, calls = self._run("MBT-X&license_key=neq.none&or=(is_active.eq.false)")
        self.assertIn("error", result)
        for _table, query in calls:
            self.assertEqual(query.count("&"), 1, query)  # only the fixed &is_active=eq.true
            self.assertNotIn("neq.none", query)

    def test_well_formed_key_no_longer_queries_the_cloud(self):
        # MBT-008 removed the licence-key reset path, so no PostgREST filter is
        # built from the key at all (strictly narrower than the MBT-024 fix).
        result, calls = self._run("MBT-MON-AAAA-BBBB-CCCC")
        self.assertIn("error", result)
        self.assertEqual(calls, [])


class Mbt024Helpers(unittest.TestCase):
    def test_eq_value_encodes_separators(self):
        from backend.cloud.pgrest import eq_value
        self.assertEqual(eq_value("a&b=c,d(e)"), "a%26b%3Dc%2Cd%28e%29")
        self.assertEqual(eq_value("2f1c-uuid"), "2f1c-uuid")

    def test_list_value_is_one_literal_after_decoding(self):
        from backend.cloud.pgrest import list_value
        self.assertEqual(unquote(list_value('x,status.eq.paid)')), '"x,status.eq.paid)"')
        self.assertEqual(unquote(list_value('a"b\\c')), '"a\\"b\\\\c"')

    def test_search_term_cannot_add_conditions(self):
        from backend.cloud.platform_service import _ilike_or
        decoded = unquote(_ilike_or(["invoice_number", "customer_name"], "x,status.eq.paid"))
        self.assertEqual(
            decoded,
            'or=(invoice_number.ilike."*x,status.eq.paid*",customer_name.ilike."*x,status.eq.paid*")',
        )

    def test_sale_detail_source_id_cannot_widen_the_or(self):
        import backend.cloud.platform_service as ps
        queries = []

        def _strict(table, query, *a, **k):
            queries.append(query)
            if table == "cloud_sales":
                return [{"device_id": "dev-1", "source_id": "s1"}]
            return []

        with patch.object(ps, "service_select_strict", side_effect=_strict), \
                patch.object(ps, "service_select", side_effect=lambda t, q, *a, **k: queries.append(q) or []):
            ps.analytics_sale_detail("org-1", "dev-1", "s1,sale_id.not.is.null")
        or_parts = [unquote(q) for q in queries if "or=(" in unquote(q)]
        self.assertTrue(or_parts)
        for q in or_parts:
            self.assertIn('sale_source_id.eq."s1,sale_id.not.is.null"', q)

    def test_licence_server_ids_are_escaped(self):
        from backend.cloud.license_server import CloudLicenseServer
        srv = CloudLicenseServer.__new__(CloudLicenseServer)
        seen = []
        srv._rows = lambda table, query: seen.append(query) or []
        srv.list_licenses("org-1&select=*,secret")
        self.assertTrue(seen[0].startswith("org_id=eq.org-1%26select%3D%2A%2Csecret&"), seen[0])


if __name__ == "__main__":
    unittest.main()
