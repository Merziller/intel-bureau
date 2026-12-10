"""运行窗口：
- since_last 取 max(同 schedule_id 上次终点, 覆盖当前 active_plats 的最近任意非 demo/非 dry_run 全量运行终点)；
- 定时任务强制 24h 软上限（防止跨日 48h 消息雪崩），仅显式 catchup 补跑放宽至 max_lookback_hours=72；
- fixed_hours 按指定固定小时数运行。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from bureau.core.constants import ALL_LIVE_PLATFORMS
from bureau.core.timeutil import parse_iso


def _active_platforms(app: Any) -> set[str]:
    """当前实际需要覆盖的真实平台集合（已启用采集器 ∪ 有非演示活跃白名单群的平台）。"""
    plats = {p for p in ALL_LIVE_PLATFORMS if app.config.get(f"sources.{p}.enabled", False)}
    for g in app.store.whitelisted_groups(is_demo=False):
        if g.get("platform"):
            plats.add(str(g["platform"]))
    return plats


def compute_window(app: Any, *, demo: bool, window_mode: str = "since_last", window_hours: int | None = None,
                   schedule_id: str | None = None, platforms: list[str] | None = None,
                   group_keys: list[str] | None = None, now: datetime | None = None,
                   trigger: str = "manual") -> tuple[datetime, datetime]:
    if demo:
        anchor = app.demo_anchor()
        end = anchor or (now or app.now()).replace(minute=0, second=0, microsecond=0)
        return end - timedelta(hours=int(window_hours or 24)), end
    end = (now or app.now()).replace(second=0, microsecond=0)
    max_back = int(app.config.get("sources.collect.max_lookback_hours", 72) or 72)
    soft_cap = int(app.config.get("sources.collect.schedule_soft_max_hours", 24) or 24)
    # 定时任务按 window_mode；临时运行指定了 window_hours 就按固定小时数
    fixed = bool(window_hours) and (window_mode == "fixed_hours" or schedule_id is None)
    if fixed:
        hours = min(int(window_hours or 24), 24 * 31)
        return end - timedelta(hours=hours), end
    active_plats = _active_platforms(app)
    candidates: list[datetime] = []
    if schedule_id is not None:
        same_sched = parse_iso(
            app.store.last_success_window_end(
                schedule_id=schedule_id,
                platforms=platforms,
                group_keys=group_keys,
                active_platforms=active_plats,
            ),
            app.tz,
        )
        if same_sched is not None:
            candidates.append(same_sched)
        # 覆盖当前 active_plats 的最近任意非 demo / 非 dry_run 全量运行终点（含手动运行）
        any_full = parse_iso(
            app.store.last_success_window_end(
                schedule_id=None,
                platforms=platforms,
                group_keys=group_keys,
                active_platforms=active_plats,
                include_fixed=True,
            ),
            app.tz,
        )
        if any_full is not None:
            candidates.append(any_full)
    else:
        last_global = parse_iso(
            app.store.last_success_window_end(
                platforms=platforms,
                group_keys=group_keys,
                active_platforms=active_plats,
            ),
            app.tz,
        )
        if last_global is not None:
            candidates.append(last_global)
        else:
            # 从未跑过 since_last 时，衔接最近一次覆盖全部活跃平台的手动全量运行终点，防止首次点击 since_last 重抓 72h
            last_fixed = parse_iso(
                app.store.last_success_window_end(
                    platforms=platforms,
                    group_keys=group_keys,
                    active_platforms=active_plats,
                    include_fixed=True,
                ),
                app.tz,
            )
            if last_fixed is not None:
                candidates.append(last_fixed)
    # 防异常未来时间戳污染水位线
    valid_cands = [dt for dt in candidates if dt <= end]
    last = max(valid_cands) if valid_cands else (max(candidates) if candidates else None)

    is_scheduled = (schedule_id is not None) or (trigger == "schedule")
    is_catchup = (trigger == "catchup")
    lookback_cap = max_back if (is_catchup or not is_scheduled) else min(max_back, max(1, soft_cap))

    if last is None:
        first_h = int(app.config.get("sources.collect.first_run_hours", 24) or 24)
        start = end - timedelta(hours=min(first_h, lookback_cap) if is_scheduled and not is_catchup else first_h)
    else:
        start = max(last, end - timedelta(hours=lookback_cap))
    if end - start < timedelta(hours=1):          # 两次运行挨得太近时至少看 1 小时
        start = end - timedelta(hours=1)
    return start, end
