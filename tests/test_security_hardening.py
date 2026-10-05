# -*- coding: utf-8 -*-
"""加固项回归：SSRF、OpenAPI、事件脱敏、报告鉴权、内部令牌。"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["EEW_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test_sec.db")
os.environ["EEW_ADMIN_EMAIL"] = "sec@admin.local"
os.environ["EEW_ADMIN_PASSWORD"] = "sec-pass-12"
os.environ["EEW_ENV"] = "prod"

import db  # noqa: E402
import auth  # noqa: E402
import urlguard  # noqa: E402


class UrlGuardTest(unittest.TestCase):
    def test_block_private_and_bad_schemes(self):
        self.assertFalse(urlguard.validate_push_url("http://127.0.0.1")[0])
        self.assertFalse(urlguard.validate_push_url("https://192.168.1.1/x")[0])
        self.assertFalse(urlguard.validate_push_url("https://169.254.169.254/")[0])
        self.assertFalse(urlguard.validate_push_url("ftp://x/")[0])
        self.assertFalse(urlguard.validate_push_url("https://user:pass@x/")[0])
        self.assertTrue(urlguard.validate_push_url("")[0])

    def test_resolve_rejects_localhost_name(self):
        ok, why = urlguard.validate_push_url("http://localhost/x", resolve=True)
        # 无 EEW_ALLOW_HTTP_PUSH 时先被 https 拦；显式开 http 再测解析
        os.environ["EEW_ALLOW_HTTP_PUSH"] = "1"
        try:
            ok, why = urlguard.validate_push_url("http://localhost/x", resolve=True)
            self.assertFalse(ok)
        finally:
            os.environ.pop("EEW_ALLOW_HTTP_PUSH", None)

    def test_dns_failure_fails_open(self):
        """DNS 不可用时不误杀合法 Bark 地址（解析不到内网 IP，无 SSRF 风险）。"""
        orig = urlguard._resolved_ips
        urlguard._resolved_ips = lambda host: None
        try:
            ok, why = urlguard.validate_push_url("https://api.day.app/REDACTED", resolve=True)
            self.assertTrue(ok, why)
        finally:
            urlguard._resolved_ips = orig

    def test_resolved_private_ip_rejected(self):
        import ipaddress
        orig = urlguard._resolved_ips
        urlguard._resolved_ips = lambda host: [ipaddress.ip_address("10.0.0.5")]
        try:
            ok, why = urlguard.validate_push_url("https://evil.example.com/x", resolve=True)
            self.assertFalse(ok)
        finally:
            urlguard._resolved_ips = orig


class HttpHardeningTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.rebind(os.path.join(tempfile.mkdtemp(), "test_sec_http.db"))
        # 显式建管理员，避免与其他测试模块的环境变量互相覆盖
        h, s = auth.hash_password("sec-pass-12")
        try:
            db.create_user("sec@admin.local", h, s, role="admin", display_name="sec")
        except Exception:
            pass
        import monitor
        from starlette.testclient import TestClient
        cls.monitor = monitor
        cls.TestClient = TestClient

    def setUp(self):
        self.client = self.TestClient(self.monitor.app, raise_server_exceptions=False)

    def test_openapi_disabled(self):
        self.assertEqual(self.client.get("/openapi.json").status_code, 404)
        self.assertEqual(self.client.get("/docs").status_code, 404)

    def test_reports_require_auth(self):
        self.assertEqual(self.client.get("/api/reports").status_code, 401)

    def test_events_mask_strategy_names(self):
        r = self.client.get("/api/events")
        self.assertEqual(r.status_code, 200)
        for ev in r.json().get("events", []):
            for row in ev.get("results", []):
                self.assertNotIn("卧室", row.get("name", ""))
                self.assertNotIn("私密", row.get("name", ""))

    def test_status_hides_cpu_for_guest(self):
        r = self.client.get("/api/status")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("cpu", r.json())

    def test_metrics_requires_auth(self):
        self.assertEqual(self.client.get("/api/metrics").status_code, 401)

    def test_security_headers_present(self):
        r = self.client.get("/api/status")
        self.assertEqual(r.headers.get("x-content-type-options"), "nosniff")
        self.assertIn("content-security-policy", {k.lower() for k in r.headers.keys()})

    def test_ssrf_push_url_rejected_on_create(self):
        self.client.post("/api/auth/login", json={
            "email": "sec@admin.local", "password": "sec-pass-12"
        })
        payload = {
            "name": "ssrf", "lat": 1, "lng": 2,
            "min_intensity": 1, "max_intensity": 5, "max_distance": 100,
            "sound": "electronic", "call": "0",
            "push_url": "http://127.0.0.1:9/", "panel_url": "",
            "eqlist_fallback": False,
        }
        r = self.client.post("/api/strategies", json=payload)
        self.assertEqual(r.status_code, 400)
        payload["push_url"] = "https://192.168.0.1/"
        r = self.client.post("/api/strategies", json=payload)
        self.assertEqual(r.status_code, 400)


if __name__ == "__main__":
    unittest.main()
