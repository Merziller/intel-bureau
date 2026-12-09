"""本机 CLI 可执行文件通用自动探测模块（零硬编码用户名，跨平台支持）。

探测顺序（高优先级在前）：
1. 用户显式填写的绝对路径（存在则直接使用）；
2. 当前进程 PATH（shutil.which）与 Windows 注册表最新用户/系统 PATH（免重启生效）；
3. mise / Cherry Studio 工具链 installs 目录下的最高版本真实可执行文件；
4. npm 全局目录 / .local/bin / .cargo/bin / scoop / Antigravity / mise shims 等常见安装目录。
"""

from __future__ import annotations

import os
import platform
import re
import shutil
from pathlib import Path
from typing import Any

_VER_NUM_RE = re.compile(r"\d+")
_WIN_ENV_VAR_RE = re.compile(r"%([^%]+)%")

# 每种 CLI 的默认命令名、可执行文件名候选（按优先级）与 mise installs 目录匹配规则
CLI_SPECS: dict[str, dict[str, Any]] = {
    "codex": {
        "default_cmd": "codex",
        "exe_names_win": ("codex.exe", "codex.cmd", "codex.bat"),
        "exe_names_posix": ("codex",),
        "mise_pkg_exact": ("codex",),
        "mise_pkg_keywords": ("codex",),
        "npm_rel_exes": (
            Path("node_modules") / "@openai" / "codex" / "bin" / "codex.exe",
            Path("node_modules") / "@openai" / "codex" / "bin" / "codex.js",
        ),
    },
    "agy": {
        "default_cmd": "agy",
        "exe_names_win": ("agy.exe", "antigravity.exe", "agy.cmd", "antigravity.cmd", "agy.bat"),
        "exe_names_posix": ("agy", "antigravity"),
        "mise_pkg_exact": ("aqua-google-antigravity-antigravity-cli", "antigravity-cli", "antigravity", "agy"),
        "mise_pkg_keywords": ("antigravity", "agy"),
        "npm_rel_exes": (),
    },
    "claude": {
        "default_cmd": "claude",
        "exe_names_win": ("claude.exe", "claude.cmd", "claude.bat"),
        "exe_names_posix": ("claude",),
        "mise_pkg_exact": ("claude", "claude-code", "npm-anthropic-ai-claude-code"),
        "mise_pkg_keywords": ("claude",),
        "npm_rel_exes": (
            Path("node_modules") / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe",
        ),
    },
}

PROVIDER_TO_CLI_KIND: dict[str, str] = {
    "codex_cli": "codex",
    "agy_cli": "agy",
    "claude_code": "claude",
}


def _env_path(var_name: str) -> Path | None:
    raw = os.environ.get(var_name, "").strip()
    if not raw:
        return None
    try:
        return Path(raw)
    except OSError:
        return None


def _version_sort_key(name: str) -> tuple[int, tuple[int, ...], str]:
    """版本号降序键：优先纯数字语义化版本（如 0.173.0 / 1.5.8），其次普通目录，最后 latest/短别名。"""
    low = name.strip().lower()
    if low in ("latest", "current", "default") or low.startswith("lts"):
        return (0, (), low)
    parts = [int(x) for x in _VER_NUM_RE.findall(low)]
    if not parts:
        return (0, (), low)
    # 完整三段版本（如 0.173.0）优先于 mise 的短别名目录/链接（如 0、0.173）
    fullness = 2 if len(parts) >= 3 else 1
    return (fullness, tuple(parts), low)


def _is_valid_exe_file(fp: Path) -> bool:
    """过滤目录、.old/.bak 临时备份文件与非可执行文件。"""
    try:
        if not fp.is_file():
            return False
    except OSError:
        return False
    low = fp.name.lower()
    if low.endswith((".old", ".bak", ".tmp", ".log", ".toml", ".json", ".txt", ".md")):
        return False
    if ".exe." in low:
        return False
    return True


def _windows_registry_env_map() -> dict[str, str]:
    """Windows 下读取注册表系统/用户环境变量（小写键映射，用户变量覆盖系统变量），用于展开尚未刷新到进程的新增变量。"""
    if os.name != "nt":
        return {}
    try:
        import winreg
    except ImportError:
        return {}

    env_map: dict[str, str] = {k.lower(): v for k, v in os.environ.items()}
    reg_sources = (
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
        (winreg.HKEY_CURRENT_USER, r"Environment"),
    )
    for hive, subkey in reg_sources:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                idx = 0
                while True:
                    try:
                        name, val, _vtype = winreg.EnumValue(key, idx)
                    except OSError:
                        break
                    idx += 1
                    if isinstance(name, str) and isinstance(val, str) and name.lower() != "path":
                        env_map[name.lower()] = val
        except OSError:
            continue
    return env_map


def _expand_windows_vars(raw: str, env_map: dict[str, str]) -> str:
    """展开 Windows `%VAR%`（结合当前进程与注册表最新变量，支持最多 2 层嵌套引用）。"""
    text = raw
    for _ in range(2):
        if "%" not in text:
            break
        nxt = _WIN_ENV_VAR_RE.sub(lambda m: env_map.get(m.group(1).lower(), m.group(0)), text)
        if nxt == text:
            break
        text = nxt
    return os.path.expandvars(text)


def _windows_registry_path_entries() -> list[str]:
    """Windows 下实时读取注册表用户 PATH 与系统 PATH（未重启/未刷新 Explorer 时也能发现新装 CLI）。"""
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []

    env_map = _windows_registry_env_map()
    entries: list[str] = []
    seen: set[str] = set()
    # 用户 PATH 排在系统 PATH 前，优先命中用户独立安装的最新版 CLI
    reg_sources = (
        (winreg.HKEY_CURRENT_USER, r"Environment"),
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
    )
    for hive, subkey in reg_sources:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                raw_val, _ = winreg.QueryValueEx(key, "Path")
        except OSError:
            continue
        if not isinstance(raw_val, str) or not raw_val.strip():
            continue
        for part in raw_val.split(os.pathsep):
            cleaned = _expand_windows_vars(part.strip().strip('"'), env_map).strip()
            if not cleaned:
                continue
            norm = cleaned.rstrip("\\/").lower()
            if norm and norm not in seen:
                seen.add(norm)
                entries.append(cleaned)
    return entries


def _windows_registry_path() -> str:
    """返回拼接后的 Windows 注册表最新 PATH 字符串；非 Windows 返回空串。"""
    entries = _windows_registry_path_entries()
    return os.pathsep.join(entries) if entries else ""


def _which_in_registry(name: str) -> str | None:
    """在 Windows 注册表最新 PATH 中用 shutil.which 解析可执行文件。
    若测试环境通过 1 参数桩函数 monkeypatch 了 shutil.which，则优雅跳过以尊重测试隔离。
    """
    reg_path = _windows_registry_path()
    if not reg_path:
        return None
    try:
        return shutil.which(name, path=reg_path)
    except TypeError:
        return None


def merged_subprocess_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """构造子进程环境变量：Windows 下自动补入注册表最新 PATH（原进程 PATH 优先），
    解决父进程未刷新环境变量导致 .cmd 包装或依赖工具找不到的问题。
    """
    env = dict(base_env if base_env is not None else os.environ)
    if os.name != "nt":
        return env
    reg_entries = _windows_registry_path_entries()
    if not reg_entries:
        return env

    path_key = next((k for k in env if k.lower() == "path"), "PATH")
    cur_raw = env.get(path_key, "")
    merged: list[str] = []
    seen: set[str] = set()
    for part in cur_raw.split(os.pathsep):
        cleaned = part.strip().strip('"')
        if not cleaned:
            continue
        norm = cleaned.rstrip("\\/").lower()
        if norm not in seen:
            seen.add(norm)
            merged.append(cleaned)
    for part in reg_entries:
        norm = part.rstrip("\\/").lower()
        if norm not in seen:
            seen.add(norm)
            merged.append(part)
    env[path_key] = os.pathsep.join(merged)
    return env


def _normalize_windows_suffix_case(fp: Path) -> Path:
    """Windows 下 shutil.which 受 PATHEXT 影响可能返回 .EXE/.CMD 大写后缀，规范为小写以便展示。"""
    if os.name != "nt":
        return fp
    suf = fp.suffix
    if suf and suf != suf.lower():
        lowered = fp.with_suffix(suf.lower())
        if _is_valid_exe_file(lowered):
            return lowered
    return fp


def _codex_win_vendor_rel_paths() -> tuple[Path, ...]:
    """返回 @openai/codex 原生 Windows 二进制在 node_modules 下的候选相对路径（按本机架构优先）。"""
    arch = (platform.machine() or "").lower()
    x64 = Path("@openai") / "codex-win32-x64" / "vendor" / "x86_64-pc-windows-msvc" / "bin" / "codex.exe"
    arm64 = Path("@openai") / "codex-win32-arm64" / "vendor" / "aarch64-pc-windows-msvc" / "bin" / "codex.exe"
    legacy_x64 = Path("@openai") / "codex" / "vendor" / "x86_64-pc-windows-msvc" / "bin" / "codex.exe"
    legacy_arm64 = Path("@openai") / "codex" / "vendor" / "aarch64-pc-windows-msvc" / "bin" / "codex.exe"
    legacy_bin = Path("@openai") / "codex" / "bin" / "codex.exe"
    if "arm64" in arch or "aarch64" in arch:
        return (arm64, legacy_arm64, x64, legacy_x64, legacy_bin)
    return (x64, legacy_x64, arm64, legacy_arm64, legacy_bin)


def _node_modules_roots_for_shim(fp: Path) -> list[Path]:
    """针对 npm 全局目录（<prefix>/codex.cmd）与 --prefix 本地目录（<prefix>/node_modules/.bin/codex.cmd）推导 node_modules 根目录。"""
    roots: list[Path] = []
    if fp.parent.name.lower() == ".bin" and fp.parent.parent.name.lower() == "node_modules":
        roots.append(fp.parent.parent)
    nm = fp.parent / "node_modules"
    if nm not in roots:
        roots.append(nm)
    return roots


def _normalize_windows_wrapper(kind: str, fp: Path) -> Path:
    """Windows 下若命中的是 .cmd/.ps1/.bat 或无后缀包装，尽量解析到真实原生 .exe（避免套壳与 node PATH 依赖）。"""
    if os.name != "nt":
        return fp
    fp = _normalize_windows_suffix_case(fp)
    suf = fp.suffix.lower()
    if suf not in (".cmd", ".ps1", ".bat", ""):
        return fp
    if kind == "claude":
        for nm in _node_modules_roots_for_shim(fp):
            exe = nm / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
            if _is_valid_exe_file(exe):
                return exe
    elif kind == "codex":
        for nm in _node_modules_roots_for_shim(fp):
            for rel in _codex_win_vendor_rel_paths():
                exe = nm / rel
                if _is_valid_exe_file(exe):
                    return exe
    for ext in (".exe", ".cmd", ".bat"):
        cand = fp.with_suffix(ext)
        if _is_valid_exe_file(cand):
            return cand
    return fp


def _iter_mise_install_roots() -> list[tuple[Path, str]]:
    """收集本机 Cherry Studio 与标准 mise installs 根目录（全动态路径，不硬编码用户名）。"""
    roots: list[tuple[Path, str]] = []
    home = Path.home()
    appdata = _env_path("APPDATA")
    local_appdata = _env_path("LOCALAPPDATA")

    if appdata:
        roots.append((appdata / "CherryStudio" / "Toolchain" / "mise" / "installs", "Cherry Studio (mise)"))
        roots.append((appdata / "mise" / "installs", "mise"))
    if local_appdata:
        roots.append((local_appdata / "CherryStudio" / "Toolchain" / "mise" / "installs", "Cherry Studio (LocalAppData)"))
        roots.append((local_appdata / "mise" / "installs", "mise"))

    # macOS / Linux / 用户通用目录
    roots.extend([
        (home / "AppData" / "Roaming" / "CherryStudio" / "Toolchain" / "mise" / "installs", "Cherry Studio (mise)"),
        (home / "AppData" / "Local" / "CherryStudio" / "Toolchain" / "mise" / "installs", "Cherry Studio (LocalAppData)"),
        (home / "Library" / "Application Support" / "CherryStudio" / "Toolchain" / "mise" / "installs", "Cherry Studio (mise)"),
        (home / ".local" / "share" / "CherryStudio" / "Toolchain" / "mise" / "installs", "Cherry Studio (mise)"),
        (home / ".local" / "share" / "mise" / "installs", "mise"),
    ])

    # 去重（按规范化路径）
    uniq: list[tuple[Path, str]] = []
    seen: set[str] = set()
    for p, label in roots:
        key = str(p).lower() if os.name == "nt" else str(p)
        if key not in seen:
            seen.add(key)
            uniq.append((p, label))
    return uniq


def _iter_common_bin_dirs() -> list[tuple[Path, str]]:
    """收集常见工具二进制与 shim 目录（按推荐优先级）。"""
    dirs: list[tuple[Path, str]] = []
    home = Path.home()
    appdata = _env_path("APPDATA")
    local_appdata = _env_path("LOCALAPPDATA")

    if appdata:
        dirs.append((appdata / "CherryStudio" / "Toolchain" / "mise" / "shims", "Cherry Studio (shims)"))
        dirs.append((appdata / "CherryStudio" / "bin", "Cherry Studio"))
        dirs.append((appdata / "npm", "npm 全局目录"))
    if local_appdata:
        dirs.append((local_appdata / "CherryStudio" / "Toolchain" / "mise" / "shims", "Cherry Studio (shims)"))
        dirs.append((local_appdata / "CherryStudio" / "bin", "Cherry Studio"))
        dirs.append((local_appdata / "Programs" / "Antigravity" / "bin", "Antigravity 安装目录"))
        dirs.append((local_appdata / "Programs" / "codex" / "bin", "Codex 安装目录"))
        dirs.append((local_appdata / "mise" / "shims", "mise shims"))

    dirs.extend([
        (home / ".cherrystudio" / "bin", "Cherry Studio (.cherrystudio)"),
        (home / ".gemini" / "antigravity" / "bin", "Antigravity (.gemini)"),
        (home / ".local" / "bin", "用户 .local/bin"),
        (home / ".cargo" / "bin", "Cargo bin"),
        (home / "scoop" / "shims", "Scoop shims"),
        (home / ".npm-global" / "bin", "npm 全局目录"),
        (home / ".local" / "share" / "mise" / "shims", "mise shims"),
    ])

    uniq: list[tuple[Path, str]] = []
    seen: set[str] = set()
    for p, label in dirs:
        key = str(p).lower() if os.name == "nt" else str(p)
        if key not in seen:
            seen.add(key)
            uniq.append((p, label))
    return uniq


def _match_mise_package(pkg_name: str, spec: dict[str, Any]) -> int:
    """匹配度打分：精确命中 2，关键词命中 1，不命中 0。"""
    low = pkg_name.lower()
    if low in spec["mise_pkg_exact"]:
        return 2
    if any(kw in low for kw in spec["mise_pkg_keywords"]):
        return 1
    return 0


def _scan_mise_installs(kind: str, spec: dict[str, Any]) -> list[dict[str, str]]:
    exe_names: tuple[str, ...] = spec["exe_names_win"] if os.name == "nt" else spec["exe_names_posix"]
    found: list[tuple[tuple[int, int, tuple[int, ...], str], dict[str, str]]] = []
    for root, source_label in _iter_mise_install_roots():
        if not root.is_dir():
            continue
        try:
            pkg_dirs = [d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")]
        except OSError:
            continue
        for pkg_dir in pkg_dirs:
            match_rank = _match_mise_package(pkg_dir.name, spec)
            if match_rank <= 0:
                continue
            try:
                ver_entries = [v for v in pkg_dir.iterdir() if v.is_dir() and not v.name.startswith(".")]
            except OSError:
                continue
            for ver_dir in ver_entries:
                vkey = _version_sort_key(ver_dir.name)
                # 在 <ver>/bin/<exe> 与 <ver>/<exe> 中寻找真实可执行文件
                for exe_idx, exe_name in enumerate(exe_names):
                    for cand in (ver_dir / "bin" / exe_name, ver_dir / exe_name):
                        if _is_valid_exe_file(cand):
                            ver_txt = ver_dir.name if _VER_NUM_RE.search(ver_dir.name) else ""
                            # 排序键：match_rank 降序、version 降序、exe_name 顺序优先
                            sort_key = (match_rank, vkey[0], vkey[1], f"{99 - exe_idx:02d}_{ver_dir.name}")
                            found.append((sort_key, {
                                "path": str(cand),
                                "source": source_label,
                                "version": ver_txt,
                            }))
                            break
    found.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in found]


def _is_default_command_name(kind: str, command: str) -> bool:
    spec = CLI_SPECS[kind]
    raw = (command or "").strip()
    if not raw:
        return True
    low = raw.lower()
    defaults = {
        spec["default_cmd"].lower(),
        *(n.lower() for n in spec["exe_names_win"]),
        *(n.lower() for n in spec["exe_names_posix"]),
    }
    return low in defaults


def detect_cli_candidates(kind: str, configured: str = "") -> list[dict[str, str]]:
    """探测指定类型 CLI（codex / agy / claude）的所有可用候选路径，按推荐顺序去重返回。"""
    if kind not in CLI_SPECS:
        return []
    spec = CLI_SPECS[kind]
    exe_names: tuple[str, ...] = spec["exe_names_win"] if os.name == "nt" else spec["exe_names_posix"]
    raw_cmd = (configured or "").strip()

    out: list[dict[str, str]] = []
    seen_real: set[str] = set()

    def _add(fp: Path, source: str, version: str = "") -> None:
        fp = _normalize_windows_wrapper(kind, fp)
        if not _is_valid_exe_file(fp):
            return
        try:
            key = str(fp.resolve())
        except OSError:
            key = str(fp)
        if os.name == "nt":
            key = key.lower()
        if key in seen_real:
            return
        seen_real.add(key)
        out.append({"path": str(fp), "source": source, "version": version})

    # 1. 若用户显式填写了绝对/相对路径且存在，排在最前
    if raw_cmd:
        expanded = Path(os.path.expandvars(os.path.expanduser(raw_cmd)))
        if (expanded.is_absolute() or os.sep in raw_cmd or "/" in raw_cmd) and _is_valid_exe_file(expanded):
            _add(expanded, "当前配置路径")

    # 2. 系统 PATH（当前进程 PATH 优先，再实时兜底读取 Windows 注册表用户/系统 PATH）
    which_names: list[str] = []
    if raw_cmd and not (os.sep in raw_cmd or "/" in raw_cmd):
        which_names.append(raw_cmd)
    for n in (spec["default_cmd"], *exe_names):
        if n not in which_names:
            which_names.append(n)
    for name in which_names:
        hit = shutil.which(name)
        if hit:
            _add(Path(hit), "系统 PATH")
    for name in which_names:
        reg_hit = _which_in_registry(name)
        if reg_hit:
            _add(Path(reg_hit), "系统 PATH（注册表）")

    # 3. Cherry Studio / mise installs 最高版本真实二进制（优先于 shims，避免 shim 依赖环境）
    for item in _scan_mise_installs(kind, spec):
        _add(Path(item["path"]), item["source"], item.get("version", ""))

    # 4. 常见工具目录与 shims
    for d, source_label in _iter_common_bin_dirs():
        if not d.is_dir():
            continue
        for rel in spec.get("npm_rel_exes", ()):
            cand_rel = d / rel
            if _is_valid_exe_file(cand_rel):
                _add(cand_rel, source_label)
        for exe_name in exe_names:
            cand = d / exe_name
            if _is_valid_exe_file(cand):
                _add(cand, source_label)

    return out


def find_cli(kind: str, command: str = "") -> str | None:
    """解析最终可执行文件路径：
    - 若用户显式填写了路径（含路径分隔符或绝对路径）：存在则返回，不存在返回 None（不静默掩盖错误路径）；
    - 若留空或为默认命令名（如 codex / agy / claude）：优先 PATH，再自动回落到 Cherry Studio 等探测路径。
    """
    if kind not in CLI_SPECS:
        return None
    raw = (command or "").strip()
    if raw:
        expanded = Path(os.path.expandvars(os.path.expanduser(raw)))
        has_sep = expanded.is_absolute() or (os.sep in raw) or ("/" in raw)
        if has_sep:
            if _is_valid_exe_file(expanded):
                return str(_normalize_windows_wrapper(kind, expanded))
            return None
        if not _is_default_command_name(kind, raw):
            hit = shutil.which(raw) or _which_in_registry(raw)
            return str(_normalize_windows_wrapper(kind, Path(hit))) if hit else None

    cands = detect_cli_candidates(kind, configured=raw)
    return cands[0]["path"] if cands else None


def detect_all_clis(settings: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """返回 codex_cli / agy_cli / claude_code 三个提供方的完整探测摘要。"""
    llm = (settings or {}).get("llm") if isinstance((settings or {}).get("llm"), dict) else {}
    res: dict[str, dict[str, Any]] = {}
    for prov_key, kind in PROVIDER_TO_CLI_KIND.items():
        cfg = llm.get(prov_key) if isinstance(llm.get(prov_key), dict) else {}
        cmd = str(cfg.get("command") or CLI_SPECS[kind]["default_cmd"]).strip()
        cands = detect_cli_candidates(kind, configured=cmd)
        configured_resolved = find_cli(kind, cmd)
        is_explicit_or_custom = bool(cmd) and (
            not _is_default_command_name(kind, cmd)
            or (os.sep in cmd)
            or ("/" in cmd)
            or Path(os.path.expandvars(os.path.expanduser(cmd))).is_absolute()
        )
        best = configured_resolved or (cands[0]["path"] if cands else None)
        res[prov_key] = {
            "provider": prov_key,
            "kind": kind,
            "configured": cmd,
            "configured_valid": bool(configured_resolved),
            "configured_missing": bool(is_explicit_or_custom and not configured_resolved),
            "found": bool(best),
            "best": best,
            "candidates": cands,
        }
    return res
