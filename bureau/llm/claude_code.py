"""claude_code 提供方：调用本机 ``claude`` CLI。

参数已用 ``claude --help``（2.1.312）核对：``-p --output-format json --no-session-persistence --tools ""
--strict-mcp-config --disable-slash-commands --system-prompt ... [--json-schema ...] [--model ...]``。
提示词走 stdin（Windows 命令行有长度上限），在空的临时目录里运行，超时默认 180 秒。
输出 JSON 的 ``result`` 是文本，用 ``--json-schema`` 时 ``structured_output`` 是解析好的对象。
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from bureau.llm.base import LLMError, LLMProvider, LLMResult
from bureau.llm.cli_detect import find_cli, merged_subprocess_env

_SEMAPHORES: dict[int, asyncio.Semaphore] = {}


def find_claude(command: str = "claude") -> str | None:
    """找到本机 claude 可执行文件（自动兼容 PATH、Cherry Studio 工具链、npm 等路径）。"""
    return find_cli("claude", command)


class ClaudeCodeProvider(LLMProvider):
    name = "claude_code"
    label = "Claude Code CLI（本机）"

    @property
    def concurrency(self) -> int:
        return max(1, int(self.cfg.get("concurrency") or 2))

    @property
    def model(self) -> str:
        return str(self.cfg.get("model") or "")

    @property
    def exe(self) -> str | None:
        return find_claude(str(self.cfg.get("command") or "claude"))

    @property
    def supports_vision(self) -> bool:
        return True

    def ready(self) -> tuple[bool, str]:
        exe = self.exe
        if not exe:
            return False, "没有找到 claude 命令"
        return True, f"已找到 {exe}"

    def _sem(self) -> asyncio.Semaphore:
        loop_id = id(asyncio.get_running_loop())
        sem = _SEMAPHORES.get(loop_id)
        if sem is None:
            sem = asyncio.Semaphore(self.concurrency)
            _SEMAPHORES[loop_id] = sem
        return sem

    def build_args(self, exe: str, system: str, schema: dict[str, Any] | None) -> list[str]:
        args = [exe, "-p", "--output-format", "json", "--no-session-persistence", "--tools", "",
                "--strict-mcp-config", "--disable-slash-commands", "--system-prompt", system]
        if schema and self.cfg.get("use_json_schema", True):
            args += ["--json-schema", json.dumps(schema, ensure_ascii=False, separators=(",", ":"))]
        if self.model:
            args += ["--model", self.model]
        return args

    async def complete_json(self, system: str, user: str, schema: dict[str, Any] | None = None, *,
                            max_tokens: int = 4096, temperature: float = 0.2, task: str | None = None,
                            context: dict[str, Any] | None = None) -> LLMResult:
        exe = self.exe
        if not exe:
            raise LLMError("没有找到 claude 命令", hint="安装 Claude Code（npm i -g @anthropic-ai/claude-code）后执行 claude 登录")
        timeout = float(self.cfg.get("timeout_sec") or 180)
        args = self.build_args(exe, system, schema)
        async with self._sem():
            t0 = time.perf_counter()
            proc = await asyncio.to_thread(self._run, args, user, timeout)
            latency = time.perf_counter() - t0
        return self.parse_output(proc.stdout, proc.stderr, proc.returncode, latency)

    def build_vision_args(self, exe: str, image_path: Path) -> list[str]:
        args = [
            exe, "-p", "--output-format", "json", "--no-session-persistence",
            "--tools", "Read", "--allowedTools", "Read", "--add-dir", str(image_path.parent),
            "--strict-mcp-config", "--disable-slash-commands",
            "--system-prompt", "你是图片文字转写助手，仅读取指定图片并按要求原样输出文字。",
        ]
        if self.model:
            args += ["--model", self.model]
        return args

    async def complete_vision(self, image_path: Path, prompt: str, *, max_tokens: int = 4096) -> LLMResult:
        exe = self.exe
        if not exe:
            raise LLMError("没有找到 claude 命令", hint="安装 Claude Code 后执行 claude 登录")
        img = Path(image_path).resolve()
        if not img.is_file():
            raise LLMError(f"图片文件不存在：{img}")
        timeout = float(self.cfg.get("timeout_sec") or 120)
        args = self.build_vision_args(exe, img)
        user_prompt = f"请使用 Read 工具读取并识别这张本地图片：{img}\n\n{prompt}"
        async with self._sem():
            t0 = time.perf_counter()
            proc = await asyncio.to_thread(self._run, args, user_prompt, timeout)
            latency = time.perf_counter() - t0
        res = self.parse_output(proc.stdout, proc.stderr, proc.returncode, latency)
        res.text = (res.text or "").strip()
        return res

    def _run(self, args: list[str], user: str, timeout: float) -> subprocess.CompletedProcess[str]:
        base = str(self.tmp_dir) if self.tmp_dir else None
        env = merged_subprocess_env()
        with tempfile.TemporaryDirectory(prefix="claude-", dir=base, ignore_cleanup_errors=True) as cwd:
            try:
                return subprocess.run(args, input=user, capture_output=True, text=True, encoding="utf-8",
                                      errors="replace", cwd=cwd, env=env, timeout=timeout,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except subprocess.TimeoutExpired as exc:
                raise LLMError(f"claude 调用超时（{timeout:.0f} 秒）", retryable=True) from exc
            except OSError as exc:
                raise LLMError(f"无法启动 claude：{exc}", hint="检查 llm.claude_code.command 设置") from exc

    def parse_output(self, stdout: str, stderr: str, returncode: int, latency: float) -> LLMResult:
        try:
            data = json.loads(stdout or "")
        except ValueError:
            msg = (stderr or stdout or "").strip().splitlines()
            raise LLMError(f"claude 输出无法解析（退出码 {returncode}）：{(msg[-1] if msg else '')[:200]}",
                           hint="在终端里运行 claude 确认已登录") from None
        if data.get("is_error") or data.get("subtype") not in (None, "success"):
            raise LLMError(f"claude 返回错误：{str(data.get('result') or data.get('subtype'))[:200]}",
                           hint="确认已登录且额度充足", retryable=True)
        usage = data.get("usage") or {}
        tin = int(usage.get("input_tokens") or 0) + int(usage.get("cache_creation_input_tokens") or 0) + \
            int(usage.get("cache_read_input_tokens") or 0)
        tout = int(usage.get("output_tokens") or 0)
        model = next(iter((data.get("modelUsage") or {}).keys()), self.model or "claude").strip()
        text = data.get("result") or ""
        parsed = data.get("structured_output")
        if parsed is not None and not text:
            text = json.dumps(parsed, ensure_ascii=False)
        return LLMResult(text=text, parsed=parsed, usage={"input_tokens": tin, "output_tokens": tout},
                         cost=round(float(data.get("total_cost_usd") or 0) * self.fx, 4), provider=self.name,
                         model=model, latency=latency)
