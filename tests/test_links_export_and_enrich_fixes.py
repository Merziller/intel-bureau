"""后端专项测试：4 大导出修复（500+不截断/list_md/CSV BOM/TXT带简介）、全Tab统一授权统计与字段、
设置清除 github_token & 原地连接器测活、codex_cli 免费白名单放行 vs 付费硬拒、零LLM标题补齐与多模式 enrich_batch。
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from bureau.api import create_app
from bureau.connectors import pan_workbench as pw
from bureau.contracts import GroupInfo, Platform
from bureau.llm.factory import (
    DEFAULT_FREE_MODEL_ALLOWLIST,
    PaidModelBlockedError,
    is_free_allowlisted,
    resolve_llm_for_mode,
)
from bureau.research.link_enricher import (
    clean_noisy_title,
    enrich_batch,
    schedule_lightweight_l1_enrich,
)

BASE = "http://127.0.0.1:8765"


@pytest.fixture
def client(app):
    with TestClient(create_app(app, background=False), base_url=BASE) as c:
        c.token = c.get("/api/session").json()["token"]
        c.headers.update({"X-Bureau-Token": c.token})
        yield c


def _seed_group(
    app,
    key: str,
    name: str,
    *,
    platform: str = "wechat",
    whitelisted: bool = True,
    confidential: bool = False,
    export_safe: bool = False,
) -> dict[str, Any]:
    plat = Platform(platform)
    nid = key.split(":", 1)[1] if ":" in key else key
    g, _ = app.store.upsert_group(
        GroupInfo(platform=plat, native_id=nid, name=name),
        whitelisted=whitelisted,
        confidential=confidential,
    )
    if export_safe and not confidential:
        g = app.store.set_group_export_safe(g["key"], True)
    return g


def _seed_link(
    app,
    *,
    norm_url: str,
    kind: str = "netdisk",
    provider: str | None = "quark",
    passcode: str | None = "ab12",
    title: str = "测试公开资料",
    summary_cn: str = "",
    license_spdx: str | None = None,
    license_grade: str = "unknown",
    commercial_fit: str = "unknown",
    parent_link_id: int | None = None,
    hop_depth: int = 0,
    meta: dict[str, Any] | None = None,
    group_key: str,
    group_name: str,
    confidential: int = 0,
    seen_at: str | None = None,
) -> int:
    ts = seen_at or app.store.now_iso()
    lid, _ = app.store.upsert_extracted_link(
        norm_url,
        kind=kind,
        provider=provider,
        passcode=passcode,
        passcode_confidence="explicit" if passcode else "none",
        parent_link_id=parent_link_id,
        hop_depth=hop_depth,
        title=title,
        summary_cn=summary_cn,
        license_spdx=license_spdx,
        license_grade=license_grade,
        commercial_fit=commercial_fit,
        meta=meta or {},
        seen_at=ts,
    )
    app.store.upsert_link_mention(
        lid,
        group_key=group_key,
        group_name=group_name,
        platform=group_key.split(":", 1)[0] if ":" in group_key else "wechat",
        sender_masked="群***友",
        sent_at=ts,
        source_field="text",
        extract_code=passcode,
        context_snippet=f"{title} {norm_url}",
        confidential=confidential,
    )
    return lid


def _mock_resp(status: int = 200, *, text: str = "", json_data: Any = None, url: str = "https://example.org"):
    hdrs: dict[str, str] = {}
    if json_data is not None:
        raw = json.dumps(json_data, ensure_ascii=False).encode("utf-8")
        hdrs["content-type"] = "application/json"
        return SimpleNamespace(status=status, status_code=status, url=url, headers=hdrs, content=raw, text=raw.decode("utf-8"))
    raw = text.encode("utf-8")
    hdrs["content-type"] = "text/html; charset=utf-8"
    return SimpleNamespace(status=status, status_code=status, url=url, headers=hdrs, content=raw, text=text)


# ================================================================
# 1. 导出 4 大修复：500+ 不截断、list_md 全分类、CSV BOM、TXT 带简介来源
# ================================================================

def test_export_over_500_items_not_truncated_and_supports_filter_only_export(client, app):
    g_safe = _seed_group(app, "wechat:100001001@chatroom", "大容量公开资料群", export_safe=True)
    ts = app.store.now_iso()
    # 批量写入 620 条公开已授权网盘链接（超过原 500 截断线）
    with app.db.tx():
        for i in range(620):
            url = f"https://pan.quark.cn/s/BulkPack{i:04d}Aa"
            lid, _ = app.store.upsert_extracted_link(
                url,
                kind="netdisk",
                provider="quark",
                passcode=f"k{i:03d}"[:4],
                title=f"资料合集-{i:04d}",
                summary_cn=f"第 {i} 份公开整理合集简介",
                seen_at=ts,
            )
            app.store.upsert_link_mention(
                lid,
                group_key=g_safe["key"],
                group_name=g_safe["name"],
                platform="wechat",
                sent_at=ts,
                source_field="text",
                extract_code=f"k{i:03d}"[:4],
                context_snippet=f"资料合集-{i:04d}",
                confidential=0,
            )

    # 不传 link_ids，直接按 filters 全量导出，验证 620 条全部保留不被 500 截断
    r_json = client.post("/api/links/export", json={"format": "manifest_json", "filters": {"kind": "netdisk"}})
    assert r_json.status_code == 200
    d_json = r_json.json()
    assert d_json["count"] == 620
    assert len(d_json["manifest"]["items"]) == 620

    # limit 超出 10000 上限报错 400
    r_bad = client.post("/api/links/export", json={"format": "manifest_json", "limit": 20000})
    assert r_bad.status_code == 400 and r_bad.json()["error"]["code"] == "invalid_limit"


def test_export_list_md_all_categories_csv_bom_and_txt_with_summary(client, app):
    g_safe = _seed_group(app, "wechat:100001001@chatroom", "开源工具分享群", export_safe=True)
    _seed_link(
        app,
        norm_url="https://pan.quark.cn/s/ListMdPack01",
        kind="netdisk",
        provider="quark",
        passcode="qK88",
        title="2026 自动化脚本合集",
        summary_cn="整理好的 Python 效率脚本包",
        group_key=g_safe["key"],
        group_name=g_safe["name"],
    )
    _seed_link(
        app,
        norm_url="https://github.com/acme/super-cli",
        kind="github",
        provider=None,
        passcode=None,
        title="acme/super-cli",
        summary_cn="极速命令行效率工具",
        license_spdx="MIT",
        license_grade="green",
        commercial_fit="green",
        meta={"stars": 8420, "language": "Rust"},
        group_key=g_safe["key"],
        group_name=g_safe["name"],
    )
    _seed_link(
        app,
        norm_url="https://mp.weixin.qq.com/s/ListMdArticle01",
        kind="wechat_article",
        provider=None,
        passcode=None,
        title="实战工作流深度复盘",
        summary_cn="手把手拆解自动化提效流程",
        group_key=g_safe["key"],
        group_name=g_safe["name"],
    )
    _seed_link(
        app,
        norm_url="https://docs.example.org/guide",
        kind="doc",
        provider=None,
        passcode=None,
        title="在线实战手册",
        summary_cn="完整中文入门与进阶指南",
        group_key=g_safe["key"],
        group_name=g_safe["name"],
    )

    # 1) format="list_md" 全分类通用 Markdown 清单（不传 link_ids）
    r_md = client.post("/api/links/export", json={"format": "list_md", "filters": {"category": "all"}})
    assert r_md.status_code == 200
    d_md = r_md.json()
    assert d_md["format"] == "list_md"
    assert d_md["count"] == 4
    md = d_md["content"]
    assert "## 网盘资源（1 条）" in md
    assert "## GitHub 开源项目（1 条）" in md
    assert "## 公众号与 X 精选（1 条）" in md
    assert "## 精品网站与文档（1 条）" in md
    assert "提取码**：`qK88`" in md
    assert "MIT（绿灯可商用）" in md
    assert "8,420" in md
    assert "整理好的 Python 效率脚本包" in md
    assert "来源群**：开源工具分享群" in md

    # 2) format="csv"：UTF-8 BOM + 中文友好表头
    r_csv = client.post("/api/links/export", json={"format": "csv", "filters": {"kind": "all"}})
    assert r_csv.status_code == 200
    csv_txt = r_csv.json()["content"]
    assert csv_txt.startswith("\ufeff")
    rows = list(csv.reader(io.StringIO(csv_txt.lstrip("\ufeff"))))
    assert rows[0][0] == "标题" and rows[0][1] == "链接地址" and rows[0][7] == "中文简介"
    assert len(rows) == 5

    # 3) format="txt"：带 [分类] 标题 — 简介 + 链接/提取码 + 来源群
    r_txt = client.post("/api/links/export", json={"format": "txt", "filters": {"kind": "all"}})
    assert r_txt.status_code == 200
    txt = r_txt.json()["content"]
    assert "[夸克网盘] 2026 自动化脚本合集 — 整理好的 Python 效率脚本包" in txt
    assert "https://pan.quark.cn/s/ListMdPack01 提取码：qK88" in txt
    assert "[GitHub 开源 · MIT] acme/super-cli — 极速命令行效率工具" in txt
    assert "来源群：开源工具分享群" in txt


# ================================================================
# 2. 全 Tab 统一未授权群统计、child_netdisk_count、license_grade 双值兼容
# ================================================================

def test_unified_unauthorized_group_stats_child_netdisk_and_license_compat(client, app):
    g_auth = _seed_group(app, "wechat:100001001@chatroom", "已授权公开群", export_safe=True)
    g_unauth_nd = _seed_group(app, "wechat:100002002@chatroom", "未授权网盘群", export_safe=False)
    g_unauth_gh = _seed_group(app, "wechat:100003003@chatroom", "未授权GitHub群", export_safe=False)
    g_unauth_wx = _seed_group(app, "wechat:100004004@chatroom", "未授权文章群", export_safe=False)
    g_conf = _seed_group(app, "wechat:100005005@chatroom", "签约涉密群", confidential=True)

    # 已授权群：1 篇公众号文章，下挂 2 条公开子网盘 + 1 条公开子 GitHub + 1 条涉密子网盘
    art_id = _seed_link(
        app,
        norm_url="https://mp.weixin.qq.com/s/ParentArticleWithDisks",
        kind="wechat_article",
        provider=None,
        passcode=None,
        title="含多网盘的干货文章",
        group_key=g_auth["key"],
        group_name=g_auth["name"],
    )
    _seed_link(
        app,
        norm_url="https://pan.quark.cn/s/ChildDisk01",
        kind="netdisk",
        provider="quark",
        parent_link_id=art_id,
        hop_depth=1,
        group_key=g_auth["key"],
        group_name=g_auth["name"],
    )
    _seed_link(
        app,
        norm_url="https://pan.baidu.com/s/1ChildDisk02",
        kind="netdisk",
        provider="baidu",
        parent_link_id=art_id,
        hop_depth=1,
        group_key=g_auth["key"],
        group_name=g_auth["name"],
    )
    _seed_link(
        app,
        norm_url="https://github.com/org/child-repo",
        kind="github",
        provider=None,
        passcode=None,
        license_grade="pending_verify",
        parent_link_id=art_id,
        hop_depth=1,
        group_key=g_auth["key"],
        group_name=g_auth["name"],
    )
    _seed_link(
        app,
        norm_url="https://pan.quark.cn/s/SecretChildDisk99",
        kind="netdisk",
        provider="quark",
        parent_link_id=art_id,
        hop_depth=1,
        group_key=g_conf["key"],
        group_name=g_conf["name"],
        confidential=1,
    )

    # 3 个不同分类的未授权群链接
    _seed_link(
        app,
        norm_url="https://pan.quark.cn/s/UnauthNd01",
        kind="netdisk",
        provider="quark",
        group_key=g_unauth_nd["key"],
        group_name=g_unauth_nd["name"],
    )
    gh_unknown_id = _seed_link(
        app,
        norm_url="https://github.com/org/unauth-unknown",
        kind="github",
        provider=None,
        passcode=None,
        license_grade="unknown",
        group_key=g_unauth_gh["key"],
        group_name=g_unauth_gh["name"],
    )
    _seed_link(
        app,
        norm_url="https://mp.weixin.qq.com/s/UnauthWx01",
        kind="wechat_article",
        provider=None,
        passcode=None,
        group_key=g_unauth_wx["key"],
        group_name=g_unauth_wx["name"],
    )
    gh_green_id = _seed_link(
        app,
        norm_url="https://github.com/org/auth-green",
        kind="github",
        provider=None,
        passcode=None,
        license_spdx="MIT",
        license_grade="green",
        commercial_fit="green",
        group_key=g_auth["key"],
        group_name=g_auth["name"],
    )
    # 插入一条空 license_grade 的 GitHub，验证 '' 也归入待核验
    gh_empty_id = _seed_link(
        app,
        norm_url="https://github.com/org/auth-empty-grade",
        kind="github",
        provider=None,
        passcode=None,
        license_grade="",
        group_key=g_auth["key"],
        group_name=g_auth["name"],
    )
    app.db.execute("UPDATE extracted_links SET license_grade='' WHERE id=?", (gh_empty_id,))

    # 1) GET /api/links/stats：全分类未授权群统计 = 3（含网盘1 + 仅GitHub1 + 仅文章1），不漏非网盘群！
    st = client.get("/api/links/stats")
    assert st.status_code == 200
    sb = st.json()
    assert sb["authorized_groups_count"] == 1
    assert sb["unauthorized_groups_count"] == 3
    assert sb["unauthorized_netdisk_groups"] == 1
    assert sb["total_public_groups"] == 4
    # 涉密禁止请求
    assert client.get("/api/links/stats", params={"confidential": "1"}).status_code == 403

    # 2) GET /api/links/export-safe-groups（及别名 /api/links/export-groups）：包含全部分类计数 kind_counts 与 summary
    for ep in ("/api/links/export-safe-groups", "/api/links/export-groups"):
        gr = client.get(ep)
        assert gr.status_code == 200
        gb = gr.json()
        assert gb["summary"]["unauthorized_groups_count"] == 3
        by_key = {x["group_key"]: x for x in gb["groups"]}
        assert by_key[g_unauth_gh["key"]]["kind_counts"]["github"] == 1
        assert by_key[g_unauth_gh["key"]]["total_link_count"] == 1
        assert by_key[g_unauth_wx["key"]]["kind_counts"]["articles"] == 1

    # 3) GET /api/links：验证 child_netdisk_count、export_safe、unauthorized_group_names 与 group_stats
    lr = client.get("/api/links", params={"limit": 50})
    assert lr.status_code == 200
    lb = lr.json()
    assert lb["group_stats"]["unauthorized_groups_count"] == 3
    by_id = {x["id"]: x for x in lb["items"]}
    assert by_id[art_id]["child_netdisk_count"] == 2  # 仅统计公开子网盘，排除子 GitHub 和涉密子网盘
    assert by_id[art_id]["export_safe"] is True
    assert by_id[art_id]["unauthorized_group_names"] == []
    assert by_id[gh_unknown_id]["export_safe"] is False
    assert by_id[gh_unknown_id]["unauthorized_group_names"] == ["未授权GitHub群"]
    assert by_id[gh_green_id]["child_netdisk_count"] == 0

    # 4) license_grade 双向兼容：unknown 与 pending_verify 返回完全相同的待核验集合（不含 green）
    r_unk = client.get("/api/links", params={"kind": "github", "license_grade": "unknown"}).json()
    r_pv = client.get("/api/links", params={"kind": "github", "license_grade": "pending_verify"}).json()
    unk_ids = {x["id"] for x in r_unk["items"]}
    pv_ids = {x["id"] for x in r_pv["items"]}
    assert unk_ids == pv_ids
    assert {gh_unknown_id, gh_empty_id} <= unk_ids
    assert gh_green_id not in unk_ids

    # 5) handled=handled / archived 同时命中 exported 和 ignored
    client.post(f"/api/links/{gh_green_id}/state", json={"handled_state": "exported"})
    client.post(f"/api/links/{gh_empty_id}/state", json={"handled_state": "ignored"})
    r_hd = client.get("/api/links", params={"kind": "github", "handled": "handled"}).json()
    r_ar = client.get("/api/links", params={"kind": "github", "handled": "archived"}).json()
    assert {x["id"] for x in r_hd["items"]} == {gh_green_id, gh_empty_id}
    assert {x["id"] for x in r_ar["items"]} == {gh_green_id, gh_empty_id}


# ================================================================
# 3. 彻底清除 github_token（PUT / PATCH）& 原地一键启用测活云盘连接器
# ================================================================

def test_clear_github_token_and_quick_connect_pan_workbench(client, app, monkeypatch):
    # A) 写入假 GitHub Token（带 test/dummy 字样符合开源门禁）
    fake_tok = "ghp_test_dummy_token_0000123456"
    r1 = client.put("/api/settings", json={"research": {"github_token": fake_tok}})
    assert r1.status_code == 200
    assert r1.json()["research"]["github_token"].startswith("••••")
    assert app.config.secret("research.github_token") == fake_tok

    # 方式 1：传 github_token: null 彻底清除
    r2 = client.put("/api/settings", json={"research": {"github_token": None}})
    assert r2.status_code == 200
    assert r2.json()["research"]["github_token"] == ""
    assert app.config.secret("research.github_token") is None
    sec_disk = yaml.safe_load(app.paths.secrets.read_text(encoding="utf-8")) or {}
    assert "github_token" not in (sec_disk.get("research") or {})

    # 方式 2：重新写入后再用 PATCH + clear_github_token: true 彻底清除，且不污染 settings.yaml
    client.put("/api/settings", json={"research": {"github_token": fake_tok}})
    assert app.config.secret("research.github_token") == fake_tok
    r3 = client.patch("/api/settings", json={"research": {"clear_github_token": True}})
    assert r3.status_code == 200
    assert r3.json()["research"]["github_token"] == ""
    assert app.config.secret("research.github_token") is None
    settings_txt = app.paths.settings.read_text(encoding="utf-8")
    assert "clear_github_token" not in settings_txt

    # B) 默认连接器关闭，原地一键启用并测活
    assert client.get("/api/settings").json()["connectors"]["pan_workbench"]["enabled"] is False

    async def fake_request_json(method: str, base_url: str, path: str, *, headers: dict[str, str], json_body=None, **_kw):
        if path == "/api/health":
            return 200, {"ok": True, "version": "1.1.1"}
        if path == "/api/discover/check-links":
            return 200, {"ok": True, "results": [{"url": x["url"], "status": "alive", "alive": True} for x in json_body["links"]]}
        if path == "/api/discover/relay":
            return 202, {"ok": True, "task": {"id": "task_filter_relay_01"}}
        return 404, {"ok": False}

    monkeypatch.setattr(pw, "_request_json", fake_request_json)

    rt = client.post(
        "/api/links/connectors/pan-workbench/test",
        json={"enabled": True, "base_url": "http://127.0.0.1:43120"},
    )
    assert rt.status_code == 200
    tb = rt.json()
    assert tb["ok"] is True and tb["saved"] is True and tb["enabled"] is True and tb["online"] is True
    assert tb["version"] == "1.1.1"
    assert app.config.get("connectors.pan_workbench.enabled") is True

    # C) check-and-relay 支持不传 link_ids 仅传 filters 自动捞取合规网盘
    g_safe = _seed_group(app, "wechat:100001001@chatroom", "网盘直推公开群", export_safe=True)
    _seed_link(
        app,
        norm_url="https://pan.quark.cn/s/FilterRelay01",
        kind="netdisk",
        provider="quark",
        passcode="fr11",
        group_key=g_safe["key"],
        group_name=g_safe["name"],
    )
    rf = client.post(
        "/api/links/connectors/pan-workbench/check-and-relay",
        json={"filters": {"provider": "quark"}, "target_providers": ["quark"]},
    )
    assert rf.status_code == 200
    fb = rf.json()
    assert fb["ok"] is True and fb["matched_count"] == 1 and fb["task_id"] == "task_filter_relay_01"


# ================================================================
# 4. codex_cli 免费放行 vs 付费 API 严密硬拒 + 零 LLM L1 清洗与多模式 enrich_batch
# ================================================================

def test_codex_cli_allowed_in_free_only_while_paid_providers_hard_blocked(monkeypatch):
    assert "codex_cli" in DEFAULT_FREE_MODEL_ALLOWLIST
    assert "codex_cli/*" in DEFAULT_FREE_MODEL_ALLOWLIST

    # 1) 显式选择 codex_cli 在默认白名单下放行
    cfg_codex = {"llm": {"provider": "codex_cli", "auto_batch_policy": "free_only", "codex_cli": {"command": "codex"}}}
    assert is_free_allowlisted(cfg_codex, "codex_cli", "") is True
    r_cx = resolve_llm_for_mode(cfg_codex, mode="auto_batch")
    assert r_cx.provider_name == "codex_cli" and r_cx.is_free is True

    # auto 模式下若本机 codex_cli 可用，自动放行
    monkeypatch.setattr("bureau.llm.codex_cli.find_codex", lambda _cmd="codex": "C:/mock/codex.exe")
    cfg_auto_codex = {"llm": {"provider": "auto", "auto_batch_policy": "free_only", "codex_cli": {"command": "codex"}}}
    r_auto = resolve_llm_for_mode(cfg_auto_codex, mode="auto_batch", probe_local=True)
    assert r_auto.provider_name == "codex_cli" and r_auto.is_free is True

    # 2) 直连付费商（openai / anthropic / deepseek / gemini / 非回环 openai_compatible）全部 403 硬拒！
    for paid_prov in ("openai", "anthropic", "deepseek", "gemini"):
        assert is_free_allowlisted({"llm": {"auto_batch_policy": "free_only"}}, paid_prov, "free/fake-model") is False
        with pytest.raises(PaidModelBlockedError) as ei:
            resolve_llm_for_mode(
                {"llm": {"auto_batch_policy": "free_only"}},
                mode="auto_batch",
                explicit_provider=paid_prov,
                explicit_model="free/fake-model",
            )
        assert ei.value.status_code == 403

    cfg_cloud_compat = {
        "llm": {
            "provider": "openai_compatible",
            "auto_batch_policy": "free_only",
            "openai_compat": {
                "preset": "custom",
                "base_url": "https://api.example-cloud.com/v1",
                "model": "gptfree-pool/fake",
                "price_in_per_m": 0,
            },
        }
    }
    assert is_free_allowlisted(cfg_cloud_compat, "openai_compatible", "gptfree-pool/fake") is False


def test_zero_llm_title_cleanup_enrich_batch_modes_and_lightweight_hook(app):
    g_safe = _seed_group(app, "wechat:100001001@chatroom", "公开学习群", export_safe=True)
    # 1) 验证纯规则聊天噪声标题清理
    assert clean_noisy_title("链接：分享一个好用的工具 https://example.org/a 提取码：1234") == "分享一个好用的工具"
    assert clean_noisy_title("[转发] @张三 开源自动化脚手架...") == "开源自动化脚手架"

    # 2) 种下带噪声标题的 GitHub、普通网页和网盘链接
    gh_id = _seed_link(
        app,
        norm_url="https://github.com/openlab/clean-kit",
        kind="github",
        provider=None,
        passcode=None,
        title="链接：大家看下这个项目 https://github.com/openlab/clean-kit...",
        group_key=g_safe["key"],
        group_name=g_safe["name"],
    )
    web_id = _seed_link(
        app,
        norm_url="https://tools.example.org/app",
        kind="web",
        provider=None,
        passcode=None,
        title="[转发] 推荐一个网站...",
        group_key=g_safe["key"],
        group_name=g_safe["name"],
    )
    nd_id = _seed_link(
        app,
        norm_url="https://pan.quark.cn/s/NoisyNetdisk01",
        kind="netdisk",
        provider="quark",
        passcode="nd99",
        title="链接：Python 实战资料全集 https://pan.quark.cn/s/NoisyNetdisk01 提取码：nd99",
        group_key=g_safe["key"],
        group_name=g_safe["name"],
    )

    http_calls: list[str] = []

    class _Client:
        async def get(self, url: str, **_kw):
            http_calls.append(url)
            if url.endswith("/repos/openlab/clean-kit"):
                return _mock_resp(200, url=url, json_data={
                    "full_name": "openlab/clean-kit",
                    "description": "Zero dependency workflow toolkit",
                    "stargazers_count": 1200,
                    "language": "Python",
                    "archived": False,
                    "default_branch": "main",
                    "license": {"spdx_id": "MIT"},
                    "html_url": "https://github.com/openlab/clean-kit",
                })
            if url.endswith("/releases/latest"):
                return _mock_resp(404, url=url, json_data={"message": "Not Found"})
            if "README.md" in url:
                return _mock_resp(200, url=url, text="# Clean Kit\nSimple MIT tool.")
            if "tools.example.org/app" in url:
                return _mock_resp(
                    200,
                    url=url,
                    text="<html><head><title>效率工具箱 - 官网</title><meta name='description' content='免费在线效率工具集合'></head><body>工具箱正文</body></html>",
                )
            return _mock_resp(404, url=url)

    hc = _Client()
    cfg_offline = {"llm": {"provider": "offline", "auto_batch_policy": "free_only"}}

    # Step A: mode="metadata_only" 零 LLM 补全真实标题、协议与网盘本地清理，不卡死在 pending！
    res_meta = asyncio.run(enrich_batch(app.store, cfg_offline, limit=10, mode="metadata_only", http_client=hc))
    assert res_meta["ok"] is True
    assert res_meta["mode"] == "metadata_only"
    assert res_meta["metadata_enriched"] == 3
    assert res_meta["llm_enriched"] == 0
    assert res_meta["tokens_used"] == 0
    assert "零成本元数据模式" in res_meta["detail"]
    # 网盘绝不发 HTTP 请求
    assert all("pan.quark.cn" not in u for u in http_calls)

    gh_row = app.store.get_link(gh_id)
    web_row = app.store.get_link(web_id)
    nd_row = app.store.get_link(nd_id)
    assert gh_row["title"] == "openlab/clean-kit" and gh_row["license_grade"] == "green"
    assert gh_row["enrich_status"] == "metadata_only"
    assert web_row["title"] == "效率工具箱 - 官网" and "免费在线效率工具集合" in web_row["summary_cn"]
    assert web_row["enrich_status"] == "metadata_only"
    assert nd_row["title"] == "Python 实战资料全集" and nd_row["enrich_status"] == "metadata_only"

    # Step B: mode="llm" 配合免费模型，直接复用已有 L1 元数据（0 新增网页抓取 HTTP 请求）生成中文简介并升级 done
    http_calls.clear()
    llm_seen: list[int] = []

    async def fake_free_llm(_sys: str, user: str):
        arr = json.loads(user)
        llm_seen.extend(int(x["link_id"]) for x in arr)
        return {
            "usage": {"input_tokens": 120, "output_tokens": 80},
            "items": [{"link_id": x["link_id"], "summary_cn": f"免费AI大白话简介：{x['title']}"} for x in arr],
        }

    cfg_free_codex = {"llm": {"provider": "codex_cli", "auto_batch_policy": "free_only"}}
    res_llm = asyncio.run(enrich_batch(app.store, cfg_free_codex, limit=10, mode="llm", http_client=hc, llm_fn=fake_free_llm))
    assert res_llm["ok"] is True
    assert http_calls == []  # 复用 L1 元数据，0 重复外网抓取
    assert res_llm["llm_enriched"] >= 2
    assert set([gh_id, web_id]) <= set(llm_seen)
    assert app.store.get_link(gh_id)["enrich_status"] == "done"
    assert app.store.get_link(gh_id)["summary_cn"].startswith("免费AI大白话简介：")

    # Step C: 验证轻量自动 L1 补齐钩子（force=True 可在异步循环内运行）
    web2_id = _seed_link(
        app,
        norm_url="https://tools.example.org/app",
        kind="web",
        provider=None,
        passcode=None,
        title="链接：测试",
        group_key=g_safe["key"],
        group_name=g_safe["name"],
    )
    app.db.execute("UPDATE extracted_links SET enrich_status='pending', title='[转发] 脏标题...' WHERE id=?", (web2_id,))

    async def _run_hook():
        t = schedule_lightweight_l1_enrich(app, limit=5, reason="test_hook", force=True, http_client=hc)
        assert t is not None
        return await t

    hook_res = asyncio.run(_run_hook())
    assert hook_res is not None and hook_res["metadata_enriched"] >= 1
    assert app.store.get_link(web2_id)["title"] == "效率工具箱 - 官网"


def test_enrich_batch_http_route_mode_validation_and_response(client, app, monkeypatch):
    g_safe = _seed_group(app, "wechat:100001001@chatroom", "路由测试公开群", export_safe=True)
    _seed_link(
        app,
        norm_url="https://pan.quark.cn/s/RouteModeNd01",
        kind="netdisk",
        provider="quark",
        passcode="rm11",
        title="链接：自动化资料包 https://pan.quark.cn/s/RouteModeNd01 提取码：rm11",
        group_key=g_safe["key"],
        group_name=g_safe["name"],
    )

    # 非法 mode 返回 400
    r_bad = client.post("/api/links/enrich-batch", json={"limit": 5, "mode": "paid_all"})
    assert r_bad.status_code == 400 and r_bad.json()["error"]["code"] == "invalid_mode"

    # mode="metadata_only" 端到端走真实路由，完成零联网网盘标题清洗并返回明确中文 detail
    r_ok = client.post("/api/links/enrich-batch", json={"limit": 5, "mode": "metadata_only"})
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["ok"] is True
    assert body["mode"] == "metadata_only"
    assert body["metadata_enriched"] == 1
    assert body["llm_enriched"] == 0
    assert body["tokens_used"] == 0
    assert "零成本元数据模式" in body["detail"]


def test_p1_1_auto_mode_reuses_metadata_only_for_free_ai_and_prioritizes_pending(app):
    """P1-1：后台 L1 将链接刷为 metadata_only 或 done(tier<3,空简介) 后，前端 mode='auto' 在免费模型就绪时须自动复用 L1 生成中文简介。"""
    g_safe = _seed_group(app, "wechat:100001001@chatroom", "P1自动复用测试群", export_safe=True)
    gh_id = _seed_link(
        app,
        norm_url="https://github.com/openlab/p1-auto-kit",
        kind="github",
        provider=None,
        passcode=None,
        title="链接：待补齐仓库...",
        group_key=g_safe["key"],
        group_name=g_safe["name"],
    )
    done_empty_id = _seed_link(
        app,
        norm_url="https://docs.example.org/p1-done-empty",
        kind="doc",
        provider=None,
        passcode=None,
        title="老版本已抓标题但无简介文档",
        summary_cn="",
        group_key=g_safe["key"],
        group_name=g_safe["name"],
    )
    app.db.execute(
        "UPDATE extracted_links SET enrich_status='done', enrich_tier=1, summary_cn='' WHERE id=?",
        (done_empty_id,),
    )

    http_calls: list[str] = []

    class _Client:
        async def get(self, url: str, **_kw):
            http_calls.append(url)
            if url.endswith("/repos/openlab/p1-auto-kit"):
                return _mock_resp(200, url=url, json_data={
                    "full_name": "openlab/p1-auto-kit",
                    "description": "Fast CLI automation tool",
                    "stargazers_count": 900,
                    "language": "Go",
                    "archived": False,
                    "default_branch": "main",
                    "license": {"spdx_id": "MIT"},
                    "html_url": "https://github.com/openlab/p1-auto-kit",
                })
            if url.endswith("/releases/latest"):
                return _mock_resp(404, url=url, json_data={"message": "Not Found"})
            if "README.md" in url:
                return _mock_resp(200, url=url, text="# P1 Auto Kit\nZero config tool.")
            if "fresh.example.org/tool" in url:
                return _mock_resp(200, url=url, text="<html><head><title>新入库工具页</title><meta name='description' content='全新工具'></head><body>正文</body></html>")
            return _mock_resp(404, url=url)

    hc = _Client()

    # 1) 模拟后台轻量 L1 钩子将 gh_id 刷为 metadata_only
    cfg_offline = {"llm": {"provider": "offline", "auto_batch_policy": "free_only"}}
    r_l1 = asyncio.run(enrich_batch(app.store, cfg_offline, limit=10, mode="metadata_only", http_client=hc))
    assert r_l1["metadata_enriched"] == 1
    assert app.store.get_link(gh_id)["enrich_status"] == "metadata_only"

    # 无免费模型时，mode="auto" 不会反复空转已刷过的 metadata_only
    http_calls.clear()
    r_offline_auto = asyncio.run(enrich_batch(app.store, cfg_offline, limit=10, mode="auto", http_client=hc))
    assert r_offline_auto["processed"] == 0
    assert http_calls == []

    # 2) 新增一条 pending 链接，随后模拟前端按钮传 mode="auto" + 免费 codex_cli
    pending_id = _seed_link(
        app,
        norm_url="https://fresh.example.org/tool",
        kind="web",
        provider=None,
        passcode=None,
        title="链接：新来的未抓链接...",
        group_key=g_safe["key"],
        group_name=g_safe["name"],
    )

    llm_order: list[int] = []

    async def fake_codex(_sys: str, user: str):
        arr = json.loads(user)
        llm_order.extend(int(x["link_id"]) for x in arr)
        return {
            "usage": {"input_tokens": 180, "output_tokens": 90},
            "items": [{"link_id": x["link_id"], "summary_cn": f"免费简介：{x['title']}"} for x in arr],
        }

    cfg_codex = {"llm": {"provider": "codex_cli", "auto_batch_policy": "free_only"}}
    r_auto = asyncio.run(enrich_batch(app.store, cfg_codex, limit=10, mode="auto", http_client=hc, llm_fn=fake_codex))
    assert r_auto["ok"] is True
    # pending_id 必须排在首位优先抓 L1；gh_id 与 done_empty_id 复用 L1 元数据（0 重复外联）全部产出免费中文简介！
    assert [r["link_id"] for r in r_auto["results"]][0] == pending_id
    assert http_calls == ["https://fresh.example.org/tool"]
    assert {pending_id, gh_id, done_empty_id} <= set(llm_order)
    assert r_auto["llm_enriched"] == 3
    for lid in (pending_id, gh_id, done_empty_id):
        row = app.store.get_link(lid)
        assert row["enrich_status"] == "done"
        assert row["enrich_tier"] == 3
        assert row["summary_cn"].startswith("免费简介：")


def test_p1_4_local_gateway_404_never_falls_back_to_paid_model_under_free_only():
    """P1-4：auto_batch + free_only 下本机网关遇 404 严禁回退到非白名单付费模型，仅允许回退到同网关白名单免费模型。"""
    import httpx
    from bureau.llm.base import LLMError

    cfg = {
        "llm": {
            "provider": "openai_compat",
            "auto_batch_policy": "free_only",
            "free_model_allowlist": list(DEFAULT_FREE_MODEL_ALLOWLIST),
            "openai_compat": {
                "preset": "magpie",
                "base_url": "http://127.0.0.1:3425/v1",
                "model": "gptfree-pool/missing-free-model",
            },
        }
    }
    resolved = resolve_llm_for_mode(cfg, mode="auto_batch", probe_local=False)
    assert resolved.provider_name == "openai_compat"
    assert resolved.provider.cfg.get("strict_free_allowlist")

    # 场景 A：网关 /models 只有付费模型 -> 404 后绝不二次请求付费模型，直接抛 LLMError 拦截
    sent_models_a: list[str] = []

    def handler_paid_only(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "gpt-5.4"}, {"id": "claude-opus-4"}]})
        if req.url.path.endswith("/chat/completions"):
            body = json.loads(req.content.decode("utf-8"))
            sent_models_a.append(body["model"])
            return httpx.Response(404, json={"error": {"message": f"gateway knows no model {body['model']}"}})
        return httpx.Response(404)

    resolved.provider.transport = httpx.MockTransport(handler_paid_only)
    with pytest.raises(LLMError) as ei:
        asyncio.run(resolved.provider.complete_json("sys", "user"))
    assert "拦截付费模型回退" in str(ei.value)
    assert sent_models_a == ["gptfree-pool/missing-free-model"]  # 绝无第二次请求 gpt-5.4 / claude-opus-4

    # 场景 B：网关 /models 同时有付费模型与另一个白名单免费模型 -> 仅回退到白名单免费模型
    sent_models_b: list[str] = []

    def handler_with_free_fallback(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "gpt-5.4"}, {"id": "gptfree-pool/gpt-6-mini"}]})
        if req.url.path.endswith("/chat/completions"):
            body = json.loads(req.content.decode("utf-8"))
            sent_models_b.append(body["model"])
            if body["model"] == "gptfree-pool/missing-free-model":
                return httpx.Response(404, json={"error": {"message": "knows no model"}})
            return httpx.Response(
                200,
                json={
                    "model": body["model"],
                    "choices": [{"message": {"content": '{"items": []}'}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            )
        return httpx.Response(404)

    resolved.provider.transport = httpx.MockTransport(handler_with_free_fallback)
    res_ok = asyncio.run(resolved.provider.complete_json("sys", "user"))
    assert sent_models_b == ["gptfree-pool/missing-free-model", "gptfree-pool/gpt-6-mini"]
    assert res_ok.model == "gptfree-pool/gpt-6-mini"


