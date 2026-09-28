# -*- coding: utf-8 -*-
"""旧 config.json 迁移测试。"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TMP = tempfile.mkdtemp()
os.environ["EEW_DB_PATH"] = os.path.join(TMP, "test_migrate.db")
os.environ["EEW_ADMIN_EMAIL"] = "mig@admin.local"
os.environ["EEW_ADMIN_PASSWORD"] = "migrate-pw-1"

import auth  # noqa: E402
import db  # noqa: E402


class MigrateTest(unittest.TestCase):
    def test_migrate_legacy_config(self):
        os.environ["EEW_ADMIN_EMAIL"] = "mig@admin.local"
        os.environ["EEW_ADMIN_PASSWORD"] = "migrate-pw-1"
        db.rebind(os.path.join(tempfile.mkdtemp(), "test_migrate.db"))
        auth.ensure_bootstrap_admin()
        import monitor

        cfg_path = monitor.CONFIG_PATH
        # 指向临时目录，避免动真实家目录
        monitor.CONFIG_PATH = os.path.join(TMP, "config.json")
        legacy = [{
            "id": 1, "name": "旧策略", "MY_LAT": 26.5, "MY_LNG": 101.7,
            "MIN_INTENSITY": 1.0, "MAX_INTENSITY": 3.0, "MAX_DISTANCE_KM": 500,
            "SOUND_TYPE": "alarm", "CALL_DURATION": "1",
            "PUSH_URL": "https://api.day.app/REDACTED", "PANEL_URL": "",
        }]
        with open(monitor.CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(legacy, f, ensure_ascii=False)
        monitor.migrate_legacy_config()
        rows = db.list_strategies()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["push_url"], "https://api.day.app/REDACTED")
        self.assertEqual(rows[0]["name"], "旧策略")
        self.assertFalse(os.path.exists(monitor.CONFIG_PATH))
        self.assertTrue(os.path.exists(monitor.CONFIG_PATH + ".migrated"))
        self.assertIsNotNone(db.get_setting("legacy_config_migrated"))
        # 二次迁移不重复
        monitor.migrate_legacy_config()
        self.assertEqual(len(db.list_strategies()), 1)

    def test_migrate_keeps_config_on_failure(self):
        """迁移失败时不得备份/丢弃 config.json。"""
        db.rebind(os.path.join(tempfile.mkdtemp(), "test_migrate_fail.db"))
        auth.ensure_bootstrap_admin()
        import monitor

        tmp_cfg = os.path.join(TMP, "config_fail.json")
        monitor.CONFIG_PATH = tmp_cfg
        legacy = [{"id": 1, "name": "X", "MY_LAT": 1, "MY_LNG": 2,
                   "MIN_INTENSITY": 1, "MAX_INTENSITY": 2, "MAX_DISTANCE_KM": 10,
                   "SOUND_TYPE": "electronic", "CALL_DURATION": "0", "PUSH_URL": "u"}]
        with open(tmp_cfg, "w", encoding="utf-8") as f:
            json.dump(legacy, f)
        # 没有 admin 时迁移应失败并保留文件
        for u in db.list_users():
            if u["role"] == "admin":
                db.set_user_status(u["id"], "banned")
        # ban 会清会话但不删用户；直接改 role 规避兜底查找
        import sqlite3
        conn = sqlite3.connect(db.DB_PATH)
        conn.execute("UPDATE users SET role='user'")
        conn.commit()
        conn.close()
        monitor.migrate_legacy_config()
        self.assertTrue(os.path.exists(tmp_cfg), "迁移失败必须保留 config.json")
        self.assertEqual(len(db.list_strategies()), 0)


if __name__ == "__main__":
    unittest.main()
