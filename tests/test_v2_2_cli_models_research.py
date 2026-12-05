"""v2.2 专项单测：Cherry Studio 等路径通用 CLI 自动探测、AGY/Codex 调用契约、OpenAI /models 实时拉取与研究模式跟随主模型。"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from bureau.api import create_app
from bureau.llm import cli_detect
from bureau.llm.agy_cli import AgyCliProvider, find_agy
from bureau.llm.base import LLMError
from bureau.llm.codex_cli import CodexCliProvider, find_codex
from bureau.llm.openai_compat import fetch_openai_models, parse_models_payload
from bureau.research.models import ResearchContext
from bureau.research.search import resolve_search_mode

BASE = "http://127.0.0.1:8765"


@pytest.fixture
def client(app):
    with TestClient(create_app(app, background=False), base_url=BASE) as c:
        c.headers["X-Bureau-Token"] = app.config.token
        yield c


# ---------------------------------------------------------------- 1. 通用 CLI 自动探测

def test_cli_detect_cherry_studio_highest_version_and_ignores_old(tmp_path, monkeypatch):
    """通用动态路径扫描：模拟 Cherry Studio mise installs 多版本，优先最高版本真实 exe（高于 shims）且跳过 .old 文件。"""
    fake_home = tmp_path / "home"
    fake_appdata = tmp_path / "AppData" / "Roaming"
    fake_local = tmp_path / "AppData" / "Local"
    fake_home.mkdir(parents=True)
    fake_appdata.mkdir(parents=True)
    fake_local.mkdir(parents=True)

    # 伪造 Cherry Studio mise installs 下的 codex 两个版本 + shims
    codex_name = "codex.exe" if os.name == "nt" else "codex"
    agy_name = "agy.exe" if os.name == "nt" else "agy"
    anti_name = "antigravity.exe" if os.name == "nt" else "antigravity"

    codex_old = fake_appdata / "CherryStudio" / "Toolchain" / "mise" / "installs" / "codex" / "0.150.0" / "bin" / codex_name
    codex_new = fake_appdata / "CherryStudio" / "Toolchain" / "mise" / "installs" / "codex" / "0.173.0" / "bin" / codex_name
    codex_shim = fake_appdata / "CherryStudio" / "Toolchain" / "mise" / "shims" / codex_name
    for p in (codex_old, codex_new, codex_shim):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("stub", encoding="utf-8")

    # 伪造 agy 两个版本 + 干扰 .old 文件 + shims
    agy_old = fake_appdata / "CherryStudio" / "Toolchain" / "mise" / "installs" / "aqua-google-antigravity-antigravity-cli" / "1.4.2" / agy_name
    agy_new_dir = fake_appdata / "CherryStudio" / "Toolchain" / "mise" / "installs" / "aqua-google-antigravity-antigravity-cli" / "1.5.8"
    agy_new = agy_new_dir / agy_name
    agy_backup = agy_new_dir / f"{agy_name}.1795177042.old"
    agy_alt = agy_new_dir / anti_name
    agy_shim = fake_appdata / "CherryStudio" / "Toolchain" / "mise" / "shims" / agy_name
    for p in (agy_old, agy_new, agy_backup, agy_alt, agy_shim):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("stub", encoding="utf-8")

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setenv("APPDATA", str(fake_appdata))
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local))
    monkeypatch.setattr(cli_detect.shutil, "which", lambda _cmd: None)

    # codex：留默认名自动回落最高版本真实 exe（而非 shims 或低版本）
    assert Path(find_codex("codex") or "").resolve() == codex_new.resolve()
    c_cands = cli_detect.detect_cli_candidates("codex")
    assert c_cands[0]["path"] == str(codex_new)
    assert c_cands[0]["version"] == "0.173.0"
    assert "Cherry Studio" in c_cands[0]["source"]

    # agy：留默认名自动回落最高版本 agy.exe，且绝不包含 .old 备份
    assert Path(find_agy("agy") or "").resolve() == agy_new.resolve()
    a_cands = cli_detect.detect_cli_candidates("agy")
    assert a_cands[0]["path"] == str(agy_new)
    assert a_cands[0]["version"] == "1.5.8"
    assert all(not c["path"].lower().endswith(".old") for c in a_cands)

    # 显式传入不存在的绝对路径时不静默回落
    missing = str(tmp_path / "does_not_exist" / codex_name)
    assert find_codex(missing) is None


def test_detect_cli_api_endpoint(client):
    r = client.get("/api/config/llm/detect-cli")
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert set(data["clis"]) == {"codex_cli", "agy_cli", "claude_code"}

    r_one = client.get("/api/config/llm/detect-cli", params={"provider": "agy_cli"})
    assert r_one.status_code == 200 and r_one.json()["provider"] == "agy_cli"

    r_bad = client.get("/api/config/llm/detect-cli", params={"provider": "unknown_cli"})
    assert r_bad.status_code == 400


# ---------------------------------------------------------------- 2. AGY & Codex 调用参数与输出解析

def test_agy_build_args_places_prompt_after_output_format(tmp_path):
    """回归：agy 1.5.x 的 -p 会消费紧跟参数，必须把 --output-format json 放在前面并以 -p=<prompt> 传参。"""
    p = AgyCliProvider({"model": "gemini-4-neon-medium"}, {}, tmp_dir=tmp_path)
    args = p.build_args("agy.exe", prompt='请原样输出 {"ok": true}')
    fmt_idx = args.index("--output-format")
    assert args[fmt_idx + 1] == "json"
    assert "--disable-slash-commands" in args
    assert args[args.index("--model") + 1] == "gemini-4-neon-medium"
    p_args = [a for a in args if a.startswith("-p=")]
    assert len(p_args) == 1
    assert args.index(p_args[0]) > fmt_idx + 1


def test_codex_parse_output_tolerates_nonfatal_item_warning_and_reads_agent_message():
    p = CodexCliProvider({}, {})
    jsonl = "\n".join([
        json.dumps({"type": "thread.started", "thread_id": "t1"}),
        json.dumps({"type": "item.completed", "item": {"id": "item_0", "type": "error", "message": "Under-development features enabled"}}),
        json.dumps({"type": "item.completed", "item": {"id": "item_1", "type": "agent_message", "text": '{"ok": true}'}}),
        json.dumps({"type": "turn.completed", "usage": {"input_tokens": 500, "output_tokens": 20}}),
    ])
    res = p.parse_output(jsonl, "", 0, 1.2)
    assert res.parsed == {"ok": True}
    assert res.usage == {"input_tokens": 500, "output_tokens": 20}


# ---------------------------------------------------------------- 3. OpenAI 兼容接口实时拉取模型列表

def test_fetch_openai_models_formats_fallback_and_errors(monkeypatch):
    # 1. 标准 OpenAI {data: [...]} 且回环绕过代理
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    seen_urls: list[str] = []

    def handler_ok(req: httpx.Request) -> httpx.Response:
        seen_urls.append(str(req.url))
        return httpx.Response(200, json={
            "data": [
                {"id": "auto/claude-sonnet-5", "display_name": "Claude Sonnet 5", "owned_by": "tokenshop"},
                {"id": "gpt-5.4", "owned_by": "openai"},
                {"id": "gpt-5.4", "owned_by": "openai"},  # 去重
            ]
        })

    res = asyncio.run(fetch_openai_models("http://127.0.0.1:3425/v1", transport=httpx.MockTransport(handler_ok)))
    assert res["ok"] is True and res["count"] == 2
    assert res["ids"] == ["auto/claude-sonnet-5", "gpt-5.4"]
    assert res["models"][0]["label"] == "Claude Sonnet 5"
    assert seen_urls == ["http://127.0.0.1:3425/v1/models"]

    # 2. 不带 /v1 的地址首次 404 时自动尝试 /v1/models，且兼容 {models: [...]}
    seen_urls.clear()

    def handler_fallback(req: httpx.Request) -> httpx.Response:
        seen_urls.append(str(req.url))
        if req.url.path == "/models":
            return httpx.Response(404, text="not found")
        return httpx.Response(200, json={"models": [{"name": "deepseek-chat"}, "qwen-plus"]})

    res2 = asyncio.run(fetch_openai_models("https://relay.example.com", api_key="sk-test-123456",
                                           transport=httpx.MockTransport(handler_fallback)))
    assert seen_urls == ["https://relay.example.com/models", "https://relay.example.com/v1/models"]
    assert res2["ids"] == ["deepseek-chat", "qwen-plus"]

    # 3. 401 报错不泄露明文密钥
    secret_key = "sk-test-secret-000000123456"
    with pytest.raises(LLMError) as exc_401:
        asyncio.run(fetch_openai_models(
            "https://api.example.com/v1",
            api_key=secret_key,
            transport=httpx.MockTransport(lambda _r: httpx.Response(401, json={"error": {"message": f"bad key {secret_key}"}})),
        ))
    assert "API Key 无效" in str(exc_401.value)
    assert secret_key not in str(exc_401.value)

    # 4. 404 中转站关闭 /models 时给出友好中文提示
    with pytest.raises(LLMError, match="未开放模型列表端点"):
        asyncio.run(fetch_openai_models(
            "https://api.example.com/v1",
            transport=httpx.MockTransport(lambda _r: httpx.Response(404, text="disabled")),
        ))

    # 5. parse_models_payload 兼容顶层数组
    parsed = parse_models_payload(["m1", {"model": "m2", "provider": "p"}])
    assert [x["id"] for x in parsed] == ["m1", "m2"]


def test_config_llm_models_route_reuses_saved_secret(app, client, monkeypatch):
    """POST /api/config/llm/models 留空或传掩码 api_key 时自动复用已保存密钥。"""
    app.config.update_settings({"llm": {"openai_compat": {"preset": "heyang", "base_url": "https://api.heyangai.com/v1"}}})
    app.config.update_secrets({"llm": {"openai_compat": {"api_key": "sk-test-saved-key-9999"}}})

    captured: dict[str, str] = {}

    async def fake_fetch(base_url: str, *, api_key: str = "", preset: str = "", timeout_sec: float = 10.0, **_kw):
        captured["base_url"] = base_url
        captured["api_key"] = api_key
        captured["preset"] = preset
        return {
            "ok": True,
            "base_url": base_url,
            "endpoint": f"{base_url}/models",
            "count": 2,
            "models": [{"id": "deepseek-chat", "label": "deepseek-chat", "owned_by": "heyang"},
                       {"id": "gpt-5.4", "label": "gpt-5.4", "owned_by": "heyang"}],
            "ids": ["deepseek-chat", "gpt-5.4"],
        }

    monkeypatch.setattr("bureau.api.routes_config.fetch_openai_models", fake_fetch)
    r = client.post("/api/config/llm/models", json={"provider": "openai_compat", "preset": "heyang", "base_url": "", "api_key": ""})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["count"] == 2
    assert captured["base_url"] == "https://api.heyangai.com/v1"
    assert captured["api_key"] == "sk-test-saved-key-9999"


# ---------------------------------------------------------------- 4. 专题研究跟随主模型（不误判 Magpie 也不死绑 DeepSeek）

def test_research_follow_llm_respects_active_cli_or_cloud_provider(tmp_path):
    """当主模型切到 codex_cli / agy_cli / claude_code / anthropic 时，即使 openai_compat.preset 默认仍是 magpie，follow_llm 也应走 generic_web。"""
    for prov in ("codex_cli", "agy_cli", "claude_code", "anthropic"):
        ctx = ResearchContext(
            settings={
                "privacy": {"cloud_llm_consent": True},
                "research": {"enabled": True, "provider": "follow_llm"},
                "llm": {"provider": prov, "openai_compat": {"preset": "magpie"}},
            },
            secrets={},
            data_dir=tmp_path / prov,
            max_searches=5,
            max_fetches=5,
        )
        assert resolve_search_mode(ctx) == "generic_web", f"provider={prov} 不应误判为 magpie"

    # 主模型为 openai_compat + magpie 时才走 magpie
    ctx_m = ResearchContext(
        settings={
            "privacy": {"cloud_llm_consent": True},
            "research": {"enabled": True, "provider": "follow_llm"},
            "llm": {"provider": "openai_compat", "openai_compat": {"preset": "magpie"}},
        },
        secrets={},
        data_dir=tmp_path / "magpie",
        max_searches=5,
        max_fetches=5,
    )
    assert resolve_search_mode(ctx_m) == "magpie"
