# -*- coding: utf-8 -*-
"""HTTP 层鉴权集成测试（TestClient）。"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["EEW_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test_http.db")
os.environ["EEW_ADMIN_EMAIL"] = "admin@test.local"
os.environ["EEW_ADMIN_PASSWORD"] = "admin-pass-1"
# 避免启动 USGS 轮询等
os.environ["EEW_SKIP_POLLERS"] = "1"

import db  # noqa: E402
import auth  # noqa: E402


class HttpAuthTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import db as dbmod
        import auth as authmod
        os.environ["EEW_ADMIN_EMAIL"] = "admin@test.local"
        os.environ["EEW_ADMIN_PASSWORD"] = "admin-pass-1"
        dbmod.rebind(os.path.join(tempfile.mkdtemp(), "test_http.db"))
        authmod.ensure_bootstrap_admin()
        import monitor
        from fastapi.testclient import TestClient
        cls.monitor = monitor
        cls.TestClient = TestClient

    def setUp(self):
        # 每个用例独立客户端，避免会话 Cookie 串测
        self.client = self.TestClient(self.monitor.app, raise_server_exceptions=False)

    def test_public_status_no_auth(self):
        r = self.client.get("/api/status")
        self.assertEqual(r.status_code, 200)
        self.assertIn("server_ok", r.json())

    def test_config_restricted_to_loopback(self):
        r = self.client.get("/api/config")
        self.assertEqual(r.status_code, 403)

    def test_config_requires_internal_token(self):
        from starlette.testclient import TestClient
        c = TestClient(self.monitor.app, client=("127.0.0.1", 9), raise_server_exceptions=False)
        r = c.get("/api/config")
        self.assertEqual(r.status_code, 403)
        r = c.get("/api/config", headers={"X-EEW-Internal-Token": "wrong"})
        self.assertEqual(r.status_code, 403)
        import db as dbmod
        r = c.get("/api/config", headers={"X-EEW-Internal-Token": dbmod.internal_token()})
        self.assertEqual(r.status_code, 200)
        self.assertIsInstance(r.json(), list)

    def test_engine_requires_login(self):
        r = self.client.get("/api/engine/params")
        self.assertEqual(r.status_code, 401)

    def test_strategies_requires_login(self):
        r = self.client.get("/api/strategies")
        self.assertEqual(r.status_code, 401)

    def test_admin_requires_admin(self):
        r = self.client.get("/api/admin/users")
        self.assertEqual(r.status_code, 401)
        db.create_invite_code("INV-H", created_by=None, expires_at="2099-01-01T00:00:00")
        r = self.client.post("/api/auth/register", json={
            "email": "u@test.local", "password": "password1", "invite_code": "INV-H"
        })
        self.assertEqual(r.status_code, 200)
        r = self.client.get("/api/admin/users")
        self.assertEqual(r.status_code, 403)

    def test_admin_login_and_invite(self):
        r = self.client.post("/api/auth/login", json={
            "email": "admin@test.local", "password": "admin-pass-1"
        })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["user"]["role"], "admin")
        r = self.client.post("/api/admin/invite-codes", json={"expires_days": 3})
        self.assertEqual(r.status_code, 200)
        code = r.json()["code"]
        self.assertTrue(code)
        r = self.client.get("/api/admin/invite-codes")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(any(i["code"] == code for i in r.json()["invite_codes"]))

    def test_strategy_crud_ownership(self):
        r = self.client.post("/api/auth/login", json={
            "email": "admin@test.local", "password": "admin-pass-1"
        })
        self.assertEqual(r.status_code, 200)
        payload = {
            "name": "测试点", "lat": 26.5, "lng": 101.7,
            "min_intensity": 1.0, "max_intensity": 5.0, "max_distance": 800,
            "sound": "electronic", "call": "0",
            "push_url": "https://api.day.app/REDACTED", "panel_url": "",
            "eqlist_fallback": False,
        }
        r = self.client.post("/api/strategies", json=payload)
        self.assertEqual(r.status_code, 200)
        sid = r.json()["id"]
        r = self.client.put(f"/api/strategies/{sid}", json={**payload, "name": "改名"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["strategy"]["name"], "改名")
        self.assertEqual(r.json()["strategy"]["push_url"], "https://api.day.app/REDACTED")
        r = self.client.delete(f"/api/strategies/{sid}")
        self.assertEqual(r.status_code, 200)

    def test_map_data_hides_devices_for_guest(self):
        r = self.client.get("/api/map_data")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json().get("devices", []), [])


if __name__ == "__main__":
    unittest.main()
