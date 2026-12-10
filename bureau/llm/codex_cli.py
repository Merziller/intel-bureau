"""codex_cli 提供方：调用本机 ``codex`` CLI（非交互只读沙盒模式）。

- 通过 ``codex exec --skip-git-repo-check --sandbox read-only --json``（不改工作区文件），
  提示词经 stdin 传入，在空临时目录里运行。
- 支持解析 JSONL 事件流（提取 ``agent_message`` 与 ``usage``），也兼容纯 JSON / 围栏 JSON 输出。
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

from bureau.llm.base import LLMError, LLMProvider, LLMResult, parse_json_text
from bureau.llm.cli_detect import find_cli, merged_subprocess_env

_SEMAPHORES: dict[tuple[int, int], asyncio.Semaphore] = {}
_REAL_SUBPROCESS_RUN = subprocess.run


def find_codex(command: str = "codex") -> str | None:
    """查找本机 codex 可执行文件（自动兼容 PATH / 注册表最新 PATH、npm 独立目录等路径）。"""
    return find_cli("codex", command)


class CodexCliProvider(LLMProvider):
    name = "codex_cli"
    label = "Codex CLI（本机）"

    @property
    def concurrency(self) -> int:
        return max(1, int(self.cfg.get("concurrency") or 2))

    @property
    def model(self) -> str:
        return str(self.cfg.get("model") or "")

    @property
    def exe(self) -> str | None:
        return find_codex(str(self.cfg.get("command") or "codex"))

    @property
    def supports_vision(self) -> bool:
        return True

    def ready(self) -> tuple[bool, str]:
        exe = self.exe
        if not exe:
            return False, "没有找到 codex 命令"
        return True, f"已找到 {exe}"

    def _sem(self) -> asyncio.Semaphore:
        key = (id(asyncio.get_running_loop()), self.concurrency)
        sem = _SEMAPHORES.get(key)
        if sem is None:
            sem = asyncio.Semaphore(self.concurrency)
            _SEMAPHORES[key] = sem
        return sem

    def build_args(self, exe: str, *, schema_path: str | None = None,
                   image_path: str | None = None) -> list[str]:
        args = [exe, "exec", "--skip-git-repo-check", "--sandbox", "read-only", "--json"]
        if self.model:
            args += ["--model", self.model]
        if schema_path:
            args += ["--output-schema", schema_path]
        if image_path:
            args += ["-i", str(image_path)]
        args.append("-")
        return args

    @staticmethod
    def compose_prompt(system: str, user: str) -> str:
        return f"【系统要求】\n{system.strip()}\n\n【输入任务】\n{user.strip()}\n\n请只输出合法 JSON。"

    async def complete_json(self, system: str, user: str, schema: dict[str, Any] | None = None, *,
                            max_tokens: int = 4096, temperature: float = 0.2, task: str | None = None,
                            context: dict[str, Any] | None = None) -> LLMResult:
        exe = self.exe
        if not exe:
            raise LLMError(
                "没有找到 codex 命令",
                hint="请确认已安装 Codex CLI（npm i -g @openai/codex 或独立目录并加入 PATH），或在设置里点击「自动探测」/ 填入绝对路径",
            )
        timeout = float(self.cfg.get("timeout_sec") or 600)
        prompt = self.compose_prompt(system, user)
        async with self._sem():
            t0 = time.perf_counter()
            proc = await asyncio.to_thread(self._run, exe, prompt, schema, timeout)
            latency = time.perf_counter() - t0
        return self.parse_output(proc.stdout, proc.stderr, proc.returncode, latency)

    async def complete_vision(self, image_path: Path, prompt: str, *, max_tokens: int = 4096) -> LLMResult:
        exe = self.exe
        if not exe:
            raise LLMError(
                "没有找到 codex 命令",
                hint="请确认已安装 Codex CLI 并在设置里配置正确命令路径",
            )
        img = Path(image_path).resolve()
        if not img.is_file():
            raise LLMError(f"图片文件不存在：{img}")
        timeout = float(self.cfg.get("timeout_sec") or 600)
        async with self._sem():
            t0 = time.perf_counter()
            proc = await asyncio.to_thread(self._run, exe, prompt, None, timeout, str(img))
            latency = time.perf_counter() - t0
        res = self.parse_output(proc.stdout, proc.stderr, proc.returncode, latency)
        res.text = (res.text or "").strip()
        return res

    @staticmethod
    def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
        """超时后强制清理整个进程树（Windows 调 taskkill /F /T 杀孙进程，防止孤儿 CLI 残留）。"""
        pid = getattr(proc, "pid", None)
        if os.name == "nt" and pid:
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    capture_output=True,
                    timeout=10,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except Exception:  # noqa: BLE001
                pass
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
        try:
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass

    def _run(self, exe: str, prompt: str, schema: dict[str, Any] | None,
             timeout: float, image_path: str | None = None) -> subprocess.CompletedProcess[str]:
        base = str(self.tmp_dir) if self.tmp_dir else None
        env = merged_subprocess_env()
        with tempfile.TemporaryDirectory(prefix="codex-", dir=base, ignore_cleanup_errors=True) as cwd:
            schema_path: str | None = None
            if schema and self.cfg.get("use_json_schema", False):
                sp = Path(cwd) / "schema.json"
                sp.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
                schema_path = str(sp)
            args = self.build_args(exe, schema_path=schema_path, image_path=image_path)
            if subprocess.run is not _REAL_SUBPROCESS_RUN:
                try:
                    return subprocess.run(
                        args,
                        input=prompt,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        capture_output=True,
                        timeout=timeout,
                        cwd=cwd,
                        env=env,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                except subprocess.TimeoutExpired as exc:
                    raise LLMError(f"codex 调用超时（{timeout:.0f} 秒）", retryable=True) from exc
                except OSError as exc:
                    raise LLMError(f"无法启动 codex：{exc}", hint="检查 llm.codex_cli.command 设置") from exc
            proc: subprocess.Popen[str] | None = None
            try:
                proc = subprocess.Popen(
                    args,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    cwd=cwd,
                    env=env,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                stdout, stderr = proc.communicate(input=prompt, timeout=timeout)
                return subprocess.CompletedProcess(args, proc.returncode, stdout or "", stderr or "")
            except subprocess.TimeoutExpired as exc:
                if proc is not None:
                    self._kill_process_tree(proc)
                raise LLMError(f"codex 调用超时（{timeout:.0f} 秒）", retryable=True) from exc
            except OSError as exc:
                raise LLMError(f"无法启动 codex：{exc}", hint="检查 llm.codex_cli.command 设置") from exc

    def parse_output(self, stdout: str, stderr: str, returncode: int, latency: float) -> LLMResult:
        text = ""
        parsed: Any = None
        tin = tout = 0
        model = self.model or "codex"
        events: list[dict[str, Any]] = []
        for raw_line in (stdout or "").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                events.append(obj)
        top_error = ""
        if events:
            for ev in events:
                if ev.get("type") == "error" or ev.get("error"):
                    err = ev.get("message") or (ev.get("error") or {}).get("message") if isinstance(ev.get("error"), dict) else ev.get("error")
                    if err:
                        top_error = str(err)[:200]
                usage = ev.get("usage")
                if isinstance(usage, dict):
                    tin += int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
                    tout += int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
                if ev.get("model"):
                    model = str(ev["model"])
                item = ev.get("item") if isinstance(ev.get("item"), dict) else None
                if item and item.get("type") in ("agent_message", "message"):
                    if isinstance(item.get("text"), str) and item["text"].strip():
                        text = item["text"]
                elif isinstance(ev.get("result"), str) and ev["result"].strip():
                    text = ev["result"]
                elif isinstance(ev.get("content"), str) and ev["content"].strip():
                    text = ev["content"]
            if not text and top_error:
                raise LLMError(f"codex 返回错误：{top_error}", hint="在终端运行 codex 检查登录状态", retryable=True)
            if not text and len(events) == 1 and "type" not in events[0]:
                parsed = events[0]
                text = json.dumps(parsed, ensure_ascii=False)
        else:
            text = (stdout or "").strip()
        if returncode != 0 and not text:
            tail = (stderr or stdout or "").strip().splitlines()
            raise LLMError(
                f"codex 执行失败（退出码 {returncode}）：{(tail[-1] if tail else '')[:200]}",
                hint="在终端运行 codex 确认已登录",
            )
        if parsed is None and text:
            try:
                parsed = parse_json_text(text)
            except ValueError:
                parsed = None
        if not text:
            raise LLMError("codex 没有返回可用输出", hint="在终端运行 codex 确认账号状态")
        return LLMResult(
            text=text, parsed=parsed, usage={"input_tokens": tin, "output_tokens": tout},
            cost=0.0, provider=self.name, model=model, latency=latency,
        )
