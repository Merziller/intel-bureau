"""阶段 1 collect：按任务的平台与群范围调用采集器（每平台 1~2 并发），再合并实时上报已入库的消息。"""

from __future__ import annotations

import asyncio
import re
from collections import Counter
from datetime import timedelta
from typing import Any

from bureau.collectors import CollectorUnavailable, create_collector
from bureau.collectors.base import CollectorContext
from bureau.contracts import GroupInfo, PLATFORM_LABELS, Platform
from bureau.core.platforms import create_collector as create_platform_collector
from bureau.core.timeutil import ensure_aware, from_epoch, iso, parse_iso
from bureau.pipeline.models import RunContext, StageResult, StopPipeline

# 临时网络/服务端抖动特征：出现时严禁误判为永久退群
_TRANSIENT_ERR_RE = re.compile(
    r"(?:timeout|timed\s*out|rate\s*limit|too\s*many\s*requests|connection\s*(?:reset|refused|aborted|closed)|"
    r"temporar(?:y|ily)|unavailable|bad\s*gateway|gateway\s*timeout|service\s*unavailable|"
    r"\b(?:429|500|502|503|504)\b|超时|连不上|网络错误|连接失败|限流|频控|稍后重试|令牌过期|token\s*expired|unauthorized|\b401\b)",
    re.I,
)
# 永久退群 / 群已解散 / 无群成员权限错误特征（严禁裸匹配 403/404，防止误伤 "404 bytes read" 等非状态码文本）
_PERMANENT_ERR_RE = re.compile(
    r"(?:chat_not_found|not_in_chat|not\s+in\s+chat|bot\s+is\s+not\s+in|user\s+is\s+not\s+in|"
    r"chat[_\s-]*dissolved|group[_\s-]*dissolved|no\s+permission|permission\s+denied|forbidden|"
    r"access\s+denied|member\s+not\s+found|invalid\s+chat[_\s-]*id|"
    r"code[\s=:]*(?:230002|230013|230027|230006)\b|"
    r"(?:http(?:s)?(?:\s+status)?[\s/:=]+|status(?:[_\s-]*code)?[\s=:]+)(?:403|404)\b|"
    r"\b(?:403\s+forbidden|404\s+not\s+found)\b|"
    r"不在群|已退群|已解散|群不存在|找不到该群|无权访问|无权限|非群成员|机器人不在群)",
    re.I,
)


def is_permanent_group_error(exc_or_msg: Any) -> bool:
    """区分临时网络抖动与永久退群/无权限错误（chat_not_found / not_in_chat / 403 / 404）。"""
    text = str(exc_or_msg or "").strip()
    if not text:
        return False
    if _TRANSIENT_ERR_RE.search(text):
        return False
    return bool(_PERMANENT_ERR_RE.search(text))


def _info(g: dict[str, Any]) -> GroupInfo:
    return GroupInfo(platform=Platform(g["platform"]), native_id=g["native_id"], name=g.get("name") or g["native_id"],
                     member_count=g.get("member_count"), extra=g.get("extra") or {})


async def _fetch_group(rc: RunContext, collector: Any, g: dict[str, Any], sem: asyncio.Semaphore) -> int:
    store = rc.app.store
    since = rc.start
    cur = store.get_cursor(g["key"])
    # 手动运行按指定窗口完整重拉（不走游标），已入库的消息靠去重跳过，同时能补上 v2 的附件取回信息
    use_cursor = bool(cur and cur.get("last_ts")) and not rc.demo and rc.trigger != "manual"
    if use_cursor:
        last = parse_iso(cur["last_ts"], rc.tz)
        if last and rc.start < last < rc.end:
            since = max(rc.start, last - timedelta(minutes=5))       # 留 5 分钟重叠，靠去重兜底
    async with sem:
        res = await collector.fetch_messages(_info(g), since, rc.end,
                                             cursor=(cur or {}).get("collector_cursor") if use_cursor else None,
                                             limit=int(rc.cfg("sources.collect.per_group_limit", 5000)))
    inserted, _ = await asyncio.to_thread(store.insert_messages, res.messages, source="collect")
    last_msg = res.messages[-1] if res.messages else None
    # 仅真实、非预览、非手动触发且完整拉取时按不倒退原则推进增量游标：
    # 手动运行 / dry_run / 拉取截断（complete=False）绝不覆写正常增量游标，防止后续定时任务漏采
    if not rc.demo and not rc.dry_run and rc.trigger != "manual" and res.complete:
        old_last = parse_iso((cur or {}).get("last_ts"), rc.tz)
        end_aware = ensure_aware(rc.end, rc.tz)
        if old_last is None or end_aware >= old_last:
            store.set_cursor(
                g["key"],
                last_ts=iso(end_aware, rc.tz),
                last_native_id=last_msg.native_id if last_msg else None,
                collector_cursor=res.next_cursor,
            )
    if not rc.dry_run:
        store.touch_group_collected(g["key"], store.now_iso())
    is_conf = bool(int(g.get("confidential") or 0))
    if not res.complete or res.warnings:
        rc.log.warn("SCOUT", f"群「{g['name']}」只拿到部分消息：{'；'.join(res.warnings) or '达到上限'}", "collect",
                    confidential=is_conf)
    return inserted


async def _collect_platform(rc: RunContext, platform: str, groups: list[dict[str, Any]], collector: Any) -> dict[str, Any]:
    sem = asyncio.Semaphore(max(1, min(2, int(rc.cfg("sources.collect.concurrency_per_platform", 2)))))
    perm_threshold = max(1, int(rc.cfg("sources.collect.stale_archive_failures", 2) or 2))
    out: dict[str, Any] = {
        "platform": platform, "inserted": 0, "failed": 0, "total": len(groups),
        "pub_failed": 0, "conf_failed": 0, "stale_archived": [],
    }

    perm_candidates: list[tuple[dict[str, Any], Exception]] = []

    def _record_failed(g: dict[str, Any]) -> None:
        is_conf = bool(int(g.get("confidential") or 0))
        out["failed"] += 1
        if is_conf:
            out["conf_failed"] += 1
        else:
            out["pub_failed"] += 1
        rc.failed_groups.append(g["key"])

    async def one(g: dict[str, Any]) -> None:
        is_conf = bool(int(g.get("confidential") or 0))
        try:
            out["inserted"] += await _fetch_group(rc, collector, g, sem)
            if not rc.demo and not rc.dry_run:
                rc.app.store.reset_group_permanent_failure(g["key"])
            rc.log.info("SCOUT", f"已采集群「{g['name']}」", "collect", confidential=is_conf)
        except Exception as exc:                                     # noqa: BLE001  单群失败不中断
            if not rc.demo and not rc.dry_run and is_permanent_group_error(exc):
                perm_candidates.append((g, exc))
                return
            rc.log.warn("SCOUT", f"群「{g['name']}」采集失败：{exc}", "collect", confidential=is_conf)
            _record_failed(g)

    try:
        await asyncio.gather(*(one(g) for g in groups))
        if perm_candidates:
            # 同平台单轮大面积报错（>=3 群，或 >=3 群场景占比 >=50%，或 2 群全挂）视为适配器/鉴权故障，禁止批量误踢群
            is_adapter_outage = (
                len(perm_candidates) >= 3
                or (len(groups) >= 3 and len(perm_candidates) / len(groups) >= 0.5)
                or (len(groups) >= 2 and len(perm_candidates) == len(groups))
            )
            if is_adapter_outage:
                all_conf = all(int(g.get("confidential") or 0) for g, _ in perm_candidates)
                warn_msg = (
                    f"平台 {_platform_label(platform)} 本轮有 {len(perm_candidates)}/{len(groups)} 个群同时报权限/找不到错误，"
                    "疑似适配器或令牌故障，已跳过自动退群归档保护"
                )
                rc.log.warn("SCOUT", warn_msg, "collect", confidential=all_conf)
                if not all_conf:
                    rc.collect_notices.append(warn_msg)
                for g, exc in perm_candidates:
                    is_conf = bool(int(g.get("confidential") or 0))
                    rc.log.warn("SCOUT", f"群「{g['name']}」采集失败（适配器故障保护，不累计退群）：{exc}", "collect", confidential=is_conf)
                    _record_failed(g)
            else:
                for g, exc in perm_candidates:
                    is_conf = bool(int(g.get("confidential") or 0))
                    res = rc.app.store.record_group_permanent_failure(g["key"], str(exc), threshold=perm_threshold)
                    if res.get("archived"):
                        out["stale_archived"].append(g["key"])
                        note = (
                            f"群「{g['name']}」连续 {res['count']} 次永久失效（已退群/无权限：{exc}），"
                            "已自动标为 stale_archived 并移出每日活跃采集"
                        )
                        rc.log.warn("SCOUT", note, "collect", confidential=is_conf)
                        if not is_conf:
                            rc.collect_notices.append(note)
                        continue
                    rc.log.warn(
                        "SCOUT",
                        f"群「{g['name']}」疑似永久失效（第 {res['count']}/{perm_threshold} 次，下次仍失败将自动归档）：{exc}",
                        "collect",
                        confidential=is_conf,
                    )
                    _record_failed(g)
        notice = getattr(collector, "fallback_notice", None)
        if notice:
            out["notice"] = str(notice)
            all_conf = bool(groups) and all(int(g.get("confidential") or 0) for g in groups)
            if not all_conf:
                rc.collect_notices.append(str(notice))
            rc.log.warn("SCOUT", str(notice), "collect", confidential=all_conf)
    finally:
        try:
            await collector.aclose()
        except Exception:                                            # noqa: BLE001
            pass
    return out


async def _demo_groups(rc: RunContext) -> tuple[list[dict[str, Any]], Any]:
    from bureau.demo import current_anchor, current_scale, seed_demo

    app = rc.app
    if current_anchor(app) is None:
        rc.log.info("SCOUT", "还没有演示数据，先生成 9 个群 × 7 天的合成消息", "collect")
        await asyncio.to_thread(seed_demo, app, reset=False)
    settings = {"anchor": app.store.kv_get("demo.anchor"), "scale": current_scale(app),
                "media_dir": str(app.paths.demo_media)}
    collector = create_collector("demo.synthetic", CollectorContext(platform=Platform.DEMO, settings=settings,
                                                                    secrets={}, data_dir=app.paths.data, tz=app.tz))
    for gi in await collector.list_groups():
        existing = app.store.get_group(gi.key)
        app.store.upsert_group(gi, is_demo=True, whitelisted=True if existing is None else None)
    groups = app.store.whitelisted_groups(platforms=rc.platforms or None, keys=rc.group_keys or None, is_demo=True)
    return groups, collector


def _platform_label(platform: str) -> str:
    try:
        return PLATFORM_LABELS[Platform(platform)]
    except ValueError:
        return platform


async def run(rc: RunContext) -> StageResult:
    app = rc.app
    per_platform: Counter[str] = Counter()
    pub_per_platform: Counter[str] = Counter()
    conf_per_platform: Counter[str] = Counter()
    unavailable: list[str] = []
    enabled_platforms: list[str] = []
    plat_res: dict[str, dict[str, Any]] = {}
    inserted = 0
    if rc.demo:
        groups, collector = await _demo_groups(rc)
        by_p: dict[str, list[dict[str, Any]]] = {}
        for g in groups:
            by_p.setdefault(g["platform"], []).append(g)
        results = await asyncio.gather(*(_collect_platform(rc, p, gs, collector) for p, gs in by_p.items()))
        inserted = sum(r["inserted"] for r in results)
        for r in results:
            plat_res[r["platform"]] = r
    else:
        groups = app.store.whitelisted_groups(platforms=rc.platforms or None, keys=rc.group_keys or None, is_demo=False)
        tasks = []
        by_p = {}
        for g in groups:
            by_p.setdefault(g["platform"], []).append(g)
        for p, gs in by_p.items():
            if not app.config.get(f"sources.{p}.enabled", False):
                rc.log.info("SCOUT", f"{p} 采集未启用，只使用已入库的消息（导入 / 实时上报）", "collect")
                continue
            enabled_platforms.append(p)
            adapter = app.config.get(f"sources.{p}.adapter")
            try:
                collector = create_platform_collector(app, p, adapter)
            except CollectorUnavailable as exc:
                unavailable.append(p)
                rc.log.warn("SCOUT", f"{exc}；该平台只使用已入库的消息", "collect")
                continue
            if (
                p == "wechat"
                and getattr(collector, "auto_stop_after_collect", False)
                and rc.v2.get("_runner_manages_wda_cleanup")
                and rc.cfg("media.enabled", True)
                and hasattr(collector, "finalize_deferred_stop")
            ):
                # 完整流水线的 compose 阶段仍需经 WDA 取回微信图片/视频，由 PipelineRunner 在 compose 后或 finally 统一回收
                collector.defer_auto_stop = True
                rc.v2["_deferred_wda_collector"] = collector
            tasks.append(_collect_platform(rc, p, gs, collector))
        results = await asyncio.gather(*tasks)
        inserted = sum(r["inserted"] for r in results)
        for r in results:
            plat_res[r["platform"]] = r
    rc.groups = groups
    keys = [g["key"] for g in groups]
    rc.raw = await asyncio.to_thread(app.store.messages_in_window, keys, rc.start, rc.end)
    for m in rc.raw:
        per_platform[m["platform"]] += 1
        if int(m.get("confidential") or 0):
            conf_per_platform[m["platform"]] += 1
        else:
            pub_per_platform[m["platform"]] += 1
    stale_archived_all = [k for r in plat_res.values() for k in (r.get("stale_archived") or [])]
    if stale_archived_all:
        rc.v2["stale_archived_groups"] = stale_archived_all
    metrics: dict[str, Any] = {"groups": len(groups), "messages": len(rc.raw), "inserted": inserted,
                               "failed_groups": len(rc.failed_groups),
                               "stale_archived": len(stale_archived_all)}
    for p, n in per_platform.items():
        metrics[f"msgs_{p}"] = n
    if unavailable:
        metrics["unavailable"] = ",".join(unavailable)
    # 实态健康防静默：按密级严格隔离。仅公开群（confidential=0）的采集异常写入公开推送摘要；
    # 涉密群（confidential=1）仅写涉密日志（闸 1），绝不向公开渠道泄漏涉密群数量或活跃时间。
    if not rc.demo:
        for p in enabled_platforms:
            gs = by_p.get(p) or []
            if not gs:
                continue
            pub_gs = [g for g in gs if not int(g.get("confidential") or 0)]
            conf_gs = [g for g in gs if int(g.get("confidential") or 0)]
            label = _platform_label(p)
            pr = plat_res.get(p) or {}
            if pub_gs:
                if p in unavailable:
                    msg = f"{label}采集器不可用，本轮未能拉取新消息"
                    rc.collect_warnings.append(msg)
                else:
                    pub_failed = int(pr.get("pub_failed") or 0)
                    pub_msgs = pub_per_platform.get(p, 0)
                    if pub_failed >= len(pub_gs):
                        msg = f"{label}全部 {len(pub_gs)} 个白名单群均采集失败，本轮未拉到{label}新消息（请核查{label}情报源）"
                        rc.log.warn("SCOUT", msg, "collect")
                        rc.collect_warnings.append(msg)
                    elif pub_msgs == 0 and pub_failed > 0:
                        msg = f"{label} {pub_failed}/{len(pub_gs)} 个白名单群采集失败，且本窗口内未采到{label}消息（请核查{label}情报源）"
                        rc.log.warn("SCOUT", msg, "collect")
                        rc.collect_warnings.append(msg)
                    elif pub_msgs == 0:
                        prev_ts = await asyncio.to_thread(app.store.latest_message_ts, [g["key"] for g in pub_gs])
                        if prev_ts is not None:
                            prev_dt = from_epoch(prev_ts, rc.tz).strftime("%m-%d %H:%M")
                            msg = f"{label} {len(pub_gs)} 个白名单群在本窗口内采集到 0 条消息（最近入库在 {prev_dt}），请核查{label}情报源"
                            rc.log.warn("SCOUT", msg, "collect")
                            rc.collect_warnings.append(msg)
            if conf_gs and p not in unavailable:
                conf_failed = int(pr.get("conf_failed") or 0)
                conf_msgs = conf_per_platform.get(p, 0)
                if conf_failed >= len(conf_gs):
                    rc.log.warn("SCOUT", f"{label}全部 {len(conf_gs)} 个涉密群均采集失败，本轮未拉到涉密新消息", "collect",
                                confidential=True)
                elif conf_msgs == 0 and conf_failed > 0:
                    rc.log.warn("SCOUT", f"{label} {conf_failed}/{len(conf_gs)} 个涉密群采集失败，且本窗口内未采到涉密消息", "collect",
                                confidential=True)
    if rc.collect_warnings:
        metrics["collect_warnings"] = len(rc.collect_warnings)
    rc.totals["messages_raw"] = len(rc.raw)
    pub_parts = [
        f"{_platform_label(p)} {pub_per_platform.get(p, 0):,} 条/{len(pub_gs)} 群"
        for p, gs in by_p.items()
        if (pub_gs := [g for g in gs if not int(g.get("confidential") or 0)])
    ]
    detail_part = f"；{'，'.join(pub_parts)}" if pub_parts else ""
    rc.log.info("SCOUT", f"采集完成：{len(groups)} 个群，窗口内 {len(rc.raw):,} 条消息（新入库 {inserted:,} 条{detail_part}）", "collect")
    if not groups:
        raise StopPipeline("没有白名单群；请先在「情报源」页面把群加入白名单，或运行演示模式")
    if not rc.raw:
        raise StopPipeline("窗口内没有消息")
    return StageResult(metrics=metrics, message=f"{len(groups)} 个群 · {len(rc.raw):,} 条")


async def prune_stale_whitelisted_groups(
    app: Any,
    *,
    platform: str | None = None,
    probe: bool = False,
    name_suffix: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """可复用工具函数：扫描并清理白名单内已永久失效的旧群（标 stale_archived 移出活跃采集，保留全部历史消息）。

    - probe=True：调用对应平台采集器 list_groups() 比对当前真实可访问群集合，不在其中的白名单群判定为已退群/失效；
      若平台不支持 list_groups 或仅需清理已累计永久失败/指定后缀失效群，也兼容处理；
    - name_suffix：可选过滤后缀（仅处理名称以该后缀结尾且不可访问/已失效的群）；
    - dry_run=True：仅审计返回清单，不修改数据库。
    """
    plats = [platform] if platform else None
    groups = app.store.whitelisted_groups(platforms=plats, is_demo=False, include_stale=True)
    candidates: list[dict[str, Any]] = []
    probe_errors: dict[str, str] = {}
    live_native_by_plat: dict[str, set[str]] = {}

    if probe:
        by_p: dict[str, list[dict[str, Any]]] = {}
        for g in groups:
            by_p.setdefault(g["platform"], []).append(g)
        for p in by_p:
            try:
                collector = create_platform_collector(app, p)
                try:
                    live_gs = await asyncio.wait_for(collector.list_groups(), 60.0)
                    if not live_gs:
                        probe_errors[p] = "list_groups 返回空列表（疑似平台鉴权失效或异常，已跳过该平台退群清理）"
                    else:
                        live_native_by_plat[p] = {gi.native_id for gi in live_gs}
                finally:
                    await collector.aclose()
            except Exception as exc:  # noqa: BLE001
                probe_errors[p] = str(exc)

    for g in groups:
        gname = str(g.get("name") or "")
        if name_suffix and not gname.endswith(name_suffix):
            continue
        reason = ""
        if g.get("stale_archived"):
            reason = str((g.get("extra") or {}).get("stale_reason") or "already_stale_archived")
        elif int(g.get("permanent_fail_count") or 0) >= 2:
            reason = str((g.get("extra") or {}).get("last_perm_error") or "permanent_failures>=2")
        elif probe and g["platform"] in live_native_by_plat and g["native_id"] not in live_native_by_plat[g["platform"]]:
            reason = "not_in_live_chat_list"
        if reason:
            candidates.append({
                "key": g["key"],
                "platform": g["platform"],
                "native_id": g["native_id"],
                "name": gname,
                "reason": reason,
            })

    archived = 0
    if not dry_run and candidates:
        archived = app.store.archive_stale_groups(
            [c["key"] for c in candidates],
            reason="prune_stale_whitelisted_groups",
        )
    return {
        "dry_run": bool(dry_run),
        "checked": len(groups),
        "matched": len(candidates),
        "archived": archived,
        "candidates": candidates,
        "probe_errors": probe_errors,
    }
