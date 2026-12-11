"""v2 跨进程契约与涉密分拆接口。

锁死跨进程契约（127.0.0.1:8765，校验 X-Bureau-Token）：
- GET  /api/v2/netdisk-feed?confidential=0&limit=50
- GET  /api/v2/export-docx?confidential=0&q=<keyword>
- POST /api/v2/export-docx?confidential=0  （兼容总控台 T05：{ confidential: 0, topic, item_ids }）
- GET  /api/v2/auth/qr?url=... & GET/POST /api/v2/cli/qrcode  （高对比度黑白 PNG，无外网依赖）
- GET  /api/v2/public/hotwords             （公开热词，强锁 confidential=0）
- GET  /api/v2/confidential/*              （涉密内参专用分拆接口，需 X-Confidential-Access: 1）
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from typing import Any, AsyncIterator
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from bureau.api.deps import assert_public_only as _assert_public_only, get_ctx, json_body, page
from bureau.api.errors import ApiError
from bureau.api.middleware import is_remote_context
from bureau.api.overview import live_stats
from bureau.api.routes_core import HEARTBEAT_SEC, sse_format
from bureau.core.app import AppContext
from bureau.core.constants import CONFIDENTIAL_WATERMARK
from bureau.core.security import token_ok
from bureau.core.docx_export import (
    render_public_docx_bytes,
    rfc5987_content_disposition,
    save_public_docx_artifact,
)
from bureau.core.dto import kb_summary_dto, report_dto, report_summary_dto
from bureau.core.demand_radar import query_demand_radar
from bureau.core.netdisk_feed import query_public_netdisk_feed
from bureau.core.qrcode_gen import render_qr_png
from bureau.core.timeutil import iso

router = APIRouter(prefix="/api/v2")
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _require_confidential_access(request: Request, ctx: AppContext) -> None:
    """涉密内参接口强鉴权：
    - 支持并优先校验 secrets.yaml 独立高熵密钥头 X-Confidential-Key（自动懒生成，永不下发 /api/session）。
    - 当处于远程模式、存在反代头或非回环来源时：
      - 若 remote.allow_confidential_remote=false（默认），一律 403 REMOTE_CONFIDENTIAL_FORBIDDEN；
      - 否则旧 X-Confidential-Access: 1 一律 403 REMOTE_CONFIDENTIAL_FORBIDDEN，仅放行正确 X-Confidential-Key。
    - 本机直连（local_only + 回环 + 无反代头）时兼容 X-Confidential-Access: 1。
    """
    client_host = request.client.host if request.client else None
    remote_req = is_remote_context(ctx, request.headers, client_host)
    allow_conf_remote = bool(ctx.config.get("remote.allow_confidential_remote", False))
    expected_key = ctx.ensure_confidential_key()
    provided_key = (request.headers.get("x-confidential-key") or "").strip()
    legacy_hdr = (request.headers.get("x-confidential-access") or "").strip().lower()

    if remote_req:
        if not allow_conf_remote:
            raise ApiError(
                403,
                "REMOTE_CONFIDENTIAL_FORBIDDEN",
                "远程访问已禁止读取涉密签约群内参",
                "涉密内参默认仅限本机直连查阅，严禁外泄到远程或公开通道",
            )
        if provided_key and token_ok(provided_key, expected_key):
            return
        raise ApiError(
            403,
            "REMOTE_CONFIDENTIAL_FORBIDDEN",
            "远程访问涉密内参必须携带正确的独立高熵密钥头 X-Confidential-Key（已禁止 X-Confidential-Access: 1）",
            "请从本机 config/secrets.yaml 的 remote.confidential_key 读取独立密钥",
        )

    if provided_key:
        if token_ok(provided_key, expected_key):
            return
        raise ApiError(
            403,
            "confidential_key_invalid",
            "X-Confidential-Key 无效",
            "请核对本机 config/secrets.yaml 中的 remote.confidential_key",
        )

    if legacy_hdr in ("1", "true", "yes"):
        return

    raise ApiError(
        403,
        "confidential_access_required",
        "访问涉密签约群内参接口需要显式权限头 X-Confidential-Key（或本机直连时携带 X-Confidential-Access: 1）",
        "涉密内参仅限本地授权查阅，严禁外泄到公开通道",
    )


# ---------------- 1. 公开群网盘进货流（总控台 T04 锁死契约） ----------------
@router.get("/netdisk-feed")
async def get_netdisk_feed(
    confidential: str | None = None,
    limit: int = 50,
    q: str | None = None,
    ctx: AppContext = Depends(get_ctx),
) -> dict[str, Any]:
    _assert_public_only(confidential)
    lim = max(1, min(int(limit or 50), 200))
    items = await asyncio.to_thread(query_public_netdisk_feed, ctx, limit=lim, q=q)
    return {"ok": True, "items": items}


# ---------------- 1b. 公开群「求资源 Top N 缺货热词榜」（含引用 +1 权重，严锁 confidential=0） ----------------
@router.get("/demand-radar")
async def get_demand_radar(
    confidential: str | None = None,
    hours: int = 24,
    limit: int = 10,
    platform: str = "qq",
    group_keys: str | None = None,
    check_stock: bool = True,
    ctx: AppContext = Depends(get_ctx),
) -> dict[str, Any]:
    _assert_public_only(confidential)
    gkeys = [x.strip() for x in (group_keys or "").split(",") if x.strip()] or None
    return await asyncio.to_thread(
        query_demand_radar,
        ctx,
        hours=hours,
        limit=limit,
        platform=platform,
        group_keys=gkeys,
        check_stock=check_stock,
    )


# ---------------- 2. 公开群 FTS5 一键导出 Word（总控台 T05 锁死契约） ----------------
@router.get("/export-docx")
async def export_docx_get(
    confidential: str | None = None,
    q: str = "",
    limit: int = 50,
    ctx: AppContext = Depends(get_ctx),
) -> Response:
    _assert_public_only(confidential)
    raw, meta = await asyncio.to_thread(render_public_docx_bytes, ctx, q=q, limit=limit)
    headers = {
        "Content-Disposition": rfc5987_content_disposition(meta["filename"]),
        "X-Confidential-Locked": "0",
        "X-Matched-Count": str(meta["matched_count"]),
    }
    return Response(content=raw, media_type=DOCX_MIME, headers=headers)


@router.post("/export-docx")
async def export_docx_post(
    request: Request,
    confidential: str | None = None,
    ctx: AppContext = Depends(get_ctx),
) -> Response:
    _assert_public_only(confidential)
    body = await json_body(request)
    if "confidential" in body:
        _assert_public_only(body.get("confidential"))
    topic = str(body.get("topic") or body.get("q") or "").strip()
    raw_ids = body.get("item_ids")
    if raw_ids is not None and not isinstance(raw_ids, list):
        raise ApiError(400, "invalid_request", "item_ids 必须是字符串数组")
    item_ids = [str(x) for x in (raw_ids or [])]
    try:
        limit = max(1, min(int(body.get("limit") or 50), 200))
    except (TypeError, ValueError):
        raise ApiError(400, "invalid_request", "limit 必须是 1~200 的整数") from None
    raw, meta = await asyncio.to_thread(render_public_docx_bytes, ctx, q=topic, item_ids=item_ids, limit=limit)

    accept = (request.headers.get("accept") or "").lower()
    want_binary = str(body.get("format") or "").strip().lower() == "binary" or DOCX_MIME in accept
    if want_binary:
        headers = {
            "Content-Disposition": rfc5987_content_disposition(meta["filename"]),
            "X-Confidential-Locked": "0",
            "X-Matched-Count": str(meta["matched_count"]),
        }
        return Response(content=raw, media_type=DOCX_MIME, headers=headers)

    saved_path = await asyncio.to_thread(save_public_docx_artifact, ctx, raw, meta["filename"])
    return JSONResponse({
        "ok": True,
        "confidential": 0,
        "topic": topic,
        "matched_count": meta["matched_count"],
        "filename": meta["filename"],
        "download_url": f"/api/v2/export-docx?confidential=0&q={quote(topic, safe='')}",
        "artifacts": [
            {
                "kind": "docx",
                "filename": meta["filename"],
                "path": str(saved_path),
                "size_bytes": meta["size_bytes"],
                "sha256": meta["sha256"],
                "mime_type": DOCX_MIME,
            }
        ],
    })


# ---------------- 3. CLI 扫码登录 URL 转标准黑白 PNG 二维码 ----------------
def _parse_qr_int(raw: Any, name: str, default: int, lo: int, hi: int) -> int:
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        raise ApiError(400, "invalid_request", f"{name} 必须是 {lo}~{hi} 的整数")
    try:
        val = int(raw)
    except (TypeError, ValueError):
        raise ApiError(400, "invalid_request", f"{name} 必须是 {lo}~{hi} 的整数") from None
    if not lo <= val <= hi:
        raise ApiError(400, "invalid_request", f"{name} 必须在 {lo}~{hi} 之间")
    return val


def _qr_response(url: str, box_size: Any = 10, border: Any = 4) -> Response:
    bs = _parse_qr_int(box_size, "box_size", 10, 1, 30)
    bd = _parse_qr_int(border, "border", 4, 0, 20)
    try:
        png = render_qr_png(url, box_size=bs, border=bd)
    except ValueError as exc:
        raise ApiError(400, "invalid_qr_url", str(exc)) from None
    return Response(
        content=png,
        media_type="image/png",
        headers={
            "Content-Disposition": 'inline; filename="cli-login-qr.png"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/auth/qr")
def auth_qr_png(url: str = "", box_size: int = 10, border: int = 4,
                ctx: AppContext = Depends(get_ctx)) -> Response:
    return _qr_response(url, box_size=box_size, border=border)


@router.get("/cli/qrcode")
def cli_qrcode_get(url: str = "", box_size: int = 10, border: int = 4,
                   ctx: AppContext = Depends(get_ctx)) -> Response:
    return _qr_response(url, box_size=box_size, border=border)


@router.post("/cli/qrcode")
async def cli_qrcode_post(request: Request, ctx: AppContext = Depends(get_ctx)) -> Response:
    body = await json_body(request)
    url = str(body.get("url") or "")
    return _qr_response(url, box_size=body.get("box_size"), border=body.get("border"))


# ---------------- 4. 公开热词接口（与涉密内参彻底分拆） ----------------
@router.get("/public/hotwords")
async def public_hotwords(
    confidential: str | None = None,
    limit: int = 50,
    ctx: AppContext = Depends(get_ctx),
) -> dict[str, Any]:
    _assert_public_only(confidential)
    mode = ctx.mode()
    demo = mode == "demo"
    now = ctx.now()
    end = (ctx.demo_anchor() or now.replace(minute=0, second=0, microsecond=0)) if demo else (
        now.replace(minute=(now.minute // 10) * 10, second=0, microsecond=0) + timedelta(minutes=10)
    )
    groups = ctx.store.whitelisted_groups(is_demo=demo, confidential=False)
    keys = [g["key"] for g in groups]
    st, _ = await asyncio.to_thread(live_stats, ctx, keys, end, "demo" if demo else "live", 0)
    lim = max(1, min(int(limit or 50), 100))
    return {
        "ok": True,
        "confidential": 0,
        "mode": mode,
        "generated_at": iso(now, ctx.tz),
        "keywords": (st.get("keywords") or [])[:lim],
        "rising": st.get("rising") or [],
    }


# ---------------- 5. 涉密内参专用分拆接口（强制 X-Confidential-Access: 1） ----------------
@router.get("/confidential/hotwords")
async def confidential_hotwords(
    request: Request,
    limit: int = 50,
    ctx: AppContext = Depends(get_ctx),
) -> dict[str, Any]:
    _require_confidential_access(request, ctx)
    now = ctx.now()
    end = now.replace(minute=(now.minute // 10) * 10, second=0, microsecond=0) + timedelta(minutes=10)
    groups = ctx.store.whitelisted_groups(confidential=True)
    keys = [g["key"] for g in groups]
    st, _ = await asyncio.to_thread(live_stats, ctx, keys, end, "confidential", 1)
    lim = max(1, min(int(limit or 50), 100))
    return {
        "ok": True,
        "confidential": 1,
        "watermark": CONFIDENTIAL_WATERMARK,
        "generated_at": iso(now, ctx.tz),
        "keywords": (st.get("keywords") or [])[:lim],
        "rising": st.get("rising") or [],
    }


@router.get("/confidential/briefings")
def list_confidential_briefings(
    request: Request,
    limit: int | None = None,
    offset: int | None = None,
    q: str | None = None,
    ctx: AppContext = Depends(get_ctx),
) -> dict[str, Any]:
    _require_confidential_access(request, ctx)
    lim, off = page(limit, offset)
    rows, total = ctx.store.list_reports(lim, off, q=q or None, confidential=1)
    return {
        "ok": True,
        "confidential": 1,
        "watermark": CONFIDENTIAL_WATERMARK,
        "items": [report_summary_dto(r, []) for r in rows],
        "total": total,
    }


@router.get("/confidential/briefings/{rid}")
def get_confidential_briefing(
    rid: str,
    request: Request,
    ctx: AppContext = Depends(get_ctx),
) -> dict[str, Any]:
    _require_confidential_access(request, ctx)
    r = ctx.store.get_report(rid)
    if r is None or int(r.get("confidential") or 0) != 1:
        raise ApiError(404, "briefing_not_found", f"涉密内参不存在：{rid}")
    dto = report_dto(r, ctx.store.report_items(rid, confidential=1), [])
    dto["watermark"] = CONFIDENTIAL_WATERMARK
    return dto


@router.get("/confidential/kb")
def list_confidential_kb(
    request: Request,
    q: str | None = None,
    category: str | None = None,
    tag: str | None = None,
    limit: int | None = None,
    offset: int | None = None,
    scope: str | None = None,
    ctx: AppContext = Depends(get_ctx),
) -> dict[str, Any]:
    _require_confidential_access(request, ctx)
    sc = scope if scope in ("live", "demo") else ctx.mode()
    lim, off = page(limit, offset)
    rows, total = ctx.store.kb_list(sc, q=(q or "").strip()[:100] or None, category=category or None,
                                    tag=tag or None, limit=lim, offset=off, confidential=1)
    cats, tags = ctx.store.kb_facets(sc, confidential=1)
    return {
        "ok": True,
        "confidential": 1,
        "watermark": CONFIDENTIAL_WATERMARK,
        "items": [kb_summary_dto(r) for r in rows],
        "total": total,
        "categories": cats,
        "tags": tags,
        "scope": sc,
    }


@router.get("/confidential/messages/search")
def search_confidential_messages(
    request: Request,
    q: str = "",
    limit: int = 50,
    ctx: AppContext = Depends(get_ctx),
) -> dict[str, Any]:
    _require_confidential_access(request, ctx)
    lim = max(1, min(int(limit or 50), 200))
    rows = ctx.store.search_messages(q, limit=lim, confidential=1)
    return {
        "ok": True,
        "confidential": 1,
        "watermark": CONFIDENTIAL_WATERMARK,
        "items": rows,
        "total": len(rows),
    }


@router.get("/confidential/events")
async def confidential_events(request: Request, ctx: AppContext = Depends(get_ctx)) -> StreamingResponse:
    _require_confidential_access(request, ctx)
    sub = ctx.bus.subscribe(allow_confidential=True)
    heartbeat = float(getattr(request.app.state, "heartbeat_sec", HEARTBEAT_SEC))

    async def stream() -> AsyncIterator[str]:
        try:
            yield ": connected-confidential\n\n"
            yield sse_format("hello", {
                "server_time": iso(ctx.now(), ctx.tz),
                "mode": ctx.mode(),
                "confidential": 1,
                "watermark": CONFIDENTIAL_WATERMARK,
            })
            while True:
                ev = await sub.get(timeout=heartbeat)
                if await request.is_disconnected():
                    break
                if ev is None:
                    yield sse_format("heartbeat", {"server_time": iso(ctx.now(), ctx.tz)})
                elif ev.confidential:
                    yield sse_format(ev.type, ev.data)
        except asyncio.CancelledError:
            pass
        finally:
            sub.close()

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )
