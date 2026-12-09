"""群游标保护（手动运行 / dry_run / 截断 / 不倒退 / 清空分页游标）与 since_last 窗口隔离回归测试。"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from bureau.api import create_app
from bureau.contracts import FetchResult, GroupInfo, MessageKind, Platform, RawMessage
from bureau.core.logging import RunLogger
from bureau.core.timeutil import iso
from bureau.pipeline import collect
from bureau.pipeline.collect import _fetch_group
from bureau.pipeline.models import RunContext
from bureau.pipeline.runner import RunRequest
from bureau.pipeline.window import compute_window

TZ = ZoneInfo("Asia/Shanghai")


def _raw(platform: Platform, gid: str, gname: str, nid: str, sent_at: datetime, text: str) -> RawMessage:
    return RawMessage(
        platform=platform,
        group_native_id=gid,
        group_name=gname,
        native_id=nid,
        sender_id=f"u_{nid}",
        sender_name=f"成员{nid}",
        sent_at=sent_at,
        kind=MessageKind.TEXT,
        text=text,
    )


class _RecordingCollector:
    def __init__(
        self,
        *,
        messages_by_group: dict[str, list[RawMessage]] | None = None,
        complete: bool = True,
        next_cursor: str | None = None,
    ) -> None:
        self._msgs = messages_by_group or {}
        self._complete = complete
        self._next_cursor = next_cursor
        self.calls: list[dict[str, object]] = []

    async def fetch_messages(
        self,
        group: GroupInfo,
        since: datetime,
        until: datetime,
        *,
        cursor: str | None = None,
        limit: int = 5000,
    ) -> FetchResult:
        self.calls.append({
            "group": group.key,
            "since": since,
            "until": until,
            "cursor": cursor,
            "limit": limit,
        })
        msgs = [m for m in self._msgs.get(group.native_id, []) if since <= m.sent_at < until]
        return FetchResult(
            messages=msgs,
            complete=self._complete,
            warnings=[] if self._complete else ["达到单群消息上限"],
            next_cursor=self._next_cursor,
        )

    async def aclose(self) -> None:
        return None


def _make_rc(
    app,
    *,
    run_id: str,
    trigger: str,
    dry_run: bool,
    start: datetime,
    end: datetime,
    demo: bool = False,
) -> RunContext:
    return RunContext(
        app=app,
        run_id=run_id,
        trigger=trigger,
        schedule_id=None if trigger == "manual" else "sch_morning",
        dry_run=dry_run,
        demo=demo,
        start=start,
        end=end,
        platforms=[],
        group_keys=[],
        channel_ids=None,
        top_n=5,
        settings=app.config.settings,
        log=RunLogger(run_id, app.store, app.bus, app.tz),
    )


def test_manual_run_never_overwrites_cursor_regardless_of_dry_run(app):
    """手动运行（无论 dry_run=True 或 False）均不走游标，也绝不能覆写已有正常增量游标。"""
    g = GroupInfo(platform=Platform.WECHAT, native_id="1234500099@chatroom", name="微信补采保护群")
    app.store.upsert_group(g, whitelisted=True)
    old_ts = datetime(2026, 12, 9, 9, 0, tzinfo=TZ)
    old_ts_iso = iso(old_ts, app.tz)
    app.store.set_cursor(g.key, last_ts=old_ts_iso, last_native_id="wx_old", collector_cursor="cur_old")
    row = app.store.get_group(g.key)
    assert row is not None

    end = datetime(2026, 12, 9, 11, 0, tzinfo=TZ)
    start = end - timedelta(hours=72)
    msg = _raw(Platform.WECHAT, g.native_id, g.name, "wx_new", end - timedelta(minutes=30), "手动补采到的新消息")

    for dry_run in (True, False):
        col = _RecordingCollector(messages_by_group={g.native_id: [msg]}, complete=True, next_cursor=None)
        rc = _make_rc(app, run_id=f"run-manual-dry-{dry_run}", trigger="manual", dry_run=dry_run, start=start, end=end)
        asyncio.run(_fetch_group(rc, col, row, asyncio.Semaphore(1)))
        assert len(col.calls) == 1
        assert col.calls[0]["since"] == start
        assert col.calls[0]["cursor"] is None
        cur = app.store.get_cursor(g.key)
        assert cur is not None
        assert cur["last_ts"] == old_ts_iso
        assert cur["last_native_id"] == "wx_old"
        assert cur["collector_cursor"] == "cur_old"


def test_schedule_dry_run_and_incomplete_fetch_do_not_advance_cursor(app):
    """定时任务在 dry_run=True 或拉取截断（complete=False）时，绝不能新建或推进群游标。"""
    g_exist = GroupInfo(platform=Platform.FEISHU, native_id="oc_cursor_exist", name="已有游标飞书群")
    g_fresh = GroupInfo(platform=Platform.FEISHU, native_id="oc_cursor_fresh", name="无游标飞书群")
    app.store.upsert_group(g_exist, whitelisted=True)
    app.store.upsert_group(g_fresh, whitelisted=True)

    old_ts = datetime(2026, 12, 9, 9, 0, tzinfo=TZ)
    old_ts_iso = iso(old_ts, app.tz)
    app.store.set_cursor(g_exist.key, last_ts=old_ts_iso, last_native_id="fs_old", collector_cursor="tok_old")

    row_exist = app.store.get_group(g_exist.key)
    row_fresh = app.store.get_group(g_fresh.key)
    assert row_exist is not None and row_fresh is not None

    start = datetime(2026, 12, 9, 8, 0, tzinfo=TZ)
    end = datetime(2026, 12, 9, 11, 0, tzinfo=TZ)
    m1 = _raw(Platform.FEISHU, g_exist.native_id, g_exist.name, "fs_new_1", end - timedelta(minutes=20), "测试消息1")
    m2 = _raw(Platform.FEISHU, g_fresh.native_id, g_fresh.name, "fs_new_2", end - timedelta(minutes=20), "测试消息2")

    # 1. schedule + dry_run=True（即便 complete=True）不得推进或新建游标
    col_dry = _RecordingCollector(messages_by_group={g_exist.native_id: [m1], g_fresh.native_id: [m2]}, complete=True)
    rc_dry = _make_rc(app, run_id="run-sch-dry", trigger="schedule", dry_run=True, start=start, end=end)
    asyncio.run(_fetch_group(rc_dry, col_dry, row_exist, asyncio.Semaphore(1)))
    asyncio.run(_fetch_group(rc_dry, col_dry, row_fresh, asyncio.Semaphore(1)))
    assert app.store.get_cursor(g_exist.key)["last_ts"] == old_ts_iso
    assert app.store.get_cursor(g_exist.key)["last_native_id"] == "fs_old"
    assert app.store.get_cursor(g_exist.key)["collector_cursor"] == "tok_old"
    assert app.store.get_cursor(g_fresh.key) is None

    # 2. schedule + dry_run=False 但 complete=False（截断）不得推进或新建游标
    col_trunc = _RecordingCollector(
        messages_by_group={g_exist.native_id: [m1], g_fresh.native_id: [m2]},
        complete=False,
        next_cursor="tok_page_2",
    )
    rc_trunc = _make_rc(app, run_id="run-sch-trunc", trigger="schedule", dry_run=False, start=start, end=end)
    asyncio.run(_fetch_group(rc_trunc, col_trunc, row_exist, asyncio.Semaphore(1)))
    asyncio.run(_fetch_group(rc_trunc, col_trunc, row_fresh, asyncio.Semaphore(1)))
    cur_exist = app.store.get_cursor(g_exist.key)
    assert cur_exist["last_ts"] == old_ts_iso
    assert cur_exist["last_native_id"] == "fs_old"
    assert cur_exist["collector_cursor"] == "tok_old"
    assert app.store.get_cursor(g_fresh.key) is None


def test_schedule_complete_advances_cursor_monotonically_and_clears_stale_collector_cursor(app):
    """正式定时任务完整拉取时按不倒退原则推进游标，且 next_cursor=None 必须清空旧分页游标。"""
    g = GroupInfo(platform=Platform.FEISHU, native_id="oc_cursor_mono", name="不倒退与清分页游标群")
    app.store.upsert_group(g, whitelisted=True)
    row = app.store.get_group(g.key)
    assert row is not None

    t09 = datetime(2026, 12, 9, 9, 0, tzinfo=TZ)
    app.store.set_cursor(g.key, last_ts=iso(t09, app.tz), last_native_id="m_09", collector_cursor="tok_stale")

    # 1. 较早的历史窗口（end=08:00 < old_last=09:00）绝不倒退覆盖游标
    t08 = datetime(2026, 12, 9, 8, 0, tzinfo=TZ)
    col_early = _RecordingCollector(
        messages_by_group={g.native_id: [_raw(Platform.FEISHU, g.native_id, g.name, "m_07", t08 - timedelta(hours=1), "早期消息")]},
        complete=True,
        next_cursor=None,
    )
    rc_early = _make_rc(app, run_id="run-early", trigger="schedule", dry_run=False, start=t08 - timedelta(hours=2), end=t08)
    asyncio.run(_fetch_group(rc_early, col_early, row, asyncio.Semaphore(1)))
    cur = app.store.get_cursor(g.key)
    assert cur["last_ts"] == iso(t09, app.tz)
    assert cur["last_native_id"] == "m_09"
    assert cur["collector_cursor"] == "tok_stale"

    # 2. 正常向前推进（end=11:00 >= 09:00）且 complete=True, next_cursor=None → 推进 last_ts 并清空旧 collector_cursor
    t11 = datetime(2026, 12, 9, 11, 0, tzinfo=TZ)
    col_ok = _RecordingCollector(
        messages_by_group={g.native_id: [_raw(Platform.FEISHU, g.native_id, g.name, "m_11", t11 - timedelta(minutes=10), "新消息")]},
        complete=True,
        next_cursor=None,
    )
    rc_ok = _make_rc(app, run_id="run-ok", trigger="schedule", dry_run=False, start=t09 - timedelta(hours=1), end=t11)
    asyncio.run(_fetch_group(rc_ok, col_ok, row, asyncio.Semaphore(1)))
    # 验证本次完整拉取确实携带了旧分页游标且留 5 分钟重叠
    assert col_ok.calls[0]["since"] == t09 - timedelta(minutes=5)
    assert col_ok.calls[0]["cursor"] == "tok_stale"
    cur = app.store.get_cursor(g.key)
    assert cur["last_ts"] == iso(t11, app.tz)
    assert cur["last_native_id"] == "m_11"
    assert cur["collector_cursor"] is None

    # 3. 无新消息的完整拉取：保留 last_native_id，推进 last_ts，同时清除残留 collector_cursor
    app.store.set_cursor(g.key, last_ts=iso(t11, app.tz), last_native_id="m_11", collector_cursor="tok_stale_2")
    t12 = datetime(2026, 12, 9, 12, 0, tzinfo=TZ)
    col_empty = _RecordingCollector(messages_by_group={}, complete=True, next_cursor=None)
    rc_empty = _make_rc(app, run_id="run-empty", trigger="schedule", dry_run=False, start=t11 - timedelta(hours=1), end=t12)
    asyncio.run(_fetch_group(rc_empty, col_empty, row, asyncio.Semaphore(1)))
    cur = app.store.get_cursor(g.key)
    assert cur["last_ts"] == iso(t12, app.tz)
    assert cur["last_native_id"] == "m_11"
    assert cur["collector_cursor"] is None


def test_partial_platform_backfill_does_not_skip_other_platform_in_next_since_last_run(app, monkeypatch):
    """端到端回归：仅勾选微信跑正式 72h 补采后，再点「立即出报（since_last）」不得跳过飞书期间消息。"""
    t08 = datetime(2026, 12, 9, 8, 0, tzinfo=TZ)
    t09 = datetime(2026, 12, 9, 9, 0, tzinfo=TZ)
    t10 = datetime(2026, 12, 9, 10, 0, tzinfo=TZ)
    t11 = datetime(2026, 12, 9, 11, 0, tzinfo=TZ)

    app.config.update_settings({
        "sources": {"wechat": {"enabled": True}, "feishu": {"enabled": True}},
        "llm": {"provider": "offline"},
    })
    g_wx = GroupInfo(platform=Platform.WECHAT, native_id="20001@chatroom", name="测试微信群")
    g_fs = GroupInfo(platform=Platform.FEISHU, native_id="oc_20001", name="测试飞书群")
    app.store.upsert_group(g_wx, whitelisted=True)
    app.store.upsert_group(g_fs, whitelisted=True)

    # T0=08:00：上次全平台正式晨报成功
    app.store.create_run(
        "run-morning-08",
        trigger="schedule",
        schedule_id="sch_morning",
        dry_run=False,
        is_demo=False,
        window_start=iso(t08 - timedelta(hours=24), app.tz),
        window_end=iso(t08, app.tz),
        params={"platforms": ["wechat", "qq", "feishu"], "group_keys": [], "window_hours": 24, "window_mode": "since_last"},
    )
    app.store.update_run("run-morning-08", status="success", finished_at=iso(t08, app.tz))

    wx_msgs = [
        _raw(Platform.WECHAT, g_wx.native_id, g_wx.name, "wx_1", t09,
             "微信群复盘：网盘拉新自动化流水线实操，步骤1整理合集，步骤2批量转存，步骤3分发引流 https://github.com/example/wx-flow"),
        _raw(Platform.WECHAT, g_wx.native_id, g_wx.name, "wx_2", t09 + timedelta(minutes=2),
             "微信群数据反馈：转化率提升 25%，适合每天定时跑批"),
    ]
    fs_msgs = [
        _raw(Platform.FEISHU, g_fs.native_id, g_fs.name, "fs_1", t09 + timedelta(minutes=10),
             "飞书群重要教程：漫画推文自动化出图工作流，步骤1拆脚本，步骤2统一画风，步骤3批量渲染 https://github.com/example/fs-comic"),
        _raw(Platform.FEISHU, g_fs.native_id, g_fs.name, "fs_2", t09 + timedelta(minutes=12),
             "飞书群实测结论：单日产出提升 3 倍，强烈建议同步到今日情报"),
    ]

    feishu_calls: list[dict[str, object]] = []

    def fake_create(_app, platform: str, _adapter: str | None = None):
        if platform == "wechat":
            return _RecordingCollector(messages_by_group={g_wx.native_id: wx_msgs})
        c = _RecordingCollector(messages_by_group={g_fs.native_id: fs_msgs})
        feishu_calls.append({"collector": c})
        return c

    monkeypatch.setattr(collect, "create_platform_collector", fake_create)

    # T1=10:00：用户通过补采弹窗仅勾选「微信」跑正式 72h 补采（dry_run=False）
    monkeypatch.setattr(app, "now", lambda: t10)
    dto_backfill = asyncio.run(app.runner.run(RunRequest(
        trigger="manual",
        platforms=["wechat"],
        window_hours=72,
        window_mode="fixed_hours",
        dry_run=False,
        demo=False,
    )))
    assert dto_backfill["status"] == "success", dto_backfill.get("error")
    assert len(feishu_calls) == 0  # 本次仅跑微信

    # T2=11:00：用户点击顶栏「立即出报（since_last，全平台）」
    monkeypatch.setattr(app, "now", lambda: t11)
    dto_now = asyncio.run(app.runner.run(RunRequest(
        trigger="manual",
        platforms=[],
        window_hours=None,
        window_mode="since_last",
        dry_run=False,
        demo=False,
    )))
    assert dto_now["status"] == "success", dto_now.get("error")
    assert dto_now["window_start"] == iso(t08, app.tz)
    assert dto_now["window_end"] == iso(t11, app.tz)
    assert len(feishu_calls) == 1
    fs_collector = feishu_calls[0]["collector"]
    assert fs_collector.calls[0]["since"] == t08
    # 飞书 09:10 的消息必须进入最终报告，不能因 10:00 的微信补采被跳过
    report = app.store.get_report(dto_now["report_id"])
    by_plat = {p["platform"]: p["messages"] for p in report["stats"]["by_platform"]}
    assert by_plat.get("feishu") == 2, by_plat
    assert by_plat.get("wechat") == 2, by_plat


def test_since_last_isolation_matrix_for_scoped_and_fixed_runs(app):
    """覆盖局部平台、手动固定窗口、局部群、专线定时任务与新增平台场景的 since_last 窗口隔离。"""
    t08 = datetime(2026, 12, 9, 8, 0, tzinfo=TZ)
    t09 = datetime(2026, 12, 9, 9, 0, tzinfo=TZ)
    t0930 = datetime(2026, 12, 9, 9, 30, tzinfo=TZ)
    t0945 = datetime(2026, 12, 9, 9, 45, tzinfo=TZ)
    t0950 = datetime(2026, 12, 9, 9, 50, tzinfo=TZ)
    t10 = datetime(2026, 12, 9, 10, 0, tzinfo=TZ)
    t1030 = datetime(2026, 12, 9, 10, 30, tzinfo=TZ)
    t1130 = datetime(2026, 12, 9, 11, 30, tzinfo=TZ)

    app.config.update_settings({"sources": {"wechat": {"enabled": True}, "feishu": {"enabled": True}}})
    g_wx = GroupInfo(platform=Platform.WECHAT, native_id="30001@chatroom", name="微信群")
    g_fs = GroupInfo(platform=Platform.FEISHU, native_id="oc_30001", name="飞书群")
    app.store.upsert_group(g_wx, whitelisted=True)
    app.store.upsert_group(g_fs, whitelisted=True)

    def add_ok(rid: str, *, trigger: str, schedule_id: str | None, end: datetime, params: dict):
        app.store.create_run(
            rid,
            trigger=trigger,
            schedule_id=schedule_id,
            dry_run=False,
            is_demo=False,
            window_start=iso(end - timedelta(hours=24), app.tz),
            window_end=iso(end, app.tz),
            params=params,
        )
        app.store.update_run(rid, status="success", finished_at=iso(end, app.tz))

    # 基准：08:00 全平台 since_last 成功运行
    add_ok("r-base-08", trigger="manual", schedule_id=None, end=t08,
           params={"platforms": [], "group_keys": [], "window_hours": None, "window_mode": "since_last"})

    # 1. 09:00 手动仅勾选微信 + since_last → 全平台仍从 08:00 起；单选飞书也从 08:00 起；单选微信从 09:00 起
    add_ok("r-wx-since-09", trigger="manual", schedule_id=None, end=t09,
           params={"platforms": ["wechat"], "group_keys": [], "window_hours": None, "window_mode": "since_last"})
    assert compute_window(app, demo=False, window_mode="since_last", now=t1130)[0] == t08
    assert compute_window(app, demo=False, window_mode="since_last", platforms=["feishu"], now=t1130)[0] == t08
    assert compute_window(app, demo=False, window_mode="since_last", platforms=["wechat"], now=t1130)[0] == t09

    # 2. 09:30 手动全平台 72h 固定窗口补采 → 不得污染全局 since_last
    add_ok("r-fixed-72h-0930", trigger="manual", schedule_id=None, end=t0930,
           params={"platforms": [], "group_keys": [], "window_hours": 72, "window_mode": "fixed_hours"})
    assert compute_window(app, demo=False, window_mode="since_last", now=t1130)[0] == t08
    assert compute_window(app, demo=False, window_mode="since_last", platforms=["wechat"], now=t1130)[0] == t09

    # 3. 09:45 局部群 group_keys 手动运行 → 不得污染全平台或单平台全群 since_last
    add_ok("r-group-0945", trigger="manual", schedule_id=None, end=t0945,
           params={"platforms": [], "group_keys": [g_wx.key], "window_hours": None, "window_mode": "since_last"})
    assert compute_window(app, demo=False, window_mode="since_last", now=t1130)[0] == t08
    assert compute_window(app, demo=False, window_mode="since_last", platforms=["wechat"], now=t1130)[0] == t09

    # 4. 09:50 微信专线定时任务 → 自己下次跑从 09:50 起，但不污染全平台「立即出报」
    add_ok("r-sch-wx-0950", trigger="schedule", schedule_id="sch_wx", end=t0950,
           params={"platforms": ["wechat"], "group_keys": [], "window_hours": 24, "window_mode": "since_last"})
    assert compute_window(app, demo=False, window_mode="since_last", schedule_id="sch_wx", now=t1130)[0] == t0950
    assert compute_window(app, demo=False, window_mode="since_last", now=t1130)[0] == t08

    # 5. 10:00 默认晨报（覆盖 wechat/qq/feishu）→ 当前仅启用 wechat+feishu 时全平台衔接 10:00；
    #    但若新启用 dingtalk，晨报未覆盖 dingtalk，全平台回退到 08:00 避免跳过钉钉消息
    add_ok("r-morning-10", trigger="schedule", schedule_id="sch_morning", end=t10,
           params={"platforms": ["wechat", "qq", "feishu"], "group_keys": [], "window_hours": 24, "window_mode": "since_last"})
    assert compute_window(app, demo=False, window_mode="since_last", now=t1130)[0] == t10
    app.config.update_settings({"sources": {"dingtalk": {"enabled": True}}})
    assert compute_window(app, demo=False, window_mode="since_last", now=t1130)[0] == t08

    # 6. 10:30 全平台正式「立即出报（since_last）」→ 11:30 再次点击正常以 10:30 为起点
    add_ok("r-full-manual-1030", trigger="manual", schedule_id=None, end=t1030,
           params={"platforms": [], "group_keys": [], "window_hours": None, "window_mode": "since_last"})
    assert compute_window(app, demo=False, window_mode="since_last", now=t1130)[0] == t1030


def test_api_manual_fixed_backfill_then_run_now_preserves_since_last_and_cursor(app, monkeypatch):
    """通过真实 POST /api/runs 验证：补采弹窗提交 72h 仅微信正式运行后，群游标与全平台 since_last 均不受污染。"""
    t08 = datetime(2026, 12, 9, 8, 0, tzinfo=TZ)
    t10 = datetime(2026, 12, 9, 10, 0, tzinfo=TZ)
    t11 = datetime(2026, 12, 9, 11, 0, tzinfo=TZ)

    app.config.update_settings({
        "sources": {"wechat": {"enabled": True}, "feishu": {"enabled": True}},
        "llm": {"provider": "offline"},
    })
    g_wx = GroupInfo(platform=Platform.WECHAT, native_id="40001@chatroom", name="API测试微信群")
    g_fs = GroupInfo(platform=Platform.FEISHU, native_id="oc_40001", name="API测试飞书群")
    app.store.upsert_group(g_wx, whitelisted=True)
    app.store.upsert_group(g_fs, whitelisted=True)
    app.store.set_cursor(g_wx.key, last_ts=iso(t08, app.tz), last_native_id="wx_08", collector_cursor=None)
    app.store.set_cursor(g_fs.key, last_ts=iso(t08, app.tz), last_native_id="fs_08", collector_cursor=None)

    app.store.create_run(
        "run-api-base",
        trigger="schedule",
        schedule_id="sch_morning",
        dry_run=False,
        is_demo=False,
        window_start=iso(t08 - timedelta(hours=24), app.tz),
        window_end=iso(t08, app.tz),
        params={"platforms": ["wechat", "qq", "feishu"], "group_keys": [], "window_hours": 24, "window_mode": "since_last"},
    )
    app.store.update_run("run-api-base", status="success", finished_at=iso(t08, app.tz))

    wx_msg = _raw(Platform.WECHAT, g_wx.native_id, g_wx.name, "wx_api_1", t08 + timedelta(minutes=30),
                  "微信测试情报：步骤1部署脚本，步骤2验证输出，链接 https://github.com/example/api-wx")
    fs_msg = _raw(Platform.FEISHU, g_fs.native_id, g_fs.name, "fs_api_1", t08 + timedelta(minutes=45),
                  "飞书测试情报：步骤1配置任务，步骤2检查报表，链接 https://github.com/example/api-fs")

    def fake_create(_app, platform: str, _adapter: str | None = None):
        if platform == "wechat":
            return _RecordingCollector(messages_by_group={g_wx.native_id: [wx_msg]})
        return _RecordingCollector(messages_by_group={g_fs.native_id: [fs_msg]})

    monkeypatch.setattr(collect, "create_platform_collector", fake_create)

    with TestClient(create_app(app, background=False), base_url="http://127.0.0.1:8765") as client:
        token = client.get("/api/session").json()["token"]
        headers = {"X-Bureau-Token": token}
        # 1. T1=10:00：弹窗提交仅微信 72h 正式补采
        monkeypatch.setattr(app, "now", lambda: t10)
        r1 = client.post("/api/runs", headers=headers, json={"dry_run": False, "window_hours": 72, "platforms": ["wechat"]})
        assert r1.status_code == 202, r1.text
        run1_id = r1.json()["id"]
        cur = {}
        for _ in range(100):
            cur = client.get(f"/api/runs/{run1_id}", headers=headers).json()
            if cur["status"] in ("success", "partial", "failed", "cancelled"):
                break
            time.sleep(0.05)
        assert cur["status"] == "success", cur
        # 微信群游标仍保持 08:00（手动补采不覆写正常增量游标）
        assert app.store.get_cursor(g_wx.key)["last_ts"] == iso(t08, app.tz)

        # 2. T2=11:00：点击「立即出报（空载荷 since_last）」
        monkeypatch.setattr(app, "now", lambda: t11)
        r2 = client.post("/api/runs", headers=headers, json={})
        assert r2.status_code == 202, r2.text
        run2 = r2.json()
        assert run2["window_start"] == iso(t08, app.tz)
        assert run2["window_end"] == iso(t11, app.tz)
        cur2 = {}
        for _ in range(100):
            cur2 = client.get(f"/api/runs/{run2['id']}", headers=headers).json()
            if cur2["status"] in ("success", "partial", "failed", "cancelled"):
                break
            time.sleep(0.05)
        assert cur2["status"] == "success", cur2
        # 飞书群游标也不因手动运行被推进
        assert app.store.get_cursor(g_fs.key)["last_ts"] == iso(t08, app.tz)
