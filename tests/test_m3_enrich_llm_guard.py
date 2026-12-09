"""M3 专项单测：零付费双态硬闸、htmltext 微信二跳提取、GitHub 3 色版权灯、公众号/X/精品站 2-hop 挖链与涉密物理禁网。"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
import yaml

from bureau.contracts import GroupInfo, Platform, RawMessage
from bureau.core.db import Database
from bureau.core.store import Store
from bureau.integrations.htmltext import extract_all_anchors, html_to_markdown
from bureau.llm.factory import (
    DEFAULT_FREE_MODEL_ALLOWLIST,
    PaidModelBlockedError,
    is_free_allowlisted,
    resolve_llm_for_mode,
)
from bureau.research.link_enricher import (
    build_license_notice_txt,
    classify_github_license,
    classify_site_category,
    enrich_batch,
    enrich_single_link,
)

TZ = ZoneInfo("Asia/Shanghai")


def _make_store(paths) -> tuple[Database, Store]:
    db = Database(paths.db)
    store = Store(db, tz="Asia/Shanghai")
    store.upsert_group(
        GroupInfo(platform=Platform.WECHAT, native_id="g_pub", name="公开技术交流群"),
        whitelisted=True,
        confidential=False,
    )
    store.upsert_group(
        GroupInfo(platform=Platform.WECHAT, native_id="g_nda", name="内部保密项目群"),
        whitelisted=True,
        confidential=True,
    )
    store.set_group_export_safe("wechat:g_pub", True)
    return db, store


def _seed_link(
    store: Store,
    url: str,
    *,
    kind: str,
    group_key: str = "wechat:g_pub",
    confidential: int = 0,
    title: str = "",
    hop_depth: int = 0,
    parent_link_id: int | None = None,
    seen_at: str | None = None,
) -> int:
    lid, _ = store.upsert_extracted_link(
        url,
        raw_url=url,
        kind=kind,
        title=title or url,
        hop_depth=hop_depth,
        parent_link_id=parent_link_id,
        seen_at=seen_at or store.now_iso(),
    )
    store.upsert_link_mention(
        lid,
        group_key=group_key,
        group_name="公开技术交流群" if group_key == "wechat:g_pub" else "内部保密项目群",
        platform="wechat",
        sent_at=seen_at or store.now_iso(),
        source_field="text",
        context_snippet=f"分享 {url}",
        confidential=confidential,
    )
    return lid


class _MockHttpClient:
    """记录全部外发请求的轻量异步 Mock HTTP 客户端。"""

    def __init__(self, handler):
        self.handler = handler
        self.requests: list[tuple[str, dict[str, str]]] = []

    async def get(self, url: str, *, headers: dict[str, str] | None = None, timeout: float = 15.0):
        hdrs = dict(headers or {})
        self.requests.append((url, hdrs))
        res = self.handler(url, hdrs)
        if asyncio.iscoroutine(res):
            res = await res
        return res


def _resp(status: int = 200, *, text: str = "", json_data=None, url: str = "https://example.com", headers: dict | None = None):
    hdrs = dict(headers or {})
    if json_data is not None:
        raw = json.dumps(json_data, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("content-type", "application/json")
        return SimpleNamespace(status=status, status_code=status, url=url, headers=hdrs, content=raw, text=raw.decode("utf-8"))
    raw = text.encode("utf-8")
    hdrs.setdefault("content-type", "text/html; charset=utf-8")
    return SimpleNamespace(status=status, status_code=status, url=url, headers=hdrs, content=raw, text=text)


# ---------------------------------------------------------------- 1. 双态零付费硬闸

def test_zero_paid_guard_blocks_price_zero_escape_in_auto_batch():
    """price_in_per_m == 0 的云端 OpenAI/Anthropic/DeepSeek 与非白名单模型在 auto_batch + free_only 下必须被 403 硬拦截。"""
    # 1) DeepSeek 云端，故意将单价填 0 试图逃逸
    cfg_deepseek = {
        "llm": {
            "provider": "openai_compat",
            "auto_batch_policy": "free_only",
            "free_model_allowlist": list(DEFAULT_FREE_MODEL_ALLOWLIST),
            "openai_compat": {
                "preset": "deepseek",
                "model": "deepseek-chat",
                "price_in_per_m": 0,
                "price_out_per_m": 0,
            },
        },
        "secrets": {"llm": {"openai_compat": {"api_key": "sk-test-fake-00001"}}},
    }
    assert is_free_allowlisted(cfg_deepseek, "openai_compat", "deepseek-chat") is False
    assert is_free_allowlisted(cfg_deepseek, "deepseek", "deepseek-chat") is False
    with pytest.raises(PaidModelBlockedError) as exc_info:
        resolve_llm_for_mode(cfg_deepseek, mode="auto_batch")
    assert exc_info.value.status_code == 403

    # provider=auto 但只配置了 DeepSeek（price=0）同样必须拦截
    cfg_auto_ds = {**cfg_deepseek, "llm": {**cfg_deepseek["llm"], "provider": "auto"}}
    with pytest.raises(PaidModelBlockedError) as exc_info2:
        resolve_llm_for_mode(cfg_auto_ds, mode="auto_batch")
    assert exc_info2.value.status_code == 403

    # 2) Anthropic 云端（price=0）拦截
    cfg_anth = {
        "llm": {
            "provider": "anthropic",
            "auto_batch_policy": "free_only",
            "anthropic": {"model": "claude-3-7-sonnet", "price_in_per_m": 0, "price_out_per_m": 0},
        },
        "secrets": {"llm": {"anthropic": {"api_key": "sk-ant-test-00001"}}},
    }
    assert is_free_allowlisted(cfg_anth, "anthropic", "claude-3-7-sonnet") is False
    with pytest.raises(PaidModelBlockedError) as exc_anth:
        resolve_llm_for_mode(cfg_anth, mode="auto_batch")
    assert exc_anth.value.status_code == 403

    # 3) 云端 OpenAI 自定义地址，即便把模型伪装成 free/gpt-4o 且单价 0 也绝不放行
    cfg_fake_free_cloud = {
        "llm": {
            "provider": "openai_compat",
            "auto_batch_policy": "free_only",
            "openai_compat": {
                "preset": "custom",
                "base_url": "https://api.openai.com/v1",
                "model": "free/gpt-4o",
                "price_in_per_m": 0,
                "price_out_per_m": 0,
            },
        },
        "secrets": {"llm": {"openai_compat": {"api_key": "sk-test-fake-00002"}}},
    }
    assert is_free_allowlisted(cfg_fake_free_cloud, "openai_compat", "free/gpt-4o") is False
    with pytest.raises(PaidModelBlockedError):
        resolve_llm_for_mode(cfg_fake_free_cloud, mode="auto_batch")

    # 4) 本地 Magpie 但选了非白名单付费模型 gpt-5.4（单价 0）必须拦截
    cfg_magpie_paid = {
        "llm": {
            "provider": "openai_compat",
            "auto_batch_policy": "free_only",
            "openai_compat": {
                "preset": "magpie",
                "base_url": "http://127.0.0.1:3425/v1",
                "model": "gpt-5.4",
                "price_in_per_m": 0,
                "price_out_per_m": 0,
            },
        }
    }
    assert is_free_allowlisted(cfg_magpie_paid, "openai_compat", "gpt-5.4") is False
    with pytest.raises(PaidModelBlockedError):
        resolve_llm_for_mode(cfg_magpie_paid, mode="auto_batch")


def test_zero_paid_guard_allows_free_whitelist_and_user_explicit():
    """验证免费白名单放行（offline/ollama/本地magpie免费池/日限额内免费CLI）及 user_explicit 放行与费率提示。"""
    # 1) offline 放行
    r_off = resolve_llm_for_mode({"llm": {"provider": "offline", "auto_batch_policy": "free_only"}}, mode="auto_batch")
    assert r_off.provider_name == "offline" and r_off.is_free is True

    # 2) 本地 Ollama 放行
    cfg_ollama = {
        "llm": {
            "provider": "openai_compat",
            "auto_batch_policy": "free_only",
            "openai_compat": {"preset": "ollama", "model": "qwen2.5:7b"},
        }
    }
    assert is_free_allowlisted(cfg_ollama, "openai_compat", "qwen2.5:7b") is True
    r_oll = resolve_llm_for_mode(cfg_ollama, mode="auto_batch")
    assert r_oll.provider_name == "openai_compat" and r_oll.is_free is True and "¥0" in r_oll.estimated_cost_note

    # 3) 本地 Magpie + gptfree-pool/* 放行
    cfg_magpie_free = {
        "llm": {
            "provider": "auto",
            "auto_batch_policy": "free_only",
            "openai_compat": {
                "preset": "magpie",
                "base_url": "http://127.0.0.1:3425/v1",
                "model": "gptfree-pool/gpt-6-mini",
            },
        }
    }
    assert is_free_allowlisted(cfg_magpie_free, "openai_compat", "gptfree-pool/gpt-6-mini") is True
    r_mp = resolve_llm_for_mode(cfg_magpie_free, mode="auto_batch")
    assert r_mp.provider_name == "openai_compat" and r_mp.model == "gptfree-pool/gpt-6-mini" and r_mp.is_free is True

    # 4) 日限额内显式白名单免费 CLI 放行，超额阻断
    cfg_cli_ok = {
        "llm": {
            "provider": "agy_cli",
            "auto_batch_policy": "free_only",
            "free_model_allowlist": ["offline", "agy_cli/*"],
            "free_cli_daily_limit": 10,
            "free_cli_daily_used": 3,
        }
    }
    assert is_free_allowlisted(cfg_cli_ok, "agy_cli", "gemini-flash") is True
    cfg_cli_over = {**cfg_cli_ok, "llm": {**cfg_cli_ok["llm"], "free_cli_daily_used": 10}}
    assert is_free_allowlisted(cfg_cli_over, "agy_cli", "gemini-flash") is False

    # 5) user_explicit 允许手动点选云端模型并返回清晰费率提示
    cfg_ds_paid = {
        "llm": {
            "provider": "openai_compat",
            "auto_batch_policy": "free_only",
            "openai_compat": {
                "preset": "deepseek",
                "model": "deepseek-chat",
                "price_in_per_m": 2,
                "price_out_per_m": 8,
            },
        },
        "secrets": {"llm": {"openai_compat": {"api_key": "sk-test-fake-00003"}}},
    }
    r_exp = resolve_llm_for_mode(cfg_ds_paid, mode="user_explicit")
    assert r_exp.provider_name == "openai_compat" and r_exp.is_free is False
    assert "输入 ¥2/百万 token" in r_exp.estimated_cost_note and "输出 ¥8/百万 token" in r_exp.estimated_cost_note

    # 单价为 0 时 user_explicit 依然明确提示非免费
    r_exp_zero = resolve_llm_for_mode(
        {"llm": {"anthropic": {"model": "claude-3-7-sonnet", "price_in_per_m": 0}}},
        mode="user_explicit",
        explicit_provider="anthropic",
    )
    assert r_exp_zero.provider_name == "anthropic" and "非免费" in r_exp_zero.estimated_cost_note


# ---------------------------------------------------------------- 2. htmltext 微信二跳提取

def test_htmltext_extracts_msg_source_url_and_all_anchors():
    """验证 _WX_VARS 补提 msg_source_url 及 extract_all_anchors 提取图文/多行/超200字/data-href/阅读原文。"""
    long_text = "这是一段超长的多行锚点描述文字，" * 20 + "\n跨第二行继续说明点击获取全部开源脚本"
    sample_html = f"""
    <html>
      <head><title>微信干货文章</title></head>
      <body>
        <div id="js_content">
          <p>普通短链接：<a href="https://github.com/org/NormalRepo">点击查看</a></p>
          <p>包裹图片的链接：<a href="https://pan.quark.cn/s/ImgWrapAbCd1234"><img src="https://mmbiz.qpic.cn/pic.jpg"/></a></p>
          <p>跨多行超200字锚点：<a href="https://github.com/org/LongAnchorRepo">{long_text}</a></p>
          <section data-href="https://pan.baidu.com/s/1DataHrefAbCd?pwd=Xy99">点击卡片获取</section>
          <a href="javascript:void(0)">忽略脚本链接</a>
        </div>
        <script>
          var msg_title = '深度实战工具合集';
          var nickname = 'AI 效率实验室';
          var msg_source_url = 'https://pan.quark.cn/s/SourceLinkAbCd88?entry=1\\x26amp;from=wx';
        </script>
      </body>
    </html>
    """
    doc = html_to_markdown(sample_html, root_id="js_content")
    assert doc.meta["wx:msg_title"] == "深度实战工具合集"
    assert doc.meta["wx:nickname"] == "AI 效率实验室"
    assert doc.meta["wx:msg_source_url"] == "https://pan.quark.cn/s/SourceLinkAbCd88?entry=1&from=wx"
    # 既有 Markdown 转换未破坏
    assert "[点击查看](https://github.com/org/NormalRepo)" in doc.markdown

    anchors = extract_all_anchors(sample_html)
    assert "https://github.com/org/NormalRepo" in anchors
    assert "https://pan.quark.cn/s/ImgWrapAbCd1234" in anchors
    assert "https://github.com/org/LongAnchorRepo" in anchors
    assert "https://pan.baidu.com/s/1DataHrefAbCd?pwd=Xy99" in anchors
    assert "https://pan.quark.cn/s/SourceLinkAbCd88?entry=1&from=wx" in anchors
    assert all(not u.startswith("javascript:") for u in anchors)


# ---------------------------------------------------------------- 3. GitHub 3 色+灰态版权灯、README 隐雷与来源声明

def test_classify_github_license_three_colors_gray_and_readme_traps():
    """验证绿/黄/红/灰态版权灯、README 付费 API 与 CC-BY-NC 权重隐雷及来源声明.txt 生成。"""
    for spdx in ("MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "BSD-0-Clause", "ISC", "Unlicense", "CC0-1.0", "WTFPL", "Zlib"):
        res = classify_github_license(spdx)
        assert res["license_grade"] == "green"
        assert res["commercial_fit"] == "green"
        assert res["requires_source_bundle"] is False
        assert res["warnings"] == []

    # 绿灯 + README 隐雷（付费 API Key）→ commercial_fit 降为 review
    res_api = classify_github_license("MIT", readme_text="Setup: set OPENAI_API_KEY and a paid subscription tier.")
    assert res_api["license_grade"] == "green"
    assert res_api["commercial_fit"] == "review"
    assert any("API Key" in w for w in res_api["warnings"])

    # 绿灯 + README 隐雷（CC-BY-NC 模型权重）→ commercial_fit 降为 review
    res_nc = classify_github_license("Apache-2.0", readme_text="Code is Apache-2.0, model weights are licensed under CC-BY-NC-4.0 non-commercial only.")
    assert res_nc["license_grade"] == "green"
    assert res_nc["commercial_fit"] == "review"
    assert any("CC-BY-NC" in w for w in res_nc["warnings"])

    # 黄灯 Copyleft → 硬禁商业整合包 + requires_source_bundle=True
    for spdx in ("GPL-2.0", "GPL-3.0", "AGPL-3.0", "LGPL-2.1", "LGPL-3.0", "MPL-2.0", "EPL-2.0"):
        res = classify_github_license(spdx)
        assert res["license_grade"] == "yellow"
        assert res["commercial_fit"] == "blocked"
        assert res["requires_source_bundle"] is True

    # 红灯（非商用 / 源可用 / NOASSERTION / 无协议）
    for spdx in ("CC-BY-NC-4.0", "BUSL-1.1", "Elastic-2.0", "SSPL-1.0", "Commons-Clause", "PolyForm-Noncommercial-1.0.0", "NOASSERTION", None, ""):
        res = classify_github_license(spdx)
        assert res["license_grade"] == "red"
        assert res["commercial_fit"] == "blocked"

    # 限流未能取得协议 → 灰态 pending_verify，绝不误杀红灯
    res_rl = classify_github_license(None, rate_limited=True)
    assert res_rl["license_grade"] == "pending_verify"
    assert res_rl["license_grade"] != "red"

    # 一键生成 来源声明.txt（含防商标侵权免责 + 黄灯附源码提示）
    notice_yellow = build_license_notice_txt({
        "title": "demo/copyleft-app",
        "norm_url": "https://github.com/demo/copyleft-app",
        "license_spdx": "GPL-3.0",
        "license_grade": "yellow",
        "commercial_fit": "blocked",
        "meta": {"owner": "demo", "requires_source_bundle": True},
    })
    assert "https://github.com/demo/copyleft-app" in notice_yellow
    assert "GPL-3.0" in notice_yellow
    assert "开源代整理" in notice_yellow and "非官方出品" in notice_yellow
    assert "完整源代码" in notice_yellow


def test_github_staged_enrichment_releases_readme_and_rate_limit(paths):
    """验证 GitHub 分阶增强：仅绿灯非归档仓查 Releases/README；黄灯不浪费用额；429 标 pending_verify。"""
    db, store = _make_store(paths)
    try:
        id_green = _seed_link(store, "https://github.com/acme/win-tool", kind="github")
        id_yellow = _seed_link(store, "https://github.com/acme/gpl-tool", kind="github")
        id_rl = _seed_link(store, "https://github.com/acme/limited-tool", kind="github")

        def handler(url: str, headers: dict[str, str]):
            if url.endswith("/repos/acme/win-tool"):
                return _resp(200, url=url, json_data={
                    "full_name": "acme/win-tool",
                    "description": "A fast Windows utility",
                    "stargazers_count": 3210,
                    "forks_count": 120,
                    "language": "Rust",
                    "archived": False,
                    "default_branch": "main",
                    "license": {"spdx_id": "MIT"},
                    "html_url": "https://github.com/acme/win-tool",
                })
            if url.endswith("/repos/acme/win-tool/releases/latest"):
                return _resp(200, url=url, json_data={
                    "tag_name": "v1.2.0",
                    "assets": [
                        {"name": "win-tool-v1.2.0-linux-x64.tar.gz", "size": 100, "browser_download_url": "https://github.com/a/b/1"},
                        {"name": "win-tool-v1.2.0-win64-portable.zip", "size": 2048, "browser_download_url": "https://github.com/a/b/2"},
                    ],
                })
            if "raw.githubusercontent.com/acme/win-tool/main/README.md" in url:
                return _resp(200, url=url, text="# Win Tool\nRequires OPENAI_API_KEY for cloud mode.")
            if url.endswith("/repos/acme/gpl-tool"):
                return _resp(200, url=url, json_data={
                    "full_name": "acme/gpl-tool",
                    "description": "GPL tool",
                    "stargazers_count": 500,
                    "archived": False,
                    "license": {"spdx_id": "GPL-3.0"},
                })
            if url.endswith("/repos/acme/limited-tool"):
                return _resp(429, url=url, json_data={"message": "API rate limit exceeded"})
            raise AssertionError(f"意外请求：{url}")

        client = _MockHttpClient(handler)
        cfg = {"llm": {"provider": "offline"}, "secrets": {"research": {"github_token": "ghp_test_token_1234567890"}}}

        r1 = asyncio.run(enrich_single_link(store, cfg, id_green, http_client=client))
        assert r1["ok"] is True
        assert r1["item"]["license_grade"] == "green"
        assert r1["item"]["commercial_fit"] == "review"  # README 含 API Key 隐雷降级
        assert r1["item"]["release_readiness"] == "win_portable"
        assert r1["item"]["meta"]["has_win_release"] is True
        assert any("API Key" in w for w in r1["warnings"])
        # 验证携带了 PAT Authorization 头
        assert any(h.get("Authorization") == "Bearer ghp_test_token_1234567890" for u, h in client.requests if "api.github.com" in u)

        # 黄灯仓只应查 /repos，绝不请求 releases 或 README
        client.requests.clear()
        r2 = asyncio.run(enrich_single_link(store, cfg, id_yellow, http_client=client))
        assert r2["ok"] is True
        assert r2["item"]["license_grade"] == "yellow"
        assert r2["item"]["commercial_fit"] == "blocked"
        assert len(client.requests) == 1 and client.requests[0][0].endswith("/repos/acme/gpl-tool")

        # 429 限流标灰态 pending_verify，绝不误杀红灯
        r3 = asyncio.run(enrich_single_link(store, cfg, id_rl, http_client=client))
        assert r3["ok"] is False and r3["skipped"] is True
        assert r3["item"]["license_grade"] == "pending_verify"
    finally:
        db.close()


# ---------------------------------------------------------------- 4. 公众号 20/日限流 + 24h 熔断 + 2-hop 挖链

def test_wechat_daily_limit_20_and_24h_circuit_breaker(paths):
    """验证公众号自动批跑严格限制 ≤20 篇/日；撞 _WX_BLOCK 立即设 24h 熔断且不再发请求。"""
    db, store = _make_store(paths)
    try:
        for i in range(25):
            _seed_link(store, f"https://mp.weixin.qq.com/s/ArticleDayLimit{i:02d}", kind="wechat_article")

        def ok_handler(url: str, _h):
            return _resp(200, url=url, text='<html><body><div id="js_content"><p>干货分享正文内容测试</p></div></body></html>')

        client = _MockHttpClient(ok_handler)
        cfg = {
            "llm": {"provider": "offline"},
            "link_enrich": {
                "wechat_max_per_day": 20,
                "wechat_jitter_min_sec": 0,
                "wechat_jitter_max_sec": 0,
            },
        }
        res = asyncio.run(enrich_batch(store, cfg, limit=30, http_client=client))
        assert res["processed"] == 25
        assert res["enriched"] == 20
        assert res["skipped"] == 5
        assert len(client.requests) == 20
        assert all(r["reason"] == "wechat_daily_limit" for r in res["results"][20:])
    finally:
        db.close()

    # 另建独立库测试撞 _WX_BLOCK 立即 24h 熔断
    db2 = Database(paths.data / "breaker.db")
    store2 = Store(db2, tz="Asia/Shanghai")
    try:
        store2.upsert_group(GroupInfo(platform=Platform.WECHAT, native_id="g_pub", name="公开群"), whitelisted=True, confidential=False)
        id1 = _seed_link(store2, "https://mp.weixin.qq.com/s/WxBlockOne", kind="wechat_article")
        id2 = _seed_link(store2, "https://mp.weixin.qq.com/s/WxBlockTwo", kind="wechat_article")
        id3 = _seed_link(store2, "https://mp.weixin.qq.com/s/WxBlockThree", kind="wechat_article")

        client2 = _MockHttpClient(
            lambda url, _h: _resp(200, url=url, text="<html><body><p>环境异常，完成验证后即可继续访问</p></body></html>")
        )
        cfg2 = {
            "llm": {"provider": "offline"},
            "link_enrich": {"wechat_jitter_min_sec": 0, "wechat_jitter_max_sec": 0, "wechat_cooldown_hours": 24},
        }
        batch_res = asyncio.run(enrich_batch(store2, cfg2, limit=10, http_client=client2))
        assert len(client2.requests) == 1  # 第 1 篇撞风控立即熔断，第 2/3 篇 0 请求
        assert batch_res["results"][0]["reason"] == "wechat_blocked_circuit_opened"
        assert batch_res["results"][1]["reason"] == "wechat_circuit_open"
        assert batch_res["results"][2]["reason"] == "wechat_circuit_open"

        # 熔断期内再次单条触发也不应发任何请求
        again = asyncio.run(enrich_single_link(store2, cfg2, id3, http_client=client2))
        assert again["skipped"] is True and again["reason"] == "wechat_circuit_open"
        assert len(client2.requests) == 1
    finally:
        db2.close()


def test_wechat_msg_source_url_2hop_and_depth_cap(paths):
    """验证公众号 msg_source_url / 图片锚点 / 中文口令 ¥0 2-hop 挖网盘与 Base62 保大小写，且 hop_depth 硬封顶 <= 1。"""
    db, store = _make_store(paths)
    try:
        parent_id = _seed_link(store, "https://mp.weixin.qq.com/s/DeepDigArticle01", kind="wechat_article")
        wx_html = """
        <html>
          <head><title>2026 效率工具精选</title></head>
          <body>
            <div id="js_content">
              <p>整理了一套开源工具包，点击下方图片领取百度盘，也附带夸克口令：/~QuarkTokAbCd12~:/</p>
              <p><a href="https://pan.baidu.com/s/1AbCdEfGhIjK?pwd=Zx89"><img src="https://mmbiz.qpic.cn/btn.png"/></a></p>
              <p>核心源码仓库：<a href="https://github.com/open-org/ToolkitPro">ToolkitPro</a></p>
              <p>文末阅读原文链接提取码：aB34</p>
            </div>
            <script>
              var msg_title = '2026 效率工具精选';
              var nickname = '开源研习社';
              var msg_source_url = 'https://pan.quark.cn/s/ReadMoreAbCd5678';
            </script>
          </body>
        </html>
        """
        client = _MockHttpClient(lambda url, _h: _resp(200, url=url, text=wx_html))
        cfg = {"llm": {"provider": "offline"}, "link_enrich": {"wechat_jitter_min_sec": 0, "wechat_jitter_max_sec": 0}}

        res = asyncio.run(enrich_single_link(store, cfg, parent_id, http_client=client))
        assert res["ok"] is True
        assert res["children_created"] >= 4
        children = store.get_child_links(parent_id, public_only=True)
        by_url = {c["norm_url"]: c for c in children}

        # 1) msg_source_url 挖出夸克网盘且保留 Base62 大小写 + 提取码
        assert "https://pan.quark.cn/s/ReadMoreAbCd5678" in by_url
        qk = by_url["https://pan.quark.cn/s/ReadMoreAbCd5678"]
        assert qk["hop_depth"] == 1 and qk["parent_link_id"] == parent_id
        assert qk["provider"] == "quark"

        # 2) 包裹 <img> 的百度网盘链接保留大小写并剥离 pwd 落 passcode
        assert "https://pan.baidu.com/s/1AbCdEfGhIjK" in by_url
        bd = by_url["https://pan.baidu.com/s/1AbCdEfGhIjK"]
        assert bd["passcode"] == "Zx89" and bd["hop_depth"] == 1

        # 3) GitHub 与夸克口令均落库 hop_depth=1
        assert "https://github.com/open-org/ToolkitPro" in by_url
        assert any(c.get("share_token") == "/~QuarkTokAbCd12~:/" for c in children)

        # 4) 验证 hop_depth <= 1 硬封顶：再对 hop_depth=1 的站点子链做增强时绝不产生 hop_depth=2
        hop1_site_id = _seed_link(
            store,
            "https://example.org/nested-article",
            kind="web",
            hop_depth=1,
            parent_link_id=parent_id,
        )
        nested_client = _MockHttpClient(
            lambda url, _h: _resp(200, url=url, text='<html><body><a href="https://pan.quark.cn/s/ShouldNotHop2">hop2</a></body></html>')
        )
        res_hop1 = asyncio.run(enrich_single_link(store, cfg, hop1_site_id, http_client=nested_client))
        assert res_hop1["ok"] is True
        assert res_hop1["children_created"] == 0
        assert store.get_child_links(hop1_site_id, public_only=True) == []
    finally:
        db.close()


# ---------------------------------------------------------------- 5. X 三源回退 + 精品站 + Tier 3 批合并免费 LLM

def test_x_fallback_chain_and_site_tier3_batch_llm_and_budget(paths):
    """验证 X 三源回退（fx→vx→syndication）2-hop、精品站 8 类细分、Tier 3 批合并 JSON 与零付费拦截。"""
    db, store = _make_store(paths)
    try:
        x_id = _seed_link(store, "https://x.com/devuser/status/1900000001", kind="x")
        site_ids = [
            _seed_link(store, f"https://pansearch-demo-{i}.example.org/", kind="web")
            for i in range(5)
        ]

        def handler(url: str, _h):
            if "api.fxtwitter.com" in url:
                return _resp(502, url=url, text="bad gateway")
            if "api.vxtwitter.com" in url:
                return _resp(404, url=url, text="not found")
            if "cdn.syndication.twimg.com" in url:
                return _resp(200, url=url, json_data={
                    "id_str": "1900000001",
                    "text": "开源工作流合集 https://t.co/abc123",
                    "user": {"screen_name": "devuser", "name": "Dev User"},
                    "entities": {
                        "urls": [{"url": "https://t.co/abc123", "expanded_url": "https://github.com/devuser/awesome-flow"}]
                    },
                    "quoted_tweet": {
                        "text": "附网盘备份 https://t.co/q999 提取码：k8M2",
                        "entities": {
                            "urls": [{"url": "https://t.co/q999", "expanded_url": "https://pan.quark.cn/s/QuotedAbCd99"}]
                        },
                    },
                    "favorite_count": 88,
                })
            return _resp(
                200,
                url=url,
                text="<html><head><title>极速网盘搜索聚合站</title><meta name='description' content='全网夸克与百度盘搜工具'></head><body><p>免费聚合网盘搜索</p></body></html>",
            )

        client = _MockHttpClient(handler)

        # A) 先测云端 DeepSeek(price=0) 下 auto_batch 零付费硬闸：llm_fn 必须 0 次调用，L1 照常成功！
        llm_calls: list[str] = []

        async def mock_llm(system: str, user: str):
            llm_calls.append(user)
            arr = json.loads(user)
            return {
                "usage": {"input_tokens": 300, "output_tokens": 200},
                "items": [
                    {
                        "link_id": it["link_id"],
                        "summary_cn": f"中文提炼：{it['title'][:20]}",
                        "article_card": {
                            "card_type": "resource_roundup",
                            "key_points": ["要点一：可直接复用", "要点二：开源免费"],
                            "actionable_tips": ["按步骤执行即可"],
                        } if it["kind"] in ("x", "wechat_article") else None,
                        "site_profile": {
                            "site_category": "pan_search",
                            "core_function": "多网盘公开资源聚合搜索",
                            "target_users": "资源整理者",
                            "pricing_hint": "免费",
                            "highlights": ["免登录", "响应快"],
                        } if it["kind"] not in ("x", "wechat_article", "github") else None,
                    }
                    for it in arr
                ],
            }

        cfg_paid_blocked = {
            "llm": {
                "provider": "openai_compat",
                "auto_batch_policy": "free_only",
                "openai_compat": {"preset": "deepseek", "model": "deepseek-chat", "price_in_per_m": 0, "price_out_per_m": 0},
            },
            "secrets": {"llm": {"openai_compat": {"api_key": "sk-test-fake-00009"}}},
        }
        res_blocked = asyncio.run(enrich_batch(store, cfg_paid_blocked, limit=10, http_client=client, llm_fn=mock_llm))
        assert res_blocked["enriched"] == 6
        assert res_blocked["blocked_paid"] == 6
        assert res_blocked["ai_skipped_reason"] == "paid_model_blocked"
        assert len(llm_calls) == 0  # 零付费硬闸下 0 次调用 LLM

        # 验证 X 三源回退与 2-hop 挖链成功
        x_children = store.get_child_links(x_id, public_only=True)
        x_child_urls = {c["norm_url"] for c in x_children}
        assert "https://github.com/devuser/awesome-flow" in x_child_urls
        assert "https://pan.quark.cn/s/QuotedAbCd99" in x_child_urls
        # 验证精品站 8 类细分
        s0 = store.get_link(site_ids[0], public_only=True)
        assert s0 is not None and s0["kind"] == "pan_search" and s0["meta"]["site_category"] == "pan_search"

        # B) 重置为 pending，换用本地免费白名单模型 + 批合并（6 条合并 1 批 JSON 仅 1 次 LLM 调用）
        store.db.execute("UPDATE extracted_links SET enrich_status='pending' WHERE id IN (?,?,?,?,?,?)", [x_id, *site_ids])
        cfg_free = {
            "llm": {
                "provider": "openai_compat",
                "auto_batch_policy": "free_only",
                "openai_compat": {
                    "preset": "magpie",
                    "base_url": "http://127.0.0.1:3425/v1",
                    "model": "gptfree-pool/gpt-6-mini",
                },
            },
            "link_enrich": {"ai_batch_size": 8, "max_ai_items_per_day": 25, "max_tokens_per_day": 60000},
        }
        res_free = asyncio.run(enrich_batch(store, cfg_free, limit=10, http_client=client, llm_fn=mock_llm))
        assert res_free["blocked_paid"] == 0
        assert res_free["ai_enriched"] == 6
        assert len(llm_calls) == 1  # 6 条合并为 1 次批量 JSON 调用
        assert res_free["tokens_used"] == 500

        x_after = store.get_link(x_id, public_only=True)
        assert x_after["meta"]["article_card"]["card_type"] == "resource_roundup"
        s0_after = store.get_link(site_ids[0], public_only=True)
        assert s0_after["meta"]["site_profile"]["core_function"] == "多网盘公开资源聚合搜索"
        assert s0_after["enrich_tier"] == 3
    finally:
        db.close()


# ---------------------------------------------------------------- 6. 涉密物理禁网铁律

def test_confidential_links_never_send_http_or_llm_requests(paths):
    """任何沾染涉密群（纯涉密或公开+涉密交集）的链接，绝对禁止发出任何 HTTP 或 LLM 请求。"""
    db, store = _make_store(paths)
    try:
        # 1) 纯涉密链接
        id_secret = _seed_link(
            store,
            "https://github.com/secret-org/private-blueprint",
            kind="github",
            group_key="wechat:g_nda",
            confidential=1,
        )
        # 2) 双群交集链接（既有公开群 mention 又有涉密群 mention）
        id_mixed = _seed_link(
            store,
            "https://mp.weixin.qq.com/s/MixedConfidential01",
            kind="wechat_article",
            group_key="wechat:g_pub",
            confidential=0,
        )
        store.upsert_link_mention(
            id_mixed,
            group_key="wechat:g_nda",
            group_name="内部保密项目群",
            platform="wechat",
            sent_at=store.now_iso(),
            source_field="text",
            context_snippet="涉密同步",
            confidential=1,
        )

        def fail_http(url: str, _h):
            raise AssertionError(f"涉密链接严禁外发 HTTP 请求：{url}")

        def fail_llm(*_args, **_kwargs):
            raise AssertionError("涉密链接严禁调用任何 LLM！")

        client = _MockHttpClient(fail_http)
        cfg = {"llm": {"provider": "offline"}, "link_enrich": {"wechat_jitter_min_sec": 0, "wechat_jitter_max_sec": 0}}

        for lid in (id_secret, id_mixed):
            res_single = asyncio.run(
                enrich_single_link(store, cfg, lid, user_explicit=True, http_client=client, llm_fn=fail_llm)
            )
            assert res_single["ok"] is False
            assert res_single["skipped"] is True
            assert res_single["reason"] == "confidential_blocked"
            assert res_single["item"] is None

        res_batch = asyncio.run(enrich_batch(store, cfg, limit=20, http_client=client, llm_fn=fail_llm))
        assert res_batch["processed"] == 0
        assert res_batch["enriched"] == 0
        assert client.requests == []
    finally:
        db.close()


# ---------------------------------------------------------------- 7. 示例配置开源中性默认校验

def test_settings_example_m3_defaults_open_source_neutral(paths):
    """验证 settings.example.yaml 中 M3 配置项齐备、pan_workbench 默认关闭，且运行时默认白名单自动包含 codex_cli。"""
    from bureau.core.config import ConfigManager

    example_path = paths.root / "config" / "settings.example.yaml"
    data = yaml.safe_load(example_path.read_text(encoding="utf-8"))
    assert data["llm"]["auto_batch_policy"] == "free_only"
    assert set(DEFAULT_FREE_MODEL_ALLOWLIST) <= set(data["llm"]["free_model_allowlist"])
    assert data["link_enrich"]["wechat_max_per_day"] == 20
    assert data["link_enrich"]["max_ai_items_per_day"] == 25
    assert data["link_enrich"]["max_tokens_per_day"] == 60000
    assert data["link_enrich"]["max_hop_depth"] == 1
    assert data["connectors"]["pan_workbench"]["enabled"] is False
    # 运行时 ConfigManager 平滑升级旧默认 4 项白名单，补齐 codex_cli / codex_cli/*
    cm = ConfigManager(paths)
    assert set(DEFAULT_FREE_MODEL_ALLOWLIST) <= set(cm.get("llm.free_model_allowlist"))
    assert classify_site_category("https://t.me/open_resources", kind="tg_channel")[0] == "tg_channel"


def test_github_local_bucket_archived_and_ai_daily_budget_and_wechat_7d_window(app):
    """补充边界：GitHub 本地限速桶与 archived 跳过、公众号超过 7 天跳过、Tier 3 日预算上限优雅降级、AppContext 兼容。"""
    store = app.store
    store.upsert_group(
        GroupInfo(platform=Platform.WECHAT, native_id="g_pub", name="公开交流群"),
        whitelisted=True,
        confidential=False,
    )
    # 1) 默认 AppContext（无云端 key）在 auto_batch + free_only 下安全解析不报错
    r_app = resolve_llm_for_mode(app, mode="auto_batch", probe_local=False)
    assert r_app.is_free is True

    # 2) GitHub 已归档 MIT 仓：不查 releases / README；无 PAT 本地限速桶耗尽时直接标 pending_verify 且 0 请求
    arch_id = _seed_link(store, "https://github.com/acme/archived-mit", kind="github")
    bucket_id = _seed_link(store, "https://github.com/acme/over-bucket", kind="github")

    def gh_handler(url: str, _h):
        if url.endswith("/repos/acme/archived-mit"):
            return _resp(200, url=url, json_data={
                "full_name": "acme/archived-mit",
                "description": "Archived MIT project",
                "archived": True,
                "license": {"spdx_id": "MIT"},
            })
        raise AssertionError(f"不应发出的请求：{url}")

    client = _MockHttpClient(gh_handler)
    cfg = {"llm": {"provider": "offline"}, "link_enrich": {"github_rpm_no_token": 1}}
    r_arch = asyncio.run(enrich_single_link(store, cfg, arch_id, http_client=client))
    assert r_arch["ok"] is True
    assert r_arch["item"]["license_grade"] == "green"
    assert r_arch["item"]["release_readiness"] == "archived"
    assert len(client.requests) == 1  # archived 仓绝不补查 releases 或 README

    # 第 2 条触发无 PAT 本地限速桶（1/1 已满）：0 次 HTTP 请求，标 pending_verify
    r_bkt = asyncio.run(enrich_single_link(store, cfg, bucket_id, http_client=client))
    assert r_bkt["ok"] is False and r_bkt["skipped"] is True
    assert r_bkt["reason"] == "github_rate_limited"
    assert r_bkt["item"]["license_grade"] == "pending_verify"
    assert len(client.requests) == 1

    # 3) 公众号超 7 天旧文在自动批跑下跳过（wechat_too_old），0 请求
    old_iso = (datetime.now(TZ) - timedelta(days=12)).isoformat()
    old_wx_id = _seed_link(store, "https://mp.weixin.qq.com/s/OldArticle12d", kind="wechat_article", seen_at=old_iso)
    wx_client = _MockHttpClient(lambda u, _h: (_ for _ in ()).throw(AssertionError(f"旧文不应抓取：{u}")))
    r_old = asyncio.run(
        enrich_single_link(
            store,
            {"llm": {"provider": "offline"}, "link_enrich": {"wechat_recent_days": 7, "wechat_jitter_min_sec": 0, "wechat_jitter_max_sec": 0}},
            old_wx_id,
            user_explicit=False,
            http_client=wx_client,
        )
    )
    assert r_old["skipped"] is True and r_old["reason"] == "wechat_too_old" and wx_client.requests == []

    # 4) Tier 3 日预算硬顶（max_ai_items_per_day=1）：第 1 批耗尽后，第 2 批优雅退回 L0+L1，不再调 llm_fn
    s1 = _seed_link(store, "https://tool-a.example.org/", kind="tool_site")
    s2 = _seed_link(store, "https://tool-b.example.org/", kind="tool_site")
    site_client = _MockHttpClient(
        lambda u, _h: _resp(200, url=u, text="<html><head><title>效率工具站</title></head><body><p>在线工具</p></body></html>")
    )
    calls = []

    async def tiny_llm(_sys, user):
        calls.append(user)
        arr = json.loads(user)
        return {
            "usage": {"input_tokens": 100, "output_tokens": 100},
            "items": [{"link_id": it["link_id"], "summary_cn": "工具简介"} for it in arr],
        }

    cfg_budget = {
        "llm": {"provider": "openai_compat", "auto_batch_policy": "free_only", "openai_compat": {"preset": "ollama", "model": "qwen2.5:7b"}},
        "link_enrich": {"max_ai_items_per_day": 1, "max_tokens_per_day": 60000, "ai_batch_size": 5},
    }
    res_b1 = asyncio.run(enrich_single_link(store, cfg_budget, s1, http_client=site_client, llm_fn=tiny_llm))
    assert res_b1["ai_enriched"] is True and len(calls) == 1
    res_b2 = asyncio.run(enrich_single_link(store, cfg_budget, s2, http_client=site_client, llm_fn=tiny_llm))
    assert res_b2["ok"] is True and res_b2["ai_enriched"] is False
    assert res_b2["reason"] == "daily_budget_exhausted"
    assert len(calls) == 1  # 达日上限后优雅退回 L0+L1，0 新增 LLM 调用
