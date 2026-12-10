"""严格锁模（所选即所用）、解除强制禁付费、图片视觉与联网研究自由覆盖全面回归测试。"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import subprocess
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
from PIL import Image

from bureau.api import create_app
from bureau.llm import agy_cli as agy_mod
from bureau.llm import claude_code as claude_mod
from bureau.llm import codex_cli as codex_mod
from bureau.llm.anthropic_api import AnthropicProvider
from bureau.llm.base import LLMError, LLMResult
from bureau.llm.factory import (
    LEGACY_AUTO_HINT,
    resolve_provider,
    resolve_research_provider,
    resolve_vision_provider,
)
from bureau.media import ocr as ocr_mod
from bureau.pipeline import STAGE_FUNCS, b2
from bureau.pipeline.compose_research import resolve_active_research_provider, run_research
from bureau.pipeline.runner import RunRequest
from bureau.research.models import ResearchContext
from bureau.research.search import fetch_page, resolve_search_mode, web_search
from tests.v2_helpers import fake_research_module, install_module, make_demo_app

BASE = "http://127.0.0.1:8765"


@pytest.fixture
def client(app):
    with TestClient(create_app(app, background=False), base_url=BASE) as c:
        c.token = c.get("/api/session").json()["token"]
        c.headers.update({"X-Bureau-Token": c.token})
        yield c


def _write_png(path: Path) -> Path:
    buf = io.BytesIO()
    Image.new("RGB", (48, 32), "white").save(buf, format="PNG")
    path.write_bytes(buf.getvalue())
    return path


# ---------------------------------------------------------------- 1. 设置 API 契约与密钥隔离/清除

def test_settings_contract_vision_research_overrides_and_key_clearing(app, client):
    # 1) 默认 GET /api/settings：6 项 provider（无 auto）、含 presets、视觉与研究覆盖默认结构完整
    init = client.get("/api/settings").json()
    prov_keys = [p["key"] for p in init["llm_providers"]]
    assert "auto" not in prov_keys
    assert set(prov_keys) == {"openai_compat", "anthropic", "codex_cli", "claude_code", "agy_cli", "offline"}
    assert "magpie" in init["openai_compat_presets"]
    assert init["llm"]["provider"] == "offline"
    assert "auto_batch_policy" not in init["llm"]
    assert "free_model_allowlist" not in init["llm"]
    assert init["media"]["vision_mode"] == "follow_llm"
    assert init["media"]["vision_llm"]["api_key"] == ""
    assert init["research"]["llm_override_enabled"] is False
    assert init["research"]["llm_override"]["api_key"] == ""

    # 2) PUT 新设 llm.provider="auto" 必须被拒绝（400 legacy_auto_removed）
    r_auto = client.put("/api/settings", json={"llm": {"provider": "auto"}})
    assert r_auto.status_code == 400
    assert r_auto.json()["error"]["code"] == "legacy_auto_removed"

    # 3) 老配置文件残留 llm.provider="auto" 时，GET 保留 "auto" 供前端展示黄色横幅，llm_status 标 legacy_auto=True
    app.config.update_settings({"llm": {"provider": "auto"}})
    legacy_view = client.get("/api/settings").json()
    assert legacy_view["llm"]["provider"] == "auto"
    assert legacy_view["llm_status"]["provider"] == "offline"
    assert legacy_view["llm_status"]["requested"] == "auto"
    assert legacy_view["llm_status"]["legacy_auto"] is True
    assert legacy_view["llm_status"]["ready"] is False
    assert legacy_view["llm_status"]["reason"] == LEGACY_AUTO_HINT

    # 4) 保存 media.vision_llm 与 research.llm_override 独立密钥（绝不落 settings.yaml）
    vis_secret = "sk-test-vision-secret-1111"
    res_secret = "sk-test-research-override-2222"
    llm_secret = "sk-test-main-llm-3333"
    r_save = client.put("/api/settings", json={
        "llm": {
            "provider": "openai_compat",
            "openai_compat": {"preset": "deepseek", "model": "deepseek-chat", "api_key": llm_secret},
        },
        "media": {
            "ocr": "llm",
            "vision_mode": "custom",
            "vision_llm": {
                "provider": "anthropic",
                "base_url": "https://api.anthropic.com",
                "model": "claude-sonnet-4-5",
                "api_key": vis_secret,
            },
        },
        "research": {
            "llm_override_enabled": True,
            "llm_override": {
                "provider": "openai_compat",
                "preset": "custom",
                "base_url": "https://relay.example.org/v1",
                "model": "gpt-4o-mini",
                "api_key": res_secret,
            },
        },
    })
    assert r_save.status_code == 200, r_save.text
    saved = r_save.json()
    assert saved["media"]["vision_mode"] == "custom"
    assert saved["media"]["vision_llm"]["api_key"] == "••••1111"
    assert saved["research"]["llm_override_enabled"] is True
    assert saved["research"]["llm_override"]["api_key"] == "••••2222"
    assert saved["llm"]["openai_compat"]["api_key"] == "••••3333"

    settings_raw = app.paths.settings.read_text(encoding="utf-8")
    for s in (vis_secret, res_secret, llm_secret):
        assert s not in settings_raw
    sec_disk = yaml.safe_load(app.paths.secrets.read_text(encoding="utf-8")) or {}
    assert sec_disk["media"]["vision_api_key"] == vis_secret
    assert sec_disk["research"]["override_api_key"] == res_secret
    assert sec_disk["llm"]["openai_compat"]["api_key"] == llm_secret

    # 5) 掩码回传不覆盖，clear_* 标志与 api_key: null 彻底清零
    r_keep = client.put("/api/settings", json={
        "media": {"vision_llm": {"provider": "anthropic", "model": "claude-sonnet-4-5", "api_key": "••••1111"}},
        "research": {"llm_override": {"provider": "openai_compat", "model": "gpt-4o-mini", "api_key": "••••2222"}},
    })
    assert r_keep.status_code == 200
    assert app.config.secret("media.vision_api_key") == vis_secret
    assert app.config.secret("research.override_api_key") == res_secret

    r_clear = client.put("/api/settings", json={
        "llm": {"openai_compat": {"clear_api_key": True}},
        "media": {"clear_vision_api_key": True, "vision_llm": {"provider": "anthropic", "model": "claude-sonnet-4-5", "api_key": None}},
        "research": {"clear_override_api_key": True, "llm_override": {"provider": "openai_compat", "model": "gpt-4o-mini", "api_key": None}},
    })
    assert r_clear.status_code == 200
    cleared = r_clear.json()
    assert cleared["llm"]["openai_compat"]["api_key"] == ""
    assert cleared["media"]["vision_llm"]["api_key"] == ""
    assert cleared["research"]["llm_override"]["api_key"] == ""
    assert app.config.secret("llm.openai_compat.api_key") is None
    assert app.config.secret("media.vision_api_key") is None
    assert app.config.secret("research.override_api_key") is None
    settings_after = app.paths.settings.read_text(encoding="utf-8")
    assert "clear_vision_api_key" not in settings_after
    assert "clear_override_api_key" not in settings_after
    assert "clear_api_key" not in settings_after


def test_fetch_models_route_secret_scope_isolation_and_preset_url_guard(app, client, monkeypatch):
    app.config.update_settings({
        "llm": {"openai_compat": {"preset": "deepseek", "base_url": "https://api.deepseek.com"}},
        "media": {"vision_llm": {"provider": "openai_compat", "preset": "custom", "base_url": "https://vis.example.org/v1"}},
        "research": {"llm_override": {"provider": "openai_compat", "preset": "custom", "base_url": "https://res.example.org/v1"}},
    })
    app.config.update_secrets({
        "llm": {"openai_compat": {"api_key": "sk-test-scope-main"}},
        "media": {"vision_api_key": "sk-test-scope-vision"},
        "research": {"override_api_key": "sk-test-scope-research"},
    })

    seen: list[dict[str, str]] = []

    async def fake_fetch(base_url: str, *, api_key: str = "", preset: str = "", timeout_sec: float = 10.0, **_kw):
        seen.append({"base_url": base_url, "api_key": api_key, "preset": preset})
        return {"ok": True, "base_url": base_url, "endpoint": f"{base_url}/models", "count": 1,
                "models": [{"id": "m1", "label": "m1", "owned_by": ""}], "ids": ["m1"]}

    monkeypatch.setattr("bureau.api.routes_config.fetch_openai_models", fake_fetch)

    assert client.post("/api/config/llm/models", json={"provider": "openai_compat", "secret_scope": "media_vision"}).status_code == 200
    assert client.post("/api/config/llm/models", json={"provider": "openai_compat", "secret_scope": "research_override"}).status_code == 200
    # 切换 preset=custom 且未填 base_url 时，绝不串用旧 deepseek 保存的 base_url
    assert client.post("/api/config/llm/models", json={"provider": "openai_compat", "preset": "custom", "base_url": ""}).status_code == 200

    assert seen[0] == {"base_url": "https://vis.example.org/v1", "api_key": "sk-test-scope-vision", "preset": "custom"}
    assert seen[1] == {"base_url": "https://res.example.org/v1", "api_key": "sk-test-scope-research", "preset": "custom"}
    # 切换 preset=custom 且 base_url 与已存 deepseek 不同源时，也绝不复用旧密钥
    assert seen[2] == {"base_url": "", "api_key": "", "preset": "custom"}


# ---------------------------------------------------------------- 2. /api/llm/test 与主解析器完全一致

def test_llm_test_endpoint_strict_lock_and_consent_parity(app, client, monkeypatch):
    # 1) 旧版 auto：不跨通道偷跑，返回明确升级提示
    app.config.update_settings({"llm": {"provider": "auto"}})
    r_auto = client.post("/api/llm/test", json={}).json()
    assert r_auto["ok"] is False and r_auto["provider"] == "auto" and r_auto["detail"] == LEGACY_AUTO_HINT

    # 2) 云端 API 与本机 CLI 未开云端同意：0 外发直接报错
    monkeypatch.setattr("bureau.llm.codex_cli.find_codex", lambda _cmd="codex": "C:/mock/codex.exe")
    app.config.update_settings({
        "privacy": {"cloud_llm_consent": False},
        "llm": {"provider": "codex_cli"},
    })
    r_cli = client.post("/api/llm/test", json={}).json()
    assert r_cli["ok"] is False and "云端" in r_cli["detail"]

    app.config.update_settings({
        "privacy": {"cloud_llm_consent": False},
        "llm": {"provider": "openai_compat", "openai_compat": {"preset": "deepseek", "model": "deepseek-chat"}},
    })
    app.config.update_secrets({"llm": {"openai_compat": {"api_key": "sk-test-cloud-123"}}})
    r_ds = client.post("/api/llm/test", json={}).json()
    assert r_ds["ok"] is False and "云端" in r_ds["detail"]

    # 3) 留空 model：直接返回未填模型名，绝不盲选模型
    app.config.update_settings({
        "privacy": {"cloud_llm_consent": True},
        "llm": {"provider": "openai_compat", "openai_compat": {"preset": "magpie", "model": ""}},
    })
    r_empty = client.post("/api/llm/test", json={}).json()
    assert r_empty["ok"] is False and "模型名" in r_empty["detail"]

    # 4) 开启云端同意 + 显式付费模型：正常发起测试调用并返回成功
    async def fake_complete(self, *_a, **_kw):
        return LLMResult(text='{"ok": true}', parsed={"ok": True}, provider=self.name, model=self.model)

    monkeypatch.setattr("bureau.llm.openai_compat.OpenAICompatProvider.complete_json", fake_complete)
    app.config.update_settings({
        "privacy": {"cloud_llm_consent": True},
        "llm": {"provider": "openai_compat", "openai_compat": {"preset": "deepseek", "model": "deepseek-chat"}},
    })
    r_ok = client.post("/api/llm/test", json={}).json()
    assert r_ok["ok"] is True and r_ok["provider"] == "openai_compat" and r_ok["model"] == "deepseek-chat"


# ---------------------------------------------------------------- 3. 图片视觉理解：跟随主模型/CLI + 自由覆盖 + 降级回退

def test_vision_ocr_supports_cli_providers_custom_override_and_fallback(tmp_path, monkeypatch, caplog):
    img = _write_png(tmp_path / "shot.png")

    # A) Codex CLI 视觉识别（传 -i <img_path>）
    codex_cmds: list[list[str]] = []
    fake_codex = tmp_path / "codex.exe"
    fake_codex.write_text("stub", encoding="utf-8")

    def fake_codex_subproc(args, **_kw):
        codex_cmds.append(list(args))
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout=json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "Codex 识别结果"}}),
            stderr="",
        )

    monkeypatch.setattr(codex_mod, "find_codex", lambda _c="codex": str(fake_codex))
    monkeypatch.setattr(codex_mod.subprocess, "run", fake_codex_subproc)
    out_codex = asyncio.run(ocr_mod.ocr_image(
        img,
        mode="llm",
        settings={"privacy": {"cloud_llm_consent": True}, "llm": {"provider": "codex_cli"}},
    ))
    assert out_codex == "Codex 识别结果"
    assert "-i" in codex_cmds[0] and str(img.resolve()) in codex_cmds[0]

    # B) Claude Code CLI 视觉识别（通过自定义覆盖 media.vision_mode="custom"）
    claude_cmds: list[list[str]] = []
    fake_claude = tmp_path / "claude.exe"
    fake_claude.write_text("stub", encoding="utf-8")

    def fake_claude_subproc(args, **_kw):
        claude_cmds.append(list(args))
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout=json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "Claude CLI 识图文字"}),
            stderr="",
        )

    monkeypatch.setattr(claude_mod, "find_claude", lambda _c="claude": str(fake_claude))
    monkeypatch.setattr(claude_mod.subprocess, "run", fake_claude_subproc)
    out_claude = asyncio.run(ocr_mod.ocr_image(
        img,
        mode="llm",
        settings={
            "privacy": {"cloud_llm_consent": True},
            "llm": {"provider": "offline"},
            "media": {
                "vision_mode": "custom",
                "vision_llm": {"provider": "claude_code", "cli_command": str(fake_claude)},
            },
        },
    ))
    assert out_claude == "Claude CLI 识图文字"
    assert "--tools" in claude_cmds[0] and "Read" in claude_cmds[0]

    # C) Antigravity CLI (agy) 视觉识别（独立隔离沙盒 + 仅将单张图暂存到当次 cwd）
    agy_cmds: list[list[str]] = []
    agy_staged: list[bool] = []
    fake_agy = tmp_path / "agy.exe"
    fake_agy.write_text("stub", encoding="utf-8")

    def fake_agy_subproc(args, **kw):
        agy_cmds.append(list(args))
        agy_staged.append((Path(kw["cwd"]) / "vision_input.png").is_file())
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout=json.dumps({"status": "SUCCESS", "response": "AGY 沙盒识图结果"}),
            stderr="",
        )

    monkeypatch.setattr(agy_mod, "find_agy", lambda _c="agy": str(fake_agy))
    monkeypatch.setattr(agy_mod.subprocess, "run", fake_agy_subproc)
    out_agy = asyncio.run(ocr_mod.ocr_image(
        img,
        mode="llm",
        settings={
            "privacy": {"cloud_llm_consent": True},
            "llm": {"provider": "agy_cli", "agy_cli": {"command": str(fake_agy), "sandbox_dir": str(tmp_path / "agy_sb")}},
        },
    ))
    assert out_agy == "AGY 沙盒识图结果"
    assert agy_staged == [True]
    assert any("vision_input.png" in a for a in agy_cmds[0])

    # D) 视觉覆盖未配独立密钥时，绝不偷借主模型 Key；接口报错（如不支持图片 400/404）明确降级回退本机免费 Windows OCR
    win_fallbacks: list[str] = []

    async def fake_win_ocr(_p: Path, _s: dict | None) -> str:
        win_fallbacks.append("called")
        return "降级回退的Windows文字"

    monkeypatch.setattr(ocr_mod, "_ocr_windows", fake_win_ocr)
    never_reqs: list[str] = []

    def bad_vision_handler(req: httpx.Request) -> httpx.Response:
        never_reqs.append(str(req.url))
        return httpx.Response(400, json={"error": {"message": "image_url not supported by this model"}})

    # D1: custom 云端视觉模型未配 media.vision_api_key（即使主 llm 有 Key 也不借）-> 0 请求直接降级 Windows OCR
    with caplog.at_level(logging.INFO, logger="bureau.media"):
        fb1 = asyncio.run(ocr_mod.ocr_image(
            img,
            mode="llm",
            settings={
                "privacy": {"cloud_llm_consent": True},
                "llm": {"provider": "openai_compat", "openai_compat": {"preset": "deepseek", "model": "deepseek-chat"}},
                "media": {
                    "vision_mode": "custom",
                    "vision_llm": {"provider": "openai_compat", "preset": "custom", "base_url": "https://vision.example.org/v1", "model": "gpt-4o"},
                },
            },
            secrets={"llm": {"openai_compat": {"api_key": "sk-test-main-must-not-borrow"}}},
            transport=httpx.MockTransport(bad_vision_handler),
        ))
    assert fb1 == "降级回退的Windows文字" and never_reqs == []

    # D2: 已配置独立视觉 Key 但模型接口报不支持图片 -> 捕获并降级 Windows OCR
    fb2 = asyncio.run(ocr_mod.ocr_image(
        img,
        mode="llm",
        settings={
            "privacy": {"cloud_llm_consent": True},
            "media": {
                "vision_mode": "custom",
                "vision_llm": {"provider": "openai_compat", "preset": "custom", "base_url": "https://vision.example.org/v1", "model": "text-only-model"},
            },
        },
        secrets={"media": {"vision_api_key": "sk-test-vis-only"}},
        transport=httpx.MockTransport(bad_vision_handler),
    ))
    assert fb2 == "降级回退的Windows文字" and len(never_reqs) == 1
    assert len(win_fallbacks) == 2


# ---------------------------------------------------------------- 4. 联网研究：去暗扣费 + 自由覆盖任意模型/CLI

def test_research_no_hidden_deepseek_billing_and_custom_llm_override(tmp_path, monkeypatch):
    async def fake_resolver(_host: str, _port: int = 443) -> list[str]:
        return ["93.184.216.34"]

    # 1) 主模型是 DeepSeek（带 Key）+ research.provider="follow_llm"：web_search 与 fetch_page 均 0 次调用 DeepSeek Search/Fetch，0 美元扣费
    seen_urls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_urls.append(str(req.url))
        assert "api.deepseek.com/v1/tools" not in str(req.url), "follow_llm 严禁暗自调用按次付费的 DeepSeek Search/Fetch！"
        if "example.org/article" in str(req.url):
            return httpx.Response(200, text="<html><head><title>公开文章</title></head><body><p>公开正文内容</p></body></html>",
                                  headers={"content-type": "text/html; charset=utf-8"})
        return httpx.Response(
            200,
            text='<html><body><a class="result__a" href="https://example.org/article">公开文章</a>'
                 '<div class="result__snippet">原始摘要</div></body></html>',
            headers={"content-type": "text/html; charset=utf-8"},
        )

    ctx = ResearchContext(
        settings={
            "privacy": {"cloud_llm_consent": True},
            "research": {"enabled": True, "provider": "follow_llm"},
            "llm": {"provider": "openai_compat", "openai_compat": {"preset": "deepseek", "model": "deepseek-chat"}},
        },
        secrets={"llm": {"openai_compat": {"api_key": "sk-test-ds-main-key"}}},
        data_dir=tmp_path / "r1",
        max_searches=5,
        max_fetches=5,
        transport=httpx.MockTransport(handler),
        resolver=fake_resolver,
    )
    assert resolve_search_mode(ctx) == "generic_web"
    hits = asyncio.run(web_search(ctx, "开源工具实战", count=3))
    page = asyncio.run(fetch_page(ctx, "https://example.org/article"))
    assert len(hits) == 1 and page.ok is True
    assert ctx.cost_usd == 0.0
    assert all("deepseek.com/v1/tools" not in u for u in seen_urls)

    # 2) research.llm_override_enabled=True：解析为独立覆盖模型，密钥严格来自 research.override_api_key
    cfg_ov = {
        "privacy": {"cloud_llm_consent": True},
        "llm": {"provider": "offline"},
        "research": {
            "enabled": True,
            "provider": "follow_llm",
            "llm_override_enabled": True,
            "llm_override": {
                "provider": "anthropic",
                "base_url": "https://api.anthropic.com",
                "model": "claude-sonnet-4-5",
            },
        },
        "secrets": {
            "research": {"override_api_key": "sk-ant-test-research-ov"},
            "llm": {"anthropic": {"api_key": "sk-ant-test-main-should-not-use"}},
        },
    }
    r_ov = resolve_research_provider(cfg_ov)
    assert r_ov.ready is True and r_ov.provider.name == "anthropic" and r_ov.provider.model == "claude-sonnet-4-5"
    assert r_ov.provider.secrets["api_key"] == "sk-ant-test-research-ov"

    # 3) compose_research 端到端验证：主模型是 offline，但开启 research.llm_override_enabled=True 后能独立使用覆盖模型完成检索词生成与联网研究
    queries: list[str] = []
    install_module(monkeypatch, "bureau.research", fake_research_module(queries))
    app = make_demo_app(
        tmp_path / "demo_ov",
        privacy={"cloud_llm_consent": True},
        llm={"provider": "offline"},
        research={
            "enabled": True,
            "provider": "follow_llm",
            "per_article_queries": 1,
            "max_searches": 3,
            "max_fetches": 2,
            "llm_override_enabled": True,
            "llm_override": {
                "provider": "openai_compat",
                "preset": "magpie",
                "base_url": "http://127.0.0.1:3425/v1",
                "model": "research-override-model",
            },
        },
    )
    called_models: list[str] = []

    async def fake_ov_complete(self, _sys, user, *_a, **_kw):
        called_models.append(self.model)
        data = json.loads(user.split("：", 1)[-1]) if "：" in user else []
        plans = [{"id": it["id"], "queries": [f"{it['title'][:10]} 实测"]} for it in data] if isinstance(data, list) else []
        return LLMResult(text=json.dumps({"plans": plans}, ensure_ascii=False), parsed={"plans": plans},
                         provider=self.name, model=self.model)

    monkeypatch.setattr("bureau.llm.openai_compat.OpenAICompatProvider.complete_json", fake_ov_complete)
    try:
        rc = app.runner.prepare(RunRequest(demo=True, dry_run=True))

        async def _prep_and_research():
            for st in ("collect", "clean", "stats", "segment", "extract", "merge", "score", "verify"):
                await STAGE_FUNCS[st](rc)
            eff, why = resolve_active_research_provider(rc, None)
            assert why == "" and eff is not None and eff.model == "research-override-model"
            return await run_research(rc, None, {})

        stats = asyncio.run(_prep_and_research())
        assert stats["skipped"] == "" and stats["searches"] > 0
        assert called_models == ["research-override-model"]
    finally:
        app.runner._lock.release()
        app.close()
        b2.reset()


def test_resolve_vision_provider_isolated_secrets():
    """验证 media.vision_mode=custom 严禁借用主 llm 或 research.deepseek_api_key。"""
    cfg = {
        "privacy": {"cloud_llm_consent": True},
        "llm": {"provider": "openai_compat", "openai_compat": {"preset": "deepseek", "model": "deepseek-chat"}},
        "media": {
            "vision_mode": "custom",
            "vision_llm": {"provider": "openai_compat", "preset": "deepseek", "model": "deepseek-vision"},
        },
        "secrets": {
            "llm": {"openai_compat": {"api_key": "sk-test-main-key"}},
            "research": {"deepseek_api_key": "sk-test-ds-search-key"},
        },
    }
    res = resolve_vision_provider(cfg)
    assert res.ready is False and res.provider.name == "offline"
    assert "API Key" in res.reason


# ------------------------------------------------------------------
# 6. 审计 P0-1 / P1-1 / P1-2 / P2-2 / P2-3 回归验证
# ------------------------------------------------------------------


def test_fetch_llm_models_blocks_cross_origin_and_cleared_key_leak(app, client, monkeypatch):
    """P0-1：切换 preset/base_url、跨端口/跨协议或 clear_api_key=True 时，绝不把已存密钥外发给新网关。"""
    app.config.update_settings({
        "llm": {
            "provider": "openai_compat",
            "openai_compat": {"preset": "deepseek", "base_url": "", "model": "deepseek-chat"},
        },
        "media": {
            "vision_mode": "custom",
            "vision_llm": {"provider": "openai_compat", "preset": "openrouter", "base_url": "", "model": "openai/gpt-4o"},
        },
    })
    app.config.update_secrets({
        "llm": {"openai_compat": {"api_key": "sk-test-saved-deepseek-secret"}},
        "media": {"vision_api_key": "sk-test-saved-vision-secret"},
    })

    seen_calls: list[dict] = []

    async def fake_fetch(base_url, *, api_key="", preset="", timeout_sec=10.0, transport=None):
        seen_calls.append({"base_url": base_url, "api_key": api_key, "preset": preset})
        return {"ok": True, "base_url": base_url, "endpoint": f"{base_url}/models", "count": 1,
                "models": [{"id": "m1"}], "ids": ["m1"], "detail": "ok"}

    monkeypatch.setattr("bureau.api.routes_config.fetch_openai_models", fake_fetch)

    # 1) 同源（deepseek）且未清除 -> 正常复用已存密钥
    r1 = client.post("/api/config/llm/models", json={"provider": "openai_compat", "preset": "deepseek", "base_url": "", "api_key": ""})
    assert r1.status_code == 200 and r1.json()["ok"] is True
    assert seen_calls[-1]["api_key"] == "sk-test-saved-deepseek-secret"

    # 2) 切换 preset 到 openrouter（未传 clear_api_key，api_key 为空）-> 跨主机绝不发 DeepSeek 密钥
    r2 = client.post("/api/config/llm/models", json={"provider": "openai_compat", "preset": "openrouter", "base_url": "", "api_key": ""})
    assert r2.status_code == 200
    assert seen_calls[-1]["base_url"] == "https://openrouter.ai/api/v1"
    assert seen_calls[-1]["api_key"] == ""

    # 3) 切换为自定义第三方网关（即使传了掩码）-> 绝不复用旧密钥
    r3 = client.post("/api/config/llm/models", json={
        "provider": "openai_compat", "preset": "custom",
        "base_url": "https://third-party.example.com/v1", "api_key": "••••cret",
    })
    assert r3.status_code == 200
    assert seen_calls[-1]["api_key"] == ""

    # 4) 同源但前端传了 clear_api_key=True -> 强制空密钥，绝不复用
    r4 = client.post("/api/config/llm/models", json={
        "provider": "openai_compat", "preset": "deepseek",
        "base_url": "https://api.deepseek.com/v1", "api_key": "", "clear_api_key": True,
    })
    assert r4.status_code == 200
    assert seen_calls[-1]["api_key"] == ""

    # 5) 跨网关但显式填入新明文密钥 -> 正常使用新明文密钥
    r5 = client.post("/api/config/llm/models", json={
        "provider": "openai_compat", "preset": "openrouter",
        "base_url": "https://openrouter.ai/api/v1", "api_key": "sk-test-brand-new-key",
    })
    assert r5.status_code == 200
    assert seen_calls[-1]["api_key"] == "sk-test-brand-new-key"

    # 6) media_vision scope：同源 openrouter 复用 vision_api_key；切到 magpie 或跨端口绝不泄露
    r6 = client.post("/api/config/llm/models", json={
        "provider": "openai_compat", "secret_scope": "media_vision",
        "preset": "openrouter", "base_url": "", "api_key": "",
    })
    assert r6.status_code == 200
    assert seen_calls[-1]["api_key"] == "sk-test-saved-vision-secret"

    r7 = client.post("/api/config/llm/models", json={
        "provider": "openai_compat", "secret_scope": "media_vision",
        "preset": "magpie", "base_url": "", "api_key": "",
    })
    assert r7.status_code == 200
    assert seen_calls[-1]["api_key"] == ""

    r8 = client.post("/api/config/llm/models", json={
        "provider": "openai_compat", "secret_scope": "media_vision",
        "preset": "custom", "base_url": "https://openrouter.ai:8443/v1", "api_key": "",
    })
    assert r8.status_code == 200
    assert seen_calls[-1]["api_key"] == ""


def test_agy_cli_sandbox_stays_in_data_tmp_for_vision_and_research(tmp_path, monkeypatch):
    """P1-1：图片视觉 OCR 与联网研究回退路径解析 agy_cli 时，沙盒锁定在 <data_dir>/tmp/agy_cli_sandbox 不漂移到 %TEMP%。"""
    from bureau.research import search as search_mod

    fake_exe = tmp_path / "agy.cmd"
    fake_exe.write_text("@echo off\n", encoding="utf-8")
    monkeypatch.setattr(agy_mod, "find_agy", lambda _cmd="agy": str(fake_exe))

    data_dir = tmp_path / "custom_data"
    expected_sandbox = (data_dir / "tmp" / "agy_cli_sandbox").resolve()

    # 1) 联网研究 search._resolve_ctx_llm_provider 透传 Path(ctx.data_dir) / "tmp"
    r_ctx = ResearchContext(
        settings={
            "privacy": {"cloud_llm_consent": True},
            "llm": {"provider": "agy_cli", "agy_cli": {"command": str(fake_exe), "model": "gemini-4-neon"}},
            "research": {"enabled": True, "provider": "follow_llm"},
        },
        secrets={},
        data_dir=data_dir,
        max_searches=5,
        max_fetches=5,
    )
    r_prov = search_mod._resolve_ctx_llm_provider(r_ctx)
    assert r_prov is not None and r_prov.name == "agy_cli"
    assert r_prov.resolve_sandbox_dir() == expected_sandbox

    # 2) 图片视觉 ocr_image(..., tmp_dir=...) 透传 tmp_dir 给 agy_cli
    img = _write_png(tmp_path / "pic.png")
    seen_sandboxes: list[Path] = []

    async def fake_complete_vision(self, image_path, prompt, *, max_tokens=4096):
        seen_sandboxes.append(self.resolve_sandbox_dir())
        return LLMResult(text="沙盒识图成功", provider=self.name, model=self.model)

    monkeypatch.setattr(agy_mod.AgyCliProvider, "complete_vision", fake_complete_vision)
    txt = asyncio.run(ocr_mod.ocr_image(
        img,
        mode="llm",
        settings={
            "privacy": {"cloud_llm_consent": True},
            "llm": {"provider": "agy_cli", "agy_cli": {"command": str(fake_exe)}},
            "media": {"ocr": "llm", "vision_mode": "follow_llm"},
        },
        secrets={},
        tmp_dir=data_dir / "tmp",
    ))
    assert txt == "沙盒识图成功"
    assert seen_sandboxes == [expected_sandbox]

    # 3) compose_media 端到端调用真实 ocr_image 时，自动透传 rc.app.paths.tmp 给 agy_cli
    from bureau.pipeline import compose_media

    app = make_demo_app(
        tmp_path / "demo_media_tmp",
        privacy={"cloud_llm_consent": True},
        llm={"provider": "agy_cli", "agy_cli": {"command": str(fake_exe)}},
        media={"enabled": True, "ocr": "llm", "vision_mode": "follow_llm"},
    )
    try:
        rc = app.runner.prepare(RunRequest(demo=True, dry_run=True))
        app_expected_sb = (app.paths.tmp / "agy_cli_sandbox").resolve()
        seen_sandboxes.clear()

        async def fake_fetch_media(_cfg, _sec, _platform, _att, dest_dir: Path):
            out_path = _write_png(Path(dest_dir) / "sample.png")
            return SimpleNamespace(ok=True, path=str(out_path), mime="image/png", size=out_path.stat().st_size,
                                   width=48, height=32, filename="sample.png")

        fake_mod = SimpleNamespace(
            fetch_media=fake_fetch_media,
            ocr_image=ocr_mod.ocr_image,
            extract_document=lambda *_a, **_kw: "",
        )
        monkeypatch.setattr(compose_media, "media_api", lambda: (fake_mod, ""))
        entries = [{
            "ref": "img_1", "item_id": "item_1", "kind": "image", "platform": "qq", "name": "sample.png",
            "attachment": {"kind": "image", "title": "sample.png"}, "confidential": 0,
            "ok": False, "note": "",
        }]
        monkeypatch.setattr(compose_media, "collect_refs", lambda _rc: entries)
        asyncio.run(compose_media.run_media(rc))
        assert entries[0].get("ocr_text") == "沙盒识图成功"
        assert seen_sandboxes == [app_expected_sb]
    finally:
        app.runner._lock.release()
        app.close()


def test_agy_cli_complete_vision_stages_image_into_cwd(tmp_path, monkeypatch):
    """P1-2：agy_cli.complete_vision 把单张待识别图片（含中文/空格路径）复制到当次隔离 cwd，不暴露同目录其他图片。"""
    fake_exe = tmp_path / "agy.cmd"
    fake_exe.write_text("@echo off\n", encoding="utf-8")
    monkeypatch.setattr(agy_mod, "find_agy", lambda _cmd="agy": str(fake_exe))

    src_dir = tmp_path / "中文 缓存 目录"
    src_dir.mkdir(parents=True, exist_ok=True)
    target_img = _write_png(src_dir / "目标 截图.PNG")
    expected_bytes = target_img.read_bytes()
    other_img = src_dir / "secret_other.png"
    other_img.write_bytes(b"OTHER-PRIVATE-IMAGE")

    captured: dict = {}

    def fake_run(args, **kwargs):
        cwd = Path(kwargs["cwd"])
        captured["args"] = list(args)
        captured["cwd_files"] = sorted(p.name for p in cwd.iterdir())
        captured["staged_bytes"] = (cwd / "vision_input.png").read_bytes()
        return subprocess.CompletedProcess(
            args=args, returncode=0,
            stdout=json.dumps({"status": "SUCCESS", "response": "图片文字：测试通过"}, ensure_ascii=False),
            stderr="",
        )

    monkeypatch.setattr(agy_mod.subprocess, "run", fake_run)
    p = agy_mod.AgyCliProvider({"command": str(fake_exe)}, {}, tmp_dir=tmp_path / "tmp")
    res = asyncio.run(p.complete_vision(target_img, "请提取图中文字"))

    assert res.text == "图片文字：测试通过"
    assert captured["cwd_files"] == ["vision_input.png"]
    assert captured["staged_bytes"] == expected_bytes
    prompt_arg = next(a for a in captured["args"] if a.startswith("-p="))
    assert "vision_input.png" in prompt_arg
    assert "目标 截图.PNG" not in prompt_arg
    assert "secret_other.png" not in prompt_arg


def test_anthropic_base_url_strips_trailing_v1(tmp_path):
    """P2-2：Anthropic base_url 末尾自带 /v1 或 /v1/ 时自动归一化，绝不拼出 /v1/v1/messages。"""
    img = _write_png(tmp_path / "a.png")
    seen_urls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_urls.append(str(req.url))
        return httpx.Response(200, json={
            "model": "claude-sonnet-4-5",
            "content": [{"type": "text", "text": '{"ok": true}'}],
            "usage": {"input_tokens": 5, "output_tokens": 5},
        })

    p_cloud = AnthropicProvider(
        {"base_url": "https://relay.example.com/anthropic/v1/", "model": "claude-sonnet-4-5"},
        {"api_key": "sk-ant-test-relay"},
        transport=httpx.MockTransport(handler),
    )
    assert p_cloud.base_url == "https://relay.example.com/anthropic"
    assert p_cloud.is_cloud is True
    asyncio.run(p_cloud.complete_json("sys", "user"))
    asyncio.run(p_cloud.complete_vision(img, "识图"))
    assert seen_urls == [
        "https://relay.example.com/anthropic/v1/messages",
        "https://relay.example.com/anthropic/v1/messages",
    ]

    p_local = AnthropicProvider(
        {"base_url": "http://127.0.0.1:3425/v1", "model": "claude-local"},
        {},
        transport=httpx.MockTransport(handler),
    )
    assert p_local.base_url == "http://127.0.0.1:3425"
    assert p_local.is_cloud is False


def test_fetch_page_blocks_when_cloud_consent_false(tmp_path):
    """P2-3：单独调用 fetch_page 且未开启 privacy.cloud_llm_consent 时，不发起任何网络请求并明确报错。"""
    called: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        called.append(str(req.url))
        return httpx.Response(200, text="should not fetch")

    async def fake_resolver(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34"]

    ctx = ResearchContext(
        settings={"privacy": {"cloud_llm_consent": False}, "research": {"enabled": True, "provider": "follow_llm"}},
        secrets={},
        data_dir=tmp_path,
        max_searches=5,
        max_fetches=5,
        transport=httpx.MockTransport(handler),
        resolver=fake_resolver,
    )
    page = asyncio.run(fetch_page(ctx, "https://example.com/article"))
    assert page.ok is False
    assert "未同意" in (page.error or "")
    assert called == []
