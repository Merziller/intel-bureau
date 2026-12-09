"""会话、认证登录、只读报告分享、存活、大屏、SSE、日志、体检。"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from bureau import __version__
from bureau.api.deps import assert_public_only, get_ctx, json_body
from bureau.api.errors import ApiError
from bureau.api.middleware import (
    LOGIN_MAX_FAILURES,
    SESSION_COOKIE_NAME,
    SESSION_COOKIE_TTL,
    LoginRateLimiter,
    client_ip_for_rate_limit,
    is_request_authenticated,
    issue_session_cookie,
    session_auth_required,
    verify_password,
)
from bureau.api.overview import overview
from bureau.core.app import AppContext
from bureau.core.logging import recent_logs
from bureau.core.public_url import verify_signed_report_sig
from bureau.core.reportfiles import assets_dir_for, basic_markdown_html
from bureau.core.timeutil import iso

_api = APIRouter(prefix="/api")
_share = APIRouter()
HEARTBEAT_SEC = 15.0

_ASSET_SRC = re.compile(r'src="([\w.-]+)_assets/([\w.-]+)"')
_API_ASSET_SRC = re.compile(r'src="/api/reports/([^"/]+)/assets/([\w.-]+)(?:\?[^"]*)?"')
_ASSET_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,80}$")
_REPORT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,120}$")
_SHARE_ASSET_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".pdf": "application/pdf",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}


def _login_limiter(request: Request) -> LoginRateLimiter:
    limiter = getattr(request.app.state, "login_limiter", None)
    if limiter is None:
        limiter = LoginRateLimiter()
        request.app.state.login_limiter = limiter
    return limiter


@_api.get("/session")
def session(request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    client_host = request.client.host if request.client else None
    auth_req = session_auth_required(ctx, request.headers, client_host)
    if not auth_req:
        return {
            "ok": True,
            "token": ctx.config.token,
            "version": __version__,
            "mode": ctx.mode(),
            "auth_required": False,
            "authenticated": True,
            "remote_mode": ctx.remote_mode(),
        }
    authed = is_request_authenticated(ctx, request.headers)
    # 远程模式 / 已设口令 / 检测到反代头 / 非回环来源：绝不下发 token！
    return {
        "ok": True,
        "version": __version__,
        "mode": ctx.mode(),
        "auth_required": True,
        "authenticated": authed,
        "remote_mode": ctx.remote_mode(),
    }


@_api.post("/auth/login")
async def auth_login(request: Request, ctx: AppContext = Depends(get_ctx)) -> Response:
    client_host = request.client.host if request.client else None
    ip = client_ip_for_rate_limit(request.headers, client_host)
    limiter = _login_limiter(request)
    locked_rem = limiter.locked_remaining(ip)
    if locked_rem > 0:
        return JSONResponse(
            status_code=429,
            headers={"Retry-After": str(locked_rem)},
            content={
                "error": {
                    "code": "too_many_attempts",
                    "message": "口令错误次数过多，请 15 分钟后再试",
                    "hint": f"剩余锁定约 {locked_rem} 秒",
                    "retry_after": locked_rem,
                }
            },
        )

    body = await json_body(request)
    stored_hash = str(ctx.config.secret("remote.access_password_hash") or "").strip()
    if not stored_hash:
        raise ApiError(
            403,
            "password_not_configured",
            "尚未设置远程访问口令",
            "请先在本机工作台设置至少 10 位的访问口令",
        )
    password = body.get("password")
    if not isinstance(password, str) or not verify_password(password, stored_hash):
        count, locked_for = limiter.record_failure(ip)
        left = max(0, LOGIN_MAX_FAILURES - count)
        if locked_for > 0:
            raise ApiError(401, "invalid_password", "访问口令错误次数已达上限，已锁定 15 分钟", "请 15 分钟后再试")
        raise ApiError(
            401,
            "invalid_password",
            f"访问口令错误（还剩 {left} 次尝试机会）",
            "连续错误 5 次将锁定 15 分钟",
        )

    limiter.reset(ip)
    cookie_val = issue_session_cookie(ctx)
    is_https = (
        request.url.scheme == "https"
        or (request.headers.get("x-forwarded-proto") or "").strip().lower() == "https"
    )
    resp = JSONResponse({"ok": True, "authenticated": True, "expires_in": SESSION_COOKIE_TTL})
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=cookie_val,
        max_age=SESSION_COOKIE_TTL,
        path="/",
        httponly=True,
        samesite="strict",
        secure=is_https,
    )
    return resp


@_api.post("/auth/logout")
def auth_logout() -> Response:
    resp = JSONResponse({"ok": True, "authenticated": False})
    resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/", httponly=True, samesite="strict")
    return resp


@_api.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True, "version": __version__}


@_api.get("/overview")
async def get_overview(confidential: str | None = None, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    assert_public_only(confidential)
    return await overview(ctx)


def sse_format(event: str, data: Any) -> str:
    payload = json.dumps(data, ensure_ascii=False, default=str)
    return f"event: {event}\ndata: {payload}\n\n"


@_api.get("/events")
async def events(request: Request, confidential: str | None = None,
                 ctx: AppContext = Depends(get_ctx)) -> StreamingResponse:
    assert_public_only(confidential, "公开 SSE 推送流严禁订阅涉密事件，请改用 /api/v2/confidential/events")
    # 涉密四闸隔离闸 3：公开 SSE 推送流硬锁 allow_confidential=False，绝不推送任何涉密事件
    sub = ctx.bus.subscribe(allow_confidential=False)
    heartbeat = float(getattr(request.app.state, "heartbeat_sec", HEARTBEAT_SEC))
    presence = getattr(ctx, "presence", None)

    async def stream() -> AsyncIterator[str]:
        if presence is not None:
            presence.connect()
        try:
            yield ": connected\n\n"
            yield sse_format("hello", {"server_time": iso(ctx.now(), ctx.tz), "mode": ctx.mode()})
            while True:
                ev = await sub.get(timeout=heartbeat)
                if await request.is_disconnected():
                    break
                if ev is None:
                    yield sse_format("heartbeat", {"server_time": iso(ctx.now(), ctx.tz)})
                elif not getattr(ev, "confidential", 0):
                    yield sse_format(ev.type, ev.data)
        except asyncio.CancelledError:
            pass
        finally:
            sub.close()
            if presence is not None:
                presence.disconnect()

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"})


@_api.get("/logs")
def logs(level: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    return recent_logs(level, max(1, min(limit, 2000)))


@_api.get("/doctor")
async def doctor(ctx: AppContext = Depends(get_ctx)) -> list[dict[str, Any]]:
    from bureau.core.doctor import run_checks

    return await run_checks(ctx)


# ---------------------------------------------------------------- 单篇公开报告只读短链 /r/{report_id}

def _authorize_shared_report(
    request: Request,
    ctx: AppContext,
    report_id: str,
) -> tuple[bool, int | None, str | None]:
    """校验单篇报告只读短链权限：有效 HMAC (?exp=&sig=) 或有效远程登录 Cookie/Token。"""
    raw_exp = request.query_params.get("exp")
    raw_sig = request.query_params.get("sig")
    if raw_exp is not None and raw_sig is not None:
        signing_key = str(ctx.config.secret("remote.share_signing_key") or "").strip()
        try:
            exp_int = int(raw_exp)
        except ValueError:
            exp_int = -1
        if signing_key and verify_signed_report_sig(report_id, exp_int, raw_sig, signing_key):
            return True, exp_int, raw_sig
    if is_request_authenticated(ctx, request.headers):
        return False, None, None
    raise ApiError(
        403,
        "invalid_share_link",
        "分享链接无效或已过期",
        "请重新获取有效的只读分享链接，或登录后再访问",
    )


def _public_report_for_share(ctx: AppContext, report_id: str) -> dict[str, Any]:
    if not _REPORT_ID_RE.match(report_id) or ".." in report_id:
        raise ApiError(400, "invalid_report_id", "报告编号格式不合法")
    r = ctx.store.get_report(report_id)
    if r is None:
        raise ApiError(404, "report_not_found", f"报告不存在：{report_id}")
    if int(r.get("confidential") or 0) != 0:
        raise ApiError(403, "CONFIDENTIAL_BLOCKED", "涉密签约群内参禁止通过只读分享链接访问")
    return r


def _safe_report_file(path_str: str | None, reports_root: Path) -> Path | None:
    if not path_str:
        return None
    try:
        p = Path(path_str).resolve()
        if p.is_file() and reports_root in p.parents:
            return p
    except OSError:
        return None
    return None


@_share.get("/r/{report_id}")
def shared_report_html(report_id: str, request: Request, ctx: AppContext = Depends(get_ctx)) -> Response:
    """单篇公开报告最小权限只读页面（0 权限碰 /api/*，强锁 confidential=0）。"""
    used_hmac, exp_val, sig_val = _authorize_shared_report(request, ctx, report_id)
    r = _public_report_for_share(ctx, report_id)

    files = r.get("files") or {}
    reports_root = ctx.paths.reports.resolve()

    mobile_path = _safe_report_file(files.get("mobile_html"), reports_root)
    if mobile_path is None and files.get("html"):
        sibling = Path(str(files["html"])).with_name(f"{report_id}.mobile.html")
        mobile_path = _safe_report_file(str(sibling), reports_root)

    is_mobile = False
    if mobile_path is not None:
        content = mobile_path.read_text(encoding="utf-8")
        is_mobile = True
    else:
        html_path = _safe_report_file(files.get("html"), reports_root)
        if html_path is not None:
            content = html_path.read_text(encoding="utf-8")
        else:
            content = basic_markdown_html(r.get("full_md") or "", r.get("title") or report_id)

    safe_rid = quote(report_id, safe="-_.")
    qs = f"?exp={exp_val}&sig={quote(sig_val, safe='')}" if (used_hmac and exp_val and sig_val) else ""
    content = _ASSET_SRC.sub(lambda m: f'src="/r/{safe_rid}/assets/{m.group(2)}{qs}"', content)
    content = _API_ASSET_SRC.sub(
        lambda m: f'src="/r/{safe_rid}/assets/{m.group(2)}{qs}"' if m.group(1) == report_id else m.group(0),
        content,
    )

    csp = (
        "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
        "img-src 'self' data:; base-uri 'none'; form-action 'none'"
        if is_mobile
        else "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; base-uri 'none'; form-action 'none'"
    )
    return Response(
        content=content,
        media_type="text/html; charset=utf-8",
        headers={
            "Content-Security-Policy": csp,
            "Cache-Control": "private, no-store",
            "X-Robots-Tag": "noindex, nofollow",
        },
    )


@_share.get("/r/{report_id}/assets/{asset_name}")
def shared_report_asset(
    report_id: str,
    asset_name: str,
    request: Request,
    ctx: AppContext = Depends(get_ctx),
) -> Response:
    """只读报告附件/图片资源（同签校验、强锁 confidential=0、防路径穿越）。"""
    _authorize_shared_report(request, ctx, report_id)
    r = _public_report_for_share(ctx, report_id)
    if not _ASSET_NAME.match(asset_name) or ".." in asset_name:
        raise ApiError(400, "invalid_asset", "文件名不合法")
    ext = Path(asset_name).suffix.lower()
    if ext not in _SHARE_ASSET_TYPES:
        raise ApiError(404, "asset_not_found", "文件不存在")
    html_file = (r.get("files") or {}).get("html")
    if not html_file:
        raise ApiError(404, "asset_not_found", "这份报告没有附件")
    reports_root = ctx.paths.reports.resolve()
    folder = assets_dir_for(html_file, report_id).resolve()
    target = (folder / asset_name).resolve()
    known = {m.get("url", "").rsplit("/", 1)[-1] for m in (r.get("v2_data") or {}).get("media") or []}
    if reports_root not in folder.parents or target.parent != folder or asset_name not in known or not target.is_file():
        raise ApiError(404, "asset_not_found", "文件不存在")
    disp = "inline" if _SHARE_ASSET_TYPES[ext].startswith("image/") else "attachment"
    return FileResponse(
        target,
        media_type=_SHARE_ASSET_TYPES[ext],
        headers={
            "Content-Disposition": f'{disp}; filename="{asset_name}"',
            "Cache-Control": "private, max-age=3600",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "X-Content-Type-Options": "nosniff",
        },
    )


router = APIRouter()
router.include_router(_api)
router.include_router(_share)
