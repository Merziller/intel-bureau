#!/usr/bin/env python3
"""开源发布前隐私门禁（scripts/release_guard.py）。

扫描目标开源仓库，严格阻断任何真实聊天数据库、真实群名/人名、个人手机号、
API 密钥 / Token 及 config/secrets.yaml 混入开源发行包。

Copyright (c) 2026 绍兴市柯桥区禾杨智绘软件开发工作室 (Heyang Zhihui Software Studio) & Merziller.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable

SKIP_DIRS = frozenset({
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".vite",
    "dist",
    "third_party",
})

# 严禁混入开源包的机密/运行期文件名（相对根目录或任意位置）
FORBIDDEN_REL_PATHS = frozenset({
    "config/secrets.yaml",
    "config/settings.yaml",
    "config/tracks.yaml",
    "data/bureau.db",
})

FORBIDDEN_FILENAMES = frozenset({
    "secrets.yaml",
    "bureau.db",
    "bureau.db-wal",
    "bureau.db-shm",
    ".env",
    ".env.local",
    ".env.production",
})

FORBIDDEN_SUFFIXES = frozenset({
    ".db",
    ".sqlite",
    ".sqlite3",
    ".db-wal",
    ".db-shm",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
})

TEXT_SUFFIXES = frozenset({
    ".py", ".ts", ".tsx", ".js", ".mjs", ".cjs", ".vue", ".json", ".yaml", ".yml",
    ".md", ".txt", ".html", ".css", ".ps1", ".sh", ".bat", ".command", ".ini", ".toml", ".csv",
})

# 仅允许在演示脱敏示例 / 测试夹具中出现的明确合成占位手机号
DEMO_PLACEHOLDER_PHONES = frozenset({
    "13800138000",
    "13812345678",
    "13800001234",
    "13800000000",
    "13900001111",
    "13912345678",
    "13811112222",
    "13512345678",
    "13612345678",
})

# 仓库内明确登记的前端/后端纯虚构脱敏示例文件（只允许上述占位号，严禁真实手机号）
DEMO_REDACT_SAMPLE_FILES = frozenset({
    "web/src/components/system/PrivacyPanel.vue",
    "web/src/utils/redact.ts",
})

PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d|@chatroom)")
REAL_CHATROOM_RE = re.compile(r"\b[1-9]\d{8,14}@chatroom\b")
PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
OPENAI_KEY_RE = re.compile(r"\bsk-(?:proj-|live-|ant-)?[A-Za-z0-9_-]{20,}\b")
GH_TOKEN_RE = re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")
GOOGLE_KEY_RE = re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b")
NDA_ARTIFACT_RE = re.compile(r"-nda\.(?:md|html|json)$", re.I)

# 测试样本里的明显假密钥标记（仅在 tests/ 下放行）
TEST_DUMMY_HINTS = ("test", "fake", "dummy", "mock", "example", "abcd", "1234", "xxxx", "0000")

# 默认额外阻断词（可通过环境变量 RELEASE_GUARD_EXTRA_TERMS 逗号扩展真实群名/人名）
DEFAULT_BLOCKED_TERMS: tuple[str, ...] = ()

# M3 开源纯净门禁：作者个人/私有部门代号、私有数据路径与私域站点硬编码（绝不误杀 禾杨情报局 / Merziller）
OSS_PERSONAL_TERMS: tuple[str, ...] = (
    "小盘",
    "小盟",
    "小漫",
    "小知",
    "小纺",
    "禾杨智绘软件工坊",
)
OSS_CHANNEL_TERMS: tuple[str, ...] = (
    "闲鱼",
)
# 仅对历史既有通用行业分类词典与纯虚构合成演示语料放行“闲鱼”，业务源码/前端/配置示例/文档/测试一律硬拦截
OSS_CHANNEL_TERM_ALLOW_FILES = frozenset({
    "config/taxonomy.yaml",
    "bureau/demo/model.py",
    "bureau/demo/threads_biz.py",
})
PRIVATE_PATH_RE = re.compile(r"(?:opc-data|private-finance|private-study)", re.I)
PRIVATE_DOMAIN_RE = re.compile(r"\bso\.heyangai\.com\b", re.I)
# 样例配置文件严格禁入个人垂直赛道硬编码（不误杀 config/taxonomy.yaml 通用行业分类与合法版权声明）
OSS_EXAMPLE_PRIVATE_TRACKS: tuple[str, ...] = (
    "网盘拉新与副业实操",
    "轻纺面料与垂直电商",
    "轻纺面料",
    "柯桥面料",
    "色织格条",
    "泡泡布",
    "右豹",
)
OSS_EXAMPLE_STRICT_FILES = frozenset({
    "config/settings.example.yaml",
})


@dataclass
class Finding:
    rule: str
    path: str
    line: int
    detail: str


def _is_test_or_demo(rel_posix: str) -> bool:
    return rel_posix.startswith(("tests/", "bureau/demo/", "web/src/mock/"))


def _is_self(rel_posix: str) -> bool:
    return rel_posix == "scripts/release_guard.py"


def _iter_files(root: Path) -> Iterable[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        base = Path(dirpath)
        for name in sorted(filenames):
            yield base / name


def scan_repository(root: Path, *, extra_blocked_terms: Iterable[str] = ()) -> list[Finding]:
    root = root.resolve()
    findings: list[Finding] = []
    env_terms = [t.strip() for t in os.environ.get("RELEASE_GUARD_EXTRA_TERMS", "").split(",") if t.strip()]
    blocked_terms = [t for t in dict.fromkeys([*DEFAULT_BLOCKED_TERMS, *extra_blocked_terms, *env_terms]) if t]

    for fp in _iter_files(root):
        rel = fp.relative_to(root).as_posix()
        name = fp.name
        lower_name = name.lower()
        suffix = fp.suffix.lower()

        # 1. 文件级阻断：真实数据库、secrets.yaml、.env、私钥文件、涉密内参产物
        if rel in FORBIDDEN_REL_PATHS or lower_name in FORBIDDEN_FILENAMES:
            findings.append(Finding("forbidden_secret_file", rel, 0, f"禁止提交敏感运行文件：{rel}"))
            continue
        if suffix in FORBIDDEN_SUFFIXES:
            findings.append(Finding("forbidden_db_or_key", rel, 0, f"禁止提交数据库或密钥文件：{rel}"))
            continue
        if rel.startswith("data/") and not rel.endswith(".gitkeep"):
            findings.append(Finding("forbidden_data_dir", rel, 0, f"禁止提交运行数据目录文件：{rel}"))
            continue
        if NDA_ARTIFACT_RE.search(name):
            findings.append(Finding("forbidden_nda_artifact", rel, 0, f"禁止提交涉密内参产物：{rel}"))
            continue

        if _is_self(rel):
            continue
        if suffix not in TEXT_SUFFIXES and name not in ("LICENSE", "NOTICE"):
            continue
        try:
            size = fp.stat().st_size
            if size > 5 * 1024 * 1024:
                continue
            text = fp.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        is_fixture = _is_test_or_demo(rel)
        for lineno, line in enumerate(text.splitlines(), start=1):
            # 2. 私钥块阻断（全仓零容忍）
            if PRIVATE_KEY_RE.search(line):
                findings.append(Finding("private_key", rel, lineno, "检测到明文私钥头"))

            # 3. API 密钥 / GitHub Token / Google Key 阻断
            for rule, pat in (("api_key_leak", OPENAI_KEY_RE), ("github_token_leak", GH_TOKEN_RE),
                              ("google_key_leak", GOOGLE_KEY_RE)):
                for m in pat.finditer(line):
                    val = m.group(0)
                    if is_fixture and any(h in val.lower() for h in TEST_DUMMY_HINTS):
                        continue
                    findings.append(Finding(rule, rel, lineno, f"疑似真实密钥泄露：{val[:8]}***"))

            # 4. 个人手机号阻断
            for m in PHONE_RE.finditer(line):
                phone = m.group(0)
                if (is_fixture or rel in DEMO_REDACT_SAMPLE_FILES) and phone in DEMO_PLACEHOLDER_PHONES:
                    continue
                findings.append(Finding("phone_number_leak", rel, lineno, f"疑似个人手机号泄露：{phone[:3]}****{phone[-4:]}"))

            # 5. 真实微信群 @chatroom ID 阻断
            for m in REAL_CHATROOM_RE.finditer(line):
                cid = m.group(0)
                if rel == "web/src/mock/data/groups.ts":
                    continue
                if is_fixture and (cid.startswith("12345") or cid.startswith("10000") or cid.startswith("99999")):
                    continue
                findings.append(Finding("real_chatroom_id", rel, lineno, f"疑似真实微信群 ID：{cid}"))

            # 6. 自定义敏感真实群名 / 人名阻断
            for term in blocked_terms:
                if term in line:
                    findings.append(Finding("blocked_real_entity", rel, lineno, f"命中敏感真实群名/人名阻断词：{term[:2]}***"))

            # 7. 开源纯净门禁：个人/私有部门代号、私有路径、私域站点硬编码
            for term in OSS_PERSONAL_TERMS:
                if term in line:
                    findings.append(Finding("oss_purity_personal_term", rel, lineno, f"禁止在开源仓库硬编码个人/私有业务代号：{term}"))
            if rel not in OSS_CHANNEL_TERM_ALLOW_FILES:
                for term in OSS_CHANNEL_TERMS:
                    if term in line:
                        findings.append(Finding("oss_purity_personal_term", rel, lineno, f"禁止在开源仓库硬编码个人业务渠道词：{term}"))
            for m in PRIVATE_PATH_RE.finditer(line):
                findings.append(Finding("oss_purity_private_path", rel, lineno, f"禁止在开源仓库硬编码私有目录路径：{m.group(0)}"))
            for m in PRIVATE_DOMAIN_RE.finditer(line):
                findings.append(Finding("oss_purity_private_domain", rel, lineno, f"禁止在开源仓库硬编码私域站点：{m.group(0)}"))
            if rel in OSS_EXAMPLE_STRICT_FILES:
                for term in OSS_EXAMPLE_PRIVATE_TRACKS:
                    if term in line:
                        findings.append(Finding(
                            "oss_purity_example_private_track",
                            rel,
                            lineno,
                            f"禁止在样例配置 {rel} 中残留作者个人垂直赛道词：{term}",
                        ))

    # 8. 结构性安全契约门禁：核验 Stage 5.5 Planner 与 merge 显式传递 confidential_scope 实现涉密物理分轨
    planner_file = root / "bureau" / "pipeline" / "planner.py"
    merge_file = root / "bureau" / "pipeline" / "merge.py"
    if planner_file.is_file() and merge_file.is_file():
        p_txt = planner_file.read_text(encoding="utf-8", errors="ignore")
        m_txt = merge_file.read_text(encoding="utf-8", errors="ignore")
        if "confidential_scope" not in p_txt or "ConfidentialIsolationError" not in p_txt:
            findings.append(Finding(
                "planner_confidential_scope_guard",
                "bureau/pipeline/planner.py",
                0,
                "Stage 5.5 Editorial Planner 缺少 confidential_scope 参数或 ConfidentialIsolationError 强隔离断言",
            ))
        if "confidential_scope=" not in m_txt:
            findings.append(Finding(
                "planner_confidential_scope_guard",
                "bureau/pipeline/merge.py",
                0,
                "merge.py 调用 Planner 时必须显式按双轨传递 confidential_scope=0/1",
            ))

    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="禾杨情报局开源发布前隐私门禁扫描")
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[1]), help="待扫描仓库根目录")
    parser.add_argument("--extra-term", action="append", default=[], help="追加阻断的真实群名/人名（可重复）")
    parser.add_argument("--json", action="store_true", dest="as_json", help="输出 JSON 报告")
    args = parser.parse_args(argv)

    root = Path(args.root)
    findings = scan_repository(root, extra_blocked_terms=args.extra_term)
    if args.as_json:
        print(json.dumps({"ok": len(findings) == 0, "root": str(root.resolve()), "count": len(findings),
                          "findings": [asdict(f) for f in findings]}, ensure_ascii=False, indent=2))
    else:
        if not findings:
            print(f"[PASS] release_guard 隐私门禁通过：{root.resolve()}（0 项敏感信息/数据库/密钥泄漏）")
        else:
            print(f"[FAIL] release_guard 发现 {len(findings)} 项隐私/机密风险，已阻断发布：", file=sys.stderr)
            for f in findings:
                loc = f"{f.path}:{f.line}" if f.line else f.path
                print(f"  - [{f.rule}] {loc} -> {f.detail}", file=sys.stderr)
    return 0 if not findings else 1


if __name__ == "__main__":
    raise SystemExit(main())
