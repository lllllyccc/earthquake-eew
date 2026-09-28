"""密码哈希、会话 Cookie、邀请码注册与 FastAPI 依赖。"""
from __future__ import annotations

import hmac
import os
import re
import secrets
import time
from collections import defaultdict, deque
from typing import Optional

from fastapi import Depends, HTTPException, Request, Response

import db

SESSION_COOKIE = "eew_session"
SESSION_DAYS = 30
PBKDF2_ITERATIONS = 200_000
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# 简易失败限速：key -> 失败时间戳队列
_fail_lock_times: dict[str, deque] = defaultdict(deque)
_FAIL_WINDOW_S = 60.0
_FAIL_IP_MAX = 20          # 单 IP 硬限速（防爆破）
_FAIL_EMAIL_MAX = 20       # 单邮箱仅用于渐进延迟，不做硬锁（防第三方锁死管理员）
_FAIL_MAP_MAX = 2000
_DUMMY_SALT = b"\x11" * 16
_DUMMY_HASH = None


def _dummy_password_work() -> None:
    """邮箱不存在时也做等价 PBKDF2，消除登录时间侧信道。"""
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH, _ = hash_password("eew-timing-equalizer", _DUMMY_SALT)
    verify_password("eew-timing-equalizer", _DUMMY_HASH, _DUMMY_SALT.hex())


def hash_password(password: str, salt: bytes | None = None) -> tuple[str, str]:
    if salt is None:
        salt = os.urandom(16)
    digest = __import__("hashlib").pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS
    )
    return digest.hex(), salt.hex()


def verify_password(password: str, password_hash: str, password_salt: str) -> bool:
    try:
        salt = bytes.fromhex(password_salt)
    except Exception:
        return False
    digest, _ = hash_password(password, salt)
    return hmac.compare_digest(digest, password_hash)


def valid_email(email: str) -> bool:
    return bool(_EMAIL_RE.match((email or "").strip()))


def valid_password(password: str) -> bool:
    return password is not None and len(password) >= 8


def _rate_keys(request: Request, kind: str, email: str = "") -> list[str]:
    ip = request.client.host if request.client else "?"
    keys = [f"{kind}:ip:{ip}"]
    em = (email or "").strip().lower()
    if em:
        keys.append(f"{kind}:email:{em}")
    return keys


def _trim_fail_map() -> None:
    if len(_fail_lock_times) <= _FAIL_MAP_MAX:
        return
    for key in sorted(_fail_lock_times, key=lambda k: _fail_lock_times[k][-1] if _fail_lock_times[k] else 0)[:_FAIL_MAP_MAX // 2]:
        _fail_lock_times.pop(key, None)


def _prune(q: deque, now: float) -> None:
    while q and now - q[0] > _FAIL_WINDOW_S:
        q.popleft()


def check_rate_limit(request: Request, kind: str, email: str = "") -> None:
    """IP 维度硬限速；邮箱维度只做渐进延迟，绝不把合法用户锁在门外。"""
    now = time.time()
    ip = request.client.host if request.client else "?"
    ip_key = f"{kind}:ip:{ip}"
    q = _fail_lock_times[ip_key]
    _prune(q, now)
    if len(q) >= _FAIL_IP_MAX:
        raise HTTPException(status_code=429, detail="尝试过于频繁，请稍后再试")
    em = (email or "").strip().lower()
    if em:
        eq = _fail_lock_times[f"{kind}:email:{em}"]
        _prune(eq, now)
        # 渐进延迟：第 5 次失败后最多睡 5 秒，不做 429 硬锁
        if len(eq) >= 5:
            time.sleep(min(5.0, 0.2 * (2 ** min(len(eq) - 5, 4))))


def record_failure(request: Request, kind: str, email: str = "") -> None:
    now = time.time()
    for key in _rate_keys(request, kind, email):
        _fail_lock_times[key].append(now)
    _trim_fail_map()


def clear_failures(request: Request, kind: str, email: str = "") -> None:
    for key in _rate_keys(request, kind, email):
        _fail_lock_times.pop(key, None)


def create_session(response: Response, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    db.create_session(user_id, token, expires_days=SESSION_DAYS)
    secure = os.environ.get("EEW_SECURE_COOKIE", "0") == "1"
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_DAYS * 24 * 3600,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )
    return token


def clear_session(response: Response, request: Request) -> None:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        db.delete_session(token)
    response.delete_cookie(SESSION_COOKIE, path="/")


def current_user(request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    return db.get_session_user(token) if token else None


def require_user(request: Request):
    user = current_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="请先登录")
    return user


def require_admin(request: Request):
    user = require_user(request)
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user


def public_user_payload(user) -> Optional[dict]:
    if user is None:
        return None
    return {
        "id": user["id"],
        "email": user["email"],
        "display_name": user["display_name"],
        "role": user["role"],
        "status": user["status"],
    }


def register_user(email: str, password: str, invite_code: str, display_name: str = "") -> int:
    """校验邀请码并创建用户；失败抛 ValueError。邀请码占用与用户创建同一事务。
    先验邀请码，避免无邀请码时通过错误文案枚举已注册邮箱。"""
    email = (email or "").strip()
    if not valid_email(email):
        raise ValueError("邮箱格式不正确")
    if not valid_password(password):
        raise ValueError("密码至少 8 位")
    invite = db.get_invite_code(invite_code or "")
    if invite is None:
        raise ValueError("邀请码无效")
    if invite["used_by"] is not None:
        raise ValueError("邀请码无效")
    if invite["expires_at"] <= db._now():
        raise ValueError("邀请码无效")
    if db.get_user_by_email(email):
        raise ValueError("注册信息无效")

    pw_hash, pw_salt = hash_password(password)
    try:
        return db.create_user_with_invite(email, pw_hash, pw_salt, invite_code, display_name or "")
    except ValueError as e:
        # 对外统一模糊文案，细节进服务端日志由调用方处理
        raise ValueError("注册信息无效") from e
    except Exception as e:
        raise ValueError("注册失败") from e


def login_user(email: str, password: str) -> int:
    user = db.get_user_by_email(email or "")
    if user is None:
        _dummy_password_work()  # 时间侧信道对齐
        raise ValueError("邮箱或密码错误")
    if not verify_password(password or "", user["password_hash"], user["password_salt"]):
        raise ValueError("邮箱或密码错误")
    if user["status"] != "active":
        raise ValueError("邮箱或密码错误")
    db.touch_last_login(user["id"])
    return int(user["id"])


def ensure_bootstrap_admin() -> str:
    """若无管理员则创建；返回说明文本。"""
    if db.count_admins() > 0:
        return ""
    email = (os.environ.get("EEW_ADMIN_EMAIL") or "").strip()
    password = os.environ.get("EEW_ADMIN_PASSWORD") or ""
    if email and password and valid_email(email) and valid_password(password):
        pw_hash, pw_salt = hash_password(password)
        db.create_user(email, pw_hash, pw_salt, role="admin", display_name="admin")
        return f"已创建管理员账号 {email}"
    temp_pw = secrets.token_urlsafe(12)
    pw_hash, pw_salt = hash_password(temp_pw)
    email = email or "admin@localhost"
    db.create_user(email, pw_hash, pw_salt, role="admin", display_name="admin")
    return f"已创建临时管理员 {email}，密码 {temp_pw}（请立即登录修改）"


# FastAPI 便捷依赖
def DepUser(request: Request):
    return require_user(request)


def DepAdmin(request: Request):
    return require_admin(request)


def DepOptionalUser(request: Request):
    return current_user(request)
