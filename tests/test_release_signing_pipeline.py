"""Release pipeline produces what the 3.1.101+ updater needs (MBT-009).

A till installs silently only a release whose MBT_POS_Setup.exe.sig verifies
against the pinned key. These tests keep the pieces of that chain together:
the public key copies, the installer files, the mirror allowlist, and the
publish script refusing an unsigned release.
"""
from __future__ import annotations

import base64
import importlib.util
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import padding, rsa  # noqa: E402


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _xml_numbers(xml: str) -> tuple[int, int]:
    mod = re.search(r"<Modulus>([^<]+)</Modulus>", xml).group(1)
    exp = re.search(r"<Exponent>([^<]+)</Exponent>", xml).group(1)
    return (int.from_bytes(base64.b64decode(mod), "big"),
            int.from_bytes(base64.b64decode(exp), "big"))


class PublicKeyCopiesTests(unittest.TestCase):
    def setUp(self):
        self.pem = (ROOT / "deploy" / "update_pubkey.pem").read_text(encoding="ascii")
        self.pub = serialization.load_pem_public_key(self.pem.encode("ascii"))

    def test_helper_xml_matches_pem(self):
        xml = (ROOT / "deploy" / "update_pubkey.xml").read_text(encoding="ascii")
        nums = self.pub.public_numbers()
        self.assertEqual(_xml_numbers(xml), (nums.n, nums.e))

    def test_pinned_constant_matches_pem(self):
        from backend import update_signing
        self.assertTrue(update_signing.PINNED_PUBLIC_KEYS_PEM)
        pinned = serialization.load_pem_public_key(
            update_signing.PINNED_PUBLIC_KEYS_PEM[0].encode("ascii"))
        self.assertEqual(pinned.public_numbers(), self.pub.public_numbers())
        self.assertGreaterEqual(pinned.key_size, 3072)

    def test_installer_ships_both_key_files(self):
        nsi = (ROOT / "installer.nsi").read_text(encoding="utf-8", errors="ignore")
        for name in ("update_pubkey.xml", "update_pubkey.pem"):
            line = next(l for l in nsi.splitlines() if name in l and "File" in l)
            self.assertNotIn("/nonfatal", line, f"{name} must fail the build when missing")


class MirrorAllowlistTests(unittest.TestCase):
    def test_signature_is_mirrored(self):
        from backend.release_repos import is_mirror_asset
        self.assertTrue(is_mirror_asset("MBT_POS_Setup.exe.sig"))
        self.assertFalse(is_mirror_asset("update_signing_private.pem"))


class PublishRefusesUnsignedTests(unittest.TestCase):
    def setUp(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        self.pub = self.key.public_key()
        self.pub_script = _load("publish_release_3_under_test", "scripts/publish_release_3.py")
        self.tmp = tempfile.TemporaryDirectory()
        self.sig = Path(self.tmp.name) / "MBT_POS_Setup.exe.sig"
        self.vj = {"version": "3.1.101", "checksum_sha256": "a" * 64}

    def tearDown(self):
        self.tmp.cleanup()

    def _sign(self, version, sha):
        from backend.update_signing import signed_message
        raw = self.key.sign(signed_message(version, sha), padding.PKCS1v15(), hashes.SHA256())
        return base64.b64encode(raw).decode() + "\n"

    def _verify(self):
        with mock.patch.object(self.pub_script, "SIGNATURE", self.sig), \
                mock.patch("backend.update_signing.pinned_public_keys", return_value=[self.pub]):
            self.pub_script.verify_release_signature(self.vj)

    def test_missing_signature_refused(self):
        with self.assertRaises(SystemExit):
            self._verify()

    def test_good_signature_accepted(self):
        self.sig.write_text(self._sign("3.1.101", "a" * 64), encoding="ascii")
        self._verify()

    def test_signature_for_other_build_refused(self):
        self.sig.write_text(self._sign("3.1.101", "b" * 64), encoding="ascii")
        with self.assertRaises(SystemExit):
            self._verify()

    def test_release_assets_include_signature(self):
        self.assertIn(self.pub_script.SIGNATURE, [self.pub_script.SETUP,
                                                   self.pub_script.SIDECAR,
                                                   self.pub_script.SIGNATURE])
        src = (ROOT / "scripts" / "publish_release_3.py").read_text(encoding="utf-8")
        self.assertIn("files = [SETUP, SIDECAR, SIGNATURE]", src)


class MirrorRaceTests(unittest.TestCase):
    def setUp(self):
        self.mirror = _load("mirror_under_test", "scripts/mirror_release_to_public.py")
        self.tmp = tempfile.TemporaryDirectory()
        self.files = []
        for name, size in (("MBT_POS_Setup.exe", 10), ("MBT_POS_Setup.exe.sha256", 3)):
            p = Path(self.tmp.name) / name
            p.write_bytes(b"x" * size)
            self.files.append(p)

    def tearDown(self):
        self.tmp.cleanup()

    def test_identical_published_release_is_left_alone(self):
        state = {"exists": True, "draft": False,
                 "assets": {"MBT_POS_Setup.exe": 10, "MBT_POS_Setup.exe.sha256": 3}}
        self.assertTrue(self.mirror.already_mirrored(self.files, state))

    def test_draft_or_different_release_is_not_skipped(self):
        same = {"MBT_POS_Setup.exe": 10, "MBT_POS_Setup.exe.sha256": 3}
        self.assertFalse(self.mirror.already_mirrored(
            self.files, {"exists": True, "draft": True, "assets": same}))
        self.assertFalse(self.mirror.already_mirrored(
            self.files, {"exists": True, "draft": False,
                         "assets": {"MBT_POS_Setup.exe": 11, "MBT_POS_Setup.exe.sha256": 3}}))
        self.assertFalse(self.mirror.already_mirrored(
            self.files, {"exists": False, "draft": False, "assets": {}}))

    def test_publish_skips_when_already_mirrored(self):
        state = {"exists": True, "draft": False,
                 "assets": {"MBT_POS_Setup.exe": 10, "MBT_POS_Setup.exe.sha256": 3}}
        with mock.patch.object(self.mirror, "wait_for_other_publisher", return_value=state), \
                mock.patch.object(self.mirror, "_run") as run:
            self.mirror.publish_assets("v3.1.101", self.files, "t", "n", "tok", False)
        run.assert_not_called()


class ReleaseWorkflowTests(unittest.TestCase):
    def test_workflow_signs_before_publishing(self):
        wf = (ROOT / ".github" / "workflows" / "release-windows.yml").read_text(encoding="utf-8")
        self.assertIn("--sign", wf)
        self.assertLess(wf.index("--sign"), wf.index("--publish"))
        self.assertIn("MBT_CONFIRM_PRODUCTION", wf)
        self.assertNotIn("--skip-cloud", wf)


if __name__ == "__main__":
    unittest.main()
