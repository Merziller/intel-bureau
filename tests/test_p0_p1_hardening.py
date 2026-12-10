"""P0-1 ~ P0-4 与 P1-1 ~ P1-4 工业级根治回归测试。"""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import socket
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
from docx import Document
from fastapi.testclient import TestClient

from bureau.api import create_app
from bureau.cli import build_parser
from bureau.collectors.base import CollectorContext
from bureau.collectors.dingtalk_dws import DingTalkDwsCollector
from bureau.contracts import Attachment, GroupInfo, MessageKind, Platform, RawMessage
from bureau.core.doctor import run_checks
from bureau.core.logging import recent_logs
from bureau.llm.agy_cli import AgyCliProvider
from bureau.llm.base import LLMResult
from bureau.llm.factory import resolve_provider
from bureau.llm.openai_compat import OpenAICompatProvider
from bureau.pipeline import compose_media
from bureau.pipeline.models import Item, RunContext
from bureau.pipeline.render_page import render_page
from bureau.pipeline.report_model import build_context
from bureau.pipeline.runner import RunRequest
from bureau.pipeline.sections import build_sections
from bureau.research.links import enrich_link
from bureau.research.models import ResearchContext
from bureau.research.search import web_search

BASE = "http://127.0.0.1:8765"
TZ = ZoneInfo("Asia/Shanghai")
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def client(app):
    with TestClient(create_app(app, background=False), base_url=BASE) as c:
        c.headers["X-Bureau-Token"] = app.config.token
        yield c


# ---------------------------------------------------------------- P0-1：dws 真实子命令与参数校验

def test_p0_1_dws_real_commands_and_local_dry_run(tmp_path):
    seen: list[list[str]] = []

    async def fake_dws(argv, _timeout, _env):
        seen.append(list(argv))
        cmd = " ".join(argv)
        assert "chat group list" not in cmd
        assert "chat message list" not in cmd
        assert "--cursor" not in argv
        if "auth status" in cmd:
            return 0, json.dumps({"authenticated": True, "userName": "tester"}), ""
        if "+chat-list" in cmd:
            return 0, json.dumps({"chats": [{"openConversationId": "cid_real_1", "title": "测试群"}]}), ""
        if "+chat-messages" in cmd:
            return 0, json.dumps({
                "messages": [{
                    "messageId": "m_real_1",
                    "sendTime": "2026-12-02T10:15:00+08:00",
                    "msgType": "text",
                    "senderId": "u001",
                    "sender": "成员甲",
                    "text": "真实 dws 消息",
                }],
                "complete": True,
                "hasMore": False,
            }), ""
        raise AssertionError(f"unexpected dws command: {argv}")

    collector = DingTalkDwsCollector(
        CollectorContext(platform=Platform.DINGTALK, settings={"profile": "corp1"}, secrets={}, data_dir=tmp_path),
        runner=fake_dws, cli_path="dws",
    )
    assert asyncio.run(collector.health()).ok
    groups = asyncio.run(collector.list_groups())
    assert len(groups) == 1 and groups[0].native_id == "cid_real_1"
    res = asyncio.run(collector.fetch_messages(
        groups[0], datetime(2026, 12, 2, 0, 0, tzinfo=TZ), datetime(2026, 12, 3, 0, 0, tzinfo=TZ),
        cursor="tok_page_2", limit=120,
    ))
    assert len(res.messages) == 1 and res.messages[0].sender_name == "成员甲" and res.complete is True
    assert "--readonly" in seen[0]
    assert "+chat-list" in seen[1] and "--types" in seen[1] and "--page-size" in seen[1] and "--page-all" in seen[1]
    assert "+chat-messages" in seen[2] and "--conversation-id" in seen[2] and "--page-all" in seen[2]
    assert "--max-items" in seen[2] and "120" in seen[2] and "--page-token" in seen[2] and "tok_page_2" in seen[2]

    # 本机若安装了真实 dws CLI，执行 --dry-run 验证绝不出现未知子命令/非法标志（退出码 3）
    dws_bin = shutil.which("dws")
    if dws_bin:
        r_auth = subprocess.run(
            [dws_bin, "auth", "status", "--readonly", "--format", "json", "--dry-run"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
        assert r_auth.returncode == 0
        for argv in (
            [dws_bin, "chat", "+chat-list", "--types", "group", "--page-size", "100", "--page-all", "--format", "json", "--dry-run"],
            [dws_bin, "chat", "+chat-messages", "--conversation-id", "cid_dry_test",
             "--start", "2026-01-01T00:00:00+08:00", "--end", "2026-01-02T00:00:00+08:00",
             "--page-all", "--max-items", "50", "--format", "json", "--dry-run"],
        ):
            r = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
            out_all = (r.stdout or "") + (r.stderr or "")
            assert r.returncode != 3, f"dws 参数/子命令非法：{argv} -> {out_all}"
            assert "unknown subcommand" not in out_all.lower() and "unknown flag" not in out_all.lower()


# ---------------------------------------------------------------- P0-2：agy_cli -p 标志 + Windows AppData 隔离

def test_p0_2_agy_cli_headless_flag_and_windows_appdata_sandbox(tmp_path):
    agy = AgyCliProvider({"model": "gemini-2.5-pro", "use_json_schema": True}, {}, tmp_dir=tmp_path)
    args = agy.build_args("agy", schema={"type": "object", "properties": {"ok": {"type": "boolean"}}})
    assert args[0] == "agy"
    assert "-p" in args
    assert args[args.index("--output-format") + 1] == "json"
    assert args[args.index("--model") + 1] == "gemini-2.5-pro"
    assert "--json-schema" in args

    env = agy.sandbox_env({"PATH": "/usr/bin", "APPDATA": r"C:\Users\real\AppData\Roaming", "LOCALAPPDATA": r"C:\Users\real\AppData\Local"})
    root = agy.resolve_sandbox_dir()
    global_gemini = (Path.home() / ".gemini").resolve()
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "GEMINI_CLI_HOME", "GEMINI_CONFIG_DIR", "ANTIGRAVITY_HOME"):
        val = Path(env[key]).resolve()
        assert val.is_relative_to(root), f"{key} 未隔离在沙盒目录内：{val}"
        assert val != global_gemini and not val.is_relative_to(global_gemini)
        assert val.is_dir()
    assert "APPDATA" in agy.sandbox_login_hint() and ".gemini" in agy.sandbox_login_hint()


# ---------------------------------------------------------------- P0-3：涉密日志/SSE/媒体缓存/云端OCR/统计 0 泄漏

def test_p0_3_confidential_logs_sse_media_ocr_and_stats_zero_leak(app, client, monkeypatch, tmp_path):
    now = app.now()
    pub_g = GroupInfo(platform=Platform.WECHAT, native_id="10000881111@chatroom", name="公开创作实战群P03")
    nda_g = GroupInfo(platform=Platform.WECHAT, native_id="10000882222@chatroom", name="绝密NDA核心客户群P03")
    app.store.upsert_group(pub_g, whitelisted=True, confidential=False)
    app.store.upsert_group(nda_g, whitelisted=True, confidential=True)

    # 开启 media.ocr = "llm" + 云端同意，固定 llm.provider="offline" 保证离线规则确定性提取，验证涉密媒体硬禁云端视觉模型 OCR
    app.config.update_settings({
        "llm": {"provider": "offline"},
        "privacy": {"cloud_llm_consent": True},
        "media": {"enabled": True, "ocr": "llm"},
        "research": {"enabled": False},
    })

    pub_img_att = Attachment(kind="image", title="pub_chart.png", extra={"fetch": {"type": "mock", "id": "pub"}})
    nda_img_att = Attachment(kind="image", title="nda_contract.png", extra={"fetch": {"type": "mock", "id": "nda"}})

    msgs = [
        RawMessage(platform=Platform.WECHAT, group_native_id=pub_g.native_id, group_name=pub_g.name,
                   native_id="p03_1", sender_name="公开甲", sent_at=now - timedelta(hours=2),
                   kind=MessageKind.TEXT,
                   text="公开专题P03：分享一套可复现的夸克网盘拉新与副业工作流步骤，第一步整理模板，第二步矩阵分发，日增 300 粉 https://pan.quark.cn/s/PubP03Link 提取码 8866"),
        RawMessage(platform=Platform.WECHAT, group_native_id=pub_g.native_id, group_name=pub_g.name,
                   native_id="p03_1b", sender_name="公开丙", sent_at=now - timedelta(hours=1, minutes=57),
                   kind=MessageKind.TEXT, reply_to="p03_1",
                   text="补充第一步和第二步的参数设置，我们实测转化率达到 22%，成本 60 元，公开验证有效"),
        RawMessage(platform=Platform.WECHAT, group_native_id=pub_g.native_id, group_name=pub_g.name,
                   native_id="p03_2", sender_name="公开乙", sent_at=now - timedelta(hours=1, minutes=55),
                   kind=MessageKind.IMAGE, text="[图片] 公开收益截图", attachments=[pub_img_att]),
        RawMessage(platform=Platform.WECHAT, group_native_id=nda_g.native_id, group_name=nda_g.name,
                   native_id="n03_1", sender_name="签约甲方", sent_at=now - timedelta(hours=2),
                   kind=MessageKind.TEXT,
                   text="绝密代号OMEGA_9911：核心大客户独家签约报价流程教程，第一步内部核价毛利 70%，第二步法务复核签署，参考 https://example.org/nda-p03-sop"),
        RawMessage(platform=Platform.WECHAT, group_native_id=nda_g.native_id, group_name=nda_g.name,
                   native_id="n03_1b", sender_name="签约法务", sent_at=now - timedelta(hours=1, minutes=53),
                   kind=MessageKind.TEXT, reply_to="n03_1",
                   text="绝密代号OMEGA_9911 补充第二步参数配置与返点复盘数据，实测回款周期 15 天，预算 500000 元，仅限内部涉密内参"),
        RawMessage(platform=Platform.WECHAT, group_native_id=nda_g.native_id, group_name=nda_g.name,
                   native_id="n03_2", sender_name="签约甲方", sent_at=now - timedelta(hours=1, minutes=50),
                   kind=MessageKind.IMAGE, text="[图片] 绝密代号OMEGA_9911合同扫描件", attachments=[nda_img_att]),
    ]
    app.store.insert_messages(msgs, source="collect")

    fetched_calls: list[tuple[str, Path]] = []
    ocr_calls: list[tuple[Path, str]] = []

    async def fake_fetch_media(_cfg, _sec, _platform, attachment, dest_dir: Path):
        import io as _io
        from PIL import Image as _PILImage
        fname = str(attachment.get("title") or "img.png")
        out_path = Path(dest_dir) / fname
        out_path.parent.mkdir(parents=True, exist_ok=True)
        # 构造合法 640x480 >= 16KB PNG，通过图片质量漏斗（过滤 <15KB / <200px 表情包）以实测 OCR 隔离
        im = _PILImage.new("RGB", (640, 480), color=(42, 96, 168))
        buf = _io.BytesIO()
        im.save(buf, format="PNG")
        raw = buf.getvalue()
        if len(raw) < 18000:
            raw = raw + b"\x00" * (18000 - len(raw))
        out_path.write_bytes(raw)
        fetched_calls.append((fname, out_path))
        return SimpleNamespace(ok=True, path=str(out_path), mime="image/png", size=len(raw), width=640, height=480, filename=fname)

    async def fake_ocr_image(path: Path, *, mode: str, settings: dict, secrets: dict):
        ocr_calls.append((Path(path), mode))
        return "OCR 识别出的公开收益数据 1280 元"

    fake_media_mod = SimpleNamespace(fetch_media=fake_fetch_media, ocr_image=fake_ocr_image)
    monkeypatch.setattr(compose_media, "media_api", lambda: (fake_media_mod, ""))

    # 订阅公开 SSE 与涉密 SSE，同时跑完整管线
    pub_events: list[dict] = []
    nda_events: list[dict] = []

    async def run_and_capture():
        pub_sub = app.bus.subscribe(maxsize=2000, allow_confidential=False)
        nda_sub = app.bus.subscribe(maxsize=2000, allow_confidential=True)
        try:
            dto = await app.runner.run(RunRequest(demo=False, dry_run=True, window_hours=24, window_mode="fixed_hours"))
            while True:
                ev = await pub_sub.get(timeout=0.01)
                if ev is None:
                    break
                pub_events.append({"type": ev.type, "data": ev.data, "confidential": ev.confidential})
            while True:
                ev = await nda_sub.get(timeout=0.01)
                if ev is None:
                    break
                nda_events.append({"type": ev.type, "data": ev.data, "confidential": ev.confidential})
            return dto
        finally:
            pub_sub.close()
            nda_sub.close()

    dto = asyncio.run(run_and_capture())
    assert dto["status"] == "success", dto.get("error")

    nda_reports, nda_total = app.store.list_reports(confidential=1)
    assert nda_total == 1
    nda_rep = app.store.get_report(nda_reports[0]["id"])
    nda_items = app.store.report_items(nda_rep["id"], confidential=1)
    assert len(nda_items) >= 1
    nda_titles = [it["title"] for it in nda_items]
    forbidden_tokens = [nda_g.name, "OMEGA_9911", *nda_titles]

    # 1. 公开 SSE / 公开 run_logs / 公开 /api/logs 中 0 次出现涉密群名与涉密标题
    pub_sse_dump = json.dumps(pub_events, ensure_ascii=False)
    run_logs_db = app.store.run_logs(dto["id"])
    run_logs_api = client.get(f"/api/runs/{dto['id']}/logs").json()
    ring_logs_api = client.get("/api/logs", params={"limit": 500}).json()
    ring_logs_mem = recent_logs(limit=500)
    for surface_name, dump in (
        ("公开 SSE", pub_sse_dump),
        ("公开 run_logs DB", json.dumps(run_logs_db, ensure_ascii=False)),
        ("公开 /api/runs/{id}/logs", json.dumps(run_logs_api, ensure_ascii=False)),
        ("公开 /api/logs", json.dumps(ring_logs_api, ensure_ascii=False)),
        ("内存环形日志", json.dumps(ring_logs_mem, ensure_ascii=False)),
    ):
        for tok in forbidden_tokens:
            assert tok not in dump, f"{surface_name} 泄漏涉密标识：{tok}"
    # 涉密 SSE 确有涉密事件投递
    assert any(ev["confidential"] == 1 for ev in nda_events)

    # 2. 涉密媒体缓存目录严格隔离，且 0 次触发云端 LLM OCR
    conf_cache_root = (app.paths.media_cache / "confidential").resolve()
    # 验证直接调用 run_media 时（确保必有涉密图片引用），涉密图片落入 confidential/ 且 0 次触发 llm OCR
    rc_direct = RunContext(
        app=app, run_id="r-media-check", trigger="manual", schedule_id=None, dry_run=True, demo=False,
        start=now - timedelta(hours=24), end=now, platforms=[], group_keys=[], channel_ids=None, top_n=5,
        settings=app.config.settings, log=app.runner._rc.log if app.runner._rc else SimpleNamespace(
            info=lambda *a, **k: None, warn=lambda *a, **k: None, error=lambda *a, **k: None, log=lambda *a, **k: None
        ),
        items=[
            Item(
                id="it-nda-img", title="绝密图片话题", hook="涉密", summary="涉密", category="07 需求与机会",
                kind="需求机会", steps=[], tools=[], links=[], evidence=[], participants=["甲"], llm_scores={},
                risk_flags=[], tags=[], score=90.0, trend="new", confidential=1,
                media_refs=[{
                    "msg": "m_nda_1", "kind": "image", "name": "secret_nda_only.png", "why": "涉密合同",
                    "sender": "签约甲方", "group_name": nda_g.name, "group_key": nda_g.key,
                    "platform": "wechat", "sent_at": now.isoformat(), "message_id": "999",
                    "attachment": {"title": "secret_nda_only.png"},
                }],
            ),
            Item(
                id="it-pub-img", title="公开图片话题", hook="公开", summary="公开", category="01 工具与资源",
                kind="工具资源", steps=[], tools=[], links=[], evidence=[], participants=["乙"], llm_scores={},
                risk_flags=[], tags=[], score=85.0, trend="new", confidential=0,
                media_refs=[{
                    "msg": "m_pub_1", "kind": "image", "name": "public_only.png", "why": "公开截图",
                    "sender": "公开甲", "group_name": pub_g.name, "group_key": pub_g.key,
                    "platform": "wechat", "sent_at": now.isoformat(), "message_id": "998",
                    "attachment": {"title": "public_only.png"},
                }],
            ),
        ],
    )
    fetched_calls.clear()
    ocr_calls.clear()
    # 先清空公开缓存目录便于精准断言
    for p in list(app.paths.media_cache.glob("*")):
        if p.name != "confidential" and p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
    asyncio.run(compose_media.run_media(rc_direct))
    by_name = {name: path.resolve() for name, path in fetched_calls}
    assert "secret_nda_only.png" in by_name and by_name["secret_nda_only.png"].is_relative_to(conf_cache_root)
    assert "public_only.png" in by_name and not by_name["public_only.png"].is_relative_to(conf_cache_root)
    # 公开缓存目录下绝不能出现涉密文件
    pub_files = [p.name for p in app.paths.media_cache.rglob("*") if p.is_file() and not p.resolve().is_relative_to(conf_cache_root)]
    assert "secret_nda_only.png" not in pub_files
    # 涉密图片 0 次触发云端 LLM OCR，公开图片触发 1 次
    assert all(p.name != "secret_nda_only.png" for p, _mode in ocr_calls)
    assert any(p.name == "public_only.png" and mode == "llm" for p, mode in ocr_calls)

    # 3. 涉密内参 overview_blocks 与 stats 绝不串台公开 rc.stats / 公开 judgments / 公开 summary
    pub_reports, _ = app.store.list_reports(confidential=0)
    pub_rep = app.store.get_report(pub_reports[0]["id"])
    nda_overview_md = (nda_rep.get("v2_data") or {}).get("sections", {}).get("overview", "")
    pub_summary = (pub_rep.get("v2_data") or {}).get("summary", "")
    assert "公开创作实战群P03" not in nda_overview_md
    if pub_summary:
        assert pub_summary not in nda_overview_md
    assert nda_rep["stats"].get("messages_raw", 0) == 3
    assert pub_rep["stats"].get("messages_raw", 0) == 3


# ---------------------------------------------------------------- P0-4：跨仓 Token + 零 Demo 污染

def test_p0_4_env_token_auth_and_zero_demo_pollution(app, monkeypatch):
    # 1. INTEL_BUREAU_TOKEN 环境变量免手工同步即可通过鉴权，同时保留 secrets.yaml token 兼容
    env_tok = "env-opc-commander-token-20261202"
    monkeypatch.setenv("INTEL_BUREAU_TOKEN", env_tok)
    assert env_tok in app.config.accepted_tokens()
    assert app.config.token in app.config.accepted_tokens()
    assert env_tok in app.config.secret_values()

    with TestClient(create_app(app, background=False), base_url=BASE) as c:
        assert c.get("/api/v2/netdisk-feed", params={"confidential": "0"}).status_code == 401
        assert c.get("/api/v2/netdisk-feed", params={"confidential": "0"}, headers={"X-Bureau-Token": "wrong-tok"}).status_code == 401
        assert c.get("/api/v2/netdisk-feed", params={"confidential": "0"}, headers={"X-Bureau-Token": env_tok}).status_code == 200
        assert c.get("/api/v2/netdisk-feed", params={"confidential": "0"}, headers={"X-Bureau-Token": app.config.token}).status_code == 200

        # 2. 写入 Demo 假网盘群、非白名单群、Demo 假知识库与 Demo 假报告条目
        now = app.now()
        demo_g = GroupInfo(platform=Platform.DEMO, native_id="demo_netdisk_1", name="演示虚构网盘群")
        unwl_g = GroupInfo(platform=Platform.WECHAT, native_id="10000999999@chatroom", name="未加白名单群")
        app.store.upsert_group(demo_g, is_demo=True, whitelisted=True, confidential=False)
        app.store.upsert_group(unwl_g, is_demo=False, whitelisted=False, confidential=False)
        app.store.insert_messages([
            RawMessage(platform=Platform.DEMO, group_native_id=demo_g.native_id, group_name=demo_g.name,
                       native_id="dm1", sender_name="虚构群友", sent_at=now - timedelta(minutes=5),
                       text="DEMO_POLLUTION_999 假网盘 https://pan.quark.cn/s/FakeDemoQuark999 提取码 dm99"),
            RawMessage(platform=Platform.WECHAT, group_native_id=unwl_g.native_id, group_name=unwl_g.name,
                       native_id="uw1", sender_name="路人", sent_at=now - timedelta(minutes=4),
                       text="UNWHITELISTED_888 https://pan.baidu.com/s/1UnwlBaidu888 提取码 uw88"),
        ], source="collect")
        demo_kb_id, _ = app.store.kb_upsert(
            "demo",
            {"title": "DEMO_POLLUTION_999 演示知识库", "category": "10 网盘拉新与副业实操", "tags": ["演示"],
             "hook": "DEMO_POLLUTION_999", "body_md": "DEMO_POLLUTION_999 假内容", "keywords": ["演示"],
             "sources": [], "confidential": 0},
            day=now.strftime("%Y-%m-%d"), report_id="rpt-demo-1", confidential=0,
        )
        app.store.save_report(
            {"id": "rpt-demo-1", "run_id": "run-demo-1", "title": "演示报告", "date_label": now.strftime("%Y-%m-%d"),
             "window_label": "24h", "window_start": (now - timedelta(hours=24)).isoformat(), "window_end": now.isoformat(),
             "is_demo": True, "full_md": "DEMO_POLLUTION_999", "confidential": 0},
            [{"id": "item-demo-1", "rank": 1, "title": "DEMO_POLLUTION_999 假条目", "category": "10 网盘拉新与副业实操",
              "kind": "教程方法", "score": 90.0, "trend": "new", "is_headline": True, "is_feature": True,
              "hook": "DEMO_POLLUTION_999", "summary": "假总结", "confidential": 0}],
        )

        # T04：生产网盘进货流返回 0 条 Demo 与 0 条非白名单数据
        feed = c.get("/api/v2/netdisk-feed", params={"confidential": "0", "limit": 50},
                     headers={"X-Bureau-Token": env_tok}).json()
        assert feed["ok"] is True and feed["items"] == []

        # T05（GET & POST）：空关键词、Demo 关键词、强塞 Demo item_ids 均返回 0 条 Demo 数据
        g_empty = c.get("/api/v2/export-docx", params={"confidential": "0"}, headers={"X-Bureau-Token": env_tok})
        assert g_empty.status_code == 200 and g_empty.headers["x-matched-count"] == "0"
        assert "DEMO_POLLUTION_999" not in "\n".join(p.text for p in Document(io.BytesIO(g_empty.content)).paragraphs)

        g_kw = c.get("/api/v2/export-docx", params={"confidential": "0", "q": "DEMO_POLLUTION_999"},
                     headers={"X-Bureau-Token": env_tok})
        assert g_kw.status_code == 200 and g_kw.headers["x-matched-count"] == "0"

        p_demo = c.post(
            "/api/v2/export-docx",
            params={"confidential": "0"},
            headers={"X-Bureau-Token": env_tok},
            json={"confidential": 0, "topic": "DEMO_POLLUTION_999", "item_ids": ["item-demo-1", demo_kb_id]},
        )
        assert p_demo.status_code == 200 and p_demo.json()["matched_count"] == 0


# ---------------------------------------------------------------- P1-1：双分徽标离线 HTML 渲染

def test_p1_1_dual_score_badges_in_offline_html(app):
    now = app.now()
    it = Item(
        id="it-dual-html", title="夸克网盘拉新与号池变现实战", hook="高商业热度但伴随合规风险",
        summary="实操总结", category="10 网盘拉新与副业实操", kind="数据复盘",
        steps=["步骤1"], tools=["Python"], links=[], evidence=[], participants=["甲"],
        llm_scores={}, risk_flags=["合规风险"], tags=["拉新"], score=88.5, trend="new",
        is_headline=True, is_feature=True, seq=1, arbitrage_score=86.5, compliance_risk_score=72.0,
        article={"title": "夸克网盘拉新与号池变现实战", "hook": "高商业热度但伴随合规风险",
                 "background": ["背景说明"], "practice": ["步骤1"], "practice_kind": "steps",
                 "research": [], "scope": "适用范围", "cost": "成本说明", "risk_note": "合规提示", "sources": []},
    )
    rc = RunContext(
        app=app, run_id="r-html", trigger="manual", schedule_id=None, dry_run=True, demo=False,
        start=now - timedelta(hours=24), end=now, platforms=[], group_keys=[], channel_ids=None, top_n=5,
        settings=app.config.settings, log=None,  # type: ignore[arg-type]
        items=[it], stats={"messages_raw": 10, "messages_clean": 8, "snr": 0.8, "top_groups": [], "by_platform": []},
    )
    ctx = build_context(rc, items_override=[it], confidential=0, report_id_override="rpt-dual-1")
    model = build_sections(rc, [it], "rpt-dual-1", confidential=0)
    html = render_page(ctx, model)
    assert "商业热度 86.5" in html and "合规风险 72" in html
    assert "badge arb" in html and "badge comp comp-high" in html


# ---------------------------------------------------------------- P1-2：国内可达检索源 + 激活模型提炼记账 + GitHub 预算护栏

def test_p1_2_search_china_fallback_llm_refine_and_github_budget(tmp_path):
    async def fake_resolver(_host: str, _port: int = 443) -> list[str]:
        return ["202.89.233.100"]

    seen_urls: list[str] = []
    usage_log: list[tuple[int, int, float]] = []

    class TrackingLLM:
        name = "magpie_active"

        def __init__(self):
            self.calls = 0

        async def complete_json(self, _sys, _usr, _schema=None, **kw):
            self.calls += 1
            if kw.get("task") == "research_search_refine":
                return LLMResult(
                    text='{"items": [{"index": 0, "summary": "模型提炼后的核心要点：柯桥轻纺爆款测款 SOP"}]}',
                    parsed={"items": [{"index": 0, "summary": "模型提炼后的核心要点：柯桥轻纺爆款测款 SOP"}]},
                    usage={"input_tokens": 180, "output_tokens": 45}, cost=0.02, provider=self.name, model="gpt-5.4",
                )
            return LLMResult(
                text='{"cn_summary": "中文提炼仓库简介", "highlights": ["高效"]}',
                parsed={"cn_summary": "中文提炼仓库简介", "highlights": ["高效"]},
                usage={"input_tokens": 90, "output_tokens": 30}, cost=0.01, provider=self.name, model="gpt-5.4",
            )

    bing_html = (
        '<html><body><ol id="b_results"><li class="b_algo">'
        '<h2><a href="https://example.cn/fabric">轻纺面料爆款指南</a></h2>'
        '<div class="b_caption"><p>原始简短摘要</p></div>'
        '</li></ol></body></html>'
    )

    def handler(req: httpx.Request) -> httpx.Response:
        seen_urls.append(str(req.url))
        if req.url.host == "cn.bing.com":
            return httpx.Response(200, text=bing_html, headers={"content-type": "text/html; charset=utf-8"})
        if req.url.host == "api.github.com":
            return httpx.Response(200, json={
                "full_name": "heyang/demo", "stargazers_count": 321, "language": "Python",
                "description": "Awesome open source toolkit",
            })
        return httpx.Response(404)

    llm = TrackingLLM()
    ctx = ResearchContext(
        settings={"privacy": {"cloud_llm_consent": True}, "research": {"enabled": True, "provider": "follow_llm"},
                  "llm": {"provider": "anthropic"}},
        secrets={}, data_dir=tmp_path / "r1", max_searches=10, max_fetches=10,
        transport=httpx.MockTransport(handler), resolver=fake_resolver,
        llm_provider=llm, usage_callback=lambda ti, to, c: usage_log.append((ti, to, c)),
        budget_check=lambda: False,
    )
    hits = asyncio.run(web_search(ctx, "柯桥轻纺测款", count=3))
    assert any("cn.bing.com" in u for u in seen_urls)
    assert len(hits) == 1 and hits[0].url == "https://example.cn/fabric"
    assert "模型提炼后的核心要点" in hits[0].summary
    assert llm.calls == 1 and ctx.llm_tokens_in == 180 and ctx.llm_tokens_out == 45
    assert usage_log == [(180, 45, 0.02)]

    # GitHub 增强默认解耦同步 LLM 调用（0 额外调用），显式调用 _summarize_github_with_active_llm 时正常提炼记账
    from bureau.research.links import _summarize_github_with_active_llm

    gh1_raw = asyncio.run(enrich_link(ctx, "https://github.com/heyang/demo"))
    assert gh1_raw.ok and gh1_raw.description == "Awesome open source toolkit"
    assert llm.calls == 1
    gh1 = asyncio.run(_summarize_github_with_active_llm(ctx, gh1_raw))
    assert gh1.ok and gh1.description == "中文提炼仓库简介"
    assert llm.calls == 2 and ctx.llm_tokens_in == 270 and ctx.llm_tokens_out == 75
    assert usage_log[-1] == (90, 30, 0.01)

    # 触发预算护栏时，GitHub 提炼必须被拦截（不调用模型，保留原始简介）
    ctx_capped = ResearchContext(
        settings={"research": {"github_enrich": True}}, secrets={}, data_dir=tmp_path / "r2",
        max_searches=10, max_fetches=10,
        transport=httpx.MockTransport(handler), resolver=fake_resolver,
        llm_provider=llm, budget_check=lambda: True,
    )
    gh2_raw = asyncio.run(enrich_link(ctx_capped, "https://github.com/heyang/demo"))
    gh2 = asyncio.run(_summarize_github_with_active_llm(ctx_capped, gh2_raw))
    assert gh2.ok and gh2.description == "Awesome open source toolkit"
    assert llm.calls == 2  # 0 新增调用


# ---------------------------------------------------------------- P1-3：企微拖拽上传 + CLI 5 平台

def test_p1_3_wecom_drag_import_and_cli_platforms(client):
    ts_ms = int(datetime(2026, 12, 2, 14, 0, tzinfo=TZ).timestamp() * 1000)
    payload = json.dumps({
        "chatdata": [{
            "msgid": "wc_drag_1", "action": "send", "from": "u_sales", "from_name": "销售甲",
            "roomid": "wr_nda_99", "roomname": "企微大客户NDA群", "msgtime": ts_ms,
            "msgtype": "text", "text": {"content": "企微拖拽上传涉密合同草稿"},
        }]
    }, ensure_ascii=False).encode("utf-8")

    resp = client.post(
        "/api/import",
        files={"file": ("wecom_archive.json", payload, "application/json")},
        data={"platform": "wecom", "confidential": "true"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["imported"] == 1 and body["format"] == "wecom_archive_json"
    assert body["group"]["platform"] == "wecom" and body["group"]["confidential"] is True

    parser = build_parser()
    for p in ("wechat", "qq", "feishu", "dingtalk", "wecom"):
        ns = parser.parse_args(["groups", "refresh", "--platform", p])
        assert ns.platform == p


# ---------------------------------------------------------------- P1-4：默认预设 magpie / 探活 / qrcode 400 / doctor / sync 脚本

def test_p1_4_defaults_probe_qrcode_validation_doctor_and_sync_script(app, client, monkeypatch):
    # 1. 默认提供方为 offline（严格锁模零配置安全启动），openai_compat 默认预设为 magpie
    assert app.config.get("llm.provider") == "offline"
    assert app.config.get("llm.openai_compat.preset") == "magpie"
    assert OpenAICompatProvider({}, {}).base_url == "http://127.0.0.1:3425/v1"
    assert OpenAICompatProvider({}, {}).model == ""

    # 2. 旧版 auto 不跨通道偷跳；显式选 openai_compat + magpie + 具体模型名则直接就绪（无需云端同意）
    app.config.update_settings({"llm": {"provider": "auto"}})
    r_auto = resolve_provider(app)
    assert r_auto.provider.name == "offline" and r_auto.legacy_auto is True and r_auto.ready is False

    app.config.update_settings({"llm": {"provider": "openai_compat", "openai_compat": {"preset": "magpie", "model": "gptfree-pool/gpt-6-mini"}}})
    r_up = resolve_provider(app)
    assert r_up.ready is True and r_up.provider.name == "openai_compat" and r_up.provider.base_url == "http://127.0.0.1:3425/v1"

    # 3. POST /api/v2/cli/qrcode 非法 box_size / border 返回 400 绝不 500
    for bad_body in (
        {"url": "https://example.com/qr", "box_size": "abc"},
        {"url": "https://example.com/qr", "box_size": 0},
        {"url": "https://example.com/qr", "box_size": 999},
        {"url": "https://example.com/qr", "border": -1},
        {"url": "https://example.com/qr", "border": "bad"},
        {"url": "https://example.com/qr", "box_size": True},
    ):
        r = client.post("/api/v2/cli/qrcode", json=bad_body)
        assert r.status_code == 400, f"{bad_body} 应返 400，实际 {r.status_code}"

    # 4. doctor 补检 qrcode/docx/PIL 与 codex_cli/agy_cli
    checks = {c["id"]: c for c in asyncio.run(run_checks(app))}
    assert checks["deps"]["status"] == "ok"
    assert "llm.codex_cli" in checks and "llm.agy_cli" in checks

    # 5. sync-to-live.ps1 根级目录仅以完整路径加入 /XD，不再传入裸 "data" 误伤 web/src/mock/data
    ps_text = (ROOT / "scripts" / "sync-to-live.ps1").read_text(encoding="utf-8")
    assert "$RootExcludedDirs" in ps_text
    assert 'foreach ($d in $RootExcludedDirs)' in ps_text
    assert '$xdArgs += (Join-Path $srcFull $d)' in ps_text
