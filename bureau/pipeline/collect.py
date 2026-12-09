"""阶段 1 collect：按任务的平台与群范围调用采集器（每平台 1~2 并发），再合并实时上报已入库的消息。"""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import timedelta
from typing import Any

from bureau.collectors import CollectorUnavailable, create_collector
from bureau.collectors.base import CollectorContext
from bureau.contracts import GroupInfo, PLATFORM_LABELS, Platform
from bureau.core.platforms import create_collector as create_platform_collector
from bureau.core.timeutil import ensure_aware, from_epoch, iso, parse_iso
from bureau.pipeline.models import RunContext, StageResult, StopPipeline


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
    store.touch_group_collected(g["key"], store.now_iso())
    is_conf = bool(int(g.get("confidential") or 0))
    if not res.complete or res.warnings:
        rc.log.warn("SCOUT", f"群「{g['name']}」只拿到部分消息：{'；'.join(res.warnings) or '达到上限'}", "collect",
                    confidential=is_conf)
    return inserted


async def _collect_platform(rc: RunContext, platform: str, groups: list[dict[str, Any]], collector: Any) -> dict[str, Any]:
    sem = asyncio.Semaphore(max(1, min(2, int(rc.cfg("sources.collect.concurrency_per_platform", 2)))))
    out: dict[str, Any] = {
        "platform": platform, "inserted": 0, "failed": 0, "total": len(groups),
        "pub_failed": 0, "conf_failed": 0,
    }

    async def one(g: dict[str, Any]) -> None:
        is_conf = bool(int(g.get("confidential") or 0))
        try:
            out["inserted"] += await _fetch_group(rc, collector, g, sem)
            rc.log.info("SCOUT", f"已采集群「{g['name']}」", "collect", confidential=is_conf)
        except Exception as exc:                                     # noqa: BLE001  单群失败不中断
            out["failed"] += 1
            if is_conf:
                out["conf_failed"] += 1
            else:
                out["pub_failed"] += 1
            rc.failed_groups.append(g["key"])
            rc.log.warn("SCOUT", f"群「{g['name']}」采集失败：{exc}", "collect", confidential=is_conf)

    try:
        await asyncio.gather(*(one(g) for g in groups))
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
    metrics: dict[str, Any] = {"groups": len(groups), "messages": len(rc.raw), "inserted": inserted,
                               "failed_groups": len(rc.failed_groups)}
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
