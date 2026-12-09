#!/usr/bin/env python3
"""禾杨情报局 · Win11 真零黑窗 GUI 启动器（由 .venv\\Scripts\\pythonw.exe 直接运行）。

彻底绕过 powershell.exe / cmd.exe / conhost.exe / WindowsTerminal.exe：
- 本脚本由 Win32 GUI 子系统的 pythonw.exe 直接执行（0 控制台窗口）；
- 同步 Windows 注册表最新用户/系统 PATH；
- 直连绕过系统代理探测 http://127.0.0.1:<port>/api/health（已在线时 <30ms 秒开大屏窗口）；
- 未运行时以 Win32 CREATE_NO_WINDOW（优先 .venv\\Scripts\\pythonw.exe，回退 python.exe + DETACHED_PROCESS）
  拉起 bureau serve，并将 stdout/stderr 定向到 data\\logs\\server-console*.log；
- 出错时弹置顶中文 MessageBox（支持 BUREAU_POPUP_TIMEOUT 自动化测试环境变量）。

Copyright (c) 2026 绍兴市柯桥区禾杨智绘软件开发工作室 (Heyang Zhihui Software Studio) & Merziller.
"""

from __future__ import annotations

import ctypes
import datetime
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

APP_TITLE = "个人情报局"
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
MB_OK = 0x00000000
MB_ICONERROR = 0x00000010
MB_ICONWARNING = 0x00000030
MB_SYSTEMMODAL = 0x00001000


def parse_args(argv: list[str]) -> tuple[int, bool, int]:
    """兼容 PowerShell 风格 (-Port / -NoBrowser / -IdleSeconds) 与标准 CLI 参数。"""
    port = 8765
    no_browser = False
    idle_seconds = 20
    i = 0
    while i < len(argv):
        arg = argv[i].strip()
        low = arg.lower()
        if low in ("-nobrowser", "--no-browser"):
            no_browser = True
        elif low in ("-port", "--port") and i + 1 < len(argv):
            i += 1
            try:
                p = int(argv[i])
                if 0 < p <= 65535:
                    port = p
            except ValueError:
                pass
        elif low.startswith(("-port=", "--port=")):
            try:
                p = int(arg.split("=", 1)[1])
                if 0 < p <= 65535:
                    port = p
            except ValueError:
                pass
        elif low in ("-idleseconds", "--idle-seconds") and i + 1 < len(argv):
            i += 1
            try:
                sec = int(argv[i])
                if sec >= 0:
                    idle_seconds = sec
            except ValueError:
                pass
        elif low.startswith(("-idleseconds=", "--idle-seconds=")):
            try:
                sec = int(arg.split("=", 1)[1])
                if sec >= 0:
                    idle_seconds = sec
            except ValueError:
                pass
        i += 1
    return port, no_browser, idle_seconds


def sync_registry_path() -> None:
    """同步 Windows 注册表最新用户/系统 PATH，免重启即可识别新装 CLI。"""
    if sys.platform != "win32":
        return
    try:
        import winreg  # type: ignore[import-not-found]
    except Exception:
        return

    sources: list[str] = [os.environ.get("PATH", "")]
    for hive, subkey in (
        (winreg.HKEY_CURRENT_USER, r"Environment"),
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
    ):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                val, _ = winreg.QueryValueEx(key, "Path")
                if isinstance(val, str):
                    sources.append(val)
        except OSError:
            pass

    seen: set[str] = set()
    merged: list[str] = []
    for src in sources:
        if not src:
            continue
        for seg in src.split(";"):
            clean = os.path.expandvars(seg.strip().strip('"'))
            if not clean:
                continue
            key_norm = clean.rstrip("\\/").lower()
            if key_norm and key_norm not in seen:
                seen.add(key_norm)
                merged.append(clean)
    if merged:
        os.environ["PATH"] = ";".join(merged)


def write_log(log_file: Path, msg: str) -> None:
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().strftime("%m-%d %H:%M:%S")
        with log_file.open("a", encoding="utf-8") as fh:
            fh.write(f"{ts}  {msg}\n")
    except OSError:
        pass


def get_log_tail(path: Path, n: int = 6) -> str:
    if not path.is_file():
        return ""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-n:]).strip()
    except OSError:
        return ""


def show_popup(msg: str, icon: int = MB_ICONWARNING) -> None:
    timeout_raw = os.environ.get("BUREAU_POPUP_TIMEOUT", "").strip()
    if timeout_raw:
        try:
            if int(timeout_raw) > 0:
                return
        except ValueError:
            pass
    try:
        ctypes.windll.user32.MessageBoxW(0, msg, APP_TITLE, MB_OK | icon | MB_SYSTEMMODAL)
    except Exception:
        pass


def test_bureau_direct(url: str, timeout: float = 2.0) -> bool:
    """直连探测 /api/health，显式绕过所有系统 HTTP 代理。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(f"{url}/api/health", headers={"Accept": "application/json"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return bool(isinstance(data, dict) and data.get("ok"))
    except Exception:
        return False


def test_port_in_use(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.8):
            return True
    except OSError:
        return False


def find_browser() -> str | None:
    pf = os.environ.get("ProgramFiles", "")
    pfx86 = os.environ.get("ProgramFiles(x86)", "")
    local_app = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        Path(pfx86) / "Microsoft" / "Edge" / "Application" / "msedge.exe" if pfx86 else None,
        Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe" if pf else None,
        Path(local_app) / "Microsoft" / "Edge" / "Application" / "msedge.exe" if local_app else None,
        Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe" if pf else None,
        Path(pfx86) / "Google" / "Chrome" / "Application" / "chrome.exe" if pfx86 else None,
        Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe" if local_app else None,
    ]
    for item in candidates:
        if item and item.is_file():
            return str(item)
    return None


def open_app_window(browser: str | None, url: str, profile_dir: Path) -> None:
    if browser:
        profile_dir.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(
            [
                browser,
                f"--app={url}",
                f"--user-data-dir={profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "--window-size=1920,1080",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        os.startfile(url)  # type: ignore[attr-defined]


def terminate_tree_hidden(pid: int) -> None:
    try:
        subprocess.run(
            ["taskkill.exe", "/PID", str(pid), "/T", "/F"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
            timeout=10,
            check=False,
        )
    except Exception:
        pass


def resolve_server_python(root: Path) -> Path | None:
    """优先使用 .venv\\Scripts\\pythonw.exe（Win32 GUI 子系统，0 黑窗），缺失时回退 python.exe。"""
    pyw = root / ".venv" / "Scripts" / "pythonw.exe"
    if pyw.is_file():
        return pyw
    py = root / ".venv" / "Scripts" / "python.exe"
    if py.is_file():
        return py
    return None


def main() -> int:
    port, no_browser, idle_seconds = parse_args(sys.argv[1:])
    root = Path(__file__).resolve().parents[1]
    os.chdir(root)
    sync_registry_path()

    url = f"http://127.0.0.1:{port}"
    data_dir = Path(os.environ["BUREAU_DATA_DIR"]) if os.environ.get("BUREAU_DATA_DIR") else (root / "data")
    log_dir = data_dir / "logs"
    profile_dir = data_dir / "edge-app-profile"
    launcher_log = log_dir / "launcher.log"
    server_out = log_dir / "server-console.log"
    server_err = log_dir / "server-console.err.log"
    log_dir.mkdir(parents=True, exist_ok=True)

    try:
        write_log(launcher_log, f"启动(pythonw-gui) Port={port} NoBrowser={no_browser}")

        server_py = resolve_server_python(root)
        if server_py is None:
            fr = root / "scripts" / "first-run.ps1"
            if fr.is_file():
                write_log(launcher_log, "还没安装，转到一键安装")
                subprocess.Popen(
                    ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(fr)],
                    cwd=str(root),
                )
                return 0
            raise RuntimeError("还没有安装。请先双击「一键安装并启动.bat」。")

        browser = find_browser()

        # 已在线：<30ms 直开大屏窗口，绝不重复启服务
        if test_bureau_direct(url, timeout=1.5):
            write_log(launcher_log, "工作台已在运行，只打开窗口")
            if not no_browser:
                open_app_window(browser, url, profile_dir)
            return 0

        if test_port_in_use(port):
            raise RuntimeError(
                f"端口 {port} 已经被别的程序占用，工作台没法启动。\n"
                "关闭那个程序，或者双击「停止情报局.bat」后再试。"
            )

        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"

        serve_cmd = [str(server_py), "-X", "utf8", "-m", "bureau", "serve", "--port", str(port)]
        if not no_browser:
            serve_cmd += ["--exit-when-idle", str(idle_seconds)]

        # pythonw.exe (GUI 子系统) + CREATE_NO_WINDOW -> 0 conhost / 0 WindowsTerminal；
        # 若回退到 python.exe (CUI 子系统)，使用 DETACHED_PROCESS -> 同样 0 conhost / 0 WindowsTerminal。
        creation_flags = CREATE_NO_WINDOW if server_py.name.lower() == "pythonw.exe" else DETACHED_PROCESS

        with server_out.open("wb") as out_fh, server_err.open("wb") as err_fh:
            proc = subprocess.Popen(
                serve_cmd,
                cwd=str(root),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out_fh,
                stderr=err_fh,
                creationflags=creation_flags,
            )

        write_log(launcher_log, f"服务进程已启动 exe={server_py.name} pid={proc.pid}")

        ready = False
        for _ in range(180):  # 最多 90 秒
            if proc.poll() is not None:
                break
            if test_bureau_direct(url, timeout=1.2):
                ready = True
                break
            time.sleep(0.5)

        if not ready:
            tail = get_log_tail(server_err)
            if proc.poll() is None:
                terminate_tree_hidden(proc.pid)
            raise RuntimeError(
                "服务没能启动。常见原因：依赖没装完整、杀毒软件拦截。\n"
                "可以重新双击「一键安装并启动.bat」修复安装。\n\n"
                f"日志：{server_err}\n{tail}"
            )

        write_log(launcher_log, "服务已就绪")

        if no_browser:
            return proc.wait()

        open_app_window(browser, url, profile_dir)
        write_log(launcher_log, f"已打开应用窗口 ({browser or 'default'})")

        code = proc.wait()
        write_log(launcher_log, f"服务已退出，退出码 {code}")
        if code != 0:
            tail = get_log_tail(server_err)
            raise RuntimeError(f"服务意外退出了（退出码 {code}）。\n日志：{server_err}\n{tail}")
        return 0
    except Exception as exc:
        msg = str(exc)
        write_log(launcher_log, f"出错：{msg}")
        show_popup(f"{msg}\n\n详细记录：{launcher_log}", MB_ICONERROR)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
