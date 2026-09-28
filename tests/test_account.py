# -*- coding: utf-8 -*-
"""账号 / 会话 / 邀请码 / 策略归属鉴权单元测试。"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 独立测试库
os.environ["EEW_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test_app.db")

import auth  # noqa: E402
import db  # noqa: E402


def _fresh_db():
    path = os.path.join(tempfile.mkdtemp(), "test_app.db")
    db.rebind(path)
    return path


class AuthTestCase(unittest.TestCase):
    def setUp(self):
        _fresh_db()

    def test_password_hash_roundtrip(self):
        h, s = auth.hash_password("secret-pass-1")
        self.assertTrue(auth.verify_password("secret-pass-1", h, s))
        self.assertFalse(auth.verify_password("wrong", h, s))

    def test_register_requires_valid_invite(self):
        with self.assertRaises(ValueError):
            auth.register_user("a@example.com", "password1", "NOPE")

    def test_register_with_invite_and_login(self):
        db.create_invite_code("INV-OK", created_by=None, expires_at="2099-01-01T00:00:00")
        uid = auth.register_user("user1@example.com", "password1", "INV-OK")
        self.assertGreater(uid, 0)
        # 邀请码一次性
        with self.assertRaises(ValueError):
            auth.register_user("user2@example.com", "password1", "INV-OK")
        # 登录
        self.assertEqual(auth.login_user("user1@example.com", "password1"), uid)
        with self.assertRaises(ValueError):
            auth.login_user("user1@example.com", "bad")

    def test_invite_expiry(self):
        db.create_invite_code("INV-OLD", created_by=None, expires_at="2000-01-01T00:00:00")
        with self.assertRaises(ValueError):
            auth.register_user("old@example.com", "password1", "INV-OLD")

    def test_session_and_ban(self):
        db.create_invite_code("INV-S", created_by=None, expires_at="2099-01-01T00:00:00")
        uid = auth.register_user("sess@example.com", "password1", "INV-S")
        db.create_session(uid, "tok-1", expires_days=1)
        self.assertIsNotNone(db.get_session_user("tok-1"))
        db.set_user_status(uid, "banned")
        self.assertIsNone(db.get_session_user("tok-1"))
        with self.assertRaises(ValueError):
            auth.login_user("sess@example.com", "password1")

    def test_strategy_ownership(self):
        db.create_invite_code("INV-A", created_by=None, expires_at="2099-01-01T00:00:00")
        db.create_invite_code("INV-B", created_by=None, expires_at="2099-01-01T00:00:00")
        a = auth.register_user("a@ex.com", "password1", "INV-A")
        b = auth.register_user("b@ex.com", "password1", "INV-B")
        sid = db.create_strategy(a, {
            "name": "A策略", "lat": 26.5, "lng": 101.7,
            "min_intensity": 1, "max_intensity": 5,
            "max_distance": 500, "sound": "electronic", "call": "0",
            "push_url": "https://api.day.app/REDACTED", "panel_url": "", "eqlist_fallback": False,
        })
        # 本人可改
        self.assertTrue(db.update_strategy(sid, a, {"name": "A改"}))
        # 他人不可改
        self.assertFalse(db.update_strategy(sid, b, {"name": "B改"}))
        # 他人不可删
        self.assertFalse(db.delete_strategy(sid, b))
        self.assertTrue(db.delete_strategy(sid, a))

    def test_legacy_strategies_include_push(self):
        db.create_invite_code("INV-L", created_by=None, expires_at="2099-01-01T00:00:00")
        a = auth.register_user("leg@ex.com", "password1", "INV-L")
        db.create_strategy(a, {
            "name": "L", "lat": 1, "lng": 2,
            "min_intensity": 1, "max_intensity": 3,
            "max_distance": 100, "sound": "alarm", "call": "1",
            "push_url": "https://api.day.app/REDACTED", "panel_url": "https://x", "eqlist_fallback": True,
        })
        rows = db.strategies_legacy()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["PUSH_URL"], "https://api.day.app/REDACTED")
        self.assertEqual(rows[0]["MY_LAT"], 1)
        self.assertTrue(rows[0]["EQLIST_FALLBACK"])

    def test_banned_user_strategies_excluded_from_legacy(self):
        db.create_invite_code("INV-B2", created_by=None, expires_at="2099-01-01T00:00:00")
        a = auth.register_user("ban@ex.com", "password1", "INV-B2")
        db.create_strategy(a, {
            "name": "B", "lat": 1, "lng": 2,
            "min_intensity": 1, "max_intensity": 3,
            "max_distance": 100, "sound": "electronic", "call": "0",
            "push_url": "https://api.day.app/REDACTED", "panel_url": "", "eqlist_fallback": False,
        })
        self.assertEqual(len(db.strategies_legacy()), 1)
        db.set_user_status(a, "banned")
        self.assertEqual(len(db.strategies_legacy()), 0)

    def test_settings_roundtrip(self):
        db.set_setting("engine_overrides", {"PGA_FLOOR_CM_S2": 0.4})
        self.assertEqual(db.get_setting("engine_overrides")["PGA_FLOOR_CM_S2"], 0.4)

    def test_create_user_with_invite_atomic(self):
        db.create_invite_code("INV-AT", created_by=None, expires_at="2099-01-01T00:00:00")
        h, s = auth.hash_password("password1")
        uid = db.create_user_with_invite("at@ex.com", h, s, "INV-AT")
        self.assertGreater(uid, 0)
        # 同码不可再用，且不会产生第二个用户
        with self.assertRaises(ValueError):
            db.create_user_with_invite("at2@ex.com", h, s, "INV-AT")
        self.assertIsNone(db.get_user_by_email("at2@ex.com"))
        # 同邮箱不可重复
        db.create_invite_code("INV-AT2", created_by=None, expires_at="2099-01-01T00:00:00")
        with self.assertRaises(ValueError):
            db.create_user_with_invite("at@ex.com", h, s, "INV-AT2")

    def test_migrate_strategies_batch_sets_marker(self):
        db.create_invite_code("INV-MB", created_by=None, expires_at="2099-01-01T00:00:00")
        uid = auth.register_user("mb@ex.com", "password1", "INV-MB")
        n = db.migrate_strategies_batch(uid, [{
            "name": "B", "lat": 1, "lng": 2, "min_intensity": 1, "max_intensity": 3,
            "max_distance": 10, "sound": "electronic", "call": "0",
            "push_url": "https://api.day.app/REDACTED", "panel_url": "", "eqlist_fallback": False,
        }])
        self.assertEqual(n, 1)
        self.assertIsNotNone(db.get_setting("legacy_config_migrated"))


if __name__ == "__main__":
    unittest.main()
