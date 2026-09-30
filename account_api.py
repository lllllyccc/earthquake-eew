"""账号、策略、管理员 API 路由。"""
from __future__ import annotations

import os
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

import auth
import db
import urlguard

router = APIRouter()


class RegisterBody(BaseModel):
    email: str
    password: str
    invite_code: str
    display_name: str = ""


class LoginBody(BaseModel):
    email: str
    password: str


class StrategyBody(BaseModel):
    name: str = Field(default="", max_length=64)
    lat: float
    lng: float
    min_intensity: float
    max_intensity: float
    max_distance: float = 1000.0
    sound: str = "electronic"
    call: str = "0"
    push_url: str = Field(default="", max_length=512)
    panel_url: str = Field(default="", max_length=512)
    eqlist_fallback: bool = False
    enabled: bool = True


class StrategyToggleBody(BaseModel):
    enabled: bool


class InviteCreateBody(BaseModel):
    expires_days: int = Field(default=7, ge=1, le=365)
    note: str = ""


class ResetPasswordBody(BaseModel):
    new_password: str = ""


class SettingsBody(BaseModel):
    settings: dict


def _invalidate_config_cache() -> None:
    """写策略后立即让预警链路重新读库，避免最长 2s 的旧配置窗口。"""
    try:
        from monitor import _invalidate_config_cache as inv  # type: ignore
        inv()
    except Exception:
        pass


def _sanitize_strategy(s: dict, include_secret: bool = False) -> dict:
    out = {
        "id": s["id"],
        "user_id": s["user_id"],
        "name": s["name"],
        "lat": s["lat"],
        "lng": s["lng"],
        "min_intensity": s["min_intensity"],
        "max_intensity": s["max_intensity"],
        "max_distance": s["max_distance"],
        "sound": s["sound"],
        "call": s["call"],
        "panel_url": s["panel_url"],
        "eqlist_fallback": s["eqlist_fallback"],
        "enabled": s.get("enabled", True),
        "created_at": s.get("created_at"),
        "updated_at": s.get("updated_at"),
        "push_url_set": bool(s.get("push_url")),
    }
    if include_secret:
        out["push_url"] = s.get("push_url") or ""
    return out


# ---------- 认证 ----------
@router.post("/api/auth/register")
def api_register(body: RegisterBody, request: Request, response: Response):
    auth.check_rate_limit(request, "register", body.email)
    try:
        user_id = auth.register_user(body.email, body.password, body.invite_code, body.display_name)
    except ValueError as e:
        auth.record_failure(request, "register", body.email)
        raise HTTPException(status_code=400, detail=str(e))
    auth.clear_failures(request, "register", body.email)
    auth.create_session(response, user_id)
    user = db.get_user(user_id)
    return {"ok": True, "user": auth.public_user_payload(user)}


@router.post("/api/auth/login")
def api_login(body: LoginBody, request: Request, response: Response):
    auth.check_rate_limit(request, "login", body.email)
    try:
        user_id = auth.login_user(body.email, body.password)
    except ValueError as e:
        auth.record_failure(request, "login", body.email)
        raise HTTPException(status_code=401, detail=str(e))
    auth.clear_failures(request, "login", body.email)
    auth.create_session(response, user_id)
    return {"ok": True, "user": auth.public_user_payload(db.get_user(user_id))}


@router.post("/api/auth/logout")
def api_logout(request: Request, response: Response):
    auth.clear_session(response, request)
    return {"ok": True}


@router.get("/api/auth/me")
def api_me(request: Request):
    user = auth.current_user(request)
    return {"user": auth.public_user_payload(user)}


# ---------- 本人策略 ----------
@router.get("/api/strategies")
def api_list_strategies(request: Request):
    user = auth.require_user(request)
    rows = db.list_strategies(user["id"])
    return {"strategies": [_sanitize_strategy(s, include_secret=True) for s in rows]}


@router.post("/api/strategies")
def api_create_strategy(body: StrategyBody, request: Request):
    user = auth.require_user(request)
    _validate_strategy(body)
    sid = db.create_strategy(user["id"], body.model_dump())
    _invalidate_config_cache()
    return {"ok": True, "id": sid, "strategy": _sanitize_strategy(db.get_strategy(sid), include_secret=True)}


@router.put("/api/strategies/{strategy_id}")
def api_update_strategy(strategy_id: int, body: StrategyBody, request: Request):
    user = auth.require_user(request)
    existing = db.get_strategy(strategy_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="策略不存在")
    if existing["user_id"] != user["id"] and user["role"] != "admin":
        raise HTTPException(status_code=403, detail="无权修改该策略")
    _validate_strategy(body)
    data = body.model_dump()
    # 留空 push_url 表示保持原值
    if not data.get("push_url"):
        data.pop("push_url", None)
    ok = db.update_strategy(strategy_id, None if user["role"] == "admin" else user["id"], data)
    if not ok:
        raise HTTPException(status_code=404, detail="策略不存在")
    _invalidate_config_cache()
    return {"ok": True, "strategy": _sanitize_strategy(db.get_strategy(strategy_id), include_secret=True)}


@router.post("/api/strategies/{strategy_id}/enabled")
def api_toggle_strategy(strategy_id: int, body: StrategyToggleBody, request: Request):
    """快速启用/停用策略，无需提交完整表单。"""
    user = auth.require_user(request)
    existing = db.get_strategy(strategy_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="策略不存在")
    if existing["user_id"] != user["id"] and user["role"] != "admin":
        raise HTTPException(status_code=403, detail="无权修改该策略")
    ok = db.update_strategy(
        strategy_id,
        None if user["role"] == "admin" else user["id"],
        {"enabled": body.enabled},
    )
    if not ok:
        raise HTTPException(status_code=404, detail="策略不存在")
    _invalidate_config_cache()
    return {"ok": True, "id": strategy_id, "enabled": body.enabled}


@router.delete("/api/strategies/{strategy_id}")
def api_delete_strategy(strategy_id: int, request: Request):
    user = auth.require_user(request)
    existing = db.get_strategy(strategy_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="策略不存在")
    if existing["user_id"] != user["id"] and user["role"] != "admin":
        raise HTTPException(status_code=403, detail="无权删除该策略")
    db.delete_strategy(strategy_id, None if user["role"] == "admin" else user["id"])
    _invalidate_config_cache()
    return {"ok": True}


@router.post("/api/strategies/{strategy_id}/test")
def api_test_strategy(strategy_id: int, request: Request):
    user = auth.require_user(request)
    auth.check_rate_limit(request, "test-push", str(user["id"]))
    s = db.get_strategy(strategy_id)
    if s is None:
        raise HTTPException(status_code=404, detail="策略不存在")
    if s["user_id"] != user["id"] and user["role"] != "admin":
        raise HTTPException(status_code=403, detail="无权测试该策略")
    if not s.get("push_url"):
        raise HTTPException(status_code=400, detail="该策略未配置推送地址")
    ok_url, why = urlguard.validate_push_url(s.get("push_url") or "", resolve=True)
    if not ok_url:
        raise HTTPException(status_code=400, detail=f"推送地址不合法: {why}")
    # 延迟导入，避免循环依赖
    from monitor import trigger_bark_alert  # type: ignore

    legacy = _to_legacy(s)
    intensity = (s["min_intensity"] + s["max_intensity"]) / 2 if s["max_intensity"] < 12 else s["min_intensity"]
    ok = trigger_bark_alert(
        location="[策略测试]", mag=6.0, intensity=intensity, countdown=12,
        loc_cfg=legacy, is_test=True,
    )
    auth.record_failure(request, "test-push", str(user["id"])) if not ok else auth.clear_failures(request, "test-push", str(user["id"]))
    return {"ok": bool(ok), "msg": "测试推送已发送" if ok else "推送失败，请检查 PUSH URL"}


def _validate_strategy(body: StrategyBody) -> None:
    if not (-90 <= body.lat <= 90 and -180 <= body.lng <= 180):
        raise HTTPException(status_code=400, detail="经纬度超出范围")
    if body.min_intensity < 0 or body.max_intensity > 12 or body.min_intensity > body.max_intensity:
        raise HTTPException(status_code=400, detail="烈度区间不合法")
    if body.max_distance <= 0:
        raise HTTPException(status_code=400, detail="距离上限必须为正")
    if len(body.name or "") > 64:
        raise HTTPException(status_code=400, detail="策略名称最长 64 字符")
    if body.sound not in ("alarm", "electronic", "normal"):
        raise HTTPException(status_code=400, detail="警报声音不合法")
    if str(body.call) not in ("0", "1"):
        raise HTTPException(status_code=400, detail="持续呼叫仅支持 0/1")
    ok, why = urlguard.validate_push_url(body.push_url or "")
    if not ok:
        raise HTTPException(status_code=400, detail=f"推送地址不合法: {why}")
    ok, why = urlguard.validate_panel_url(body.panel_url or "")
    if not ok:
        raise HTTPException(status_code=400, detail=f"详情页地址不合法: {why}")


def _to_legacy(s: dict) -> dict:
    return {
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
        "PUSH_URL": s.get("push_url") or "",
        "PANEL_URL": s.get("panel_url") or "",
        "EQLIST_FALLBACK": s.get("eqlist_fallback") or False,
        "ENABLED": s.get("enabled", True),
    }


# ---------- 管理员 ----------
@router.get("/api/admin/users")
def api_admin_users(request: Request):
    auth.require_admin(request)
    users = []
    for u in db.list_users():
        users.append({
            "id": u["id"], "email": u["email"], "display_name": u["display_name"],
            "role": u["role"], "status": u["status"],
            "created_at": u["created_at"], "last_login_at": u["last_login_at"],
            "strategy_count": u["strategy_count"],
        })
    return {"users": users}


@router.post("/api/admin/users/{user_id}/ban")
def api_admin_ban(user_id: int, request: Request):
    admin = auth.require_admin(request)
    if user_id == admin["id"]:
        raise HTTPException(status_code=400, detail="不能封禁自己")
    user = db.get_user(user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    db.set_user_status(user_id, "banned")
    return {"ok": True}


@router.post("/api/admin/users/{user_id}/unban")
def api_admin_unban(user_id: int, request: Request):
    auth.require_admin(request)
    user = db.get_user(user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    db.set_user_status(user_id, "active")
    return {"ok": True}


@router.post("/api/admin/users/{user_id}/reset_password")
def api_admin_reset_password(user_id: int, body: ResetPasswordBody, request: Request):
    auth.require_admin(request)
    user = db.get_user(user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    new_pw = (body.new_password or "").strip() or secrets.token_urlsafe(10)
    if not auth.valid_password(new_pw):
        raise HTTPException(status_code=400, detail="密码至少 8 位")
    pw_hash, pw_salt = auth.hash_password(new_pw)
    db.set_user_password(user_id, pw_hash, pw_salt)
    return {"ok": True, "temporary_password": new_pw}


@router.get("/api/admin/invite-codes")
def api_admin_list_invites(request: Request):
    auth.require_admin(request)
    items = []
    for i in db.list_invite_codes():
        items.append({
            "code": i["code"], "created_at": i["created_at"], "expires_at": i["expires_at"],
            "used_by": i["used_by"], "used_at": i["used_at"],
            "used_by_email": i["used_by_email"], "created_by_email": i["created_by_email"],
            "note": i["note"] if "note" in i.keys() else "",
            "revocable": i["used_by"] is None,
        })
    return {"invite_codes": items}


@router.post("/api/admin/invite-codes")
def api_admin_create_invite(body: InviteCreateBody, request: Request):
    admin = auth.require_admin(request)
    code = secrets.token_urlsafe(12)
    expires = (datetime.now(timezone.utc) + timedelta(days=body.expires_days)).replace(tzinfo=None).isoformat(timespec="seconds")
    db.create_invite_code(code, admin["id"], expires, note=body.note)
    return {"ok": True, "code": code, "expires_at": expires}


@router.post("/api/admin/invite-codes/{code}/revoke")
def api_admin_revoke_invite(code: str, request: Request):
    auth.require_admin(request)
    if not db.revoke_invite_code(code):
        raise HTTPException(status_code=400, detail="邀请码不存在或已被使用")
    return {"ok": True}


@router.get("/api/admin/system")
def api_admin_system(request: Request):
    auth.require_admin(request)
    from monitor import get_server_status, ws_status, backup_status, mech_status, ws_metrics  # type: ignore

    avg_latency = 0.0
    if ws_metrics.get("engine_latency_ms_count", 0) > 0:
        avg_latency = ws_metrics["engine_latency_ms_sum"] / ws_metrics["engine_latency_ms_count"]
    return {
        "server": get_server_status(),
        "ws": dict(ws_status),
        "backup": dict(backup_status),
        "mech": dict(mech_status),
        "metrics": {
            "eew_messages": ws_metrics.get("eew_messages", 0),
            "eqlist_messages": ws_metrics.get("eqlist_messages", 0),
            "push_total": ws_metrics.get("push_total", 0),
            "push_ok": ws_metrics.get("push_ok", 0),
            "push_fail": ws_metrics.get("push_fail", 0),
            "engine_latency_ms_avg": round(avg_latency, 2),
        },
        "counts": {
            "users": len(db.list_users()),
            "strategies": len(db.list_strategies()),
            "admins": db.count_admins(),
        },
    }


@router.get("/api/admin/settings")
def api_admin_get_settings(request: Request):
    auth.require_admin(request)
    from intensity_engine import engine_params  # type: ignore

    return {
        "engine": engine_params(),
        "stored": db.get_all_settings(),
    }


@router.put("/api/admin/settings")
def api_admin_put_settings(body: SettingsBody, request: Request):
    auth.require_admin(request)
    if not isinstance(body.settings, dict) or not body.settings:
        raise HTTPException(status_code=400, detail="settings 不能为空")
    # 热更新引擎参数：写 engine_config.json 并 apply
    import json
    import intensity_engine

    cfg_path = intensity_engine.ENGINE_CONFIG_PATH
    cfg = {}
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                cfg = json.load(f) or {}
        except Exception:
            cfg = {}
    # 仅接受数值/布尔/字符串，拒绝嵌套与非法值
    clean = {}
    for k, v in body.settings.items():
        if not isinstance(k, str) or not k.replace("_", "").isalnum():
            raise HTTPException(status_code=400, detail=f"非法参数名: {k}")
        if isinstance(v, (int, float, str, bool)):
            clean[k] = v
        else:
            raise HTTPException(status_code=400, detail=f"参数 {k} 类型不支持")
    cfg.update(clean)
    tmp = cfg_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
    os.replace(tmp, cfg_path)
    intensity_engine.apply_config()
    db.set_setting("engine_overrides", clean)
    return {"ok": True, "engine": intensity_engine.engine_params()}
