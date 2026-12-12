"""Headless Chrome smoke test of /mpesa and /settings against a disposable QA server.

Run with a Python that has Playwright:  pwvenv/bin/python scripts/qa_mpesa_browser_smoke.py --server-python venv311/bin/python
Prints BROWSER SMOKE OK on success. Screenshots go to $MBT_SMOKE_SHOTS (optional).
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--server-python", default=sys.executable)
    ap.add_argument("--chrome", default="/usr/bin/google-chrome")
    args = ap.parse_args()
    port = free_port()
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    server = subprocess.Popen([args.server_python, os.path.join(ROOT, "scripts", "qa_mpesa_qa_server.py"), str(port)],
                              cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(240):
            try:
                urllib.request.urlopen(base + "/api/dashboard-version", timeout=1)
                break
            except Exception:
                if server.poll() is not None:
                    print(server.stdout.read())
                    return 2
                time.sleep(0.25)
        req = urllib.request.Request(base + "/api/auth/login", data=json.dumps(
            {"username": "admin", "password": "admin-pass"}).encode(), headers={"Content-Type": "application/json"})
        login = json.loads(urllib.request.urlopen(req, timeout=10).read())
        token, user = login["token"], login["user"]
        from playwright.sync_api import sync_playwright
        errors: list[str] = []
        shots = os.environ.get("MBT_SMOKE_SHOTS", "")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=args.chrome, headless=True, args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1366, "height": 900})
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base + "/login")
            page.evaluate("([t, u]) => { localStorage.setItem('mbt_token', t); localStorage.setItem('mbt_user', JSON.stringify(u)); }",
                          [token, user])
            page.goto(base + "/mpesa")
            page.wait_for_selector("[data-testid=mpesa-status-banner]", timeout=30000)
            state = page.get_attribute("[data-testid=mpesa-status-banner]", "data-state")
            assert state == "not_configured", state
            assert "Not configured" in page.inner_text("[data-testid=mpesa-status-banner]")
            page.get_by_role("button", name="Start M-Pesa setup").click()
            page.wait_for_selector("[data-testid=mpesa-wizard]")
            wizard = page.inner_text("[data-testid=mpesa-wizard]")
            for step in ("Integration mode", "Payment arrangement", "Daraja keys", "Callback address",
                         "Sandbox or Production", "Check connection", "KES 1 test payment", "Turn on"):
                assert step in wizard, step
            page.get_by_role("button", name="Next").click()
            assert "Buy Goods Till" in page.inner_text("[data-testid=mpesa-wizard]")
            page.wait_for_selector("[data-testid=mpesa-monitoring]")
            if shots:
                page.screenshot(path=os.path.join(shots, "mpesa.png"), full_page=True)
            page.goto(base + "/settings")
            try:
                page.wait_for_selector("[data-testid=settings-mpesa-status] [data-testid=mpesa-status-banner]",
                                       state="attached", timeout=30000)
            except Exception:
                print("SETTINGS PAGE TEXT:", page.inner_text("body")[:2000], "ERRORS:", errors)
                raise
            body = page.inner_text("body")
            assert "STK Push is not implemented" not in body
            assert "Open M-Pesa Setup Wizard" in body
            if shots:
                page.screenshot(path=os.path.join(shots, "settings.png"), full_page=True)
            browser.close()
        bad = [e for e in errors if "favicon" not in e.lower()]
        if bad:
            print("CONSOLE ERRORS:", bad)
            return 1
        print("BROWSER SMOKE OK", state)
        return 0
    finally:
        server.terminate()
        try:
            server.wait(10)
        except Exception:
            server.kill()


if __name__ == "__main__":
    sys.exit(main())
