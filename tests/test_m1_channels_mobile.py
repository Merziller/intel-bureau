"""M1 全 10 推送通道手机直读改造、零 127.0.0.1 死链、涉密硬熔断与飞书文档 5 重自愈回归单测（全 mock，零外部请求）。"""

from __future__ import annotations

import asyncio
import base64
import json
import smtplib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from bureau.channels.base import ChannelContext
from bureau.channels.email_smtp import EmailSmtpChannel
from bureau.channels.feishu_app import FeishuAppChannel
from bureau.channels.feishu_doc import (
    FeishuDocChannel,
    close_unpaired_fences,
    escape_lt,
    overview_markdown,
)
from bureau.channels.feishu_webhook import FeishuWebhookChannel, gen_sign
from bureau.channels.local_archive import LocalArchiveChannel
from bureau.channels.pushplus import PushPlusChannel
from bureau.channels.qq_onebot import QQOneBotChannel, plan_qq_parts
from bureau.channels.serverchan import ServerChanChannel, expand_sc3_newlines
from bureau.channels.wecom_webhook import WecomWebhookChannel
from bureau.channels.wxpusher import WxPusherChannel
from bureau.contracts import ArticleBrief, DeliveryResult, ReportPayload, ResourceBrief
from bureau.core.channel_service import (
    CONFIDENTIAL_BLOCK_MSG,
    compute_channel_timeout,
    is_confidential_report,
    send_via,
)
from bureau.integrations.lark_cli import LarkCli, LarkCliError
from bureau.pipeline import deliver as deliver_mod

TZ8 = timezone(timedelta(hours=8))
FEISHU_HOOK = "https://open.feishu.cn/open-apis/bot/v2/hook/test-hook-token"
LOOPBACK_URL = "http://127.0.0.1:8765/#/reports/rpt-m1-001"
DOC_URL = "https://team.feishu.cn/wiki/wikcnDay001"
WIKI_ROOT_URL = "https://team.feishu.cn/wiki/wikcnRoot001"


def _run(coro):
    return asyncio.run(coro)


def _ctx(
    tmp_path: Path,
    settings: dict[str, Any] | None = None,
    secrets: dict[str, Any] | None = None,
    *,
    channel_id: str = "ch-m1",
    app_config: Any = None,
) -> ChannelContext:
    ctx = ChannelContext(
        channel_id=channel_id,
        name="M1测试通道",
        settings=dict(settings or {}),
        secrets=dict(secrets or {}),
        data_dir=Path(tmp_path),
    )
    if app_config is not None:
        ctx.app_config = app_config  # type: ignore[attr-defined]
    return ctx


def _rich_report(**kw: Any) -> ReportPayload:
    articles = [
        ArticleBrief(
            id=f"a{i}",
            seq=i,
            title=f"实战工作流拆解 {i}",
            hook=f"核心收益提升 {i * 15}% 的实操路径",
            category="03 AI 创作实战",
            body_md=f"# {i:02d}-实战工作流拆解 {i}\n正文内容 <tag> 示例\n```python\nprint('<keep>')\n```",
            risk_flags=[],
        )
        for i in range(1, 4)
    ]
    resources = [
        ResourceBrief(
            kind="netdisk",
            title=f"高质量素材合集 {i}",
            url=f"https://pan.quark.cn/s/AbCdEf{i:02d}XyZ",
            code=f"Cd{i:02d}",
            meta={"provider": "夸克网盘"},
            group_name="AI 创作群",
            sent_at=datetime(2026, 12, 9, 9, 30, tzinfo=TZ8),
        )
        for i in range(1, 9)
    ] + [
        ResourceBrief(
            kind="github",
            title="demo-org/fast-workflow",
            url="https://github.com/demo-org/fast-workflow",
            meta={"stars": 8840, "language": "Python"},
            group_name="编程群",
        ),
    ]
    base: dict[str, Any] = dict(
        report_id="rpt-m1-001",
        run_id="run-m1-001",
        title="情报局 · 每日风向标 | 2026-12-09（周三）",
        date_label="2026-12-09（周三）",
        window_label="12-08 08:00 ~ 12-09 08:00",
        summary_md=f"## 今日风向\n- 热点一：工作流提速\n- 热点二：开源模型更新\n\n👉 今日风向标直达：{LOOPBACK_URL}",
        summary_text=f"今日风向：\n1. 热点一\n2. 热点二\n完整报告：{LOOPBACK_URL}",
        full_md=f"# 完整报告\n\n正文内容\n[在工作台查看]({LOOPBACK_URL})",
        dashboard_url=LOOPBACK_URL,
        stats={"messages_raw": 420, "messages_clean": 188, "snr": 0.45, "speakers": 64},
        articles=articles,
        resources=resources,
        sections={
            "overview": "# 今日总览\n今日讨论聚焦本地工作流与多端推送。",
            "briefs": "- 快讯一：新版本发布\n- 快讯二：工具链升级",
        },
        doc_links={},
    )
    base.update(kw)
    return ReportPayload(**base)


def _confidential_report() -> ReportPayload:
    rep = _rich_report(report_id="rpt-m1-001-nda", stats={"confidential": 1})
    object.__setattr__(rep, "confidential", True)
    return rep


class _MockHTTP:
    def __init__(self, handler):
        self.requests: list[httpx.Request] = []
        self._handler = handler
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._handler(request)

    def body(self, idx: int = -1) -> Any:
        return json.loads(self.requests[idx].content.decode("utf-8"))


def _ok_json(data: Any, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=data)


class _FakeSMTP:
    sent: list[tuple[str, int, str, Any]] = []

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port = host, port

    def login(self, user, password):
        self.user = user

    def send_message(self, msg):
        _FakeSMTP.sent.append((self.host, self.port, self.user, msg))
        return {}

    def quit(self):
        pass


class _FakeLark:
    def __init__(self, handler):
        self.handler = handler
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, argv, timeout, cwd, env):
        args = list(argv[1:])
        files = {p.name: p.read_text("utf-8") for p in Path(cwd).glob("*.md")} if cwd else {}
        self.calls.append({"args": args, "cwd": cwd, "files": files, "timeout": timeout})
        res = self.handler(args, files)
        if isinstance(res, BaseException):
            raise res
        if isinstance(res, tuple):
            return res
        return 0, json.dumps({"ok": True, "identity": "user", "data": res}, ensure_ascii=False), ""


def _lark_err(etype: str, message: str, *, subtype: str = "", code: int | None = None) -> tuple[int, str, str]:
    err: dict[str, Any] = {"type": etype, "subtype": subtype, "message": message}
    if code is not None:
        err["code"] = code
    return 1, "", json.dumps({"ok": False, "identity": "user", "error": err}, ensure_ascii=False)


# ---------------------------------------------------------------- 1. 涉密硬熔断

def test_confidential_hard_blocked_on_all_external_channels_and_allowed_on_local_archive(tmp_path):
    conf = _confidential_report()
    assert is_confidential_report(conf)
    assert is_confidential_report(SimpleNamespace(report_id="r1", confidential=True))
    assert is_confidential_report(_rich_report(report_id="r-plain", stats={"confidential": True}))
    assert not is_confidential_report(_rich_report())

    http_called = {"n": 0}

    def fail_if_called(req: httpx.Request) -> httpx.Response:
        http_called["n"] += 1
        raise AssertionError(f"涉密报告绝不能发起外部 HTTP 请求：{req.url}")

    fake_lark = _FakeLark(lambda _a, _f: (_ for _ in ()).throw(AssertionError("涉密报告绝不能调用 lark-cli")))
    _FakeSMTP.sent = []

    external_channels = [
        FeishuWebhookChannel(_ctx(tmp_path, {}, {"webhook_url": FEISHU_HOOK})),
        WecomWebhookChannel(_ctx(tmp_path, {}, {"webhook": "test-wecom-key"})),
        ServerChanChannel(_ctx(tmp_path, {}, {"sendkey": "SCTtestkey"})),
        PushPlusChannel(_ctx(tmp_path, {}, {"token": "pp-token"})),
        WxPusherChannel(_ctx(tmp_path, {"mode": "spt"}, {"spt": "SPT_test"})),
        QQOneBotChannel(_ctx(tmp_path, {"target_type": "private", "target_id": "10001"}, {"token": "tk"})),
    ]
    for ch in external_channels:
        ch.transport = _MockHTTP(fail_if_called).transport
        ch.retry_base_delay = 0
        res = _run(ch.send(conf))
        assert not res.ok and "涉密" in res.detail, ch.kind

    for cli_ch in (
        FeishuAppChannel(_ctx(tmp_path, {"target_type": "user_id", "target_id": "ou_1"})),
        FeishuDocChannel(_ctx(tmp_path, {"mode": "wiki", "identity": "user"})),
    ):
        cli_ch.cli = LarkCli(path="C:/fake/lark-cli.exe", runner=fake_lark)
        res = _run(cli_ch.send(conf))
        assert not res.ok and "涉密" in res.detail, cli_ch.kind

    mail_ch = EmailSmtpChannel(
        _ctx(tmp_path, {"username": "a@example.com", "recipients": "b@example.com"}, {"password": "pwd"})
    )
    mail_ch.smtp_ssl_class = _FakeSMTP
    mail_res = _run(mail_ch.send(conf))
    assert not mail_res.ok and "涉密" in mail_res.detail

    assert http_called["n"] == 0
    assert fake_lark.calls == []
    assert _FakeSMTP.sent == []

    # local_archive 是唯一允许落盘的通道
    arc = LocalArchiveChannel(_ctx(tmp_path))
    arc_res = _run(arc.send(conf))
    assert arc_res.ok


def test_deliver_and_channel_service_block_confidential_reports(tmp_path, monkeypatch):
    conf = _confidential_report()
    called_kinds: list[str] = []

    async def fake_send_via(_app, ch, _payload, **_kw):
        called_kinds.append(ch["kind"])
        return DeliveryResult(ok=True, channel_id=ch["id"], kind=ch["kind"], detail="ok")

    monkeypatch.setattr(deliver_mod, "send_via", fake_send_via)

    recorded: list[tuple[str, bool, str]] = []
    fake_app = SimpleNamespace(
        store=SimpleNamespace(
            add_delivery=lambda **kw: recorded.append((kw["kind"], kw["ok"], kw["detail"])),
            set_channel_result=lambda *_a, **_kw: None,
        ),
        bus=SimpleNamespace(publish=lambda *_a, **_kw: None),
    )
    channels = [
        {"id": "c_doc", "name": "飞书文档", "kind": "feishu_doc", "enabled": True, "config": {}},
        {"id": "c_hook", "name": "飞书群", "kind": "feishu_webhook", "enabled": True, "config": {}},
        {"id": "c_arc", "name": "本地归档", "kind": "local_archive", "enabled": True, "config": {}},
    ]
    results = _run(deliver_mod.deliver_ordered(fake_app, channels, conf, run_id="run-1"))
    assert called_kinds == ["local_archive"]
    by_kind = {r["kind"]: r for r in results}
    assert not by_kind["feishu_doc"]["ok"] and by_kind["feishu_doc"]["detail"] == CONFIDENTIAL_BLOCK_MSG
    assert not by_kind["feishu_webhook"]["ok"] and by_kind["feishu_webhook"]["detail"] == CONFIDENTIAL_BLOCK_MSG
    assert by_kind["local_archive"]["ok"]

    # send_via 自身入口也硬拦截
    direct_res = _run(send_via(fake_app, channels[1], conf))
    assert not direct_res.ok and direct_res.detail == CONFIDENTIAL_BLOCK_MSG


# ---------------------------------------------------------------- 2. 飞书文档 5 重自愈 + 动态超时 + deliver 保链接

def test_dynamic_document_timeout_scaling(tmp_path):
    doc_ch = FeishuDocChannel(_ctx(tmp_path))
    assert getattr(doc_ch, "is_document", False) is True
    assert compute_channel_timeout(doc_ch, _rich_report(articles=[])) == 180.0
    assert compute_channel_timeout(doc_ch, _rich_report(articles=[_rich_report().articles[0]] * 15)) == 210.0
    assert compute_channel_timeout(doc_ch, _rich_report(articles=[_rich_report().articles[0]] * 25)) == 310.0
    assert compute_channel_timeout(doc_ch, _rich_report(articles=[_rich_report().articles[0]] * 80)) == 600.0
    assert compute_channel_timeout(doc_ch, _rich_report(articles=[]), timeout=120.0) == 180.0

    hook_ch = FeishuWebhookChannel(_ctx(tmp_path))
    assert compute_channel_timeout(hook_ch, _rich_report()) == 120.0


def test_deliver_preserves_doc_url_on_partial_failure_and_backfills_feishu_wiki(tmp_path, monkeypatch):
    payload = _rich_report()

    async def fake_send_via(_app, ch, _payload, **_kw):
        if ch["kind"] == "feishu_doc":
            res = DeliveryResult(
                ok=False,
                channel_id=ch["id"],
                kind="feishu_doc",
                detail="专题完成 1/3 篇",
                url=DOC_URL,
                external_id=DOC_URL,
                parts=2,
            )
            object.__setattr__(res, "meta", {"wiki_url": WIKI_ROOT_URL})
            return res
        return DeliveryResult(ok=True, channel_id=ch["id"], kind=ch["kind"], detail="ok")

    monkeypatch.setattr(deliver_mod, "send_via", fake_send_via)
    fake_app = SimpleNamespace(
        store=SimpleNamespace(
            add_delivery=lambda **_kw: None,
            set_channel_result=lambda *_a, **_kw: None,
        ),
        bus=SimpleNamespace(publish=lambda *_a, **_kw: None),
    )
    channels = [
        {"id": "c_doc", "name": "飞书文档", "kind": "feishu_doc", "enabled": True, "config": {}},
        {"id": "c_wh", "name": "企微", "kind": "wecom_webhook", "enabled": True, "config": {}},
    ]
    _run(deliver_mod.deliver_ordered(fake_app, channels, payload, run_id="r1"))
    assert payload.doc_links["feishu_doc"] == DOC_URL
    assert payload.doc_links["feishu_wiki"] == WIKI_ROOT_URL

    # 无 meta.wiki_url 时自动回填 res.url
    payload2 = _rich_report(report_id="rpt-m1-002")

    async def fake_send_no_meta(_app, ch, _payload, **_kw):
        if ch["kind"] == "feishu_doc":
            return DeliveryResult(ok=False, channel_id=ch["id"], kind="feishu_doc", detail="partial", url=DOC_URL)
        return DeliveryResult(ok=True, channel_id=ch["id"], kind=ch["kind"], detail="ok")

    monkeypatch.setattr(deliver_mod, "send_via", fake_send_no_meta)
    _run(deliver_mod.deliver_ordered(fake_app, channels, payload2, run_id="r2"))
    assert payload2.doc_links["feishu_doc"] == DOC_URL
    assert payload2.doc_links["feishu_wiki"] == DOC_URL


def test_feishu_doc_self_healing_fallback_domain_backfill_fences_quicksave_no_loopback(tmp_path):
    # ③ 闭合未配对围栏 + 单行 ```code``` 不击穿 escape_lt
    unpaired = "群友原话：\n```python\nx = 1\n"
    closed = close_unpaired_fences(unpaired)
    assert closed.rstrip().endswith("```")
    combined = closed + "\n\n## 后续章节\n注意 <danger> 标签"
    escaped = escape_lt(combined)
    assert "\\<danger>" in escaped
    inline_triple = "一行 ```inline``` 后面有 <tag>"
    assert "\\<tag>" in escape_lt(inline_triple)

    # ④ 手机速存区 + ⑤ 零 127.0.0.1 死链
    ov = overview_markdown(_rich_report(), {1: "https://team.feishu.cn/docx/a1"})
    assert ov.startswith("## 📱 手机速存区")
    assert "Cd01" in ov and "```text" in ov and "https://pan.quark.cn/s/AbCdEf01XyZ" in ov
    assert "127.0.0.1" not in ov and "localhost" not in ov

    # ① wiki 模式返回 131003 时自动降级 single
    def on_131003(args: list[str], files: dict[str, str]):
        cmd = tuple(args[:2])
        if cmd == ("wiki", "+space-list"):
            return {"spaces": [{"space_id": "7001", "name": "情报局知识库"}]}
        if cmd == ("wiki", "+node-list"):
            return {"nodes": [{"node_token": "wikcnRoot1234", "obj_token": "doxcnRoot", "title": "每日风向标"}]}
        if cmd == ("docs", "+create") and "--parent-token" in args:
            return _lark_err("api", "structure limit exceeded", code=131003)
        if cmd == ("docs", "+create"):
            assert "127.0.0.1" not in files["report.md"]
            return {"document": {"document_id": "doxcnFallback", "url": "https://team.feishu.cn/docx/doxcnFallback"}}
        return {}

    fake = _FakeLark(on_131003)
    ch = FeishuDocChannel(_ctx(tmp_path / "fb1", {"mode": "wiki", "identity": "user"}))
    ch.cli, ch.retry_base_delay, ch.write_interval = LarkCli(path="C:/fake/lark-cli.exe", runner=fake), 0, 0
    res = _run(ch.send(_rich_report()))
    assert res.ok and res.url == "https://team.feishu.cn/docx/doxcnFallback"
    assert "降级" in res.detail

    # feishu_doc_fallback="none" 时不降级
    fake_no_fb = _FakeLark(on_131003)
    ch_no_fb = FeishuDocChannel(
        _ctx(tmp_path / "fb2", {"mode": "wiki", "identity": "user", "feishu_doc_fallback": "none"})
    )
    ch_no_fb.cli, ch_no_fb.retry_base_delay, ch_no_fb.write_interval = (
        LarkCli(path="C:/fake/lark-cli.exe", runner=fake_no_fb), 0, 0
    )
    res_no_fb = _run(ch_no_fb.send(_rich_report(report_id="rpt-no-fb")))
    assert not res_no_fb.ok

    # ② 重试命中已存在 pending 节点但缺 domain 时主动调 wiki +node-get 补齐
    node_get_called = {"n": 0}
    attempt = {"n": 0}

    def on_retry_domain(args: list[str], _files: dict[str, str]):
        cmd = tuple(args[:2])
        if cmd == ("wiki", "+space-list"):
            return {"spaces": [{"space_id": "7002", "name": "情报局知识库"}]}
        if cmd == ("wiki", "+node-list"):
            if "--parent-node-token" not in args:
                return {"nodes": [{"node_token": "wikcnRoot2", "obj_token": "doxcnR2", "title": "每日风向标"}]}
            if attempt["n"] == 0:
                return {"nodes": []}
            return {"nodes": [{"node_token": "wikcnDaySaved", "obj_token": "doxcnDaySaved",
                               "title": "2026-12-09（今日风向标）"}]}
        if cmd == ("docs", "+create"):
            attempt["n"] += 1
            raise LarkCliError("超时", kind="timeout", retryable=True)
        if cmd == ("wiki", "+node-get"):
            node_get_called["n"] += 1
            return {
                "space_id": "7002",
                "node_token": "wikcnDaySaved",
                "obj_token": "doxcnDaySaved",
                "url": "https://recovered.feishu.cn/wiki/wikcnDaySaved",
            }
        if cmd == ("docs", "+update"):
            return {"document": {"document_id": "doxcnDaySaved"}}
        return {}

    fake_dom = _FakeLark(on_retry_domain)
    ch_dom = FeishuDocChannel(_ctx(tmp_path / "dom", {"mode": "wiki", "identity": "user"}))
    ch_dom.cli, ch_dom.retry_base_delay, ch_dom.write_interval = (
        LarkCli(path="C:/fake/lark-cli.exe", runner=fake_dom), 0, 0
    )
    rep_no_art = _rich_report(report_id="rpt-dom", articles=[])
    r1 = _run(ch_dom.send(rep_no_art))
    assert not r1.ok and r1.retryable
    r2 = _run(ch_dom.send(rep_no_art))
    assert r2.ok and node_get_called["n"] >= 1
    assert r2.url == "https://recovered.feishu.cn/wiki/wikcnDaySaved"
    assert getattr(r2, "meta", {}).get("wiki_url") == "https://recovered.feishu.cn/wiki/wikcnRoot2"


# ---------------------------------------------------------------- 3. 全 9 外发通道手机直读 + 零回环死链

def test_feishu_webhook_mobile_schema2_card_and_no_loopback(tmp_path):
    http = _MockHTTP(lambda _r: _ok_json({"code": 0, "msg": "success"}))
    ch = FeishuWebhookChannel(_ctx(tmp_path, {"header_color": "turquoise"},
                                   {"webhook_url": FEISHU_HOOK, "sign_secret": "sec123"}))
    ch.transport, ch.retry_base_delay, ch.part_interval = http.transport, 0, 0

    # 无云文档且工作台为回环地址：0 死链、无按钮指向 127.0.0.1
    res = _run(ch.send(_rich_report(report_id="rpt-fw-1", doc_links={})))
    assert res.ok and res.parts == 1
    body = http.body()
    assert body["msg_type"] == "interactive"
    assert body["card"]["schema"] == "2.0"
    assert body["card"]["header"]["template"] == "turquoise"
    assert body["sign"] == gen_sign(int(body["timestamp"]), "sec123")
    raw = json.dumps(body, ensure_ascii=False)
    assert "127.0.0.1" not in raw and "localhost" not in raw
    assert "Cd01" in raw

    # 有飞书云文档时：卡片包含合法云文档按钮
    res2 = _run(ch.send(_rich_report(report_id="rpt-fw-2", doc_links={"feishu_doc": DOC_URL, "feishu_wiki": WIKI_ROOT_URL})))
    assert res2.ok
    raw2 = json.dumps(http.body(), ensure_ascii=False)
    assert DOC_URL in raw2 and "127.0.0.1" not in raw2


def test_feishu_app_mobile_digest_with_doc_url_and_no_loopback(tmp_path):
    fake = _FakeLark(lambda _a, _f: {"message_id": "om_m1"})
    ch = FeishuAppChannel(_ctx(tmp_path, {"target_type": "user_id", "target_id": "ou_m1"}))
    ch.cli, ch.retry_base_delay, ch.part_interval = LarkCli(path="C:/fake/lark-cli.exe", runner=fake), 0, 0
    res = _run(ch.send(_rich_report(doc_links={"feishu_doc": DOC_URL})))
    assert res.ok and res.external_id == "om_m1"
    md = fake.calls[0]["files"]["report.md"]
    assert DOC_URL in md and "127.0.0.1" not in md and "Cd01" in md


def test_serverchan_single_message_and_sc3_preserves_code_fences(tmp_path):
    sample = "标题行\n普通行\n```text\nhttps://pan.quark.cn/s/AbCd\n提取码：Xy89\n```\n后续行"
    expanded = expand_sc3_newlines(sample)
    assert "```text\nhttps://pan.quark.cn/s/AbCd\n提取码：Xy89\n```" in expanded
    assert "标题行\n\n普通行" in expanded

    http = _MockHTTP(lambda _r: _ok_json({"code": 0, "data": {"pushid": "p88"}}))
    ch = ServerChanChannel(_ctx(tmp_path, {"tags": "情报局"}, {"sendkey": "sctp99tKEY"}))
    ch.transport, ch.retry_base_delay, ch.part_interval = http.transport, 0, 0
    res = _run(ch.send(_rich_report()))
    assert res.ok and res.parts == 1 and len(http.requests) == 1
    desp = http.body()["desp"]
    assert len(desp.encode("utf-8")) <= 12000
    assert "127.0.0.1" not in desp
    assert "```text\nhttps://pan.quark.cn/s/AbCdEf01XyZ\n提取码：Cd01\n```" in desp


def test_pushplus_html_and_auto_strip_urls_retry_on_999(tmp_path):
    calls: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        calls.append(body)
        if len(calls) == 1:
            return _ok_json({"code": 999, "msg": "服务端校验未通过：包含受限外链"})
        return _ok_json({"code": 200, "msg": "ok", "data": "seq-999-ok"})

    http = _MockHTTP(handler)
    ch = PushPlusChannel(_ctx(tmp_path, {"channel": "wechat"}, {"token": "pp-tok"}))
    ch.transport, ch.retry_base_delay, ch.part_interval = http.transport, 0, 0
    res = _run(ch.send(_rich_report(doc_links={"feishu_doc": DOC_URL})))
    assert res.ok and res.external_id == "seq-999-ok" and "降级" in res.detail
    assert len(calls) == 2
    assert calls[0]["template"] == "html" and calls[1]["template"] == "html"
    assert "127.0.0.1" not in calls[0]["content"]
    assert "https://pan.quark.cn/s/AbCdEf01XyZ" in calls[0]["content"]
    # 第 2 次自动降级为脱敏去 URL 纯口令版：0 个 http/https URL，仍保留提取码
    assert "http://" not in calls[1]["content"] and "https://" not in calls[1]["content"]
    assert "Cd01" in calls[1]["content"]


def test_wxpusher_html_content_type_and_conditional_url(tmp_path):
    ok_resp = lambda _r: _ok_json({"code": 1000, "data": [{"uid": "u1", "code": 1000, "messageContentId": 42}]})

    # 仅含 127.0.0.1 dashboard_url：绝不传 payload["url"]
    http1 = _MockHTTP(ok_resp)
    ch1 = WxPusherChannel(_ctx(tmp_path / "w1", {"mode": "spt"}, {"spt": "SPT_a"}))
    ch1.transport, ch1.retry_base_delay, ch1.part_interval = http1.transport, 0, 0
    r1 = _run(ch1.send(_rich_report(report_id="rpt-wx-1", doc_links={})))
    assert r1.ok
    b1 = http1.body()
    assert b1["contentType"] == 2
    assert "url" not in b1
    assert "127.0.0.1" not in b1["content"]

    # 有合法非回环 doc_url 时才填 payload["url"]
    http2 = _MockHTTP(ok_resp)
    ch2 = WxPusherChannel(_ctx(tmp_path / "w2", {"mode": "spt"}, {"spt": "SPT_a"}))
    ch2.transport, ch2.retry_base_delay, ch2.part_interval = http2.transport, 0, 0
    r2 = _run(ch2.send(_rich_report(report_id="rpt-wx-2", doc_links={"feishu_doc": DOC_URL})))
    assert r2.ok
    b2 = http2.body()
    assert b2["contentType"] == 2 and b2["url"] == DOC_URL

    # 开启远程模式签发只读短链时，payload["url"] 填入带签名短链 /r/{id}?exp=&sig=
    remote_cfg = {
        "remote": {
            "mode": "lan",
            "public_base_url": "http://192.168.1.88:8765",
            "share_link_ttl_hours": 72,
            "share_signing_key": "k" * 32,
        },
        "delivery": {"hide_loopback_links": True},
    }
    http3 = _MockHTTP(ok_resp)
    ch3 = WxPusherChannel(_ctx(tmp_path / "w3", {"mode": "spt"}, {"spt": "SPT_a"}, app_config=remote_cfg))
    ch3.transport, ch3.retry_base_delay, ch3.part_interval = http3.transport, 0, 0
    r3 = _run(ch3.send(_rich_report(report_id="rpt-wx-3", doc_links={})))
    assert r3.ok
    b3 = http3.body()
    assert b3["url"].startswith("http://192.168.1.88:8765/r/rpt-wx-3?") and "sig=" in b3["url"]


def test_qq_onebot_three_styles_and_zero_loopback(tmp_path):
    ok_ob = lambda _r: _ok_json({"status": "ok", "retcode": 0, "data": {"message_id": 777}})

    # 1) 默认 image_brief：base64:// 高清 PNG 长图 + 3 行文字摘要
    http1 = _MockHTTP(ok_ob)
    ch1 = QQOneBotChannel(_ctx(tmp_path / "q1", {"target_type": "private", "target_id": "10001"}))
    ch1.transport, ch1.retry_base_delay, ch1.part_interval = http1.transport, 0, 0
    r1 = _run(ch1.send(_rich_report(report_id="rpt-qq-img")))
    assert r1.ok and len(http1.requests) >= 1
    last_body = http1.body(-1)
    segs = last_body["message"]
    img_segs = [s for s in segs if s["type"] == "image"]
    txt_segs = [s for s in segs if s["type"] == "text"]
    assert img_segs and img_segs[0]["data"]["file"].startswith("base64://")
    raw_png = base64.b64decode(img_segs[0]["data"]["file"].removeprefix("base64://"))
    assert raw_png.startswith(b"\x89PNG")
    assert txt_segs and len(txt_segs[0]["data"]["text"].splitlines()) <= 3
    assert "127.0.0.1" not in txt_segs[0]["data"]["text"]

    # 2) html_file：base64:// 传 report-mobile.html（并验证 1404 回退 file 段）
    def html_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/upload_private_file":
            return _ok_json({"status": "ok", "retcode": 0, "data": {"file_id": "f-1"}})
        return ok_ob(req)

    http2 = _MockHTTP(html_handler)
    ch2 = QQOneBotChannel(
        _ctx(tmp_path / "q2", {"target_type": "private", "target_id": "10001", "qq_style": "html_file"})
    )
    ch2.transport, ch2.retry_base_delay, ch2.part_interval = http2.transport, 0, 0
    r2 = _run(ch2.send(_rich_report(report_id="rpt-qq-html")))
    assert r2.ok and http2.requests[0].url.path == "/upload_private_file"
    up_body = http2.body(0)
    assert up_body["name"] == "report-mobile.html" and up_body["file"].startswith("base64://")
    decoded_html = base64.b64decode(up_body["file"].removeprefix("base64://")).decode("utf-8")
    assert "<html" in decoded_html.lower() and "127.0.0.1" not in decoded_html

    # 2b) html_file 当服务端返回 1404 时自动回退 file 消息段
    def html_1404_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/upload_private_file":
            return _ok_json({"status": "failed", "retcode": 1404, "message": "not supported"})
        return ok_ob(req)

    http2b = _MockHTTP(html_1404_handler)
    ch2b = QQOneBotChannel(
        _ctx(tmp_path / "q2b", {"target_type": "private", "target_id": "10001", "qq_style": "html_file"})
    )
    ch2b.transport, ch2b.retry_base_delay, ch2b.part_interval = http2b.transport, 0, 0
    r2b = _run(ch2b.send(_rich_report(report_id="rpt-qq-html-fb")))
    assert r2b.ok and http2b.requests[1].url.path == "/send_private_msg"
    assert http2b.body(1)["message"][0]["type"] == "file"
    assert http2b.body(1)["message"][0]["data"]["file"].startswith("base64://")

    # 3) compact_text：0 回环死链
    http3 = _MockHTTP(ok_ob)
    ch3 = QQOneBotChannel(
        _ctx(tmp_path / "q3", {"target_type": "private", "target_id": "10001", "qq_style": "compact_text"})
    )
    ch3.transport, ch3.retry_base_delay, ch3.part_interval = http3.transport, 0, 0
    r3 = _run(ch3.send(_rich_report(report_id="rpt-qq-txt")))
    assert r3.ok
    sent_text = http3.body(0)["message"][0]["data"]["text"]
    assert "127.0.0.1" not in sent_text
    parts = plan_qq_parts("段" * 12000, LOOPBACK_URL)
    assert all("127.0.0.1" not in p for p in parts)


def test_wecom_webhook_logical_chunks_max_two_and_no_loopback(tmp_path):
    http = _MockHTTP(lambda _r: _ok_json({"errcode": 0, "errmsg": "ok"}))
    ch = WecomWebhookChannel(_ctx(tmp_path, {}, {"webhook": "693a91f6-7xxx-4bc4"}))
    ch.transport, ch.retry_base_delay, ch.part_interval = http.transport, 0, 0
    res = _run(ch.send(_rich_report()))
    assert res.ok and 1 <= res.parts <= 2
    for req in http.requests:
        body = json.loads(req.content)
        content = body["markdown_v2"]["content"]
        assert len(content.encode("utf-8")) <= 4096
        assert "127.0.0.1" not in content
    combined = "\n".join(json.loads(r.content)["markdown_v2"]["content"] for r in http.requests)
    assert "https://pan.quark.cn/s/AbCdEf01XyZ" in combined and "Cd01" in combined


def test_email_smtp_mobile_inline_html_and_utf8_mobile_html_attachment(tmp_path):
    _FakeSMTP.sent = []
    ch = EmailSmtpChannel(
        _ctx(
            tmp_path,
            {"username": "sender@example.com", "recipients": "to@example.com", "attach_mobile_html": True},
            {"password": "auth"},
        )
    )
    ch.smtp_ssl_class, ch.smtp_class, ch.retry_base_delay = _FakeSMTP, _FakeSMTP, 0
    res = _run(ch.send(_rich_report()))
    assert res.ok and len(_FakeSMTP.sent) == 1
    _, _, _, msg = _FakeSMTP.sent[0]
    html_body = msg.get_body(("html",)).get_content()
    plain_body = msg.get_body(("plain",)).get_content()
    assert "max-width:640px" in html_body
    assert "127.0.0.1" not in html_body and "127.0.0.1" not in plain_body
    atts = list(msg.iter_attachments())
    mobile_atts = [a for a in atts if (a.get_filename() or "").endswith("report-mobile.html")]
    assert len(mobile_atts) == 1
    assert "情报局_" in (mobile_atts[0].get_filename() or "")
    raw_bytes = msg.as_bytes().decode("utf-8", errors="replace")
    assert "utf-8''" in raw_bytes.lower()
    import email
    import email.policy

    parsed = email.message_from_bytes(msg.as_bytes(), policy=email.policy.default)
    parsed_names = [a.get_filename() for a in parsed.iter_attachments()]
    assert any(n and n.startswith("情报局_") and n.endswith("report-mobile.html") for n in parsed_names)

    # 关闭 mobile_html 附件时不再附带
    _FakeSMTP.sent = []
    ch_off = EmailSmtpChannel(
        _ctx(
            tmp_path / "off",
            {"username": "sender@example.com", "recipients": "to@example.com", "attach_mobile_html": False},
            {"password": "auth"},
        )
    )
    ch_off.smtp_ssl_class, ch_off.smtp_class, ch_off.retry_base_delay = _FakeSMTP, _FakeSMTP, 0
    assert _run(ch_off.send(_rich_report(report_id="rpt-mail-off"))).ok
    atts_off = list(_FakeSMTP.sent[0][3].iter_attachments())
    assert not any((a.get_filename() or "").endswith("report-mobile.html") for a in atts_off)


def test_local_archive_writes_mobile_html_controlled_by_delivery_config(tmp_path):
    # 默认开启：生成 <report_id>.mobile.html
    ch_on = LocalArchiveChannel(_ctx(tmp_path / "on"))
    r_on = _run(ch_on.send(_rich_report(report_id="rpt-arc-on")))
    assert r_on.ok and "rpt-arc-on.mobile.html" in r_on.detail
    mobile_files = list((tmp_path / "on").rglob("rpt-arc-on.mobile.html"))
    assert len(mobile_files) == 1
    mobile_html = mobile_files[0].read_text(encoding="utf-8")
    assert "<!doctype html>" in mobile_html.lower() and "127.0.0.1" not in mobile_html

    # 全局配置关闭 delivery.mobile_html.enabled=False：不生成
    fake_cfg = {"delivery": {"mobile_html": {"enabled": False}}}
    ch_off = LocalArchiveChannel(_ctx(tmp_path / "off", app_config=fake_cfg))
    r_off = _run(ch_off.send(_rich_report(report_id="rpt-arc-off")))
    assert r_off.ok and "mobile.html" not in r_off.detail
    assert list((tmp_path / "off").rglob("rpt-arc-off.mobile.html")) == []
