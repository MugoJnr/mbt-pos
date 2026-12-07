"""
MBT POS — Embedded Live Dashboard Service
MugoByte Technologies | mugobyte.com

Starts the Flask web dashboard in-process when the desktop app launches.
No separate CMD window or Python subprocess — runs as a daemon thread.
"""
import json
import logging
import os
import threading
import time
import urllib.request
from pathlib import Path

log = logging.getLogger('web_service')

_DEFAULT_PORT = 5050
_DEFAULT_HOST = '127.0.0.1'


def _load_web_config():
    try:
        from backend.cloudflare_setup import load_web_config
        return load_web_config()
    except Exception:
        pass
    return {}


def _is_alive(port: int) -> bool:
    try:
        r = urllib.request.urlopen(
            f'http://127.0.0.1:{port}/api/health', timeout=2)
        return r.status == 200
    except Exception:
        return False


class WebDashboardService:
    """Runs Flask HTTP server in a background thread (same process as desktop)."""

    def __init__(self, host: str = _DEFAULT_HOST, port: int | None = None):
        cfg = _load_web_config()
        self.host = cfg.get('flask_host', host)
        self.port = port or int(cfg.get('flask_port', _DEFAULT_PORT))
        if os.environ.get('MBT_TEST_INSTANCE') == '1':
            override = (os.environ.get('MBT_API_PORT') or '').strip()
            if override.isdigit() and int(override) not in (0, 5050):
                self.port = int(override)
        self._server = None
        self._thread = None
        self._tunnel = None
        self._lock = threading.Lock()
        self.running = False

    @property
    def url(self) -> str:
        return f'http://127.0.0.1:{self.port}'

    def start(self) -> bool:
        with self._lock:
            if self.running:
                self._schedule_tunnel_start()
                return True
            if os.environ.get('MBT_TEST_INSTANCE') == '1' and int(self.port) == 5050:
                log.error('Test instance refused to attach to port 5050')
                return False
            if _is_alive(self.port):
                log.info('Web dashboard already running on port %s', self.port)
                self.running = True
                self._schedule_tunnel_start()
                return True
            try:
                from backend.app import app, init_db
                init_db()
                from werkzeug.serving import make_server

                self._server = make_server(
                    self.host, self.port, app, threaded=True)
                self._thread = threading.Thread(
                    target=self._server.serve_forever,
                    name='MBT-WebDashboard',
                    daemon=True,
                )
                self._thread.start()

                # Short poll only — tunnel work is always backgrounded
                for _ in range(12):
                    time.sleep(0.1)
                    if _is_alive(self.port):
                        log.info('Web dashboard live at %s', self.url)
                        self.running = True
                        self._schedule_tunnel_start()
                        return True

                log.warning(
                    'Web dashboard thread started but health check timed out')
                self.running = True
                self._schedule_tunnel_start()
                return True
            except OSError as e:
                if _is_alive(self.port):
                    log.info('Port %s in use — reusing existing dashboard',
                             self.port)
                    self.running = True
                    self._schedule_tunnel_start()
                    return True
                log.error('Failed to bind web dashboard port %s: %s',
                          self.port, e)
                return False
            except Exception as e:
                log.error('Failed to start web dashboard: %s', e, exc_info=True)
                return False

    def _schedule_tunnel_start(self):
        """Never run tunnel restart / remote HTTPS on the caller thread."""
        if os.environ.get('MBT_TEST_INSTANCE') == '1':
            log.info('Test instance does not start the Cloudflare tunnel')
            return
        if getattr(self, '_tunnel_start_scheduled', False):
            return
        self._tunnel_start_scheduled = True
        threading.Thread(
            target=self._start_tunnel_if_configured,
            daemon=True,
            name='CF-Tunnel-Start',
        ).start()

    def _start_tunnel_if_configured(self):
        try:
            from backend.cloudflare_setup import (
                CloudflareTunnelService, _http_check, load_web_config,
            )
            self._tunnel = CloudflareTunnelService()
            cfg = load_web_config()
            if not cfg.get('remote_enabled'):
                return
            started = self._tunnel.start()
            port = int(cfg.get('flask_port', _DEFAULT_PORT))
            local_ok, local_detail = _http_check(
                f'http://127.0.0.1:{port}/api/health')
            if local_ok:
                log.info('Local web dashboard healthy at %s', self.url)
            else:
                log.warning('Local web health check failed: %s', local_detail)
            if started:
                domain = cfg.get('tunnel_domain', '')
                if domain:
                    # Tenant routing: single-shop PC — Host should match tunnel_domain
                    try:
                        self._warn_host_mismatch(domain)
                    except Exception:
                        pass
                    remote_ok, remote_detail = _http_check(
                        f'https://{domain}/api/health', timeout=12)
                    if remote_ok:
                        log.info('Remote dashboard live: https://%s', domain)
                        try:
                            from backend.cloudflare_setup import mark_remote_active_if_healthy
                            mark_remote_active_if_healthy(
                                domain=domain,
                                verify={'remote_https_ok': True, 'dns_ok': True,
                                        'public_dns_ok': True},
                            )
                        except Exception:
                            pass
                    else:
                        log.warning(
                            'Tunnel process started but remote check failed '
                            '(%s) — DNS may still be propagating (not ACTIVE)',
                            remote_detail)
                else:
                    log.warning('Remote enabled but tunnel_domain is not set')
            else:
                log.warning('Cloudflare tunnel did not start — check logs/cloudflared.log')
                try:
                    from backend.cloudflare_setup import (
                        needs_auto_cloudflare_setup, start_auto_cloudflare,
                    )
                    need, reason = needs_auto_cloudflare_setup()
                    if need or reason in (
                        'needs_one_time_setup', 'start_tunnel', 'full_setup',
                        'start_token_tunnel',
                    ):
                        start_auto_cloudflare()
                except Exception:
                    pass
        except Exception as e:
            log.warning('Cloudflare tunnel: %s', e)
        finally:
            self._tunnel_start_scheduled = False

    def _warn_host_mismatch(self, expected_domain: str):
        """Document/detect Host≠tunnel_domain (single-tenant; no multi-shop map)."""
        # No live request here — log guidance for operators diagnosing portal 404s
        if not expected_domain:
            return
        log.debug(
            'Tenant routing: this PC serves only https://%s '
            '(Host-based multi-shop lookup is not used)',
            expected_domain)

    def stop(self):
        with self._lock:
            if self._tunnel:
                try:
                    self._tunnel.stop()
                except Exception:
                    pass
                self._tunnel = None
            if not self._server:
                self.running = False
                return
            try:
                self._server.shutdown()
            except Exception:
                pass
            self._server = None
            self._thread = None
            self.running = False
            log.info('Web dashboard stopped')
