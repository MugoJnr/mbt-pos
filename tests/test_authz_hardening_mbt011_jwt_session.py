"""MBT-011 regression: a token must match its session; the JWT secret is sealed at rest.

Original attack: with the plaintext config/.jwt_secret, anyone could sign
{user_id: <superadmin>, sid: <a cashier's live session>} and be accepted as
the superadmin, because the session row was never compared with user_id.
"""
from __future__ import annotations

import base64
import os
import time
import unittest

import jwt
import pytest

from authz_support import AuthzBase


class Mbt011TokenBoundToSession(AuthzBase):
    def _sid_and_shop(self, headers):
        token = headers["Authorization"].split(" ", 1)[1]
        data = jwt.decode(token, self.appmod.SECRET_KEY, algorithms=["HS256"])
        return data["sid"], data.get("shop", "")

    def _forge(self, user_id, sid, shop):
        return {"Authorization": "Bearer " + jwt.encode({
            "user_id": user_id, "username": "boss", "role": "superadmin",
            "sid": sid, "shop": shop,
            "iat": int(time.time()), "exp": int(time.time()) + 600,
        }, self.appmod.SECRET_KEY, algorithm="HS256")}

    def test_token_naming_another_user_with_a_cashier_session_is_refused(self):
        cashier = self.login("cashier")
        sid, shop = self._sid_and_shop(cashier)
        db = self.ac._db()
        boss_id = db.execute("SELECT id FROM users WHERE username='boss'").fetchone()["id"]
        db.close()
        r = self.client.get("/api/users", headers=self._forge(boss_id, sid, shop))
        self.assertEqual(r.status_code, 401, r.get_json())

    def test_legitimate_superadmin_and_cashier_sessions_still_work(self):
        boss = self.login("boss")
        self.assertEqual(self.client.get("/api/users", headers=boss).status_code, 200)
        cashier = self.login("cashier")
        # The cashier is authenticated (not 401); the permission layer decides.
        self.assertNotEqual(self.client.get("/api/users", headers=cashier).status_code, 401)

    def test_logout_still_ends_the_session(self):
        boss = self.login("boss")
        self.assertEqual(self.client.post("/api/auth/logout", headers=boss).status_code, 200)
        self.assertEqual(self.client.get("/api/users", headers=boss).status_code, 401)


def _fake_protect(data: bytes) -> bytes:
    return b"SEALED" + bytes(b ^ 0x5A for b in data)


def _fake_unprotect(data: bytes) -> bytes:
    if not data.startswith(b"SEALED"):
        raise OSError("not ours")
    return bytes(b ^ 0x5A for b in data[6:])


@pytest.fixture
def sealed_env(monkeypatch, tmp_path):
    import runtime_security as rs
    monkeypatch.delenv("MBT_JWT_SECRET", raising=False)
    monkeypatch.delenv("MBT_ACTIVATION_HMAC_SECRET", raising=False)
    monkeypatch.delenv("MBT_ENV", raising=False)
    monkeypatch.setattr(rs, "_secret_file", lambda name: tmp_path / "config" / name)
    monkeypatch.setattr(rs, "_dpapi_available", lambda: True)
    monkeypatch.setattr(rs, "_dpapi_protect", _fake_protect)
    monkeypatch.setattr(rs, "_dpapi_unprotect", _fake_unprotect)
    return rs, tmp_path / "config"


def test_new_secret_is_written_sealed(sealed_env):
    rs, cfg = sealed_env
    value = rs.get_jwt_secret()
    text = (cfg / ".jwt_secret").read_text(encoding="utf-8")
    assert text.startswith("dpapi:v1:")
    assert value not in text
    assert rs.get_jwt_secret() == value  # stable across reads


def test_legacy_plain_secret_is_kept_and_upgraded(sealed_env):
    rs, cfg = sealed_env
    cfg.mkdir(parents=True)
    legacy = "L" * 64
    (cfg / ".jwt_secret").write_text(legacy, encoding="utf-8")
    assert rs.get_jwt_secret() == legacy  # existing sign-ins and cloud identity keep working
    text = (cfg / ".jwt_secret").read_text(encoding="utf-8")
    assert text.startswith("dpapi:v1:") and legacy not in text
    assert rs.get_jwt_secret() == legacy


def test_unreadable_jwt_secret_is_kept_aside_and_replaced(sealed_env):
    rs, cfg = sealed_env
    cfg.mkdir(parents=True)
    foreign = "dpapi:v1:" + base64.b64encode(b"other-account-blob").decode()
    (cfg / ".jwt_secret").write_text(foreign, encoding="utf-8")
    value = rs.get_jwt_secret()
    assert len(value) >= 32
    backups = [p for p in os.listdir(cfg) if p.startswith(".jwt_secret.unreadable-")]
    assert backups, "the unreadable file must be kept so it can be restored"
    assert (cfg / backups[0]).read_text(encoding="utf-8") == foreign


def test_unreadable_activation_secret_is_never_silently_replaced(sealed_env):
    rs, cfg = sealed_env
    cfg.mkdir(parents=True)
    foreign = "dpapi:v1:" + base64.b64encode(b"other-account-blob").decode()
    (cfg / ".activation_hmac_secret").write_text(foreign, encoding="utf-8")
    with pytest.raises(RuntimeError):
        rs.get_activation_hmac_secret()
    assert (cfg / ".activation_hmac_secret").read_text(encoding="utf-8") == foreign


def test_without_dpapi_the_plain_file_still_works(monkeypatch, tmp_path):
    import runtime_security as rs
    monkeypatch.delenv("MBT_JWT_SECRET", raising=False)
    monkeypatch.delenv("MBT_ENV", raising=False)
    monkeypatch.setattr(rs, "_secret_file", lambda name: tmp_path / "config" / name)
    monkeypatch.setattr(rs, "_dpapi_available", lambda: False)
    value = rs.get_jwt_secret()
    assert (tmp_path / "config" / ".jwt_secret").read_text(encoding="utf-8") == value


if __name__ == "__main__":
    unittest.main()
