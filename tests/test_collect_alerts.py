"""采集防静默告警、游标保护、分平台日志明细与推送摘要提醒回归测试。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from bureau.contracts import FetchResult, GroupInfo, MessageKind, Platform, RawMessage
from bureau.integrations.push_common import report_markdown
from bureau.pipeline import collect
from bureau.pipeline.runner import RunRequest
from bureau.pipeline.summary import SUMMARY_LIMIT

TZ = ZoneInfo("Asia/Shanghai")


class _StubCollector:
    def __init__(self, *, messages_by_group: dict[str, list[RawMessage]] | None = None,
                 fail_msg: str | None = None, fallback_notice: str | None = None) -> None:
        self._msgs = messages_by_group or {}
        self._fail = fail_msg
        self.fallback_notice = fallback_notice

    async def fetch_messages(self, group: GroupInfo, since: datetime, until: datetime, *,
                             cursor: str | None = None, limit: int = 5000) -> FetchResult:
        if self._fail:
            raise RuntimeError(self._fail)
        return FetchResult(messages=list(self._msgs.get(group.native_id, [])), complete=True)

    async def aclose(self) -> None:
        return None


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


def test_whole_platform_failure_alerts_summary_and_preserves_cursors(app, monkeypatch):
    now = app.now()
    msg_time = now - timedelta(hours=2)

    app.config.update_settings({
        "sources": {"wechat": {"enabled": True}, "feishu": {"enabled": True}},
        "llm": {"provider": "offline"},
    })
    g_wx1 = GroupInfo(platform=Platform.WECHAT, native_id="1234500001@chatroom", name="测试微信群1")
    g_wx2 = GroupInfo(platform=Platform.WECHAT, native_id="1234500002@chatroom", name="测试微信群2")
    g_fs = GroupInfo(platform=Platform.FEISHU, native_id="oc_test_feishu_1", name="测试飞书群1")
    for g in (g_wx1, g_wx2, g_fs):
        app.store.upsert_group(g, whitelisted=True)

    feishu_msgs = [
        _raw(Platform.FEISHU, g_fs.native_id, g_fs.name, "om_1", msg_time,
             "分享一个 Claude Code 自动化工作流教程，步骤1安装依赖，步骤2配置路由，步骤3跑测试，链接 https://github.com/example/workflow"),
        _raw(Platform.FEISHU, g_fs.native_id, g_fs.name, "om_2", msg_time + timedelta(minutes=2),
             "这个工作流实测提效 3 倍，配合自动化脚本跑批非常稳定，推荐大家复现试试"),
    ]

    def fake_create(_app, platform: str, _adapter: str | None = None):
        if platform == "wechat":
            return _StubCollector(fail_msg="WeChatDataAnalysis 实时读取已失效：已过 45 天有效期")
        return _StubCollector(messages_by_group={g_fs.native_id: feishu_msgs})

    monkeypatch.setattr(collect, "create_platform_collector", fake_create)

    dto = asyncio.run(app.runner.run(RunRequest(trigger="schedule", dry_run=False, window_hours=24)))
    assert dto["status"] == "success", dto.get("error")

    # 正式定时任务下：失败的微信群游标绝不能被推进，成功且完整的飞书群游标正常推进
    assert app.store.get_cursor(g_wx1.key) is None
    assert app.store.get_cursor(g_wx2.key) is None
    assert app.store.get_cursor(g_fs.key) is not None

    report = app.store.get_report(dto["report_id"])
    warnings = report["v2_data"].get("collect_warnings") or []
    assert any("微信全部 2 个白名单群均采集失败" in w for w in warnings), warnings
    assert "🚨 采集异常：" in report["summary_md"]
    assert "微信全部 2 个白名单群均采集失败" in report["summary_md"]
    assert "微信全部 2 个白名单群均采集失败" in report["summary_text"]
    assert len(report["summary_md"]) <= SUMMARY_LIMIT

    logs = [lg["message"] for lg in app.store.run_logs(dto["id"]) if lg["source"] == "SCOUT"]
    assert any("微信 0 条/2 群" in m and "飞书 2 条/1 群" in m for m in logs), logs


def test_active_platform_zero_messages_alerts_without_false_alarm_on_new_platform(app, monkeypatch):
    now = app.now()
    msg_time = now - timedelta(hours=2)
    old_time = now - timedelta(days=3)

    app.config.update_settings({
        "sources": {
            "wechat": {"enabled": True},
            "feishu": {"enabled": True},
            "dingtalk": {"enabled": True},
        },
        "llm": {"provider": "offline"},
    })
    g_wx = GroupInfo(platform=Platform.WECHAT, native_id="1234500003@chatroom", name="历史活跃微信群")
    g_fs = GroupInfo(platform=Platform.FEISHU, native_id="oc_test_feishu_2", name="飞书群")
    g_dt = GroupInfo(platform=Platform.DINGTALK, native_id="cid_new_empty", name="全新钉钉群")
    for g in (g_wx, g_fs, g_dt):
        app.store.upsert_group(g, whitelisted=True)

    # 微信群 3 天前有历史消息，钉钉群从未有过消息
    app.store.insert_messages([
        _raw(Platform.WECHAT, g_wx.native_id, g_wx.name, "old_1", old_time, "三天前的历史微信群消息"),
    ])

    feishu_msgs = [
        _raw(Platform.FEISHU, g_fs.native_id, g_fs.name, "om_10", msg_time,
             "开源自动化工具发布新版，步骤1下载源码，步骤2运行脚本，详情见 https://github.com/example/tool"),
        _raw(Platform.FEISHU, g_fs.native_id, g_fs.name, "om_11", msg_time + timedelta(minutes=1),
             "已经复现成功，速度提升了 50%，推荐收藏这份部署方案"),
    ]

    def fake_create(_app, platform: str, _adapter: str | None = None):
        if platform == "feishu":
            return _StubCollector(messages_by_group={g_fs.native_id: feishu_msgs})
        return _StubCollector(messages_by_group={})

    monkeypatch.setattr(collect, "create_platform_collector", fake_create)

    dto = asyncio.run(app.runner.run(RunRequest(trigger="schedule", dry_run=True, window_hours=24)))
    assert dto["status"] == "success", dto.get("error")

    report = app.store.get_report(dto["report_id"])
    warnings = report["v2_data"].get("collect_warnings") or []
    assert any("微信 1 个白名单群在本窗口内采集到 0 条消息" in w for w in warnings), warnings
    assert not any("钉钉" in w for w in warnings), warnings
    assert "🚨 采集异常：" in report["summary_md"]


def test_wda_fallback_notice_recorded_and_both_platforms_in_feishu_payload(app, monkeypatch):
    now = app.now()
    msg_time = now - timedelta(hours=2)

    app.config.update_settings({
        "sources": {"wechat": {"enabled": True}, "feishu": {"enabled": True}},
        "llm": {"provider": "offline"},
    })
    g_wx = GroupInfo(platform=Platform.WECHAT, native_id="1234500004@chatroom", name="手绘实战微信群")
    g_fs = GroupInfo(platform=Platform.FEISHU, native_id="oc_test_feishu_3", name="漫剧交流飞书群")
    app.store.upsert_group(g_wx, whitelisted=True)
    app.store.upsert_group(g_fs, whitelisted=True)

    wx_msgs = [
        _raw(Platform.WECHAT, g_wx.native_id, g_wx.name, "wx_1", msg_time,
             "实测微信群分享：网盘拉新自动化流水线实操步骤1整理合集，步骤2批量转存，步骤3分发引流，仓库 https://github.com/example/pan-flow"),
        _raw(Platform.WECHAT, g_wx.native_id, g_wx.name, "wx_2", msg_time + timedelta(minutes=3),
             "这套微信群里发的网盘拉新方案今天实测转化率达到 18%，单日收益明显提升"),
    ]
    fs_msgs = [
        _raw(Platform.FEISHU, g_fs.native_id, g_fs.name, "fs_1", msg_time + timedelta(minutes=5),
             "飞书群同步：漫画推文分镜提示词优化经验，步骤1拆脚本，步骤2统一画风，步骤3批量出图"),
        _raw(Platform.FEISHU, g_fs.native_id, g_fs.name, "fs_2", msg_time + timedelta(minutes=6),
             "实测分镜一致性提升 40%，适合批量做知乎短故事漫画"),
    ]

    notice_text = "WeChatDataAnalysis 实时读取已失效（已过 45 天有效期），已自动刷新纯 Python 解密快照（21/21 个库）"

    def fake_create(_app, platform: str, _adapter: str | None = None):
        if platform == "wechat":
            return _StubCollector(messages_by_group={g_wx.native_id: wx_msgs}, fallback_notice=notice_text)
        return _StubCollector(messages_by_group={g_fs.native_id: fs_msgs})

    monkeypatch.setattr(collect, "create_platform_collector", fake_create)

    dto = asyncio.run(app.runner.run(RunRequest(trigger="manual", dry_run=True, window_hours=24)))
    assert dto["status"] == "success", dto.get("error")

    report = app.store.get_report(dto["report_id"])
    by_plat = {p["platform"]: p["messages"] for p in report["stats"]["by_platform"]}
    assert by_plat.get("wechat") == 2 and by_plat.get("feishu") == 2, by_plat
    assert report["v2_data"]["collect_notices"] == [notice_text]
    assert report["v2_data"]["collect_warnings"] == []
    assert "🚨 采集异常：" not in report["summary_md"]
    assert "手绘实战微信群" in report["full_md"] and "漫剧交流飞书群" in report["full_md"]
    assert "微信 1 群" in report["full_md"] and "飞书 1 群" in report["full_md"]
    # 验证推送给飞书机器人通道的 Markdown 正文正常生成且含专题拆解
    from bureau.contracts import ReportPayload
    payload = ReportPayload(
        report_id=report["id"], run_id=dto["id"], title=report["title"],
        date_label=report["date_label"], window_label=report["window_label"],
        summary_md=report["summary_md"], summary_text=report["summary_text"], full_md=report["full_md"],
    )
    feishu_md = report_markdown(payload)
    assert "今日 2 群风向标" in feishu_md and "深度实操拆解" in feishu_md


class _PerGroupStubCollector:
    def __init__(self, *, messages_by_group: dict[str, list[RawMessage]] | None = None,
                 fail_groups: dict[str, str] | None = None) -> None:
        self._msgs = messages_by_group or {}
        self._fail_groups = fail_groups or {}

    async def fetch_messages(self, group: GroupInfo, since: datetime, until: datetime, *,
                             cursor: str | None = None, limit: int = 5000) -> FetchResult:
        if group.native_id in self._fail_groups:
            raise RuntimeError(self._fail_groups[group.native_id])
        return FetchResult(messages=list(self._msgs.get(group.native_id, [])), complete=True)

    async def aclose(self) -> None:
        return None


def test_confidential_nda_groups_isolated_from_public_collect_warnings(app, monkeypatch):
    """闸 1/2 校验：涉密 NDA 群失败或历史活跃时间绝不能泄漏进公开推送摘要；涉密群成功也不能掩盖公开群全失败。"""
    now = app.now()
    msg_time = now - timedelta(hours=2)
    old_time = now - timedelta(days=3)

    app.config.update_settings({
        "sources": {"wechat": {"enabled": True}, "feishu": {"enabled": True}},
        "llm": {"provider": "offline"},
    })
    g_fs = GroupInfo(platform=Platform.FEISHU, native_id="oc_test_nda_pub_fs", name="公开飞书群")
    g_wx_nda = GroupInfo(platform=Platform.WECHAT, native_id="1234500005@chatroom", name="NDA签约客户群")
    app.store.upsert_group(g_fs, whitelisted=True, confidential=False)
    app.store.upsert_group(g_wx_nda, whitelisted=True, confidential=True)
    app.store.insert_messages([
        _raw(Platform.WECHAT, g_wx_nda.native_id, g_wx_nda.name, "nda_old_1", old_time, "三天前涉密群历史消息"),
    ])
    fs_msgs = [
        _raw(Platform.FEISHU, g_fs.native_id, g_fs.name, "fs_nda_1", msg_time,
             "公开飞书群教程：步骤1安装环境，步骤2配置参数，步骤3自动运行，地址 https://github.com/example/pub"),
        _raw(Platform.FEISHU, g_fs.native_id, g_fs.name, "fs_nda_2", msg_time + timedelta(minutes=2),
             "公开飞书群复现成功，稳定可用，推荐收藏"),
    ]

    # 场景 A：微信只有涉密群且全部失败 → 公开报告、公开 summary_md、公开 SSE 与 run_logs 严禁泄漏微信涉密群状态或时间戳
    def fake_only_nda_fail(_app, platform: str, _adapter: str | None = None):
        if platform == "wechat":
            return _StubCollector(fail_msg="WDA 失败")
        return _StubCollector(messages_by_group={g_fs.native_id: fs_msgs})

    monkeypatch.setattr(collect, "create_platform_collector", fake_only_nda_fail)

    async def run_a_with_bus():
        pub_sub = app.bus.subscribe(allow_confidential=False)
        nda_sub = app.bus.subscribe(allow_confidential=True)
        try:
            dto = await app.runner.run(RunRequest(trigger="schedule", dry_run=True, window_hours=24))
            pub_evts, nda_evts = [], []
            while True:
                ev = await pub_sub.get(timeout=0.05)
                if ev is None:
                    break
                pub_evts.append(ev)
            while True:
                ev = await nda_sub.get(timeout=0.05)
                if ev is None:
                    break
                nda_evts.append(ev)
            return dto, pub_evts, nda_evts
        finally:
            pub_sub.close()
            nda_sub.close()

    dto_a, pub_evts_a, nda_evts_a = asyncio.run(run_a_with_bus())
    assert dto_a["status"] == "success", dto_a.get("error")
    rep_a = app.store.get_report(dto_a["report_id"])
    assert rep_a["v2_data"]["collect_warnings"] == []
    assert "🚨 采集异常：" not in rep_a["summary_md"]
    assert "微信" not in rep_a["summary_md"]
    # 公开 run_logs 与公开 SSE 均绝不泄漏涉密告警；仅 confidential=1 订阅者能收到涉密日志
    pub_logs_a = app.store.run_logs(dto_a["id"])
    assert not any("涉密" in lg["message"] or "微信" in lg["message"] for lg in pub_logs_a), pub_logs_a
    pub_log_msgs = [e.data.get("message", "") for e in pub_evts_a if e.type == "run.log"]
    nda_log_msgs = [e.data.get("message", "") for e in nda_evts_a if e.type == "run.log" and e.confidential]
    assert not any("涉密" in m or "NDA签约客户群" in m for m in pub_log_msgs), pub_log_msgs
    assert any("微信全部 1 个涉密群均采集失败" in m for m in nda_log_msgs), nda_log_msgs

    # 场景 B：新增 1 个公开微信群（失败）+ 原涉密微信群（成功并采回消息）→ 公开报告仍必须告警「全部 1 个白名单群均采集失败」
    g_wx_pub = GroupInfo(platform=Platform.WECHAT, native_id="1234500006@chatroom", name="公开微信群")
    app.store.upsert_group(g_wx_pub, whitelisted=True, confidential=False)
    nda_msgs = [
        _raw(Platform.WECHAT, g_wx_nda.native_id, g_wx_nda.name, "nda_new_1", msg_time,
             "内部涉密合同报价流程：步骤1核对条款，步骤2风控审批，毛利 55%，仅限内部查阅"),
    ]

    def fake_pub_fail_nda_ok(_app, platform: str, _adapter: str | None = None):
        if platform == "wechat":
            return _PerGroupStubCollector(
                messages_by_group={g_wx_nda.native_id: nda_msgs},
                fail_groups={g_wx_pub.native_id: "WDA 实时内核已过期"},
            )
        return _StubCollector(messages_by_group={g_fs.native_id: fs_msgs})

    monkeypatch.setattr(collect, "create_platform_collector", fake_pub_fail_nda_ok)
    dto_b = asyncio.run(app.runner.run(RunRequest(trigger="schedule", dry_run=True, window_hours=24)))
    assert dto_b["status"] == "success", dto_b.get("error")
    rep_b = app.store.get_report(dto_b["report_id"])
    warns_b = rep_b["v2_data"].get("collect_warnings") or []
    assert any("微信全部 1 个白名单群均采集失败" in w for w in warns_b), warns_b
    assert "全部 2 个" not in rep_b["summary_md"]
    assert "🚨 采集异常：" in rep_b["summary_md"]

    # 场景 C：公开微信群从未有过历史消息且返回 0 条，涉密微信群 3 天前有消息 → 不得泄漏涉密历史时间或误报
    def fake_pub_empty_nda_empty(_app, platform: str, _adapter: str | None = None):
        if platform == "wechat":
            return _StubCollector(messages_by_group={})
        return _StubCollector(messages_by_group={g_fs.native_id: fs_msgs})

    monkeypatch.setattr(collect, "create_platform_collector", fake_pub_empty_nda_empty)
    dto_c = asyncio.run(app.runner.run(RunRequest(trigger="schedule", dry_run=True, window_hours=24)))
    assert dto_c["status"] == "success", dto_c.get("error")
    rep_c = app.store.get_report(dto_c["report_id"])
    assert rep_c["v2_data"]["collect_warnings"] == []
    assert "🚨 采集异常：" not in rep_c["summary_md"]


def test_partial_failure_with_zero_public_messages_alerts_without_history(app, monkeypatch):
    """公开群部分失败且其余群 0 消息（即使库里无历史记录）也必须发出告警，避免静默漏采。"""
    now = app.now()
    msg_time = now - timedelta(hours=2)

    app.config.update_settings({
        "sources": {"wechat": {"enabled": True}, "feishu": {"enabled": True}},
        "llm": {"provider": "offline"},
    })
    g_wx1 = GroupInfo(platform=Platform.WECHAT, native_id="1234500007@chatroom", name="微信群A")
    g_wx2 = GroupInfo(platform=Platform.WECHAT, native_id="1234500008@chatroom", name="微信群B")
    g_fs = GroupInfo(platform=Platform.FEISHU, native_id="oc_test_partial_fs", name="飞书群")
    for g in (g_wx1, g_wx2, g_fs):
        app.store.upsert_group(g, whitelisted=True)

    fs_msgs = [
        _raw(Platform.FEISHU, g_fs.native_id, g_fs.name, "om_p1", msg_time,
             "自动化工具部署教程：步骤1安装依赖，步骤2配置计划任务，详见 https://github.com/example/auto"),
        _raw(Platform.FEISHU, g_fs.native_id, g_fs.name, "om_p2", msg_time + timedelta(minutes=2),
             "已经跑通并稳定出报，效率提升明显"),
    ]

    def fake_partial(_app, platform: str, _adapter: str | None = None):
        if platform == "wechat":
            return _PerGroupStubCollector(messages_by_group={}, fail_groups={g_wx1.native_id: "WDA 异常"})
        return _StubCollector(messages_by_group={g_fs.native_id: fs_msgs})

    monkeypatch.setattr(collect, "create_platform_collector", fake_partial)
    dto = asyncio.run(app.runner.run(RunRequest(trigger="schedule", dry_run=True, window_hours=24)))
    assert dto["status"] == "success", dto.get("error")
    rep = app.store.get_report(dto["report_id"])
    warns = rep["v2_data"].get("collect_warnings") or []
    assert any("微信 1/2 个白名单群采集失败，且本窗口内未采到微信消息" in w for w in warns), warns
    assert "🚨 采集异常：" in rep["summary_md"]
