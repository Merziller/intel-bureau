"""v2.1 全部 11 项深度升级、涉密四闸隔离全链路 0 泄漏与总控台 T04/T05 跨进程契约测试。"""

from __future__ import annotations

import asyncio
import io
import json
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import unquote
from zoneinfo import ZoneInfo

import httpx
import pytest
from docx import Document
from fastapi.testclient import TestClient
from PIL import Image

from bureau.api import create_app
from bureau.api.overview import live_stats
from bureau.collectors.base import CollectorContext
from bureau.collectors.dingtalk_dws import DingTalkDwsCollector
from bureau.collectors.wecom_archive import WeComArchiveCollector
from bureau.contracts import GroupInfo, Platform, RawMessage
from bureau.core.constants import CONFIDENTIAL_WATERMARK
from bureau.core.db import Database
from bureau.core.schema import LATEST_VERSION, SCHEMA_V1
from bureau.core.taxonomy import load_taxonomy
from bureau.llm.agy_cli import AgyCliProvider
from bureau.llm.base import LLMError, LLMResult
from bureau.llm.codex_cli import CodexCliProvider
from bureau.llm.openai_compat import PRESETS
from bureau.pipeline import b2
from bureau.pipeline.merge import cluster, topic_groups
from bureau.pipeline.models import Candidate, Item, RunContext
from bureau.pipeline.runner import RunRequest
from bureau.pipeline.score import calc_arbitrage_score, calc_compliance_risk_score, select_v2
from bureau.pipeline.stats import baseline_counts, clear_base_cache
from bureau.research.links import enrich_link
from bureau.research.models import ResearchContext
from bureau.research.search import resolve_search_mode, web_search
from tests.factories import cand

BASE = "http://127.0.0.1:8765"
TZ = ZoneInfo("Asia/Shanghai")
ROOT = Path(__file__).resolve().parents[1]
DUAL_COPYRIGHT = "Copyright (c) 2026 绍兴市柯桥区禾杨智绘软件开发工作室 (Heyang Zhihui Software Studio) & Merziller."


@pytest.fixture
def client(app):
    with TestClient(create_app(app, background=False), base_url=BASE) as c:
        c.headers["X-Bureau-Token"] = app.config.token
        yield c


# ---------------------------------------------------------------- 项 1：双版权 & 安全同步脚本

def test_item01_dual_copyright_and_sync_script_guards():
    for rel in ("LICENSE", "NOTICE", "README.md"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert DUAL_COPYRIGHT in text, f"{rel} 缺少双主体版权声明"
    script = (ROOT / "scripts" / "sync-to-live.ps1").read_text(encoding="utf-8")
    for token in ('"data"', '"secrets.yaml"', '".venv"', '".git"', "-DryRun", "Get-SafeHash"):
        assert token in script, f"sync-to-live.ps1 缺少关键保护项：{token}"
    # 去掉 PowerShell <# ... #> 块注释与 # 行注释后，严禁出现破坏性镜像参数
    import re
    no_block = re.sub(r"<#.*?#>", "", script, flags=re.S)
    for line in no_block.splitlines():
        code = line.split("#", 1)[0]
        assert "/MIR" not in code.upper() and "/PURGE" not in code.upper()


# ---------------------------------------------------------------- 项 2：模型预设与 CLI 通道

def test_item02_presets_top_and_cli_providers(tmp_path):
    keys = list(PRESETS.keys())
    assert keys[0] == "magpie" and PRESETS["magpie"]["base_url"] == "http://127.0.0.1:3425/v1"
    assert keys[1] == "heyang" and PRESETS["heyang"]["base_url"] == "https://api.heyangai.com/v1"

    # Codex CLI 只读沙盒命令参数与 JSONL 解析
    codex = CodexCliProvider({"model": "gpt-5.4"}, {}, tmp_dir=tmp_path)
    args = codex.build_args("codex")
    assert "exec" in args and "--sandbox" in args and "read-only" in args and "--json" in args
    jsonl = "\n".join([
        json.dumps({"type": "turn.started", "model": "gpt-5.4"}),
        json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": '{"ok": true}'}}),
        json.dumps({"type": "turn.completed", "usage": {"input_tokens": 120, "output_tokens": 30}}),
    ])
    res = codex.parse_output(jsonl, "", 0, 0.4)
    assert res.parsed == {"ok": True} and res.usage == {"input_tokens": 120, "output_tokens": 30}

    # Agy CLI 强制独立隔离沙盒，严禁污染全局 ~/.gemini/
    agy = AgyCliProvider({}, {}, tmp_dir=tmp_path)
    sdir = agy.resolve_sandbox_dir()
    assert sdir.is_relative_to(tmp_path.resolve())
    env = agy.sandbox_env({"PATH": "/usr/bin"})
    global_gemini = (Path.home() / ".gemini").resolve()
    for env_key in ("HOME", "USERPROFILE", "GEMINI_CLI_HOME", "GEMINI_CONFIG_DIR", "ANTIGRAVITY_HOME"):
        assert Path(env[env_key]).resolve() != global_gemini
        assert not Path(env[env_key]).resolve().is_relative_to(global_gemini)

    # 误配全局 ~/.gemini 或主目录立即拒绝
    for bad_dir in (str(Path.home() / ".gemini"), str(Path.home() / ".gemini" / "sub"), str(Path.home())):
        bad_agy = AgyCliProvider({"sandbox_dir": bad_dir}, {}, tmp_dir=tmp_path)
        with pytest.raises(LLMError):
            bad_agy.resolve_sandbox_dir()
        ok, why = bad_agy.ready()
        assert ok is False and ".gemini" in why


# ---------------------------------------------------------------- 项 3：解除专题篇数死锁 + 预算护栏

def test_item03_unlimited_features_and_budget_guardrails(app, client):
    assert app.config.get("pipeline.max_features") == 0
    assert app.config.get("pipeline.max_tokens_per_run") == 500000
    assert app.config.get("pipeline.max_duration_sec") == 1800

    assert client.put("/api/settings", json={"pipeline": {"max_features": 0}}).status_code == 200
    assert client.put("/api/settings", json={"pipeline": {"max_features": 200}}).status_code == 200
    assert client.put("/api/settings", json={"pipeline": {"max_features": 201}}).status_code == 400
    assert client.put("/api/settings", json={"pipeline": {"max_features": -1}}).status_code == 400

    # max_features=0：25 个高质量话题自动全部独立成篇（不再被旧上限 12/20 截断）
    items = [
        Item(
            id=f"it-{i}", title=f"独立高质量话题{i:02d}", hook="可复现步骤", summary="完整实操总结",
            category="10 网盘拉新与副业实操", kind="教程方法", steps=["步骤一", "步骤二"],
            tools=["Python"], links=[], evidence=[{"msg": "m1", "quote": "原文1"}, {"msg": "m2", "quote": "原文2"}],
            participants=["甲"], llm_scores={}, risk_flags=[], tags=["副业"], score=90 - i * 0.5, trend="new",
        )
        for i in range(25)
    ]
    select_v2(items, top_n=5, max_features=0, policy="label")
    feats = [it for it in items if it.is_feature]
    assert len(feats) == 25 and [it.seq for it in feats] == list(range(1, 26))

    # 单轮 token 预算护栏
    rc_tok = RunContext(
        app=app, run_id="r-tok", trigger="manual", schedule_id=None, dry_run=True, demo=False,
        start=datetime(2026, 12, 1, tzinfo=TZ), end=datetime(2026, 12, 2, tzinfo=TZ),
        platforms=[], group_keys=[], channel_ids=None, top_n=5,
        settings={"pipeline": {"max_tokens_per_run": 1000, "max_duration_sec": 0}, "llm": {"max_cost_cny": 0}},
        log=None,  # type: ignore[arg-type]
    )
    rc_tok.add_usage(600, 500, 0.0)
    assert rc_tok.budget_exhausted() == (True, True)
    assert "token" in (rc_tok.budget_reason() or "")

    # 单轮时长预算护栏
    rc_dur = RunContext(
        app=app, run_id="r-dur", trigger="manual", schedule_id=None, dry_run=True, demo=False,
        start=datetime(2026, 12, 1, tzinfo=TZ), end=datetime(2026, 12, 2, tzinfo=TZ),
        platforms=[], group_keys=[], channel_ids=None, top_n=5,
        settings={"pipeline": {"max_tokens_per_run": 0, "max_duration_sec": 10}, "llm": {"max_cost_cny": 0}},
        log=None,  # type: ignore[arg-type]
        started_monotonic=time.monotonic() - 15,
    )
    assert rc_dur.budget_exhausted() == (True, True)
    assert "耗时" in (rc_dur.budget_reason() or "")


# ---------------------------------------------------------------- 项 4：联网搜索解绑 DeepSeek

def test_item04_research_search_follow_llm_magpie_and_generic(tmp_path):
    async def fake_resolver(_host: str, _port: int = 443) -> list[str]:
        return ["93.184.216.34"]

    # 1. 显式选择 provider="magpie" -> 走本机 Magpie 搜索且绝不误发 research.deepseek_api_key
    def magpie_handler(req: httpx.Request) -> httpx.Response:
        assert str(req.url) == "http://127.0.0.1:3425/v1/tools/search"
        assert req.headers.get("authorization") is None
        return httpx.Response(200, json={"results": [
            {"title": "Magpie 检索结果", "url": "https://example.org/magpie", "summary": "号池命中摘要"}
        ]})

    ctx_magpie = ResearchContext(
        settings={"privacy": {"cloud_llm_consent": True}, "research": {"enabled": True, "provider": "magpie"},
                  "llm": {"provider": "openai_compat", "openai_compat": {"preset": "magpie", "model": "test-m"}}},
        secrets={"research": {"deepseek_api_key": "sk-test-ds-must-not-leak"}},
        data_dir=tmp_path / "m", max_searches=10, max_fetches=10,
        transport=httpx.MockTransport(magpie_handler), resolver=fake_resolver,
    )
    assert resolve_search_mode(ctx_magpie) == "magpie"
    hits = asyncio.run(web_search(ctx_magpie, "夸克网盘拉新实战", count=3))
    assert len(hits) == 1 and hits[0].title == "Magpie 检索结果"

    # 2. follow_llm（默认）无论主模型是 DeepSeek / Magpie / Anthropic，均走免费内置通用抓取，绝不暗扣 DeepSeek 费
    ddg_html = (
        '<html><body><a class="result__a" href="https://example.org/guide">通用抓取教程</a>'
        '<div class="result__snippet">不依赖 DeepSeek API 的通用摘要</div></body></html>'
    )

    def generic_handler(req: httpx.Request) -> httpx.Response:
        assert "deepseek.com" not in str(req.url)
        return httpx.Response(200, text=ddg_html, headers={"content-type": "text/html; charset=utf-8"})

    ctx_generic = ResearchContext(
        settings={"privacy": {"cloud_llm_consent": True}, "research": {"enabled": True, "provider": "follow_llm"},
                  "llm": {"provider": "openai_compat", "openai_compat": {"preset": "deepseek", "model": "deepseek-chat"}}},
        secrets={"llm": {"openai_compat": {"api_key": "sk-ds-main-key"}}},
        data_dir=tmp_path / "g", max_searches=10, max_fetches=10,
        transport=httpx.MockTransport(generic_handler), resolver=fake_resolver,
    )
    assert resolve_search_mode(ctx_generic) == "generic_web"
    hits2 = asyncio.run(web_search(ctx_generic, "轻纺面料电商测款", count=3))
    assert len(hits2) == 1 and hits2[0].url == "https://example.org/guide" and ctx_generic.cost_usd == 0.0


# ---------------------------------------------------------------- 项 5：GitHub 补全解绑 DeepSeek

def test_item05_github_enrich_og_fallback_and_active_llm(tmp_path):
    assert "llm.anthropic" in b2.research_secret_sections({"llm": {"provider": "anthropic"}})

    async def fake_resolver(_host: str, _port: int = 443) -> list[str]:
        return ["140.82.121.4"]

    class ActiveLLM:
        name = "heyang_active_llm"

        async def complete_json(self, _sys, _usr, _schema=None, **_kw):
            return LLMResult(
                text='{"cn_summary": "轻量多模态自动化工作流引擎", "highlights": ["零依赖", "支持本地号池"]}',
                parsed={"cn_summary": "轻量多模态自动化工作流引擎", "highlights": ["零依赖", "支持本地号池"]},
                provider=self.name, model="gpt-5.4",
            )

    # 1. 直拉 api.github.com + 激活模型提炼中文简介与卖点
    def api_ok(req: httpx.Request) -> httpx.Response:
        assert "api.github.com/repos/demo/flow" in str(req.url)
        return httpx.Response(200, json={
            "full_name": "demo/flow", "stargazers_count": 4321, "language": "Python",
            "description": "Lightweight multimodal automation engine",
        })

    from bureau.research.links import _summarize_github_with_active_llm

    ctx1 = ResearchContext(
        settings={"research": {"github_enrich": True}}, secrets={}, data_dir=tmp_path / "gh1",
        max_searches=10, max_fetches=10,
        transport=httpx.MockTransport(api_ok), resolver=fake_resolver, llm_provider=ActiveLLM(),
    )
    m1_raw = asyncio.run(enrich_link(ctx1, "https://github.com/demo/flow"))
    assert m1_raw.ok and m1_raw.meta["stars"] == 4321 and m1_raw.meta["language"] == "Python"
    assert m1_raw.description == "Lightweight multimodal automation engine"
    m1 = asyncio.run(_summarize_github_with_active_llm(ctx1, m1_raw))
    assert m1.description == "轻量多模态自动化工作流引擎"
    assert m1.meta["highlights"] == ["零依赖", "支持本地号池"]
    assert m1.meta["summarized_by"] == "heyang_active_llm"

    # 2. api.github.com 限流 (403) -> og: 页面元标签兜底 + 可选激活模型提炼
    def api_rate_limited(req: httpx.Request) -> httpx.Response:
        if req.url.host == "api.github.com":
            return httpx.Response(403, json={"message": "rate limit exceeded"})
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=(
            '<html><head><meta property="og:title" content="demo/fallback">'
            '<meta property="og:description" content="Fallback repo description"></head>'
            '<body><span>1.2k stars</span><span itemprop="programmingLanguage">TypeScript</span></body></html>'
        ))

    ctx2 = ResearchContext(
        settings={"research": {"github_enrich": True}}, secrets={}, data_dir=tmp_path / "gh2",
        max_searches=10, max_fetches=10,
        transport=httpx.MockTransport(api_rate_limited), resolver=fake_resolver, llm_provider=ActiveLLM(),
    )
    m2_raw = asyncio.run(enrich_link(ctx2, "https://github.com/demo/fallback"))
    assert m2_raw.ok and m2_raw.meta["source"] == "og_fallback"
    assert m2_raw.meta["stars"] == 1200 and m2_raw.meta["language"] == "TypeScript"
    assert m2_raw.description == "Fallback repo description"
    m2 = asyncio.run(_summarize_github_with_active_llm(ctx2, m2_raw))
    assert m2.meta["cn_summary"] == "轻量多模态自动化工作流引擎"


# ---------------------------------------------------------------- 项 6 + 10 + 11：涉密四闸隔离 & T04/T05 契约

def _seed_public_and_confidential(app):
    now = app.now()
    pub_g = GroupInfo(platform=Platform.WECHAT, native_id="10000111111@chatroom", name="公开副业干货群")
    nda_g = GroupInfo(platform=Platform.WECHAT, native_id="10000222222@chatroom", name="大客户涉密NDA签约群")
    app.store.upsert_group(pub_g, whitelisted=True, confidential=False)
    app.store.upsert_group(nda_g, whitelisted=True, confidential=True)

    # 公开群：前后上下文 + 百度/夸克/迅雷网盘链接 + 提取码 + 脱敏占位手机号
    pub_msgs = [
        RawMessage(platform=Platform.WECHAT, group_native_id=pub_g.native_id, group_name=pub_g.name,
                   native_id="p1", sender_name="张三丰", sent_at=now - timedelta(minutes=20),
                   text="大家今天整理了一套最新的夸克网盘拉新与副业实操资料包"),
        RawMessage(platform=Platform.WECHAT, group_native_id=pub_g.native_id, group_name=pub_g.name,
                   native_id="p2", sender_name="李四海", sent_at=now - timedelta(minutes=18),
                   text="百度网盘资料链接 https://pan.baidu.com/s/1PublicBaiduLink 联系电话 13800138000"),
        RawMessage(platform=Platform.WECHAT, group_native_id=pub_g.native_id, group_name=pub_g.name,
                   native_id="p3", sender_name="李四海", sent_at=now - timedelta(minutes=17),
                   text="上面百度网盘的提取码：ab12，另外附夸克网盘 https://pan.quark.cn/s/PublicQuark888?pwd=qk99"),
        RawMessage(platform=Platform.WECHAT, group_native_id=pub_g.native_id, group_name=pub_g.name,
                   native_id="p4", sender_name="王五", sent_at=now - timedelta(minutes=15),
                   text="补一个迅雷云盘资源 https://pan.xunlei.com/s/PublicXunlei777 提取码 6688 非常实用"),
        RawMessage(platform=Platform.WECHAT, group_native_id=pub_g.native_id, group_name=pub_g.name,
                   native_id="p5", sender_name="赵六", sent_at=now - timedelta(minutes=12),
                   text="PUBLIC_TOKEN_8848 公开群实测有效，夸克资料包已经下载验收"),
    ]
    # 涉密签约群（confidential=1）：含唯一探针词 NDA_SECRET_ALPHA_9981 与网盘链接
    nda_msgs = [
        RawMessage(platform=Platform.WECHAT, group_native_id=nda_g.native_id, group_name=nda_g.name,
                   native_id="n1", sender_name="签约甲方", sent_at=now - timedelta(minutes=16),
                   text="NDA_SECRET_ALPHA_9981 涉密签约群独家合同报价与内部方案，严禁外传"),
        RawMessage(platform=Platform.WECHAT, group_native_id=nda_g.native_id, group_name=nda_g.name,
                   native_id="n2", sender_name="签约甲方", sent_at=now - timedelta(minutes=14),
                   text="NDA_SECRET_ALPHA_9981 内部机密网盘 https://pan.quark.cn/s/SecretNdaQuark999 提取码 nda1"),
        RawMessage(platform=Platform.WECHAT, group_native_id=nda_g.native_id, group_name=nda_g.name,
                   native_id="n3", sender_name="签约甲方", sent_at=now - timedelta(minutes=10),
                   text="NDA_SECRET_ALPHA_9981 再次强调本消息仅限涉密内参查阅"),
    ]
    app.store.insert_messages(pub_msgs + nda_msgs, source="collect")

    # 知识库：1 条公开 + 1 条涉密
    pub_kb, _ = app.store.kb_upsert(
        "live",
        {"title": "公开夸克网盘拉新 SOP", "category": "10 网盘拉新与副业实操", "tags": ["夸克", "拉新"],
         "hook": "PUBLIC_TOKEN_8848 公开知识库摘要", "body_md": "# 公开夸克拉新\nPUBLIC_TOKEN_8848 详细步骤",
         "keywords": ["夸克", "拉新", "副业"], "sources": [{"group_name": pub_g.name, "sender": "张三丰", "sent_at": now.isoformat()}],
         "confidential": 0},
        day=now.strftime("%Y-%m-%d"), report_id="rpt-pub-1", confidential=0,
    )
    nda_kb, _ = app.store.kb_upsert(
        "live",
        {"title": "涉密大客户 NDA_SECRET_ALPHA_9981 内部纪要", "category": "07 需求与机会", "tags": ["涉密"],
         "hook": "NDA_SECRET_ALPHA_9981 涉密摘要", "body_md": "# 涉密内参\nNDA_SECRET_ALPHA_9981 绝密条款",
         "keywords": ["涉密", "合同", "报价"], "sources": [{"group_name": nda_g.name, "sender": "签约甲方", "sent_at": now.isoformat()}],
         "confidential": 1},
        day=now.strftime("%Y-%m-%d"), report_id="rpt-nda-1", confidential=1,
    )

    # 报告与条目：1 份公开 + 1 份涉密
    app.store.save_report(
        {"id": "rpt-pub-1", "run_id": "run-1", "title": "公开每日风向标", "date_label": now.strftime("%Y-%m-%d"),
         "window_label": "24h", "window_start": (now - timedelta(hours=24)).isoformat(), "window_end": now.isoformat(),
         "full_md": "# 公开每日风向标\nPUBLIC_TOKEN_8848", "confidential": 0},
        [{"id": "item-pub-1", "rank": 1, "title": "公开网盘拉新策略", "category": "10 网盘拉新与副业实操",
          "kind": "教程方法", "score": 88.0, "trend": "new", "is_headline": True, "is_feature": True,
          "hook": "PUBLIC_TOKEN_8848 实测可行", "summary": "公开网盘操作总结", "confidential": 0}],
    )
    app.store.save_report(
        {"id": "rpt-nda-1", "run_id": "run-1", "title": "涉密签约群内参", "date_label": now.strftime("%Y-%m-%d"),
         "window_label": "24h", "window_start": (now - timedelta(hours=24)).isoformat(), "window_end": now.isoformat(),
         "full_md": f"# 涉密内参\n{CONFIDENTIAL_WATERMARK}\nNDA_SECRET_ALPHA_9981", "confidential": 1},
        [{"id": "item-nda-1", "rank": 1, "title": "NDA_SECRET_ALPHA_9981 涉密报价", "category": "07 需求与机会",
          "kind": "需求机会", "score": 95.0, "trend": "new", "is_headline": True, "is_feature": True,
          "hook": "NDA_SECRET_ALPHA_9981 绝密", "summary": "涉密合同金额", "confidential": 1}],
    )
    return {"pub_g": pub_g, "nda_g": nda_g, "pub_kb": pub_kb, "nda_kb": nda_kb}


def test_item06_confidential_four_gates_zero_leak_and_403(app, client):
    seed = _seed_public_and_confidential(app)
    secret_probe = "NDA_SECRET_ALPHA_9981"

    # 1. 闸 2：merge 严禁跨密级合并话题（即使标题、关键词、链接完全一致）
    c_pub = cand("同主题夸克网盘策略", tags=["夸克", "网盘", "拉新"], group=seed["pub_g"].key)
    c_pub.confidential = 0
    c_pub.links = [{"url": "https://example.org/same"}]
    c_nda = cand("同主题夸克网盘策略", tags=["夸克", "网盘", "拉新"], group=seed["nda_g"].key)
    c_nda.confidential = 1
    c_nda.links = [{"url": "https://example.org/same"}]
    pts, unsure = cluster([c_pub, c_nda], 0.35)
    assert len(pts) == 2 and unsure == []
    topics = topic_groups([c_pub, c_nda], pts)
    assert len(topics) == 2

    # 2. 闸 3（链路 1：缓存隔离 + 公开大屏 0 涉密）
    clear_base_cache()
    ov_resp = client.get("/api/overview")
    assert ov_resp.status_code == 200
    ov_text = ov_resp.text
    assert secret_probe not in ov_text and seed["nda_g"].name not in ov_text
    ov = ov_resp.json()
    assert ov["kpis"]["groups_whitelisted"] == 1
    wx_plat = next(p for p in ov["platforms"] if p["platform"] == "wechat")
    assert wx_plat["groups_whitelisted"] == 1 and wx_plat["groups_total"] == 1
    pub_stats, _ = live_stats(app, [seed["pub_g"].key, seed["nda_g"].key], app.now() + timedelta(minutes=1), "live", 0)
    assert secret_probe.lower() not in json.dumps(pub_stats, ensure_ascii=False).lower()
    base_pub = baseline_counts(app, [seed["pub_g"].key, seed["nda_g"].key], app.now(), "live", {}, {}, confidential=0)
    assert all(secret_probe.lower() not in (c or {}) for c in base_pub)

    # 3. 闸 3（链路 2：SQLite FTS5 搜索索引 0 命中）
    assert app.store.search_messages(secret_probe, confidential=0) == []
    assert len(app.store.search_messages(secret_probe, confidential=1)) == 3
    assert client.get("/api/kb", params={"q": secret_probe}).json()["total"] == 0

    # 4. 闸 3（链路 3：SSE 推送流 0 泄漏）
    async def check_sse_bus():
        pub_sub = app.bus.subscribe(allow_confidential=False)
        nda_sub = app.bus.subscribe(allow_confidential=True)
        try:
            app.bus.publish("ingest.message", {"text": secret_probe, "confidential": 1}, confidential=1)
            app.bus.publish("ingest.message", {"text": "PUBLIC_PING", "confidential": 0}, confidential=0)
            ev_pub = await pub_sub.get(timeout=1.0)
            ev_pub_next = await pub_sub.get(timeout=0.05)
            ev_nda_1 = await nda_sub.get(timeout=1.0)
            ev_nda_2 = await nda_sub.get(timeout=1.0)
            assert ev_pub is not None and ev_pub.data["text"] == "PUBLIC_PING"
            assert ev_pub_next is None  # 涉密事件绝对不能投递到公开订阅者
            assert ev_nda_1 is not None and ev_nda_1.data["text"] == secret_probe
            assert ev_nda_2 is not None and ev_nda_2.data["text"] == "PUBLIC_PING"
        finally:
            pub_sub.close()
            nda_sub.close()

    asyncio.run(check_sse_bus())

    # 5. 闸 3（链路 4：.docx 导出 0 泄漏，含 GET 按涉密词/空词与 POST 尝试注入涉密 item_ids）
    docx_get = client.get("/api/v2/export-docx", params={"confidential": "0", "q": secret_probe})
    assert docx_get.status_code == 200
    assert docx_get.headers["x-matched-count"] == "0"
    parsed_doc = Document(io.BytesIO(docx_get.content))
    body_txt = "\n".join(p.text for p in parsed_doc.paragraphs[1:])  # 排除标题中回显的查询词
    assert secret_probe not in body_txt and "涉密合同" not in body_txt and "命中总数：0 条" in body_txt

    docx_all = client.get("/api/v2/export-docx", params={"confidential": "0"})
    assert docx_all.status_code == 200
    all_txt = "\n".join(p.text for p in Document(io.BytesIO(docx_all.content)).paragraphs)
    assert secret_probe not in all_txt and "涉密合同" not in all_txt and "SecretNdaQuark999" not in all_txt

    docx_post = client.post(
        "/api/v2/export-docx",
        params={"confidential": "0"},
        json={"confidential": 0, "topic": secret_probe, "item_ids": ["item-nda-1", seed["nda_kb"]]},
    )
    assert docx_post.status_code == 200
    assert docx_post.json()["matched_count"] == 0

    # 6. 闸 4：公开网盘进货流 & 公开热词 0 泄漏涉密内容
    feed = client.get("/api/v2/netdisk-feed", params={"confidential": "0", "limit": 50}).json()
    assert feed["ok"] is True
    assert all("SecretNdaQuark999" not in it["url"] and secret_probe not in it["context_before_after"] for it in feed["items"])

    hot_pub = client.get("/api/v2/public/hotwords", params={"confidential": "0"}).json()
    assert hot_pub["ok"] is True and hot_pub["confidential"] == 0
    assert secret_probe.lower() not in json.dumps(hot_pub, ensure_ascii=False).lower()

    # 7. 最高安全红线：向所有公开接口显式传 confidential=1 或直查涉密 ID 必返 403！
    for method, url, kwargs in (
        ("GET", "/api/v2/netdisk-feed", {"params": {"confidential": "1"}}),
        ("GET", "/api/v2/netdisk-feed", {"params": {"confidential": "true"}}),
        ("GET", "/api/v2/export-docx", {"params": {"confidential": "1", "q": "夸克"}}),
        ("POST", "/api/v2/export-docx", {"params": {"confidential": "1"}, "json": {"topic": "夸克"}}),
        ("POST", "/api/v2/export-docx", {"params": {"confidential": "0"}, "json": {"confidential": 1, "topic": "夸克"}}),
        ("GET", "/api/v2/public/hotwords", {"params": {"confidential": "1"}}),
        ("GET", "/api/kb", {"params": {"confidential": "1"}}),
        ("GET", "/api/reports", {"params": {"confidential": "1"}}),
        ("GET", "/api/overview", {"params": {"confidential": "1"}}),
        ("GET", "/api/events", {"params": {"confidential": "1"}}),
        ("GET", f"/api/kb/{seed['nda_kb']}", {}),
        ("GET", "/api/reports/rpt-nda-1", {}),
        ("GET", "/api/reports/rpt-nda-1/export", {}),
        ("GET", "/api/items/item-nda-1", {}),
    ):
        resp = client.request(method, url, **kwargs)
        assert resp.status_code == 403, f"{method} {url} {kwargs} 应返 403，实际 {resp.status_code}"
        assert resp.json()["error"]["code"] == "CONFIDENTIAL_BLOCKED"

    # 8. 涉密内参专用分拆接口：无权限头返回 403；携带 X-Confidential-Access: 1 可查红锁水印内参
    assert client.get("/api/v2/confidential/briefings").status_code == 403
    assert client.get("/api/v2/confidential/messages/search", params={"q": secret_probe}).status_code == 403
    hdr = {"X-Confidential-Access": "1"}
    cb = client.get("/api/v2/confidential/briefings", headers=hdr).json()
    assert cb["confidential"] == 1 and cb["watermark"] == CONFIDENTIAL_WATERMARK and cb["total"] == 1
    cm = client.get("/api/v2/confidential/messages/search", params={"q": secret_probe}, headers=hdr).json()
    assert cm["total"] == 3
    ckb = client.get("/api/v2/confidential/kb", params={"q": secret_probe}, headers=hdr).json()
    assert ckb["total"] == 1

    # 9. 动态切换公开群为涉密 NDA -> 历史消息立刻级联标记并从公开 FTS5/网盘流消失
    patched = client.patch(f"/api/groups/{seed['pub_g'].key}", json={"confidential": True})
    assert patched.status_code == 200 and patched.json()["confidential"] is True
    assert app.store.search_messages("PUBLIC_TOKEN_8848", confidential=0) == []
    assert client.get("/api/v2/netdisk-feed", params={"confidential": "0"}).json()["items"] == []


def test_item06_pipeline_splits_public_and_confidential_reports(app, monkeypatch):
    """全链路流水线同时包含公开群与涉密签约群时：输出自动拆分为公开风向标与红锁水印涉密内参，互不污染。"""
    from bureau.llm.base import LLMProvider, LLMResult
    from bureau.llm.factory import Resolved

    app.config.update_settings({"llm": {"provider": "offline"}})

    class _OnlineStub(LLMProvider):
        name = "test_online"
        model = "stub-1"

        async def complete_json(self, system, user, schema, *, max_tokens=2000, temperature=0.2, task=""):
            if task == "article":
                is_nda = "NDA_PIPE_SECRET_7766" in user
                title = "NDA_PIPE_SECRET_7766 内部签约项目实操" if is_nda else "公开网盘拉新与分发实操"
                return LLMResult(
                    text="",
                    parsed={
                        "title": title,
                        "hook": "实测流程可完整复现，含步骤与收益边界。",
                        "sections": [
                            {"heading": "核心流程与实测参数", "paragraphs": [f"{title}：按两步法执行并核对转化率数据。"]},
                        ],
                    },
                    usage={"input_tokens": 50, "output_tokens": 50},
                    cost=0.0,
                )
            return LLMResult(
                text="",
                parsed={"summary": "今日公开与涉密分轨测试完成。", "trends": [{"text": "工作流自动化加速", "basis": "群内实测"}], "groups": []},
                usage={"input_tokens": 30, "output_tokens": 30},
                cost=0.0,
            )

    monkeypatch.setattr("bureau.pipeline.compose.resolve_provider", lambda _a: Resolved(_OnlineStub({}, {}), "test_online", "stub"))
    now = app.now()
    pub_g = GroupInfo(platform=Platform.WECHAT, native_id="10000333333@chatroom", name="公开创作交流群")
    nda_g = GroupInfo(platform=Platform.WECHAT, native_id="10000444444@chatroom", name="NDA签约客户群")
    app.store.upsert_group(pub_g, whitelisted=True, confidential=False)
    app.store.upsert_group(nda_g, whitelisted=True, confidential=True)

    msgs = [
        RawMessage(platform=Platform.WECHAT, group_native_id=pub_g.native_id, group_name=pub_g.name,
                   native_id="m1", sender_name="公开甲", sent_at=now - timedelta(hours=2),
                   text="分享一个可复现的夸克网盘拉新副业实操流程：第一步整理轻纺面料样布资料包，第二步分发引流，实测日涨粉 200 人 https://pan.quark.cn/s/PubFlow123 提取码 8899"),
        RawMessage(platform=Platform.WECHAT, group_native_id=pub_g.native_id, group_name=pub_g.name,
                   native_id="m2", sender_name="公开乙", sent_at=now - timedelta(hours=1, minutes=50),
                   text="补充第一步和第二步的参数设置，我们实测转化率达到 18%，成本只要 50 元，PUBLIC_PIPE_OK"),
        RawMessage(platform=Platform.WECHAT, group_native_id=nda_g.native_id, group_name=nda_g.name,
                   native_id="m3", sender_name="签约总监", sent_at=now - timedelta(hours=2),
                   text="NDA_PIPE_SECRET_7766 分享一个内部签约项目完整实操教程与流程：第一步部署自动化Python脚本处理独家数据，第二步核算毛利 65%，参考 https://example.org/nda-sop-doc"),
        RawMessage(platform=Platform.WECHAT, group_native_id=nda_g.native_id, group_name=nda_g.name,
                   native_id="m4", sender_name="签约法务", sent_at=now - timedelta(hours=1, minutes=45),
                   reply_to="m3",
                   text="NDA_PIPE_SECRET_7766 补充第二步参数配置与返点复盘数据，实测回款周期 15 天，预算 80000 元，仅限内部涉密内参"),
    ]
    app.store.insert_messages(msgs, source="collect")
    dto = asyncio.run(app.runner.run(RunRequest(demo=False, dry_run=True, window_hours=24, window_mode="fixed_hours")))
    assert dto["status"] == "success", dto.get("error")

    pub_reports, pub_total = app.store.list_reports(confidential=0)
    nda_reports, nda_total = app.store.list_reports(confidential=1)
    assert pub_total == 1 and nda_total == 1
    pub_r = app.store.get_report(pub_reports[0]["id"])
    nda_r = app.store.get_report(nda_reports[0]["id"])
    pub_plain = pub_r["full_md"].replace("\\_", "_")
    nda_plain = nda_r["full_md"].replace("\\_", "_")
    assert "NDA_PIPE_SECRET_7766" not in pub_plain
    assert "NDA_PIPE_SECRET_7766" not in json.dumps(pub_r["v2_data"], ensure_ascii=False).replace("\\_", "_")
    assert CONFIDENTIAL_WATERMARK in nda_plain
    assert "NDA_PIPE_SECRET_7766" in nda_plain
    nda_html = Path(nda_r["files"]["html"]).read_text(encoding="utf-8")
    assert "nda-watermark" in nda_html and CONFIDENTIAL_WATERMARK in nda_html
    # 公开知识库同样 0 混入涉密内容，涉密知识库准确落库
    pub_kb_rows, pub_kb_total = app.store.kb_list("live", confidential=0)
    nda_kb_rows, nda_kb_total = app.store.kb_list("live", confidential=1)
    assert pub_kb_total == 1 and nda_kb_total == 1
    assert "NDA_PIPE_SECRET_7766" not in json.dumps(pub_kb_rows, ensure_ascii=False).replace("\\_", "_")


# ---------------------------------------------------------------- 项 7：商业热度与合规风险分离打分

def test_item07_arbitrage_and_compliance_dual_scoring():
    tax = load_taxonomy(ROOT / "config" / "taxonomy.yaml")
    assert "10 网盘拉新与副业实操" in tax.labels
    assert "11 轻纺面料与垂直电商" in tax.labels

    sample = "中转 API 号池防封养号矩阵号进群扫码返佣邀请码优惠码夸克网盘拉新实战"
    risks = tax.risks_in(sample)
    assert "合规风险" in risks and "账号风险" in risks and "广告引流" in risks  # 绝不删除风险信号

    it = Item(
        id="dual-1", title="中转 API 号池与夸克网盘拉新返佣实战",
        hook="矩阵号养号防封与邀请码返佣复盘", summary=sample,
        category="10 网盘拉新与副业实操", kind="数据复盘",
        steps=["搭建号池", "配置邀请码返佣"], tools=["Python"],
        links=[{"url": "https://pan.quark.cn/s/demo123"}],
        evidence=[{"msg": "m1", "quote": sample}],
        participants=["甲"], llm_scores={}, risk_flags=risks, tags=["网盘拉新", "号池"],
        scores={"actionability": 4.2, "heat": 3.8},
    )
    arb = calc_arbitrage_score(it, None)
    comp = calc_compliance_risk_score(it)
    assert arb >= 60.0, f"高价值商业信号应得到高 arbitrage_score，实际 {arb}"
    assert comp >= 60.0, f"合规风险雷达绝不归零，实际 {comp}"


# ---------------------------------------------------------------- 项 8：洁净室新增只读数据源（钉钉 dws & 企微归档）

def test_item08_dingtalk_dws_and_wecom_archive_collectors(tmp_path, client):
    # 1. 钉钉官方 dws CLI 只读采集器（Mock runner）
    seen_cmds: list[list[str]] = []

    async def fake_dws(argv, _timeout, _env):
        seen_cmds.append(list(argv))
        cmd = " ".join(argv)
        if "auth status" in cmd:
            assert "--readonly" in argv
            return 0, json.dumps({"authenticated": True, "userName": "测试员甲"}), ""
        if "chat +chat-list" in cmd:
            assert "--types" in argv and "group" in argv and "--page-all" in argv
            return 0, json.dumps({"chats": [{"openConversationId": "cid_dt_1", "title": "开源研发公开群", "memberCount": 12}]}), ""
        if "chat +chat-messages" in cmd:
            assert "--conversation-id" in argv and "--page-all" in argv and "--max-items" in argv
            assert "--cursor" not in argv
            return 0, json.dumps({"messages": [{
                "messageId": "dt_m1",
                "createAt": "2026-12-02T10:00:00+08:00",
                "msgType": "text",
                "sender": {"userId": "u1", "nick": "林女士"},
                "content": {"text": "钉钉只读测试消息"},
            }]}), ""
        return 1, "", f"unexpected: {cmd}"

    dt = DingTalkDwsCollector(
        CollectorContext(platform=Platform.DINGTALK, settings={"profile": "studio"}, secrets={}, data_dir=tmp_path),
        runner=fake_dws, cli_path="dws",
    )
    h = asyncio.run(dt.health())
    assert h.ok and h.detail
    gs = asyncio.run(dt.list_groups())
    assert len(gs) == 1 and gs[0].native_id == "cid_dt_1"
    res = asyncio.run(dt.fetch_messages(gs[0], datetime(2026, 12, 2, 0, 0, tzinfo=TZ), datetime(2026, 12, 3, 0, 0, tzinfo=TZ)))
    assert len(res.messages) == 1 and res.messages[0].sender_name == "林女士"
    assert all("send" not in " ".join(c) for c in seen_cmds)  # 纯只读，绝不发送

    # 2. 企业微信合规归档只读采集器
    inbox = tmp_path / "wecom_box"
    inbox.mkdir()
    ts_ms = int(datetime(2026, 12, 2, 11, 30, tzinfo=TZ).timestamp() * 1000)
    archive_payload = {
        "chatdata": [
            {"msgid": "wc_1", "action": "send", "from": "demo_user_a", "from_name": "林女士",
             "roomid": "wr_room_1", "roomname": "供应链样册客户群", "msgtime": ts_ms,
             "msgtype": "text", "text": {"content": "新款自动化样册已上架测试"}},
        ]
    }
    (inbox / "wecom_20261202.json").write_text(json.dumps(archive_payload, ensure_ascii=False), encoding="utf-8")
    wc = WeComArchiveCollector(
        CollectorContext(platform=Platform.WECOM, settings={"archive_dir": str(inbox)}, secrets={}, data_dir=tmp_path),
    )
    wh = asyncio.run(wc.health())
    assert wh.ok and wh.data["files"] == 1
    wgs = asyncio.run(wc.list_groups())
    assert len(wgs) == 1 and wgs[0].native_id == "wr_room_1"
    wres = asyncio.run(wc.fetch_messages(wgs[0], datetime(2026, 12, 2, 0, 0, tzinfo=TZ), datetime(2026, 12, 3, 0, 0, tzinfo=TZ)))
    assert len(wres.messages) == 1 and "自动化样册" in wres.messages[0].text

    # 3. /api/platforms 暴露 5 大平台且保留 wechat.wda 衔接
    plats = {p["platform"]: p for p in client.get("/api/platforms").json()}
    assert {"wechat", "qq", "feishu", "dingtalk", "wecom"} <= set(plats)
    assert any(a["key"] == "wechat.wda" for a in plats["wechat"]["adapters"])


# ---------------------------------------------------------------- 项 9：CLI 扫码登录 URL 转黑白 PNG 二维码

def test_item09_cli_qrcode_png_offline(client):
    r1 = client.get("/api/v2/auth/qr", params={"url": "https://open.feishu.cn/connect/qrconnect/test"})
    assert r1.status_code == 200 and r1.headers["content-type"] == "image/png"
    assert r1.content[:8] == b"\x89PNG\r\n\x1a\n"
    img = Image.open(io.BytesIO(r1.content))
    assert img.mode == "1" and img.size[0] >= 100 and img.size[0] == img.size[1]

    r2 = client.post("/api/v2/cli/qrcode", json={"url": "dingtalk://login/qr/demo", "box_size": 8, "border": 4})
    assert r2.status_code == 200 and r2.content[:4] == b"\x89PNG"

    for bad_url in ("", "javascript:alert(1)", "data:text/html,evil", "https://example.com/\nnewline"):
        assert client.get("/api/v2/auth/qr", params={"url": bad_url}).status_code == 400


# ---------------------------------------------------------------- 项 10 & 11：T04 网盘进货流 & T05 Word 导出 + release_guard

def test_item10_11_netdisk_feed_and_export_docx_contracts(app, client):
    _seed_public_and_confidential(app)

    # T04：GET /api/v2/netdisk-feed?confidential=0&limit=50
    resp = client.get("/api/v2/netdisk-feed", params={"confidential": "0", "limit": 50})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True and len(data["items"]) == 3
    by_disk = {it["source_disk"]: it for it in data["items"]}
    assert set(by_disk) == {"baidu", "quark", "xunlei"}
    for it in data["items"]:
        assert set(it) == {
            "id", "source_disk", "url", "extract_code", "group_name",
            "sender", "context_before_after", "detected_at",
        }
        assert "13800138000" not in it["context_before_after"]  # 手机号已脱敏
    assert by_disk["baidu"]["extract_code"] == "ab12"          # 从下一条上下文自动匹配提取码
    assert by_disk["quark"]["extract_code"] == "qk99"
    assert by_disk["xunlei"]["extract_code"] == "6688"
    assert "[前]" in by_disk["baidu"]["context_before_after"] and "[后]" in by_disk["baidu"]["context_before_after"]

    # T05（GET）：GET /api/v2/export-docx?confidential=0&q=夸克
    g_docx = client.get("/api/v2/export-docx", params={"confidential": "0", "q": "夸克"})
    assert g_docx.status_code == 200
    assert g_docx.headers["content-type"] == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    disp = g_docx.headers["content-disposition"]
    assert "filename*=UTF-8''" in disp and "夸克" in unquote(disp)
    assert g_docx.content[:4] == b"PK\x03\x04"
    doc = Document(io.BytesIO(g_docx.content))
    doc_text = "\n".join(p.text for p in doc.paragraphs)
    assert "PUBLIC_TOKEN_8848" in doc_text and "NDA_SECRET_ALPHA_9981" not in doc_text

    # T05（POST JSON，精确匹配 opc-commander/server/lib/opc-mcp-tools.mjs）
    p_docx = client.post(
        "/api/v2/export-docx",
        params={"confidential": "0"},
        json={"confidential": 0, "topic": "夸克", "item_ids": ["item-pub-1"]},
    )
    assert p_docx.status_code == 200
    body = p_docx.json()
    assert body["ok"] is True and body["confidential"] == 0 and body["matched_count"] >= 2
    assert len(body["artifacts"]) == 1
    art = body["artifacts"][0]
    assert art["kind"] == "docx" and art["size_bytes"] > 1000 and len(art["sha256"]) == 64
    saved = Path(art["path"])
    assert saved.is_file() and saved.read_bytes()[:4] == b"PK\x03\x04"
    saved_txt = "\n".join(p.text for p in Document(saved).paragraphs)
    assert "公开网盘拉新策略" in saved_txt and "NDA_SECRET_ALPHA_9981" not in saved_txt

    # T05（POST 二进制直下模式）
    p_bin = client.post(
        "/api/v2/export-docx",
        params={"confidential": "0"},
        json={"confidential": 0, "topic": "夸克", "item_ids": ["item-pub-1"], "format": "binary"},
    )
    assert p_bin.status_code == 200 and p_bin.content[:4] == b"PK\x03\x04"


def test_item11_release_guard_blocks_leaks_and_passes_clean_repo(tmp_path):
    from scripts.release_guard import scan_repository

    # 1. 脏目录：必拦 secrets.yaml、db、nda、非占位手机号、真实样式 API Key、真实 chatroom、自定义实体名
    dirty = tmp_path / "dirty_repo"
    (dirty / "config").mkdir(parents=True)
    (dirty / "data").mkdir(parents=True)
    (dirty / "bureau").mkdir(parents=True)
    (dirty / "config" / "secrets.yaml").write_text("app:\n  token: abc\n", encoding="utf-8")
    (dirty / "data" / "bureau.db").write_bytes(b"SQLite format 3\x00")
    (dirty / "bureau" / "report-nda.md").write_text("secret", encoding="utf-8")
    sample_phone = "137" + "99887766"
    sample_key = "sk-" + "AbCdEfGhIjKlMnOpQrStUvWxYz123456"
    sample_room = "55667" + "788991@chatroom"
    (dirty / "bureau" / "leak.py").write_text(
        f'PHONE = "{sample_phone}"\n'
        f'KEY = "{sample_key}"\n'
        f'ROOM = "{sample_room}"\n'
        'NOTE = "某涉密真实群名"\n',
        encoding="utf-8",
    )
    findings = scan_repository(dirty, extra_blocked_terms=["某涉密真实群名"])
    rules = {f.rule for f in findings}
    assert {
        "forbidden_secret_file",
        "forbidden_nda_artifact",
        "phone_number_leak",
        "api_key_leak",
        "real_chatroom_id",
        "blocked_real_entity",
    } <= rules

    # 2. 当前开源仓真实扫描必须 0 泄漏
    assert scan_repository(ROOT) == []


def test_v2_to_v3_smooth_migration_preserves_existing_data(tmp_path):
    """验证从 v1 经 v2 到 v3 平滑迁移（且容忍重复列幂等）。"""
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA_V1)
    conn.execute(
        "INSERT INTO groups(key, platform, native_id, name, created_at, updated_at) "
        "VALUES('qq:100', 'qq', '100', '老群', '2026-10-28T08:00:00+08:00', '2026-10-28T08:00:00+08:00')"
    )
    conn.execute("PRAGMA user_version=1")
    conn.commit()
    conn.close()

    db = Database(path, backup_dir=tmp_path / "backups")
    try:
        assert db.user_version == LATEST_VERSION == 4
        row = db.query_one("SELECT key, name, confidential, export_safe FROM groups WHERE key='qq:100'")
        assert row is not None and row["name"] == "老群" and row["confidential"] == 0 and row["export_safe"] == 0
        assert {"extracted_links", "link_mentions", "message_media_map"} <= set(db.tables())
    finally:
        db.close()
