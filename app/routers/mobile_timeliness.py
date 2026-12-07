# -*- coding: utf-8 -*-
"""企业微信手机端「病历超时解锁查询与时效统计」H5 门户（2026-11-16）。

复用 app/routers/timeliness.py 的底层查询/可见性/状态机函数与 app/routers/users.py
的登录链路（限流/密码校验/JWT+Cookie 下发），不复制不改坏状态机逻辑。

路由注册顺序死坑（见任务书 §〇.5）：本 router 必须在 app/main.py 中先于
mobile_qc.router 注册——否则 `GET /mobile/qc/timeliness` 会被
`mobile_qc` 的 `/mobile/qc/{alert_id:int}` 捕获成 422。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import pathlib
import re
import threading
import time
from datetime import datetime, timedelta
from typing import Any

import requests

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import or_, update
from sqlalchemy.orm import Session, defer as orm_defer

from app.database import get_db
from app.models import AuditConclusion, AuditDimensionResult, PushLog, QCFeedback, QCFeedbackHistory, User
from app.services.current_result_filter import apply_current_result_filter
from app.timeliness.models import TLApproval, TLEvent, TLRule, TLScanRun
from app.permissions import require_permission
from app.schemas import LoginRequest, UserInfo
from app.routers import timeliness as timeliness
from app.routers import users as users_router
from app.services.dept_visibility import visible_dept_names
from app.services.qc_audit_catalog import evidence_labels, get_audit_spec
from app.services.timeliness_access import timeliness_department_options, timeliness_visibility

from app.auth import (
    AUTH_COOKIE_NAME,
    JWT_ALGORITHM,
    JWT_SECRET_KEY,
    auth_cookie_secure,
    create_access_token,
    get_current_user,
    hash_password,
    requires_verified_login,
    verify_setup_password,
)
import jwt as _jwt
from app.permissions import get_user_permissions as _get_user_permissions_list
from app.permissions import get_user_role as _get_user_role

logger = logging.getLogger(__name__)
router = APIRouter()

PERM_VIEW = timeliness.PERM_VIEW
PERM_ADMIN = timeliness.PERM_ADMIN
PERM_APPROVE = timeliness.PERM_APPROVE

# 全院已上线的三个锁定节点（手机端字典置顶展示，pinned=True）。
_PINNED_MONITOR_CODES = ("JH04.02.001", "JH04.02.002", "JH04.02.011")

_ROLE_LABELS = {
    "admin": "系统管理员",
    "timeliness_reader": "时效查看员",
    "medical_affairs": "医疗部",
    "auditor": "质控审核员",
    "dept_manager": "科室管理员",
    "clinician": "临床医师",
}

_ACTION_TYPE_LABELS = {
    "NOTIFY": "企微预警通知",
    "TIMELINESS_NOTIFY": "企微预警通知",
    "JHEMR_INSERT_MONITOR": "写入病历锁定项",
    "JHEMR_APPROVE": "回写解锁审批",
    "APPROVAL_EXEMPT": "扣罚豁免",
    "APPROVAL_EXEMPT_CANCEL": "取消扣罚豁免",
    "EVENT_EXEMPT": "事件人工豁免",
}

_EVENT_STATUS_LABELS = {
    "OVERDUE": "已超时未签",
    "WARNING": "临期预警",
    "APPLYING": "申请解锁中",
    "APPROVED": "已解锁待签",
    "EXEMPT": "已豁免",
    "COMPLETED_ON_TIME": "按时完成",
    "COMPLETED_LATE": "超时完成",
    "PENDING": "未到期",
    "CANCELLED": "已取消",
}

_MONITOR_TYPE_LABELS = {
    "0": "新建超时拦截",
    "1": "草稿审签拦截",
}

_APPLY_CHANNEL_LABELS = {
    "JHEMR_NATIVE": "嘉和客户端",
    "PC_WEB": "质控网页端",
    "WECOM_H5": "企微手机端",
}

# ---- 手动同步 15 秒冷却（防刷锁；sync 本身是只读拉取 177） ----
_mobile_sync_lock = threading.Lock()
_last_mobile_sync_ts = 0.0
_last_mobile_sync_stats: dict[str, Any] = {}
MOBILE_SYNC_COOLDOWN_SECONDS = 15.0


def reset_mobile_sync_throttle() -> None:
    """清空同步冷却（单测与手动恢复用）。"""
    global _last_mobile_sync_ts, _last_mobile_sync_stats
    with _mobile_sync_lock:
        _last_mobile_sync_ts = 0.0
        _last_mobile_sync_stats = {}


# ---- 手机端视图依赖与科室可见性（2026-11-17：兼容 HIS 工号直登虚拟只读身份） ----

def _is_his_virtual(user: User) -> bool:
    return bool(getattr(user, "his_virtual", False))


async def require_mobile_view(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """手机端只读视图鉴权。

    - HIS 工号直登虚拟身份：已由 HIS.SYS_EMPLOYEE 校验，直接放行（仅 view）；
    - 常规系统账号：要求 timeliness_view 或 timeliness_admin（admin 角色全通过）。
    写操作（approve/exempt）不在此列——仍走 require_permission(PERM_ADMIN/APPROVE)，
    虚拟身份 role_id=None 会被自然 403，天然只读。
    """
    if _is_his_virtual(current_user):
        return current_user
    if timeliness._user_has_permission(db, current_user, PERM_ADMIN) or \
            timeliness._user_has_permission(db, current_user, PERM_VIEW):
        return current_user
    raise HTTPException(
        status_code=403,
        detail="requires timeliness_view permission (or HIS empno direct login)",
    )


# ---------- 页面与静态桥接（外壳免登录，鉴权由 API 完成） ----------

def _render_h5_page() -> HTMLResponse:
    html_path = (
        pathlib.Path(__file__).resolve().parent.parent.parent
        / "static" / "templates" / "mobile" / "timeliness_h5.html"
    )
    if not html_path.exists():
        raise HTTPException(status_code=500, detail="H5 page not found")
    html = html_path.read_text("utf-8")
    if os.getenv("TEST_ISOLATED_MODE", "").strip().lower() in {"1", "true", "yes", "on"}:
        banner = (
            '<div style="position:fixed;z-index:99999;left:0;right:0;top:0;padding:8px;'
            'text-align:center;background:#f59e0b;color:#451a03;font:700 13px system-ui">'
            "SYNTHETIC TEST DATA / 脱敏合成测试数据</div>"
        )
        html = html.replace("<body", '<body style="padding-top:36px"', 1).replace(
            "</body>", banner + "</body>"
        )
    response = HTMLResponse(content=html)
    # 企业微信内置浏览器缓存防御：入口 HTML 一律禁止缓存
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    return response


@router.get("/mobile/qc/timeliness", response_class=HTMLResponse, summary="病历时效质控 H5（企微手机端入口）")
def mobile_timeliness_page():
    return _render_h5_page()


@router.get("/mobile/timeliness", response_class=HTMLResponse, include_in_schema=False)
def mobile_timeliness_page_alias():
    return _render_h5_page()


@router.get("/scripts/mobile/vue.global.prod.js", include_in_schema=False)
def mobile_vue_bridge():
    """Vue 静态桥接：宿主机 :3000 Nginx 只转发 /scripts/mobile/，无 /vendor/。

    经此路由把 static/vendor/vue.global.prod.js 以同一路径返回，保证
    :8000 直连、:3000 反代、公网前置机三种访问形态 100% 可达。
    """
    vue_path = (
        pathlib.Path(__file__).resolve().parent.parent.parent
        / "static" / "vendor" / "vue.global.prod.js"
    )
    if not vue_path.exists():
        raise HTTPException(status_code=404, detail="vue vendor not found")
    return FileResponse(vue_path, media_type="application/javascript")


@router.get("/api/mobile/timeliness/ping", summary="手机端连通性探测（供前端自动选 API 前缀）")
def mobile_ping():
    return {"ok": True, "service": "mobile-timeliness"}


# ---------- 认证与会话 ----------

@router.post("/api/mobile/timeliness/login", summary="手机端登录（与 /api/users/login 同链路：限流+JWT+Cookie）")
async def mobile_login(body: LoginRequest, response: Response, db: Session = Depends(get_db)):
    # 直接委托 users.login：登录限流（5 次/5 分钟）、密码校验、JWT 签发与
    # HttpOnly Cookie 下发完全一致；本路径已在 security_middleware 的
    # _CSRF_EXEMPT_PATHS 中豁免（残留旧 Cookie 时不被 CSRF 门误拦 403）。
    return await users_router.login(request=body, response=response, db=db)


@router.post("/api/mobile/timeliness/logout", status_code=204, summary="退出手机端会话")
def mobile_logout():
    response = Response(status_code=204)
    response.delete_cookie(AUTH_COOKIE_NAME, path="/", httponly=True, secure=auth_cookie_secure())
    return response


# ---- 工号免登（2026-11-17：企业微信嵌入传参 ?empno=工号） ----

# 免登签发的 JWT 有效期（短于电脑端默认，降低工号链接被转发的冒充窗口）。
EMPNO_TOKEN_HOURS = 8


def _empno_login_enabled() -> bool:
    return os.getenv("MOBILE_TIMELINESS_EMPNO_LOGIN", "false").strip().lower() in {"1", "true", "yes", "on"}


class EmpnoLoginRequest(BaseModel):
    """POST /login/empno：企业微信嵌入免登（仅用户名=工号 的系统账号）。"""

    empno: str = Field(..., min_length=1, max_length=64, description="工号（系统用户名）")


@router.post("/api/mobile/timeliness/login/empno",
             summary="工号免登（企微嵌入传参；用户名=工号 的在用账号；8h 短时 JWT；可 env 关闭）")
def mobile_login_empno(body: EmpnoLoginRequest, response: Response,
                       db: Session = Depends(get_db)):
    if not _empno_login_enabled():
        raise HTTPException(
            status_code=403,
            detail="empno auto login is disabled (MOBILE_TIMELINESS_EMPNO_LOGIN=false)",
        )
    # 2026-11-17 公网防枚举：全局滑动窗口（代理后真实 IP 不可靠，全局窗口最实用；
    # 与按工号 5 次/5 分钟叠加——换工号枚举也会撞全局墙）。
    check_ip_login_rate_limit("global")
    empno = str(body.empno or "").strip()
    if not empno:
        raise HTTPException(status_code=400, detail="empno required")
    # 防刷：与密码登录同款限流（独立键空间，不影响密码登录计数）
    users_router._check_login_rate_limit("empno:" + empno)
    user = db.query(User).filter(User.username == empno).first()
    if user is not None and (not user.is_active or user.directory_pending or requires_verified_login(db, user)):
        users_router._record_login_attempt("empno:" + empno)
        raise HTTPException(401, "Please sign in with a password or WeCom")
    if user is None:
        # 2026-11-17：应用库未绑定 → 回退 HIS.SYS_EMPLOYEE 工号直登（只读虚拟身份，
        # 不落库建账号；VALIDSTATE='1' 且 ISDELETED=0 的有效员工）。
        his_employee = _his_employee_lookup(empno)
        if his_employee is None:
            users_router._record_login_attempt("empno:" + empno)
            logger.warning(
                "mobile empno login rejected: error_type=%s", "user_not_found_or_inactive",
            )
            raise HTTPException(
                status_code=401,
                detail="empno not bound to an active system account",
            )
        return _issue_his_virtual_token(response, his_employee)
    users_router._clear_login_attempts("empno:" + empno)

    token = create_access_token(user.id, user.username, expires_delta=timedelta(hours=EMPNO_TOKEN_HOURS),
                                auth_method="empno")
    response.set_cookie(
        AUTH_COOKIE_NAME,
        token,
        max_age=EMPNO_TOKEN_HOURS * 3600,
        httponly=True,
        samesite="strict",
        secure=auth_cookie_secure(),
        path="/",
    )
    logger.info("mobile empno login ok: username=%s scope=empno(8h)", user.username)

    permissions = _get_user_permissions_list(user.id, db)
    role_name = _get_user_role(user.id, db)
    dept_name = None
    if user.dept_id:
        from app.models import Department

        dept = db.query(Department).filter(Department.id == user.dept_id).first()
        dept_name = dept.name if dept else None
    user_info = UserInfo(
        id=user.id,
        username=user.username,
        full_name=user.full_name,
        email=user.email,
        dept_id=user.dept_id,
        dept_name=dept_name,
        role=role_name,
        permissions=permissions,
        is_active=user.is_active,
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": user_info.model_dump(),
    }


# ---- 企微 OAuth 免登回调（2026-11-17：自建应用主页/菜单「点击即进本人身份」）----
# 链路：企微内置浏览器 → open.weixin.qq.com/oauth2/authorize（可信域名 ydbi.sdent.com.cn）
#   → 本回调 ?code=... → qyapi auth/getuserinfo 换 userid（依赖 84 出口可达 qyapi.weixin.qq.com）
#   → 按已验证的 userid 匹配系统账号或 HIS 人员 → 直签 Cookie → 302 到 H5。
# 凭据来源：env WECOM_CORPID/WECOM_SECRET/WECOM_AGENTID 优先；其次 config/config.json 的
# "wecom" 节（热补丁部署友好——改 config 无需重建容器）；secret 不打日志。

_WECOM_QYAPI = "https://qyapi.weixin.qq.com/cgi-bin"
_wecom_token_cache: dict = {"value": "", "expires": 0.0}
_wecom_token_lock = threading.Lock()


def _wecom_oauth_config() -> tuple[str, str, str]:
    """读取企微自建应用凭据：env 优先，回退 config/config.json 的 wecom 节。"""
    corpid = os.getenv("WECOM_CORPID", "").strip()
    secret = os.getenv("WECOM_SECRET", "").strip()
    agentid = os.getenv("WECOM_AGENTID", "").strip()
    if corpid and secret:
        return corpid, secret, agentid
    try:
        cfg_path = pathlib.Path(os.getenv("CONFIG_DIR", "config")) / "config.json"
        wecom = (json.loads(cfg_path.read_text(encoding="utf-8")) or {}).get("wecom") or {}
        return (str(wecom.get("corpid") or "").strip(),
                str(wecom.get("secret") or "").strip(),
                str(wecom.get("agentid") or "").strip())
    except Exception:  # noqa: BLE001  config 缺失/损坏时按未配置处理
        return "", "", ""


def _wecom_access_token(corpid: str, secret: str) -> str:
    now = time.time()
    with _wecom_token_lock:
        if _wecom_token_cache["value"] and _wecom_token_cache["expires"] > now + 300:
            return _wecom_token_cache["value"]
    resp = requests.get(f"{_WECOM_QYAPI}/gettoken",
                        params={"corpid": corpid, "corpsecret": secret}, timeout=8)
    data = resp.json()
    token = str(data.get("access_token") or "")
    if not token:
        raise RuntimeError(f"wecom gettoken failed: errcode={data.get('errcode')}")
    with _wecom_token_lock:
        _wecom_token_cache.update({"value": token, "expires": now + int(data.get("expires_in", 7200))})
    return token


def _wecom_relay_config() -> tuple[str, str]:
    """relay 代换通道（84 无公网出口时经 relay 换 userid）：env 优先，回退 config.json wecom 节。"""
    url = os.getenv("WECOM_RELAY_URL", "").strip()
    key = os.getenv("WECOM_RELAY_HMAC_KEY", "").strip()
    if url and key:
        return url, key
    try:
        cfg_path = pathlib.Path(os.getenv("CONFIG_DIR", "config")) / "config.json"
        wecom = (json.loads(cfg_path.read_text(encoding="utf-8")) or {}).get("wecom") or {}
        return (str(wecom.get("relay_url") or "").strip(),
                str(wecom.get("relay_hmac_key") or "").strip())
    except Exception:  # noqa: BLE001
        return "", ""


def _wecom_relay_exchange(code: str, corpid: str, secret: str, agentid: str,
                          relay_url: str, relay_key: str) -> str:
    """POST {relay}/wecom-oauth/exchange（HMAC-SHA256(relay_key, "ts.body")，±300s）。"""
    ts = str(int(time.time()))
    body = json.dumps({"code": code, "corpid": corpid, "secret": secret, "agentid": agentid}).encode("utf-8")
    sig = hmac.new(relay_key.encode("utf-8"), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    resp = requests.post(
        f"{relay_url.rstrip('/')}/wecom-oauth/exchange", data=body,
        headers={"Content-Type": "application/json", "X-Relay-Timestamp": ts, "X-Relay-Signature": sig},
        timeout=8,
    )
    if resp.ok:
        return str(resp.json().get("userid") or "")
    logger.info("mobile wecom relay exchange rejected: status=%s", resp.status_code)
    return ""


@router.get("/mobile/qc/timeliness/oauth/wecom/callback",
            summary="企微 OAuth 免登回调（自建应用主页；code→userid→302 H5）")
def mobile_wecom_oauth_callback(code: str = Query(default=""),
                                state: str = Query(default=""),
                                db: Session = Depends(get_db)):
    """自建应用主页/菜单配 OAuth 授权链接后，点击即以本人身份进入时效 H5。

    - 未配置凭据或缺 code：302 回 H5（手动登录表单），不裸报错。
    - userid 未绑定系统账号 / 企微链路异常：同样 302 回 H5（H5 会提示工号免登失败）。
    - 企微确认身份后，直接签发会话并跳转 H5。
    """
    h5 = "/mobile/qc/timeliness"
    corpid, secret, _agentid = _wecom_oauth_config()
    if not code or not corpid or not secret:
        return RedirectResponse(h5, status_code=302)
    userid = ""
    try:
        relay_url, relay_key = _wecom_relay_config()
        if relay_url and relay_key:
            # 首选 relay 代换（84 容器无公网出口；relay 有企微出口，HMAC 防滥用）
            userid = _wecom_relay_exchange(code, corpid, secret, _agentid, relay_url, relay_key)
        else:
            token = _wecom_access_token(corpid, secret)
            data = requests.get(f"{_WECOM_QYAPI}/auth/getuserinfo",
                                params={"access_token": token, "code": code}, timeout=8).json()
            userid = str(data.get("userid") or "")
            if not userid:
                logger.warning("mobile wecom oauth: no userid errcode=%s", data.get("errcode"))
    except Exception:  # noqa: BLE001  出口不通/企微异常 → 回退手动登录
        logger.exception("mobile wecom oauth exchange failed")
    if not userid:
        return RedirectResponse(h5, status_code=302)

    # 2026-11-17 安全增强（直签发）：userid 校验通过后本端点直接签发会话 Cookie，
    # 302 到不带任何凭证参数的干净 H5——旧方式 302 `?empno=` 把可转发冒充的工号
    # 留在地址栏，身份确认与凭证签发断裂。
    redirect = RedirectResponse(h5, status_code=302)
    redirect.headers["Cache-Control"] = "no-store"

    # 1) 应用库账号（保留角色权限）
    user = db.query(User).filter(User.username == userid).first()
    if user is not None and not user.directory_pending:
        if not user.is_active:
            return redirect
        token = create_access_token(user.id, user.username, expires_delta=timedelta(hours=EMPNO_TOKEN_HOURS),
                                    auth_method="wecom")
        redirect.set_cookie(
            AUTH_COOKIE_NAME, token,
            max_age=EMPNO_TOKEN_HOURS * 3600, httponly=True,
            samesite="lax",  # OAuth 跳转链自 open.weixin.qq.com 跨站落地，Strict 会被浏览器拒发（2026-11-17 实测）
            secure=auth_cookie_secure(), path="/",
        )
        logger.info("mobile wecom oauth ok: username=%s scope=app-account(8h)", user.username)
        return redirect

    # 2) 已验证的企微身份尚未开通应用账号（含同步后待分配）时，保留 HIS 本科室只读登录。
    his_employee = _his_employee_lookup(userid)
    if his_employee is not None:
        _issue_his_virtual_token_on_redirect(redirect, his_employee)
        logger.info("mobile wecom oauth ok: empno=%s scope=his_virtual(8h)", his_employee["empno"])
        return redirect

    logger.info("mobile wecom oauth: userid not bound (app account and HIS employee both miss)")
    redirect.headers["X-Login-Error"] = "empno-not-bound"
    return redirect


@router.get("/api/mobile/timeliness/me", summary="手机端当前用户与操作能力")
def mobile_me(current_user: User = Depends(require_mobile_view),
              db: Session = Depends(get_db)):
    role_name = None
    if current_user.role_id:
        from app.models import Role

        role = db.query(Role).filter(Role.id == current_user.role_id).first()
        role_name = role.name if role else None
    dept_name = None
    if current_user.dept_id:
        from app.models import Department

        dept = db.query(Department).filter(Department.id == current_user.dept_id).first()
        dept_name = dept.name if dept else None
    if _is_his_virtual(current_user):
        return {
            "user": {
                "id": 0,
                "username": current_user.username,
                "full_name": current_user.full_name,
                "role": "his_employee",
                "role_label": "临床员工（HIS 工号直登）",
                "dept_name": getattr(current_user, "his_dept_name", "") or None,
            },
            "capabilities": {
                "can_approve": False,
                "can_exempt": False,
                "can_sync": False,
                "jhemr_write_enabled": timeliness._jhemr_write_enabled(),
            },
        }
    can_approve = timeliness._user_has_permission(db, current_user, PERM_ADMIN) or \
        timeliness._user_has_permission(db, current_user, PERM_APPROVE)
    return {
        "user": {
            "id": current_user.id,
            "username": current_user.username,
            "full_name": current_user.full_name,
            "role": role_name,
            "role_label": _ROLE_LABELS.get(role_name or "", role_name or ""),
            "dept_name": dept_name,
        },
        "capabilities": {
            "can_approve": bool(can_approve),
            "can_exempt": bool(timeliness._user_has_permission(db, current_user, PERM_ADMIN)),
            "can_sync": role_name == "admin",
            "password_setup_required": bool(current_user.password_setup_required),
            "jhemr_write_enabled": timeliness._jhemr_write_enabled(),
        },
    }


class PasswordSetupRequest(BaseModel):
    initial_password: str = Field(min_length=1, max_length=72)
    new_password: str = Field(min_length=12, max_length=72)


@router.post("/api/mobile/timeliness/me", summary="通过已验证的企业微信会话设置个人密码")
def mobile_set_initial_password(body: PasswordSetupRequest, request: Request,
                                current_user: User = Depends(get_current_user),
                                db: Session = Depends(get_db)):
    if getattr(request.state, "auth_method", None) != "wecom":
        raise HTTPException(403, "请从企业微信工作台进入后设置个人密码")
    if not current_user.password_setup_required:
        raise HTTPException(409, "个人密码已设置")
    if len(body.new_password.encode("utf-8")) > 72:
        raise HTTPException(400, "个人密码不能超过 72 字节")

    key = f"wecom-password-setup:{current_user.id}"
    users_router._check_login_rate_limit(key)
    old_hash = current_user.password_hash
    if not verify_setup_password(body.initial_password, old_hash):
        users_router._record_login_attempt(key)
        raise HTTPException(400, "初始密码不正确")
    if verify_setup_password(body.new_password, old_hash):
        raise HTTPException(400, "个人密码需与初始密码不同")

    changed = db.execute(update(User).where(
        User.id == current_user.id,
        User.is_active == True,  # Oracle 布尔表达式使用 = 1。
        User.password_setup_required == True,
        User.password_hash == old_hash,
    ).values(password_hash=hash_password(body.new_password), password_setup_required=False))
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "账号状态已变化，请重新登录企业微信后再试")
    db.commit()
    users_router._clear_login_attempts(key)
    logger.info("mobile personal password initialized: user_id=%s", current_user.id)
    return {"message": "个人密码已设置，可以使用工号和个人密码登录电脑端"}


# ---------- 字典 ----------

@router.get("/api/mobile/timeliness/dicts", summary="手机端筛选项字典（科室/监控项/规则，受科室可见性约束）")
def mobile_dicts(current_user: User = Depends(require_mobile_view),
                 db: Session = Depends(get_db)):
    pinned, others = [], []
    for item in timeliness.MONITOR_ITEM_DICT:
        target = pinned if item["code"] in _PINNED_MONITOR_CODES else others
        target.append({**item, "pinned": item["code"] in _PINNED_MONITOR_CODES})
    monitor_items = pinned + others

    rules = [
        {"rule_code": r.rule_code, "rule_name": r.rule_name}
        for r in db.query(TLRule).filter(TLRule.enabled == True).order_by(TLRule.rule_code).all()  # noqa: E712
    ]
    return {**timeliness_department_options(db, current_user), "monitor_items": monitor_items, "rules": rules}


# ---------- 顶部实时总览 ----------

def _month_start(now: datetime) -> datetime:
    return datetime(now.year, now.month, 1)


@router.get("/api/mobile/timeliness/overview", summary="手机端顶部实时总览（受科室可见性约束）")
def mobile_overview(current_user: User = Depends(require_mobile_view),
                    db: Session = Depends(get_db), approval_dept: str | None = None,
                    event_dept: str | None = None):
    now = datetime.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = _month_start(now)

    visibility = timeliness_visibility(db, current_user)
    aq = visibility.apply(db.query(TLApproval), TLApproval.dept_code)
    aq = timeliness._filter_dept(aq, TLApproval.dept_code, db, current_user, approval_dept)
    pending_approvals = aq.filter(TLApproval.flag == "1").count()
    today_approvals = aq.filter(TLApproval.apply_date_time >= today_start).count()
    month_query = aq.filter(TLApproval.apply_date_time >= month_start)
    month_approvals_total = month_query.count()
    month_approved = month_query.filter(TLApproval.flag == "2").count()
    month_exempt = month_query.filter(TLApproval.penalty_exempt == True).count()  # noqa: E712
    penalty_rows = month_query.filter(TLApproval.flag == "2").all()
    month_penalty_amount = sum(
        (row.penalty_amount if row.penalty_amount is not None else 200)
        for row in penalty_rows if not bool(row.penalty_exempt)
    )

    eq = visibility.apply(db.query(TLEvent), TLEvent.dept_code)
    eq = timeliness._filter_dept(eq, TLEvent.dept_code, db, current_user, event_dept)
    # 065 WP-04 口径对齐：in_hospital 排除已出院冻结与僵尸在院行（与 events
    # scope=in_hospital 同一 NOT LIKE 判定，短文本列零大 CLOB 触碰）。
    discharged_marker = '%"patient_discharged": true%'
    zombie_marker = '%"stale_zombie_admission": true%'
    in_hosp_eq = eq.filter(
        TLEvent.source_ref_json.notlike(discharged_marker),
        TLEvent.source_ref_json.notlike(zombie_marker),
    )
    in_hosp_overdue = in_hosp_eq.filter(TLEvent.status == "OVERDUE").count()
    in_hosp_warning = in_hosp_eq.filter(TLEvent.status == "WARNING").count()
    in_hosp_applying = in_hosp_eq.filter(TLEvent.status == "APPLYING").count()
    discharged_unclosed_overdue = eq.filter(
        TLEvent.status == "OVERDUE",
        TLEvent.source_ref_json.like(discharged_marker),
    ).count()

    # 手机端底部「AI 质控」Tab 红点角标：近 7 天可见科室高危未闭环数。
    # 严守 Oracle CLOB 红线：PushLog 查询 defer 4 个大列；异常降级为 0。
    try:
        ai_qc_high_pending = _ai_qc_high_pending_count(db, current_user)
    except Exception:  # noqa: BLE001 — 统计失败不拖垮总览
        logger.exception("mobile overview ai_qc_high_pending 统计失败（降级为 0）")
        ai_qc_high_pending = 0

    last_scan = (
        db.query(TLScanRun)
        .filter(TLScanRun.status == "SUCCESS")
        .order_by(TLScanRun.id.desc())
        .first()
    )
    return {
        "pending_approvals": int(pending_approvals),
        "today_approvals": int(today_approvals),
        "month_approvals_total": int(month_approvals_total),
        "month_approved": int(month_approved),
        "month_exempt": int(month_exempt),
        "month_penalty_amount": int(month_penalty_amount),
        "in_hosp_overdue": int(in_hosp_overdue),
        "in_hosp_warning": int(in_hosp_warning),
        "in_hosp_applying": int(in_hosp_applying),
        "discharged_unclosed_overdue": int(discharged_unclosed_overdue),
        "ai_qc_high_pending": int(ai_qc_high_pending),
        "last_scan_at": last_scan.finished_at.isoformat() if last_scan and last_scan.finished_at else None,
        "jhemr_write_enabled": timeliness._jhemr_write_enabled(),
    }


# ---------- 超时解锁查询与操作（Tab 1） ----------

def _approval_mobile_fields(row: TLApproval, display: dict[str, dict[str, str]]) -> dict[str, Any]:
    """在 _approval_dict 基础上补充纯中文友好字段（前端不猜码值）。"""
    item = timeliness._approval_dict(row, display)
    monitor_code = str(row.monitor_code or "").strip()
    monitor_meta = next(
        (m for m in timeliness.MONITOR_ITEM_DICT if m["code"] == monitor_code), None,
    )
    item["monitor_label"] = (monitor_meta or {}).get("label") or item.get("rule_name") or monitor_code
    item["type_label"] = _MONITOR_TYPE_LABELS.get(str(row.type or "").strip(), "超时拦截")
    item["flag_label"] = "待审批锁定" if str(row.flag or "").strip() == "1" else (
        "已审批解锁" if str(row.flag or "").strip() == "2" else "未申请"
    )
    item["approve_user_name"] = (display.get("staff") or {}).get(row.approve_user_id or "", "")
    item["approve_channel_label"] = _APPLY_CHANNEL_LABELS.get(
        str(row.approve_channel or "").strip(), ""
    )
    if str(row.flag or "").strip() == "2" and not bool(row.penalty_exempt):
        item["effective_penalty"] = row.penalty_amount if row.penalty_amount is not None else 200
    else:
        item["effective_penalty"] = 0
    return item


def _candidate_approval_rows(query, limit_candidates: int = 400) -> list[TLApproval]:
    return (
        query.order_by(TLApproval.apply_date_time.desc(), TLApproval.id.desc())
        .limit(limit_candidates)
        .all()
    )


def _approval_matches_keyword(row: TLApproval, item: dict[str, Any], keyword: str) -> bool:
    text = keyword.strip().lower()
    if not text:
        return True
    haystack = " ".join(
        str(value or "")
        for value in (
            row.patient_id, item.get("patient_name"), row.apply_user_id,
            item.get("apply_user_name"), row.dept_code, item.get("dept_name"),
            row.apply_reason, item.get("rule_name"),
        )
    ).lower()
    return text in haystack


@router.get("/api/mobile/timeliness/approvals", summary="手机端超时解锁申请列表（受科室可见性约束，keyword 内存安全模糊搜索）")
def mobile_approvals(
    status_tab: str = Query("all", description="pending|approved|exempt|all"),
    month: str | None = Query(None, description="YYYY-MM；空或 all 不限月份"),
    dept: str | None = None,
    monitor_code: str | None = None,
    keyword: str | None = None,
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    current_user: User = Depends(require_mobile_view),
    db: Session = Depends(get_db),
):
    query = db.query(TLApproval)
    query = timeliness_visibility(db, current_user).apply(query, TLApproval.dept_code)

    tab = str(status_tab or "all").strip().lower()
    if tab == "pending":
        query = query.filter(TLApproval.flag == "1")
    elif tab == "approved":
        query = query.filter(TLApproval.flag == "2")
    elif tab == "exempt":
        query = query.filter(TLApproval.penalty_exempt == True)  # noqa: E712
    elif tab != "all":
        raise HTTPException(status_code=400, detail=f"invalid status_tab: {status_tab}")

    month_text = str(month or "").strip()
    if month_text and month_text.lower() != "all":
        try:
            start = datetime.strptime(month_text, "%Y-%m")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"invalid month: {month}") from exc
        end = datetime(start.year + (start.month // 12), (start.month % 12) + 1, 1)
        query = query.filter(TLApproval.apply_date_time >= start, TLApproval.apply_date_time < end)

    if dept is not None and str(dept).strip():
        dept_codes = timeliness._resolve_dept_filter(db, dept, current_user)
        if not dept_codes:
            return {"total": 0, "page": page, "limit": limit, "items": []}
        query = query.filter(TLApproval.dept_code.in_(dept_codes))
    if monitor_code and str(monitor_code).strip():
        query = query.filter(TLApproval.monitor_code == str(monitor_code).strip())

    kw = str(keyword or "").strip()
    display = timeliness._display_maps(db)
    if kw:
        # 防慢查：最多取最新 400 条候选，姓名/科室等中文名在内存中子串匹配后分页
        rows = _candidate_approval_rows(query, 400)
        patient_pairs = [(r.patient_id, str(r.visit_id)) for r in rows]
        display = {**display, "patient": timeliness._patient_name_map(patient_pairs)}
        items = []
        for row in rows:
            item = _approval_mobile_fields(row, display)
            if _approval_matches_keyword(row, item, kw):
                items.append(item)
        total = len(items)
        offset = (page - 1) * limit
        return {"total": total, "page": page, "limit": limit,
                "items": items[offset:offset + limit]}

    total = query.count()
    rows = (
        query.order_by(TLApproval.apply_date_time.desc(), TLApproval.id.desc())
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    display = {**display, "patient": timeliness._patient_name_map(
        [(r.patient_id, str(r.visit_id)) for r in rows])}
    return {"total": total, "page": page, "limit": limit,
            "items": [_approval_mobile_fields(r, display) for r in rows]}


@router.post("/api/mobile/timeliness/approvals/sync", summary="手机端手动同步最新申请（只读拉取；15 秒冷却防刷）")
def mobile_sync_approvals(current_user: User = Depends(require_permission(PERM_ADMIN)),
                          db: Session = Depends(get_db)):
    if timeliness_visibility(db, current_user, for_write=True).codes is not None:
        raise HTTPException(403, "Hospital-wide operational scope required")
    global _last_mobile_sync_ts, _last_mobile_sync_stats
    with _mobile_sync_lock:
        now = time.monotonic()
        if _last_mobile_sync_ts and now - _last_mobile_sync_ts < MOBILE_SYNC_COOLDOWN_SECONDS:
            return {
                "message": "刚完成同步，请稍后再试",
                "throttled": True,
                "data": dict(_last_mobile_sync_stats),
            }
    try:
        stats = timeliness.sync_approvals(db, timeliness.load_config())
    except (timeliness.TimelinessNotConfigured, timeliness.TimelinessPermissionMissing) as exc:
        raise HTTPException(status_code=503, detail=f"readonly source unavailable: {exc}") from exc
    with _mobile_sync_lock:
        _last_mobile_sync_ts = time.monotonic()
        _last_mobile_sync_stats = dict(stats)
    return {"message": "同步完成", "throttled": False, "data": dict(stats)}


@router.post("/api/mobile/timeliness/approvals/{approval_id}/exempt", summary="手机端扣罚豁免/取消豁免（需 timeliness_admin，与电脑端同审计）")
def mobile_exempt_approval(approval_id: int,
                           body: timeliness.ApprovalExemptRequest,
                           current_user: User = Depends(require_permission(PERM_ADMIN)),
                           db: Session = Depends(get_db)):
    return timeliness.exempt_approval(approval_id, body, current_user, db)


def _require_approve_or_admin(db: Session, current_user: User) -> None:
    if timeliness._user_has_permission(db, current_user, PERM_ADMIN) or \
            timeliness._user_has_permission(db, current_user, PERM_APPROVE):
        return
    raise HTTPException(
        status_code=403,
        detail="requires timeliness_approve or timeliness_admin permission",
    )


@router.post("/api/mobile/timeliness/approvals/{approval_id}/approve", summary="手机端同意解锁（approve/admin 权限；真实执行成功落企微渠道；写闸关 409）")
def mobile_approve_approval(approval_id: int,
                            body: timeliness.ApprovalApproveRequest,
                            current_user: User = Depends(require_mobile_view),
                            db: Session = Depends(get_db)):
    _require_approve_or_admin(db, current_user)
    result = timeliness.approve_approval(approval_id, body, current_user, db)
    try:
        data = result.data or {}
        if result.message == "approved and written back to JHEMR" and data.get("mode") == "EXECUTED":
            approval = db.query(TLApproval).filter(TLApproval.id == approval_id).first()
            if approval is not None and approval.approve_channel != "WECOM_H5":
                approval.approve_channel = "WECOM_H5"
                db.commit()
    except Exception:  # noqa: BLE001 — 渠道标记失败不影响审批结果返回
        db.rollback()
    return result


# ---------- 在院实时预警/超时（Tab 2；065 WP-04 scope/sort/友好时长） ----------

def _source_ref_flag(event: TLEvent, key: str) -> Any:
    """解析事件 source_ref_json 顶层标记（损坏/为空返回 None，绝不抛错）。"""
    try:
        data = json.loads(event.source_ref_json or "{}")
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    return data.get(key)


def _source_ref_datetime(event: TLEvent, key: str) -> datetime | None:
    raw = _source_ref_flag(event, key)
    if raw in (None, ""):
        return None
    try:
        return datetime.fromisoformat(str(raw))
    except ValueError:
        return None


def _format_duration_text(minutes: float) -> str:
    """友好时长：<60 分钟按分钟；1~48 小时按 1 位小数小时；≥48 小时按天+小时。"""
    if minutes < 60:
        return f"{int(minutes)} 分钟"
    hours = minutes / 60.0
    if hours < 48:
        return f"{hours:.1f} 小时"
    days = int(hours // 24)
    rem_hours = int(round(hours - days * 24))
    return f"{days} 天 {rem_hours} 小时"


def _remain_text(deadline: datetime | None, now: datetime, *, frozen_at: datetime | None = None) -> str:
    """友好超时/剩余时长（065 WP-04）。

    - 已出院冻结事件传 ``frozen_at``（出院时刻）：时长停止按今天累加，按冻结
      时刻计算并在文案后标注「（已出院）」；
    - ``< 60 分钟`` → 分钟；``1~48 小时`` → 1 位小数小时；``≥ 48 小时`` →
      「X 天 Y 小时」（绝不出现 ``25983.1 小时`` 类不可读时长）。
    """
    if deadline is None:
        return ""
    reference = frozen_at or now
    delta = deadline - reference
    seconds = delta.total_seconds()
    overdue = seconds < 0
    minutes = abs(seconds) / 60.0
    text = _format_duration_text(minutes)
    suffix = "（已出院）" if frozen_at is not None else ""
    return (f"已超时 {text}{suffix}" if overdue else f"剩余 {text}{suffix}")


def _event_mobile_fields(event: TLEvent, display: dict[str, dict[str, str]], now: datetime) -> dict[str, Any]:
    item = timeliness._event_dict(event, display)
    item["status_label"] = _EVENT_STATUS_LABELS.get(str(event.status or "").strip(), event.status)
    discharged = _source_ref_flag(event, "patient_discharged") is True
    discharge_dt = _source_ref_datetime(event, "discharge_date_time")
    frozen_at = discharge_dt if discharged else None
    item["remain_text"] = _remain_text(event.deadline, now, frozen_at=frozen_at)
    t0_year = event.t0.year if event.t0 is not None else None
    item["is_discharged"] = discharged
    minutes_over = 0.0
    if event.deadline is not None:
        reference = frozen_at or now
        minutes_over = max(0.0, (reference - event.deadline).total_seconds() / 60.0)
    item["is_stale_long"] = minutes_over >= 30 * 24 * 60  # 超 30 天灰标「历史滞留」
    item["admission_year_mismatch"] = bool(t0_year and t0_year != now.year)
    return item


def _event_matches_keyword(event: TLEvent, item: dict[str, Any], keyword: str) -> bool:
    text = keyword.strip().lower()
    if not text:
        return True
    haystack = " ".join(
        str(value or "")
        for value in (
            event.patient_id, item.get("patient_name"), event.dept_code,
            item.get("dept_name"), event.responsible_doctor_id,
            item.get("responsible_doctor_name"), item.get("rule_name"),
        )
    ).lower()
    return text in haystack


@router.get("/api/mobile/timeliness/events", summary="手机端在院预警/超时列表（默认 scope=in_hospital 只看真正在院，sort=recent 最新超时优先）")
def mobile_events(
    status: str = Query("OVERDUE", description="OVERDUE|WARNING|APPLYING|PENDING|ACTIVE_RISK"),
    dept: str | None = None,
    rule_code: str | None = None,
    keyword: str | None = None,
    scope: str = Query("in_hospital", description="in_hospital|discharged_unclosed|all"),
    sort: str = Query("recent", description="recent(最新超时优先)|oldest(旧排序；兼容 overdue 别名)"),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    current_user: User = Depends(require_mobile_view),
    db: Session = Depends(get_db),
):
    query = db.query(TLEvent)
    query = timeliness_visibility(db, current_user).apply(query, TLEvent.dept_code)

    status_text = str(status or "OVERDUE").strip().upper()
    if status_text == "ACTIVE_RISK":
        query = query.filter(TLEvent.status.in_(["OVERDUE", "WARNING", "APPLYING"]))
    elif status_text:
        if status_text not in timeliness.EVENT_STATUSES:
            raise HTTPException(status_code=400, detail=f"invalid status: {status}")
        query = query.filter(TLEvent.status == status_text)

    if rule_code and str(rule_code).strip():
        query = query.filter(TLEvent.rule_code == str(rule_code).strip())
    if dept is not None and str(dept).strip():
        dept_codes = timeliness._resolve_dept_filter(db, dept, current_user)
        if not dept_codes:
            return {"total": 0, "page": page, "limit": limit, "items": []}
        query = query.filter(TLEvent.dept_code.in_(dept_codes))

    # 065 WP-04 口径：in_hospital 排除已出院冻结与僵尸在院行（source_ref_json 短文本
    # NOT LIKE 对 SQLite/Oracle 均兼容，不触碰大列）；discharged_unclosed 仅看已出院
    # 未闭环历史项；all 兼容全量查账。
    scope_text = str(scope or "in_hospital").strip().lower()
    discharged_marker = '%"patient_discharged": true%'
    zombie_marker = '%"stale_zombie_admission": true%'
    if scope_text == "in_hospital":
        query = query.filter(
            TLEvent.source_ref_json.notlike(discharged_marker),
            TLEvent.source_ref_json.notlike(zombie_marker),
        )
    elif scope_text == "discharged_unclosed":
        query = query.filter(TLEvent.source_ref_json.like(discharged_marker))
    elif scope_text != "all":
        raise HTTPException(status_code=400, detail=f"invalid scope: {scope}")

    # 排序：recent（默认）= 最新截止在前，把当前真正紧急的在院超时顶上首屏；
    # oldest 保留旧 deadline 升序口径；overdue 为历史 H5 别名（WP-05R P2-6 前后端双保险）
    sort_text = str(sort or "recent").strip().lower()
    if sort_text in ("oldest", "overdue"):
        order = (TLEvent.deadline.asc(), TLEvent.id.desc())
    elif sort_text == "recent":
        order = (TLEvent.deadline.desc(), TLEvent.id.desc())
    else:
        raise HTTPException(status_code=400, detail=f"invalid sort: {sort}")

    now = datetime.now()
    display = timeliness._display_maps(db)
    kw = str(keyword or "").strip()
    if kw:
        rows = query.order_by(*order).limit(400).all()
        display = {**display, "patient": _mobile_patient_name_map(
            db, [(r.patient_id, str(r.visit_id)) for r in rows])}
        items = []
        for row in rows:
            item = _event_mobile_fields(row, display, now)
            if _event_matches_keyword(row, item, kw):
                items.append(item)
        total = len(items)
        offset = (page - 1) * limit
        return {"total": total, "page": page, "limit": limit,
                "items": items[offset:offset + limit]}

    total = query.count()
    rows = query.order_by(*order).offset((page - 1) * limit).limit(limit).all()
    display = {**display, "patient": _mobile_patient_name_map(
        db, [(r.patient_id, str(r.visit_id)) for r in rows])}
    return {"total": total, "page": page, "limit": limit,
            "items": [_event_mobile_fields(r, display, now) for r in rows]}


def _mobile_patient_name_map(db: Session, pairs: list[tuple[str, str]]) -> dict[tuple[str, str], str]:
    """V_QYBR 姓名映射 + jhemr.pat_master_index 兜底（065 WP-04 未登记姓名根治）。

    V_QYBR 查不到的历史僵尸行回退 pat_master_index 批量补姓名；JHEMR 只读配置
    缺失/缺权限/连接失败一律静默降级（绝不阻断列表主链路，离线单测零连库）。
    """
    base = timeliness._patient_name_map(pairs)
    missing_ids = []
    seen: set[str] = set()
    for pid, _vid in pairs or ():
        pid_text = str(pid or "").strip()
        if pid_text and pid_text not in base and pid_text not in seen:
            seen.add(pid_text)
            missing_ids.append(pid_text)
    if not missing_ids:
        return base
    try:
        # 守卫：timeliness.jhemr_readonly 配置齐全才尝试兜底（离线/未配置环境零连库）
        from app.timeliness.config import resolve_jhemr_readonly

        resolve_jhemr_readonly((timeliness.load_config() or {}).get("timeliness"))
        from app.timeliness import jhemr_reader

        names = jhemr_reader.list_patient_names(missing_ids)
    except Exception:  # noqa: BLE001 — 未配置/缺权限/连接失败一律静默降级
        return base
    for pid, vid in pairs or ():
        pid_text = str(pid or "").strip()
        if pid_text and not str(base.get((pid_text, str(vid))) or "").strip():
            name = str(names.get(pid_text) or "").strip()
            if name:
                base[(pid_text, str(vid))] = name
    return base


@router.get("/api/mobile/timeliness/events/{event_id}", summary="手机端事件详情（委托电脑端同款：状态历史+动作留痕+中文标签）")
def mobile_event_detail(event_id: int,
                        current_user: User = Depends(require_mobile_view),
                        db: Session = Depends(get_db)):
    detail = timeliness.get_event(event_id, current_user, db)
    for action in detail.get("action_logs") or []:
        action["action_label"] = _ACTION_TYPE_LABELS.get(
            str(action.get("action_type") or "").strip(), action.get("action_type") or "—")
    return detail


@router.post("/api/mobile/timeliness/events/{event_id}/exempt", summary="手机端事件人工豁免（需 timeliness_admin，与电脑端同审计）")
def mobile_exempt_event(event_id: int,
                        body: timeliness.EventExemptRequest,
                        current_user: User = Depends(require_permission(PERM_ADMIN)),
                        db: Session = Depends(get_db)):
    return timeliness.exempt_event(event_id, body, current_user, db)


# ---------- 多维统计（Tab 3） ----------

def _on_time_rate(completed: int, total: int) -> float:
    if total <= 0:
        return 100.0
    return round(completed * 100.0 / total, 1)


@router.get("/api/mobile/timeliness/stats", summary="手机端多维统计（汇总/科室排行/文书节点分布/医师扣罚榜）")
def mobile_stats(month: str | None = Query(None, description="YYYY-MM，缺省当月"),
                 dept: str | None = None,
                 current_user: User = Depends(require_mobile_view),
                 db: Session = Depends(get_db)):
    month_text = str(month or "").strip() or datetime.now().strftime("%Y-%m")
    rows = timeliness._monthly_rows(db, current_user, month_text, dept)
    display = timeliness._display_maps(db)
    for row in rows:
        row["dept_name"] = (display["dept"] or {}).get(row.get("dept_code") or "", "")
        row["responsible_doctor_name"] = (display["staff"] or {}).get(
            row.get("responsible_doctor_id") or "", "")

    totals = {
        "total": sum(r["total"] for r in rows),
        "completed_on_time": sum(r["completed_on_time"] for r in rows),
        "completed_late": sum(r["completed_late"] for r in rows),
        "overdue": sum(r["overdue"] for r in rows),
        "warning": sum(r["warning"] for r in rows),
        "pending": sum(r["pending"] for r in rows),
        "approval_count": sum(r["approval_count"] for r in rows),
        "approved_unlock_count": sum(r["approved_unlock_count"] for r in rows),
        "exempt_count": sum(r["exempt_count"] for r in rows),
        "penalty_amount_total": sum(r["penalty_amount_total"] for r in rows),
    }
    summary = {
        "month": month_text,
        **totals,
        "on_time_rate": _on_time_rate(totals["completed_on_time"], totals["total"]),
    }

    # 科室排行按 dept_code 合并（同一科室多医生行先聚合再计算按时率）
    merged: dict[str, dict[str, Any]] = {}
    for row in rows:
        code = row.get("dept_code") or ""
        bucket = merged.setdefault(code, {
            "dept_code": code,
            "dept_name": row.get("dept_name") or code or "",
            "total": 0, "completed_on_time": 0, "completed_late": 0,
            "overdue": 0, "approval_count": 0, "approved_unlock_count": 0,
            "exempt_count": 0, "penalty_amount_total": 0,
        })
        for key in ("total", "completed_on_time", "completed_late", "overdue",
                    "approval_count", "approved_unlock_count", "exempt_count",
                    "penalty_amount_total"):
            bucket[key] += row[key]
    dept_ranking = []
    for bucket in merged.values():
        bucket["on_time_rate"] = _on_time_rate(bucket["completed_on_time"], bucket["total"])
        dept_ranking.append(bucket)

    # 文书节点分布：当月可见事件按规则聚合（时间窗与 _monthly_rows 对齐）
    try:
        month_start = datetime.strptime(month_text, "%Y-%m")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"invalid month: {month_text}") from exc
    month_end = datetime(month_start.year + (month_start.month // 12), (month_start.month % 12) + 1, 1)
    rule_query = timeliness_visibility(db, current_user).apply(db.query(TLEvent), TLEvent.dept_code)
    rule_query = timeliness._filter_dept(rule_query, TLEvent.dept_code, db, current_user, dept)
    rule_events = rule_query.filter(TLEvent.t0 >= month_start, TLEvent.t0 < month_end).all()
    rule_map: dict[str, dict[str, Any]] = {}
    for event in rule_events:
        bucket = rule_map.setdefault(event.rule_code, {
            "rule_code": event.rule_code, "rule_name": "",
            "total": 0, "completed_on_time": 0, "completed_late": 0,
            "overdue": 0, "warning": 0, "pending": 0,
        })
        bucket["total"] += 1
        for key in ("completed_on_time", "completed_late", "overdue", "warning", "pending"):
            if event.status == key.upper():
                bucket[key] += 1
                break
    rule_names = {
        r.rule_code: (r.rule_name or "")
        for r in db.query(TLRule.rule_code, TLRule.rule_name).all()
    }
    rule_breakdown = []
    for bucket in rule_map.values():
        bucket["rule_name"] = rule_names.get(bucket["rule_code"], bucket["rule_code"])
        bucket["on_time_rate"] = _on_time_rate(bucket["completed_on_time"], bucket["total"])
        rule_breakdown.append(bucket)
    rule_breakdown.sort(key=lambda b: (-b["overdue"], -b["total"]))

    doctor_penalties = []
    for row in rows:
        if row["approval_count"] <= 0 and row["overdue"] <= 0 and row["completed_late"] <= 0:
            continue
        doctor_penalties.append({
            "dept_code": row.get("dept_code") or "",
            "dept_name": row.get("dept_name") or row.get("dept_code") or "",
            "doctor_id": row.get("responsible_doctor_id") or "",
            "doctor_name": row.get("responsible_doctor_name") or row.get("responsible_doctor_id") or "未登记医师",
            "total": row["total"],
            "overdue": row["overdue"],
            "completed_late": row["completed_late"],
            "approval_count": row["approval_count"],
            "approved_unlock_count": row["approved_unlock_count"],
            "exempt_count": row["exempt_count"],
            "penalty_amount_total": row["penalty_amount_total"],
        })
    doctor_penalties.sort(key=lambda d: (-d["penalty_amount_total"], -d["overdue"]))
    doctor_penalties = doctor_penalties[:100]

    return {
        "summary": summary,
        "dept_ranking": dept_ranking,
        "rule_breakdown": rule_breakdown,
        "doctor_penalties": doctor_penalties,
    }


# ---- HIS.SYS_EMPLOYEE 工号直登（2026-11-17；只读虚拟身份，不落库建账号） ----

def _his_empno_login_enabled() -> bool:
    return os.getenv("MOBILE_TIMELINESS_HIS_EMPNO_LOGIN", "true").strip().lower() not in {
        "0", "false", "no", "off",
    }


def _his_employee_lookup(empno: str) -> dict | None:
    """按工号查 HIS.SYS_EMPLOYEE（有效员工：NVL(VALIDSTATE,'1')='1' 且 NVL(ISDELETED,0)=0）。

    返回 {"empno","name","dept_code","dept_name"}；查无此人/无科室/连接失败返回 None。
    脱敏：异常日志只记错误类型，不记录工号。
    """
    if not _his_empno_login_enabled():
        return None
    empno = str(empno or "").strip()
    if not empno:
        return None
    try:
        from app.timeliness.his_oracle_reader import _get_connection
    except Exception:
        return None
    conn = None
    cur = None
    try:
        conn = _get_connection()
        cur = conn.cursor()
        cur.execute(
            "SELECT e.EMPLCODE, e.EMPLNAME, e.DEPTCODE, d.DEPT_NAME "
            "FROM HIS.SYS_EMPLOYEE e "
            "LEFT JOIN HIS.DEPT_DICT d ON d.DEPT_CODE = e.DEPTCODE "
            "WHERE e.EMPLCODE = :empno "
            "AND NVL(e.VALIDSTATE, '1') = '1' AND NVL(e.ISDELETED, 0) = 0",
            {"empno": empno},
        )
        row = cur.fetchone()
        if not row:
            return None
        name = str(row[1] or "").strip()
        dept_code = str(row[2] or "").strip()
        dept_name = str(row[3] or "").strip()
        if not name or not dept_code:
            # 无姓名或无科室归属时不放行（避免全院裸奔）
            return None
        return {
            "empno": str(row[0] or "").strip() or empno,
            "name": name,
            "dept_code": dept_code,
            "dept_name": dept_name or dept_code,
        }
    except Exception as exc:
        logger.warning("HIS SYS_EMPLOYEE lookup failed: error_type=%s", type(exc).__name__)
        return None
    finally:
        if cur is not None:
            try:
                cur.close()
            except Exception:
                pass
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _issue_his_virtual_token(response: Response, employee: dict) -> dict:
    """为 HIS 有效员工签发只读虚拟身份 JWT（8h；sub=his_empno:<工号>）。

    不落库建账号；payload 带科室信息供 get_current_user 构造虚拟用户并做科室级可见性隔离。
    """
    now = datetime.utcnow()
    payload = {
        "sub": f"his_empno:{employee['empno']}",
        "username": employee["empno"],
        "full_name": employee["name"],
        "dept_code": employee["dept_code"],
        "dept_name": employee["dept_name"],
        "exp": now + timedelta(hours=EMPNO_TOKEN_HOURS),
        "iat": now,
    }
    token = _jwt.encode(payload, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)
    response.set_cookie(
        AUTH_COOKIE_NAME,
        token,
        max_age=EMPNO_TOKEN_HOURS * 3600,
        httponly=True,
        samesite="strict",
        secure=auth_cookie_secure(),
        path="/",
    )
    logger.info("mobile HIS empno login ok: username=%s scope=his_virtual(8h)", employee["empno"])
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "id": 0,
            "username": employee["empno"],
            "full_name": employee["name"],
            "email": "",
            "dept_id": None,
            "dept_name": employee["dept_name"],
            "role": "his_employee",
            "permissions": [],
            "is_active": True,
        },
        "his_employee": True,
    }


def _issue_his_virtual_token_on_redirect(redirect: Response, employee: dict) -> None:
    """HIS 虚拟身份签发（OAuth 回调 302 变体）：把 Cookie 挂到 RedirectResponse 上。"""
    now = datetime.utcnow()
    payload = {
        "sub": f"his_empno:{employee['empno']}",
        "username": employee["empno"],
        "full_name": employee["name"],
        "dept_code": employee["dept_code"],
        "dept_name": employee["dept_name"],
        "exp": now + timedelta(hours=EMPNO_TOKEN_HOURS),
        "iat": now,
    }
    token = _jwt.encode(payload, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)
    redirect.set_cookie(
        AUTH_COOKIE_NAME, token,
        max_age=EMPNO_TOKEN_HOURS * 3600, httponly=True,
        samesite="lax",  # 跨站 OAuth 跳转链需 Lax（2026-11-17 实测 Strict 被拒发）
            secure=auth_cookie_secure(), path="/",
    )


# ---- 免登接口公网防枚举：来源 IP 维度滑动窗口（2026-11-17 安全增强） ----
# 按工号的 5 次/5 分钟限流防止单工号爆破，但公网攻击者可换工号绕过；
# 叠加 IP 维度全局窗口（默认 60 次/分钟，经代理取 X-Forwarded-For 首段）。
_ip_login_lock = threading.Lock()
_ip_login_attempts: dict[str, list[float]] = {}
_IP_WINDOW_SECONDS = 60.0
_IP_MAX_ATTEMPTS = 60


def _client_ip(request_client_host: str | None, xff: str | None) -> str:
    xff_first = str(xff or "").split(",")[0].strip()
    return xff_first or str(request_client_host or "unknown")


def check_ip_login_rate_limit(ip: str) -> None:
    """IP 维度滑动窗口限流；超限抛 429（与按工号限流叠加，防公网枚举换号绕过）。"""
    now = time.time()
    with _ip_login_lock:
        attempts = _ip_login_attempts.setdefault(ip, [])
        attempts[:] = [t for t in attempts if now - t < _IP_WINDOW_SECONDS]
        if len(attempts) >= _IP_MAX_ATTEMPTS:
            raise HTTPException(
                status_code=429,
                detail="too many login attempts from your network, retry later",
            )
        attempts.append(now)


def reset_ip_login_rate_limit() -> None:
    with _ip_login_lock:
        _ip_login_attempts.clear()

# ---------- 手机端「AI 质控」只读与轻量闭环（065 WP-04；/api/mobile/timeliness/ai-qc/*） ----------
# 复用 :3000 Nginx 与外网前置机既有代理白名单，零新增代理改造；科室数据隔离与
# PC 端 data_scope 统一；PushLog 查询严守 Oracle CLOB 红线（defer 4 个大列）。

_AI_QC_SEVERITY_LABELS = {"high": "高危", "medium": "中危", "low": "低危"}
_AI_QC_FEEDBACK_LABELS = {
    "pending": "待处理",
    "acknowledged": "已知晓",
    "rectified": "已整改",
    "closed": "已关闭",
}
_AI_QC_SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2}
# 与后端 dify_schema_parser._sanitize_human_display_text 同族的展示机器词清理
_AI_QC_MACHINE_TERM_RE = re.compile(
    r"(?:high_eligible|safety_category|dimension_code"
    r"|status\s*=\s*(?:warn|fail|pass|unknown)"
    r"|alert_level\s*=\s*(?:red|yellow|blue|gray)"
    r"|push_strategy|outcome_bucket)",
    re.IGNORECASE,
)

# MED_PUSH_LOG 4 个大 CLOB 列（列表/统计聚合严禁加载，PROMPT-00 §2.4 红线）
_AI_QC_CLOB_DEFERS = (
    orm_defer(PushLog.ai_result),
    orm_defer(PushLog.request_json),
    orm_defer(PushLog.response_json),
    orm_defer(PushLog.mr_text),
)


def _audit_type_display_name(code: str) -> str:
    """按 audit_type_code 解析中文名（唯一机器源目录；未知回退原编码）。"""
    key = str(code or "").strip()
    if not key:
        return ""
    spec = get_audit_spec(key)
    if spec and str(spec.get("name") or "").strip():
        return str(spec["name"]).strip()
    return key


def _clean_ai_text(value: Any) -> str:
    """人话清洗：剥离偶发泄露的英文机器词并压缩空白。"""
    text = str(value or "").strip()
    if not text:
        return ""
    cleaned = _AI_QC_MACHINE_TERM_RE.sub(" ", text)
    return re.sub(r"\s+", " ", cleaned).strip()


def _mobile_ai_qc_dept_names(db: Session, current_user: User) -> list[str] | None:
    """AI 质控接口的科室可见范围（None=全院；list=授权科室名；[]=无权限 fail-closed）。

    HIS 虚拟身份仅看本人所属科室（dept_name），无科室名时返回 [] 绝不越权看全院；
    其余账号复用 visible_dept_names（与 PC 端 data_scope 100% 统一）。
    """
    if _is_his_virtual(current_user):
        dept_name = str(getattr(current_user, "his_dept_name", "") or "").strip()
        return [dept_name] if dept_name else []
    return visible_dept_names(db, current_user)


def _apply_ai_qc_dept_filter(query, names: list[str] | None):
    if names is None:
        return query
    if not names:
        # 无可见科室：强制空结果（id IN () 不合法，用恒假条件）
        return query.filter(PushLog.id < 0)
    # WP-05R P1-3：回填冗余列 discharge_dept 兼容（新列命中 OR（历史行旧 dept 逻辑））
    return query.filter(or_(PushLog.dept.in_(names), PushLog.discharge_dept.in_(names)))


def _push_log_in_visible_depts(row: PushLog, names: list[str] | None) -> bool:
    """单条 PushLog 科室越权校验（dept 或回填 discharge_dept 任一命中即可见）。"""
    if names is None:
        return True
    if str(row.dept or "").strip() in names:
        return True
    return str(row.discharge_dept or "").strip() in names


# WP-05R P1-4：AI 质控反馈闭环写权限集合（与 PC 端反馈权限同口径）。
# 全院同步的 2,380 名员工默认只读 timeliness_reader（仅 timeliness_view），
# 严禁纯只读身份把高危质控标为已整改/关闭并抑制推送。
_AI_QC_FEEDBACK_PERMS = {
    "create_feedback", "edit_feedback", "approve_feedback",
    "timeliness_admin", "timeliness_approve",
}


def _can_submit_ai_qc_feedback(db: Session, current_user: User) -> bool:
    """是否具备 AI 质控反馈闭环写权限（HIS 虚拟身份与纯只读角色一律拒绝）。"""
    if _is_his_virtual(current_user):
        return False
    role_name = _get_user_role(current_user.id, db)
    if role_name == "admin":
        return True
    user_perms = set(_get_user_permissions_list(current_user.id, db) or [])
    return bool(user_perms & _AI_QC_FEEDBACK_PERMS)


def _ai_qc_high_pending_count(db: Session, current_user: User) -> int:
    """近 7 天可见科室 AI 质控高危未闭环数（overview 红点角标；CLOB 已 defer）。"""
    names = _mobile_ai_qc_dept_names(db, current_user)
    if names is not None and not names:
        return 0
    week_ago = datetime.now() - timedelta(days=7)
    query = db.query(PushLog.id).options(*_AI_QC_CLOB_DEFERS).filter(
        PushLog.status == "success",
        PushLog.severity == "high",
        PushLog.push_time >= week_ago,
    )
    query = apply_current_result_filter(query)
    query = _apply_ai_qc_dept_filter(query, names)
    closed = (
        db.query(QCFeedback.push_log_id)
        .filter(QCFeedback.status.in_(["rectified", "closed"]))
        .subquery()
    )
    return int(query.filter(~PushLog.id.in_(db.query(closed))).count())


def _latest_feedback_map(db: Session, push_log_ids: list[int]) -> dict[int, str]:
    """push_log_id → 最新闭环状态（QCFeedback 最新一条；无反馈=pending）。"""
    result: dict[int, str] = {}
    if not push_log_ids:
        return result
    rows = (
        db.query(QCFeedback.push_log_id, QCFeedback.status, QCFeedback.id)
        .filter(QCFeedback.push_log_id.in_(push_log_ids), QCFeedback.status != "deleted")
        .order_by(QCFeedback.push_log_id, QCFeedback.id)
        .all()
    )
    for row in rows:
        result[row.push_log_id] = str(row.status or "pending")
    return result


@router.get("/api/mobile/timeliness/ai-qc/summary", summary="手机端 AI 质控汇总（近 N 天可见科室；CLOB 已 defer）")
def mobile_ai_qc_summary(
    days: int = Query(7, ge=1, le=90),
    dept: str | None = None,
    current_user: User = Depends(require_mobile_view),
    db: Session = Depends(get_db),
):
    names = _mobile_ai_qc_dept_names(db, current_user)
    if dept is not None and str(dept).strip():
        if names is None:
            names = [str(dept).strip()]
        else:
            names = [n for n in names if n == str(dept).strip()] if str(dept).strip() in names else ["__no_match__"]
    if names is not None and not names:
        return {"high_patients": 0, "medium_patients": 0, "low_patients": 0, "total_patients": 0,
                "pending_feedback_count": 0, "rectified_count": 0, "by_audit_type": []}
    start = datetime.now() - timedelta(days=int(days))
    query = db.query(PushLog).options(*_AI_QC_CLOB_DEFERS).filter(
        PushLog.status == "success",
        PushLog.push_time >= start,
    )
    query = apply_current_result_filter(query)
    query = _apply_ai_qc_dept_filter(query, names)
    rows = query.all()  # 已 defer 4 CLOB，仅短列加载

    # 患者级聚合：(pid, vid) → 最高 severity（及其最新 log id）；类型级：(pid, code) → 最高 severity
    best_by_patient: dict[tuple[str, str], str] = {}
    best_log_by_patient: dict[tuple[str, str], int] = {}
    best_by_type: dict[tuple[str, str], str] = {}
    type_names: dict[str, str] = {}
    for row in rows:
        rank_new = _AI_QC_SEVERITY_RANK.get(str(row.severity or "").lower(), 9)
        severity = str(row.severity or "").lower()
        pkey = (str(row.patient_id or ""), str(row.visit_number or ""))
        tkey = (str(row.patient_id or ""), str(row.audit_type_code or ""))
        code_key = str(row.audit_type_code or "")
        type_names.setdefault(code_key, _audit_type_display_name(code_key))
        rank_old = _AI_QC_SEVERITY_RANK.get(best_by_patient.get(pkey, ""), 9)
        if rank_new < rank_old:
            best_by_patient[pkey] = severity
            best_log_by_patient[pkey] = row.id
        rank_old_t = _AI_QC_SEVERITY_RANK.get(best_by_type.get(tkey, ""), 9)
        if rank_new < rank_old_t:
            best_by_type[tkey] = severity

    counts = {"high": 0, "medium": 0, "low": 0}
    for severity in best_by_patient.values():
        if severity in counts:
            counts[severity] += 1
    by_type: dict[str, dict[str, int]] = {}
    for (_pid, code), severity in best_by_type.items():
        bucket = by_type.setdefault(code, {"high": 0, "medium": 0, "low": 0, "total": 0})
        if severity in bucket:
            bucket[severity] += 1
        bucket["total"] += 1
    # 待闭环 = 高/中危患者最新 log 未闭环（非 rectified/closed）；已整改 = 已整改患者数
    feedback_map = _latest_feedback_map(db, sorted(best_log_by_patient.values()))
    pending_feedback_count = 0
    rectified_count = 0
    for pkey, severity in best_by_patient.items():
        status_text = feedback_map.get(best_log_by_patient.get(pkey, 0), "pending")
        if status_text == "rectified":
            rectified_count += 1
        if severity in ("high", "medium") and status_text not in ("rectified", "closed"):
            pending_feedback_count += 1
    return {
        "high_patients": counts["high"],
        "medium_patients": counts["medium"],
        "low_patients": counts["low"],
        "total_patients": len(best_by_patient),
        "pending_feedback_count": int(pending_feedback_count),
        "rectified_count": int(rectified_count),
        "by_audit_type": [
            {"code": code, "name": type_names.get(code, code), **bucket}
            for code, bucket in sorted(by_type.items())
        ],
    }

@router.get("/api/mobile/timeliness/ai-qc/patients", summary="手机端 AI 质控患者列表（按最新结果聚合，风险优先排序；CLOB 已 defer）")
def mobile_ai_qc_patients(
    severity: str = Query("focus", description="focus(高+中危)|high|medium|low|all"),
    audit_type_code: str | None = None,
    dept: str | None = None,
    keyword: str | None = None,
    days: int = Query(30, ge=1, le=180),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=50),
    current_user: User = Depends(require_mobile_view),
    db: Session = Depends(get_db),
):
    names = _mobile_ai_qc_dept_names(db, current_user)
    if dept is not None and str(dept).strip():
        if names is None:
            names = [str(dept).strip()]
        else:
            names = [n for n in names if n == str(dept).strip()] if str(dept).strip() in names else ["__no_match__"]
    if names is not None and not names:
        return {"total": 0, "page": page, "limit": limit, "items": []}
    start = datetime.now() - timedelta(days=int(days))
    query = db.query(PushLog).options(*_AI_QC_CLOB_DEFERS).filter(
        PushLog.status == "success",
        PushLog.push_time >= start,
    )
    query = apply_current_result_filter(query)
    query = _apply_ai_qc_dept_filter(query, names)
    if audit_type_code and str(audit_type_code).strip():
        query = query.filter(PushLog.audit_type_code == str(audit_type_code).strip())
    rows = query.all()  # 已 defer 4 CLOB

    severity_text = str(severity or "focus").strip().lower()
    if severity_text not in ("focus", "high", "medium", "low", "all"):
        raise HTTPException(status_code=400, detail=f"invalid severity: {severity}")

    # 聚合最新一次有效质控结果（同患者同次数取最高风险；同风险取最新）
    best: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        pkey = (str(row.patient_id or ""), str(row.visit_number or ""))
        sev = str(row.severity or "").lower()
        rank = _AI_QC_SEVERITY_RANK.get(sev, 9)
        current = best.get(pkey)
        push_time = row.push_time or datetime.min
        if current is None:
            best[pkey] = {"row": row, "rank": rank, "types": {}}
        elif rank < current["rank"] or (
            rank == current["rank"] and push_time > (current["row"].push_time or datetime.min)
        ):
            current.update({"row": row, "rank": rank})
        type_key = str(row.audit_type_code or "")
        type_entry = best[pkey]["types"].setdefault(type_key, {"code": type_key, "name": "", "severity": ""})
        type_entry["name"] = _audit_type_display_name(type_key)
        type_rank = _AI_QC_SEVERITY_RANK.get(str(type_entry["severity"] or "").lower(), 9)
        if rank < type_rank:
            type_entry["severity"] = sev

    if severity_text == "focus":
        candidates = [v for v in best.values() if v["rank"] in (0, 1)]
    elif severity_text == "all":
        candidates = list(best.values())
    else:
        wanted_rank = _AI_QC_SEVERITY_RANK.get(severity_text, 9)
        candidates = [v for v in best.values() if v["rank"] == wanted_rank]

    kw = str(keyword or "").strip().lower()
    feedback_map = _latest_feedback_map(db, [v["row"].id for v in candidates])
    items: list[dict[str, Any]] = []
    for entry in candidates:
        row = entry["row"]
        patient_name = str(row.patient_name or "").strip()
        if kw and kw not in " ".join([str(row.patient_id or ""), patient_name, str(row.admission_no or "")]).lower():
            continue
        sev = str(row.severity or "").lower()
        feedback_status = feedback_map.get(row.id, "pending")
        items.append({
            "patient_id": str(row.patient_id or ""),
            "visit_number": str(row.visit_number or ""),
            "patient_name": patient_name,
            "admission_no": str(row.admission_no or ""),
            "dept": str(row.dept or ""),
            "severity": sev,
            "severity_label": _AI_QC_SEVERITY_LABELS.get(sev, sev),
            "latest_push_time": (row.push_time.isoformat(timespec="seconds") if row.push_time else ""),
            "overall_conclusion": _clean_ai_text(_ai_qc_latest_conclusion(db, row.id)),
            "audit_types": [
                {"code": t["code"], "name": t["name"], "severity": t["severity"]}
                for t in sorted(entry["types"].values(), key=lambda x: _AI_QC_SEVERITY_RANK.get(x["severity"], 9))
            ],
            "issue_count": len(entry["types"]),
            "feedback_status": feedback_status,
            "feedback_status_label": _AI_QC_FEEDBACK_LABELS.get(feedback_status, feedback_status),
        })
    # 排序：风险最高优先（high>medium>low）+ push_time DESC（稳定两步排序）
    items.sort(key=lambda i: i["latest_push_time"] or "", reverse=True)
    items.sort(key=lambda i: _AI_QC_SEVERITY_RANK.get(i["severity"], 9))
    total = len(items)
    offset = (page - 1) * limit
    return {"total": total, "page": page, "limit": limit, "items": items[offset:offset + limit]}


def _ai_qc_latest_conclusion(db: Session, push_log_id: int) -> str:
    """取该 log 的总体结论（AuditConclusion 短文本列；异常降级空串）。"""
    try:
        row = (
            db.query(AuditConclusion.overall_conclusion)
            .filter(AuditConclusion.push_log_id == push_log_id)
            .first()
        )
        return str(row[0] or "") if row else ""
    except Exception:  # noqa: BLE001
        return ""


@router.get("/api/mobile/timeliness/ai-qc/patients/{patient_id}", summary="手机端 AI 质控患者详情（科室越权 403；issues 高危优先）")
def mobile_ai_qc_patient_detail(
    patient_id: str,
    visit_number: str | None = Query(None),
    current_user: User = Depends(require_mobile_view),
    db: Session = Depends(get_db),
):
    names = _mobile_ai_qc_dept_names(db, current_user)
    query = (
        db.query(PushLog)
        .options(*_AI_QC_CLOB_DEFERS)
        .filter(PushLog.status == "success", PushLog.patient_id == str(patient_id).strip())
    )
    query = apply_current_result_filter(query)
    if visit_number and str(visit_number).strip():
        query = query.filter(PushLog.visit_number == str(visit_number).strip())
    rows = query.order_by(PushLog.push_time.desc(), PushLog.id.desc()).all()
    if not rows:
        raise HTTPException(status_code=404, detail="patient qc record not found")
    # 科室越权防护：任一记录科室在可见范围外即 403（防跨科遍历；discharge_dept 兼容）
    for row in rows:
        if names is not None and not _push_log_in_visible_depts(row, names):
            raise HTTPException(status_code=403, detail="patient outside your visible departments")

    feedback_map = _latest_feedback_map(db, [row.id for row in rows])
    high_count = sum(1 for r in rows if str(r.severity or "").lower() == "high")
    medium_count = sum(1 for r in rows if str(r.severity or "").lower() == "medium")
    low_count = sum(1 for r in rows if str(r.severity or "").lower() == "low")
    latest = rows[0]
    conclusions = (
        db.query(AuditConclusion)
        .filter(AuditConclusion.push_log_id.in_([r.id for r in rows]))
        .all()
    )
    conclusion_by_log = {c.push_log_id: c for c in conclusions}

    def _conclusion_text(candidate) -> str:
        if candidate is None:
            return ""
        return _clean_ai_text(candidate.overall_conclusion)

    overall = _conclusion_text(conclusion_by_log.get(latest.id)) or next(
        (text for text in (_conclusion_text(c) for c in conclusions) if text), ""
    )

    dimensions = (
        db.query(AuditDimensionResult)
        .filter(AuditDimensionResult.push_log_id.in_([r.id for r in rows]))
        .all()
    )
    log_by_id = {row.id: row for row in rows}
    issues: list[dict[str, Any]] = []
    for dim in dimensions:
        log_row = log_by_id[dim.push_log_id]
        severity = str(dim.severity or "").lower()
        source_labels: dict[str, Any] = {}
        try:
            extra_data = json.loads(dim.extra_json or "{}")
            if isinstance(extra_data, dict):
                source_labels = extra_data.get("source_labels") or {}
        except ValueError:
            source_labels = {}
        label_a, label_b = evidence_labels(str(log_row.audit_type_code or ""))
        left_label = str(source_labels.get("a") or label_a)
        right_label = str(source_labels.get("b") or label_b)
        feedback_status = feedback_map.get(dim.push_log_id, "pending")
        from app.services.audit_result_mapper import extract_dimension_evidence
        med_ev, nur_ev = extract_dimension_evidence(
            dim.medical_evidence_json,
            dim.nursing_evidence_json,
            getattr(dim, "extra_json", None),
        )
        issues.append({
            "push_log_id": dim.push_log_id,
            "audit_type_code": str(log_row.audit_type_code or ""),
            "audit_type_name": _audit_type_display_name(str(log_row.audit_type_code or "")),
            "dimension_code": str(dim.dimension_code or ""),
            "dimension_name": str(dim.dimension or dim.dimension_code or ""),
            "status": str(dim.status or ""),
            "severity": severity,
            "severity_label": _AI_QC_SEVERITY_LABELS.get(severity, severity),
            "issue_summary": _clean_ai_text(dim.issue_summary or dim.explanation),
            "recommendation": _clean_ai_text(dim.recommendation),
            "source_a_label": left_label,
            "source_b_label": right_label,
            "medical_evidence": med_ev,
            "nursing_evidence": nur_ev,
            "feedback_status": feedback_status,
            "feedback_status_label": _AI_QC_FEEDBACK_LABELS.get(feedback_status, feedback_status),
        })
    issues.sort(key=lambda i: _AI_QC_SEVERITY_RANK.get(i["severity"], 9))

    return {
        "patient": {
            "patient_id": str(latest.patient_id or ""),
            "visit_number": str(latest.visit_number or ""),
            "patient_name": str(latest.patient_name or ""),
            "admission_no": str(latest.admission_no or ""),
            "dept": str(latest.dept or ""),
            "doctor_name": "",
        },
        "summary": {
            "high_count": high_count,
            "medium_count": medium_count,
            "low_count": low_count,
            "overall_conclusion": overall,
            "overall_qc_summary": overall,
        },
        "issues": issues,
        "can_feedback": _can_submit_ai_qc_feedback(db, current_user),
    }


def _parse_evidence_list(raw: str) -> list[str]:
    """证据 JSON 数组解析（损坏降级空列表）。"""
    try:
        data = json.loads(raw or "[]")
    except ValueError:
        return []
    if isinstance(data, list):
        return [str(item).strip() for item in data if str(item).strip()]
    if isinstance(data, str) and data.strip():
        return [data.strip()]
    return []


class MobileAiQcFeedbackRequest(BaseModel):
    push_log_id: int = Field(..., ge=1)
    action: str = Field(..., description="acknowledged|rectified|closed")
    reason: str = Field(default="", max_length=500)


@router.post("/api/mobile/timeliness/ai-qc/feedback", summary="手机端 AI 质控轻量闭环（需反馈/审批写权限；科室越权 403）")
def mobile_ai_qc_feedback(
    body: MobileAiQcFeedbackRequest,
    current_user: User = Depends(require_mobile_view),
    db: Session = Depends(get_db),
):
    if _is_his_virtual(current_user):
        raise HTTPException(status_code=403, detail="HIS virtual identity is read-only")
    if not _can_submit_ai_qc_feedback(db, current_user):
        # WP-05R P1-4：纯只读 timeliness_reader（仅 timeliness_view）禁止提交反馈闭环
        raise HTTPException(status_code=403, detail="requires feedback or timeliness approve permission")
    action = str(body.action or "").strip().lower()
    if action not in ("acknowledged", "rectified", "closed"):
        raise HTTPException(status_code=400, detail=f"invalid action: {body.action}")
    log = (
        db.query(PushLog)
        .options(*_AI_QC_CLOB_DEFERS)
        .filter(PushLog.id == int(body.push_log_id))
        .first()
    )
    if not log:
        raise HTTPException(status_code=404, detail="push log not found")
    names = _mobile_ai_qc_dept_names(db, current_user)
    row_dept = str(log.dept or "").strip()
    if names is not None and not _push_log_in_visible_depts(log, names):
        raise HTTPException(status_code=403, detail="push log outside your visible departments")

    now = datetime.now()
    feedback = (
        db.query(QCFeedback)
        .filter(QCFeedback.push_log_id == log.id, QCFeedback.status != "deleted")
        .order_by(QCFeedback.id.desc())
        .first()
    )
    old_status = feedback.status if feedback else None

    recheck_queued = False
    recheck_status = ""
    if action == "rectified":
        # ==== 068 WP01：统一走高危整改状态机 ====
        # 开关关闭/中低危：既有直闭环行为零回归；高危且开关开启：转定向 AI 复核队列。
        from app.config import load_config
        from app.services.high_risk_recheck_policy import (
            handle_feedback_rectification_claim,
            get_recheck_status_label,
        )

        if feedback is None:
            dept_id = None
            if row_dept:
                from app.models import Department as _Dept

                dept_row = db.query(_Dept).filter(_Dept.name == row_dept).first()
                dept_id = dept_row.id if dept_row else None
            if dept_id is None:
                dept_id = current_user.dept_id
            if dept_id is None:
                raise HTTPException(status_code=409, detail="cannot resolve department for feedback")
            feedback = QCFeedback(
                push_log_id=log.id,
                dept_id=dept_id,
                severity=log.severity or "medium",
                status="pending",
                feedback_text=str(body.reason or "").strip(),
                is_viewed=True,
                viewed_at=now,
                view_count=1,
                suppress_ai_push=False,
                created_by=current_user.id,
            )
            db.add(feedback)
            db.flush()
        result = handle_feedback_rectification_claim(
            db,
            feedback=feedback,
            push_log=log,
            rectification_text=str(body.reason or "").strip() or "已整改",
            actor_user_id=current_user.id,
            actor_name=str(getattr(current_user, "username", "") or current_user.id),
            config=load_config(),
            history_reason="手机端 AI 质控闭环：rectified",
        )
        feedback.is_viewed = True
        feedback.viewed_at = now
        feedback.view_count = (feedback.view_count or 0) + 1
        feedback.updated_at = now
        recheck_queued = bool(result["recheck_queued"])
        recheck_status = str(result["recheck_status"] or "")
    elif feedback is None:
        dept_id = None
        if row_dept:
            from app.models import Department as _Dept

            dept_row = db.query(_Dept).filter(_Dept.name == row_dept).first()
            dept_id = dept_row.id if dept_row else None
        if dept_id is None:
            dept_id = current_user.dept_id
        if dept_id is None:
            raise HTTPException(status_code=409, detail="cannot resolve department for feedback")
        feedback = QCFeedback(
            push_log_id=log.id,
            dept_id=dept_id,
            severity=log.severity or "medium",
            status=action,
            feedback_text=str(body.reason or "").strip(),
            is_viewed=True,
            viewed_at=now,
            view_count=1,
            suppress_ai_push=(action in ("acknowledged", "rectified")),
            rectification_text=str(body.reason or "").strip() if action == "rectified" else "",
            rectification_date=now if action == "rectified" else None,
            created_by=current_user.id,
        )
        db.add(feedback)
        db.flush()
    else:
        feedback.status = action
        feedback.feedback_text = str(body.reason or "").strip() or feedback.feedback_text
        feedback.suppress_ai_push = (action == "acknowledged")
        feedback.is_viewed = True
        feedback.viewed_at = now
        feedback.view_count = (feedback.view_count or 0) + 1
        feedback.updated_at = now
        if action == "rectified":
            feedback.suppress_ai_push = True
            feedback.rectification_text = str(body.reason or "").strip() or "已整改"
            feedback.rectification_date = now
    if old_status != feedback.status and action != "rectified":
        # rectified 的状态历史已由 handle_feedback_rectification_claim 统一写入，避免双写。
        db.add(QCFeedbackHistory(
            feedback_id=feedback.id,
            old_status=old_status,
            new_status=feedback.status,
            changed_by=current_user.id,
            change_reason=f"手机端 AI 质控闭环：{action}",
        ))
    db.commit()
    final_status = str(feedback.recheck_status or "") if recheck_queued else feedback.status
    status_label = get_recheck_status_label(final_status) if recheck_queued else _AI_QC_FEEDBACK_LABELS.get(final_status, final_status)
    return {
        "ok": True,
        "status": final_status,
        "status_label": status_label,
        "recheck_queued": recheck_queued,
        "recheck_status": final_status if recheck_queued else "",
        "recheck_status_label": status_label if recheck_queued else "",
    }
