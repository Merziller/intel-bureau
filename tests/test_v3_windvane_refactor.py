"""《禾杨情报局》v3 风向标级全量重构综合测试（含 CANARY_NDA_991 涉密零串扰金丝雀单测）。"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image, ImageDraw

from bureau.contracts import GroupInfo, Platform, RawMessage
from bureau.core.app import AppContext
from bureau.core.store.kb import KB_MAX_BODY_CHARS, KB_MAX_KEYWORDS, KB_SEALED_TAG, is_sealed_kb
from bureau.core.store.kb_sanitize import sanitize_kb_database
from bureau.llm.base import LLMProvider, LLMResult
from bureau.llm.factory import Resolved
from bureau.pipeline import (
    archive,
    clean,
    collect,
    compose_article,
    compose_media,
    compose_research,
    mdblocks,
    merge,
    mobile_html,
    planner,
    score,
    sections,
)
from bureau.pipeline.models import Candidate, Item, ProviderCircuitBreaker, RunContext
from bureau.pipeline.runner import RunRequest
from bureau.pipeline.window import compute_window
from bureau.research import search as research_search
from bureau.research.models import PageContent, ResearchContext, SearchHit
from scripts import release_guard
from tests.conftest import make_paths


def _make_app(tmp_path: Path, cfg_override: dict[str, Any] | None = None) -> AppContext:
    app = AppContext(make_paths(tmp_path / "bureau_app"))
    patch: dict[str, Any] = {
        "research": {"enabled": False},
        "media": {"enabled": False, "ocr": "off"},
    }
    if cfg_override:
        for k, v in cfg_override.items():
            if isinstance(v, dict) and isinstance(patch.get(k), dict):
                patch[k].update(v)
            else:
                patch[k] = v
    app.config.update_settings(patch)
    return app


def _dummy_log() -> Any:
    return SimpleNamespace(
        info=lambda *a, **k: None,
        warn=lambda *a, **k: None,
        error=lambda *a, **k: None,
        log=lambda *a, **k: None,
    )


def _make_rc(app: AppContext, *, run_id: str = "r-test", demo: bool = False, dry_run: bool = True,
             platforms: list[str] | None = None, hours: int = 2) -> RunContext:
    now = app.now()
    return RunContext(
        app=app,
        run_id=run_id,
        trigger="manual",
        schedule_id=None,
        dry_run=dry_run,
        demo=demo,
        start=now - timedelta(hours=hours),
        end=now,
        platforms=platforms if platforms is not None else ["feishu"],
        group_keys=[],
        channel_ids=None,
        top_n=10,
        settings=app.config.settings,
        log=_dummy_log(),
    )


def _cand(**kw: Any) -> Candidate:
    defaults: dict[str, Any] = {
        "chunk_id": "c1",
        "group_key": "feishu:g1",
        "title": "默认标题",
        "hook": "默认一句话",
        "summary": "默认摘要",
        "category": "01 工具与资源",
        "kind": "工具资源",
        "steps": [],
        "tools": [],
        "links": [],
        "evidence": [],
        "participants": [],
        "scores": {"novelty": 3.0, "actionability": 3.0, "credibility": 3.0},
        "risk_flags": [],
        "tags": [],
        "topic": "",
        "confidential": 0,
    }
    defaults.update(kw)
    return Candidate(**defaults)


def _item(**kw: Any) -> Item:
    defaults: dict[str, Any] = {
        "id": "rep-01",
        "title": "默认专题",
        "hook": "默认一句话",
        "summary": "默认摘要",
        "category": "01 工具与资源",
        "kind": "工具资源",
        "steps": [],
        "tools": [],
        "links": [],
        "evidence": [],
        "participants": [],
        "llm_scores": {"novelty": 3.0, "actionability": 3.0, "credibility": 3.0},
        "risk_flags": [],
        "tags": [],
    }
    defaults.update(kw)
    return Item(**defaults)


def _png_bytes(width: int, height: int, *, variant: int = 0, min_bytes: int = 0) -> bytes:
    """生成带宏观平滑梯度与几何色块的截图风格 PNG（缩放/压缩后感知哈希稳定）。"""
    img = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(img)
    # 宏观左右/上下平滑渐变 + 几何窗格（模拟真实界面截图）
    for x in range(0, width, 4):
        c = int(20 + 210 * (x / max(1, width)))
        draw.rectangle([x, 0, x + 4, height], fill=(c, (c // 2 + variant * 20) % 256, 255 - c))
    draw.rectangle([width // 8, height // 6, width // 2, height // 2], fill=(240, 240, 245))
    draw.rectangle([width // 2, height // 2, width * 7 // 8, height * 5 // 6], fill=(25, 45, 95))
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=1)
    data = buf.getvalue()
    if len(data) < min_bytes:
        data = data + b"\x00" * (min_bytes - len(data))
    return data


# ========================================================================
# 1. 水位线防 48h 雪崩 + 废旧群自愈
# ========================================================================

def test_window_schedule_uses_max_manual_and_24h_soft_cap(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    try:
        app.store.upsert_group(GroupInfo(platform=Platform.WECHAT, native_id="wg1", name="微信活跃群"), whitelisted=True)
        app.store.upsert_group(GroupInfo(platform=Platform.FEISHU, native_id="fg1", name="飞书活跃群"), whitelisted=True)
        now = datetime(2026, 12, 10, 8, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        t_sched = (now - timedelta(hours=60)).isoformat(timespec="seconds")
        t_manual = (now - timedelta(hours=10)).isoformat(timespec="seconds")
        app.store.create_run(
            "r-sched-old", trigger="schedule", schedule_id="sch-daily", dry_run=False, is_demo=False,
            window_start=(now - timedelta(hours=84)).isoformat(timespec="seconds"), window_end=t_sched,
            params={"platforms": ["wechat", "feishu"], "window_mode": "since_last"},
        )
        app.store.update_run("r-sched-old", status="success", finished_at=t_sched)
        app.store.create_run(
            "r-manual-recent", trigger="manual", schedule_id=None, dry_run=False, is_demo=False,
            window_start=(now - timedelta(hours=34)).isoformat(timespec="seconds"), window_end=t_manual,
            params={"platforms": ["wechat", "feishu"], "window_mode": "fixed_hours"},
        )
        app.store.update_run("r-manual-recent", status="success", finished_at=t_manual)

        # 定时任务取 max(同 schedule_id, 最近覆盖 active_plats 的手动全量运行) => 10 小时前
        start, end = compute_window(
            app, demo=False,
            window_mode="since_last", schedule_id="sch-daily", trigger="schedule",
            now=now, platforms=["wechat", "feishu"],
        )
        assert abs((end - start).total_seconds() - 10 * 3600) < 5

        # 若上次运行距今 50 小时，普通 schedule 强制 24h 软上限；仅显式 catchup 放宽至 max_lookback_hours=72
        app2 = _make_app(tmp_path / "cap_case")
        try:
            app2.store.upsert_group(GroupInfo(platform=Platform.WECHAT, native_id="wg1", name="微信活跃群"), whitelisted=True)
            t_old = (now - timedelta(hours=50)).isoformat(timespec="seconds")
            app2.store.create_run(
                "r-old", trigger="schedule", schedule_id="sch-daily", dry_run=False, is_demo=False,
                window_start=(now - timedelta(hours=74)).isoformat(timespec="seconds"), window_end=t_old,
                params={"platforms": ["wechat"], "window_mode": "since_last"},
            )
            app2.store.update_run("r-old", status="success", finished_at=t_old)

            s_sched, e_sched = compute_window(
                app2, demo=False,
                window_mode="since_last", schedule_id="sch-daily", trigger="schedule",
                now=now, platforms=["wechat"],
            )
            assert abs((e_sched - s_sched).total_seconds() - 24 * 3600) < 5

            s_catch, e_catch = compute_window(
                app2, demo=False,
                window_mode="since_last", schedule_id="sch-daily", trigger="catchup",
                now=now, platforms=["wechat"],
            )
            assert abs((e_catch - s_catch).total_seconds() - 50 * 3600) < 5
        finally:
            app2.close()
    finally:
        app.close()


def test_collect_stale_group_auto_archive_vs_transient_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _make_app(tmp_path, {"sources": {"feishu": {"enabled": True, "adapter": "feishu.bot"}}})
    try:
        for nid, name in (("oc_ok", "正常活跃群"), ("oc_gone", "已退出的旧群"), ("oc_flaky", "偶发超时群")):
            app.store.upsert_group(GroupInfo(platform=Platform.FEISHU, native_id=nid, name=name), whitelisted=True)

        assert collect.is_permanent_group_error("Feishu API HTTP 403: bot is not_in_chat")
        assert collect.is_permanent_group_error("chat_not_found (404)")
        assert not collect.is_permanent_group_error("ReadTimeout: network jitter 504")

        class FakeFeishuCollector:
            async def list_groups(self) -> list[GroupInfo]:
                return [GroupInfo(platform=Platform.FEISHU, native_id="oc_ok", name="正常活跃群")]

            async def aclose(self) -> None:
                return None

            async def fetch_messages(self, group: GroupInfo, since: datetime, until: datetime,
                                     cursor: str | None = None, limit: int = 5000) -> Any:
                if group.native_id == "oc_gone":
                    raise RuntimeError("HTTP 403 chat_not_found: bot not_in_chat")
                if group.native_id == "oc_flaky":
                    raise RuntimeError("ReadTimeout: transient network timeout")
                return SimpleNamespace(
                    messages=[
                        RawMessage(
                            platform=Platform.FEISHU,
                            group_native_id="oc_ok",
                            group_name="正常活跃群",
                            native_id="m1",
                            sender_id="u1",
                            sender_name="阿明",
                            sent_at=until - timedelta(minutes=5),
                            text="这是一条正常采集到的群消息，包含工具实测与数据。",
                        )
                    ],
                    next_cursor=None,
                    complete=True,
                    warnings=[],
                )

        monkeypatch.setattr("bureau.pipeline.collect.create_platform_collector", lambda *_a, **_k: FakeFeishuCollector())

        # dry_run=True 严禁写库累计或自动踢群
        rc0 = _make_rc(app, run_id="r0-dry", dry_run=True, platforms=["feishu"])
        asyncio.run(collect.run(rc0))
        assert int((app.store.get_group("feishu:oc_gone") or {}).get("permanent_fail_count") or 0) == 0

        # 第 1 次真实采集：oc_gone 记 1 次永久错误（未满 2 次暂不归档，计入 failed_groups）
        rc1 = _make_rc(app, run_id="r1", dry_run=False, platforms=["feishu"])
        res1 = asyncio.run(collect.run(rc1))
        assert res1.metrics["failed_groups"] == 2 and len(rc1.failed_groups) == 2
        g_gone_1 = app.store.get_group("feishu:oc_gone") or {}
        assert bool(g_gone_1.get("stale_archived")) is False and int(g_gone_1.get("permanent_fail_count") or 0) == 1
        g_flaky_1 = app.store.get_group("feishu:oc_flaky") or {}
        assert int(g_flaky_1.get("permanent_fail_count") or 0) == 0  # 临时超时绝不记永久失败

        # 第 2 次真实采集：移出偶发超时群，oc_gone 连续 2 次永久错误 -> 自动置 stale_archived 且不再计入活跃失败（不再令每日运行恒标 partial）
        app.store.update_group("feishu:oc_flaky", whitelisted=False)
        rc2 = _make_rc(app, run_id="r2", dry_run=False, platforms=["feishu"])
        res2 = asyncio.run(collect.run(rc2))
        assert res2.metrics["failed_groups"] == 0 and len(rc2.failed_groups) == 0
        assert res2.metrics["stale_archived"] == 1 and len(rc2.collect_notices) == 1
        stale = [g for g in app.store.list_stale_groups(platform="feishu") if g.get("stale_archived")]
        assert [g["key"] for g in stale] == ["feishu:oc_gone"]
        active_keys = [g["key"] for g in app.store.whitelisted_groups(platforms=["feishu"])]
        assert "feishu:oc_gone" not in active_keys and "feishu:oc_ok" in active_keys

        # 可复用清理工具：支持 probe=True 实时比对活跃群列表 + 名称后缀过滤 + dry-run / apply 批量归档白名单废旧群
        app.store.upsert_group(GroupInfo(platform=Platform.FEISHU, native_id="oc_old2", name="历史归档群(已解散)"), whitelisted=True)
        dry = asyncio.run(collect.prune_stale_whitelisted_groups(app, platform="feishu", probe=True, name_suffix="(已解散)", dry_run=True))
        assert dry["matched"] == 1 and dry["archived"] == 0
        applied = asyncio.run(collect.prune_stale_whitelisted_groups(app, platform="feishu", probe=True, name_suffix="(已解散)", dry_run=False))
        assert applied["matched"] == 1 and applied["archived"] == 1
        assert "feishu:oc_old2" not in [g["key"] for g in app.store.whitelisted_groups(platforms=["feishu"])]
    finally:
        app.close()


# ========================================================================
# 2. codex_cli 600s + 阶段预算分桶 + 3 错快速熔断 Fail-Closed
# ========================================================================

def test_codex_cli_600s_default_and_stage_budget_buckets(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    try:
        st = app.config.settings
        assert int(st["llm"]["codex_cli"]["timeout_sec"]) == 600
        ratios = st["pipeline"]["stage_budget_ratios"]
        assert abs(ratios["extract"] - 0.55) < 1e-6
        assert abs(ratios["planner"] - 0.10) < 1e-6
        assert abs(ratios["compose"] - 0.35) < 1e-6

        rc = _make_rc(app, run_id="r-bkt")
        rc.settings = json.loads(json.dumps(st))
        rc.settings["pipeline"]["max_tokens_per_run"] = 1000
        rc.enter_budget_bucket("extract")
        rc.add_usage(400, 160, 0.0)
        assert rc.budget_exhausted("extract")[0] is True
        assert rc.budget_exhausted("planner")[0] is False
        assert rc.budget_exhausted("compose")[0] is False
        assert rc.budget_exhausted()[0] is False
    finally:
        app.close()


def test_circuit_breaker_3_consecutive_and_fail_closed_pipeline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cb1 = ProviderCircuitBreaker("codex_cli", max_consecutive=3, early_window=5, early_ratio=0.6)
    assert cb1.record_failure("Timeout 1") is False
    assert cb1.record_failure("Timeout 2") is False
    assert cb1.record_failure("Timeout 3") is True and cb1.tripped is True and "连续失败" in cb1.reason

    cb2 = ProviderCircuitBreaker("codex_cli", max_consecutive=3, early_window=5, early_ratio=0.6)
    assert cb2.record_failure("err1") is False
    cb2.record_success()
    assert cb2.record_failure("err2") is False
    cb2.record_success()
    assert cb2.record_failure("err3") is True and cb2.tripped is True and "60%" in cb2.reason

    app = _make_app(tmp_path, {
        "llm": {"provider": "openai_compat", "concurrency": 1},
        "privacy": {"cloud_llm_consent": True},
        "pipeline": {"chunk_chars": 80, "chunk_max_msgs": 1, "fail_fast_consecutive": 3, "fail_closed_on_circuit_break": True},
    })
    try:
        # 6 个独立白名单群各 1 条消息，稳定切出 6 个 LLM 块，第 3 块超时立刻触发熔断短路剩余 3 块
        now = app.now()
        msgs = []
        for i in range(6):
            app.store.upsert_group(GroupInfo(platform=Platform.FEISHU, native_id=f"g{i}", name=f"AI实战公开群{i}"), whitelisted=True)
            msgs.append(RawMessage(
                platform=Platform.FEISHU, group_native_id=f"g{i}", group_name=f"AI实战公开群{i}",
                native_id=f"m{i}", sender_id=f"u{i}", sender_name=f"群友{i}",
                sent_at=now - timedelta(minutes=30 - i),
                text=f"第 {i} 条关于 Claude Code 与 Cursor 自动化工作流的深度实测分享，附链接 https://github.com/demo/repo{i}",
            ))
        app.store.insert_messages(msgs, source="collect")

        calls = {"n": 0}

        class AlwaysTimeoutLLM(LLMProvider):
            name = "codex_cli"
            label = "Codex CLI (timeout stub)"
            model = "gpt-5"

            async def complete_json(self, system: str, user: str, schema: dict[str, Any], *, max_tokens: int = 2000,
                                    temperature: float = 0.2, task: str = "") -> LLMResult:
                calls["n"] += 1
                raise TimeoutError("codex_cli 进程超时 600s")

        monkeypatch.setattr("bureau.pipeline.extract.resolve_provider",
                            lambda _a: Resolved(AlwaysTimeoutLLM({}, {}), "codex_cli", "stub-timeout"))
        delivered = {"called": 0}

        async def _fake_deliver(*_a: Any, **_k: Any) -> Any:
            delivered["called"] += 1
            return SimpleNamespace(status="done", metrics={}, message="")

        monkeypatch.setattr("bureau.pipeline.deliver.run", _fake_deliver)

        dto = asyncio.run(app.runner.run(RunRequest(
            trigger="manual", platforms=["feishu"], window_hours=2, window_mode="fixed_hours", dry_run=False, demo=False
        )))
        assert dto["status"] == "failed"
        assert "熔断" in str(dto.get("error") or "")
        assert calls["n"] == 3
        assert delivered["called"] == 0
        assert app.store.kb_list("live", confidential=0)[1] == 0
        assert len(app.store.memory_recent("live", "2000-01-01")) == 0
        assert app.store.list_reports(limit=10)[1] == 0
        assert app.store.last_success_window_end(schedule_id=None, platforms=["feishu"]) is None
    finally:
        app.close()


# ========================================================================
# 3. 先分轨再聚类 + Stage 5.5 Planner + CANARY_NDA_991 金丝雀零串扰单测
# ========================================================================

def test_merge_hard_assert_confidential_isolation_error() -> None:
    c_pub = _cand(topic="工具评测", title="公开工具", confidential=0)
    c_nda = _cand(topic="工具评测", title="涉密工具", confidential=1)
    with pytest.raises(planner.ConfidentialIsolationError):
        planner.assert_cluster_confidential_isolation([c_pub, c_nda], expected_scope=0)
    with pytest.raises(planner.ConfidentialIsolationError):
        merge.build_items(SimpleNamespace(by_ref={}, clean=[], groups=[]), [[[0, 1]]], [c_pub, c_nda])


def test_planner_dynamic_convergence_precompress_and_density_gate(tmp_path: Path) -> None:
    assert planner.target_feature_count(9) == 6
    assert planner.target_feature_count(36) == 11
    assert planner.target_feature_count(100) == 15

    app = _make_app(tmp_path)
    try:
        rc = _make_rc(app, run_id="r-plan")
        cands: list[Candidate] = []
        topic_clusters: list[list[list[int]]] = []
        # 构造 100 个跨 25 个互不重合真实技术主题的候选簇，验证本地预压 <=80 节点、Prompt <=6k tokens、动态收敛 + 备忘录收口
        real_topics = [
            "PostgreSQL", "Redis", "Docker", "Kubernetes", "Nginx",
            "Rust", "PyTorch", "ComfyUI", "FFmpeg", "Electron",
            "Vite", "GraphQL", "Kafka", "ClickHouse", "DuckDB",
            "SQLite", "Terraform", "Ansible", "Blender", "Obsidian",
            "Notion", "Playwright", "Ollama", "vLLM", "LangGraph",
        ]
        for i in range(100):
            tid = i % len(real_topics)
            tool = real_topics[tid]
            idx = len(cands)
            cands.append(_cand(
                topic=f"{tool} 调优{tid:02d}",
                title=f"{tool} 实践{i:03d}",
                summary=f"使用 {tool} 完成场景{tid:02d}性能提升，指标改善 {10 + tid}%",
                category=f"领域{tid:02d}",
                tools=[tool],
                steps=[f"步骤1：安装 {tool}", f"步骤2：开启配置 {tid}"],
                data_points=[{"metric": f"吞吐{tid}", "value": f"{100 + i}qps"}],
                links=[{"url": f"https://github.com/demo/{tool.lower()}-{i}", "title": tool, "kind": "github"}],
                evidence=[{"msg": f"m{i}", "quote": f"{tool} 实测数据"}],
                group_key=f"feishu:g{i % 3}",
                confidential=0,
            ))
            topic_clusters.append([[idx]])

        noise_cands: list[Candidate] = []
        for j in range(10):
            idx = len(cands)
            nc = _cand(
                topic="腾讯会议",
                title="会议号 123-456-789 下午开会",
                summary="入会链接",
                category="其它",
                evidence=[{"msg": f"n{j}", "quote": "腾讯会议 123-456-789"}],
                group_key="feishu:g0",
                confidential=0,
            )
            cands.append(nc)
            noise_cands.append(nc)
            topic_clusters.append([[idx]])
        assert planner.is_noise_cluster([noise_cands[0]]) is True

        # 保留工具名作核心聚类锚点（同工具+同大类聚拢）
        pts = [[i] for i in range(50)]
        grouped = merge.topic_groups(cands[:50], pts)
        assert len(grouped) <= 25

        # 本地确定性预压 110 簇 -> <=80 节点，Prompt <= 11,500 字符（<= 6k tokens）
        compressed = planner.precompress_clusters(cands, topic_clusters, max_nodes=80, confidential_scope=0)
        assert len(compressed) <= 80
        node_dicts = [
            planner._build_node_summary(f"c{idx:02d}", [cands[i] for p in pts for i in p], rc)
            for idx, pts in enumerate(compressed, start=1)
        ]
        prompt_json = planner.build_planner_prompt_json(node_dicts)
        assert len(prompt_json) <= 11500 and len(node_dicts) == len(compressed)

        # 确定性规划收敛到 6..15 篇宏观专题 + 1 篇备忘录
        plan_res = planner.deterministic_plan(
            rc, cands=cands, normal_clusters=compressed, special_clusters=[],
            confidential_scope=0, max_k=15, min_k=6,
        )
        assert 6 <= len(plan_res.features) <= 15
        assert plan_res.memo is not None and plan_res.memo.is_memo is True

        # score.py 密度门禁：单句单链无步骤无数据无提示词不能自立专题
        thin = _item(title="看个链接", summary="发了个网址", links=[{"url": "https://example.com"}],
                     evidence=[{"msg": "m1", "quote": "看看这个"}])
        rich = _item(
            title="Cursor 规则与 MCP 自动化完整实操",
            summary="实测 3 个关键步骤让代码审查提速 60%",
            tools=["Cursor", "MCP"],
            steps=["步骤1：配置 mcp.json", "步骤2：编写全局规则"],
            data_points=[{"metric": "耗时", "value": "降低 60%"}],
            evidence=[{"msg": "m1", "quote": "实测数据 1"}, {"msg": "m2", "quote": "实测数据 2"}],
            sources=[{"group_key": "g1", "group_name": "A群", "count": 2}, {"group_key": "g2", "group_name": "B群", "count": 1}],
            participants=["甲", "乙"],
        )
        assert score.is_rich(thin) is False
        assert score.is_rich(rich) is True
    finally:
        app.close()


def test_canary_nda_991_zero_cross_contamination_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CANARY_NDA_991 涉密零串扰金丝雀全链路单测。"""
    CANARY = "CANARY_NDA_991"
    app = _make_app(tmp_path, {
        "llm": {"provider": "openai_compat"},
        "privacy": {"cloud_llm_consent": True},
        "pipeline": {"confidential_max_features": 8, "chunk_chars": 8000, "chunk_max_msgs": 50},
    })
    try:
        app.store.upsert_group(GroupInfo(platform=Platform.FEISHU, native_id="pub_g1", name="开源AI技术交流群"), whitelisted=True, confidential=False)
        app.store.upsert_group(GroupInfo(platform=Platform.FEISHU, native_id="nda_g1", name="核心客户签约涉密群"), whitelisted=True, confidential=True)

        now = app.now()
        raw_msgs: list[RawMessage] = []
        pub_domains = ["向量检索", "图像生成", "语音合成"]
        for i in range(1, 4):
            raw_msgs.append(RawMessage(
                platform=Platform.FEISHU, group_native_id="pub_g1", group_name="开源AI技术交流群",
                native_id=f"pm{i}", sender_id=f"pu{i}", sender_name=f"公开群友{i}",
                sent_at=now - timedelta(minutes=50 - i),
                text=f"公开主题{i}：{pub_domains[i - 1]}引擎 OpenTool{i} 本地部署加速，步骤1下载步骤2建索引，实测耗时降低 45% https://github.com/org/opentool{i}",
            ))
        nda_domains = [
            "半导体良率", "医药分子", "量化风控", "能源调度", "航空仿真",
            "卫星遥感", "基因测序", "风电预测", "供应链金融", "跨境税务",
        ]
        for j in range(1, 11):
            raw_msgs.append(RawMessage(
                platform=Platform.FEISHU, group_native_id="nda_g1", group_name="核心客户签约涉密群",
                native_id=f"nm{j}", sender_id=f"nu{j}", sender_name=f"签约方{j}",
                sent_at=now - timedelta(minutes=40 - j),
                text=f"涉密项目{j} {CANARY}：{nda_domains[j - 1]}专有模型 Scheme{j} 参数调优，实测吞吐提升 {20 + j}%，成本下降 {j * 100} 元。",
            ))
        app.store.insert_messages(raw_msgs, source="collect")

        public_prompts_seen: list[tuple[str, str]] = []
        public_sse_events: list[dict[str, Any]] = []
        orig_publish = app.bus.publish

        def spy_publish(type_: str, data: Any = None, *, confidential: int | bool = 0) -> None:
            if not confidential:
                public_sse_events.append({"event": type_, "data": data})
            orig_publish(type_, data, confidential=confidential)

        monkeypatch.setattr(app.bus, "publish", spy_publish)

        class SpyDeterministicLLM(LLMProvider):
            name = "spy_llm"
            label = "Spy Deterministic LLM"
            model = "spy-v1"

            async def complete_json(self, system: str, user: str, schema: dict[str, Any], *, max_tokens: int = 2000,
                                    temperature: float = 0.2, task: str = "") -> LLMResult:
                import re as _re
                if task == "extract":
                    cands = []
                    for ln in user.splitlines():
                        m_ref = _re.search(r"\b(m\d+)\b", ln)
                        if not m_ref:
                            continue
                        ref = m_ref.group(1)
                        m_pub = _re.search(r"公开主题(\d+)", ln)
                        m_nda = _re.search(r"涉密项目(\d+)", ln)
                        if m_pub:
                            idx = int(m_pub.group(1))
                            dom = pub_domains[idx - 1]
                            cands.append({
                                "topic": f"OpenTool{idx}{dom}",
                                "title": f"OpenTool{idx} {dom}加速方案",
                                "hook": f"OpenTool{idx} 实测提速 45%",
                                "summary": f"使用 OpenTool{idx} 完成{dom}本地部署，实测耗时降低 45%，附完整参数。",
                                "category": f"0{idx} 分类{idx}",
                                "kind": "工具资源",
                                "tools": [f"OpenTool{idx}"],
                                "steps": [f"步骤1：安装 OpenTool{idx}", f"步骤2：配置{dom}索引"],
                                "data_points": [{"metric": "耗时", "value": "降低 45%", "msg": ref}],
                                "evidence": [{"msg": ref, "quote": f"公开主题{idx}：{dom}引擎 OpenTool{idx}"}],
                                "links": [{"url": f"https://github.com/org/opentool{idx}", "title": f"OpenTool{idx}", "msg": ref}],
                            })
                        elif m_nda and CANARY in ln:
                            idx = int(m_nda.group(1))
                            dom = nda_domains[idx - 1]
                            cands.append({
                                "topic": f"Scheme{idx}{dom}",
                                "title": f"{CANARY} {dom}方案 {idx}",
                                "hook": f"{CANARY} Scheme{idx} 吞吐提升",
                                "summary": f"{CANARY} 专属{dom}协议 Scheme{idx}，吞吐提升 {20 + idx}%，成本下降 {idx * 100} 元。",
                                "category": f"0{(idx % 5) + 1} 专有域{idx}",
                                "kind": "方法实操",
                                "tools": [f"Scheme{idx}"],
                                "steps": [f"步骤1：启用 {CANARY} Scheme{idx}", f"步骤2：校准{dom}参数"],
                                "data_points": [{"metric": "吞吐", "value": f"提升 {20 + idx}%", "msg": ref}],
                                "evidence": [{"msg": ref, "quote": f"涉密项目{idx} {CANARY}：{dom}专有模型 Scheme{idx}"}],
                            })
                    return LLMResult(text="", parsed={"items": cands, "noise_ratio": 0.0}, usage={"input_tokens": 120, "output_tokens": 120}, cost=0.0)

                if task == "planner":
                    start_i = user.find("[")
                    end_i = user.rfind("]")
                    nodes = json.loads(user[start_i:end_i + 1])
                    is_nda_scope = any(CANARY in str(nd.get("title", "")) or CANARY in str(nd.get("brief", "")) for nd in nodes)
                    if not is_nda_scope:
                        public_prompts_seen.append((task, user))
                        assert CANARY not in user
                    feats = []
                    for nd in nodes[: (8 if is_nda_scope else 15)]:
                        feats.append({
                            "title": f"{nd['title']}：实测拆解",
                            "one_liner": (nd.get("brief") or nd["title"])[:80],
                            "category": nd.get("category") or "01 工具与资源",
                            "cluster_ids": [nd["cid"]],
                            "outline": ["背景与核心拆解", "实操参数与实测数据"],
                        })
                    return LLMResult(
                        text="",
                        parsed={
                            "macro_trends": [{"text": "今日核心工具链加速落地", "basis": "多群实测对比"}],
                            "features": feats,
                            "memo_cids": [],
                            "drop_cids": [],
                        },
                        usage={"input_tokens": 100, "output_tokens": 100},
                        cost=0.0,
                    )

                if task == "article":
                    is_nda = CANARY in user
                    if not is_nda:
                        public_prompts_seen.append((task, user))
                    prefix = f"{CANARY} 内部" if is_nda else "公开"
                    return LLMResult(
                        text="",
                        parsed={
                            "title": f"{prefix}专题深度实操解析",
                            "hook": f"{prefix}核心实测结论：参数调优可稳定降低延迟。",
                            "sections": [
                                {"heading": "核心背景与实测效果", "paragraphs": [f"{prefix}实测显示并发处理效率稳定提升，已附核心步骤。"]},
                                {"heading": "关键配置与落地建议", "paragraphs": ["按步骤配置索引与并发上限即可复现，无需额外依赖。"]},
                            ],
                        },
                        usage={"input_tokens": 100, "output_tokens": 100},
                        cost=0.0,
                    )

                if task == "digest":
                    public_prompts_seen.append((task, user))
                    assert CANARY not in user
                    return LLMResult(
                        text="",
                        parsed={
                            "summary": "今日公开群聚焦本地检索工具链提速与自动化实操。",
                            "trends": [{"text": "本地工具链提速成为主流焦点", "basis": "公开群 3 组实测案例"}],
                            "groups": [],
                        },
                        usage={"input_tokens": 80, "output_tokens": 80},
                        cost=0.0,
                    )

                return LLMResult(text="{}", parsed={}, usage={"input_tokens": 10, "output_tokens": 10}, cost=0.0)

        spy_res = Resolved(SpyDeterministicLLM({}, {}), "spy_llm", "spy")
        monkeypatch.setattr("bureau.pipeline.extract.resolve_provider", lambda _a: spy_res)
        monkeypatch.setattr("bureau.pipeline.merge.resolve_provider", lambda _a: spy_res)
        monkeypatch.setattr("bureau.pipeline.compose.resolve_provider", lambda _a: spy_res)

        dto = asyncio.run(app.runner.run(RunRequest(
            trigger="manual", platforms=["feishu"], window_hours=2, window_mode="fixed_hours", dry_run=False, demo=False
        )))
        assert dto["status"] == "success", dto.get("error")
        pub_rid = dto["report_id"]
        assert pub_rid
        nda_rid = f"{pub_rid}-nda"

        pub_rep = app.store.get_report(pub_rid)
        nda_rep = app.store.get_report(nda_rid)
        assert pub_rep is not None and nda_rep is not None

        # 1. 公开报告 MD / summary / v2 JSON / 落盘 HTML / mobile HTML 0 次出现 CANARY_NDA_991
        assert CANARY not in (pub_rep.get("full_md") or "").replace("\\_", "_")
        assert CANARY not in (pub_rep.get("summary_md") or "").replace("\\_", "_")
        assert CANARY not in json.dumps(pub_rep.get("v2_data") or {}, ensure_ascii=False).replace("\\_", "_")
        pub_html = Path(pub_rep["files"]["html"]).read_text(encoding="utf-8")
        assert CANARY not in pub_html
        mob_html = mobile_html.render_mobile_html(pub_rep)
        assert CANARY not in mob_html
        nda_mob = mobile_html.render_mobile_html(nda_rep)
        assert CANARY not in nda_mob and "涉密签约群内参已隔离" in nda_mob

        # 2. 公开 KB、topic_memory、公开 SSE 事件、公开轨 LLM Prompt 0 次出现 CANARY_NDA_991
        pub_kb_rows, pub_kb_total = app.store.kb_list("live", limit=50, confidential=0)
        assert pub_kb_total >= 1
        for r in pub_kb_rows:
            full_kb = app.store.kb_get(r["id"]) or {}
            assert CANARY not in json.dumps(full_kb, ensure_ascii=False).replace("\\_", "_")
        for m in app.store.memory_recent("live", "2000-01-01"):
            assert CANARY not in json.dumps(m, ensure_ascii=False).replace("\\_", "_")
        assert CANARY not in json.dumps(public_sse_events, ensure_ascii=False).replace("\\_", "_")
        assert public_prompts_seen and all(CANARY not in p_txt for _, p_txt in public_prompts_seen)

        # 3. 涉密轨独立上限 <= 8 且专题 ID 为 {report_id}-nda-a{seq:02d}，零 seq 碰撞
        nda_arts = (nda_rep.get("v2_data") or {}).get("articles") or []
        assert 1 <= len(nda_arts) <= 8
        for a in nda_arts:
            assert a["id"].startswith(f"{pub_rid}-nda-a")
        _, nda_kb_total = app.store.kb_list("live", limit=50, confidential=1)
        assert nda_kb_total == len(nda_arts)
    finally:
        app.close()


# ========================================================================
# 4. 风向标叙事排版 + 视频全链路 + 图片质量漏斗 + 无宽表总览四件套
# ========================================================================

def test_video_pipeline_clean_media_and_ffmpeg_graceful_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _make_app(tmp_path)
    try:
        rc = _make_rc(app, run_id="r-vid")
        rc.raw = [{
            "id": 101,
            "native_id": "vid_msg_101",
            "platform": "feishu",
            "group_key": "feishu:g1",
            "group_name": "测试群",
            "sender_id": "u1",
            "sender_name": "小李",
            "sent_at": "2026-12-10T10:00:00+08:00",
            "ts": 1765332000,
            "kind": "video",
            "text": "[视频]",
            "attachments": [{"kind": "video", "title": "demo_clip.mp4", "extra": {"ref": "vid_key_1"}}],
        }]
        asyncio.run(clean.run(rc))
        assert len(rc.clean) == 1
        assert "[视频:" in rc.clean[0].text
        assert rc.clean[0].media is not None and rc.clean[0].media["kind"] == "video"

        # FFmpeg 缺失时优雅降级不崩溃
        monkeypatch.setattr("bureau.pipeline.compose_media.shutil.which", lambda _cmd: None)
        fake_mp4 = tmp_path / "demo_clip.mp4"
        fake_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 1024)
        meta = compose_media.extract_video_keyframe_and_meta(fake_mp4, tmp_path / "poster.jpg")
        assert meta["poster_path"] is None and meta["duration_sec"] is None and meta["ffmpeg_available"] is False

        # 视频卡片渲染：含关键帧 poster 与 <video controls preload="metadata"> + 连读导航
        it = _item(
            id="rep1-01",
            seq=1,
            title="视频演示：本地部署全过程",
            hook="实测 30 秒完成启动",
            tools=["LocalTool"],
            steps=["步骤1：运行启动脚本"],
            evidence=[{"ref": "m1", "group_name": "测试群", "platform": "feishu", "sender": "小李", "sent_at": "2026-12-10T10:00:00", "quote": "看演示视频"}],
            sources=[{"group_key": "feishu:g1", "group_name": "测试群", "platform": "feishu", "count": 1}],
            media=[{
                "ref": "m1",
                "kind": "video",
                "name": "demo_clip.mp4",
                "asset": "rep1_assets/m1_demo_clip.mp4",
                "poster_asset": "rep1_assets/m1_demo_clip_poster.jpg",
                "duration_sec": 32.5,
                "width": 1280,
                "height": 720,
                "why": "演示一键启动界面",
                "group_name": "测试群",
                "sender": "小李",
            }],
        )
        blks = compose_article.article_blocks(
            it,
            {
                "title": it.title,
                "hook": it.hook,
                "sections": [{"heading": "实操演示", "paragraphs": ["详见关键帧预览 [VID#1]，按命令即可启动。"]}],
            },
            compose_article.article_sources(it),
            nav_prev=None,
            nav_next=("a-02", "下一篇专题"),
        )
        rendered_html = mdblocks.to_html(blks)
        assert "<video" in rendered_html and "controls" in rendered_html and 'preload="metadata"' in rendered_html
        assert "poster=" in rendered_html
        assert "art-nav" in rendered_html and "下一篇" in rendered_html
    finally:
        app.close()


def test_image_quality_funnel_dedup_and_quota(tmp_path: Path) -> None:
    tiny_file = tmp_path / "tiny.png"
    tiny_file.write_bytes(_png_bytes(64, 64))
    ok1, reason1 = compose_media.check_image_quality(tiny_file)
    assert not ok1 and ("体积" in reason1 or "分辨率" in reason1)

    small_dim = tmp_path / "small_dim.png"
    small_dim.write_bytes(_png_bytes(120, 120, min_bytes=20000))
    ok2, reason2 = compose_media.check_image_quality(small_dim)
    assert not ok2 and "分辨率" in reason2

    good1 = tmp_path / "good1.png"
    good1.write_bytes(_png_bytes(640, 480, variant=1, min_bytes=22000))
    ok3, _ = compose_media.check_image_quality(good1)
    assert ok3 is True

    # 近似图 dHash 感知哈希去重（缩放+二次 JPEG 压缩后汉明距离 <= 6）
    good1_recomp = tmp_path / "good1_small.jpg"
    Image.open(good1).resize((480, 360), Image.Resampling.BILINEAR).save(good1_recomp, format="JPEG", quality=75)
    h1 = compose_media.compute_dhash(good1)
    h2 = compose_media.compute_dhash(good1_recomp)
    assert h1 is not None and h2 is not None
    assert compose_media.hamming_distance(h1, h2) <= 6

    # 动态专题配额（每专题最多 3 张、全局最多 5 张）
    img_entries = [
        {"item_id": f"r-0{idx}", "ref": f"m{idx}_{k}", "name": f"img_{idx}_{k}.png"}
        for idx in (1, 2) for k in range(5)
    ]
    selected = compose_media.select_images_by_article_quota(img_entries, per_article_max=3, global_max=5)
    assert len(selected) == 5
    cnt_a1 = sum(1 for e in selected if e["item_id"] == "r-01")
    cnt_a2 = sum(1 for e in selected if e["item_id"] == "r-02")
    assert cnt_a1 == 3 and cnt_a2 == 2


def test_narrative_article_inline_figure_and_zero_table_overview(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    try:
        rc = _make_rc(app, run_id="r-ov")
        rc.macro_trends = [
            {"text": "本地多模态 Agent 进入生产提速期", "basis": "3 个技术群实测对比"},
            {"text": "网盘合集合规中转成为高转化主线", "basis": "资源池多条分享"},
            {"text": "开源小模型本地量化显存减半", "basis": "2 篇压测数据"},
        ]
        it = _item(
            id="rep-ov-01",
            seq=1,
            rank=1,
            is_feature=True,
            title="本地检索提速 3 倍：参数与实测",
            hook="开箱即用的向量索引调优方案",
            tools=["FastVec"],
            steps=["步骤1：安装 FastVec", "步骤2：开启 mmap"],
            links=[
                {"url": "https://github.com/demo/fastvec", "title": "FastVec", "kind": "github", "meta": {"stars": 3200, "language": "Rust"}, "note": "高性能本地向量检索"},
                {"url": "https://x.com/dev/status/123456", "title": "X 实测贴", "kind": "x", "meta": {"author": "@dev", "likes": 450, "retweets": 98}, "note": "对比基准数据"},
                {"url": "https://mp.weixin.qq.com/s/abcdef", "title": "深度拆解长文", "kind": "wechat_article", "meta": {"author": "技术周刊", "words": 4800, "summary": "详细讲清量化原理"}},
                {"url": "https://pan.quark.cn/s/AbCdEf123", "title": "基准测试数据包", "kind": "netdisk", "code": "9k2m", "meta": {"provider": "quark"}, "note": "含 5GB 测试集"},
            ],
            media=[{"ref": "m1", "kind": "image", "name": "bench.png", "asset": "rep-ov_assets/m1_bench.png", "why": "压测延迟对比曲线图"}],
            evidence=[{"ref": "m1", "group_name": "AI群A", "platform": "feishu", "sender": "阿强", "sent_at": "2026-12-10T09:00:00", "quote": "实测数据"}],
            sources=[{"group_key": "feishu:g1", "group_name": "AI群A", "platform": "feishu", "count": 2}],
        )
        rc.items = [it]

        # 1. article_input 必须完整透传 URL、提取码、平台与 IMG#1
        inp = compose_article.article_input(it)
        assert any(l.get("code") == "9k2m" and l.get("provider") == "quark" for l in inp["links"])
        assert inp["media"][0]["code"] == "IMG#1"

        # 2. 正文就地插 <figure> + 摒弃 7 节空废话（无提示词时绝不印空节）
        art_blocks = compose_article.article_blocks(
            it,
            {
                "title": it.title,
                "hook": it.hook,
                "sections": [
                    {"heading": "架构改造与实测曲线", "paragraphs": ["开启 mmap 后内存减半，压测曲线见 [IMG#1]。"]},
                    {"heading": "落地注意事项", "paragraphs": ["建议先用基准测试包验证吞吐。"]},
                ],
            },
            compose_article.article_sources(it),
        )
        art_html = mdblocks.to_html(art_blocks)
        art_md = mdblocks.to_md(art_blocks)
        assert art_md.startswith("# 01-")
        assert "<figure" in art_html and "<figcaption>" in art_html
        assert "提示词 / 参数原文" not in art_md
        assert "待洗内阅线索" in art_md

        # 3. 总览四件套与底部四大全局资源池：0 个 <table>，全用 <ul><li> + 管道符「｜」
        rc.v2["summary"] = "今日技术群聚焦本地向量索引提速。"
        rc.judgments = list(rc.macro_trends)
        it.article = {"title": it.title, "hook": it.hook, "blocks": art_blocks, "sources": compose_article.article_sources(it)}
        sec_res = sections.build_sections(rc, rc.items, "rep-ov", confidential=0)
        ov_html = mdblocks.to_html(sec_res["blocks"]["overview"])
        res_html = mdblocks.to_html(sec_res["blocks"]["resources"])
        assert "<table" not in ov_html.lower()
        assert "<table" not in res_html.lower()
        assert "｜" in ov_html and "待洗内阅线索" in ov_html
        assert "今日风向速览" in ov_html
    finally:
        app.close()


# ========================================================================
# 5. 知识库严进闸门 + 黑洞封顶 + kb_sanitize.py + research 去空转 + 开源门禁
# ========================================================================

def test_archive_kb_gate_blocks_offline_memo_and_low_density(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    try:
        rc = _make_rc(app, run_id="r-kb-gate", dry_run=False, demo=False)
        rc.totals["llm_provider"] = "codex_cli"
        it_offline = _item(id="rep-01", seq=1, is_feature=True, title="离线降级稿",
                           tools=["T1"], steps=["s1"], data_points=[{"metric": "m", "value": "10%"}], core=["t1", "a", "b"],
                           evidence=[{"msg": "m1"}, {"msg": "m2"}])
        it_memo = _item(id="rep-02", seq=2, is_feature=True, is_memo=True, title="今日社群实战排障与技巧备忘录",
                        tools=["T2"], steps=["s1"], data_points=[{"metric": "m", "value": "10%"}], core=["t2", "c", "d"],
                        evidence=[{"msg": "m3"}, {"msg": "m4"}])
        it_thin = _item(id="rep-03", seq=3, is_feature=True, title="单句水贴",
                        core=["thin", "x", "y"], evidence=[{"msg": "m5"}])
        it_good = _item(id="rep-04", seq=4, is_feature=True, title="高质量在线实测专题",
                        tools=["Cursor"], steps=["步骤1", "步骤2"], data_points=[{"metric": "速度", "value": "提速 50%"}],
                        core=[f"kw{i}" for i in range(30)],
                        evidence=[{"msg": "m6"}, {"msg": "m7"}],
                        sources=[{"group_key": "g1", "group_name": "群1", "count": 2}])
        rc.items = [it_offline, it_memo, it_thin, it_good]
        rc.report = {
            "id": "rep-gate",
            "v2_data": {
                "articles": [
                    {"item_id": "rep-01", "title": it_offline.title, "hook": "h", "body_md": "# off", "sources": [], "provider": "offline", "degraded_offline": True},
                    {"item_id": "rep-02", "title": it_memo.title, "hook": "h", "body_md": "# memo", "sources": [], "provider": "memo", "is_memo": True},
                    {"item_id": "rep-03", "title": it_thin.title, "hook": "h", "body_md": "# thin", "sources": [], "provider": "codex_cli"},
                    {"item_id": "rep-04", "title": it_good.title, "hook": "h", "body_md": "# good\n实测内容完整。", "sources": [], "provider": "codex_cli"},
                ]
            },
        }
        created, merged = archive.write_kb(rc)
        assert created == 1 and merged == 0
        rows, total = app.store.kb_list("live", confidential=0)
        assert total == 1 and rows[0]["title"] == "高质量在线实测专题"
        full = app.store.kb_get(rows[0]["id"]) or {}
        assert len(full["keywords"]) <= KB_MAX_KEYWORDS
    finally:
        app.close()


def test_kb_freeze_keywords_and_auto_seal_blackhole(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    try:
        kws_initial = [f"anchor{i}" for i in range(20)]
        kb1, st1 = app.store.kb_upsert(
            "live",
            {"title": "长期主题", "category": "01 工具与资源", "fingerprint": "fp-long", "keywords": kws_initial,
             "body_md": "# 长期主题\n" + "内容段落。" * 200, "sources": []},
            day="2026-12-01", report_id="r1", confidential=0,
        )
        assert st1 == "created"
        kb2, st2 = app.store.kb_upsert(
            "live",
            {"title": "长期主题", "category": "01 工具与资源", "fingerprint": "fp-long",
             "keywords": ["brandnew1", "brandnew2", "anchor0", "anchor1", "anchor2"],
             "body_md": "# 长期主题\n次日更新。", "sources": []},
            day="2026-12-02", report_id="r2", confidential=0,
        )
        assert kb2 == kb1 and st2 == "merged"
        rec = app.store.kb_get(kb1) or {}
        assert len(rec["keywords"]) == KB_MAX_KEYWORDS
        assert "brandnew1" not in rec["keywords"]

        big_chunk = "实测详细记录与参数配置。" * 500
        kb_prev = kb1
        sealed_happened = False
        for d_idx in range(3, 10):
            new_id, st = app.store.kb_upsert(
                "live",
                {"title": "长期主题", "category": "01 工具与资源", "fingerprint": "fp-long",
                 "keywords": kws_initial[:5], "body_md": f"# 长期主题\n第 {d_idx} 天：\n{big_chunk}", "sources": []},
                day=f"2026-12-0{d_idx}", report_id=f"r{d_idx}", confidential=0,
            )
            if new_id != kb_prev and st == "created":
                sealed_happened = True
                old_row = app.store.kb_get(kb_prev) or {}
                assert is_sealed_kb(old_row) is True
                assert KB_SEALED_TAG in (old_row.get("tags") or [])
                vers = app.store.kb_versions(kb_prev)
                assert any("自动封卷" in v["note"] for v in vers)
                break
        assert sealed_happened is True
    finally:
        app.close()


def test_kb_sanitize_dry_run_and_apply_with_cold_backup(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    try:
        db_path = app.paths.db
        with app.store.db.tx():
            now = app.store.now_iso()
            app.store.db.execute(
                "INSERT INTO kb_articles(id, scope, title, category, tags, hook, risk_flags, fingerprint, keywords, links, "
                "body_md, sources, first_day, last_day, confidential, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "kb-off-1", "live", "离线废稿", "其它", "[]", "h", "[]", "fp-off", '["a","b"]', "[]",
                    "# 离线废稿\n原文没有给出成本或收益数字。\n本话题没有提示词或参数原文。\n本次未做联网扩展。",
                    "[]", "2026-12-01", "2026-12-01", 0, now, now,
                ),
            )
            bh_parts = ["# 超级黑洞专题\n基础正文内容。" * 100]
            for day_i in range(1, 9):
                bh_parts.append(f"## 2026-12-0{day_i} 更新\n\n" + (f"第{day_i}天长篇累赘记录数据。" * 800))
            bh_body = "\n\n".join(bh_parts)
            assert len(bh_body) > 70000
            app.store.db.execute(
                "INSERT INTO kb_articles(id, scope, title, category, tags, hook, risk_flags, fingerprint, keywords, links, "
                "body_md, sources, first_day, last_day, confidential, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "kb-bh-1", "live", "超级黑洞专题", "01 工具与资源", '["AI"]', "黑洞", "[]", "fp-bh",
                    json.dumps([f"k{i}" for i in range(40)]), "[]", bh_body, "[]",
                    "2026-12-01", "2026-12-08", 0, now, now,
                ),
            )
            app.store.db.execute(
                "INSERT INTO kb_articles(id, scope, title, category, tags, hook, risk_flags, fingerprint, keywords, links, "
                "body_md, sources, first_day, last_day, confidential, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "kb-kw-1", "live", "正常但词多", "01 工具与资源", "[]", "正常", "[]", "fp-kw",
                    json.dumps([f"w{i}" for i in range(45)]), "[]", "# 正常专题\n高质量实测结论与代码参数。", "[]",
                    "2026-12-05", "2026-12-05", 0, now, now,
                ),
            )
            app.store.db.execute(
                "INSERT INTO topic_memory(scope, title, category, keywords, links, first_seen, last_seen, seen_count, history, last_item_id, heat) "
                "VALUES('live', '', '其它', '[]', '[]', '2026-12-01', '2026-12-01', 1, '[]', NULL, 0.0)",
            )

        dry = sanitize_kb_database(db_path, dry_run=True, scope="live")
        assert dry["offline_removed_count"] == 1
        assert dry["blackholes_split_count"] == 1
        assert dry["keywords_trimmed_count"] == 1
        assert dry["memory_removed"] == 1
        assert dry["backup_path"] is None
        assert app.store.kb_get("kb-off-1") is not None

        res = sanitize_kb_database(db_path, dry_run=False, scope="live", backup_dir=tmp_path / "cold_backups")
        assert res["backup_path"] is not None
        bpath = Path(res["backup_path"])
        assert bpath.is_file() and bpath.stat().st_size > 0

        assert app.store.kb_get("kb-off-1") is None
        bh_old = app.store.kb_get("kb-bh-1")
        assert bh_old is not None and is_sealed_kb(bh_old) is True
        assert len(bh_old["body_md"]) <= KB_MAX_BODY_CHARS + 10
        assert len(bh_old["keywords"]) <= KB_MAX_KEYWORDS
        conn = sqlite3.connect(str(db_path))
        snap = conn.execute("SELECT body_md FROM kb_versions WHERE kb_id='kb-bh-1' AND report_id='kb-sanitize'").fetchone()
        conn.close()
        assert snap is not None and len(snap[0]) == len(bh_body)
        cont_id = res["blackholes_split"][0].get("continuation_id")
        assert cont_id
        cont_row = app.store.kb_get(cont_id)
        assert cont_row is not None and len(cont_row["body_md"]) <= KB_MAX_BODY_CHARS + 10
        kw_row = app.store.kb_get("kb-kw-1") or {}
        assert len(kw_row["keywords"]) == KB_MAX_KEYWORDS
    finally:
        app.close()


def test_compose_research_top5_and_antibot_early_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target_url = "https://github.com/example/fast-tool"
    b64 = base64.urlsafe_b64encode(target_url.encode("utf-8")).decode("ascii").rstrip("=")
    unwrapped = research_search._unwrap_search_url(f"https://www.bing.com/ck/a?u=a1{b64}&ntb=1")
    assert unwrapped == target_url
    assert research_search._is_anti_bot_html("<html><title>百度安全验证</title>wappass.baidu.com</html>") is True
    assert research_search._is_anti_bot_html("<html><body>正常技术文档正文</body></html>") is False

    app = _make_app(tmp_path, {
        "privacy": {"cloud_llm_consent": True},
        "research": {"enabled": True, "provider": "follow_llm", "max_articles": 5, "max_searches": 30, "per_article_queries": 2, "anti_bot_early_stop": 3},
    })
    try:
        rc = _make_rc(app, run_id="r-res")
        rc.items = [
            _item(id=f"rep-{i:02d}", seq=i, is_feature=True, score=100 - i, title=f"高分专题 {i}", topic=f"话题{i}", tools=[f"Tool{i}"])
            for i in range(1, 13)
        ]

        search_calls = {"n": 0}

        class FakeResearchMod:
            ResearchContext = ResearchContext

            async def web_search(self, ctx: Any, query: str, count: int = 5) -> list[SearchHit]:
                search_calls["n"] += 1
                return []

            async def fetch_page(self, ctx: Any, url: str, max_chars: int = 6000) -> PageContent:
                return PageContent(url=url, title=None, markdown="", ok=False, error="blocked")

        class DummyLLM(LLMProvider):
            name = "dummy"
            model = "m"

            async def complete_json(self, system: str, user: str, schema: dict[str, Any], **kw: Any) -> LLMResult:
                raise RuntimeError("fallback to offline queries")

        monkeypatch.setattr("bureau.pipeline.compose_research.research_api", lambda: (FakeResearchMod(), ""))
        stats = asyncio.run(compose_research.run_research(rc, DummyLLM({}, {}), {}))
        assert stats["focused_articles"] == 5
        assert stats["early_stopped"] is True
        assert search_calls["n"] == 3
    finally:
        app.close()


def test_release_guard_catches_example_private_track_and_planner_scope(tmp_path: Path) -> None:
    fake_repo = tmp_path / "oss_repo"
    (fake_repo / "config").mkdir(parents=True)
    (fake_repo / "bureau" / "pipeline").mkdir(parents=True)
    (fake_repo / "config" / "settings.example.yaml").write_text(
        "interests:\n  high_categories:\n    - 10 网盘拉新与副业实操\n", encoding="utf-8"
    )
    (fake_repo / "bureau" / "pipeline" / "planner.py").write_text("def plan_track(): pass\n", encoding="utf-8")
    (fake_repo / "bureau" / "pipeline" / "merge.py").write_text("def run(): pass\n", encoding="utf-8")

    findings = release_guard.scan_repository(fake_repo)
    rules = {f.rule for f in findings}
    assert "oss_purity_example_private_track" in rules
    assert "planner_confidential_scope_guard" in rules


# ========================================================================
# 6. 审校回归专项测试（全覆盖 2 P0 + 7 P1 + 4 P2）
# ========================================================================

def test_p0_1_kb_sanitize_lossless_multi_volume_dangling_refs_and_sealed_tag(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    try:
        db_path = app.paths.db
        now = app.store.now_iso()
        # 构造 76k+ 字多日黑洞，且附带 12 个旧 tag（验证 P2-1 KB_SEALED_TAG 置首不被截断）
        bh_parts = ["# 多日超大黑洞\n首日摘要与基础架构说明。" * 80]
        for d in range(1, 9):
            bh_parts.append(f"## 2026-12-0{d} 更新\n\nUNIQUE_DAY_TOKEN_{d} " + (f"第{d}天完整实测记录。" * 950))
        bh_body = "\n\n".join(bh_parts)
        assert len(bh_body) > 76000
        twelve_tags = [f"tag_{i:02d}" for i in range(12)]

        with app.store.db.tx():
            app.store.db.execute(
                "INSERT INTO kb_articles(id, scope, title, category, tags, hook, risk_flags, fingerprint, keywords, links, "
                "body_md, sources, first_day, last_day, confidential, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "kb-off-dangling", "live", "离线废稿", "其它", "[]", "h", "[]", "fp-off-d", '["a"]', "[]",
                    "# 离线废稿\n原文没有给出成本或收益数字。\n本话题没有提示词或参数原文。\n本次未做联网扩展。",
                    "[]", "2026-12-01", "2026-12-01", 0, now, now,
                ),
            )
            app.store.db.execute(
                "INSERT INTO kb_articles(id, scope, title, category, tags, hook, risk_flags, fingerprint, keywords, links, "
                "body_md, sources, first_day, last_day, confidential, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "kb-bh-lossless", "live", "多日超大黑洞", "01 工具与资源", json.dumps(twelve_tags), "黑洞", "[]",
                    "fp-bh-lossless", json.dumps([f"kw{i}" for i in range(30)]), "[]", bh_body, "[]",
                    "2026-12-01", "2026-12-08", 0, now, now,
                ),
            )
            app.store.save_report(
                {
                    "id": "rep-dangling",
                    "run_id": "run-d1",
                    "title": "历史报告",
                    "date_label": "2026-12-01",
                    "window_label": "12-01 00:00 ~ 12-01 23:59",
                    "window_start": now,
                    "window_end": now,
                    "is_demo": False,
                    "dry_run": False,
                    "confidential": 0,
                    "summary_md": "sum",
                    "full_md": "full",
                    "v2_data": {"articles": [{"id": "rep-dangling-a01", "kb_id": "kb-off-dangling"}]},
                    "files": {},
                    "created_at": now,
                },
                [],
            )

        # dry_run 物理只读，不修改库文件
        dry = sanitize_kb_database(db_path, dry_run=True, scope="live")
        assert dry["blackholes_split_count"] == 1
        assert dry["blackholes_split"][0]["volumes_count"] >= 5
        assert dry["dangling_report_kb_refs_cleared"] == 1

        res = sanitize_kb_database(db_path, dry_run=False, scope="live", backup_dir=tmp_path / "cold")
        assert res["dangling_report_kb_refs_cleared"] == 1
        # 悬空 kb_id 已被安全置空
        rep_row = app.store.get_report("rep-dangling") or {}
        assert (rep_row.get("v2_data") or {})["articles"][0]["kb_id"] is None

        # 多卷无损拆分：每卷 <= 15,000 字，所有 8 天内容全部留在 kb_articles 与 kb_fts 中零丢字
        vol_ids = res["blackholes_split"][0]["volume_ids"]
        assert len(vol_ids) >= 5
        all_vol_bodies = []
        for idx_v, vid in enumerate(vol_ids):
            vrow = app.store.kb_get(vid)
            assert vrow is not None
            assert len(vrow["body_md"]) <= KB_MAX_BODY_CHARS + 50
            all_vol_bodies.append(vrow["body_md"])
            if idx_v < len(vol_ids) - 1:
                assert is_sealed_kb(vrow) is True
                assert KB_SEALED_TAG in (vrow.get("tags") or [])
                assert len(vrow.get("tags") or []) <= 12
        joined = "\n".join(all_vol_bodies)
        for d in range(1, 9):
            tok = f"UNIQUE_DAY_TOKEN_{d}"
            assert tok in joined, f"中间天数 {tok} 丢失！"
            hits, total = app.store.kb_list("live", q=tok, confidential=0)
            assert total >= 1 and any(h["id"] in vol_ids for h in hits), f"kb_fts 检索不到 {tok}"
    finally:
        app.close()


def test_p0_2_small_window_100pct_failure_triggers_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _make_app(tmp_path, {
        "llm": {"provider": "openai_compat", "concurrency": 1},
        "privacy": {"cloud_llm_consent": True},
        "pipeline": {"chunk_chars": 8000, "chunk_max_msgs": 50, "fail_fast_consecutive": 3, "fail_closed_on_circuit_break": True},
    })
    try:
        now = app.now()
        app.store.upsert_group(GroupInfo(platform=Platform.FEISHU, native_id="g_small", name="小窗口群"), whitelisted=True)
        app.store.insert_messages([
            RawMessage(
                platform=Platform.FEISHU, group_native_id="g_small", group_name="小窗口群",
                native_id="m_small_1", sender_id="u1", sender_name="群友甲",
                sent_at=now - timedelta(minutes=10),
                text="小窗口仅 1 块消息，测试 100% 失败必须 Fail-Closed 熔断，绝不降级离线稿。",
            )
        ], source="collect")

        class AlwaysFailLLM(LLMProvider):
            name = "codex_cli"
            label = "Codex CLI (always-fail stub)"
            model = "gpt-5"

            async def complete_json(self, system: str, user: str, schema: dict[str, Any], **kw: Any) -> LLMResult:
                raise TimeoutError("single chunk timed out")

        monkeypatch.setattr("bureau.pipeline.extract.resolve_provider",
                            lambda _a: Resolved(AlwaysFailLLM({}, {}), "codex_cli", "stub"))
        dto = asyncio.run(app.runner.run(RunRequest(
            trigger="manual", platforms=["feishu"], window_hours=2, window_mode="fixed_hours", dry_run=False, demo=False
        )))
        assert dto["status"] == "failed"
        assert "100%" in str(dto.get("error") or "") or "熔断" in str(dto.get("error") or "")
        assert app.store.list_reports(limit=10)[1] == 0
        assert app.store.kb_list("live", confidential=0)[1] == 0
        assert app.store.last_success_window_end(schedule_id=None, platforms=["feishu"]) is None

        # 同样验证 compose.write_articles 仅 1 篇专题 100% 失败时触发 FailClosedAbort
        from bureau.pipeline import compose as compose_mod
        from bureau.pipeline.models import FailClosedAbort

        rc = _make_rc(app, run_id="r-comp-fc", dry_run=False)
        rc.items = [_item(id="rep-fc-01", seq=1, is_feature=True, title="单篇专题", evidence=[{"ref": "m1", "quote": "q"}])]
        with pytest.raises(FailClosedAbort):
            asyncio.run(compose_mod.write_articles(rc, AlwaysFailLLM({}, {}), ""))
        assert rc.llm_circuit_open is True
    finally:
        app.close()


def test_p1_1_permanent_error_regex_adapter_outage_probe_empty_and_whitelist_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. 裸 403/404 文本绝不误判为永久退群；明确 HTTP/状态码/退群词精准识别
    assert not collect.is_permanent_group_error("IncompleteRead(404 bytes read, 1024 more expected)")
    assert not collect.is_permanent_group_error("json parse error at line 2 column 403")
    assert not collect.is_permanent_group_error("request id-403-ok failed to decode")
    assert collect.is_permanent_group_error("HTTP 403 Forbidden")
    assert collect.is_permanent_group_error("status_code=404 chat missing")
    assert collect.is_permanent_group_error("404 Not Found")

    app = _make_app(tmp_path, {"sources": {"feishu": {"enabled": True, "adapter": "feishu.bot"}}})
    try:
        for i in range(1, 5):
            app.store.upsert_group(GroupInfo(platform=Platform.FEISHU, native_id=f"g{i}", name=f"活跃群{i}"), whitelisted=True)

        class OutageCollector:
            async def list_groups(self) -> list[GroupInfo]:
                return []

            async def aclose(self) -> None:
                return None

            async def fetch_messages(self, group: GroupInfo, since: datetime, until: datetime, **kw: Any) -> Any:
                raise RuntimeError("HTTP 403 Forbidden: tenant token revoked")

        monkeypatch.setattr("bureau.pipeline.collect.create_platform_collector", lambda *_a, **_k: OutageCollector())

        # 2. 同平台 4 群全报 403 -> 触发适配器故障保护，不累加 permanent_fail_count，0 群被踢
        from bureau.pipeline.models import StopPipeline

        rc = _make_rc(app, run_id="r-outage", dry_run=False, platforms=["feishu"])
        with pytest.raises(StopPipeline):
            asyncio.run(collect.run(rc))
        assert len(rc.failed_groups) == 4
        assert not rc.v2.get("stale_archived_groups")
        for i in range(1, 5):
            g = app.store.get_group(f"feishu:g{i}") or {}
            assert bool(g.get("stale_archived")) is False
            assert int(g.get("permanent_fail_count") or 0) == 0

        # 3. prune_stale_whitelisted_groups(probe=True) 遇空 list_groups() 记 probe_errors，绝不清空全平台
        pr = asyncio.run(collect.prune_stale_whitelisted_groups(app, platform="feishu", probe=True, dry_run=False))
        assert "feishu" in pr["probe_errors"]
        assert pr["archived"] == 0

        # 4. 手动重新开启白名单（bulk_whitelist True）自动清除 stale_archived 与 permanent_fail_count
        app.store.record_group_permanent_failure("feishu:g1", "not_in_chat", threshold=1)
        assert bool((app.store.get_group("feishu:g1") or {}).get("stale_archived")) is True
        app.store.bulk_whitelist(["feishu:g1"], True)
        g1_after = app.store.get_group("feishu:g1") or {}
        assert bool(g1_after.get("stale_archived")) is False
        assert int(g1_after.get("permanent_fail_count") or 0) == 0
    finally:
        app.close()


def test_p1_2_manual_since_last_uses_active_plats_and_first_run_fallback(tmp_path: Path) -> None:
    app = _make_app(tmp_path, {
        "sources": {
            "feishu": {"enabled": True, "adapter": "feishu.bot"},
            "wechat": {"enabled": False},
        }
    })
    try:
        # 仅 feishu 启用并有白名单群（active_plats={"feishu"}），其他平台未启用
        app.store.upsert_group(GroupInfo(platform=Platform.FEISHU, native_id="fg1", name="飞书活跃群"), whitelisted=True)
        now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        t_manual = (now - timedelta(hours=6)).isoformat(timespec="seconds")
        app.store.create_run(
            "r-m-1", trigger="manual", schedule_id=None, dry_run=False, is_demo=False,
            window_start=(now - timedelta(hours=30)).isoformat(timespec="seconds"), window_end=t_manual,
            params={"platforms": ["feishu"], "window_mode": "fixed_hours"},
        )
        app.store.update_run("r-m-1", status="success", finished_at=t_manual)

        # 首次手动 since_last：按 active_plats={"feishu"}（而非硬编码全 5 平台）命中 6 小时前终点，不重抓 72h
        s, e = compute_window(app, demo=False, window_mode="since_last", trigger="manual", now=now, platforms=None)
        assert abs((e - s).total_seconds() - 6 * 3600) < 5
    finally:
        app.close()


def test_p1_3_codex_cli_duration_bucket_floor_and_semaphore_key(tmp_path: Path) -> None:
    from bureau.llm.codex_cli import CodexCliProvider

    app = _make_app(tmp_path, {
        "llm": {"provider": "codex_cli", "codex_cli": {"timeout_sec": 600}},
        "pipeline": {"max_duration_sec": 1800, "stage_budget_ratios": {"extract": 0.55, "planner": 0.10, "compose": 0.35}},
    })
    try:
        rc = _make_rc(app, run_id="r-codex-floor")
        rc.llm_provider = "codex_cli"
        # 模拟 planner 已耗时 500s（远超 1800*0.10=180s），但因为 codex_cli 保底 >= 1200s 仍未误超时
        rc.stage_started_monotonic["planner"] = rc.started_monotonic - 500.0
        assert rc.budget_reason("planner") is None
        # 超过 1200s 保底才触发阶段耗时上限
        rc.stage_started_monotonic["planner"] = rc.started_monotonic - 1300.0
        assert rc.budget_reason("planner") is not None

        # _SEMAPHORES 按 (loop_id, concurrency) 缓存，修改并发度立即生效
        async def _check_sems() -> tuple[Any, Any]:
            p1 = CodexCliProvider({"concurrency": 1}, {})
            p2 = CodexCliProvider({"concurrency": 3}, {})
            return p1._sem(), p2._sem()

        s1, s2 = asyncio.run(_check_sems())
        assert s1 is not s2
    finally:
        app.close()


def test_p1_5_netdisk_monetize_status_unified_and_hydrated_from_extracted_links(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    try:
        now = app.store.now_iso()
        app.store.upsert_group(GroupInfo(platform=Platform.FEISHU, native_id="pub_g", name="公开群"), whitelisted=True, confidential=False)
        app.store.upsert_group(GroupInfo(platform=Platform.FEISHU, native_id="nda_g", name="涉密群"), whitelisted=True, confidential=True)
        url_relayed = "https://pan.quark.cn/s/RelayedLinkAbC"
        url_pending = "https://pan.quark.cn/s/PendingLinkXyZ"
        url_nda = "https://pan.quark.cn/s/SecretNdaLink999"

        for u, sync_obj, gkey, conf in (
            (url_relayed, {"pan_workbench": {"relay_status": "relayed"}}, "feishu:pub_g", 0),
            (url_pending, {"pan_workbench": {"relay_status": "dry_checked"}}, "feishu:pub_g", 0),
            (url_nda, {"pan_workbench": {"relay_status": "relayed"}}, "feishu:nda_g", 1),
        ):
            lid, _ = app.store.upsert_extracted_link(
                u, final_url=u, host="pan.quark.cn", kind="netdisk", title="网盘资源",
                external_sync=sync_obj, seen_at=now,
            )
            app.store.upsert_link_mention(lid, group_key=gkey, confidential=conf, sent_at=now)

        rc = _make_rc(app, run_id="r-nd-sync")
        it = _item(
            id="rep-nd-01", seq=1, is_feature=True, title="网盘资源测试",
            links=[
                {"kind": "netdisk", "url": url_relayed, "title": "已换链资源", "code": "a1b2", "meta": {"provider": "quark"}},
                {"kind": "netdisk", "url": url_pending, "title": "未换链线索", "code": "c3d4", "meta": {"provider": "quark"}},
                {"kind": "netdisk", "url": url_nda, "title": "含涉密关联", "code": "e5f6", "meta": {"provider": "quark"}},
            ],
            evidence=[{"ref": "m1", "sender": "群友甲", "group_name": "公开群", "sent_at": now, "quote": "分享资源"}],
        )
        it.article = {"title": it.title, "hook": it.hook, "sections": [{"heading": "资源汇总", "paragraphs": ["见下方链接。"]}], "sources": []}
        res = sections.build_sections(rc, [it], "rep-nd", confidential=0)
        by_url = {r["url"]: r for r in res["resources"]}
        assert by_url[url_relayed]["monetize_status"] == "ready"
        assert by_url[url_relayed]["monetize_label"] == "创收可用"
        assert by_url[url_pending]["monetize_status"] == "pending_wash"
        assert by_url[url_pending]["monetize_label"] == "待洗内阅线索"
        # 含涉密 mention 的链接被 NOT_CONFIDENTIAL_SQL 阻断，不回填已换链状态
        assert by_url[url_nda]["monetize_status"] == "pending_wash"
        # 专题正文内也同步亮起「创收可用」
        assert "创收可用" in (it.article.get("body_md") or "")
    finally:
        app.close()


def test_p1_6_inline_caption_tag_strip_video_md_and_mobile_poster_path(tmp_path: Path) -> None:
    # 1. 正文剥离 [IMG#1]/[VID#1]，图片 Markdown 图注直接写入 alt 不重复斜体，视频 Markdown 无 Emoji 且含 #poster=
    it = _item(
        id="rep-m-01", seq=1, is_feature=True, title="图文混排与视频测试",
        media=[
            {"ref": "m1", "kind": "image", "name": "raw_001.png", "asset": "rep_assets/m1.png", "why": "压测吞吐提升 3 倍曲线"},
            {"ref": "m2", "kind": "video", "name": "clip.mp4", "asset": "rep_assets/m2.mp4", "poster_asset": "rep_assets/m2_poster.jpg", "duration_sec": 18.0, "width": 1280, "height": 720, "why": "命令行启动录屏"},
        ],
        evidence=[{"ref": "m1", "group_name": "测试群", "platform": "feishu", "sender": "甲", "sent_at": "2026-12-10T09:00:00", "quote": "看实测图"}],
        sources=[{"group_key": "feishu:g1", "group_name": "测试群", "platform": "feishu", "count": 1}],
    )
    blks = compose_article.article_blocks(
        it,
        {
            "title": it.title,
            "hook": "图文视频就地混排验证",
            "sections": [
                {"heading": "实测结论（见 [IMG#1]）", "paragraphs": ["开启并发后吞吐暴涨（详见 [IMG#1]），启动流程见 [VID#1]。"]},
            ],
        },
        compose_article.article_sources(it),
    )
    md = mdblocks.to_md(blks)
    assert "[IMG#1]" not in md and "[VID#1]" not in md
    assert "![压测吞吐提升 3 倍曲线" in md
    assert "raw_001.png" not in md
    assert "rep_assets/m2.mp4#poster=rep_assets/m2_poster.jpg" in md
    assert "🎬" not in md and "▶" not in md

    # 2. mobile_html._safe_asset_path 正确解析 /api/reports/.../assets/<name>?token=xxx 并拒绝穿越
    assets_dir = tmp_path / "r-mob_assets"
    assets_dir.mkdir()
    Image.new("RGB", (640, 360), (20, 80, 140)).save(assets_dir / "m2_poster.jpg", format="JPEG")
    resolved = mobile_html._safe_asset_path(assets_dir, "/api/reports/r-mob/assets/m2_poster.jpg?token=secret123")
    assert resolved is not None and resolved.name == "m2_poster.jpg"
    assert mobile_html._safe_asset_path(assets_dir, "/api/reports/r-mob/assets/../escape.jpg") is None

    # 离线手机版 HTML 成功内联视频 poster_url 为 data:image/webp
    rep_dict = {
        "report_id": "r-mob",
        "title": "离线视频缩略图测试",
        "date_label": "2026-12-10",
        "assets_dir": str(assets_dir),
        "v2_data": {
            "articles": [{
                "id": "r-mob-a01", "seq": 1, "title": "视频专题", "hook": "实测视频", "body_md": "正文内容",
                "videos": [{"name": "clip.mp4", "poster_url": "/api/reports/r-mob/assets/m2_poster.jpg?token=t1", "duration_sec": 18.0}],
            }],
        },
    }
    html_out = mobile_html.render_mobile_html(rep_dict)
    assert "data:image/webp;base64," in html_out
    assert "🎬" not in html_out


def test_p1_7_p2_2_p2_4_planner_cid_norm_fallback_trend_ids_and_conf_score(tmp_path: Path) -> None:
    from bureau.pipeline import verify as verify_mod

    app = _make_app(tmp_path)
    try:
        rc = _make_rc(app, run_id="r-p17")
        cands = [
            _cand(topic="Rust 工具", title="Rust 索引加速", summary="实测降延迟 50%", category="05 编程与自动化", tools=["Rust"], steps=["安装", "运行"], evidence=[{"msg": "m1", "quote": "Rust 实测"}]),
            _cand(topic="SQLite 调优", title="SQLite WAL 优化", summary="并发写翻倍", category="05 编程与自动化", tools=["SQLite"], steps=["开启 WAL", "调整 cache"], evidence=[{"msg": "m2", "quote": "SQLite 实测"}]),
        ]
        clusters = [[[0]], [[1]]]

        # 1. 模型返回大小写/简写 "C1", "2" -> 正常归一化映射
        class NormCidLLM(LLMProvider):
            name = "norm_stub"
            model = "m"

            async def complete_json(self, system: str, user: str, schema: dict[str, Any], **kw: Any) -> LLMResult:
                return LLMResult(
                    text="",
                    parsed={
                        "macro_trends": [{"text": "本地引擎提速", "basis": "2 组实测", "feature_indices": [1]}],
                        "features": [{
                            "title": "本地引擎组合提速：实测拆解",
                            "one_liner": "Rust 与 SQLite 联合调优",
                            "category": "05 编程与自动化",
                            "cluster_ids": ["C1", "2"],
                            "outline": ["核心架构", "压测结论"],
                        }],
                        "memo_cids": [],
                        "drop_cids": [],
                    },
                    usage={"input_tokens": 50, "output_tokens": 50},
                    cost=0.0,
                )

        res_norm = asyncio.run(planner.plan_track(
            rc, cands=cands, topic_clusters=clusters, provider=NormCidLLM({}, {}),
            confidential_scope=0, max_features_override=15,
        ))
        assert len(res_norm.features) == 1
        assert len(res_norm.features[0].points) == 2

        # 2. 模型返回全部幻觉 cid -> 自动回退 deterministic_plan，不静默产出 0 专题
        class HallucinatedCidLLM(LLMProvider):
            name = "hal_stub"
            label = "Hallucinated Stub"
            model = "m"

            async def complete_json(self, system: str, user: str, schema: dict[str, Any], **kw: Any) -> LLMResult:
                return LLMResult(
                    text="",
                    parsed={
                        "macro_trends": [{"text": "幻觉趋势", "basis": "幻觉"}],
                        "features": [{
                            "title": "不存在的专题",
                            "one_liner": "全部引用错误 cid",
                            "category": "01 工具与资源",
                            "cluster_ids": ["c99", "x88"],
                            "outline": ["一", "二"],
                        }],
                        "memo_cids": [],
                        "drop_cids": [],
                    },
                    usage={"input_tokens": 50, "output_tokens": 50},
                    cost=0.0,
                )

        res_fb = asyncio.run(planner.plan_track(
            rc, cands=cands, topic_clusters=clusters, provider=HallucinatedCidLLM({}, {}),
            confidential_scope=0, max_features_override=15,
        ))
        assert len(res_fb.features) >= 1 and res_fb.source == "deterministic"

        # 3. verify.run 后 macro_trends 与 confidential_macro_trends 的 item_ids 分轨精确回填
        from bureau.pipeline.models import CleanMsg

        rc2 = _make_rc(app, run_id="r-vfy")
        rc2.report = {"id": "rep-vfy"}
        rc2.by_ref = {
            "m1": CleanMsg(id=1, ref="m1", native_id="n1", platform="feishu", group_key="feishu:g1", group_name="公开群",
                           sender="甲", sent_at="2026-12-10T10:00:00", ts=1, kind="text", text="公开实测内容完整原文", confidential=0),
            "m2": CleanMsg(id=2, ref="m2", native_id="n2", platform="feishu", group_key="feishu:g2", group_name="涉密群",
                           sender="乙", sent_at="2026-12-10T10:01:00", ts=2, kind="text", text="涉密实测内容完整原文", confidential=1),
        }
        pub_it = _item(id="", seq=1, rank=1, is_feature=True, score=80.0, confidential=0, title="公开专题",
                       refs={"m1"}, tools=["T1"], steps=["步骤1：安装", "步骤2：启动"],
                       data_points=[{"label": "提速", "value": "50", "unit": "%", "msg": "m1"}],
                       outline=["背景", "实操"],
                       evidence=[{"msg": "m1", "quote": "公开实测内容"}])
        nda_it = _item(id="", seq=1, rank=1, is_feature=True, score=80.0, confidential=1, title="涉密专题",
                       refs={"m2"}, tools=["T2"], steps=["步骤1：校准", "步骤2：上线"],
                       data_points=[{"label": "降本", "value": "30", "unit": "%", "msg": "m2"}],
                       outline=["背景", "实操"],
                       evidence=[{"msg": "m2", "quote": "涉密实测内容"}])
        rc2.items = [pub_it, nda_it]
        rc2.macro_trends = [{"text": "公开风向", "basis": "公开群", "feature_indices": [1], "item_ids": []}]
        rc2.confidential_macro_trends = [{"text": "涉密风向", "basis": "涉密群", "feature_indices": [1], "item_ids": []}]
        asyncio.run(verify_mod.run(rc2))
        assert rc2.macro_trends[0]["item_ids"] == ["rep-vfy-01"]
        assert rc2.confidential_macro_trends[0]["item_ids"] == ["rep-vfy-nda-01"]

        # 4. P2-2：涉密条目绝不匹配公开 topic_memory 而被误标 repeat
        app.store.memory_insert(
            "live", title="通用技术专题", category="01 工具与资源",
            keywords=["模型", "调优", "参数", "部署"], links=[], day="2026-12-09", item_id="old-1", heat=10.0,
        )
        rc3 = _make_rc(app, run_id="r-sc", dry_run=False, demo=False)
        nda_match = _item(
            id="", title="通用技术专题", summary="模型调优参数部署", category="01 工具与资源",
            core=["模型", "调优", "参数", "部署"], confidential=1,
            tools=["InternalTool"], steps=["步骤1"], evidence=[{"ref": "m2", "quote": "涉密"}],
        )
        rc3.items = [nda_match]
        asyncio.run(score.run(rc3))
        assert rc3.items[0].trend == "new" and rc3.items[0].memory_id is None

        # 5. P2-4：跨群同名视频 poster_file 必须携带 ref 前缀互不覆盖
        import inspect

        cm_src = inspect.getsource(compose_media.run_media)
        assert "{e['ref']}_{local_path.stem}_poster.jpg" in cm_src
    finally:
        app.close()
