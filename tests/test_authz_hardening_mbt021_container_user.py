"""MBT-021 residual regression: the web container no longer runs the app as root.

Original issue (trivy DS-0002): deploy/Dockerfile had no user, so gunicorn and
the whole Portal ran as root inside the container.
"""
from __future__ import annotations

import importlib.util
import os
import re
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCKERFILE = os.path.join(ROOT, "deploy", "Dockerfile")
ENTRY = os.path.join(ROOT, "deploy", "docker_entrypoint.py")


def _load_entry():
    spec = importlib.util.spec_from_file_location("mbt_docker_entrypoint", ENTRY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Mbt021Dockerfile(unittest.TestCase):
    def setUp(self):
        with open(DOCKERFILE, encoding="utf-8") as fh:
            self.text = fh.read()

    def test_unprivileged_user_is_created(self):
        self.assertRegex(self.text, r"useradd[^\n]*--uid 10001[^\n]*mbt")

    def test_entrypoint_wraps_the_original_command(self):
        self.assertIn('ENTRYPOINT ["python", "/usr/local/bin/mbt-entrypoint"]', self.text)
        self.assertIn('"backend.app:create_app()"', self.text)
        self.assertIn("COPY deploy/docker_entrypoint.py /usr/local/bin/mbt-entrypoint", self.text)

    def test_only_data_and_config_belong_to_the_app(self):
        self.assertRegex(self.text, r"chown -R mbt:mbt /data /app/config")
        self.assertNotRegex(self.text, r"chown -R mbt:mbt /app(\s|$)")


class Mbt021Entrypoint(unittest.TestCase):
    def setUp(self):
        self.mod = _load_entry()

    def test_non_root_start_just_runs_the_command(self):
        with patch.object(self.mod.os, "geteuid", return_value=1000), \
                patch.object(self.mod.os, "execvp") as ex, \
                patch.object(self.mod, "drop_privileges") as drop:
            self.mod.main(["gunicorn", "x"])
        drop.assert_not_called()
        ex.assert_called_once_with("gunicorn", ["gunicorn", "x"])

    def test_root_start_hands_over_data_then_drops_before_exec(self):
        calls = []
        pw = SimpleNamespace(pw_uid=10001, pw_gid=10001, pw_dir="/home/mbt")
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {"MBT_DATA_ROOT": tmp}), \
                patch.object(self.mod.os, "geteuid", return_value=0), \
                patch.object(self.mod.pwd, "getpwnam", return_value=pw), \
                patch.object(self.mod, "fix_ownership", side_effect=lambda p, u, g: calls.append(("chown", p, u))), \
                patch.object(self.mod, "drop_privileges", side_effect=lambda u: calls.append(("drop", u))), \
                patch.object(self.mod.os, "execvp", side_effect=lambda *a: calls.append(("exec", a[0]))):
            self.mod.main(["gunicorn"])
        self.assertEqual(calls[0], ("chown", tmp, 10001))
        self.assertEqual([c[0] for c in calls], ["chown", "chown", "drop", "exec"])

    def test_refuses_to_continue_if_still_root(self):
        pw = SimpleNamespace(pw_uid=10001, pw_gid=10001, pw_dir="/home/mbt")
        with patch.object(self.mod.pwd, "getpwnam", return_value=pw), \
                patch.object(self.mod.os, "setgroups"), \
                patch.object(self.mod.os, "setgid"), \
                patch.object(self.mod.os, "setuid"), \
                patch.object(self.mod.os, "geteuid", return_value=0), \
                patch.object(self.mod.os, "getuid", return_value=0):
            with self.assertRaises(SystemExit):
                self.mod.drop_privileges("mbt")

    def test_fix_ownership_skips_files_already_owned(self):
        with tempfile.TemporaryDirectory() as tmp:
            open(os.path.join(tmp, "a.db"), "w").close()
            self.assertEqual(self.mod.fix_ownership(tmp, os.getuid(), os.getgid()), 0)


if __name__ == "__main__":
    unittest.main()
