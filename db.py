"""SQLite 数据层：用户 / 会话 / 邀请码 / 策略 / 全局设置。"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("EEW_DB_PATH", os.path.join(BASE_DIR, "data", "app.db"))

_local = threading.local()
_write_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  email TEXT NOT NULL UNIQUE COLLATE NOCASE,
  password_hash TEXT NOT NULL,
  password_salt TEXT NOT NULL,
  display_name TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL DEFAULT 'user',
  status TEXT NOT NULL DEFAULT 'active',
  created_at TEXT NOT NULL,
  last_login_at TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
  token TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS invite_codes (
  code TEXT PRIMARY KEY,
  created_by INTEGER REFERENCES users(id),
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  used_by INTEGER REFERENCES users(id),
  used_at TEXT,
  note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS strategies (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name TEXT NOT NULL DEFAULT '',
  lat REAL NOT NULL,
  lng REAL NOT NULL,
  min_intensity REAL NOT NULL,
  max_intensity REAL NOT NULL,
  max_distance REAL NOT NULL,
  sound TEXT NOT NULL DEFAULT 'electronic',
  call TEXT NOT NULL DEFAULT '0',
  push_url TEXT NOT NULL DEFAULT '',
  panel_url TEXT NOT NULL DEFAULT '',
  eqlist_fallback INTEGER NOT NULL DEFAULT 0,
  enabled INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS app_settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_strategies_user ON strategies(user_id);
CREATE INDEX IF NOT EXISTS idx_invite_used ON invite_codes(used_by);
"""


def _now() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")


def _connect() -> sqlite3.Connection:
    conn = getattr(_local, "conn", None)
    if conn is None:
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        _local.conn = conn
    return conn


def init_db() -> None:
    with _write_lock:
        conn = _connect()
        conn.executescript(SCHEMA)
        # 旧库补列：CREATE TABLE IF NOT EXISTS 不会追加新字段
        cols = {r[1] for r in conn.execute("PRAGMA table_info(strategies)").fetchall()}
        if "enabled" not in cols:
            conn.execute("ALTER TABLE strategies ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
        conn.commit()


def close_db() -> None:
    conn = getattr(_local, "conn", None)
    if conn is not None:
        try:
            conn.close()
        finally:
            _local.conn = None


def rebind(path: str) -> None:
    """切换数据库路径并断开已有连接（测试隔离用）。"""
    global DB_PATH
    close_db()
    DB_PATH = path
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    init_db()


_INTERNAL_TOKEN_CACHE: str | None = None


def internal_token() -> str:
    """本机内部接口共享密钥（data/internal_token 或 EEW_INTERNAL_TOKEN）。
    用于防止同机反代把 client 伪装成 127.0.0.1 后读取推送密钥。
    读写失败时抛错，绝不降级为固定回退值。"""
    global _INTERNAL_TOKEN_CACHE
    env = os.environ.get("EEW_INTERNAL_TOKEN", "").strip()
    if env:
        return env
    if _INTERNAL_TOKEN_CACHE:
        return _INTERNAL_TOKEN_CACHE
    token_path = os.path.join(os.path.dirname(DB_PATH), "internal_token")
    if os.path.exists(token_path):
        with open(token_path, "r", encoding="utf-8") as f:
            _INTERNAL_TOKEN_CACHE = f.read().strip()
        if not _INTERNAL_TOKEN_CACHE:
            raise RuntimeError("internal_token 文件为空")
        return _INTERNAL_TOKEN_CACHE
    import secrets as _secrets
    _INTERNAL_TOKEN_CACHE = _secrets.token_urlsafe(32)
    os.makedirs(os.path.dirname(token_path), exist_ok=True)
    with open(token_path, "w", encoding="utf-8") as f:
        f.write(_INTERNAL_TOKEN_CACHE)
    try:
        os.chmod(token_path, 0o600)
    except Exception:
        pass
    return _INTERNAL_TOKEN_CACHE


# ---------- users ----------
def create_user(email: str, password_hash: str, password_salt: str,
                role: str = "user", display_name: str = "") -> int:
    with _write_lock:
        conn = _connect()
        cur = conn.execute(
            "INSERT INTO users (email, password_hash, password_salt, display_name, role, status, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (email.strip(), password_hash, password_salt, display_name or "", role, "active", _now()),
        )
        conn.commit()
        return int(cur.lastrowid)


def create_user_with_invite(email: str, password_hash: str, password_salt: str,
                            invite_code: str, display_name: str = "") -> int:
    """原子注册：校验并占用邀请码 + 创建用户，避免并发下孤儿账号。"""
    code = (invite_code or "").strip()
    now = _now()
    with _write_lock:
        conn = _connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            inv = conn.execute(
                "SELECT * FROM invite_codes WHERE code=? AND used_by IS NULL AND expires_at > ?",
                (code, now),
            ).fetchone()
            if inv is None:
                conn.execute("ROLLBACK")
                raise ValueError("邀请码无效或已使用/过期")
            if conn.execute("SELECT 1 FROM users WHERE email=? COLLATE NOCASE", (email.strip(),)).fetchone():
                conn.execute("ROLLBACK")
                raise ValueError("该邮箱已注册")
            cur = conn.execute(
                "INSERT INTO users (email, password_hash, password_salt, display_name, role, status, created_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (email.strip(), password_hash, password_salt, display_name or "", "user", "active", now),
            )
            user_id = int(cur.lastrowid)
            cur = conn.execute(
                "UPDATE invite_codes SET used_by=?, used_at=? WHERE code=? AND used_by IS NULL",
                (user_id, now, code),
            )
            if cur.rowcount != 1:
                conn.execute("ROLLBACK")
                raise ValueError("邀请码已被使用")
            conn.execute("COMMIT")
            return user_id
        except ValueError:
            raise
        except Exception as e:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise


def get_user(user_id: int):
    return _connect().execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()


def get_user_by_email(email: str):
    return _connect().execute(
        "SELECT * FROM users WHERE email=? COLLATE NOCASE", (email.strip(),)
    ).fetchone()


def list_users() -> list:
    return _connect().execute(
        """SELECT u.id, u.email, u.display_name, u.role, u.status, u.created_at, u.last_login_at,
                  (SELECT COUNT(*) FROM strategies s WHERE s.user_id = u.id) AS strategy_count
           FROM users u ORDER BY u.id"""
    ).fetchall()


def set_user_status(user_id: int, status: str) -> None:
    with _write_lock:
        conn = _connect()
        conn.execute("UPDATE users SET status=? WHERE id=?", (status, user_id))
        if status == "banned":
            conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        conn.commit()


def set_user_password(user_id: int, password_hash: str, password_salt: str) -> None:
    with _write_lock:
        conn = _connect()
        conn.execute(
            "UPDATE users SET password_hash=?, password_salt=? WHERE id=?",
            (password_hash, password_salt, user_id),
        )
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        conn.commit()


def touch_last_login(user_id: int) -> None:
    with _write_lock:
        conn = _connect()
        conn.execute("UPDATE users SET last_login_at=? WHERE id=?", (_now(), user_id))
        conn.commit()


def count_admins() -> int:
    row = _connect().execute(
        "SELECT COUNT(*) AS n FROM users WHERE role='admin' AND status='active'"
    ).fetchone()
    return int(row["n"])


# ---------- sessions ----------
def create_session(user_id: int, token: str, expires_days: int = 30) -> None:
    expires = datetime.now(timezone.utc) + timedelta(days=expires_days)
    with _write_lock:
        conn = _connect()
        conn.execute(
            "INSERT OR REPLACE INTO sessions (token, user_id, created_at, expires_at) VALUES (?,?,?,?)",
            (token, user_id, _now(), expires.replace(tzinfo=None).isoformat(timespec="seconds")),
        )
        conn.commit()


def get_session_user(token: str):
    if not token:
        return None
    row = _connect().execute(
        """SELECT u.* FROM sessions s
           JOIN users u ON u.id = s.user_id
           WHERE s.token=? AND s.expires_at > ? AND u.status='active'""",
        (token, _now()),
    ).fetchone()
    return row


def delete_session(token: str) -> None:
    with _write_lock:
        conn = _connect()
        conn.execute("DELETE FROM sessions WHERE token=?", (token,))
        conn.commit()


def delete_user_sessions(user_id: int) -> None:
    with _write_lock:
        conn = _connect()
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        conn.commit()


def purge_expired_sessions() -> None:
    with _write_lock:
        conn = _connect()
        conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (_now(),))
        conn.commit()


# ---------- invite codes ----------
def create_invite_code(code: str, created_by: int, expires_at: str, note: str = "") -> None:
    with _write_lock:
        conn = _connect()
        conn.execute(
            "INSERT INTO invite_codes (code, created_by, created_at, expires_at, note) VALUES (?,?,?,?,?)",
            (code.strip(), created_by, _now(), expires_at, note or ""),
        )
        conn.commit()


def get_invite_code(code: str):
    return _connect().execute(
        "SELECT * FROM invite_codes WHERE code=?", (code.strip(),)
    ).fetchone()


def list_invite_codes() -> list:
    return _connect().execute(
        """SELECT i.*, u.email AS used_by_email, c.email AS created_by_email
           FROM invite_codes i
           LEFT JOIN users u ON u.id = i.used_by
           LEFT JOIN users c ON c.id = i.created_by
           ORDER BY i.created_at DESC"""
    ).fetchall()


def consume_invite_code(code: str, user_id: int) -> bool:
    """一次性邀请码：仅未使用且未过期时占用。"""
    with _write_lock:
        conn = _connect()
        cur = conn.execute(
            """UPDATE invite_codes SET used_by=?, used_at=?
               WHERE code=? AND used_by IS NULL AND expires_at > ?""",
            (user_id, _now(), code.strip(), _now()),
        )
        conn.commit()
        return cur.rowcount == 1


def revoke_invite_code(code: str) -> bool:
    with _write_lock:
        conn = _connect()
        cur = conn.execute(
            "DELETE FROM invite_codes WHERE code=? AND used_by IS NULL", (code.strip(),)
        )
        conn.commit()
        return cur.rowcount == 1


# ---------- strategies ----------
_STRATEGY_FIELDS = (
    "name", "lat", "lng", "min_intensity", "max_intensity", "max_distance",
    "sound", "call", "push_url", "panel_url", "eqlist_fallback", "enabled",
)


def _row_to_strategy(row) -> dict:
    return {
        "id": row["id"],
        "user_id": row["user_id"],
        "name": row["name"],
        "lat": row["lat"],
        "lng": row["lng"],
        "min_intensity": row["min_intensity"],
        "max_intensity": row["max_intensity"],
        "max_distance": row["max_distance"],
        "sound": row["sound"],
        "call": row["call"],
        "push_url": row["push_url"],
        "panel_url": row["panel_url"],
        "eqlist_fallback": bool(row["eqlist_fallback"]),
        "enabled": bool(row["enabled"]) if row["enabled"] is not None else True,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def create_strategy(user_id: int, data: dict) -> int:
    now = _now()
    with _write_lock:
        conn = _connect()
        cur = conn.execute(
            """INSERT INTO strategies
               (user_id, name, lat, lng, min_intensity, max_intensity, max_distance,
                sound, call, push_url, panel_url, eqlist_fallback, enabled, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                user_id,
                data.get("name") or "",
                float(data["lat"]),
                float(data["lng"]),
                float(data["min_intensity"]),
                float(data["max_intensity"]),
                float(data["max_distance"]),
                data.get("sound") or "electronic",
                str(data.get("call") or "0"),
                data.get("push_url") or "",
                data.get("panel_url") or "",
                1 if data.get("eqlist_fallback") else 0,
                1 if data.get("enabled", True) else 0,
                now,
                now,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)


def update_strategy(strategy_id: int, user_id: int | None, data: dict) -> bool:
    """user_id 为 None 表示管理员不限归属；否则必须匹配。"""
    sets = []
    args = []
    for key in _STRATEGY_FIELDS:
        if key not in data:
            continue
        sets.append(f"{key}=?")
        val = data[key]
        if key in ("eqlist_fallback", "enabled"):
            val = 1 if val else 0
        elif key in ("lat", "lng", "min_intensity", "max_intensity", "max_distance"):
            val = float(val)
        args.append(val)
    if not sets:
        return False
    sets.append("updated_at=?")
    args.append(_now())
    args.append(strategy_id)
    sql = f"UPDATE strategies SET {', '.join(sets)} WHERE id=?"
    if user_id is not None:
        sql += " AND user_id=?"
        args.append(user_id)
    with _write_lock:
        conn = _connect()
        cur = conn.execute(sql, args)
        conn.commit()
        return cur.rowcount > 0


def delete_strategy(strategy_id: int, user_id: int | None = None) -> bool:
    sql = "DELETE FROM strategies WHERE id=?"
    args = [strategy_id]
    if user_id is not None:
        sql += " AND user_id=?"
        args.append(user_id)
    with _write_lock:
        conn = _connect()
        cur = conn.execute(sql, args)
        conn.commit()
        return cur.rowcount > 0


def get_strategy(strategy_id: int):
    row = _connect().execute("SELECT * FROM strategies WHERE id=?", (strategy_id,)).fetchone()
    return _row_to_strategy(row) if row else None


def list_strategies(user_id: int | None = None) -> list:
    conn = _connect()
    if user_id is None:
        rows = conn.execute(
            """SELECT s.* FROM strategies s
               JOIN users u ON u.id = s.user_id
               WHERE u.status='active' ORDER BY s.id"""
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM strategies WHERE user_id=? ORDER BY id", (user_id,)
        ).fetchall()
    return [_row_to_strategy(r) for r in rows]


def strategies_legacy(user_id: int | None = None, only_enabled: bool = True) -> list:
    """预警链路兼容的旧字段命名策略列表。

    only_enabled=True（默认）只返回启用中的策略——触发判定用；
    UI/地图需要展示已停用策略时传 False。
    """
    out = []
    for s in list_strategies(user_id):
        if only_enabled and not s.get("enabled", True):
            continue
        out.append({
            "id": s["id"],
            "user_id": s["user_id"],
            "name": s["name"] or f"策略{s['id']}",
            "MY_LAT": s["lat"],
            "MY_LNG": s["lng"],
            "MIN_INTENSITY": s["min_intensity"],
            "MAX_INTENSITY": s["max_intensity"],
            "MAX_DISTANCE_KM": s["max_distance"],
            "SOUND_TYPE": s["sound"],
            "CALL_DURATION": s["call"],
            "PUSH_URL": s["push_url"] or "",
            "PANEL_URL": s["panel_url"] or "",
            "EQLIST_FALLBACK": s["eqlist_fallback"],
            "ENABLED": s.get("enabled", True),
        })
    return out


# ---------- app_settings ----------
def get_setting(key: str, default=None):
    row = _connect().execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
    if not row:
        return default
    try:
        return json.loads(row["value"])
    except Exception:
        return row["value"]


def set_setting(key: str, value) -> None:
    with _write_lock:
        conn = _connect()
        conn.execute(
            "INSERT INTO app_settings (key, value) VALUES (?,?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        conn.commit()


def get_all_settings() -> dict:
    rows = _connect().execute("SELECT key, value FROM app_settings").fetchall()
    out = {}
    for r in rows:
        try:
            out[r["key"]] = json.loads(r["value"])
        except Exception:
            out[r["key"]] = r["value"]
    return out


def migrate_strategies_batch(user_id: int, items: list) -> int:
    """一次性迁入旧配置策略；全成或全败，避免部分写入后误判已迁移。"""
    if not items:
        return 0
    now = _now()
    with _write_lock:
        conn = _connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            n = 0
            for data in items:
                conn.execute(
                    """INSERT INTO strategies
                       (user_id, name, lat, lng, min_intensity, max_intensity, max_distance,
                        sound, call, push_url, panel_url, eqlist_fallback, enabled, created_at, updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        user_id,
                        data.get("name") or "",
                        float(data.get("lat") or 0),
                        float(data.get("lng") or 0),
                        float(data.get("min_intensity") or 1),
                        float(data.get("max_intensity") or 12),
                        float(data.get("max_distance") or 1000),
                        data.get("sound") or "electronic",
                        str(data.get("call") or "0"),
                        data.get("push_url") or "",
                        data.get("panel_url") or "",
                        1 if data.get("eqlist_fallback") else 0,
                        1 if data.get("enabled", True) else 0,
                        now,
                        now,
                    ),
                )
                n += 1
            conn.execute(
                "INSERT INTO app_settings (key, value) VALUES ('legacy_config_migrated', ?)"
                " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (json.dumps({"at": now, "count": n}),),
            )
            conn.execute("COMMIT")
            return n
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
