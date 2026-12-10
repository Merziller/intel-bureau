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
    """follow_llm 默认始终走免费内置 generic_web（绝不因主模型是 DeepSeek 或 Magpie 暗自切换）；仅显式选 magpie/deepseek 才走对应引擎。"""
    for prov in ("codex_cli", "agy_cli", "claude_code", "anthropic", "openai_compat"):
        ctx = ResearchContext(
            settings={
                "privacy": {"cloud_llm_consent": True},
                "research": {"enabled": True, "provider": "follow_llm"},
                "llm": {"provider": prov, "openai_compat": {"preset": "deepseek", "model": "deepseek-chat"}},
            },
            secrets={"llm": {"openai_compat": {"api_key": "sk-ds-key"}}},
            data_dir=tmp_path / prov,
            max_searches=5,
            max_fetches=5,
        )
        assert resolve_search_mode(ctx) == "generic_web", f"provider={prov} 在 follow_llm 下必须走免费 generic_web"

    # 显式选择 research.provider == "magpie" 时才走 magpie
    ctx_m = ResearchContext(
        settings={
            "privacy": {"cloud_llm_consent": True},
            "research": {"enabled": True, "provider": "magpie"},
            "llm": {"provider": "openai_compat", "openai_compat": {"preset": "magpie"}},
        },
        secrets={},
        data_dir=tmp_path / "magpie",
        max_searches=5,
        max_fetches=5,
    )
    assert resolve_search_mode(ctx_m) == "magpie"


# ---------------------------------------------------------------- 5. 注册表最新 PATH 探测、原生 codex.exe 解析与 AGY 清理容错

def test_cli_detect_registry_path_and_codex_npm_prefix_resolution(tmp_path, monkeypatch):
    """即使运行中父进程 PATH 过期（未重启电脑），也能从注册表最新 PATH 探测到独立目录里的 agy 与 codex（并直指原生 codex.exe）。"""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("PATH", "")

    agy_dir = tmp_path / "HeyangTools" / "agy"
    agy_dir.mkdir(parents=True)
    agy_bin = agy_dir / ("agy.exe" if os.name == "nt" else "agy")
    agy_bin.write_text("stub", encoding="utf-8")
    if os.name != "nt":
        agy_bin.chmod(0o755)

    codex_root = tmp_path / "HeyangTools" / "codex"
    codex_bin_dir = codex_root / "node_modules" / ".bin"
    codex_bin_dir.mkdir(parents=True)
    codex_shim = codex_bin_dir / ("codex.cmd" if os.name == "nt" else "codex")
    codex_shim.write_text("@echo off\r\n", encoding="utf-8")
    if os.name != "nt":
        codex_shim.chmod(0o755)

    codex_native = (
        codex_root / "node_modules" / "@openai" / "codex-win32-x64"
        / "vendor" / "x86_64-pc-windows-msvc" / "bin" / "codex.exe"
    )
    if os.name == "nt":
        codex_native.parent.mkdir(parents=True)
        codex_native.write_text("native-exe", encoding="utf-8")

    monkeypatch.setattr(cli_detect, "_windows_registry_path_entries", lambda: [str(agy_dir), str(codex_bin_dir)])

    agy_found = find_agy("agy")
    codex_found = find_codex("codex")
    assert agy_found is not None and Path(agy_found).resolve() == agy_bin.resolve()
    if os.name == "nt":
        assert codex_found is not None and Path(codex_found).resolve() == codex_native.resolve()
        cands = cli_detect.detect_cli_candidates("agy")
        assert cands[0]["source"] == "系统 PATH（注册表）"
        env = cli_detect.merged_subprocess_env({"Path": str(tmp_path / "existing")})
        parts = [p.lower() for p in env["Path"].split(os.pathsep)]
        assert parts[0] == str(tmp_path / "existing").lower()
        assert str(agy_dir).lower() in parts
        assert str(codex_bin_dir).lower() in parts
    else:
        assert codex_found is not None and Path(codex_found).resolve() == codex_shim.resolve()


def test_agy_cli_tolerates_windows_tempdir_cleanup_lock(tmp_path, monkeypatch):
    """回归：Windows 下 agy.exe 退出后若文件监视器短暂锁住 cwd，ignore_cleanup_errors 必须容错，绝不吞掉已成功返回的 JSON。"""
    import subprocess
    import tempfile
    from bureau.llm import agy_cli

    fake_exe = tmp_path / ("agy.exe" if os.name == "nt" else "agy")
    fake_exe.write_text("stub", encoding="utf-8")

    sandbox = tmp_path / "agy_sandbox"
    sandbox.mkdir()
    stale = sandbox / "agy-run-old"
    stale.mkdir()
    os.utime(stale, (1000.0, 1000.0))
    fresh = sandbox / "agy-run-fresh"
    fresh.mkdir()

    orig_td = tempfile.TemporaryDirectory
    seen_ignore_flag: list[bool] = []

    class LockedTempDir:
        def __init__(self, *a, **kw):
            seen_ignore_flag.append(bool(kw.get("ignore_cleanup_errors")))
            self._inner = orig_td(*a, **kw)

        def __enter__(self):
            return self._inner.__enter__()

        def __exit__(self, exc_type, exc, tb):
            # 模拟 Windows [WinError 32]：仅在调用方开启 ignore_cleanup_errors=True 时忽略
            self._inner.cleanup()
            if not seen_ignore_flag[-1]:
                raise PermissionError("[WinError 32] simulated lock")
            return False

    monkeypatch.setattr(agy_cli.tempfile, "TemporaryDirectory", LockedTempDir)

    def fake_run(args, **kwargs):
        return subprocess.CompletedProcess(
            args=args, returncode=0,
            stdout=json.dumps({"status": "SUCCESS", "response": '{"ok": true}', "usage": {"input_tokens": 12, "output_tokens": 5}}),
            stderr="",
        )

    monkeypatch.setattr(agy_cli.subprocess, "run", fake_run)

    p = AgyCliProvider({"command": str(fake_exe), "sandbox_dir": str(sandbox)}, {}, tmp_dir=tmp_path)
    res = asyncio.run(p.complete_json("sys", "user"))
    assert res.parsed == {"ok": True}
    assert res.usage == {"input_tokens": 12, "output_tokens": 5}
    assert seen_ignore_flag == [True]
    assert not stale.exists() and fresh.exists()


def test_manual_run_fixed_72h_window_bypasses_cursor_and_rejects_bool_hours(app, client):
    """手动指定 window_hours=72 时：按固定 72h 回溯（不受上次成功运行时间限制）、不走群游标，且拒绝 bool 类型 window_hours。"""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from bureau.contracts import FetchResult, GroupInfo, Platform
    from bureau.pipeline.collect import _fetch_group
    from bureau.pipeline.models import RunContext
    from bureau.pipeline.window import compute_window

    # 1. bool 与非整数浮点的 window_hours（如 true/false/72.5）必须返 400
    assert client.post("/api/runs", json={"window_hours": True}).status_code == 400
    assert client.post("/api/runs", json={"window_hours": False}).status_code == 400
    assert client.post("/api/runs", json={"window_hours": 72.5}).status_code == 400
    assert client.post("/api/runs", json={"window_hours": 0}).status_code == 400
    assert client.post("/api/runs", json={"window_hours": 745}).status_code == 400
    assert client.post("/api/schedules", json={"name": "非法浮窗", "cron": "0 8 * * *", "window_hours": 12.5}).status_code == 400
    assert client.post("/api/schedules", json={"name": "非法bool", "cron": "0 8 * * *", "top_n": True}).status_code == 400

    # 2. 即使 2 小时前刚有成功运行，固定 window_hours=72 仍必须完整回溯 72 小时
    tz = ZoneInfo("Asia/Shanghai")
    now = datetime(2026, 12, 9, 9, 0, tzinfo=tz)
    recent_end = (now - timedelta(hours=2)).isoformat(timespec="seconds")
    app.store.create_run("run-prev-ok", trigger="schedule", schedule_id=None, dry_run=False, is_demo=False,
                         window_start=(now - timedelta(hours=26)).isoformat(timespec="seconds"),
                         window_end=recent_end, params={})
    app.store.update_run("run-prev-ok", status="success", finished_at=recent_end)

    s_fixed, e_fixed = compute_window(app, demo=False, window_mode="fixed_hours", window_hours=72, now=now)
    assert e_fixed - s_fixed == timedelta(hours=72)
    s_last, e_last = compute_window(app, demo=False, window_mode="since_last", window_hours=None, now=now)
    assert e_last - s_last == timedelta(hours=2)

    # 3. 手动运行（trigger='manual'）不走群游标，直接从 rc.start (72h 前) 全量重拉
    g = GroupInfo(platform=Platform.WECHAT, native_id="10000999999@chatroom", name="测试补采群")
    app.store.upsert_group(g, whitelisted=True)
    app.store.set_cursor(g.key, last_ts=recent_end, last_native_id="m_old", collector_cursor="cur_old")

    seen_fetch: dict[str, object] = {}

    class DummyCollector:
        async def fetch_messages(self, group, since, until, *, cursor=None, limit=5000):
            seen_fetch["since"] = since
            seen_fetch["until"] = until
            seen_fetch["cursor"] = cursor
            return FetchResult(messages=[], complete=True)

    from bureau.core.logging import RunLogger
    rc = RunContext(
        app=app, run_id="run-manual-72h", trigger="manual", schedule_id=None, dry_run=True, demo=False,
        start=s_fixed, end=e_fixed, platforms=["wechat"], group_keys=[], channel_ids=None, top_n=5,
        settings=app.config.settings, log=RunLogger("run-manual-72h", app.store, app.bus, app.tz),
    )
    row = app.store.get_group(g.key)
    assert row is not None
    asyncio.run(_fetch_group(rc, DummyCollector(), row, asyncio.Semaphore(1)))
    assert seen_fetch["since"] == s_fixed
    assert seen_fetch["cursor"] is None


def test_cli_detect_nested_registry_vars_and_dead_explicit_path_warning(app, tmp_path, monkeypatch):
    """验证注册表嵌套变量展开，以及旧 Cherry Studio 绝对路径失效时 detect_all_clis 与 doctor 的精确告警。"""
    from bureau.core.doctor import _llm_checks

    # 1. 嵌套 Windows 注册表变量展开（即使进程 os.environ 中尚无对应变量）
    env_map = {
        "heyang_root": r"E:\HeyangTools",
        "agy_dir": r"%HEYANG_ROOT%\agy",
    }
    assert cli_detect._expand_windows_vars(r"%AGY_DIR%\bin", env_map) == r"E:\HeyangTools\agy\bin"

    # 2. 旧显式路径已卸载，但注册表 PATH 中存在迁移后的真实 CLI
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("PATH", "")

    migrated_dir = tmp_path / "HeyangTools" / "agy"
    migrated_dir.mkdir(parents=True)
    agy_exe = migrated_dir / ("agy.exe" if os.name == "nt" else "agy")
    agy_exe.write_text("stub", encoding="utf-8")
    if os.name != "nt":
        agy_exe.chmod(0o755)

    monkeypatch.setattr(cli_detect, "_windows_registry_path_entries", lambda: [str(migrated_dir)])
    if os.name != "nt":
        monkeypatch.setenv("PATH", str(migrated_dir))

    dead_cherry = str(tmp_path / "CherryStudio" / "mise" / "agy.exe")
    settings = {"llm": {"agy_cli": {"command": dead_cherry}}}
    detected = cli_detect.detect_all_clis(settings)
    agy_info = detected["agy_cli"]
    assert agy_info["configured"] == dead_cherry
    assert agy_info["configured_valid"] is False
    assert agy_info["configured_missing"] is True
    assert agy_info["found"] is True
    assert Path(agy_info["best"]).resolve() == agy_exe.resolve()

    app.config.update_settings({"llm": {"agy_cli": {"command": dead_cherry}}})
    checks = {c["id"]: c for c in _llm_checks(app)}
    assert checks["llm.agy_cli"]["status"] == "degraded"
    assert "当前配置路径不存在" in checks["llm.agy_cli"]["detail"]
    assert str(agy_exe.name) in checks["llm.agy_cli"]["detail"]


def test_agy_cli_sweeps_stale_sandbox_artifacts_and_preserves_recent(tmp_path):
    """独立沙盒清理会回收超期会话 SQLite/brain/日志并保留最近项，同时硬防触碰 ~/.gemini/。"""
    sandbox = tmp_path / "agy_sandbox"
    cli_root = sandbox / ".gemini" / "antigravity-cli"
    conv_dir = cli_root / "conversations"
    brain_dir = cli_root / "brain"
    conv_dir.mkdir(parents=True)
    brain_dir.mkdir(parents=True)

    old_t = 1000.0
    for i in range(5):
        f = conv_dir / f"old_{i}.db"
        f.write_text("x", encoding="utf-8")
        os.utime(f, (old_t + i, old_t + i))
        b = brain_dir / f"old_b_{i}"
        b.mkdir()
        (b / "meta.txt").write_text("m", encoding="utf-8")
        os.utime(b, (old_t + i, old_t + i))

    fresh_f = conv_dir / "fresh.db"
    fresh_f.write_text("new", encoding="utf-8")

    AgyCliProvider._sweep_stale_sandbox_artifacts(sandbox, max_age_sec=60.0, keep_recent=2)
    remaining_convs = sorted(p.name for p in conv_dir.iterdir())
    remaining_brains = sorted(p.name for p in brain_dir.iterdir())
    # keep_recent=2：保留最新 2 个（fresh.db + old_4.db），回收其余 4 个超期文件
    assert remaining_convs == ["fresh.db", "old_4.db"]
    assert remaining_brains == ["old_b_3", "old_b_4"]


