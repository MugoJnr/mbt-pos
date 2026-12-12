"""Disposable QA MBT POS web server for browser smoke tests (never a live shop).

Usage: python scripts/qa_mpesa_qa_server.py <port>
Creates a temporary data root, a Super Admin user (admin / admin-pass) and serves the
built dashboard plus the API on 127.0.0.1:<port>.
"""
from __future__ import annotations

import os
import sys
import tempfile
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["MBT_TEST_INSTANCE"] = "1"
os.environ.setdefault("MBT_TEST_ALLOW_UNACTIVATED_WRITES", "1")
os.environ.setdefault("MBT_TEST_BCRYPT_ROUNDS", "4")
TMP = tempfile.mkdtemp(prefix="mbt-qa-mpesa-")
os.environ["MBT_DATA_ROOT"] = TMP
DB = os.path.join(TMP, "qa.db")


def main(port: int) -> None:
    for p in (patch("mbt_paths.get_db_path", return_value=DB),
              patch("desktop.utils.api_client.get_db_path", return_value=DB),
              patch("backend.mpesa_service.get_db_path", return_value=DB),
              patch("backend.mpesa_service.get_data_dir", return_value=TMP),
              patch("backend.daraja_secrets.get_data_dir", return_value=TMP)):
        p.start()
    import desktop.utils.api_client as ac
    ac._SCHEMA_READY = False
    db = ac._db()
    db.execute("INSERT INTO users (username, password_hash, role, full_name, is_active) VALUES (?,?,?,?,1)",
               ("admin", ac._hash_pw("admin-pass"), "superadmin", "QA Owner"))
    db.commit()
    db.close()
    import backend.app as appmod
    appmod.DB_PATH = DB
    print("QA SERVER READY", port, TMP, flush=True)
    appmod.app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False)


if __name__ == "__main__":
    main(int(sys.argv[1]))
