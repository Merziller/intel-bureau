"""链接金库深度增强引擎（M3）：GitHub 3 色版权严控灯 + 公众号/X/精品站 2-hop 挖链 + 严格锁模按需提炼。

安全与合规铁律：
1. 涉密物理禁网：任何未通过 ``NOT_CONFIDENTIAL_SQL`` 实时校验的链接，绝对禁止发任何外部 HTTP 或 LLM 请求；
2. 所选即所用：AI 中文简介补全严格经统一 ``resolve_provider`` 放行（选免费跑免费、选付费跑付费、选离线跑离线），
   并遵守 ``privacy.cloud_llm_consent`` 与用户可选每日预算上限；
3. 版权严控：GitHub 按 SPDX 分为绿 / 黄（禁收费整合包且须附源码） / 红 / 灰态待核验（限流不误杀红灯），并扫描 README 隐雷；
4. 2-hop 硬封顶：仅提取 ``hop_depth=0`` 正文中的网盘/口令/GitHub/精品站并落库为 ``hop_depth=1``，严禁递归爬取；
5. 反爬克制：公众号限近 7 天高热 ≤20 篇/日、随机抖动 10–20s，撞 ``_WX_BLOCK`` 立即 24h 熔断不硬撞。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import random
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from bureau.core.store.base import jdump, jload
from bureau.core.store.links import NOT_CONFIDENTIAL_SQL, _is_placeholder_title, _pick_better_title, url_hash
from bureau.core.timeutil import iso, now, parse_iso
from bureau.integrations.htmltext import extract_all_anchors, html_to_markdown
from bureau.integrations.netsafe import FetchError, UnsafeURLError, check_url_static, safe_get
from bureau.llm.base import LLMError, LLMResult, parse_json_text
from bureau.llm.factory import _cfg_get, _cfg_secret, resolve_provider
from bureau.pipeline.link_vault import (
    _call_canonicalize_url,
    _call_classify_link_v2,
    _call_detect_netdisk_provider,
    _call_extract_share_tokens,
    _call_extract_urls,
    _is_ignored_or_truncated_url,
    _upsert_token_record,
    _upsert_url_record,
    load_tracks_config,
)
from bureau.research.links import (
    _LOGIN_TITLES,
    _TITLE_SUFFIX,
    _WX_BLOCK,
    github_repo,
    x_status,
)

log = logging.getLogger("bureau.link_enricher")

# ---------------------------------------------------------------- 常量与白名单

GITHUB_API_REPO = "https://api.github.com/repos/{owner}/{repo}"
GITHUB_API_RELEASE_LATEST = "https://api.github.com/repos/{owner}/{repo}/releases/latest"
GITHUB_RAW_README = "https://raw.githubusercontent.com/{owner}/{repo}/{branch}/README.md"

FXTWITTER_API = "https://api.fxtwitter.com/{user}/status/{tid}"
VXTWITTER_API = "https://api.vxtwitter.com/{user}/status/{tid}"
SYNDICATION_API = "https://cdn.syndication.twimg.com/tweet-result?id={tid}&token=1"

KV_GITHUB_BUCKET = "link_enrich.github_rate_bucket"
KV_WECHAT_BREAKER = "link_enrich.wechat_breaker"
KV_WECHAT_DAILY = "link_enrich.wechat_daily"
KV_AI_BUDGET = "link_enrich.ai_daily_budget"

DEFAULT_GITHUB_RPM_NO_TOKEN = 45
DEFAULT_GITHUB_RPM_WITH_TOKEN = 5000
DEFAULT_WECHAT_MAX_PER_DAY = 20
DEFAULT_WECHAT_RECENT_DAYS = 7
DEFAULT_WECHAT_JITTER_MIN = 10.0
DEFAULT_WECHAT_JITTER_MAX = 20.0
DEFAULT_WECHAT_COOLDOWN_HOURS = 24
DEFAULT_MAX_HOP_DEPTH = 1
DEFAULT_MAX_AI_ITEMS_PER_DAY = 25
DEFAULT_MAX_TOKENS_PER_DAY = 60000
DEFAULT_AI_BATCH_SIZE = 8
MAX_CHILDREN_PER_PARENT = 30

# GitHub SPDX 3 色版权表（严格大写比对）
GREEN_SPDX: dict[str, str] = {
    "MIT": "MIT",
    "APACHE-2.0": "Apache-2.0",
    "BSD-2-CLAUSE": "BSD-2-Clause",
    "BSD-3-CLAUSE": "BSD-3-Clause",
    "BSD-0-CLAUSE": "BSD-0-Clause",
    "0BSD": "BSD-0-Clause",
    "ISC": "ISC",
    "UNLICENSE": "Unlicense",
    "CC0-1.0": "CC0-1.0",
    "WTFPL": "WTFPL",
    "ZLIB": "Zlib",
}

YELLOW_SPDX: dict[str, str] = {
    "GPL-2.0": "GPL-2.0",
    "GPL-2.0-ONLY": "GPL-2.0",
    "GPL-2.0-OR-LATER": "GPL-2.0",
    "GPL-3.0": "GPL-3.0",
    "GPL-3.0-ONLY": "GPL-3.0",
    "GPL-3.0-OR-LATER": "GPL-3.0",
    "AGPL-3.0": "AGPL-3.0",
    "AGPL-3.0-ONLY": "AGPL-3.0",
    "AGPL-3.0-OR-LATER": "AGPL-3.0",
    "LGPL-2.1": "LGPL-2.1",
    "LGPL-2.1-ONLY": "LGPL-2.1",
    "LGPL-2.1-OR-LATER": "LGPL-2.1",
    "LGPL-3.0": "LGPL-3.0",
    "LGPL-3.0-ONLY": "LGPL-3.0",
    "LGPL-3.0-OR-LATER": "LGPL-3.0",
    "MPL-2.0": "MPL-2.0",
    "EPL-2.0": "EPL-2.0",
}

_RED_SPDX_PREFIXES = (
    "CC-BY-NC",
    "BUSL",
    "BSL-",
    "ELASTIC",
    "SSPL",
    "COMMONS-CLAUSE",
    "POLYFORM-NONCOMMERCIAL",
    "POLYFORM-STRICT",
    "NOASSERTION",
)

# README 隐雷检测正则
_README_PAID_API_RE = re.compile(
    r"(?:\b(?:openai|anthropic|deepseek|claude|gemini|stripe|replicate|fal|elevenlabs)?[\s_-]*api[\s_-]?key\b"
    r"|\bpaid\s+(?:plan|api|tier|service|subscription|version|account|credits?|license|only)\b"
    r"|\b(?:requires?|need(?:s)?)\s+(?:an?\s+)?(?:api[\s_-]?key|paid|credit|subscription)\b"
    r"|\b(?:credit(?:s)?\s+(?:required|pack|cost|consume|balance)|subscription\s+(?:required|plan|fee))\b"
    r"|(?:需要|须自备|依赖|配置)[^\n]{0,18}(?:api\s*key|付费|充值|积分|订阅|额度)"
    r"|付费\s*(?:api|接口|套餐|订阅|会员|额度|积分))",
    re.I,
)
_README_NONCOMMERCIAL_WEIGHT_RE = re.compile(
    r"(?:\bcc[-_\s]?by[-_\s]?nc(?:[-_\s]?(?:sa|nd))?(?:[-_\s]?[0-9.]+)?\b"
    r"|\bnon[-_\s]?commercial(?:\s+(?:only|use|license|weights?|model))?\b"
    r"|\b(?:research[\s_-]?only|academic[\s_-]?only)\b"
    r"|(?:模型权重|权重文件|预训练权重|素材)[^\n]{0,20}(?:非商用|禁止商用|仅限研究|仅供学术)"
    r"|(?:非商用|禁止商业使用|禁止用于商业用途|仅供学习研究))",
    re.I,
)

# Windows 绿色包 / 安装包资产探测
_WIN_DIRECT_EXT_RE = re.compile(r"\.(?:exe|msi)$", re.I)
_WIN_ARCHIVE_EXT_RE = re.compile(r"\.(?:zip|7z)$", re.I)
_WIN_NAME_HINT_RE = re.compile(r"(?:win(?:32|64|dows)?|portable|x64|amd64|x86_64|setup)", re.I)
_NON_WIN_OS_RE = re.compile(r"(?:linux|darwin|macos|osx|ubuntu|debian|android|ios|appimage|\.dmg|\.deb|\.rpm|\.apk)", re.I)

# 公众号反爬风控词（补充 _WX_BLOCK）
_WX_ANTI_BOT_HINTS = (
    *_WX_BLOCK,
    "访问过于频繁",
    "去验证",
    "请在微信客户端打开链接",
)

# 5 类文章干货卡映射
ARTICLE_CARD_TYPES: dict[str, str] = {
    "tutorial_workflow": "教程与工作流",
    "resource_roundup": "资源与工具合集",
    "tool_review": "工具评测与对比",
    "industry_insight": "行业观察与洞察",
    "case_study": "实战案例与复盘",
}

# 精品网站 8 类细分
SITE_CATEGORY_LABELS: dict[str, str] = {
    "pan_search": "网盘聚合搜索站",
    "tg_channel": "Telegram 资源频道",
    "ai_tool": "AI 工具与模型平台",
    "dev_tool": "开发与效率工具",
    "tech_community": "技术社区与专栏",
    "resource_nav": "资源导航与合集站",
    "doc_tutorial": "在线文档与教程",
    "media_portal": "视频与综合资讯站",
}

_AI_TOOL_KW = (
    "huggingface", "civitai", "modelscope", "liblib", "replicate", "fal.ai", "runway",
    "midjourney", "suno", "udio", "kling", "jimeng", "hailuo", "vidu", "luma", "cursor",
    "windsurf", "dify", "coze", "ollama", "lmstudio", "comfy", "openai", "claude", "gemini",
    "deepseek", "perplexity", "kimi", "qwen", "notebooklm", "ai ", "llm", "agent", "prompt",
    "大模型", "生图", "绘画", "工作流", "智能体", "模型",
)
_DEV_TOOL_KW = (
    "vercel", "cloudflare", "supabase", "railway", "figma", "canva", "excalidraw", "mermaid",
    "n8n", "zapier", "make.com", "replit", "bolt.new", "v0.dev", "lovable", "postman",
    "api", "sdk", "cli", "tool", "在线工具", "效率工具", "部署", "开源工具", "saas",
)
_NAV_KW = ("导航", "合集", "工具箱", "资源站", "目录", "导航站", "awesome", "directory", "hub", "收录")
_PAN_SEARCH_KW = ("搜盘", "网盘搜索", "夸克搜", "阿里盘搜", "百度盘搜", "盘搜", "pansearch", "pansou", "yiso", "hunhepan")
_DOC_TUTORIAL_KW = ("教程", "指南", "手册", "文档", "电子书", "课程", "docs", "tutorial", "guide", "handbook", "wiki")

# 2-hop 优先级排序权重（越高越优先保留）
_HOP_PRIORITY: dict[str, int] = {
    "netdisk": 100,
    "github": 80,
    "pan_search": 70,
    "tg_channel": 65,
    "tool_site": 60,
    "tech_site": 50,
    "doc": 45,
    "x": 40,
    "wechat_article": 35,
    "video": 30,
    "web": 20,
}

# 过滤公众号模板自带的无关微信静态/官方页链
_WECHAT_SELF_NOISE_PATHS = ("/mp/homepage", "/mp/profile_ext", "/mp/qrcode", "/s/error")

# 零 LLM 聊天噪声标题清洗规则
_CHAT_PREFIX_RE = re.compile(
    r"^(?:\s*(?:(?:\[|【)(?:链接|转发|引用|分享|网页|小程序|资源|推荐)(?:\]|】)|"
    r"(?:链接|网址|地址|分享|推荐|转|转发|来源|附|下载|原链|直达)\s*[:：]|"
    r"RT\s*@[\w.-]+\s*[:：]?|@[^\s:：]{1,24}\s+|\d+[.、)）]\s*))+" ,
    re.I,
)
_INLINE_URL_RE = re.compile(r"https?://\S+", re.I)
_INLINE_QUARK_TOK_RE = re.compile(r"/~[A-Za-z0-9]{6,24}~:/?")
_TRAILING_CODE_NOISE_RE = re.compile(
    r"(?:[\s，,。；;|｜]*(?:提取码|访问码|密码|分享码|口令|pwd|code)\s*[:：=＝]?\s*[A-Za-z0-9]{3,10})\s*$",
    re.I,
)
_WEAK_CHAT_OPENER_RE = re.compile(
    r"^(?:大家看下|刚看到的|分享一个|发个链接|推荐一个|转一个|看下这个|点这里|点击查看|戳这里)[!！。.~～\s]*$",
    re.I,
)
_NETDISK_PROV_LABELS: dict[str, str] = {
    "quark": "夸克网盘",
    "baidu": "百度网盘",
    "uc": "UC 网盘",
    "xunlei": "迅雷云盘",
    "aliyun": "阿里云盘",
    "alipan": "阿里云盘",
    "caiyun": "移动云盘",
    "123pan": "123 云盘",
    "lanzou": "蓝奏云",
    "tianyi": "天翼云盘",
    "115": "115 网盘",
    "google_drive": "Google Drive",
    "guangya": "光鸭云盘",
    "wukong": "悟空网盘",
    "pikpak": "PikPak",
    "other_netdisk": "网盘",
}


def clean_noisy_title(raw_title: str, *, host: str = "", norm_url: str = "") -> str:
    """纯规则清理原始聊天截断噪声标题（剥离前缀、裸 URL、口令与提取码尾巴）。"""
    t = " ".join(str(raw_title or "").replace("\r", " ").replace("\n", " ").split()).strip()
    if not t:
        return ""
    t = _INLINE_URL_RE.sub(" ", t)
    t = _INLINE_QUARK_TOK_RE.sub(" ", t)
    t = _CHAT_PREFIX_RE.sub("", t).strip()
    t = _TRAILING_CODE_NOISE_RE.sub("", t).strip()
    t = re.sub(r"[\s|｜\-—:：/]+$", "", t).strip()
    t = re.sub(r"^[\s|｜\-—:：/]+", "", t).strip()
    t = " ".join(t.split()).strip()
    if t and (t.endswith("...") or t.endswith("…")):
        trimmed = t.rstrip(".…").strip()
        if len(trimmed) >= 6:
            t = trimmed
    if not t or _WEAK_CHAT_OPENER_RE.match(t):
        return ""
    if _is_placeholder_title(t, host, norm_url):
        return ""
    return t[:120]


def _is_weak_or_noisy_title(title: str, *, host: str = "", norm_url: str = "") -> bool:
    """判断现有标题是否为占位标题、聊天截断噪声、含裸 URL 或过短标题。"""
    t = (title or "").strip()
    if not t or len(t) < 2:
        return True
    if _is_placeholder_title(t, host, norm_url):
        return True
    if _INLINE_URL_RE.search(t) or _INLINE_QUARK_TOK_RE.search(t):
        return True
    if _CHAT_PREFIX_RE.match(t) or _WEAK_CHAT_OPENER_RE.match(t):
        return True
    if t.endswith("...") or t.endswith("…"):
        return True
    if t in _LOGIN_TITLES:
        return True
    return False


# ---------------------------------------------------------------- 版权严控与来源声明

def classify_github_license(
    spdx: str | None,
    *,
    rate_limited: bool = False,
    readme_text: str = "",
) -> dict[str, Any]:
    """GitHub 3 色 + 灰态版权严控灯判定，叠加 README 付费 API / 非商用模型权重隐雷扫描。

    返回：
    ``{
        "license_spdx": str | None,
        "license_grade": "green" | "yellow" | "red" | "pending_verify",
        "commercial_fit": "green" | "review" | "blocked",
        "warnings": list[str],
        "requires_source_bundle": bool,
    }``
    """
    raw = str(spdx or "").strip()
    upper = raw.upper()
    warnings: list[str] = []

    # 1. 限流未能取得协议 → 标灰态 pending_verify（绝不误杀红灯）
    if rate_limited and (not upper or upper == "NONE"):
        return {
            "license_spdx": None,
            "license_grade": "pending_verify",
            "commercial_fit": "review",
            "warnings": ["GitHub API 触发限流，暂未获取协议信息，已标为待核验（pending_verify）"],
            "requires_source_bundle": False,
        }

    # 2. 扫描 README 隐雷
    readme = str(readme_text or "")
    readme_warnings: list[str] = []
    if readme:
        if _README_PAID_API_RE.search(readme):
            readme_warnings.append("README 提示依赖外部付费 API Key / 订阅 / 积分额度，商业打包前须人工核验成本与条款")
        if _README_NONCOMMERCIAL_WEIGHT_RE.search(readme):
            readme_warnings.append("README 含非商用（CC-BY-NC / Non-Commercial / Research-Only）模型权重或素材限制，禁止直接商业打包")

    # 3. 无协议 / None
    if not upper or upper == "NONE":
        return {
            "license_spdx": None,
            "license_grade": "red",
            "commercial_fit": "blocked",
            "warnings": ["仓库未声明开源协议（默认保留所有权利），禁止商业使用与再分发", *readme_warnings],
            "requires_source_bundle": False,
        }

    # 4. 绿灯宽松协议
    if upper in GREEN_SPDX:
        canonical = GREEN_SPDX[upper]
        commercial_fit = "review" if readme_warnings else "green"
        return {
            "license_spdx": canonical,
            "license_grade": "green",
            "commercial_fit": commercial_fit,
            "warnings": readme_warnings,
            "requires_source_bundle": False,
        }

    # 5. 黄灯 Copyleft（传染性 / 强源码披露）：硬禁商业收费整合包，须附完整源码
    if upper in YELLOW_SPDX:
        canonical = YELLOW_SPDX[upper]
        warnings.append(
            f"{canonical} 属于传染性开源协议（Copyleft）：严禁闭源或商业收费整合包分发，分发产物必须同步附带对应完整源代码与协议文本"
        )
        warnings.extend(readme_warnings)
        return {
            "license_spdx": canonical,
            "license_grade": "yellow",
            "commercial_fit": "blocked",
            "warnings": warnings,
            "requires_source_bundle": True,
        }

    # 6. 红灯（CC-BY-NC* / BUSL* / Elastic* / SSPL* / Commons-Clause / PolyForm-Noncommercial / NOASSERTION / 未知）
    is_known_red = any(upper.startswith(p) for p in _RED_SPDX_PREFIXES)
    if upper == "NOASSERTION":
        warnings.append("协议标识为 NOASSERTION（自定义或混合条款，无法自动核验），默认按红灯拦截禁止商业分发")
    elif is_known_red:
        warnings.append(f"协议 {raw} 属于非商用或受限源可用条款，严禁商业打包与二次分发")
    else:
        warnings.append(f"协议 {raw} 未列入绿灯商业白名单，按安全默认（Fail-Closed）标红灯拦截")
    warnings.extend(readme_warnings)
    return {
        "license_spdx": raw,
        "license_grade": "red",
        "commercial_fit": "blocked",
        "warnings": warnings,
        "requires_source_bundle": False,
    }


def _extract_meta(link: dict[str, Any]) -> dict[str, Any]:
    raw = link.get("meta")
    if isinstance(raw, dict):
        return dict(raw)
    mj = link.get("meta_json")
    if isinstance(mj, str) and mj.strip():
        loaded = jload(mj, {})
        if isinstance(loaded, dict):
            return loaded
    return {}


def build_license_notice_txt(link: dict[str, Any]) -> str:
    """一键生成开源规范 `来源声明.txt`（含原作者/原仓 URL、SPDX 协议、防商标侵权免责及黄灯附源码提示）。"""
    meta = _extract_meta(link)
    url = str(link.get("final_url") or link.get("norm_url") or link.get("url") or "").strip()
    repo_tuple = github_repo(url) if url else None
    owner = str(meta.get("owner") or (repo_tuple[0] if repo_tuple else "") or "原项目作者").strip()
    repo_name = str(meta.get("repo") or (repo_tuple[1] if repo_tuple else "") or "").strip()
    full_name = str(meta.get("full_name") or (f"{owner}/{repo_name}" if repo_name else "")).strip()
    title = str(link.get("title") or full_name or url or "未命名开源项目").strip()

    spdx = str(link.get("license_spdx") or meta.get("license") or "未声明 / 待核验").strip()
    grade = str(link.get("license_grade") or "unknown").strip().lower()
    cfit = str(link.get("commercial_fit") or "unknown").strip().lower()
    grade_labels = {
        "green": "绿灯（宽松开源协议）",
        "yellow": "黄灯（Copyleft 传染性开源协议）",
        "red": "红灯（非商用 / 受限 / 未声明协议）",
        "pending_verify": "灰态待核验（API 限流未取得协议）",
        "unknown": "未核验",
    }
    fit_labels = {
        "green": "可合规整理分发（须保留声明与协议）",
        "review": "需人工复核 README 条款或依赖成本",
        "blocked": "禁止商业整合包分发",
        "unknown": "待评估",
    }

    warnings: list[str] = []
    for k in ("readme_warnings", "license_warnings", "warnings"):
        val = meta.get(k)
        if isinstance(val, list):
            for w in val:
                ws = str(w or "").strip()
                if ws and ws not in warnings:
                    warnings.append(ws)

    requires_source = bool(meta.get("requires_source_bundle")) or grade == "yellow"
    lines = [
        "================================================================",
        "开源项目来源与合规使用声明（来源声明.txt）",
        "================================================================",
        f"项目名称：{title}",
        f"原作者 / 组织：{owner}",
        f"原始仓库地址：{url or '（未提供）'}",
        f"开源协议（SPDX）：{spdx}",
        f"版权评估等级：{grade_labels.get(grade, grade)}",
        f"分发适配建议：{fit_labels.get(cfit, cfit)}",
        "",
        "【归属与防商标侵权免责声明】",
        "1. 本资料包/清单仅系对公开开源仓库的代整理与索引汇总，属于开源代整理、非官方出品。",
        "2. 项目原始源代码、文档、名称与商标权益均归原作者及原仓库权利人所有，与原项目官方无任何隶属、授权或背书关系。",
        "3. 二次使用、修改或再分发时，请务必保留原作者版权声明、原仓库链接及完整的开源协议（LICENSE）文本。",
    ]

    if requires_source:
        lines.extend([
            "",
            "【黄灯 Copyleft 协议附源码特别提示】",
            f"本项目采用 {spdx} 等传染性/源码披露类开源协议（requires_source_bundle=true）：",
            "- 若对外分发编译产物、安装包或打包镜像，必须同步附带对应版本的完整源代码、修改说明与完整协议副本；",
            "- 严禁以闭源形式封装或纳入商业收费整合包分发。",
        ])

    if grade == "red":
        lines.extend([
            "",
            "【红灯协议阻断提示】",
            "本项目未采用宽松商业开源协议（或未声明协议 / 含非商用限制），仅限个人学习参考，严禁商业使用或再分发。",
        ])

    if warnings:
        lines.extend(["", "【附加风险与隐雷提示】"])
        for idx, w in enumerate(warnings, start=1):
            lines.append(f"{idx}. {w}")

    lines.extend([
        "",
        f"声明生成时间：{iso(now()) or ''}",
    ])
    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------- 轻量 HTTP 适配层

@dataclass
class _HttpResp:
    status: int
    url: str
    headers: dict[str, str]
    content: bytes
    truncated: bool = False
    _text_override: str | None = None

    @property
    def content_type(self) -> str:
        for k, v in self.headers.items():
            if k.lower() == "content-type":
                return v.split(";", 1)[0].strip().lower()
        return ""

    def text(self) -> str:
        if self._text_override is not None:
            return self._text_override
        try:
            return self.content.decode("utf-8")
        except UnicodeDecodeError:
            return self.content.decode("gb18030", errors="replace")

    def json(self) -> Any:
        try:
            return json.loads(self.text())
        except ValueError:
            return None


def _coerce_resp(raw: Any, fallback_url: str) -> _HttpResp:
    if isinstance(raw, _HttpResp):
        return raw
    status = int(getattr(raw, "status", None) if getattr(raw, "status", None) is not None else getattr(raw, "status_code", 200))
    try:
        raw_url = getattr(raw, "url", None)
    except RuntimeError:
        raw_url = None
    final_url = str(raw_url or fallback_url)
    raw_hdrs = getattr(raw, "headers", None) or {}
    headers = {str(k): str(v) for k, v in dict(raw_hdrs).items()}
    truncated = bool(getattr(raw, "truncated", False))
    content = getattr(raw, "content", None)
    text_override: str | None = None
    if isinstance(content, (bytes, bytearray)):
        body_bytes = bytes(content)
    elif isinstance(content, str):
        body_bytes = content.encode("utf-8")
        text_override = content
    else:
        raw_text = getattr(raw, "text", None)
        if callable(raw_text):
            text_override = str(raw_text())
            body_bytes = text_override.encode("utf-8")
        elif isinstance(raw_text, str):
            text_override = raw_text
            body_bytes = raw_text.encode("utf-8")
        else:
            body_bytes = b""
    return _HttpResp(
        status=status,
        url=final_url,
        headers=headers,
        content=body_bytes,
        truncated=truncated,
        _text_override=text_override,
    )


async def _http_get(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
    max_bytes: int = 2 * 1024 * 1024,
    http_client: Any = None,
) -> _HttpResp:
    hdrs = dict(headers or {})
    if http_client is None:
        resp = await safe_get(url, headers=hdrs, timeout=timeout, max_bytes=max_bytes)
        return _HttpResp(
            status=resp.status,
            url=resp.url,
            headers={str(k): str(v) for k, v in resp.headers.items()},
            content=resp.content,
            truncated=resp.truncated,
            _text_override=None,
        )

    # 即使在 mock http_client 下依然执行静态 URL 安全检查（仅允许 http/https 与 80/443 且禁私网/回环）
    check_url_static(url)

    if isinstance(http_client, httpx.AsyncBaseTransport):
        async with httpx.AsyncClient(
            transport=http_client,
            timeout=httpx.Timeout(timeout),
            follow_redirects=False,
            trust_env=False,
        ) as client:
            raw = await client.get(url, headers=hdrs)
            return _coerce_resp(raw, url)

    if hasattr(http_client, "get") and callable(http_client.get):
        get_fn = http_client.get
        sig = inspect.signature(get_fn)
        params = sig.parameters
        accepts_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        kw: dict[str, Any] = {}
        if accepts_varkw or "headers" in params:
            kw["headers"] = hdrs
        if accepts_varkw or "timeout" in params:
            kw["timeout"] = timeout
        res = get_fn(url, **kw)
        if inspect.isawaitable(res):
            res = await res
        return _coerce_resp(res, url)

    if callable(http_client):
        sig = inspect.signature(http_client)
        params = sig.parameters
        accepts_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        kw = {}
        if accepts_varkw or "headers" in params:
            kw["headers"] = hdrs
        if accepts_varkw or "timeout" in params:
            kw["timeout"] = timeout
        res = http_client(url, **kw)
        if inspect.isawaitable(res):
            res = await res
        return _coerce_resp(res, url)

    raise TypeError(f"不支持的 http_client 类型：{type(http_client).__name__}")


# ---------------------------------------------------------------- 配置与状态持久化辅助

def _enrich_cfg(cfg: Any, key: str, default: Any) -> Any:
    val = _cfg_get(cfg, f"link_enrich.{key}", None)
    if val is None and key == "max_ai_items_per_day":
        val = _cfg_get(cfg, "link_vault.ai_daily_max_items", None)
    elif val is None and key == "max_tokens_per_day":
        val = _cfg_get(cfg, "link_vault.ai_daily_max_tokens", None)
    if val is None and isinstance(cfg, dict):
        val = cfg.get(key, None)
    return default if val is None else val


def _github_token(cfg: Any) -> str:
    for path in ("research.github_token", "github_token"):
        v = _cfg_secret(cfg, path, None)
        if isinstance(v, str) and v.strip():
            return v.strip()
        v2 = _cfg_get(cfg, path, None)
        if isinstance(v2, str) and v2.strip():
            return v2.strip()
    return ""


def _config_dir_of(cfg: Any) -> Path | None:
    paths = getattr(cfg, "paths", None)
    if paths is not None and hasattr(paths, "config"):
        return Path(paths.config)
    return None


def _today_str(store: Any) -> str:
    tz = getattr(store, "tz", "Asia/Shanghai") or "Asia/Shanghai"
    return (iso(now(tz), tz) or "")[:10]


def _check_and_consume_github_bucket(store: Any, cfg: Any, *, has_token: bool) -> tuple[bool, int]:
    limit = int(
        _enrich_cfg(
            cfg,
            "github_rpm_with_token" if has_token else "github_rpm_no_token",
            DEFAULT_GITHUB_RPM_WITH_TOKEN if has_token else DEFAULT_GITHUB_RPM_NO_TOKEN,
        )
    )
    limit = max(1, limit)
    now_ts = time.time()
    state = store.kv_get(KV_GITHUB_BUCKET, None)
    if not isinstance(state, dict) or (now_ts - float(state.get("window_start") or 0.0)) >= 3600.0:
        state = {"window_start": now_ts, "count": 0}
    count = int(state.get("count") or 0)
    if count >= limit:
        return False, limit
    state["count"] = count + 1
    store.kv_set(KV_GITHUB_BUCKET, state)
    return True, limit


def _get_wechat_breaker(store: Any) -> dict[str, Any] | None:
    st = store.kv_get(KV_WECHAT_BREAKER, None)
    if not isinstance(st, dict):
        return None
    until_ts = float(st.get("until_ts") or 0.0)
    if until_ts > time.time():
        return st
    return None


def _trip_wechat_breaker(store: Any, cfg: Any, reason: str) -> dict[str, Any]:
    hours = max(1.0, float(_enrich_cfg(cfg, "wechat_cooldown_hours", DEFAULT_WECHAT_COOLDOWN_HOURS)))
    until_ts = time.time() + hours * 3600.0
    tz = getattr(store, "tz", "Asia/Shanghai") or "Asia/Shanghai"
    until_iso = iso(now(tz) + timedelta(hours=hours), tz) or ""
    payload = {"until_ts": until_ts, "until": until_iso, "reason": reason}
    store.kv_set(KV_WECHAT_BREAKER, payload)
    return payload


def _get_wechat_daily_count(store: Any) -> int:
    day = _today_str(store)
    st = store.kv_get(KV_WECHAT_DAILY, None)
    if isinstance(st, dict) and st.get("day") == day:
        return int(st.get("count") or 0)
    return 0


def _incr_wechat_daily_count(store: Any) -> int:
    day = _today_str(store)
    cur = _get_wechat_daily_count(store) + 1
    store.kv_set(KV_WECHAT_DAILY, {"day": day, "count": cur})
    return cur


def _get_ai_daily_budget(store: Any) -> dict[str, Any]:
    day = _today_str(store)
    st = store.kv_get(KV_AI_BUDGET, None)
    if isinstance(st, dict) and st.get("day") == day:
        return {"day": day, "items": int(st.get("items") or 0), "tokens": int(st.get("tokens") or 0)}
    return {"day": day, "items": 0, "tokens": 0}


def _record_ai_daily_budget(store: Any, *, items_delta: int, tokens_delta: int) -> dict[str, Any]:
    cur = _get_ai_daily_budget(store)
    cur["items"] = int(cur["items"]) + max(0, int(items_delta))
    cur["tokens"] = int(cur["tokens"]) + max(0, int(tokens_delta))
    store.kv_set(KV_AI_BUDGET, cur)
    return cur


# ---------------------------------------------------------------- 涉密物理禁网守卫

def _check_link_public_strict(store: Any, link_id: int) -> tuple[dict[str, Any] | None, str | None]:
    """严格基于实时 ``NOT_CONFIDENTIAL_SQL`` 校验链接是否绝对公开。

    返回 ``(link_dict, None)`` 或 ``(None, "confidential_blocked" | "not_found")``。
    """
    exists = store.db.query_one("SELECT id, parent_link_id FROM extracted_links WHERE id=?", (int(link_id),))
    if exists is None:
        return None, "not_found"

    # 1. 自身必须通过 NOT_CONFIDENTIAL_SQL
    safe_row = store.db.query_one(
        f"SELECT l.id FROM extracted_links l WHERE l.id = ? AND ({NOT_CONFIDENTIAL_SQL})",
        (int(link_id),),
    )
    if safe_row is None:
        return None, "confidential_blocked"

    # 2. 若有父链，父链同样必须通过 NOT_CONFIDENTIAL_SQL
    pid = exists.get("parent_link_id")
    if pid is not None:
        parent_safe = store.db.query_one(
            f"SELECT l.id FROM extracted_links l WHERE l.id = ? AND ({NOT_CONFIDENTIAL_SQL})",
            (int(pid),),
        )
        if parent_safe is None:
            return None, "confidential_blocked"

    link = store.get_link(int(link_id), public_only=True)
    if link is None:
        return None, "confidential_blocked"
    return link, None


# ---------------------------------------------------------------- 写回更新辅助

def _update_enriched_link(
    store: Any,
    link_id: int,
    *,
    title: str | None = None,
    summary_cn: str | None = None,
    final_url: str | None = None,
    kind: str | None = None,
    sub_kind: str | None = None,
    meta_patch: dict[str, Any] | None = None,
    license_spdx: str | None = None,
    license_grade: str | None = None,
    release_readiness: str | None = None,
    commercial_fit: str | None = None,
    enrich_status: str | None = None,
    enrich_tier: int | None = None,
    retry_count: int | None = None,
    next_retry_at: str | None = None,
    clear_next_retry: bool = False,
) -> dict[str, Any] | None:
    """安全更新 extracted_links 增强字段（合并 meta_json，保留非占位真标题）。"""
    with store.db.tx():
        row = store.db.query_one("SELECT * FROM extracted_links WHERE id=?", (int(link_id),))
        if row is None:
            return None

        raw_old_title = str(row.get("title") or "")
        row_host = str(row.get("host") or "")
        row_nurl = str(row.get("norm_url") or "")
        new_title = raw_old_title
        if title:
            cand_title = str(title).strip()
            if cand_title and cand_title not in _LOGIN_TITLES:
                if _is_weak_or_noisy_title(new_title, host=row_host, norm_url=row_nurl):
                    new_title = cand_title
                else:
                    new_title = _pick_better_title(
                        new_title,
                        cand_title,
                        host=row_host,
                        norm_url=row_nurl,
                    )
                    # 若原标题为纯仓库/默认标题而新标题更具体（如公众号标题），直接采纳新非占位标题
                    if new_title == raw_old_title and str(row.get("kind") or "") in (
                        "wechat_article", "x", "web", "tool_site", "tech_site",
                        "pan_search", "tg_channel", "doc", "video", "netdisk",
                    ):
                        if len(cand_title) >= 4 and not _is_placeholder_title(cand_title, row_host, row_nurl):
                            new_title = cand_title
        elif _is_weak_or_noisy_title(new_title, host=row_host, norm_url=row_nurl):
            cleaned_self = clean_noisy_title(new_title, host=row_host, norm_url=row_nurl)
            if cleaned_self:
                new_title = cleaned_self

        new_summary = str(row.get("summary_cn") or "")
        if summary_cn is not None and str(summary_cn).strip():
            new_summary = str(summary_cn).strip()

        new_final = str(final_url).strip() if final_url else row.get("final_url")
        new_kind = str(kind).strip() if kind else str(row.get("kind") or "web")
        new_sub = str(sub_kind).strip() if sub_kind else row.get("sub_kind")

        old_meta = jload(row.get("meta_json"), {})
        if not isinstance(old_meta, dict):
            old_meta = {}
        if meta_patch:
            for k, v in meta_patch.items():
                if v is not None:
                    old_meta[k] = v

        new_spdx = license_spdx if license_spdx is not None else row.get("license_spdx")
        new_grade = license_grade if license_grade is not None else str(row.get("license_grade") or "unknown")
        new_ready = release_readiness if release_readiness is not None else str(row.get("release_readiness") or "unknown")
        new_cfit = commercial_fit if commercial_fit is not None else str(row.get("commercial_fit") or "unknown")
        new_status = enrich_status if enrich_status is not None else str(row.get("enrich_status") or "pending")
        new_tier = max(int(row.get("enrich_tier") or 0), int(enrich_tier)) if enrich_tier is not None else int(row.get("enrich_tier") or 0)
        new_retry = int(retry_count) if retry_count is not None else int(row.get("retry_count") or 0)
        new_next_retry = None if clear_next_retry else (next_retry_at if next_retry_at is not None else row.get("next_retry_at"))

        store.db.execute(
            "UPDATE extracted_links SET "
            "title=?, summary_cn=?, final_url=?, kind=?, sub_kind=?, meta_json=?, "
            "license_spdx=?, license_grade=?, release_readiness=?, commercial_fit=?, "
            "enrich_status=?, enrich_tier=?, retry_count=?, next_retry_at=? "
            "WHERE id=?",
            (
                new_title,
                new_summary,
                new_final,
                new_kind,
                new_sub,
                jdump(old_meta),
                new_spdx,
                new_grade,
                new_ready,
                new_cfit,
                new_status,
                new_tier,
                new_retry,
                new_next_retry,
                int(link_id),
            ),
        )
    return store.get_link(int(link_id), public_only=True)


# ---------------------------------------------------------------- ¥0 纯规则 2-hop 挖链

def _pick_parent_public_mention(store: Any, parent_id: int) -> dict[str, Any]:
    """选取父链的公开非涉密来源群信息，用于 2-hop 子链溯源（优先 export_safe=1 群）。"""
    rows = store.db.query(
        "SELECT lm.group_key, COALESCE(NULLIF(g.alias, ''), NULLIF(g.name, ''), lm.group_name) AS group_name, "
        "lm.platform, lm.sender_masked, lm.sent_at, COALESCE(g.export_safe, 0) AS export_safe "
        "FROM link_mentions lm LEFT JOIN groups g ON g.key = lm.group_key "
        "WHERE lm.link_id=? AND lm.confidential=0 AND COALESCE(g.confidential, 0)=0 "
        "ORDER BY COALESCE(g.export_safe, 0) DESC, lm.sent_at DESC, lm.id DESC LIMIT 1",
        (int(parent_id),),
    )
    if rows:
        return dict(rows[0])
    return {
        "group_key": "",
        "group_name": "",
        "platform": "",
        "sender_masked": "",
        "sent_at": store.now_iso(),
    }


def _extract_2hop_children(
    store: Any,
    cfg: Any,
    parent_link: dict[str, Any],
    *,
    body_text: str,
    anchor_urls: list[str] | None = None,
) -> list[int]:
    """¥0 纯规则 2-hop 深挖：从正文与全量锚点提取网盘/提取码/口令/GitHub/精品站，硬封顶 hop_depth <= 1。"""
    max_hop = min(1, max(0, int(_enrich_cfg(cfg, "max_hop_depth", DEFAULT_MAX_HOP_DEPTH))))
    parent_hop = int(parent_link.get("hop_depth") or 0)
    if parent_hop >= max_hop or max_hop < 1:
        return []

    parent_id = int(parent_link["id"])
    parent_norm = _call_canonicalize_url(str(parent_link.get("norm_url") or ""))
    parent_hash = url_hash(parent_norm) if parent_norm else ""
    tracks_cfg = load_tracks_config(_config_dir_of(cfg))
    src = _pick_parent_public_mention(store, parent_id)
    sfield = f"enrich_2hop:{parent_id}"

    # 合并正文 URL 与锚点 URL（锚点优先保留，防止被截断）
    raw_urls: list[str] = []
    seen_norm: set[str] = set()
    for cand in [*(anchor_urls or []), *_call_extract_urls(body_text or "")]:
        u = str(cand or "").strip()
        if not u or _is_ignored_or_truncated_url(u):
            continue
        cu = _call_canonicalize_url(u)
        if not cu:
            continue
        if parent_hash and url_hash(cu) == parent_hash:
            continue
        # 过滤微信模板自带功能页与噪音类链接
        try:
            sp = urlsplit(cu)
            if (sp.hostname or "").lower() == "mp.weixin.qq.com" and any((sp.path or "").startswith(p) for p in _WECHAT_SELF_NOISE_PATHS):
                continue
        except ValueError:
            continue
        kind, _sub = _call_classify_link_v2(cu)
        if kind in ("noise", "other"):
            continue
        if cu not in seen_norm:
            seen_norm.add(cu)
            raw_urls.append(u)

    # 按价值优先级排序（网盘 > GitHub > 搜盘站/TG/工具站 > 其它）
    raw_urls.sort(key=lambda u: _HOP_PRIORITY.get(_call_classify_link_v2(_call_canonicalize_url(u))[0], 10), reverse=True)

    child_ids: list[int] = []
    context_blob = body_text or ""
    # 若仅存在唯一网盘锚点且该锚点来自隐藏属性/阅读原文（未出现在可见正文），允许从全文提取唯一明确提取码
    from bureau.pipeline.link_vault import _call_extract_passcode
    netdisk_urls = [u for u in raw_urls[:MAX_CHILDREN_PER_PARENT] if _call_classify_link_v2(_call_canonicalize_url(u))[0] == "netdisk"]
    global_explicit_code: str | None = None
    if len(netdisk_urls) == 1 and context_blob:
        g_code, g_conf = _call_extract_passcode(context_blob, strict_bare=False)
        if g_code and g_conf == "explicit":
            global_explicit_code = g_code

    for raw_u in raw_urls[:MAX_CHILDREN_PER_PARENT]:
        # 若 URL 来自锚点（如 msg_source_url）未直接出现在 Markdown 文本中，仍将全文作为提取码上下文
        in_body = raw_u in context_blob
        ctx_for_u = context_blob if in_body else f"{raw_u}\n{context_blob}"
        fallback_code = global_explicit_code if (not in_body and raw_u in netdisk_urls) else None
        lid, _lc, _mc, _kind, _hc = _upsert_url_record(
            store,
            raw_u,
            context_text=ctx_for_u,
            group_key=str(src.get("group_key") or ""),
            group_name=str(src.get("group_name") or ""),
            platform=str(src.get("platform") or ""),
            sender_masked=str(src.get("sender_masked") or ""),
            sent_at=str(src.get("sent_at") or store.now_iso()),
            source_field=sfield,
            confidential=0,
            tracks_cfg=tracks_cfg,
            explicit_code=fallback_code,
            parent_link_id=parent_id,
            hop_depth=1,
        )
        if lid != parent_id and lid not in child_ids:
            child_ids.append(lid)

    # 同步提取正文中的夸克 / 百度网盘中文口令
    for tok in _call_extract_share_tokens(context_blob):
        if len(child_ids) >= MAX_CHILDREN_PER_PARENT:
            break
        lid, _lc, _mc, _hc = _upsert_token_record(
            store,
            tok,
            context_text=context_blob,
            group_key=str(src.get("group_key") or ""),
            group_name=str(src.get("group_name") or ""),
            platform=str(src.get("platform") or ""),
            sender_masked=str(src.get("sender_masked") or ""),
            sent_at=str(src.get("sent_at") or store.now_iso()),
            source_field=sfield,
            confidential=0,
            tracks_cfg=tracks_cfg,
            parent_link_id=parent_id,
            hop_depth=1,
        )
        if lid != parent_id and lid not in child_ids:
            child_ids.append(lid)

    return child_ids


# ---------------------------------------------------------------- GitHub 分阶增强

def _detect_win_portable_assets(release_data: dict[str, Any]) -> list[dict[str, Any]]:
    assets = release_data.get("assets")
    if not isinstance(assets, list):
        return []
    matched: list[dict[str, Any]] = []
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "").strip()
        if not name:
            continue
        low = name.lower()
        is_direct = bool(_WIN_DIRECT_EXT_RE.search(low))
        is_win_archive = bool(_WIN_ARCHIVE_EXT_RE.search(low)) and bool(_WIN_NAME_HINT_RE.search(low)) and not bool(_NON_WIN_OS_RE.search(low))
        if is_direct or is_win_archive:
            matched.append({
                "name": name,
                "size": int(asset.get("size") or 0),
                "download_url": str(asset.get("browser_download_url") or ""),
            })
    return matched


async def _enrich_github_l1(
    store: Any,
    cfg: Any,
    link: dict[str, Any],
    *,
    http_client: Any = None,
) -> dict[str, Any]:
    link_id = int(link["id"])
    url = str(link.get("norm_url") or "")
    repo = github_repo(url)
    if not repo:
        updated = _update_enriched_link(store, link_id, enrich_status="done", enrich_tier=1)
        return {"ok": True, "item": updated, "warnings": [], "ai_candidate": None, "children_ids": []}

    owner, name = repo
    token = _github_token(cfg)
    has_token = bool(token)
    allowed, rpm_limit = _check_and_consume_github_bucket(store, cfg, has_token=has_token)
    if not allowed:
        lic = classify_github_license(link.get("license_spdx"), rate_limited=True)
        tz = getattr(store, "tz", "Asia/Shanghai") or "Asia/Shanghai"
        retry_at = iso(now(tz) + timedelta(hours=1), tz)
        updated = _update_enriched_link(
            store,
            link_id,
            license_grade=lic["license_grade"] if not link.get("license_spdx") else link.get("license_grade"),
            commercial_fit=lic["commercial_fit"] if not link.get("license_spdx") else link.get("commercial_fit"),
            meta_patch={"readme_warnings": lic["warnings"], "license_warnings": lic["warnings"], "rate_limit_bucket": rpm_limit},
            enrich_status="rate_limited",
            next_retry_at=retry_at,
        )
        return {
            "ok": False,
            "skipped": True,
            "reason": "github_rate_limited",
            "item": updated,
            "warnings": lic["warnings"],
            "ai_candidate": None,
            "children_ids": [],
        }

    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    api_url = GITHUB_API_REPO.format(owner=quote(owner, safe=""), repo=quote(name, safe=""))
    try:
        resp = await _http_get(api_url, headers=headers, http_client=http_client)
    except (UnsafeURLError, FetchError) as exc:
        updated = _update_enriched_link(
            store,
            link_id,
            meta_patch={"enrich_error": str(exc)},
            enrich_status="retry",
            retry_count=int(link.get("retry_count") or 0) + 1,
        )
        return {"ok": False, "skipped": False, "reason": str(exc), "item": updated, "warnings": [], "ai_candidate": None, "children_ids": []}

    if resp.status in (403, 429):
        lic = classify_github_license(link.get("license_spdx"), rate_limited=True)
        tz = getattr(store, "tz", "Asia/Shanghai") or "Asia/Shanghai"
        retry_at = iso(now(tz) + timedelta(hours=1), tz)
        updated = _update_enriched_link(
            store,
            link_id,
            license_grade=lic["license_grade"] if not link.get("license_spdx") else link.get("license_grade"),
            commercial_fit=lic["commercial_fit"] if not link.get("license_spdx") else link.get("commercial_fit"),
            meta_patch={"readme_warnings": lic["warnings"], "license_warnings": lic["warnings"], "http_status": resp.status},
            enrich_status="rate_limited",
            next_retry_at=retry_at,
        )
        return {
            "ok": False,
            "skipped": True,
            "reason": f"github_rate_limited_{resp.status}",
            "item": updated,
            "warnings": lic["warnings"],
            "ai_candidate": None,
            "children_ids": [],
        }

    if resp.status == 404:
        updated = _update_enriched_link(
            store,
            link_id,
            meta_patch={"enrich_error": "GitHub 仓库不存在或已私有化（404）"},
            enrich_status="not_found",
        )
        return {"ok": False, "skipped": False, "reason": "github_not_found", "item": updated, "warnings": [], "ai_candidate": None, "children_ids": []}

    data = resp.json()
    if resp.status != 200 or not isinstance(data, dict):
        updated = _update_enriched_link(
            store,
            link_id,
            meta_patch={"enrich_error": f"GitHub API 返回 HTTP {resp.status}"},
            enrich_status="retry",
            retry_count=int(link.get("retry_count") or 0) + 1,
        )
        return {"ok": False, "skipped": False, "reason": f"github_http_{resp.status}", "item": updated, "warnings": [], "ai_candidate": None, "children_ids": []}

    lic_obj = data.get("license")
    raw_spdx = lic_obj.get("spdx_id") if isinstance(lic_obj, dict) else None
    archived = bool(data.get("archived"))
    default_branch = str(data.get("default_branch") or "main").strip() or "main"
    full_name = str(data.get("full_name") or f"{owner}/{name}")
    desc = str(data.get("description") or "").strip()

    # 初评协议等级
    lic_eval = classify_github_license(raw_spdx, rate_limited=False)
    release_readiness = "archived" if archived else "skipped_non_green"
    has_win_release = False
    win_assets: list[dict[str, Any]] = []
    latest_tag = ""
    latest_release_url = ""
    readme_text = ""

    # 第 2 阶：仅对绿灯且非归档仓补查 /releases/latest 与 raw README 扫隐雷
    if lic_eval["license_grade"] == "green" and not archived:
        rel_url = GITHUB_API_RELEASE_LATEST.format(owner=quote(owner, safe=""), repo=quote(name, safe=""))
        try:
            rel_resp = await _http_get(rel_url, headers=headers, http_client=http_client)
            if rel_resp.status == 200:
                rel_data = rel_resp.json()
                if isinstance(rel_data, dict):
                    latest_tag = str(rel_data.get("tag_name") or "").strip()
                    latest_release_url = str(rel_data.get("html_url") or "").strip()
                    win_assets = _detect_win_portable_assets(rel_data)
                    has_win_release = bool(win_assets)
                    release_readiness = "win_portable" if has_win_release else "source_or_other"
            elif rel_resp.status == 404:
                release_readiness = "no_release"
            else:
                release_readiness = "unknown"
        except (UnsafeURLError, FetchError):
            release_readiness = "unknown"

        readme_url = GITHUB_RAW_README.format(
            owner=quote(owner, safe=""),
            repo=quote(name, safe=""),
            branch=quote(default_branch, safe=""),
        )
        try:
            rm_resp = await _http_get(readme_url, max_bytes=65536, http_client=http_client)
            if rm_resp.status == 200:
                readme_text = rm_resp.text()[:32768]
        except (UnsafeURLError, FetchError):
            readme_text = ""

        # 叠加 README 隐雷重评
        lic_eval = classify_github_license(raw_spdx, rate_limited=False, readme_text=readme_text)

    meta_patch: dict[str, Any] = {
        "owner": owner,
        "repo": name,
        "full_name": full_name,
        "stars": data.get("stargazers_count"),
        "forks": data.get("forks_count"),
        "language": data.get("language"),
        "topics": list(data.get("topics") or [])[:12],
        "archived": archived,
        "default_branch": default_branch,
        "pushed_at": data.get("pushed_at"),
        "updated_at": data.get("updated_at"),
        "homepage": data.get("homepage") or None,
        "has_win_release": has_win_release,
        "latest_release_tag": latest_tag or None,
        "latest_release_url": latest_release_url or None,
        "win_assets": win_assets[:8],
        "requires_source_bundle": lic_eval["requires_source_bundle"],
        "readme_warnings": list(lic_eval["warnings"]),
        "license_warnings": list(lic_eval["warnings"]),
        "raw_description": desc,
    }
    updated = _update_enriched_link(
        store,
        link_id,
        title=full_name,
        summary_cn=desc if not str(link.get("summary_cn") or "").strip() else None,
        final_url=str(data.get("html_url") or url),
        meta_patch=meta_patch,
        license_spdx=lic_eval["license_spdx"],
        license_grade=lic_eval["license_grade"],
        release_readiness=release_readiness,
        commercial_fit=lic_eval["commercial_fit"],
        enrich_status="done",
        enrich_tier=1,
        retry_count=0,
        clear_next_retry=True,
    )

    ai_candidate = None
    if lic_eval["license_grade"] == "green" and (desc or readme_text):
        ai_candidate = {
            "link_id": link_id,
            "kind": "github",
            "title": full_name,
            "url": url,
            "excerpt": f"Stars: {data.get('stargazers_count')}, 语言: {data.get('language')}\n简介: {desc}\nREADME摘录: {readme_text[:1200]}",
        }
    return {
        "ok": True,
        "skipped": False,
        "reason": None,
        "item": updated,
        "warnings": list(lic_eval["warnings"]),
        "ai_candidate": ai_candidate,
        "children_ids": [],
    }


# ---------------------------------------------------------------- 公众号增强 + 熔断 + 2-hop

def _is_within_recent_days(last_seen_at: str | None, days: int, tz: str) -> bool:
    if days <= 0 or not last_seen_at:
        return True
    dt = parse_iso(str(last_seen_at), tz)
    if dt is None:
        return True
    return dt >= (now(tz) - timedelta(days=days))


async def _enrich_wechat_l1(
    store: Any,
    cfg: Any,
    link: dict[str, Any],
    *,
    user_explicit: bool = False,
    http_client: Any = None,
    apply_jitter: bool = True,
) -> dict[str, Any]:
    link_id = int(link["id"])
    url = str(link.get("norm_url") or "")
    tz = getattr(store, "tz", "Asia/Shanghai") or "Asia/Shanghai"

    # 1. 24h 熔断器检查（绝不硬撞）
    breaker = _get_wechat_breaker(store)
    if breaker is not None:
        return {
            "ok": False,
            "skipped": True,
            "reason": "wechat_circuit_open",
            "item": link,
            "warnings": [f"公众号抓取处于 24h 熔断冷却期（截止 {breaker.get('until') or '稍后'}）：{breaker.get('reason') or ''}"],
            "ai_candidate": None,
            "children_ids": [],
        }

    # 2. 自动批量模式：近 7 天窗口 + ≤20 篇/日 硬上限
    if not user_explicit:
        recent_days = int(_enrich_cfg(cfg, "wechat_recent_days", DEFAULT_WECHAT_RECENT_DAYS))
        if not _is_within_recent_days(link.get("last_seen_at"), recent_days, tz):
            return {
                "ok": False,
                "skipped": True,
                "reason": "wechat_too_old",
                "item": link,
                "warnings": [],
                "ai_candidate": None,
                "children_ids": [],
            }
        max_per_day = max(0, int(_enrich_cfg(cfg, "wechat_max_per_day", DEFAULT_WECHAT_MAX_PER_DAY)))
        used_today = _get_wechat_daily_count(store)
        if used_today >= max_per_day:
            return {
                "ok": False,
                "skipped": True,
                "reason": "wechat_daily_limit",
                "item": link,
                "warnings": [f"公众号抓取已达今日上限（{used_today}/{max_per_day} 篇）"],
                "ai_candidate": None,
                "children_ids": [],
            }

    # 3. 10-20s 随机抖动（测试可通过 cfg 覆写为 0 加速）
    if apply_jitter:
        jmin = max(0.0, float(_enrich_cfg(cfg, "wechat_jitter_min_sec", DEFAULT_WECHAT_JITTER_MIN)))
        jmax = max(jmin, float(_enrich_cfg(cfg, "wechat_jitter_max_sec", DEFAULT_WECHAT_JITTER_MAX)))
        if jmax > 0.0:
            await asyncio.sleep(random.uniform(jmin, jmax))

    try:
        resp = await _http_get(url, max_bytes=4 * 1024 * 1024, http_client=http_client)
    except (UnsafeURLError, FetchError) as exc:
        updated = _update_enriched_link(
            store,
            link_id,
            meta_patch={"enrich_error": str(exc)},
            enrich_status="retry",
            retry_count=int(link.get("retry_count") or 0) + 1,
        )
        return {"ok": False, "skipped": False, "reason": str(exc), "item": updated, "warnings": [], "ai_candidate": None, "children_ids": []}

    page = resp.text()
    has_body = ('id="js_content"' in page) or ("id='js_content'" in page)
    hit_block = next((w for w in _WX_ANTI_BOT_HINTS if w in page), None)

    # 撞 _WX_BLOCK 或 HTTP 403/429 → 立即设 24h 熔断！
    if resp.status in (403, 429) or (not has_body and hit_block) or any(w in page for w in ("环境异常", "完成验证后即可继续访问", "访问过于频繁")):
        reason_text = hit_block or f"HTTP {resp.status}"
        brk = _trip_wechat_breaker(store, cfg, reason_text)
        updated = _update_enriched_link(
            store,
            link_id,
            meta_patch={"enrich_error": f"触发公众号反爬保护（{reason_text}），已熔断至 {brk['until']}"},
            enrich_status="rate_limited",
            next_retry_at=brk["until"],
        )
        return {
            "ok": False,
            "skipped": True,
            "reason": "wechat_blocked_circuit_opened",
            "item": updated,
            "warnings": [f"命中公众号风控（{reason_text}），已开启 24h 熔断保护"],
            "ai_candidate": None,
            "children_ids": [],
        }

    if resp.status >= 400:
        updated = _update_enriched_link(
            store,
            link_id,
            meta_patch={"enrich_error": f"公众号页面返回 HTTP {resp.status}"},
            enrich_status="failed",
        )
        return {"ok": False, "skipped": False, "reason": f"wechat_http_{resp.status}", "item": updated, "warnings": [], "ai_candidate": None, "children_ids": []}

    _incr_wechat_daily_count(store)

    doc = html_to_markdown(page, root_id="js_content")
    anchors = extract_all_anchors(page)
    source_url = str(doc.meta.get("wx:msg_source_url") or "").strip()
    if source_url and source_url not in anchors:
        anchors.append(source_url)

    title = (
        doc.meta.get("og:title")
        or doc.meta.get("twitter:title")
        or doc.meta.get("wx:msg_title")
        or doc.title
        or ""
    ).strip()
    account = (doc.meta.get("wx:nickname") or doc.meta.get("og:site_name") or "").strip()
    author = (doc.meta.get("og:article:author") or doc.meta.get("author") or doc.meta.get("wx:author") or "").strip()
    desc = (doc.meta.get("og:description") or doc.meta.get("description") or doc.meta.get("wx:msg_desc") or "").strip()

    # ¥0 纯规则 2-hop 挖链
    full_body_for_hop = f"{title}\n{desc}\n{doc.markdown}"
    children_ids = _extract_2hop_children(
        store,
        cfg,
        link,
        body_text=full_body_for_hop,
        anchor_urls=anchors,
    )

    meta_patch: dict[str, Any] = {
        "account": account or None,
        "author": author or account or None,
        "msg_source_url": source_url or None,
        "anchors_count": len(anchors),
        "children_discovered": len(children_ids),
        "body_excerpt": doc.markdown[:1200],
    }
    updated = _update_enriched_link(
        store,
        link_id,
        title=title or None,
        summary_cn=(desc or doc.markdown[:160]) if not str(link.get("summary_cn") or "").strip() else None,
        meta_patch=meta_patch,
        enrich_status="done",
        enrich_tier=2 if children_ids else 1,
        retry_count=0,
        clear_next_retry=True,
    )
    ai_candidate = {
        "link_id": link_id,
        "kind": "wechat_article",
        "title": title or str(link.get("title") or ""),
        "url": url,
        "excerpt": f"公众号：{account}\n标题：{title}\n摘要：{desc}\n正文：{doc.markdown[:1800]}",
    }
    return {
        "ok": True,
        "skipped": False,
        "reason": None,
        "item": updated,
        "warnings": [],
        "ai_candidate": ai_candidate,
        "children_ids": children_ids,
    }


# ---------------------------------------------------------------- X（Twitter）3 级回退 + 2-hop

def _collect_x_urls_and_text(payload: dict[str, Any], source: str) -> dict[str, Any] | None:
    """从 fxtwitter / vxtwitter / syndication 统一解析正文、展开链接、article 与 quote。"""
    if source == "fxtwitter":
        tweet = payload.get("tweet") or payload.get("status")
        if not isinstance(tweet, dict):
            return None
        author = tweet.get("author") if isinstance(tweet.get("author"), dict) else {}
        handle = str(author.get("screen_name") or "").strip()
        author_name = str(author.get("name") or "").strip()
        text = str(tweet.get("text") or "").strip()
        if not text and isinstance(tweet.get("raw_text"), dict):
            text = str(tweet["raw_text"].get("text") or "").strip()
        expanded_urls: list[str] = []
        raw_text = tweet.get("raw_text") if isinstance(tweet.get("raw_text"), dict) else {}
        for facet in raw_text.get("facets") or []:
            if isinstance(facet, dict):
                rep = str(facet.get("replacement") or facet.get("original") or "").strip()
                if rep.startswith(("http://", "https://")):
                    expanded_urls.append(rep)
        extra_parts: list[str] = []
        art = tweet.get("article")
        if isinstance(art, dict):
            for k in ("title", "preview_text", "text"):
                if art.get(k):
                    extra_parts.append(str(art[k]))
            content = art.get("content")
            if isinstance(content, dict):
                for blk in content.get("blocks") or []:
                    if isinstance(blk, dict) and blk.get("text"):
                        extra_parts.append(str(blk["text"]))
                emap = content.get("entityMap")
                if isinstance(emap, dict):
                    for ev in emap.values():
                        if isinstance(ev, dict):
                            u = (ev.get("data") or {}).get("url") if isinstance(ev.get("data"), dict) else None
                            if isinstance(u, str) and u.startswith(("http://", "https://")):
                                expanded_urls.append(u)
        quote_obj = tweet.get("quote")
        if isinstance(quote_obj, dict):
            qtext = str(quote_obj.get("text") or "").strip()
            if qtext:
                extra_parts.append(f"引用推文：{qtext}")
            qraw = quote_obj.get("raw_text") if isinstance(quote_obj.get("raw_text"), dict) else {}
            for facet in qraw.get("facets") or []:
                if isinstance(facet, dict):
                    rep = str(facet.get("replacement") or "").strip()
                    if rep.startswith(("http://", "https://")):
                        expanded_urls.append(rep)
        return {
            "source": source,
            "handle": handle,
            "author": author_name,
            "text": text,
            "full_text": "\n".join(p for p in [text, *extra_parts] if p),
            "expanded_urls": list(dict.fromkeys(expanded_urls)),
            "likes": tweet.get("likes"),
            "retweets": tweet.get("retweets") if tweet.get("retweets") is not None else tweet.get("reposts"),
            "replies": tweet.get("replies"),
            "views": tweet.get("views"),
            "created_at": tweet.get("created_at"),
        }

    if source == "vxtwitter":
        if not isinstance(payload, dict) or not (payload.get("text") or payload.get("tweetID") or payload.get("article")):
            return None
        text = str(payload.get("text") or "").strip()
        handle = str(payload.get("user_screen_name") or "").strip()
        author_name = str(payload.get("user_name") or "").strip()
        expanded_urls: list[str] = []
        extra_parts: list[str] = []
        qrt = payload.get("qrt")
        if isinstance(qrt, dict) and qrt.get("text"):
            extra_parts.append(f"引用推文：{qrt['text']}")
        art = payload.get("article")
        if isinstance(art, dict):
            for k in ("title", "preview_text", "text"):
                if art.get(k):
                    extra_parts.append(str(art[k]))
        for u in payload.get("urls") or []:
            if isinstance(u, str) and u.startswith(("http://", "https://")):
                expanded_urls.append(u)
            elif isinstance(u, dict):
                eu = str(u.get("expanded_url") or u.get("url") or "").strip()
                if eu.startswith(("http://", "https://")):
                    expanded_urls.append(eu)
        return {
            "source": source,
            "handle": handle,
            "author": author_name,
            "text": text,
            "full_text": "\n".join(p for p in [text, *extra_parts] if p),
            "expanded_urls": list(dict.fromkeys(expanded_urls)),
            "likes": payload.get("likes"),
            "retweets": payload.get("retweets"),
            "replies": payload.get("replies"),
            "views": None,
            "created_at": payload.get("date"),
        }

    # syndication
    if not isinstance(payload, dict) or not (payload.get("text") or payload.get("id_str")):
        return None
    user = payload.get("user") if isinstance(payload.get("user"), dict) else {}
    handle = str(user.get("screen_name") or "").strip()
    author_name = str(user.get("name") or "").strip()
    text = str(payload.get("text") or "").strip()
    expanded_urls = []
    entities = payload.get("entities") if isinstance(payload.get("entities"), dict) else {}
    for uobj in entities.get("urls") or []:
        if isinstance(uobj, dict):
            short_u = str(uobj.get("url") or "").strip()
            exp_u = str(uobj.get("expanded_url") or "").strip()
            if exp_u.startswith(("http://", "https://")):
                expanded_urls.append(exp_u)
                if short_u and short_u in text:
                    text = text.replace(short_u, exp_u)
    extra_parts = []
    qt = payload.get("quoted_tweet")
    if isinstance(qt, dict):
        qtext = str(qt.get("text") or "").strip()
        qent = qt.get("entities") if isinstance(qt.get("entities"), dict) else {}
        for uobj in qent.get("urls") or []:
            if isinstance(uobj, dict):
                short_u = str(uobj.get("url") or "").strip()
                exp_u = str(uobj.get("expanded_url") or "").strip()
                if exp_u.startswith(("http://", "https://")):
                    expanded_urls.append(exp_u)
                    if short_u and short_u in qtext:
                        qtext = qtext.replace(short_u, exp_u)
        if qtext:
            extra_parts.append(f"引用推文：{qtext}")
    art = payload.get("article")
    if isinstance(art, dict):
        for k in ("title", "preview_text", "text"):
            if art.get(k):
                extra_parts.append(str(art[k]))
    return {
        "source": source,
        "handle": handle,
        "author": author_name,
        "text": text,
        "full_text": "\n".join(p for p in [text, *extra_parts] if p),
        "expanded_urls": list(dict.fromkeys(expanded_urls)),
        "likes": payload.get("favorite_count"),
        "retweets": payload.get("retweet_count"),
        "replies": payload.get("conversation_count"),
        "views": None,
        "created_at": payload.get("created_at"),
    }


async def _enrich_x_l1(
    store: Any,
    cfg: Any,
    link: dict[str, Any],
    *,
    http_client: Any = None,
) -> dict[str, Any]:
    link_id = int(link["id"])
    url = str(link.get("norm_url") or "")
    st = x_status(url)
    if not st:
        updated = _update_enriched_link(store, link_id, enrich_status="done", enrich_tier=1)
        return {"ok": True, "skipped": False, "reason": None, "item": updated, "warnings": [], "ai_candidate": None, "children_ids": []}

    user, tid = st
    endpoints = (
        ("fxtwitter", FXTWITTER_API.format(user=quote(user, safe=""), tid=tid)),
        ("vxtwitter", VXTWITTER_API.format(user=quote(user, safe=""), tid=tid)),
        ("syndication", SYNDICATION_API.format(tid=tid)),
    )
    parsed: dict[str, Any] | None = None
    last_err = ""
    for src_name, ep in endpoints:
        try:
            resp = await _http_get(ep, headers={"Accept": "application/json"}, http_client=http_client)
            if resp.status == 200:
                data = resp.json()
                if isinstance(data, dict):
                    parsed = _collect_x_urls_and_text(data, src_name)
                    if parsed is not None:
                        break
            else:
                last_err = f"{src_name} HTTP {resp.status}"
        except (UnsafeURLError, FetchError) as exc:
            last_err = f"{src_name}: {exc}"
            continue

    if parsed is None:
        updated = _update_enriched_link(
            store,
            link_id,
            meta_patch={"enrich_error": last_err or "X 推文三源回退均失败"},
            enrich_status="retry",
            retry_count=int(link.get("retry_count") or 0) + 1,
        )
        return {"ok": False, "skipped": False, "reason": last_err or "x_fetch_failed", "item": updated, "warnings": [], "ai_candidate": None, "children_ids": []}

    handle = parsed["handle"] or user
    snippet = re.sub(r"\s+", " ", parsed["text"])[:64]
    title = f"@{handle}：{snippet}" if snippet else f"@{handle}"

    children_ids = _extract_2hop_children(
        store,
        cfg,
        link,
        body_text=parsed["full_text"],
        anchor_urls=parsed["expanded_urls"],
    )

    meta_patch = {
        "x_source": parsed["source"],
        "screen_name": handle,
        "author": parsed["author"] or handle,
        "likes": parsed["likes"],
        "retweets": parsed["retweets"],
        "replies": parsed["replies"],
        "views": parsed["views"],
        "created_at": parsed["created_at"],
        "expanded_urls": parsed["expanded_urls"][:20],
        "children_discovered": len(children_ids),
        "body_excerpt": parsed["full_text"][:1200],
    }
    updated = _update_enriched_link(
        store,
        link_id,
        title=title,
        summary_cn=parsed["text"][:240] if not str(link.get("summary_cn") or "").strip() else None,
        meta_patch=meta_patch,
        enrich_status="done",
        enrich_tier=2 if children_ids else 1,
        retry_count=0,
        clear_next_retry=True,
    )
    ai_candidate = {
        "link_id": link_id,
        "kind": "x",
        "title": title,
        "url": url,
        "excerpt": f"作者：@{handle}（{parsed['author']}）\n内容：{parsed['full_text'][:1800]}",
    }
    return {
        "ok": True,
        "skipped": False,
        "reason": None,
        "item": updated,
        "warnings": [],
        "ai_candidate": ai_candidate,
        "children_ids": children_ids,
    }


# ---------------------------------------------------------------- 精品站 8 类细分 + 轻量抓 + 2-hop

def classify_site_category(
    url: str,
    *,
    kind: str = "web",
    title: str = "",
    desc: str = "",
    body: str = "",
) -> tuple[str, str]:
    """精品网站 8 类纯规则细分，返回 (site_category, refined_kind)。"""
    k = (kind or "web").strip().lower()
    hay = f"{url} {title} {desc} {body[:600]}".lower()
    if k == "tg_channel" or "t.me/" in hay or "telegram.me/" in hay:
        return "tg_channel", "tg_channel"
    if k == "pan_search" or any(w in hay for w in _PAN_SEARCH_KW):
        return "pan_search", "pan_search"
    if k == "doc" or any(w in hay for w in _DOC_TUTORIAL_KW):
        return "doc_tutorial", k if k in ("doc", "tech_site") else "doc"
    if any(w in hay for w in _NAV_KW):
        return "resource_nav", k if k in ("tool_site", "tech_site") else "tool_site"
    if any(w in hay for w in _AI_TOOL_KW):
        return "ai_tool", "tool_site"
    if k == "tool_site" or any(w in hay for w in _DEV_TOOL_KW):
        return "dev_tool", "tool_site"
    if k == "tech_site":
        return "tech_community", "tech_site"
    if k == "video":
        return "media_portal", "video"
    return "media_portal", k or "web"


async def _enrich_site_l1(
    store: Any,
    cfg: Any,
    link: dict[str, Any],
    *,
    http_client: Any = None,
) -> dict[str, Any]:
    link_id = int(link["id"])
    url = str(link.get("norm_url") or "")
    cur_kind = str(link.get("kind") or "web")

    try:
        resp = await _http_get(url, max_bytes=1024 * 1024, http_client=http_client)
    except (UnsafeURLError, FetchError) as exc:
        updated = _update_enriched_link(
            store,
            link_id,
            meta_patch={"enrich_error": str(exc)},
            enrich_status="retry",
            retry_count=int(link.get("retry_count") or 0) + 1,
        )
        return {"ok": False, "skipped": False, "reason": str(exc), "item": updated, "warnings": [], "ai_candidate": None, "children_ids": []}

    if resp.status >= 400:
        updated = _update_enriched_link(
            store,
            link_id,
            meta_patch={"enrich_error": f"站点返回 HTTP {resp.status}"},
            enrich_status="failed",
        )
        return {"ok": False, "skipped": False, "reason": f"site_http_{resp.status}", "item": updated, "warnings": [], "ai_candidate": None, "children_ids": []}

    page = resp.text()
    doc = html_to_markdown(page)
    anchors = extract_all_anchors(page)
    raw_title = (doc.meta.get("og:title") or doc.meta.get("twitter:title") or doc.title or "").strip()
    title = _TITLE_SUFFIX.sub("", raw_title).strip()
    if title in _LOGIN_TITLES:
        title = ""
    desc = (doc.meta.get("og:description") or doc.meta.get("description") or "").strip()

    final_url = resp.url or url
    site_cat, refined_kind = classify_site_category(
        final_url,
        kind=cur_kind,
        title=title,
        desc=desc,
        body=doc.markdown,
    )
    # 规则初始网站画像（即使无 LLM 也提供可用元数据）
    base_profile = {
        "site_category": site_cat,
        "category_label": SITE_CATEGORY_LABELS.get(site_cat, "综合站点"),
        "core_function": desc[:120] or title or "公开网络站点",
        "target_users": "开发者与通用用户",
        "pricing_hint": "待核实",
        "highlights": [x for x in [title, desc[:80]] if x][:2],
    }

    children_ids = _extract_2hop_children(
        store,
        cfg,
        link,
        body_text=f"{title}\n{desc}\n{doc.markdown[:4000]}",
        anchor_urls=anchors,
    )

    meta_patch: dict[str, Any] = {
        "site_category": site_cat,
        "site_profile": base_profile,
        "anchors_count": len(anchors),
        "children_discovered": len(children_ids),
        "body_excerpt": doc.markdown[:1200],
    }
    updated = _update_enriched_link(
        store,
        link_id,
        title=title or None,
        summary_cn=(desc[:240] or title) if not str(link.get("summary_cn") or "").strip() else None,
        final_url=final_url if final_url != url else None,
        kind=refined_kind,
        sub_kind=site_cat,
        meta_patch=meta_patch,
        enrich_status="done",
        enrich_tier=2 if children_ids else 1,
        retry_count=0,
        clear_next_retry=True,
    )

    ai_candidate = {
        "link_id": link_id,
        "kind": refined_kind,
        "site_category": site_cat,
        "title": title or str(link.get("title") or ""),
        "url": final_url,
        "excerpt": f"站点类别：{SITE_CATEGORY_LABELS.get(site_cat, site_cat)}\n标题：{title}\n描述：{desc}\n正文：{doc.markdown[:1200]}",
    }
    return {
        "ok": True,
        "skipped": False,
        "reason": None,
        "item": updated,
        "warnings": [],
        "ai_candidate": ai_candidate,
        "children_ids": children_ids,
    }


def _enrich_netdisk_l1(store: Any, cfg: Any, link: dict[str, Any]) -> dict[str, Any]:
    """零联网本地网盘 L1 标题清洗与规则摘要补齐（严禁对外请求网盘页面）。"""
    del cfg
    link_id = int(link["id"])
    raw_title = str(link.get("title") or "")
    host = str(link.get("host") or "")
    norm_url = str(link.get("norm_url") or "")
    ctx_snippet = str(link.get("latest_context") or "").strip()
    prov = str(link.get("provider") or "").strip().lower()
    prov_label = _NETDISK_PROV_LABELS.get(prov, prov or "网盘")

    cleaned_title = clean_noisy_title(raw_title, host=host, norm_url=norm_url)
    cleaned_ctx = clean_noisy_title(ctx_snippet, host=host, norm_url=norm_url)
    best_title = cleaned_title
    if not best_title and cleaned_ctx:
        best_title = cleaned_ctx[:48]
    if not best_title:
        best_title = raw_title or f"{prov_label}分享资源"

    cur_summary = str(link.get("summary_cn") or "").strip()
    fallback_summary: str | None = None
    if not cur_summary:
        if cleaned_ctx and cleaned_ctx != best_title:
            fallback_summary = cleaned_ctx[:140]
        else:
            src_g = str(link.get("source_group") or "").strip()
            has_code = "（含提取码）" if str(link.get("passcode") or "").strip() else ""
            if src_g:
                fallback_summary = f"来自「{src_g}」分享的{prov_label}资料{has_code}"
            else:
                fallback_summary = f"公开收集的{prov_label}资料{has_code}"

    updated = _update_enriched_link(
        store,
        link_id,
        title=best_title if best_title != raw_title else None,
        summary_cn=fallback_summary,
        enrich_status="metadata_only",
        enrich_tier=1,
        retry_count=0,
        clear_next_retry=True,
    )
    return {
        "ok": True,
        "skipped": False,
        "reason": None,
        "item": updated,
        "warnings": [],
        "ai_candidate": None,
        "children_ids": [],
    }


# ---------------------------------------------------------------- Tier 3 分级按需模型批提炼

_TIER3_SYSTEM_PROMPT = (
    "你是开源情报局的链接提炼助手。请根据给定的多条公开链接摘要，只输出合法 JSON 对象："
    '{"items": [{"link_id": 123, "summary_cn": "一句话中文核心价值(<=60字)", '
    '"article_card": {"card_type": "tutorial_workflow|resource_roundup|tool_review|industry_insight|case_study", '
    '"key_points": ["要点1", "要点2"], "actionable_tips": ["实操建议1"]}, '
    '"site_profile": {"site_category": "pan_search|tg_channel|ai_tool|dev_tool|tech_community|resource_nav|doc_tutorial|media_portal", '
    '"core_function": "一句话核心功能", "target_users": "适用人群", "pricing_hint": "免费/免费增值/付费/开源", "highlights": ["亮点1", "亮点2"]}}]}。'
    "文章与推文填 article_card，站点类填 site_profile，GitHub 填 summary_cn 即可。严格基于输入事实，严禁编造。"
)


async def _invoke_llm_backend(resolved: Any, llm_fn: Any, system: str, user: str) -> tuple[dict[str, Any] | None, int]:
    """统一调用 mock llm_fn 或真实 LLMProvider，返回 (parsed_dict, tokens_used)。"""
    raw_out: Any
    tokens_used = 0

    if llm_fn is not None:
        sig = inspect.signature(llm_fn)
        pos_params = [
            p for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
        if has_varargs or len(pos_params) >= 2:
            raw_out = llm_fn(system, user)
        else:
            raw_out = llm_fn(user)
        if inspect.isawaitable(raw_out):
            raw_out = await raw_out
    else:
        provider = resolved.provider
        if provider is None or getattr(provider, "name", "offline") == "offline":
            return None, 0
        raw_out = await provider.complete_json(
            system,
            user,
            max_tokens=1600,
            temperature=0.2,
            task="link_enrich_batch",
        )

    parsed: Any = None
    if isinstance(raw_out, LLMResult):
        usage = raw_out.usage or {}
        tokens_used = int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0)
        parsed = raw_out.parsed if isinstance(raw_out.parsed, dict) else parse_json_text(raw_out.text)
    elif isinstance(raw_out, dict):
        usage = raw_out.get("usage") if isinstance(raw_out.get("usage"), dict) else {}
        tokens_used = int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0)
        parsed = raw_out
    elif isinstance(raw_out, str):
        parsed = parse_json_text(raw_out)

    if tokens_used <= 0:
        tokens_used = max(150, (len(system) + len(user)) // 2)
    return (parsed if isinstance(parsed, dict) else None), tokens_used


def _apply_ai_item_result(store: Any, cand: dict[str, Any], entry: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """将单条 Tier 3 LLM 输出写回 extracted_links，返回 (article_card, site_profile)。"""
    link_id = int(cand["link_id"])
    kind = str(cand.get("kind") or "web")
    summary_cn = str(entry.get("summary_cn") or "").strip()

    article_card: dict[str, Any] | None = None
    site_profile: dict[str, Any] | None = None
    meta_patch: dict[str, Any] = {}

    raw_card = entry.get("article_card")
    if isinstance(raw_card, dict) or kind in ("wechat_article", "x"):
        rc = raw_card if isinstance(raw_card, dict) else {}
        ctype = str(rc.get("card_type") or "industry_insight").strip()
        if ctype not in ARTICLE_CARD_TYPES:
            ctype = "industry_insight"
        kpts = [str(x).strip() for x in (rc.get("key_points") or []) if str(x).strip()][:5]
        tips = [str(x).strip() for x in (rc.get("actionable_tips") or []) if str(x).strip()][:4]
        if summary_cn or kpts:
            article_card = {
                "card_type": ctype,
                "card_label": ARTICLE_CARD_TYPES[ctype],
                "summary_cn": summary_cn or str(cand.get("title") or ""),
                "key_points": kpts,
                "actionable_tips": tips,
            }
            meta_patch["article_card"] = article_card

    raw_prof = entry.get("site_profile")
    if isinstance(raw_prof, dict):
        scat = str(raw_prof.get("site_category") or cand.get("site_category") or "media_portal").strip()
        if scat not in SITE_CATEGORY_LABELS:
            scat = str(cand.get("site_category") or "media_portal")
            if scat not in SITE_CATEGORY_LABELS:
                scat = "media_portal"
        site_profile = {
            "site_category": scat,
            "category_label": SITE_CATEGORY_LABELS[scat],
            "core_function": str(raw_prof.get("core_function") or summary_cn or "").strip(),
            "target_users": str(raw_prof.get("target_users") or "通用用户").strip(),
            "pricing_hint": str(raw_prof.get("pricing_hint") or "待核实").strip(),
            "highlights": [str(x).strip() for x in (raw_prof.get("highlights") or []) if str(x).strip()][:4],
        }
        meta_patch["site_profile"] = site_profile

    if entry.get("highlights") and isinstance(entry["highlights"], list) and kind == "github":
        meta_patch["highlights"] = [str(x).strip() for x in entry["highlights"] if str(x).strip()][:4]

    _update_enriched_link(
        store,
        link_id,
        summary_cn=summary_cn or None,
        meta_patch=meta_patch or None,
        enrich_status="done",
        enrich_tier=3,
    )
    return article_card, site_profile


async def _run_tier3_ai_batch(
    store: Any,
    cfg: Any,
    candidates: list[dict[str, Any]],
    *,
    user_explicit: bool = False,
    llm_fn: Any = None,
) -> dict[str, Any]:
    """严格按用户所选模型（统一 resolve_provider）+ 可选日预算护栏执行 5~10 条批合并 JSON 提炼。"""
    if not candidates:
        return {
            "ai_enriched": 0,
            "tokens_used": 0,
            "blocked_paid": 0,
            "skipped_reason": None,
            "estimated_cost_note": "",
            "provider": "",
            "model": "",
            "by_id": {},
        }

    resolved = resolve_provider(cfg)
    prov_name = resolved.provider.name
    mod_name = resolved.provider.model

    if resolved.legacy_auto:
        return {
            "ai_enriched": 0,
            "tokens_used": 0,
            "blocked_paid": 0,
            "skipped_reason": "legacy_auto_upgrade_needed",
            "estimated_cost_note": resolved.reason,
            "provider": "offline",
            "model": "",
            "by_id": {},
        }
    if resolved.blocked_by_consent:
        return {
            "ai_enriched": 0,
            "tokens_used": 0,
            "blocked_paid": 0,
            "skipped_reason": "cloud_consent_required",
            "estimated_cost_note": resolved.reason,
            "provider": "offline",
            "model": "",
            "by_id": {},
        }
    if not resolved.ready:
        return {
            "ai_enriched": 0,
            "tokens_used": 0,
            "blocked_paid": 0,
            "skipped_reason": f"llm_not_ready:{resolved.reason}",
            "estimated_cost_note": resolved.reason,
            "provider": "offline",
            "model": "",
            "by_id": {},
        }
    if prov_name == "offline":
        return {
            "ai_enriched": 0,
            "tokens_used": 0,
            "blocked_paid": 0,
            "skipped_reason": "offline_only",
            "estimated_cost_note": resolved.estimated_cost_note,
            "provider": "offline",
            "model": mod_name,
            "by_id": {},
        }

    max_items = max(0, int(_enrich_cfg(cfg, "max_ai_items_per_day", DEFAULT_MAX_AI_ITEMS_PER_DAY)))
    max_tokens = max(0, int(_enrich_cfg(cfg, "max_tokens_per_day", DEFAULT_MAX_TOKENS_PER_DAY)))
    batch_size = max(1, min(10, int(_enrich_cfg(cfg, "ai_batch_size", DEFAULT_AI_BATCH_SIZE))))

    budget = _get_ai_daily_budget(store)
    if not user_explicit:
        items_over = max_items > 0 and budget["items"] >= max_items
        tokens_over = max_tokens > 0 and budget["tokens"] >= max_tokens
        if items_over or tokens_over:
            return {
                "ai_enriched": 0,
                "tokens_used": 0,
                "blocked_paid": 0,
                "skipped_reason": "daily_budget_exhausted",
                "estimated_cost_note": resolved.estimated_cost_note,
                "provider": prov_name,
                "model": mod_name,
                "by_id": {},
            }
        to_process = candidates[:max(0, max_items - budget["items"])] if max_items > 0 else list(candidates)
    else:
        to_process = list(candidates)

    ai_enriched = 0
    total_tokens = 0
    skipped_reason: str | None = None
    by_id: dict[int, dict[str, Any]] = {}

    for start in range(0, len(to_process), batch_size):
        if not user_explicit:
            cur_b = _get_ai_daily_budget(store)
            if (max_items > 0 and cur_b["items"] >= max_items) or (max_tokens > 0 and cur_b["tokens"] >= max_tokens):
                skipped_reason = "daily_budget_exhausted"
                break
        chunk = to_process[start: start + batch_size]
        user_payload = json.dumps(
            [
                {
                    "link_id": c["link_id"],
                    "kind": c["kind"],
                    "title": c["title"],
                    "url": c["url"],
                    "excerpt": c["excerpt"],
                }
                for c in chunk
            ],
            ensure_ascii=False,
        )
        try:
            parsed, used_tok = await _invoke_llm_backend(resolved, llm_fn, _TIER3_SYSTEM_PROMPT, user_payload)
        except (LLMError, ValueError, RuntimeError) as exc:
            log.warning("Tier 3 批提炼失败，优雅退回 L0+L1：%s", exc)
            skipped_reason = f"llm_error:{exc}"
            continue

        total_tokens += used_tok
        if not isinstance(parsed, dict):
            _record_ai_daily_budget(store, items_delta=0, tokens_delta=used_tok)
            continue

        raw_items = parsed.get("items")
        if not isinstance(raw_items, list):
            # 兼容单条直接返回顶层对象
            if len(chunk) == 1 and any(k in parsed for k in ("summary_cn", "article_card", "site_profile")):
                raw_items = [{**parsed, "link_id": chunk[0]["link_id"]}]
            else:
                raw_items = []

        cand_map = {int(c["link_id"]): c for c in chunk}
        chunk_done = 0
        for entry in raw_items:
            if not isinstance(entry, dict):
                continue
            lid_raw = entry.get("link_id")
            if lid_raw is None and len(chunk) == 1:
                lid = int(chunk[0]["link_id"])
            else:
                try:
                    lid = int(lid_raw)
                except (TypeError, ValueError):
                    continue
            cand = cand_map.get(lid)
            if cand is None:
                continue
            card, prof = _apply_ai_item_result(store, cand, entry)
            by_id[lid] = {"article_card": card, "site_profile": prof}
            chunk_done += 1

        ai_enriched += chunk_done
        _record_ai_daily_budget(store, items_delta=chunk_done, tokens_delta=used_tok)

    return {
        "ai_enriched": ai_enriched,
        "tokens_used": total_tokens,
        "blocked_paid": 0,
        "skipped_reason": skipped_reason,
        "estimated_cost_note": resolved.estimated_cost_note,
        "provider": prov_name,
        "model": mod_name,
        "by_id": by_id,
    }


# ---------------------------------------------------------------- 公开入口：单条与批量增强

async def enrich_single_link(
    store: Any,
    cfg: Any,
    link_id: int,
    *,
    user_explicit: bool = False,
    http_client: Any = None,
    llm_fn: Any = None,
) -> dict[str, Any]:
    """对单条公开链接执行安全增强（涉密链接物理禁网拦截、支持 user_explicit 手动放行）。"""
    link, block_reason = _check_link_public_strict(store, int(link_id))
    if link is None:
        return {
            "ok": False,
            "link_id": int(link_id),
            "skipped": True,
            "reason": block_reason or "confidential_blocked",
            "item": None,
            "warnings": [],
            "estimated_cost_note": "",
            "article_card": None,
            "site_profile": None,
            "child_count": 0,
            "children_created": 0,
            "children_ids": [],
            "enrich_status": "skipped",
            "ai_enriched": False,
            "tokens_used": 0,
        }

    kind = str(link.get("kind") or "web").strip().lower()
    if kind in ("netdisk", "noise", "manual_lead"):
        return {
            "ok": True,
            "link_id": int(link_id),
            "skipped": True,
            "reason": f"kind_{kind}_no_http_enrich",
            "item": link,
            "warnings": [],
            "estimated_cost_note": "无需联网增强（¥0）",
            "article_card": None,
            "site_profile": None,
            "child_count": int(link.get("child_count") or 0),
            "children_created": 0,
            "children_ids": [],
            "enrich_status": str(link.get("enrich_status") or "done"),
            "ai_enriched": False,
            "tokens_used": 0,
        }

    if kind == "github":
        l1 = await _enrich_github_l1(store, cfg, link, http_client=http_client)
    elif kind == "wechat_article":
        l1 = await _enrich_wechat_l1(
            store,
            cfg,
            link,
            user_explicit=user_explicit,
            http_client=http_client,
            apply_jitter=not user_explicit,
        )
    elif kind == "x":
        l1 = await _enrich_x_l1(store, cfg, link, http_client=http_client)
    else:
        l1 = await _enrich_site_l1(store, cfg, link, http_client=http_client)

    ai_info = {
        "ai_enriched": 0,
        "tokens_used": 0,
        "blocked_paid": 0,
        "skipped_reason": None,
        "estimated_cost_note": "",
        "provider": "",
        "model": "",
        "by_id": {},
    }
    if l1.get("ok") and l1.get("ai_candidate"):
        ai_info = await _run_tier3_ai_batch(
            store,
            cfg,
            [l1["ai_candidate"]],
            user_explicit=user_explicit,
            llm_fn=llm_fn,
        )
    elif user_explicit:
        try:
            r_hint = resolve_provider(cfg)
            ai_info["estimated_cost_note"] = r_hint.estimated_cost_note
            ai_info["provider"] = r_hint.provider.name
            ai_info["model"] = r_hint.provider.model
        except Exception:  # noqa: BLE001
            pass

    latest = store.get_link(int(link_id), public_only=True) or l1.get("item")
    latest_meta = _extract_meta(latest) if isinstance(latest, dict) else {}
    children_ids = list(l1.get("children_ids") or [])
    article_card = latest_meta.get("article_card") if isinstance(latest_meta.get("article_card"), dict) else None
    site_profile = latest_meta.get("site_profile") if isinstance(latest_meta.get("site_profile"), dict) else None
    warnings = list(l1.get("warnings") or latest_meta.get("readme_warnings") or [])

    return {
        "ok": bool(l1.get("ok")),
        "link_id": int(link_id),
        "skipped": bool(l1.get("skipped")),
        "reason": l1.get("reason") or ai_info.get("skipped_reason"),
        "item": latest,
        "warnings": warnings,
        "estimated_cost_note": str(ai_info.get("estimated_cost_note") or ""),
        "provider": str(ai_info.get("provider") or ""),
        "model": str(ai_info.get("model") or ""),
        "article_card": article_card,
        "site_profile": site_profile,
        "child_count": int(latest.get("child_count") or len(children_ids)) if isinstance(latest, dict) else len(children_ids),
        "children_created": len(children_ids),
        "children_ids": children_ids,
        "enrich_status": str((latest or {}).get("enrich_status") or ("done" if l1.get("ok") else "skipped")),
        "ai_enriched": bool(ai_info.get("ai_enriched")),
        "tokens_used": int(ai_info.get("tokens_used") or 0),
        "blocked_paid": 0,
    }


def _build_ai_candidate_from_existing(link: dict[str, Any]) -> dict[str, Any] | None:
    """为已完成 L1（metadata_only）的链接直接复用已有元数据构造 Tier 3 免费 LLM 候选，无需重复联网。"""
    link_id = int(link["id"])
    kind = str(link.get("kind") or "web").strip().lower()
    title = str(link.get("title") or "").strip()
    url = str(link.get("final_url") or link.get("norm_url") or "").strip()
    meta = _extract_meta(link)
    if kind == "github":
        if str(link.get("license_grade") or "").lower() not in ("green", "unknown", "pending_verify"):
            return None
        desc = str(meta.get("raw_description") or link.get("summary_cn") or "").strip()
        if not desc and not title:
            return None
        return {
            "link_id": link_id,
            "kind": "github",
            "title": title or url,
            "url": url,
            "excerpt": f"Stars: {meta.get('stars')}, 语言: {meta.get('language')}\n简介: {desc}",
        }
    if kind == "wechat_article":
        excerpt = str(meta.get("body_excerpt") or link.get("summary_cn") or title).strip()
        return {
            "link_id": link_id,
            "kind": "wechat_article",
            "title": title or url,
            "url": url,
            "excerpt": f"公众号：{meta.get('account') or ''}\n标题：{title}\n内容：{excerpt[:1600]}",
        }
    if kind == "x":
        excerpt = str(meta.get("body_excerpt") or link.get("summary_cn") or title).strip()
        return {
            "link_id": link_id,
            "kind": "x",
            "title": title or url,
            "url": url,
            "excerpt": f"作者：@{meta.get('screen_name') or ''}\n内容：{excerpt[:1600]}",
        }
    if kind == "netdisk":
        prov = str(link.get("provider") or "网盘")
        ctx_snip = str(link.get("latest_context") or link.get("summary_cn") or "").strip()
        if not ctx_snip and _is_placeholder_title(title, str(link.get("host") or ""), url):
            return None
        return {
            "link_id": link_id,
            "kind": "netdisk",
            "title": title or url,
            "url": url,
            "excerpt": f"网盘平台：{prov}\n标题：{title}\n上下文：{ctx_snip[:600]}",
        }
    excerpt = str(meta.get("body_excerpt") or link.get("summary_cn") or title).strip()
    return {
        "link_id": link_id,
        "kind": kind,
        "site_category": str(meta.get("site_category") or link.get("sub_kind") or "media_portal"),
        "title": title or url,
        "url": url,
        "excerpt": f"标题：{title}\n内容：{excerpt[:1200]}",
    }


def _format_batch_detail(
    *,
    mode: str,
    processed: int,
    metadata_enriched: int,
    ai_enriched: int,
    ai_skipped_reason: str | None,
    provider_name: str = "",
    model_name: str = "",
) -> str:
    if processed == 0:
        return "当前没有待补全的公开链接"
    if mode == "metadata_only":
        return f"已完成 {metadata_enriched} 条链接的标题与元数据补全（仅元数据模式，未调用大模型）"
    model_tag = f"{provider_name}/{model_name}" if (provider_name and model_name) else (provider_name or model_name or "当前模型")
    if ai_enriched > 0:
        if metadata_enriched == 0:
            return f"已复用已有标题元数据，使用当前模型（{model_tag}）为 {ai_enriched} 条链接生成中文简介"
        return f"已完成 {metadata_enriched} 条标题与元数据补全，其中 {ai_enriched} 条已由当前模型（{model_tag}）生成中文简介"
    if ai_skipped_reason == "legacy_auto_upgrade_needed":
        return (
            f"已完成 {metadata_enriched} 条标题与元数据补全；旧版自动选择已升级为严格锁模，"
            "请前往「智能体」页明确选定模型提供方后再生成中文简介"
        )
    if ai_skipped_reason == "cloud_consent_required":
        return f"已完成 {metadata_enriched} 条标题与元数据补全；尚未开启「允许使用云端模型」，已跳过 AI 简介生成"
    if ai_skipped_reason == "offline_only":
        return f"已完成 {metadata_enriched} 条标题与元数据补全；当前为离线规则模式，已保存真实标题与开源协议"
    if ai_skipped_reason == "daily_budget_exhausted":
        return f"已完成 {metadata_enriched} 条标题与元数据补全；已达到今日 AI 简介预算上限（可在系统设置调整），明日自动恢复"
    if ai_skipped_reason and str(ai_skipped_reason).startswith("llm_not_ready:"):
        why = str(ai_skipped_reason).split(":", 1)[1].strip()
        return f"已完成 {metadata_enriched} 条标题与元数据补全；当前所选模型未就绪（{why}），已保留基础元数据"
    if ai_skipped_reason and str(ai_skipped_reason).startswith("llm_error:"):
        return f"已完成 {metadata_enriched} 条标题与元数据补全；当前所选模型（{model_tag}）暂时不可用，已保留基础元数据"
    return f"已完成 {metadata_enriched} 条链接的标题与元数据补全"


def _can_run_ai_batch(store: Any, cfg: Any) -> bool:
    """判定当前顶部所选模型（无论免费或付费）与每日预算是否支持在 auto 模式下补写中文简介。"""
    max_items = max(0, int(_enrich_cfg(cfg, "max_ai_items_per_day", DEFAULT_MAX_AI_ITEMS_PER_DAY)))
    max_tokens = max(0, int(_enrich_cfg(cfg, "max_tokens_per_day", DEFAULT_MAX_TOKENS_PER_DAY)))
    budget = _get_ai_daily_budget(store)
    if (max_items > 0 and budget["items"] >= max_items) or (max_tokens > 0 and budget["tokens"] >= max_tokens):
        return False
    try:
        resolved = resolve_provider(cfg)
    except Exception:  # noqa: BLE001
        return False
    if resolved.legacy_auto or resolved.blocked_by_consent or not resolved.ready:
        return False
    return resolved.provider.name != "offline"


async def enrich_batch(
    store: Any,
    cfg: Any,
    *,
    limit: int = 20,
    mode: str = "auto",
    http_client: Any = None,
    llm_fn: Any = None,
) -> dict[str, Any]:
    """批量异步增强公开链接（支持 auto / metadata_only / llm；严守涉密禁网，按用户所选模型与每日预算执行）。"""
    lim = max(1, min(int(limit or 20), 200))
    eff_mode = str(mode or "auto").strip().lower()
    if eff_mode not in ("auto", "metadata_only", "llm"):
        raise ValueError(f"mode 必须是 auto / metadata_only / llm，收到：{mode!r}")

    tz = getattr(store, "tz", "Asia/Shanghai") or "Asia/Shanghai"
    now_str = iso(now(tz), tz) or store.now_iso()
    can_run_ai = (eff_mode != "metadata_only") and _can_run_ai_batch(store, cfg)

    # 候选查询直接内嵌 NOT_CONFIDENTIAL_SQL，涉密链接一步不入队
    if eff_mode == "llm":
        status_cond = (
            "(l.enrich_status IN ('metadata_only', 'pending', 'rate_limited', 'retry') "
            "OR (l.enrich_status = 'done' AND COALESCE(l.enrich_tier, 0) < 3 AND TRIM(COALESCE(l.summary_cn, '')) = ''))"
        )
    elif eff_mode == "auto" and can_run_ai:
        status_cond = (
            "(l.enrich_status IN ('pending', 'rate_limited', 'retry') "
            "OR (l.enrich_status = 'metadata_only' AND (l.kind <> 'netdisk' OR TRIM(COALESCE(l.summary_cn, '')) = '')) "
            "OR (l.enrich_status = 'done' AND COALESCE(l.enrich_tier, 0) < 3 AND TRIM(COALESCE(l.summary_cn, '')) = ''))"
        )
    else:
        status_cond = "l.enrich_status IN ('pending', 'rate_limited', 'retry')"

    rows = store.db.query(
        f"SELECT l.id, l.kind, l.enrich_status, l.enrich_tier FROM extracted_links l "
        "WHERE l.kind NOT IN ('noise', 'manual_lead') "
        "AND l.risk_flag <> 'blocked' "
        f"AND {status_cond} "
        "AND (l.next_retry_at IS NULL OR l.next_retry_at <= ?) "
        f"AND ({NOT_CONFIDENTIAL_SQL}) "
        "ORDER BY "
        "CASE WHEN l.enrich_status IN ('pending', 'rate_limited', 'retry') THEN 0 ELSE 1 END ASC, "
        "CASE l.kind WHEN 'github' THEN 1 WHEN 'x' THEN 2 WHEN 'wechat_article' THEN 3 WHEN 'netdisk' THEN 5 ELSE 4 END ASC, "
        "l.mention_count DESC, l.last_seen_at DESC, l.id ASC LIMIT ?",
        (now_str, lim),
    )

    processed = 0
    enriched = 0
    metadata_enriched = 0
    skipped = 0
    failed = 0
    children_discovered = 0
    ai_candidates: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    enriched_ids: list[int] = []
    l1_candidate_ids: set[int] = set()
    wechat_fetched_in_batch = 0

    for r in rows:
        lid = int(r["id"])
        processed += 1

        # 二次复检实时密级（防并发密级 0→1 反转）
        link, block_reason = _check_link_public_strict(store, lid)
        if link is None:
            skipped += 1
            results.append({"link_id": lid, "ok": False, "skipped": True, "reason": block_reason or "confidential_blocked"})
            continue

        kind = str(link.get("kind") or "web").strip().lower()
        cur_status = str(link.get("enrich_status") or "pending").strip().lower()
        cur_tier = int(link.get("enrich_tier") or 0)

        # mode="auto"/"llm" 且该条已完成 L1（metadata_only / tier>=1）：复用已有元数据直接进免费 LLM 批，不重复外联
        if eff_mode in ("auto", "llm") and (cur_status == "metadata_only" or (cur_status == "done" and cur_tier >= 1)):
            cand = _build_ai_candidate_from_existing(link)
            if cand is not None:
                ai_candidates.append(cand)
                enriched += 1
                enriched_ids.append(lid)
                results.append({
                    "link_id": lid,
                    "kind": kind,
                    "ok": True,
                    "skipped": False,
                    "reason": "reused_l1_metadata",
                    "children_created": 0,
                    "warnings": [],
                })
            else:
                skipped += 1
                results.append({
                    "link_id": lid,
                    "kind": kind,
                    "ok": False,
                    "skipped": True,
                    "reason": "no_ai_candidate",
                    "children_created": 0,
                    "warnings": [],
                })
            continue

        if kind == "github":
            l1 = await _enrich_github_l1(store, cfg, link, http_client=http_client)
        elif kind == "wechat_article":
            l1 = await _enrich_wechat_l1(
                store,
                cfg,
                link,
                user_explicit=False,
                http_client=http_client,
                apply_jitter=(wechat_fetched_in_batch > 0),
            )
            if l1.get("ok"):
                wechat_fetched_in_batch += 1
        elif kind == "x":
            l1 = await _enrich_x_l1(store, cfg, link, http_client=http_client)
        elif kind == "netdisk":
            l1 = _enrich_netdisk_l1(store, cfg, link)
        else:
            l1 = await _enrich_site_l1(store, cfg, link, http_client=http_client)

        if l1.get("ok"):
            enriched += 1
            metadata_enriched += 1
            enriched_ids.append(lid)
            children_discovered += len(l1.get("children_ids") or [])
            if l1.get("ai_candidate"):
                ai_candidates.append(l1["ai_candidate"])
                l1_candidate_ids.add(lid)
        elif l1.get("skipped"):
            skipped += 1
        else:
            failed += 1

        results.append({
            "link_id": lid,
            "kind": kind,
            "ok": bool(l1.get("ok")),
            "skipped": bool(l1.get("skipped")),
            "reason": l1.get("reason"),
            "children_created": len(l1.get("children_ids") or []),
            "warnings": list(l1.get("warnings") or []),
        })

    # Tier 3 批合并模型提炼（metadata_only 模式跳过 LLM；auto / llm 严格按用户顶部所选模型与每日预算执行）
    if eff_mode == "metadata_only":
        ai_info: dict[str, Any] = {
            "ai_enriched": 0,
            "tokens_used": 0,
            "blocked_paid": 0,
            "skipped_reason": "metadata_only",
            "estimated_cost_note": "仅元数据模式（¥0，不调用大模型）",
            "provider": "",
            "model": "",
            "by_id": {},
        }
    else:
        ai_info = await _run_tier3_ai_batch(
            store,
            cfg,
            ai_candidates,
            user_explicit=False,
            llm_fn=llm_fn,
        )

    # 未走模型提炼的 L1 候选条目落明确状态 metadata_only，绝不卡死在 pending，也便于后续 mode="llm" 补中文简介
    ai_done_ids = set(int(k) for k in (ai_info.get("by_id") or {}).keys())
    for lid in l1_candidate_ids:
        if lid not in ai_done_ids:
            _update_enriched_link(store, lid, enrich_status="metadata_only")

    ai_enriched = int(ai_info.get("ai_enriched") or 0)
    ai_skipped_reason = ai_info.get("skipped_reason")
    detail = _format_batch_detail(
        mode=eff_mode,
        processed=processed,
        metadata_enriched=metadata_enriched,
        ai_enriched=ai_enriched,
        ai_skipped_reason=ai_skipped_reason,
        provider_name=str(ai_info.get("provider") or ""),
        model_name=str(ai_info.get("model") or ""),
    )

    items = [it for lid in enriched_ids if (it := store.get_link(lid, public_only=True)) is not None]
    return {
        "ok": True,
        "mode": eff_mode,
        "processed": processed,
        "enriched": enriched,
        "metadata_enriched": metadata_enriched,
        "llm_enriched": ai_enriched,
        "ai_enriched": ai_enriched,
        "skipped": skipped,
        "failed": failed,
        "blocked_paid": 0,
        "tokens_used": int(ai_info.get("tokens_used") or 0),
        "children_discovered": children_discovered,
        "ai_skipped_reason": ai_skipped_reason,
        "provider": str(ai_info.get("provider") or ""),
        "model": str(ai_info.get("model") or ""),
        "detail": detail,
        "items": items,
        "results": results,
    }


def schedule_lightweight_l1_enrich(
    ctx: Any,
    *,
    limit: int | None = None,
    reason: str = "post_collect",
    force: bool = False,
    http_client: Any = None,
) -> asyncio.Task[Any] | None:
    """在每日采集或手动补扫结束后，非阻塞调度小批量零 LLM 的 L1 标题与元数据补齐（带开关/限额/防重入保护）。"""
    if not force and os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    if not bool(_enrich_cfg(ctx, "enabled", True)):
        return None
    if not force and not bool(_enrich_cfg(ctx, "auto_l1_on_ingest", True)):
        return None

    raw_lim = limit if limit is not None else _enrich_cfg(ctx, "auto_l1_batch_limit", 10)
    try:
        batch_limit = max(0, min(int(raw_lim), 30))
    except (TypeError, ValueError):
        batch_limit = 10
    if batch_limit <= 0:
        return None

    existing = getattr(ctx, "_auto_l1_enrich_task", None)
    if isinstance(existing, asyncio.Task) and not existing.done():
        return existing

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None

    async def _runner() -> dict[str, Any] | None:
        try:
            res = await asyncio.wait_for(
                enrich_batch(
                    ctx.store,
                    ctx,
                    limit=batch_limit,
                    mode="metadata_only",
                    http_client=http_client,
                ),
                timeout=25.0,
            )
            if res.get("enriched"):
                log.info(
                    "轻量 L1 自动补齐完成（%s）：处理 %d 条，补全 %d 条",
                    reason,
                    res.get("processed", 0),
                    res.get("enriched", 0),
                )
            return res
        except asyncio.TimeoutError:
            log.info("轻量 L1 自动补齐（%s）达到 25s 保护上限，已安全收尾", reason)
            return None
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("轻量 L1 自动补齐（%s）异常已忽略：%s", reason, exc)
            return None

    task = loop.create_task(_runner(), name=f"link-l1-{reason}")
    setattr(ctx, "_auto_l1_enrich_task", task)
    return task


__all__ = [
    "ARTICLE_CARD_TYPES",
    "GREEN_SPDX",
    "SITE_CATEGORY_LABELS",
    "YELLOW_SPDX",
    "build_license_notice_txt",
    "classify_github_license",
    "classify_site_category",
    "clean_noisy_title",
    "enrich_batch",
    "enrich_single_link",
    "schedule_lightweight_l1_enrich",
]
