"""Layer 1 确定性链接金库提取器、tracks.yaml 规则打标与三源历史回填（0 Token / 0 联网）。

核心职责：
1. 优先对接 `bureau.core.textutil` 与 `bureau.research.links` 的 M2 契约函数，若并发模块尚未就位则自动无缝走等价兜底；
2. 仅处理白名单群消息，支持 `insert_messages` 后置微批触发（不阻塞主入库事务）；
3. 严格 120 秒跨消息提取码防误绑（同发送人 + 同群 + 同密级 + ≤120s + 中间无其他网盘链接打断）；
4. `quote_text` 残链通过 `reply_to` 回查同群原消息补全；
5. 小程序卡片 / “回复关键词领网盘” / 邻近网盘词的图片消息归入 `manual_lead`；
6. 外置加载 `config/tracks.yaml`（不存在时回退 `config/tracks.example.yaml`），纯规则匹配 `biz_tracks` 与风控 `risk_flag='blocked'`；
7. `backfill_three_sources` 按 Keyset 分页 ≤200 条微批让锁，幂等抢救 `messages`、`reports.v2_data.resources` 与 `kb_articles`。
"""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import yaml

from bureau.core.paths import PROJECT_ROOT, resolve_paths
from bureau.core.store.base import jload
from bureau.core.store.links import DEFAULT_HIGH_RISK_GROUP_KEYWORDS, url_hash
from bureau.core.textutil import collapse_ws, desensitize, first_clause, truncate
from bureau.core.timeutil import iso, now

log = logging.getLogger("bureau.link_vault")

_PII_KINDS = ("phone", "email", "idcard", "bankcard", "wechat_id")
_CROSS_MSG_WINDOW_SEC = 120
_IMAGE_HINT_WINDOW_SEC = 60

# 微信视频号占位域与本机回环域不进入链接金库
_IGNORED_HOSTS = frozenset({"support.weixin.qq.com", "localhost", "127.0.0.1", "0.0.0.0", "::1"})

# 跟踪参数剥离表（仅剥离纯追踪参数，严格保留业务参数）
_TRACKING_QUERY_EXACT = frozenset({
    "spm", "chksm", "poc_token", "from", "isappinstalled", "scene", "subscene",
    "clicktime", "enterid", "mpshare", "srcid", "sharer_shareinfo", "sharer_shareinfo_first",
    "vd_source", "share_source", "share_medium", "share_plat", "share_session_id",
    "share_tag", "bbid", "ts", "fbclid", "gclid", "igshid", "si", "s", "t",
})
_NETDISK_PASSCODE_PARAMS = frozenset({
    "pwd", "password", "passcode", "extract_code", "access_code", "sharepwd",
})

# Fallback URL / 裸域 / 口令 / 提取码正则（严格对齐 m2-extract-clean 契约）
_HTTP_URL_RE = re.compile(
    r"https?://[^\s<>\"'`\u3000\u4e00-\u9fff\uff00-\uffef【】《》「」『』，。；！？、]+",
    re.I,
)
_BARE_DOMAIN_RE = re.compile(
    r"(?<![A-Za-z0-9@/_.-])"
    r"((?:github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[^\s<>\"'`\u3000\u4e00-\u9fff\uff00-\uffef]*)?)"
    r"|(?:(?:pan|yun)\.baidu\.com/(?:s|share)/[A-Za-z0-9_?=&%-]+)"
    r"|(?:pan\.quark\.cn/s/[A-Za-z0-9_?=&%-]+)"
    r"|(?:(?:drive|fast)\.uc\.cn/s/[A-Za-z0-9_?=&%-]+)"
    r"|(?:pan\.xunlei\.com/s/[A-Za-z0-9_?=&%-]+)"
    r"|(?:(?:www\.)?(?:alipan|aliyundrive)\.com/s/[A-Za-z0-9_?=&%-]+)"
    r"|(?:(?:caiyun|yun)\.139\.com/(?:m/i\?|w/i/|#/)[^\s<>\"'`\u3000\u4e00-\u9fff\uff00-\uffef]+)"
    r"|(?:(?:www\.)?(?:123pan|123684|123865|123912|123592)\.(?:com|cn)/s/[^\s<>\"'`\u3000\u4e00-\u9fff\uff00-\uffef]+)"
    r"|(?:(?:x|twitter)\.com/[A-Za-z0-9_]+/status/\d+)"
    r"|(?:t\.me/[A-Za-z0-9_/+]{3,80}))",
    re.I,
)
_TRAILING_CHARS = ".,;:!?]}>'\"，。；：！？）】》」』…、"

_QUARK_TOKEN_RE = re.compile(r"(/~[A-Za-z0-9]{6,24}~:/?)")
_BAIDU_TOKEN_RE = re.compile(
    r"(?:复制这段内容后打开百度网盘|打开百度网盘App|百度网盘口令)[^\n]{0,40}?([A-Za-z0-9]{6,20})",
    re.I,
)

_EXPLICIT_CODE_RE = re.compile(
    r"(?:(?:提取码|提取碼|访问码|提取密码|分享码|密码|口令|(?<![邀请验证代编号条暗识维解源乱机注册激活兑换优惠])码)\s*[:：=＝]?"
    r"|(?<![A-Za-z])(?:pwd|passcode|password|code)\s*[:：=＝])"
    r"\s*[\"“'‘【\[(（]?\s*([A-Za-z0-9]{4,8})(?![A-Za-z0-9])",
    re.I,
)
_BARE_4_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z0-9]{4})(?![A-Za-z0-9])")
_BARE_STOPWORDS = frozenset({
    "test", "done", "http", "true", "null", "none", "demo", "free", "code", "link",
    "file", "json", "yaml", "html", "docx", "xlsx", "pptx", "webp", "jpeg", "pngs",
    "utf8", "beta", "open", "info", "help", "note", "list", "data", "page", "view",
    "like", "good", "nice", "cool", "haha", "yeah", "okay", "sure", "wait", "time",
    "work", "home", "chat", "send", "save", "copy", "auto", "sync", "init", "main",
})
_FAKE_SEQ_4 = frozenset({
    "0000", "1111", "2222", "3333", "4444", "5555", "6666", "7777", "8888", "9999",
    "1234", "2345", "3456", "4567", "5678", "6789", "9876", "8765", "4321", "0123",
    "aaaa", "bbbb", "cccc", "xxxx", "zzzz",
})

_NETDISK_HOST_MAP: dict[str, str] = {
    "pan.quark.cn": "quark",
    "pan.baidu.com": "baidu",
    "yun.baidu.com": "baidu",
    "drive.uc.cn": "uc",
    "fast.uc.cn": "uc",
    "pan.xunlei.com": "xunlei",
    "www.alipan.com": "aliyun",
    "alipan.com": "aliyun",
    "www.aliyundrive.com": "aliyun",
    "aliyundrive.com": "aliyun",
    "caiyun.139.com": "caiyun",
    "yun.139.com": "caiyun",
    "drive.google.com": "google_drive",
    "www.123pan.com": "123pan",
    "123pan.com": "123pan",
    "www.123pan.cn": "123pan",
    "123pan.cn": "123pan",
    "www.123684.com": "123pan",
    "123684.com": "123pan",
    "www.123865.com": "123pan",
    "123865.com": "123pan",
    "www.123912.com": "123pan",
    "123912.com": "123pan",
    "www.123592.com": "123pan",
    "123592.com": "123pan",
    "www.ilanzou.com": "lanzou",
    "ilanzou.com": "lanzou",
    "cloud.189.cn": "tianyi",
    "h5.cloud.189.cn": "tianyi",
    "115.com": "115",
    "115cdn.com": "115",
    "anxia.com": "115",
    "guangya.com": "guangya",
    "www.guangya.com": "guangya",
    "pan.wkbrowser.com": "wukong",
    "mypikpak.com": "pikpak",
    "www.feijipan.com": "other_netdisk",
    "feijipan.com": "other_netdisk",
    "www.wenshushu.cn": "other_netdisk",
    "wenshushu.cn": "other_netdisk",
    "share.weiyun.com": "other_netdisk",
    "www.weiyun.com": "other_netdisk",
    "weiyun.com": "other_netdisk",
    "www.dropbox.com": "other_netdisk",
    "dropbox.com": "other_netdisk",
    "mega.nz": "other_netdisk",
    "cowtransfer.com": "other_netdisk",
    "1drv.ms": "other_netdisk",
    "onedrive.live.com": "other_netdisk",
    "pan.wo.cn": "other_netdisk",
}
_LANZOU_HOST_RE = re.compile(r"(?:^|\.)(?:i?lanzou[a-z]?|lanzn|woozooo)\.com$", re.I)
_M123_HOST_RE = re.compile(r"(?:^|\.)mshare\.123pan\.cn$", re.I)

_NOISE_HOSTS = frozenset({
    "vc.feishu.cn", "meetings.feishu.cn", "meeting.tencent.com", "zoom.us",
    "todesk.com", "sunlogin.oray.com", "uuyc.163.com", "anydesk.com", "teamviewer.com",
    "qlogo.cn", "qpic.cn", "wx.qlogo.cn", "thirdwx.qlogo.cn", "mmsns.qpic.cn",
    "avatars.githubusercontent.com", "pbs.twimg.com", "abs.twimg.com",
})
_NOISE_EXT_RE = re.compile(r"\.(?:png|jpe?g|gif|webp|ico|svg|bmp|woff2?|ttf|css)(?:$|[?#])", re.I)
_SHORT_HOSTS = frozenset({"t.cn", "bit.ly", "tinyurl.com", "dwz.cn", "url.cn", "suo.im", "b23.tv", "u.jd.com"})
_X_HOSTS = frozenset({
    "x.com", "twitter.com", "mobile.twitter.com", "mobile.x.com",
    "fxtwitter.com", "vxtwitter.com", "fixupx.com", "fixvx.com",
})
_VIDEO_HOSTS = frozenset({
    "bilibili.com", "youtube.com", "youtu.be", "douyin.com", "iesdouyin.com",
    "kuaishou.com", "v.qq.com", "vimeo.com", "tiktok.com", "channels.weixin.qq.com",
})
_DOC_HOSTS = frozenset({
    "feishu.cn", "larksuite.com", "larkoffice.com", "docs.qq.com", "doc.weixin.qq.com",
    "yuque.com", "notion.so", "notion.site", "shimo.im", "kdocs.cn", "docs.google.com", "wolai.com",
})
_PAN_SEARCH_HINTS = ("pansearch", "panso", "pansou", "alipansou", "upyunso", "qkpanso", "hunhepan", "pan666", "qupansou")
_TOOL_SITE_HINTS = ("huggingface.co", "civitai.com", "replicate.com", "vercel.app", "streamlit.app", "figma.com", "canva.com")
_TECH_SITE_HINTS = ("arxiv.org", "docs.", "developer.", "readthedocs.io", "medium.com", "substack.com", "juejin.cn", "zhihu.com", "csdn.net")

# 疑似线索识别规则（无明文链接时落入 kind='manual_lead'）
_LEAD_REPLY_RE = re.compile(
    r"(?:回复|私信|评论区|关注|后台回复|公众号回复)[^\n]{0,20}(?:领|获取|拿|发|关键词|网盘|资料|合集|资源|链接)"
    r"|(?:关键词|暗号)\s*[:：]?\s*[^\s]{1,16}[^\n]{0,16}(?:领|网盘|资源|资料)",
    re.I,
)
_NETDISK_HINT_RE = re.compile(
    r"(?:夸克|百度网盘|百度盘|阿里云盘|阿里盘|迅雷云盘|迅雷盘|123云盘|123盘|蓝奏云|天翼云盘|移动云盘|"
    r"UC网盘|网盘|提取码|口令|扫码领|二维码领|资源合集|资料包)",
    re.I,
)
_CARD_RESOURCE_RE = re.compile(
    r"(?:网盘|资料|资源|合集|工具|插件|教程|模板|电子书|开源|下载|领取|素材|笔刷|字体|模型|提示词|软件|小程序)",
    re.I,
)
_TRUNCATED_URL_RE = re.compile(r"(?:https?://\S+|\b[a-z0-9.-]+\.[a-z]{2,}/\S*)(?:\.\.\.|…)", re.I)

_DEFAULT_TRACKS_DATA: dict[str, Any] = {
    "tracks": [
        {"id": "ai_tools", "name": "AI 与效率工具", "description": "大模型、工作流与效率插件",
         "keywords": ["ai", "llm", "agent", "mcp", "prompt", "comfyui", "ollama", "提示词", "工作流", "智能体", "插件"]},
        {"id": "dev_opensource", "name": "开发与开源项目", "description": "开源仓库、框架与部署脚本",
         "keywords": ["github", "sdk", "cli", "docker", "python", "typescript", "开源", "源码", "框架", "脚本"]},
        {"id": "design_creative", "name": "设计与视听创作", "description": "设计素材、绘画、字体与音视频",
         "keywords": ["design", "figma", "blender", "lora", "设计", "插画", "绘画", "视频", "字体", "素材", "模板"]},
        {"id": "content_growth", "name": "内容创作与运营增长", "description": "图文排版、自媒体运营与增长",
         "keywords": ["seo", "公众号", "自媒体", "图文", "文案", "运营", "增长", "选题", "复盘"]},
        {"id": "knowledge_resources", "name": "教程文档与资料合集", "description": "电子书、教程、论文与资料包",
         "keywords": ["tutorial", "ebook", "dataset", "教程", "电子书", "文档", "资料", "合集", "课程", "指南"]},
        {"id": "business_commerce", "name": "商业产品与行业研究", "description": "独立产品、电商与行业报告",
         "keywords": ["saas", "电商", "供应链", "出海", "行业报告", "调研", "独立开发"]},
    ],
    "risk_keywords": [
        "破解版", "破解补丁", "免激活", "激活工具", "注册机", "盗版", "盗卖",
        "外挂", "木马", "后门", "黑产", "灰产", "社工库", "接码平台", "刷单",
        "洗钱", "赌博", "博彩", "钓鱼站点", "账号贩卖", "crack", "keygen", "pirated",
    ],
    "high_risk_group_keywords": list(DEFAULT_HIGH_RISK_GROUP_KEYWORDS),
}


# ---------------------------------------------------------------- 优雅契约导入 + 兜底实现

def _balance_parens(url: str) -> str:
    while url.endswith(")") and url.count(")") > url.count("("):
        url = url[:-1]
    return url


def _fallback_extract_urls(text: str) -> list[str]:
    raw = str(text or "")
    out: list[str] = []
    seen: set[str] = set()
    for m in _HTTP_URL_RE.finditer(raw):
        u = _balance_parens(m.group(0).rstrip(_TRAILING_CHARS))
        if len(u) > 10 and u not in seen:
            seen.add(u)
            out.append(u)
    # 剥离已有 http(s) 区间后再扫高置信裸域，避免把已提过的 URL 片段重复抽出
    stripped = _HTTP_URL_RE.sub(" ", raw)
    for m in _BARE_DOMAIN_RE.finditer(stripped):
        cand = _balance_parens(m.group(1).rstrip(_TRAILING_CHARS))
        full = "https://" + cand
        if full not in seen:
            seen.add(full)
            out.append(full)
    return out


def _fallback_canonicalize_url(url: str) -> str:
    raw = str(url or "").strip().strip("<>").rstrip(_TRAILING_CHARS)
    if not raw:
        return ""
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", raw):
        raw = "https://" + raw
    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        return raw
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return raw
    port = parts.port
    netloc = host
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        netloc = f"{host}:{port}"

    # 严格保留 Base62 路径与查询参数大小写！仅规范化尾部斜杠
    path = parts.path or ""
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    # 仅剥离常见跟踪参数；其余查询参数严格保留原大小写
    qpairs: list[tuple[str, str]] = []
    for k, v in parse_qsl(parts.query, keep_blank_values=False):
        kl = k.lower()
        if kl.startswith("utm_") or kl in _TRACKING_QUERY_EXACT:
            continue
        qpairs.append((k, v))
    query = urlencode(qpairs, doseq=True)

    # 移动云盘 SPA 保留 #/ 路由，仅剥离 #提取码: 伪锚点
    frag = parts.fragment or ""
    if host in ("yun.139.com", "caiyun.139.com") and frag.startswith("/"):
        frag = re.sub(r"[#&]?(?:提取码|密码|访问码)[:：=]?[A-Za-z0-9]{4,8}.*$", "", frag)
    else:
        frag = ""

    return urlunsplit((scheme, netloc, path, query, frag))


def _fallback_extract_share_tokens(text: str) -> list[dict[str, str]]:
    raw = str(text or "")
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for m in _QUARK_TOKEN_RE.finditer(raw):
        tok = m.group(1).strip()
        if not tok.endswith("/"):
            tok += "/"
        key = ("quark", tok)
        if key not in seen:
            seen.add(key)
            out.append({"provider": "quark", "token": tok, "raw": m.group(0)})
    for m in _BAIDU_TOKEN_RE.finditer(raw):
        tok = m.group(1).strip()
        key = ("baidu", tok)
        if key not in seen:
            seen.add(key)
            out.append({"provider": "baidu", "token": tok, "raw": m.group(0)})
    return out


def _is_valid_bare_code(code: str) -> bool:
    if len(code) != 4 or not code.isalnum():
        return False
    low = code.lower()
    if low in _BARE_STOPWORDS or low in _FAKE_SEQ_4:
        return False
    if len(set(low)) == 1:
        return False
    if code.isdigit():
        val = int(code)
        if 2020 <= val <= 2035:
            return False
    return True


def _fallback_extract_passcode(text: str, *, strict_bare: bool = False) -> tuple[str | None, str]:
    raw = str(text or "").strip()
    if not raw:
        return None, "none"
    m = _EXPLICIT_CODE_RE.search(raw)
    if m:
        return m.group(1), "explicit"
    if strict_bare:
        for bm in _BARE_4_RE.finditer(raw):
            cand = bm.group(1)
            if _is_valid_bare_code(cand):
                return cand, "inferred"
    return None, "none"


def _fallback_detect_netdisk_provider(url: str) -> str | None:
    try:
        parts = urlsplit(_fallback_canonicalize_url(url))
    except ValueError:
        return None
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return None
    if host in _NETDISK_HOST_MAP:
        return _NETDISK_HOST_MAP[host]
    if _M123_HOST_RE.search(host):
        return "123pan"
    if _LANZOU_HOST_RE.search(host):
        return "lanzou"
    if host.endswith(".115.com") or host.endswith(".115cdn.com"):
        return "115"
    if host.endswith(".baidu.com") and (parts.path or "").startswith(("/s/", "/share/")):
        return "baidu"
    return None


def _fallback_classify_link_v2(url: str) -> tuple[str, str | None]:
    cu = _fallback_canonicalize_url(url)
    try:
        parts = urlsplit(cu)
    except ValueError:
        return "web", None
    host = (parts.hostname or "").lower().rstrip(".")
    path = parts.path or "/"
    if not host:
        return "web", None
    if host in _NOISE_HOSTS or any(host.endswith("." + h) for h in _NOISE_HOSTS):
        return "noise", "meeting_or_cdn"
    if _NOISE_EXT_RE.search(path):
        return "noise", "static_asset"
    prov = _fallback_detect_netdisk_provider(cu)
    if prov:
        return "netdisk", prov
    if host in ("github.com", "www.github.com", "raw.githubusercontent.com", "gist.github.com"):
        return "github", "repo"
    if host in _X_HOSTS:
        return "x", "tweet"
    if host == "mp.weixin.qq.com" and (path.startswith("/s") or path.startswith("/mp/appmsg")):
        return "wechat_article", "article"
    if host in ("t.me", "telegram.me"):
        return "tg_channel", "telegram"
    if host in _SHORT_HOSTS:
        return "short", host
    if any(h in host for h in _PAN_SEARCH_HINTS):
        return "pan_search", host
    if any(host == h or host.endswith("." + h) for h in _VIDEO_HOSTS) or (
        host == "weixin.qq.com" and path.startswith("/sph/")
    ):
        return "video", host
    if any(host == h or host.endswith("." + h) for h in _DOC_HOSTS):
        if host.endswith("feishu.cn") and not re.match(
            r"^/(?:docx|docs|doc|wiki|sheets|sheet|base|mindnotes|slides|file|drive|minutes|share)/",
            path,
            re.I,
        ):
            return "web", None
        return "doc", host
    if any(h in host for h in _TOOL_SITE_HINTS):
        return "tool_site", host
    if any(h in host for h in _TECH_SITE_HINTS):
        return "tech_site", host
    return "web", None


def _call_canonicalize_url(url: str) -> str:
    try:
        from bureau.core import textutil as _tu
        fn = getattr(_tu, "canonicalize_url", None)
        if callable(fn):
            res = str(fn(url) or "").strip()
            if res:
                return res
    except Exception:  # noqa: BLE001
        pass
    return _fallback_canonicalize_url(url)


def _call_extract_urls(text: str) -> list[str]:
    try:
        from bureau.core import textutil as _tu
        # 仅当 textutil 已落地 M2 canonicalize_url 时，说明 extract_urls 已同步升级支持 CJK 边界与裸域
        if hasattr(_tu, "canonicalize_url") and callable(getattr(_tu, "extract_urls", None)):
            return list(_tu.extract_urls(text or ""))
    except Exception:  # noqa: BLE001
        pass
    return _fallback_extract_urls(text)


def _call_extract_share_tokens(text: str) -> list[dict[str, str]]:
    try:
        from bureau.core import textutil as _tu
        fn = getattr(_tu, "extract_share_tokens", None)
        if callable(fn):
            return list(fn(text or ""))
    except Exception:  # noqa: BLE001
        pass
    return _fallback_extract_share_tokens(text)


def _call_extract_passcode(text: str, *, strict_bare: bool = False) -> tuple[str | None, str]:
    try:
        from bureau.core import textutil as _tu
        fn = getattr(_tu, "extract_passcode", None)
        if callable(fn):
            code, conf = fn(text or "", strict_bare=strict_bare)
            return (str(code).strip() or None) if code else None, str(conf or "none")
    except Exception:  # noqa: BLE001
        pass
    return _fallback_extract_passcode(text, strict_bare=strict_bare)


def _call_detect_netdisk_provider(url: str) -> str | None:
    try:
        from bureau.research import links as _rl
        fn = getattr(_rl, "detect_netdisk_provider", None)
        if callable(fn):
            res = fn(url)
            if res:
                return str(res).strip().lower()
    except Exception:  # noqa: BLE001
        pass
    return _fallback_detect_netdisk_provider(url)


def _call_classify_link_v2(url: str) -> tuple[str, str | None]:
    try:
        from bureau.research import links as _rl
        fn = getattr(_rl, "classify_link_v2", None)
        if callable(fn):
            k, sub = fn(url)
            if k:
                return str(k).strip().lower(), (str(sub).strip() if sub else None)
    except Exception:  # noqa: BLE001
        pass
    return _fallback_classify_link_v2(url)


# ---------------------------------------------------------------- 脱敏与规范化工具

def mask_sender_name(name: str) -> str:
    raw = str(name or "").strip()
    if not raw:
        return "匿名群友"
    cleaned, _ = desensitize(raw, _PII_KINDS)
    cleaned = cleaned.strip()
    if not cleaned:
        return "匿名群友"
    if len(cleaned) <= 1:
        return cleaned + "*"
    if len(cleaned) == 2:
        return cleaned[0] + "*"
    return cleaned[0] + "*" * min(2, len(cleaned) - 2) + cleaned[-1]


def safe_context_snippet(text: str, max_len: int = 300) -> str:
    cleaned, _ = desensitize(collapse_ws(text or ""), _PII_KINDS)
    return truncate(cleaned, max_len)


def _extract_url_passcode(url: str) -> str | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    for k, v in parse_qsl(parts.query, keep_blank_values=False):
        if k.lower() in _NETDISK_PASSCODE_PARAMS | {"code", "pass"}:
            val = v.strip()
            if re.fullmatch(r"[A-Za-z0-9]{3,12}", val):
                return val
    if parts.fragment:
        m = re.search(r"(?:提取码|密码|访问码|pwd)\s*[:：=]?\s*([A-Za-z0-9]{4,8})", parts.fragment, re.I)
        if m:
            return m.group(1)
    return None


def _strip_netdisk_passcode_param(norm_url: str) -> str:
    """对网盘链接剥离已抽出的 pwd 等参数，使带 pwd 与不带 pwd 的同一分享链接聚合为同一资产，严格保留路径大小写。"""
    try:
        parts = urlsplit(norm_url)
    except ValueError:
        return norm_url
    if not parts.query:
        return norm_url
    kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False) if k.lower() not in _NETDISK_PASSCODE_PARAMS]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(kept, doseq=True), parts.fragment))


def _is_ignored_or_truncated_url(url: str) -> bool:
    u = (url or "").strip()
    if not u or u.endswith(("...", "…")) or "..." in u or "…" in u:
        return True
    try:
        parts = urlsplit(u if "://" in u else "https://" + u)
    except ValueError:
        return True
    if parts.scheme.lower() not in ("http", "https"):
        return True
    host = (parts.hostname or "").lower().rstrip(".")
    if not host or "." not in host or host in _IGNORED_HOSTS:
        return True
    return False


def _same_sender(m1: dict[str, Any], m2: dict[str, Any]) -> bool:
    s1_id = str(m1.get("sender_id") or "").strip()
    s2_id = str(m2.get("sender_id") or "").strip()
    if s1_id and s2_id:
        return s1_id == s2_id
    s1_name = str(m1.get("sender_name") or "").strip()
    s2_name = str(m2.get("sender_name") or "").strip()
    return bool(s1_name and s2_name and s1_name == s2_name)


def _context_around_url(text: str, raw_url: str) -> str:
    body = str(text or "")
    idx = body.find(raw_url)
    if idx < 0:
        return body
    after = body[idx + len(raw_url):]
    nxt = _HTTP_URL_RE.search(after)
    end = idx + len(raw_url) + (nxt.start() if nxt else min(len(after), 180))
    start = max(0, idx - 60)
    return body[start:end]


_PROVIDER_LABELS: dict[str, str] = {
    "quark": "夸克网盘",
    "baidu": "百度网盘",
    "uc": "UC 网盘",
    "xunlei": "迅雷云盘",
    "aliyun": "阿里云盘",
    "caiyun": "移动云盘",
    "google_drive": "Google Drive",
    "123pan": "123 云盘",
    "lanzou": "蓝奏云",
    "tianyi": "天翼云盘",
    "115": "115 网盘",
    "guangya": "光鸭云盘",
    "wukong": "悟空网盘",
    "pikpak": "PikPak",
    "other_netdisk": "网盘",
}


def _default_link_title(norm_url: str, kind: str, provider: str | None, context_text: str) -> str:
    clause = first_clause(safe_context_snippet(context_text, 120), max_len=48)
    if clause and len(clause) >= 4:
        return clause
    try:
        parts = urlsplit(norm_url)
        host = (parts.hostname or "").lower().removeprefix("www.")
        segs = [s for s in (parts.path or "").split("/") if s]
    except ValueError:
        host, segs = "", []
    if kind == "github" and len(segs) >= 2:
        return f"{segs[0]}/{segs[1]}"
    if kind == "x" and segs:
        return f"X · @{segs[0]}"
    if kind == "netdisk":
        label = _PROVIDER_LABELS.get((provider or "").lower(), provider or "网盘")
        return f"{label} 分享"
    if kind == "wechat_article":
        return "公众号文章"
    if kind == "tg_channel" and segs:
        return f"Telegram · @{segs[0]}"
    return host or norm_url[:48]


# ---------------------------------------------------------------- tracks.yaml 配置加载与规则打标

def load_tracks_config(config_dir: Path | str | None = None) -> dict[str, Any]:
    """优先加载 config/tracks.yaml，不存在时回退 config/tracks.example.yaml，再回退开源中性默认表。"""
    cdir = Path(config_dir) if config_dir is not None else resolve_paths().config
    candidates = [
        cdir / "tracks.yaml",
        cdir / "tracks.example.yaml",
        PROJECT_ROOT / "config" / "tracks.example.yaml",
    ]
    raw: dict[str, Any] = {}
    source_path = ""
    for p in candidates:
        if p.is_file():
            try:
                loaded = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
                if isinstance(loaded, dict):
                    raw = loaded
                    source_path = str(p)
                    break
            except Exception as exc:  # noqa: BLE001
                log.warning("读取赛道词表失败 %s：%s", p, exc)
    tracks = raw.get("tracks") if isinstance(raw.get("tracks"), list) else _DEFAULT_TRACKS_DATA["tracks"]
    risk_kws = raw.get("risk_keywords") if isinstance(raw.get("risk_keywords"), list) else _DEFAULT_TRACKS_DATA["risk_keywords"]
    high_risk = (
        raw.get("high_risk_group_keywords")
        if isinstance(raw.get("high_risk_group_keywords"), list)
        else _DEFAULT_TRACKS_DATA["high_risk_group_keywords"]
    )
    clean_tracks: list[dict[str, Any]] = []
    for t in tracks:
        if not isinstance(t, dict):
            continue
        tid = str(t.get("id") or "").strip()
        tname = str(t.get("name") or tid).strip()
        kws = [str(k).strip() for k in (t.get("keywords") or []) if str(k).strip()]
        if tid:
            clean_tracks.append({
                "id": tid,
                "name": tname,
                "description": str(t.get("description") or "").strip(),
                "keywords": kws,
            })
    return {
        "source_path": source_path,
        "tracks": clean_tracks,
        "risk_keywords": [str(k).strip() for k in risk_kws if str(k).strip()],
        "high_risk_group_keywords": [str(k).strip() for k in high_risk if str(k).strip()],
    }


def match_tracks_and_risk(
    text: str,
    tracks_cfg: dict[str, Any],
) -> tuple[list[str], str]:
    """纯规则匹配 biz_tracks 与风控 risk_flag（命中违禁/破解/盗版词打 'blocked'）。"""
    hay = (text or "").lower()
    if not hay:
        return [], "none"
    matched_tracks: list[str] = []
    for t in tracks_cfg.get("tracks") or []:
        tid = str(t.get("id") or "").strip()
        if not tid:
            continue
        for kw in t.get("keywords") or []:
            if kw.lower() in hay:
                matched_tracks.append(tid)
                break
    risk_flag = "none"
    for rk in tracks_cfg.get("risk_keywords") or []:
        if rk.lower() in hay:
            risk_flag = "blocked"
            break
    return matched_tracks, risk_flag


# ---------------------------------------------------------------- 附件与引用提取

def _extract_attachment_entries(attachments: Any) -> list[tuple[str, str]]:
    """从附件列表中提取 (url_or_text, title_hint)。"""
    atts = jload(attachments, []) if isinstance(attachments, str) else attachments
    if not isinstance(atts, list):
        return []
    out: list[tuple[str, str]] = []
    for att in atts:
        if not isinstance(att, dict):
            continue
        title = str(att.get("title") or "").strip()
        u = str(att.get("url") or "").strip()
        if u:
            out.append((u, title))
        extra = att.get("extra") if isinstance(att.get("extra"), dict) else {}
        for k in ("url", "link", "href", "desc", "description", "summary", "text", "xml"):
            v = extra.get(k)
            if isinstance(v, str) and v.strip():
                out.append((v.strip(), title))
    return out


def _resolve_quote_urls(store: Any, msg: dict[str, Any], conf: int) -> tuple[list[str], str]:
    """扫描 quote_text；若存在残链且带 reply_to，回查同群同密级原消息补全。"""
    quote = str(msg.get("quote_text") or "").strip()
    if not quote:
        return [], ""
    found = [u for u in _call_extract_urls(quote) if not _is_ignored_or_truncated_url(u)]
    needs_lookup = bool(_TRUNCATED_URL_RE.search(quote)) or not found
    reply_to = str(msg.get("reply_to") or "").strip()
    enriched_context = quote
    if reply_to and needs_lookup:
        orig = store.db.query_one(
            "SELECT m.text, m.attachments, MAX(m.confidential, COALESCE(g.confidential, 0)) AS eff_conf "
            "FROM messages m LEFT JOIN groups g ON g.key = m.group_key "
            "WHERE m.group_key=? AND m.native_id=?",
            (msg.get("group_key") or "", reply_to),
        )
        if orig is not None and int(orig.get("eff_conf") or 0) <= conf:
            orig_text = str(orig.get("text") or "")
            enriched_context = f"{quote} | 原消息: {orig_text}" if orig_text else quote
            for u in _call_extract_urls(orig_text):
                if not _is_ignored_or_truncated_url(u) and u not in found:
                    found.append(u)
            for chunk, _t in _extract_attachment_entries(orig.get("attachments")):
                for u in _call_extract_urls(chunk):
                    if not _is_ignored_or_truncated_url(u) and u not in found:
                        found.append(u)
    return found, enriched_context


def _detect_manual_lead(
    store: Any,
    msg: dict[str, Any],
    conf: int,
) -> tuple[str, str] | None:
    """识别无明文 URL/口令时的疑似线索：(sub_kind, title)。"""
    text = str(msg.get("text") or "").strip()
    kind = str(msg.get("kind") or "text").lower()
    atts = jload(msg.get("attachments"), []) if isinstance(msg.get("attachments"), str) else (msg.get("attachments") or [])
    if not isinstance(atts, list):
        atts = []

    # 1. 小程序 / 卡片消息线索
    card_titles = [
        str(a.get("title") or "").strip()
        for a in atts
        if isinstance(a, dict) and str(a.get("kind") or "").lower() == "card"
    ]
    if kind == "card" or card_titles:
        card_blob = " ".join([text, *card_titles])
        if _CARD_RESOURCE_RE.search(card_blob):
            title = next((t for t in card_titles if t), "") or first_clause(safe_context_snippet(text, 80), 40) or "小程序资源卡片"
            return "miniprogram_card", title

    # 2. “回复/关键词领网盘”线索
    if text and _LEAD_REPLY_RE.search(text):
        return "keyword_reply", first_clause(safe_context_snippet(text, 80), 48) or "关键词领取线索"

    # 3. 图片消息邻近网盘词线索
    has_image = kind == "image" or any(
        isinstance(a, dict) and str(a.get("kind") or "").lower() == "image" for a in atts
    )
    if has_image:
        if _NETDISK_HINT_RE.search(text):
            return "image_netdisk_hint", first_clause(safe_context_snippet(text, 80), 48) or "疑似网盘二维码/截图"
        gkey = str(msg.get("group_key") or "")
        ts = int(msg.get("ts") or 0)
        mid = msg.get("id")
        if gkey and ts > 0:
            neighbors = store.db.query(
                "SELECT id, sender_id, sender_name, text, confidential FROM messages "
                "WHERE group_key=? AND ts>=? AND ts<=? AND confidential=? ORDER BY ts ASC, id ASC LIMIT 20",
                (gkey, ts - _IMAGE_HINT_WINDOW_SEC, ts + _IMAGE_HINT_WINDOW_SEC, conf),
            )
            for nb in neighbors:
                if mid is not None and int(nb["id"]) == int(mid):
                    continue
                if not _same_sender(msg, nb):
                    continue
                nb_text = str(nb.get("text") or "")
                if _NETDISK_HINT_RE.search(nb_text):
                    return "image_netdisk_hint", first_clause(safe_context_snippet(nb_text, 80), 48) or "疑似网盘二维码/截图"
    return None


def _is_bare_passcode_candidate_message(text: str) -> bool:
    t = str(text or "").strip()
    if not t or _HTTP_URL_RE.search(t) or _BARE_DOMAIN_RE.search(t):
        return False
    compact = re.sub(r"[\s:：,，.。!！?？()（）【】\[\]\"'“”‘’-]+", "", t)
    return 4 <= len(compact) <= 16


# ---------------------------------------------------------------- 核心提取写入逻辑

def _upsert_url_record(
    store: Any,
    raw_url: str,
    *,
    context_text: str,
    title_hint: str = "",
    message_id: int | None = None,
    group_key: str = "",
    group_name: str = "",
    platform: str = "",
    sender_masked: str = "",
    sent_at: str = "",
    source_field: str = "text",
    confidential: int = 0,
    tracks_cfg: dict[str, Any],
    explicit_code: str | None = None,
    meta: dict[str, Any] | None = None,
    parent_link_id: int | None = None,
    hop_depth: int = 0,
) -> tuple[int, bool, bool, str, bool]:
    """将单个 URL 规范化、分类、规则打标后写入金库。返回 (link_id, link_created, mention_created, kind, has_passcode)。"""
    norm_u = _call_canonicalize_url(raw_url)
    kind, sub_or_prov = _call_classify_link_v2(norm_u)
    provider: str | None = None
    sub_kind: str | None = sub_or_prov
    if kind == "netdisk":
        provider = _call_detect_netdisk_provider(norm_u) or sub_or_prov or "other_netdisk"
        sub_kind = provider

    code: str | None = (explicit_code or "").strip() or None
    code_conf = "explicit" if code else "none"
    if kind == "netdisk":
        if not code:
            url_code = _extract_url_passcode(raw_url) or _extract_url_passcode(norm_u)
            if url_code:
                code, code_conf = url_code, "explicit"
        if not code:
            local_ctx = _context_around_url(context_text, raw_url)
            c2, cf2 = _call_extract_passcode(local_ctx, strict_bare=False)
            if c2:
                code, code_conf = c2, cf2
        norm_u = _strip_netdisk_passcode_param(norm_u)

    title = (title_hint or "").strip() or _default_link_title(norm_u, kind, provider, context_text)
    snippet = safe_context_snippet(context_text, 300)
    match_blob = f"{title} {norm_u} {snippet} {group_name}"
    tracks, risk_flag = match_tracks_and_risk(match_blob, tracks_cfg)

    link_id, link_created = store.upsert_extracted_link(
        norm_u,
        raw_url=raw_url,
        kind=kind,
        sub_kind=sub_kind,
        provider=provider,
        passcode=code,
        passcode_confidence=code_conf,
        parent_link_id=parent_link_id,
        hop_depth=hop_depth,
        title=title,
        meta=meta,
        risk_flag=risk_flag,
        biz_tracks=tracks,
        seen_at=sent_at,
    )
    _, mention_created = store.upsert_link_mention(
        link_id,
        message_id=message_id,
        group_key=group_key,
        group_name=group_name,
        platform=platform,
        sender_masked=sender_masked,
        sent_at=sent_at,
        source_field=source_field,
        extract_code=code,
        context_snippet=snippet,
        confidential=confidential,
        passcode_confidence=code_conf,
    )
    return link_id, link_created, mention_created, kind, bool(code)


def _upsert_token_record(
    store: Any,
    token_obj: dict[str, str],
    *,
    context_text: str,
    message_id: int | None = None,
    group_key: str = "",
    group_name: str = "",
    platform: str = "",
    sender_masked: str = "",
    sent_at: str = "",
    source_field: str = "text",
    confidential: int = 0,
    tracks_cfg: dict[str, Any],
    parent_link_id: int | None = None,
    hop_depth: int = 0,
) -> tuple[int, bool, bool, bool]:
    provider = str(token_obj.get("provider") or "quark").strip().lower()
    tok = str(token_obj.get("token") or "").strip()
    raw_tok = str(token_obj.get("raw") or tok).strip()
    norm_u = f"token://{provider}/{tok}"
    code, code_conf = _call_extract_passcode(context_text, strict_bare=False)
    snippet = safe_context_snippet(context_text, 300)
    title = first_clause(snippet, 48) or f"{provider} 口令分享"
    tracks, risk_flag = match_tracks_and_risk(f"{title} {snippet} {group_name}", tracks_cfg)

    link_id, link_created = store.upsert_extracted_link(
        norm_u,
        raw_url=raw_tok,
        host=f"{provider}.token",
        kind="netdisk",
        sub_kind=provider,
        provider=provider,
        passcode=code,
        passcode_confidence=code_conf,
        share_token=tok,
        parent_link_id=parent_link_id,
        hop_depth=hop_depth,
        title=title,
        risk_flag=risk_flag,
        biz_tracks=tracks,
        seen_at=sent_at,
    )
    _, mention_created = store.upsert_link_mention(
        link_id,
        message_id=message_id,
        group_key=group_key,
        group_name=group_name,
        platform=platform,
        sender_masked=sender_masked,
        sent_at=sent_at,
        source_field=source_field,
        extract_code=code,
        share_token=tok,
        context_snippet=snippet,
        confidential=confidential,
        passcode_confidence=code_conf,
    )
    return link_id, link_created, mention_created, bool(code)


def _bind_passcode_to_links(
    store: Any,
    link_ids: list[int],
    source_msg_id: int | None,
    code: str,
    confidence: str,
) -> int:
    """将跨消息匹配到的提取码安全回填到网盘链接与对应 mention。"""
    bound = 0
    with store.db.tx():
        for lid in link_ids:
            row = store.db.query_one(
                "SELECT passcode, passcode_confidence FROM extracted_links WHERE id=?",
                (int(lid),),
            )
            if row is None:
                continue
            cur_code = (row.get("passcode") or "").strip()
            cur_conf = str(row.get("passcode_confidence") or "none")
            # 绝不用 inferred 覆盖 explicit，也绝不覆写已有提取码
            if cur_code and not (cur_conf == "inferred" and confidence == "explicit"):
                continue
            store.db.execute(
                "UPDATE extracted_links SET passcode=?, passcode_confidence=? WHERE id=?",
                (code, confidence, int(lid)),
            )
            if source_msg_id is not None:
                store.db.execute(
                    "UPDATE link_mentions SET extract_code=COALESCE(NULLIF(extract_code, ''), ?) "
                    "WHERE link_id=? AND message_id=?",
                    (code, int(lid), int(source_msg_id)),
                )
            bound += 1
    return bound


def _try_db_lookback_passcode(
    store: Any,
    msg: dict[str, Any],
    conf: int,
    code: str,
    code_conf: str,
) -> int:
    """跨批次实时入库兜底：向数据库回查同群 ≤120 秒最近消息，严格确认同发送人/同密级且中间无其他网盘链打断。"""
    gkey = str(msg.get("group_key") or "")
    ts = int(msg.get("ts") or 0)
    mid = int(msg.get("id") or 0)
    if not gkey or ts <= 0:
        return 0
    recent = store.db.query(
        "SELECT id, group_key, sender_id, sender_name, ts, text, quote_text, attachments, confidential "
        "FROM messages "
        "WHERE group_key=? AND ts>=? AND (ts<? OR (ts=? AND id<?)) "
        "ORDER BY ts DESC, id DESC LIMIT 30",
        (gkey, ts - _CROSS_MSG_WINDOW_SEC, ts, ts, mid),
    )
    for prev in recent:
        prev_urls = _call_extract_urls(str(prev.get("text") or ""))
        for chunk, _t in _extract_attachment_entries(prev.get("attachments")):
            prev_urls.extend(_call_extract_urls(chunk))
        has_netdisk = any(
            not _is_ignored_or_truncated_url(u) and _call_classify_link_v2(_call_canonicalize_url(u))[0] == "netdisk"
            for u in prev_urls
        ) or bool(_call_extract_share_tokens(str(prev.get("text") or "")))
        if not has_netdisk:
            continue
        # 命中最近一条网盘消息：若发送人或密级不匹配，立即判定被他人/跨密级打断，停止回查！
        if int(prev.get("confidential") or 0) != conf or not _same_sender(prev, msg):
            return 0
        if ts - int(prev.get("ts") or 0) > _CROSS_MSG_WINDOW_SEC:
            return 0
        # 查出该原消息写入的无提取码网盘链接
        target_rows = store.db.query(
            "SELECT DISTINCT l.id FROM link_mentions lm "
            "JOIN extracted_links l ON l.id = lm.link_id "
            "WHERE lm.message_id=? AND l.kind='netdisk'",
            (int(prev["id"]),),
        )
        lids = [int(r["id"]) for r in target_rows]
        if lids:
            return _bind_passcode_to_links(store, lids, int(prev["id"]), code, code_conf)
        return 0
    return 0


def _process_messages_stream(
    store: Any,
    rows: list[dict[str, Any]],
    *,
    tracks_cfg: dict[str, Any],
    group_state: dict[str, dict[str, Any]] | None = None,
    allow_db_lookback: bool = False,
) -> dict[str, int]:
    """按时间升序流式处理一批白名单群消息，支持跨消息 120s 提取码精准防误绑。"""
    stats = {
        "messages_scanned": 0,
        "links_created": 0,
        "links_updated": 0,
        "mentions_created": 0,
        "manual_leads": 0,
        "passcodes_bound": 0,
    }
    state = group_state if group_state is not None else {}

    for msg in rows:
        stats["messages_scanned"] += 1
        gkey = str(msg.get("group_key") or "")
        gname = str(msg.get("group_name") or gkey)
        platform = str(msg.get("platform") or "")
        sent_at = str(msg.get("sent_at") or "")
        sender_masked = mask_sender_name(str(msg.get("sender_name") or ""))
        conf = 1 if int(msg.get("confidential") or 0) else 0
        mid = int(msg["id"]) if msg.get("id") is not None else None
        text = str(msg.get("text") or "")

        msg_netdisk_ids: list[int] = []
        msg_netdisk_has_code = False
        extracted_any = False

        # 1. text 正文提取
        text_urls = [u for u in _call_extract_urls(text) if not _is_ignored_or_truncated_url(u)]
        for u in text_urls:
            lid, lc, mc, kind, has_code = _upsert_url_record(
                store,
                u,
                context_text=text,
                message_id=mid,
                group_key=gkey,
                group_name=gname,
                platform=platform,
                sender_masked=sender_masked,
                sent_at=sent_at,
                source_field="text",
                confidential=conf,
                tracks_cfg=tracks_cfg,
            )
            extracted_any = True
            stats["links_created" if lc else "links_updated"] += 1
            stats["mentions_created"] += int(mc)
            if kind == "netdisk":
                msg_netdisk_ids.append(lid)
                msg_netdisk_has_code = msg_netdisk_has_code or has_code

        # 2. 夸克/百度中文口令提取
        tokens = _call_extract_share_tokens(text)
        for tok in tokens:
            lid, lc, mc, has_code = _upsert_token_record(
                store,
                tok,
                context_text=text,
                message_id=mid,
                group_key=gkey,
                group_name=gname,
                platform=platform,
                sender_masked=sender_masked,
                sent_at=sent_at,
                source_field="text",
                confidential=conf,
                tracks_cfg=tracks_cfg,
            )
            extracted_any = True
            stats["links_created" if lc else "links_updated"] += 1
            stats["mentions_created"] += int(mc)
            msg_netdisk_ids.append(lid)
            msg_netdisk_has_code = msg_netdisk_has_code or has_code

        # 3. quote_text 扫描（含 reply_to 残链回查补全）
        quote_urls, quote_ctx = _resolve_quote_urls(store, msg, conf)
        for u in quote_urls:
            lid, lc, mc, kind, has_code = _upsert_url_record(
                store,
                u,
                context_text=quote_ctx or text,
                message_id=mid,
                group_key=gkey,
                group_name=gname,
                platform=platform,
                sender_masked=sender_masked,
                sent_at=sent_at,
                source_field="quote_text",
                confidential=conf,
                tracks_cfg=tracks_cfg,
            )
            extracted_any = True
            stats["links_created" if lc else "links_updated"] += 1
            stats["mentions_created"] += int(mc)
            if kind == "netdisk":
                msg_netdisk_ids.append(lid)
                msg_netdisk_has_code = msg_netdisk_has_code or has_code

        # 4. attachments 扫描
        seen_att_u: set[str] = set()
        for chunk, atitle in _extract_attachment_entries(msg.get("attachments")):
            for u in _call_extract_urls(chunk):
                if _is_ignored_or_truncated_url(u) or u in seen_att_u:
                    continue
                seen_att_u.add(u)
                lid, lc, mc, kind, has_code = _upsert_url_record(
                    store,
                    u,
                    context_text=f"{atitle} {text}".strip(),
                    title_hint=atitle,
                    message_id=mid,
                    group_key=gkey,
                    group_name=gname,
                    platform=platform,
                    sender_masked=sender_masked,
                    sent_at=sent_at,
                    source_field="attachment",
                    confidential=conf,
                    tracks_cfg=tracks_cfg,
                )
                extracted_any = True
                stats["links_created" if lc else "links_updated"] += 1
                stats["mentions_created"] += int(mc)
                if kind == "netdisk":
                    msg_netdisk_ids.append(lid)
                    msg_netdisk_has_code = msg_netdisk_has_code or has_code

        # 5. 更新跨消息 120s 网盘滑窗状态 / 尝试绑定后续补发的提取码
        if msg_netdisk_ids:
            # 只要本群出现任何新网盘链，立即覆写该群最后一条网盘状态（严格打断更早的网盘链！）
            state[gkey] = {
                "msg": msg,
                "link_ids": list(dict.fromkeys(msg_netdisk_ids)),
                "has_passcode": msg_netdisk_has_code,
                "confidential": conf,
            }
        elif text:
            # 不含新网盘链：先检测是否携带提取码（明确引导词优先；极简短句走 strict_bare=True 标 inferred）
            cand_code, cand_conf = _call_extract_passcode(text, strict_bare=False)
            if not cand_code and _is_bare_passcode_candidate_message(text):
                cand_code, cand_conf = _call_extract_passcode(text, strict_bare=True)

            if cand_code:
                prev = state.get(gkey)
                bound = 0
                if prev is not None:
                    prev_msg = prev["msg"]
                    delta = int(msg.get("ts") or 0) - int(prev_msg.get("ts") or 0)
                    if (
                        0 <= delta <= _CROSS_MSG_WINDOW_SEC
                        and int(prev.get("confidential") or 0) == conf
                        and _same_sender(prev_msg, msg)
                        and not prev.get("has_passcode")
                    ):
                        bound = _bind_passcode_to_links(
                            store,
                            prev["link_ids"],
                            int(prev_msg["id"]) if prev_msg.get("id") is not None else None,
                            cand_code,
                            cand_conf,
                        )
                        if bound > 0 and cand_conf == "explicit":
                            prev["has_passcode"] = True
                elif allow_db_lookback:
                    bound = _try_db_lookback_passcode(store, msg, conf, cand_code, cand_conf)
                stats["passcodes_bound"] += bound

        # 6. 无任何明文链接/口令时，检测疑似线索写入 manual_lead
        if not extracted_any:
            lead = _detect_manual_lead(store, msg, conf)
            if lead is not None:
                sub_kind, lead_title = lead
                native_id = str(msg.get("native_id") or mid or "")
                lead_url = f"lead://msg/{gkey}/{native_id}"
                snippet = safe_context_snippet(text or lead_title, 300)
                tracks, risk_flag = match_tracks_and_risk(f"{lead_title} {snippet} {gname}", tracks_cfg)
                lid, lc = store.upsert_extracted_link(
                    lead_url,
                    raw_url=lead_url,
                    host="manual.lead",
                    kind="manual_lead",
                    sub_kind=sub_kind,
                    title=lead_title,
                    risk_flag=risk_flag,
                    biz_tracks=tracks,
                    seen_at=sent_at,
                )
                _, mc = store.upsert_link_mention(
                    lid,
                    message_id=mid,
                    group_key=gkey,
                    group_name=gname,
                    platform=platform,
                    sender_masked=sender_masked,
                    sent_at=sent_at,
                    source_field="manual_lead",
                    context_snippet=snippet,
                    confidential=conf,
                )
                stats["links_created" if lc else "links_updated"] += 1
                stats["mentions_created"] += int(mc)
                stats["manual_leads"] += 1

    return stats


# ---------------------------------------------------------------- 公开入口函数

def extract_links_for_message_ids(
    store: Any,
    message_ids: Iterable[int],
    *,
    config_dir: Path | str | None = None,
    batch_size: int = 200,
) -> dict[str, int]:
    """针对刚入库的白名单群消息 ID 列表做微批 Layer 1 抽链（供 insert_messages 后置调用）。"""
    ids = sorted({int(x) for x in message_ids if x is not None})
    total = {
        "messages_scanned": 0,
        "links_created": 0,
        "links_updated": 0,
        "mentions_created": 0,
        "manual_leads": 0,
        "passcodes_bound": 0,
    }
    if not ids:
        return total
    tracks_cfg = load_tracks_config(config_dir)
    step = max(1, min(int(batch_size or 200), 200))
    group_state: dict[str, dict[str, Any]] = {}

    for i in range(0, len(ids), step):
        part = ids[i: i + step]
        ph = ",".join("?" * len(part))
        rows = store.db.query(
            "SELECT m.*, COALESCE(NULLIF(g.alias, ''), g.name) AS group_name, "
            "MAX(m.confidential, g.confidential) AS confidential "
            "FROM messages m JOIN groups g ON g.key = m.group_key "
            f"WHERE m.id IN ({ph}) AND g.whitelisted = 1 "
            "ORDER BY m.ts ASC, m.id ASC",
            part,
        )
        if not rows:
            continue
        sub = _process_messages_stream(
            store,
            rows,
            tracks_cfg=tracks_cfg,
            group_state=group_state,
            allow_db_lookback=True,
        )
        for k, v in sub.items():
            total[k] += v
    return total


def extract_manual_paste(
    store: Any,
    text: str,
    *,
    source_title: str = "",
    source_url: str = "",
    config_dir: Path | str | None = None,
) -> dict[str, Any]:
    """手动粘贴正文一键挖链（供 POST /api/links/manual-paste 调用）。"""
    body = str(text or "").strip()
    if not body:
        return {"extracted": [], "count": 0}
    tracks_cfg = load_tracks_config(config_dir)
    sent_at = store.now_iso()
    parent_id: int | None = None
    hop_depth = 0
    src_url = str(source_url or "").strip()
    if src_url and not _is_ignored_or_truncated_url(src_url):
        parent_id, _, _, _, _ = _upsert_url_record(
            store,
            src_url,
            context_text=source_title or body[:200],
            title_hint=source_title,
            group_key="",
            group_name=source_title or "手动粘贴",
            platform="manual",
            sender_masked="手动录入",
            sent_at=sent_at,
            source_field="manual_paste",
            confidential=0,
            tracks_cfg=tracks_cfg,
        )
        hop_depth = 1

    extracted_ids: list[int] = []
    seen_hashes: set[str] = set()
    urls = [u for u in _call_extract_urls(body) if not _is_ignored_or_truncated_url(u)]
    for u in urls:
        cu = _call_canonicalize_url(u)
        if src_url and cu == _call_canonicalize_url(src_url):
            continue
        h = url_hash(cu)
        if h in seen_hashes:
            continue
        seen_hashes.add(h)
        lid, _, _, _, _ = _upsert_url_record(
            store,
            u,
            context_text=body,
            title_hint="",
            group_key="",
            group_name=source_title or "手动粘贴",
            platform="manual",
            sender_masked="手动录入",
            sent_at=sent_at,
            source_field="manual_paste",
            confidential=0,
            tracks_cfg=tracks_cfg,
            parent_link_id=parent_id,
            hop_depth=hop_depth,
        )
        if lid not in extracted_ids:
            extracted_ids.append(lid)

    for tok in _call_extract_share_tokens(body):
        lid, _, _, _ = _upsert_token_record(
            store,
            tok,
            context_text=body,
            group_key="",
            group_name=source_title or "手动粘贴",
            platform="manual",
            sender_masked="手动录入",
            sent_at=sent_at,
            source_field="manual_paste",
            confidential=0,
            tracks_cfg=tracks_cfg,
            parent_link_id=parent_id,
            hop_depth=hop_depth,
        )
        if lid not in extracted_ids:
            extracted_ids.append(lid)

    items = [link for lid in extracted_ids if (link := store.get_link(lid, public_only=True)) is not None]
    return {"extracted": items, "count": len(items)}


def _build_group_lookup(store: Any) -> dict[str, tuple[str, int, str]]:
    """建立群名/别名 -> (group_key, confidential, platform) 反查表；重名时保守取最大密级（Fail-Closed）。"""
    rows = store.db.query("SELECT key, name, alias, platform, confidential FROM groups")
    lookup: dict[str, tuple[str, int, str]] = {}
    for r in rows:
        gkey = str(r["key"])
        conf = 1 if int(r.get("confidential") or 0) else 0
        plat = str(r.get("platform") or "")
        for label in (r.get("name"), r.get("alias")):
            lbl = str(label or "").strip()
            if not lbl:
                continue
            prev = lookup.get(lbl)
            if prev is None:
                lookup[lbl] = (gkey, conf, plat)
            else:
                # 只要同名群中任一涉密，一律按涉密群处理，绝不降级
                if conf > prev[1]:
                    lookup[lbl] = (gkey, conf, plat)
    return lookup


def backfill_three_sources(
    store: Any,
    *,
    batch_size: int = 200,
    sleep_sec: float = 0.05,
    config_dir: Path | str | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """三源幂等历史回填（Keyset 分页 ≤200 条微批让锁，保护 db.RLock）：
    1. messages（仅白名单且非演示群）；
    2. reports.v2_data.resources（抢救 30 天前已删消息的历史链接与提取码）；
    3. kb_articles（知识库沉淀链接与正文链接）。
    """
    step = max(1, min(int(batch_size or 200), 200))
    pause = max(0.0, float(sleep_sec or 0.0))
    tracks_cfg = load_tracks_config(config_dir)
    group_lookup = _build_group_lookup(store)

    stats: dict[str, Any] = {
        "messages_scanned": 0,
        "reports_scanned": 0,
        "kb_scanned": 0,
        "links_created": 0,
        "links_updated": 0,
        "mentions_created": 0,
        "manual_leads": 0,
        "passcodes_bound": 0,
        "batches": 0,
    }

    # ---------- 源 1：messages（白名单群，Keyset 分页） ----------
    last_msg_id = 0
    group_state: dict[str, dict[str, Any]] = {}
    while True:
        rows = store.db.query(
            "SELECT m.*, COALESCE(NULLIF(g.alias, ''), g.name) AS group_name, "
            "MAX(m.confidential, g.confidential) AS confidential "
            "FROM messages m JOIN groups g ON g.key = m.group_key "
            "WHERE g.whitelisted = 1 AND g.is_demo = 0 AND m.id > ? "
            "ORDER BY m.id ASC LIMIT ?",
            (last_msg_id, step),
        )
        if not rows:
            break
        last_msg_id = int(rows[-1]["id"])
        # 同微批按 (ts, id) 升序以利 120s 跨消息绑定
        rows_sorted = sorted(rows, key=lambda r: (int(r.get("ts") or 0), int(r["id"])))
        sub = _process_messages_stream(
            store,
            rows_sorted,
            tracks_cfg=tracks_cfg,
            group_state=group_state,
            allow_db_lookback=False,
        )
        for k, v in sub.items():
            stats[k] += v
        stats["batches"] += 1
        if progress_cb:
            progress_cb({"stage": "messages", **stats})
        if pause > 0:
            time.sleep(pause)

    # ---------- 源 2：全部历史 reports.v2_data.resources（抢救 30 天前已删消息资产） ----------
    last_rep_rowid = 0
    while True:
        rep_rows = store.db.query(
            "SELECT rowid AS _rid, id, title, confidential, created_at, v2_data "
            "FROM reports WHERE is_demo = 0 AND rowid > ? ORDER BY rowid ASC LIMIT ?",
            (last_rep_rowid, step),
        )
        if not rep_rows:
            break
        last_rep_rowid = int(rep_rows[-1]["_rid"])
        for rep in rep_rows:
            stats["reports_scanned"] += 1
            rep_id = str(rep["id"])
            rep_conf = 1 if int(rep.get("confidential") or 0) else 0
            rep_at = str(rep.get("created_at") or "") or store.now_iso()
            v2 = jload(rep.get("v2_data"), {})
            if not isinstance(v2, dict):
                continue
            sfield = f"report:{rep_id}"

            # 2a. v2_data.resources
            for res in v2.get("resources") or []:
                if not isinstance(res, dict):
                    continue
                raw_u = str(res.get("url") or "").strip()
                if not raw_u or _is_ignored_or_truncated_url(raw_u):
                    continue
                gname = str(res.get("group_name") or "").strip()
                gkey, gconf, gplat = group_lookup.get(gname, ("", 0, ""))
                eff_conf = 1 if (rep_conf or gconf) else 0
                sent_at = str(res.get("sent_at") or "") or rep_at
                title = str(res.get("title") or "").strip()
                code = str(res.get("code") or "").strip() or None
                note = str(res.get("note") or "").strip()
                meta = res.get("meta") if isinstance(res.get("meta"), dict) else {}
                _, lc, mc, _, _ = _upsert_url_record(
                    store,
                    raw_u,
                    context_text=f"{title} {note}".strip() or raw_u,
                    title_hint=title,
                    message_id=None,
                    group_key=gkey,
                    group_name=gname or str(rep.get("title") or ""),
                    platform=gplat,
                    sender_masked=mask_sender_name(str(res.get("shared_by") or "")),
                    sent_at=sent_at,
                    source_field=sfield,
                    confidential=eff_conf,
                    tracks_cfg=tracks_cfg,
                    explicit_code=code,
                    meta=meta,
                )
                stats["links_created" if lc else "links_updated"] += 1
                stats["mentions_created"] += int(mc)

            # 2b. v2_data.articles 正文/链接兜底抢救
            for art in v2.get("articles") or []:
                if not isinstance(art, dict):
                    continue
                art_title = str(art.get("title") or "").strip()
                art_body = str(art.get("body_md") or "")
                art_urls = [u for u in _call_extract_urls(art_body) if not _is_ignored_or_truncated_url(u)]
                for u in art_urls:
                    _, lc, mc, _, _ = _upsert_url_record(
                        store,
                        u,
                        context_text=f"{art_title} {_context_around_url(art_body, u)}",
                        title_hint="",
                        message_id=None,
                        group_key="",
                        group_name=str(rep.get("title") or ""),
                        platform="",
                        sender_masked="",
                        sent_at=rep_at,
                        source_field=sfield,
                        confidential=rep_conf,
                        tracks_cfg=tracks_cfg,
                    )
                    stats["links_created" if lc else "links_updated"] += 1
                    stats["mentions_created"] += int(mc)
                for tok in _call_extract_share_tokens(art_body):
                    _, lc, mc, _ = _upsert_token_record(
                        store,
                        tok,
                        context_text=f"{art_title} {art_body[:240]}",
                        message_id=None,
                        group_key="",
                        group_name=str(rep.get("title") or ""),
                        platform="",
                        sender_masked="",
                        sent_at=rep_at,
                        source_field=sfield,
                        confidential=rep_conf,
                        tracks_cfg=tracks_cfg,
                    )
                    stats["links_created" if lc else "links_updated"] += 1
                    stats["mentions_created"] += int(mc)

        stats["batches"] += 1
        if progress_cb:
            progress_cb({"stage": "reports", **stats})
        if pause > 0:
            time.sleep(pause)

    # ---------- 源 3：kb_articles（知识库历史链接与正文） ----------
    last_kb_rid = 0
    while True:
        kb_rows = store.db.query(
            "SELECT rid, id, title, links, body_md, sources, confidential, updated_at, created_at "
            "FROM kb_articles WHERE scope <> 'demo' AND rid > ? ORDER BY rid ASC LIMIT ?",
            (last_kb_rid, step),
        )
        if not kb_rows:
            break
        last_kb_rid = int(kb_rows[-1]["rid"])
        for kb in kb_rows:
            stats["kb_scanned"] += 1
            kb_id = str(kb["id"])
            kb_conf = 1 if int(kb.get("confidential") or 0) else 0
            kb_title = str(kb.get("title") or "").strip()
            kb_body = str(kb.get("body_md") or "")
            kb_at = str(kb.get("updated_at") or kb.get("created_at") or "") or store.now_iso()
            sources = jload(kb.get("sources"), [])
            if not isinstance(sources, list):
                sources = []

            # 若知识库来源包含任意涉密群，保守标记为 confidential=1
            resolved_gkey = ""
            resolved_gname = ""
            resolved_plat = ""
            for src in sources:
                if not isinstance(src, dict):
                    continue
                sg = str(src.get("group_name") or "").strip()
                if sg and sg in group_lookup:
                    gk, gc, gp = group_lookup[sg]
                    if gc == 1:
                        kb_conf = 1
                    if not resolved_gkey:
                        resolved_gkey, resolved_gname, resolved_plat = gk, sg, gp
                elif sg and not resolved_gname:
                    resolved_gname = sg

            links_list = jload(kb.get("links"), [])
            if not isinstance(links_list, list):
                links_list = []
            all_urls: list[str] = []
            for raw_u in [*links_list, *_call_extract_urls(kb_body)]:
                u = str(raw_u or "").strip()
                if u and not _is_ignored_or_truncated_url(u) and u not in all_urls:
                    all_urls.append(u)

            sfield = f"kb:{kb_id}"
            for u in all_urls:
                _, lc, mc, _, _ = _upsert_url_record(
                    store,
                    u,
                    context_text=f"{kb_title} {_context_around_url(kb_body, u)}".strip(),
                    title_hint="",
                    message_id=None,
                    group_key=resolved_gkey,
                    group_name=resolved_gname or kb_title,
                    platform=resolved_plat,
                    sender_masked="",
                    sent_at=kb_at,
                    source_field=sfield,
                    confidential=kb_conf,
                    tracks_cfg=tracks_cfg,
                )
                stats["links_created" if lc else "links_updated"] += 1
                stats["mentions_created"] += int(mc)

            for tok in _call_extract_share_tokens(kb_body):
                _, lc, mc, _ = _upsert_token_record(
                    store,
                    tok,
                    context_text=f"{kb_title} {kb_body[:240]}",
                    message_id=None,
                    group_key=resolved_gkey,
                    group_name=resolved_gname or kb_title,
                    platform=resolved_plat,
                    sender_masked="",
                    sent_at=kb_at,
                    source_field=sfield,
                    confidential=kb_conf,
                    tracks_cfg=tracks_cfg,
                )
                stats["links_created" if lc else "links_updated"] += 1
                stats["mentions_created"] += int(mc)

        stats["batches"] += 1
        if progress_cb:
            progress_cb({"stage": "kb_articles", **stats})
        if pause > 0:
            time.sleep(pause)

    return stats


__all__ = [
    "backfill_three_sources",
    "extract_links_for_message_ids",
    "extract_manual_paste",
    "load_tracks_config",
    "mask_sender_name",
    "match_tracks_and_risk",
    "safe_context_snippet",
]
