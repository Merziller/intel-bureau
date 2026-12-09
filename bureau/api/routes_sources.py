"""情报源：平台、群白名单、导入、OneBot 实时上报。B 的函数都兜住导入失败（返回 501 + 中文说明）。"""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import secrets
import threading
from datetime import date, datetime, time as dt_time, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Request, Response

from bureau.api.deps import as_bool, get_ctx, json_body, page
from bureau.api.errors import ApiError
from bureau.api.multipart import parse_multipart
from bureau.collectors import CollectorUnavailable
from bureau.contracts import Platform
from bureau.core.app import AppContext
from bureau.core.constants import ALL_LIVE_PLATFORMS
from bureau.core.dto import group_dto
from bureau.core.platforms import check_health, create_collector, platform_dto, save_platform_config
from bureau.core.security import is_loopback
from bureau.core.timeutil import tzinfo
from bureau.pipeline.stats import clear_base_cache

router = APIRouter(prefix="/api")
MAX_IMPORT_BYTES = 50 * 1024 * 1024


def _platform(p: str) -> str:
    if p not in ALL_LIVE_PLATFORMS:
        raise ApiError(404, "unknown_platform", f"不支持的平台：{p}", "可选 wechat / qq / feishu / dingtalk / wecom")
    return p


@router.get("/platforms")
def platforms(ctx: AppContext = Depends(get_ctx)) -> list[dict[str, Any]]:
    return [platform_dto(ctx, p) for p in ALL_LIVE_PLATFORMS]


@router.put("/platforms/{platform}")
async def put_platform(platform: str, request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    _platform(platform)
    body = await json_body(request)
    try:
        save_platform_config(ctx, platform, body)
    except ValueError as exc:
        raise ApiError(400, "invalid_config", str(exc)) from None
    if ctx.config.get(f"sources.{platform}.enabled", False):
        await check_health(ctx, platform)
    dto = platform_dto(ctx, platform)
    ctx.bus.publish("platform.health", dto)
    return dto


@router.post("/platforms/{platform}/test")
async def test_platform(platform: str, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    _platform(platform)
    await check_health(ctx, platform)
    dto = platform_dto(ctx, platform)
    ctx.bus.publish("platform.health", dto)
    return dto


async def refresh_groups(ctx: AppContext, platform: str) -> dict[str, int]:
    try:
        collector = create_collector(ctx, platform)
    except CollectorUnavailable as exc:
        raise ApiError(501, "collector_unavailable", f"采集器未实现：{exc}", "可以先用「导入聊天记录文件」") from None
    try:
        groups = await asyncio.wait_for(collector.list_groups(), 60)
    except asyncio.TimeoutError:
        raise ApiError(504, "timeout", "拉取群列表超时（60 秒）", "确认对应的本地服务已启动") from None
    except Exception as exc:                                         # noqa: BLE001
        raise ApiError(502, "collector_error", f"拉取群列表失败：{exc}") from None
    finally:
        await collector.aclose()
    added = updated = 0
    for g in groups:
        if g.platform.value != platform:
            continue
        _, created = ctx.store.upsert_group(g)
        added += int(created)
        updated += int(not created)
    total = len(ctx.store.list_groups(platform=platform, is_demo=False)[0])
    return {"added": added, "updated": updated, "total": total}


@router.post("/platforms/{platform}/refresh-groups")
async def post_refresh(platform: str, ctx: AppContext = Depends(get_ctx)) -> dict[str, int]:
    return await refresh_groups(ctx, _platform(platform))


def _group_out(ctx: AppContext, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    live = [g["key"] for g in rows if not g["is_demo"]]
    demo = [g["key"] for g in rows if g["is_demo"]]
    act = ctx.store.group_activity(live, ctx.now())
    act.update(ctx.store.group_activity(demo, ctx.demo_anchor() or ctx.now()))
    return [group_dto(g, act.get(g["key"])) for g in rows]


@router.get("/groups")
def list_groups(platform: str | None = None, whitelisted: str | None = None, confidential: str | None = None,
                q: str | None = None, limit: int | None = None, offset: int | None = None,
                ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    lim, off = page(limit, offset, default=200, cap=1000)
    rows, total = ctx.store.list_groups(platform=platform or None, whitelisted=as_bool(whitelisted),
                                        confidential=as_bool(confidential), q=q or None, limit=lim, offset=off)
    return {"items": _group_out(ctx, rows), "total": total}


@router.patch("/groups/{key:path}")
async def patch_group(key: str, request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    body = await json_body(request)
    if ctx.store.get_group(key) is None:
        raise ApiError(404, "group_not_found", f"群不存在：{key}")
    if "tags" in body and not isinstance(body["tags"], list):
        raise ApiError(400, "invalid_tags", "tags 必须是字符串数组")
    try:
        g = ctx.store.update_group(key, **{k: body.get(k) for k in ("whitelisted", "weight", "alias", "tags", "confidential")})
    except (TypeError, ValueError):
        raise ApiError(400, "invalid_group", "字段格式不正确") from None
    ctx.overview_cache.clear()
    clear_base_cache()
    ctx.bus.publish("overview.dirty", {})
    return _group_out(ctx, [g])[0]  # type: ignore[list-item]


@router.post("/groups/bulk")
async def bulk_groups(request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, int]:
    body = await json_body(request)
    keys = body.get("keys")
    if not isinstance(keys, list) or not isinstance(body.get("whitelisted"), bool):
        raise ApiError(400, "invalid_request", "需要 {keys: string[], whitelisted: boolean}")
    n = ctx.store.bulk_whitelist([str(k) for k in keys], body["whitelisted"])
    ctx.overview_cache.clear()
    ctx.bus.publish("overview.dirty", {})
    return {"updated": n}


@router.post("/import")
async def import_chat(request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    body = await request.body()
    if len(body) > MAX_IMPORT_BYTES:
        raise ApiError(413, "too_large", "文件超过 50 MB")
    ctype = request.headers.get("content-type", "")
    filename: str | None = None
    if ctype.startswith("multipart/form-data"):
        fields, files = parse_multipart(ctype, body)
        if "file" in files:
            filename, content = files["file"]
        else:
            content = (fields.get("text") or "").encode("utf-8")
    elif ctype.startswith("application/x-www-form-urlencoded"):
        from urllib.parse import parse_qs

        fields = {k: v[0] for k, v in parse_qs(body.decode("utf-8", errors="replace")).items()}
        content = (fields.get("text") or "").encode("utf-8")
    else:
        try:
            fields = json.loads(body or b"{}")
        except ValueError:
            raise ApiError(400, "invalid_request", "请用 multipart/form-data 上传文件，或提交 JSON {platform, group_name, text}") from None
        content = str(fields.get("text") or "").encode("utf-8")
    platform = str(fields.get("platform") or "")
    if platform not in ALL_LIVE_PLATFORMS:
        raise ApiError(400, "invalid_platform", "platform 必须是 wechat / qq / feishu / dingtalk / wecom")
    if not content.strip():
        raise ApiError(400, "empty", "没有收到文件或文本")
    try:
        from bureau.collectors.file_import import parse_export
    except ImportError:
        raise ApiError(501, "not_implemented", "聊天记录导入模块尚未安装（bureau.collectors.file_import）",
                       "等待导入模块交付后再试") from None
    try:
        parsed = await asyncio.to_thread(parse_export, content, filename=filename, platform=Platform(platform),
                                         group_name=(fields.get("group_name") or None), tz=ctx.tz)
    except ValueError as exc:
        raise ApiError(400, "parse_failed", f"无法识别的聊天记录格式：{exc}") from None
    conf_opt = as_bool(str(fields.get("confidential"))) if fields.get("confidential") is not None else None
    g, _ = ctx.store.upsert_group(parsed.group, whitelisted=True, confidential=conf_opt)
    imported, skipped = await asyncio.to_thread(ctx.store.insert_messages, parsed.messages, source="import")
    ctx.overview_cache.clear()
    clear_base_cache()
    is_conf = 1 if g.get("confidential") else 0
    ctx.bus.publish(
        "ingest.message",
        {"platform": platform, "group_name": g["name"], "count": imported, "confidential": is_conf},
        confidential=is_conf,
    )
    ctx.bus.publish("overview.dirty", {})
    return {"group": _group_out(ctx, [g])[0], "imported": imported, "skipped": skipped, "format": parsed.format,
            "warnings": list(parsed.warnings)}


def _onebot_creds(ctx: AppContext) -> tuple[str | None, str | None]:
    secrets = ctx.config.secret("sources.qq.onebot", {}) or {}
    try:
        from bureau.integrations.onebot import onebot_credentials

        return onebot_credentials(secrets)
    except ImportError:
        return (secrets.get("report_secret") or secrets.get("secret") or None,
                secrets.get("token") or secrets.get("access_token") or None)


@router.post("/ingest/onebot")
async def ingest_onebot(request: Request, ctx: AppContext = Depends(get_ctx)) -> Response:
    client = request.client.host if request.client else None
    if not is_loopback(client):
        raise ApiError(403, "loopback_only", "实时上报只接受本机地址")
    body = await request.body()
    if len(body) > 2 * 1024 * 1024:
        raise ApiError(413, "too_large", "上报内容过大")
    try:
        from bureau.integrations.onebot import parse_onebot_event, verify_onebot_request
    except ImportError:
        raise ApiError(501, "not_implemented", "OneBot 上报解析模块尚未安装（bureau.integrations.onebot）") from None
    secret, token = _onebot_creds(ctx)
    if not verify_onebot_request(request.headers, body, secret=secret, token=token):
        raise ApiError(401, "bad_signature", "OneBot 上报签名校验失败", "检查服务端 HTTP 上报的 token 与情报局里的设置是否一致")
    try:
        event = json.loads(body or b"{}")
    except ValueError:
        raise ApiError(400, "invalid_json", "上报内容不是 JSON") from None
    msg = parse_onebot_event(event) if isinstance(event, dict) else None
    if msg is None:
        return Response(status_code=204)
    g = ctx.store.get_group(msg.group_key)
    if g is None or not g["whitelisted"]:       # 非白名单群：不落库，只记下群名方便用户加白名单
        if g is None and msg.group_name:
            from bureau.contracts import GroupInfo

            ctx.store.upsert_group(GroupInfo(platform=msg.platform, native_id=msg.group_native_id, name=msg.group_name))
        return Response(status_code=204)
    inserted, _ = ctx.store.insert_messages([msg], source="realtime")
    if inserted:
        is_conf = 1 if g.get("confidential") else 0
        data: dict[str, Any] = {"platform": msg.platform.value, "group_name": g.get("alias") or g["name"],
                                "count": inserted, "confidential": is_conf}
        if not is_conf and ctx.config.get("privacy.live_preview", False):
            data.update(sender=msg.sender_name, preview=(msg.text or "")[:30])
        ctx.bus.publish("ingest.message", data, confidential=is_conf)
    return Response(status_code=204)


# ---------------- 通用异步历史空白窗补采（不触发发报告、不动正常增量游标） ----------------

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_BACKFILL_CHUNK_SIZE = 500
_MAX_BACKFILL_DAYS = 366


def _backfill_registry(ctx: AppContext) -> tuple[threading.Lock, dict[str, dict[str, Any]], set[asyncio.Task[Any]]]:
    lock = getattr(ctx, "_backfill_lock", None)
    if lock is None:
        lock = threading.Lock()
        setattr(ctx, "_backfill_lock", lock)
    jobs = getattr(ctx, "_backfill_jobs", None)
    if jobs is None:
        jobs = {}
        setattr(ctx, "_backfill_jobs", jobs)
    tasks = getattr(ctx, "_backfill_tasks", None)
    if tasks is None:
        tasks = set()
        setattr(ctx, "_backfill_tasks", tasks)
    return lock, jobs, tasks


def _job_snapshot(job: dict[str, Any]) -> dict[str, Any]:
    snap = dict(job)
    snap["group_keys"] = list(job.get("group_keys") or [])
    snap["warnings"] = list(job.get("warnings") or [])
    snap["errors"] = list(job.get("errors") or [])
    return snap


def _parse_iso_date(raw: Any, field: str) -> date:
    s = str(raw or "").strip()
    if not _DATE_RE.match(s):
        raise ApiError(400, "invalid_date", f"{field} 必须是 YYYY-MM-DD 格式的日期")
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise ApiError(400, "invalid_date", f"{field} 不是合法的日历日期：{s}") from None


def _extract_links_for_window(ctx: AppContext, group_key: str, start_dt: datetime, end_dt: datetime) -> int:
    """在补采分片入库后自动触发链接金库 Layer 1 抽链（幂等微批，保护 120s 跨消息绑定），返回窗口内去重链接数。"""
    try:
        from bureau.pipeline import link_vault
    except ImportError:
        return 0
    fn = getattr(link_vault, "extract_links_for_message_ids", None)
    if not callable(fn):
        return 0
    from bureau.core.store.base import chunked, placeholders
    from bureau.core.timeutil import epoch

    rows = ctx.db.query(
        "SELECT id FROM messages WHERE group_key=? AND ts>=? AND ts<? ORDER BY ts ASC, id ASC",
        (group_key, epoch(start_dt), epoch(end_dt)),
    )
    mids = [int(r["id"]) for r in rows if r.get("id") is not None]
    if not mids:
        return 0
    fn(ctx.store, mids, config_dir=ctx.paths.config, batch_size=200)
    link_ids: set[int] = set()
    for part in chunked(mids, 400):
        lrows = ctx.db.query(
            f"SELECT DISTINCT link_id FROM link_mentions WHERE message_id IN ({placeholders(len(part))})",
            list(part),
        )
        link_ids.update(int(r["link_id"]) for r in lrows if r.get("link_id") is not None)
    return len(link_ids)


async def _run_backfill_window_job(
    ctx: AppContext,
    job_id: str,
    target_groups: list[dict[str, Any]],
    start_dt: datetime,
    end_dt: datetime,
    *,
    max_per_day: int = 5000,
    max_pages_per_day: int = 30,
) -> None:
    lock, jobs, _ = _backfill_registry(ctx)

    def _update(**fields: Any) -> dict[str, Any]:
        with lock:
            j = jobs[job_id]
            j.update(fields)
            return _job_snapshot(j)

    def _append_list(field: str, item: str) -> None:
        with lock:
            lst = jobs[job_id].setdefault(field, [])
            if len(lst) < 100:
                lst.append(item)

    _update(status="running", started_at=ctx.store.now_iso(), detail="正在初始化采集器并探测数据源")

    try:
        collector = create_collector(ctx, "wechat", "wechat.wda")
    except CollectorUnavailable as exc:
        _update(
            status="failed",
            error=f"微信 WDA 采集器不可用：{exc}",
            detail="请检查微信 WDA 采集器安装与配置",
            finished_at=ctx.store.now_iso(),
        )
        return
    except Exception as exc:  # noqa: BLE001
        _update(
            status="failed",
            error=f"创建微信 WDA 采集器失败：{exc}",
            detail="请核查 sources.wechat.wda 配置",
            finished_at=ctx.store.now_iso(),
        )
        return

    fetched_total = 0
    inserted_total = 0
    skipped_total = 0
    links_total = 0
    done_groups = 0
    failed_groups = 0
    total_groups = len(target_groups)

    try:
        for g in target_groups:
            is_conf = bool(int(g.get("confidential") or 0))
            safe_gname = "涉密群" if is_conf else (g.get("alias") or g.get("name") or g["key"])
            snap = _update(current_group=safe_gname, detail=f"正在补采：{safe_gname}")
            try:
                if hasattr(collector, "fetch_window_sliced"):
                    res = await collector.fetch_window_sliced(
                        g["native_id"],
                        start_dt,
                        end_dt,
                        max_per_day=max_per_day,
                        max_pages_per_day=max_pages_per_day,
                        group_name=g.get("name") or g["native_id"],
                    )
                else:
                    from bureau.contracts import GroupInfo

                    gi = GroupInfo(
                        platform=Platform.WECHAT,
                        native_id=g["native_id"],
                        name=g.get("name") or g["native_id"],
                    )
                    res = await collector.fetch_messages(gi, start_dt, end_dt, limit=max_per_day)

                msgs = list(res.messages or [])
                fetched_total += len(msgs)
                if res.warnings:
                    for w in res.warnings:
                        _append_list("warnings", f"[{safe_gname}] {w}")

                # 500 条分片写库，写完一片主动让出事件循环与 RLock，避免阻塞前台请求
                supports_ext_flag = "extract_links" in inspect.signature(ctx.store.insert_messages).parameters
                for i in range(0, len(msgs), _BACKFILL_CHUNK_SIZE):
                    part = msgs[i : i + _BACKFILL_CHUNK_SIZE]
                    if supports_ext_flag:
                        ins, skp = await asyncio.to_thread(
                            ctx.store.insert_messages, part, source="backfill", extract_links=False
                        )
                    else:
                        ins, skp = await asyncio.to_thread(ctx.store.insert_messages, part, source="backfill")
                    inserted_total += ins
                    skipped_total += skp
                    await asyncio.sleep(0.01)

                # 自动触发 link_vault 抽链（绝不触发发报告、绝不改动正常增量游标 cursors）
                extracted = await asyncio.to_thread(_extract_links_for_window, ctx, g["key"], start_dt, end_dt)
                links_total += extracted
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                failed_groups += 1
                _append_list("errors", f"[{safe_gname}] {exc}")
            finally:
                done_groups += 1
                progress = min(99, int((done_groups / max(1, total_groups)) * 100))
                snap = _update(
                    groups_done=done_groups,
                    failed_groups=failed_groups,
                    messages_fetched=fetched_total,
                    messages_inserted=inserted_total,
                    messages_skipped=skipped_total,
                    links_extracted=links_total,
                    progress=progress,
                )
                ctx.bus.publish(
                    "sources.backfill",
                    {
                        "job_id": job_id,
                        "status": snap["status"],
                        "groups_done": done_groups,
                        "groups_total": total_groups,
                        "messages_fetched": fetched_total,
                        "messages_inserted": inserted_total,
                        "links_extracted": links_total,
                        "progress": progress,
                    },
                    confidential=1 if is_conf else 0,
                )

        with lock:
            cur_errors = list(jobs[job_id].get("errors") or [])
        if total_groups > 0 and failed_groups >= total_groups:
            final_status = "failed"
            final_error = cur_errors[0] if cur_errors else "全部目标群补采失败"
            final_detail = f"补采失败：{final_error}"
        else:
            final_status = "done"
            final_error = None
            final_detail = f"补采完成：{done_groups}/{total_groups} 群，拉取 {fetched_total} 条，新入库 {inserted_total} 条，抽链 {links_total} 条"

        final_snap = _update(
            status=final_status,
            error=final_error,
            detail=final_detail,
            current_group=None,
            days_done=snap.get("days_total", 0),
            progress=100,
            finished_at=ctx.store.now_iso(),
        )
        ctx.overview_cache.clear()
        clear_base_cache()
        ctx.bus.publish(
            "sources.backfill",
            {
                "job_id": job_id,
                "status": final_snap["status"],
                "groups_done": final_snap["groups_done"],
                "groups_total": final_snap["groups_total"],
                "messages_fetched": final_snap["messages_fetched"],
                "messages_inserted": final_snap["messages_inserted"],
                "links_extracted": final_snap["links_extracted"],
                "progress": 100,
                "detail": final_detail,
            },
        )
        ctx.bus.publish("overview.dirty", {})
        if final_status == "done" and links_total > 0:
            try:
                from bureau.research.link_enricher import schedule_lightweight_l1_enrich

                schedule_lightweight_l1_enrich(ctx, reason="window_backfill")
            except Exception:  # noqa: BLE001
                pass
    except asyncio.CancelledError:
        _update(
            status="failed",
            error="补采任务已取消",
            detail="服务关闭或任务被取消",
            current_group=None,
            finished_at=ctx.store.now_iso(),
        )
        raise
    finally:
        try:
            await collector.aclose()
        except Exception:  # noqa: BLE001
            pass


@router.post("/sources/backfill-window", status_code=202)
async def start_backfill_window(request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    """发起通用异步历史时间窗补采（不写死个人日期、不触发报告、不修改正常增量游标）。"""
    body = await json_body(request)
    source_type = str(body.get("source_type") or "wechat.wda").strip()
    if source_type != "wechat.wda":
        raise ApiError(400, "unsupported_source_type", f"暂不支持的历史补采源：{source_type}", "当前仅支持 wechat.wda")

    start_d = _parse_iso_date(body.get("start_date"), "start_date")
    end_d = _parse_iso_date(body.get("end_date"), "end_date")
    if start_d > end_d:
        raise ApiError(400, "invalid_date_range", "start_date 不能晚于 end_date")
    days_total = (end_d - start_d).days + 1
    if days_total > _MAX_BACKFILL_DAYS:
        raise ApiError(400, "window_too_large", f"单次补采跨度不能超过 {_MAX_BACKFILL_DAYS} 天")

    raw_keys = body.get("group_keys")
    group_keys: list[str] | None = None
    if raw_keys is not None:
        if not isinstance(raw_keys, list):
            raise ApiError(400, "invalid_group_keys", "group_keys 必须是字符串数组")
        group_keys = [str(k).strip() for k in raw_keys if str(k).strip()]

    max_per_day_raw = body.get("max_per_day", 5000)
    max_pages_raw = body.get("max_pages_per_day", 30)
    if isinstance(max_per_day_raw, bool) or isinstance(max_pages_raw, bool):
        raise ApiError(400, "invalid_request", "max_per_day 和 max_pages_per_day 必须是正整数")
    try:
        max_per_day = max(1, min(int(max_per_day_raw), 20000))
        max_pages_per_day = max(1, min(int(max_pages_raw), 200))
    except (TypeError, ValueError):
        raise ApiError(400, "invalid_request", "max_per_day 和 max_pages_per_day 必须是整数") from None

    target_groups = ctx.store.whitelisted_groups(
        platforms=["wechat"],
        keys=group_keys if group_keys else None,
        is_demo=False,
    )
    if not target_groups:
        raise ApiError(400, "no_target_groups", "未找到可补采的白名单微信群", "请先在「情报源」中将微信群加入白名单")

    zone = tzinfo(ctx.tz)
    start_dt = datetime.combine(start_d, dt_time.min, tzinfo=zone)
    end_dt = datetime.combine(end_d + timedelta(days=1), dt_time.min, tzinfo=zone)

    job_id = f"bf_{secrets.token_hex(6)}"
    job: dict[str, Any] = {
        "ok": True,
        "job_id": job_id,
        "source_type": source_type,
        "start_date": start_d.isoformat(),
        "end_date": end_d.isoformat(),
        "group_keys": [g["key"] for g in target_groups],
        "status": "queued",
        "progress": 0,
        "current_date": None,
        "current_group": None,
        "days_done": 0,
        "days_total": days_total,
        "groups_done": 0,
        "groups_total": len(target_groups),
        "failed_groups": 0,
        "messages_fetched": 0,
        "messages_inserted": 0,
        "messages_skipped": 0,
        "links_extracted": 0,
        "warnings": [],
        "errors": [],
        "cursor_untouched": True,
        "report_triggered": False,
        "error": None,
        "detail": "补采任务已入队，等待后台执行",
        "created_at": ctx.store.now_iso(),
        "started_at": None,
        "finished_at": None,
    }
    lock, jobs, tasks = _backfill_registry(ctx)
    with lock:
        jobs[job_id] = job
        snap = _job_snapshot(job)

    task = asyncio.create_task(
        _run_backfill_window_job(
            ctx,
            job_id,
            target_groups,
            start_dt,
            end_dt,
            max_per_day=max_per_day,
            max_pages_per_day=max_pages_per_day,
        ),
        name=f"backfill-{job_id}",
    )
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return snap


@router.get("/sources/backfill-window/{job_id}")
def get_backfill_window_status(job_id: str, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    """查询异步历史空白窗补采任务进度。"""
    lock, jobs, _ = _backfill_registry(ctx)
    with lock:
        job = jobs.get(job_id)
        if job is None:
            raise ApiError(404, "job_not_found", f"补采任务不存在：{job_id}")
        return _job_snapshot(job)
