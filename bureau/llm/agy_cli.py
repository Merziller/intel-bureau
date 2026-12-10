"""agy_cli 提供方：调用本机 Antigravity / Gemini CLI（强制独立隔离沙盒配置目录）。

安全红线：
- 强制使用独立隔离的沙盒目录承载配置、缓存与会话状态；
- **绝不**指向、读取写入、覆写或污染用户全局 ``~/.gemini/`` 登录态目录；
- 若用户误把 ``sandbox_dir`` 配置为 ``~/.gemini`` 或用户主目录根，立即拒绝执行并抛 LLMError。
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

_SEMAPHORES: dict[int, asyncio.Semaphore] = {}
# Windows CreateProcess 命令行上限约 32767 字符，为 -p=<prompt> 预留安全余量
_WIN_MAX_PROMPT_CHARS = 24000


def find_agy(command: str = "agy") -> str | None:
    """查找本机 agy（Antigravity CLI）可执行文件（自动兼容 PATH / 注册表最新 PATH 与常见安装目录）。"""
    return find_cli("agy", command)


def _is_forbidden_global_gemini(target: Path) -> bool:
    """判断路径是否会触碰或污染用户全局 ~/.gemini/ 或用户主目录。"""
    home = Path.home().resolve()
    global_gemini = (home / ".gemini").resolve()
    resolved = target.resolve()
    if resolved == home or resolved == global_gemini:
        return True
    try:
        resolved.relative_to(global_gemini)
        return True
    except ValueError:
        pass
    try:
        global_gemini.relative_to(resolved)
        return True
    except ValueError:
        return False


class AgyCliProvider(LLMProvider):
    name = "agy_cli"
    label = "Antigravity CLI（独立沙盒隔离）"

    @property
    def concurrency(self) -> int:
        return max(1, int(self.cfg.get("concurrency") or 2))

    @property
    def model(self) -> str:
        return str(self.cfg.get("model") or "")

    @property
    def exe(self) -> str | None:
        return find_agy(str(self.cfg.get("command") or "agy"))

    @property
    def supports_vision(self) -> bool:
        return True

    def resolve_sandbox_dir(self) -> Path:
        """解析并校验独立隔离沙盒目录，严禁指向全局 ~/.gemini/。"""
        raw = str(self.cfg.get("sandbox_dir") or "").strip()
        if raw:
            cand = Path(os.path.expandvars(os.path.expanduser(raw))).resolve()
        elif self.tmp_dir:
            cand = (Path(self.tmp_dir) / "agy_cli_sandbox").resolve()
        else:
            cand = (Path(tempfile.gettempdir()) / "intel_bureau_agy_sandbox").resolve()
        if _is_forbidden_global_gemini(cand):
            raise LLMError(
                "agy_cli 沙盒目录配置违规：严禁指向或覆盖全局 ~/.gemini/ 登录态目录",
                hint="请留空 llm.agy_cli.sandbox_dir 使用自动隔离目录，或指定独立子目录",
            )
        return cand

    def sandbox_env(self, base_env: dict[str, str] | None = None) -> dict[str, str]:
        """构造独立沙盒环境变量：全部配置、状态、缓存与 Windows AppData 隔离在 sandbox_dir 内，绝不污染 ~/.gemini/。"""
        root = self.resolve_sandbox_dir()
        cfg_dir = root / "config"
        gemini_dir = root / "gemini_isolated"
        cache_dir = root / "cache"
        data_dir = root / "share"
        appdata_dir = root / "appdata" / "roaming"
        local_appdata_dir = root / "appdata" / "local"
        for d in (root, cfg_dir, gemini_dir, cache_dir, data_dir, appdata_dir, local_appdata_dir):
            d.mkdir(parents=True, exist_ok=True)
        env = dict(base_env) if base_env is not None else merged_subprocess_env()
        env.update({
            "HOME": str(root),
            "USERPROFILE": str(root),
            "APPDATA": str(appdata_dir),
            "LOCALAPPDATA": str(local_appdata_dir),
            "XDG_CONFIG_HOME": str(cfg_dir),
            "XDG_CACHE_HOME": str(cache_dir),
            "XDG_DATA_HOME": str(data_dir),
            "GEMINI_CLI_HOME": str(gemini_dir),
            "GEMINI_CONFIG_DIR": str(gemini_dir),
            "ANTIGRAVITY_HOME": str(root),
            "ANTIGRAVITY_CONFIG_DIR": str(cfg_dir),
            "INTEL_BUREAU_AGY_SANDBOX": "1",
        })
        return env

    def sandbox_login_hint(self) -> str:
        """生成独立沙盒首次登录指引（绝不触碰全局 ~/.gemini/）。"""
        try:
            root = self.resolve_sandbox_dir()
        except LLMError:
            return "请先配置合法的独立 sandbox_dir（严禁指向 ~/.gemini/）"
        return (
            f"在独立沙盒完成首次登录（绝不触碰 ~/.gemini/）："
            f"设置 HOME/USERPROFILE={root}、APPDATA={root / 'appdata' / 'roaming'}、"
            f"LOCALAPPDATA={root / 'appdata' / 'local'} 后运行 agy 登录"
        )

    def ready(self) -> tuple[bool, str]:
        try:
            root = self.resolve_sandbox_dir()
        except LLMError as exc:
            return False, str(exc)
        exe = self.exe
        if not exe:
            return False, "没有找到 agy 命令"
        return True, f"已找到 {exe}（独立沙盒隔离：{root}）"

    def _sem(self) -> asyncio.Semaphore:
        loop_id = id(asyncio.get_running_loop())
        sem = _SEMAPHORES.get(loop_id)
        if sem is None:
            sem = asyncio.Semaphore(self.concurrency)
            _SEMAPHORES[loop_id] = sem
        return sem

    def build_args(self, exe: str, *, schema: dict[str, Any] | None = None,
                   prompt: str | None = None) -> list[str]:
        """构造非交互无头调用参数：
        agy CLI（实测 1.5.13）的 `-p` 会直接消费其后紧跟的参数作为提示词，
        因此 `--output-format json` 与 `--disable-slash-commands` 必须在 `-p` 之前，
        并用 `-p=<prompt>` 形式附着提示词避免参数错位。
        """
        args = [exe, "--output-format", "json", "--disable-slash-commands"]
        if schema and self.cfg.get("use_json_schema", False):
            args += ["--json-schema", json.dumps(schema, ensure_ascii=False, separators=(",", ":"))]
        if self.model:
            args += ["--model", self.model]
        if prompt is not None:
            safe_prompt = prompt
            if os.name == "nt" and len(safe_prompt) > _WIN_MAX_PROMPT_CHARS:
                head = safe_prompt[: _WIN_MAX_PROMPT_CHARS - 200]
                safe_prompt = head + "\n\n（输入过长已截断）\n请只输出合法 JSON。"
            args.append(f"-p={safe_prompt}")
        else:
            args.append("-p")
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
                "没有找到 agy 命令",
                hint="请确认已安装 Antigravity CLI（agy）并加入系统 PATH，或在设置里点击「自动探测」/ 填入绝对路径",
            )
        env = self.sandbox_env()
        timeout = float(self.cfg.get("timeout_sec") or 180)
        prompt = self.compose_prompt(system, user)
        args = self.build_args(exe, schema=schema, prompt=prompt)
        async with self._sem():
            t0 = time.perf_counter()
            proc = await asyncio.to_thread(self._run, args, env, timeout)
            latency = time.perf_counter() - t0
        return self.parse_output(proc.stdout, proc.stderr, proc.returncode, latency)

    @staticmethod
    def _staged_image_name(img: Path) -> str:
        """生成纯 ASCII 的暂存图片文件名，规避无头 CLI 跨目录权限拦截与中文/空格路径问题。"""
        ext = img.suffix.lower()
        if not ext or len(ext) > 10 or not ext.startswith(".") or not ext[1:].isalnum():
            ext = ".png"
        return f"vision_input{ext}"

    async def complete_vision(self, image_path: Path, prompt: str, *, max_tokens: int = 4096) -> LLMResult:
        exe = self.exe
        if not exe:
            raise LLMError(
                "没有找到 agy 命令",
                hint="请确认已安装 Antigravity CLI（agy）并加入系统 PATH，或在设置里填入绝对路径",
            )
        img = Path(image_path).resolve()
        if not img.is_file():
            raise LLMError(f"图片文件不存在：{img}")
        env = self.sandbox_env()
        timeout = float(self.cfg.get("timeout_sec") or 120)
        staged_name = self._staged_image_name(img)
        full_prompt = f"请读取并识别当前工作目录中的本地图片文件：{staged_name}\n\n{prompt}"
        args = self.build_args(exe, schema=None, prompt=full_prompt)
        async with self._sem():
            t0 = time.perf_counter()
            proc = await asyncio.to_thread(self._run, args, env, timeout, stage_image=img)
            latency = time.perf_counter() - t0
        res = self.parse_output(proc.stdout, proc.stderr, proc.returncode, latency)
        res.text = (res.text or "").strip()
        return res

    @staticmethod
    def _sweep_stale_run_dirs(sandbox: Path, *, max_age_sec: float = 600.0) -> None:
        """尽力回收之前因 Windows 句柄延迟释放留下的旧 agy-run-* 临时目录（不触碰近 10 分钟内的并发目录）。"""
        now = time.time()
        try:
            for entry in sandbox.iterdir():
                if not (entry.is_dir() and entry.name.startswith("agy-run-")):
                    continue
                try:
                    if now - entry.stat().st_mtime > max_age_sec:
                        shutil.rmtree(entry, ignore_errors=True)
                except OSError:
                    continue
        except OSError:
            return

    @staticmethod
    def _sweep_stale_sandbox_artifacts(sandbox: Path, *, max_age_sec: float = 86400.0, keep_recent: int = 20) -> None:
        """清理独立沙盒内过期的一次性会话 SQLite / brain / 日志，防止高频批跑持续膨胀磁盘。
        安全硬闸：严禁触碰全局 ~/.gemini/。
        """
        if _is_forbidden_global_gemini(sandbox):
            return
        cli_root = sandbox / ".gemini" / "antigravity-cli"
        if not cli_root.is_dir():
            return
        now = time.time()
        for sub in ("conversations", "brain", "implicit", "presence", "log"):
            target = cli_root / sub
            if not target.is_dir():
                continue
            try:
                entries: list[tuple[float, Path]] = []
                for entry in target.iterdir():
                    try:
                        entries.append((entry.stat().st_mtime, entry))
                    except OSError:
                        continue
            except OSError:
                continue
            entries.sort(key=lambda x: x[0], reverse=True)
            for mtime, entry in entries[keep_recent:]:
                if now - mtime <= max_age_sec:
                    continue
                try:
                    if entry.is_dir():
                        shutil.rmtree(entry, ignore_errors=True)
                    else:
                        entry.unlink(missing_ok=True)
                except OSError:
                    continue

    def _run(self, args: list[str], env: dict[str, str],
             timeout: float, *, stage_image: Path | None = None) -> subprocess.CompletedProcess[str]:
        sandbox = self.resolve_sandbox_dir()
        sandbox.mkdir(parents=True, exist_ok=True)
        self._sweep_stale_run_dirs(sandbox)
        self._sweep_stale_sandbox_artifacts(sandbox)
        # Windows 下 agy.exe 退出后内部文件监视器可能短时间占用 cwd 句柄；
        # 必须开启 ignore_cleanup_errors=True，避免 [WinError 32] 吞掉已成功返回的模型输出。
        with tempfile.TemporaryDirectory(prefix="agy-run-", dir=str(sandbox), ignore_cleanup_errors=True) as cwd:
            if stage_image is not None:
                try:
                    src = Path(stage_image)
                    dst = Path(cwd) / self._staged_image_name(src)
                    shutil.copy2(src, dst)
                except OSError as exc:
                    raise LLMError(f"无法准备待识别图片：{exc}") from exc
            try:
                return subprocess.run(
                    args, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                    errors="replace", cwd=cwd, env=env, timeout=timeout,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except subprocess.TimeoutExpired as exc:
                raise LLMError(f"agy_cli 调用超时（{timeout:.0f} 秒）", retryable=True) from exc
            except OSError as exc:
                raise LLMError(f"无法启动 agy_cli：{exc}", hint="检查 llm.agy_cli.command 设置") from exc

    def parse_output(self, stdout: str, stderr: str, returncode: int, latency: float) -> LLMResult:
        raw = (stdout or "").strip()
        if not raw:
            tail = (stderr or "").strip().splitlines()
            raise LLMError(
                f"agy_cli 输出为空（退出码 {returncode}）：{(tail[-1] if tail else '')[:200]}",
                hint=self.sandbox_login_hint(),
            )
        tin = tout = 0
        model = self.model or "agy"
        text = raw
        parsed: Any = None
        try:
            obj = json.loads(raw)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            status_val = str(obj.get("status") or "").upper()
            if obj.get("is_error") or obj.get("error") or status_val in ("ERROR", "FAILED"):
                err = obj.get("error")
                msg = err.get("message") if isinstance(err, dict) else str(err or obj.get("result") or status_val or "未知错误")
                raise LLMError(f"agy_cli 返回错误：{str(msg)[:200]}", hint=self.sandbox_login_hint(), retryable=True)
            stats = obj.get("stats") or obj.get("usage") or {}
            if isinstance(stats, dict):
                tin = int(stats.get("input_tokens") or stats.get("prompt_tokens") or 0)
                tout = int(stats.get("output_tokens") or stats.get("completion_tokens") or 0)
            if obj.get("model"):
                model = str(obj["model"])
            if isinstance(obj.get("structured_output"), (dict, list)):
                parsed = obj["structured_output"]
                text = json.dumps(parsed, ensure_ascii=False)
            elif "response" in obj and isinstance(obj["response"], str):
                text = obj["response"]
            elif "result" in obj and isinstance(obj["result"], str):
                text = obj["result"]
            else:
                parsed = obj
        if parsed is None:
            try:
                parsed = parse_json_text(text)
            except ValueError:
                parsed = None
        if returncode != 0 and parsed is None:
            tail = (stderr or raw).strip().splitlines()
            raise LLMError(f"agy_cli 执行失败（退出码 {returncode}）：{(tail[-1] if tail else '')[:200]}")
        return LLMResult(
            text=text, parsed=parsed, usage={"input_tokens": tin, "output_tokens": tout},
            cost=0.0, provider=self.name, model=model, latency=latency,
        )
