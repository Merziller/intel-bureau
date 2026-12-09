"""链接分类（纯规则）、提取码识别与链接增强（GitHub / X / 公众号 / 网盘 / 视频 / 文档 / 其它）。

外部接口（均带 SSRF 防护、15 秒超时、24 小时缓存）：
- GitHub：``GET https://api.github.com/repos/{owner}/{repo}``（可选 ``Authorization: Bearer <github_token>``），
  取 stargazers_count、language、forks_count、description、updated_at、pushed_at、topics。
  未带 token 时每小时 60 次。
- X / Twitter：``GET https://api.fxtwitter.com/{user}/status/{id}`` → ``{code, message, tweet: {text,
  author: {name, screen_name}, likes, retweets, replies, views, created_at, created_timestamp}}``。
- YouTube：``GET https://www.youtube.com/oembed?url=...&format=json`` → ``{title, author_name}``。
- 公众号 / 其它网页：直接 GET 页面，读 og 标签、<title> 和正文。
- 网盘：**不发任何请求**，只识别平台和提取码。
"""

from __future__ import annotations

import contextvars
import json
import re
import time
import weakref
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from bureau.integrations.htmltext import html_to_markdown
from bureau.integrations.netsafe import FetchError, UnsafeURLError, safe_get
from bureau.research.cache import JsonCache
from bureau.research.models import LinkMeta, ResearchContext
from bureau.research.search import research_settings

ENRICH_TTL = 24 * 3600
TIMEOUT = 15.0
HOST_FAIL_THRESHOLD = 3
HOST_BACKOFF_SECONDS = 300.0
PAGE_MAX_BYTES = 2 * 1024 * 1024
WECHAT_MAX_BYTES = 4 * 1024 * 1024
GITHUB_API = "https://api.github.com/repos/{owner}/{repo}"
FXTWITTER_API = "https://api.fxtwitter.com/{user}/status/{id}"
YOUTUBE_OEMBED = "https://www.youtube.com/oembed?url={url}&format=json"

# ---------------------------------------------------------------- 平台表

NETDISK_HOSTS: dict[str, str] = {
    "pan.quark.cn": "夸克网盘", "drive.quark.cn": "夸克网盘",
    "drive.uc.cn": "UC 网盘", "fast.uc.cn": "UC 网盘",
    "pan.baidu.com": "百度网盘", "yun.baidu.com": "百度网盘",
    "www.alipan.com": "阿里云盘", "alipan.com": "阿里云盘", "www.aliyundrive.com": "阿里云盘",
    "aliyundrive.com": "阿里云盘",
    "cloud.189.cn": "天翼云盘", "h5.cloud.189.cn": "天翼云盘",
    "www.123pan.com": "123 云盘", "123pan.com": "123 云盘", "www.123pan.cn": "123 云盘", "123pan.cn": "123 云盘",
    "www.123684.com": "123 云盘", "123684.com": "123 云盘",
    "www.123865.com": "123 云盘", "123865.com": "123 云盘",
    "www.123912.com": "123 云盘", "123912.com": "123 云盘",
    "www.123592.com": "123 云盘", "123592.com": "123 云盘",
    "pan.xunlei.com": "迅雷云盘",
    "115.com": "115 网盘", "115cdn.com": "115 网盘", "anxia.com": "115 网盘",
    "caiyun.139.com": "移动云盘", "yun.139.com": "移动云盘",
    "guangyapan.com": "光鸭云盘", "www.guangyapan.com": "光鸭云盘", "pan.guangya.cn": "光鸭云盘",
    "wukongwp.com": "悟空网盘", "www.wukongwp.com": "悟空网盘", "wukongpan.com": "悟空网盘",
    "pan.wkbrowser.com": "悟空网盘",
    "mypikpak.com": "PikPak", "www.mypikpak.com": "PikPak",
    "pan.wo.cn": "联通云盘", "share.weiyun.com": "腾讯微云", "www.weiyun.com": "腾讯微云", "weiyun.com": "腾讯微云",
    "yunpan.360.cn": "360 安全云盘", "www.feijipan.com": "小飞机网盘", "feijipan.com": "小飞机网盘",
    "www.ilanzou.com": "蓝奏云优享", "ilanzou.com": "蓝奏云优享",
    "cowtransfer.com": "奶牛快传", "www.wenshushu.cn": "文叔叔", "wenshushu.cn": "文叔叔",
    "mega.nz": "MEGA", "drive.google.com": "Google Drive", "drive.usercontent.google.com": "Google Drive",
    "1drv.ms": "OneDrive", "onedrive.live.com": "OneDrive", "www.dropbox.com": "Dropbox", "dropbox.com": "Dropbox",
}
_NETDISK_SUFFIX: list[tuple[str, str]] = [
    (".pan.quark.cn", "夸克网盘"), (".drive.uc.cn", "UC 网盘"), (".fast.uc.cn", "UC 网盘"),
    (".pan.xunlei.com", "迅雷云盘"), (".alipan.com", "阿里云盘"), (".aliyundrive.com", "阿里云盘"),
    (".caiyun.139.com", "移动云盘"), (".yun.139.com", "移动云盘"),
    (".123pan.com", "123 云盘"), (".123pan.cn", "123 云盘"),
    (".123684.com", "123 云盘"), (".123865.com", "123 云盘"), (".123912.com", "123 云盘"), (".123592.com", "123 云盘"),
    (".cloud.189.cn", "天翼云盘"),
    (".115.com", "115 网盘"), (".115cdn.com", "115 网盘"), (".anxia.com", "115 网盘"),
    (".guangyapan.com", "光鸭云盘"),
    (".wukongwp.com", "悟空网盘"), (".wukongpan.com", "悟空网盘"), (".wkbrowser.com", "悟空网盘"),
    (".mypikpak.com", "PikPak"),
    (".feijipan.com", "小飞机网盘"), (".wenshushu.cn", "文叔叔"), (".weiyun.com", "腾讯微云"),
    (".dropbox.com", "Dropbox"), (".cowtransfer.com", "奶牛快传"),
    (".lanzoue.com", "蓝奏云"), (".woozooo.com", "蓝奏云"), (".ilanzou.com", "蓝奏云优享"),
]
_LANZOU = re.compile(r"(?:^|\.)lanzou[a-z0-9]*\.com$|(?:^|\.)lanzn\.com$|(?:^|\.)ilanzou\.com$|(?:^|\.)woozooo\.com$")

# 统一 14 网盘 + other_netdisk 英文标准标识
_NETDISK_PROVIDER_DOMAINS: list[tuple[str, tuple[str, ...]]] = [
    ("quark", ("pan.quark.cn", "drive.quark.cn")),
    ("baidu", ("pan.baidu.com", "yun.baidu.com")),
    ("uc", ("drive.uc.cn", "fast.uc.cn")),
    ("xunlei", ("pan.xunlei.com",)),
    ("aliyun", ("alipan.com", "aliyundrive.com")),
    ("caiyun", ("caiyun.139.com", "yun.139.com")),
    ("google_drive", ("drive.google.com", "drive.usercontent.google.com")),
    ("123pan", ("123pan.com", "123pan.cn", "123684.com", "123865.com", "123912.com", "123592.com")),
    ("tianyi", ("cloud.189.cn",)),
    ("115", ("115.com", "115cdn.com", "anxia.com")),
    ("guangya", ("guangyapan.com", "pan.guangya.cn", "pan.guangya.com")),
    ("wukong", ("wukongwp.com", "wukongpan.com", "pan.wkbrowser.com", "wkbrowser.com")),
    ("pikpak", ("mypikpak.com",)),
    ("other_netdisk", (
        "feijipan.com", "wenshushu.cn", "weiyun.com", "dropbox.com",
        "pan.wo.cn", "yunpan.360.cn", "cowtransfer.com", "mega.nz", "1drv.ms", "onedrive.live.com",
    )),
]
_NETDISK_DISPLAY_BY_SLUG: dict[str, str] = {
    "quark": "夸克网盘", "baidu": "百度网盘", "uc": "UC 网盘", "xunlei": "迅雷云盘",
    "aliyun": "阿里云盘", "caiyun": "移动云盘", "google_drive": "Google Drive", "123pan": "123 云盘",
    "lanzou": "蓝奏云", "tianyi": "天翼云盘", "115": "115 网盘", "guangya": "光鸭云盘",
    "wukong": "悟空网盘", "pikpak": "PikPak", "other_netdisk": "其它网盘",
}

VIDEO_HOSTS: dict[str, str] = {
    "bilibili.com": "B 站", "b23.tv": "B 站", "bili2233.cn": "B 站",
    "douyin.com": "抖音", "iesdouyin.com": "抖音",
    "youtube.com": "YouTube", "youtu.be": "YouTube",
    "channels.weixin.qq.com": "视频号", "ixigua.com": "西瓜视频", "kuaishou.com": "快手",
    "v.qq.com": "腾讯视频", "vimeo.com": "Vimeo", "tiktok.com": "TikTok",
}
_VIDEO_SLUG: dict[str, str] = {
    "B 站": "bilibili", "抖音": "douyin", "YouTube": "youtube", "视频号": "weixin_finder",
    "西瓜视频": "ixigua", "快手": "kuaishou", "腾讯视频": "qq_video", "Vimeo": "vimeo", "TikTok": "tiktok",
}
DOC_HOSTS: dict[str, str] = {
    "feishu.cn": "飞书文档", "larksuite.com": "飞书文档", "larkoffice.com": "飞书文档", "feishu.net": "飞书文档",
    "docs.qq.com": "腾讯文档", "doc.weixin.qq.com": "腾讯文档", "yuque.com": "语雀", "notion.so": "Notion",
    "notion.site": "Notion", "shimo.im": "石墨文档", "kdocs.cn": "金山文档", "docs.google.com": "Google 文档",
    "wolai.com": "我来", "alidocs.dingtalk.com": "钉钉文档", "docs.dingtalk.com": "钉钉文档", "flowus.cn": "FlowUs",
}
_DOC_SLUG: dict[str, str] = {
    "飞书文档": "feishu", "腾讯文档": "qq_doc", "语雀": "yuque", "Notion": "notion",
    "石墨文档": "shimo", "金山文档": "kdocs", "Google 文档": "google_doc",
    "我来": "wolai", "钉钉文档": "dingtalk_doc", "FlowUs": "flowus",
}
_FEISHU_DOC_PATH = re.compile(
    r"^/(?:docx|docs|doc|wiki|sheets|sheet|base|mindnotes|slides|file|drive|minutes|share)/",
    re.I,
)
X_HOSTS = {"x.com", "twitter.com", "mobile.twitter.com", "mobile.x.com", "fxtwitter.com", "vxtwitter.com",
           "fixupx.com", "fixvx.com", "nitter.net"}
TG_HOSTS = {"t.me", "www.t.me", "telegram.me", "telegram.dog"}
SHORT_HOSTS = {
    "t.cn", "dwz.cn", "url.cn", "w.url.cn", "sourl.cn", "suo.im", "suo.nz",
    "bit.ly", "tinyurl.com", "is.gd", "v.gd", "rebrand.ly", "shorturl.at",
    "rb.gy", "cutt.ly", "lnkd.in", "s.click.taobao.com", "u.jd.com",
    "3.cn", "tb.cn", "m.tb.cn", "xhslink.com", "qr.ae", "amzn.to",
    "goo.gl", "ow.ly", "buff.ly", "kutt.it", "dub.sh", "d.pr", "clck.ru",
}
PAN_SEARCH_HOSTS = {
    "pansearch.me", "pansearch.org", "pansou.vip", "pansou.com", "alipansou.com",
    "upyunso.com", "qkpanso.com", "hunhepan.com", "kuake.app", "pan666.net",
    "pan666.cn", "panyq.com", "so.yuneu.com", "yiso.fun", "yiso.eu.org",
    "wuji.io", "xzys.fun", "kkpan.com", "aipanso.com", "jisou.net",
    "xiaoheipan.com", "miaosou.fun", "funletu.com", "panother.com",
    "qupansou.com", "quark.so", "panso.pro", "sou.jiuniao.com",
}
_PAN_SEARCH_HOST_RE = re.compile(
    r"(?:^|\.)(?:pan(?:sou|search|so)|so(?:pan|quark|baidu)|kuakeso|alipansou|yiso|hunhepan|upyunso)\.",
    re.I,
)
TOOL_SITE_HOSTS = {
    "huggingface.co", "hf-mirror.com", "civitai.com", "modelscope.cn", "liblib.art",
    "replicate.com", "fal.ai", "runwayml.com", "midjourney.com", "leonardo.ai",
    "suno.com", "suno.ai", "udio.com", "klingai.com", "jimeng.jianying.com",
    "hailuoai.com", "vidu.cn", "pika.art", "luma.ai", "lumalabs.ai",
    "cursor.com", "cursor.sh", "windsurf.com", "codeium.com", "bolt.new",
    "v0.dev", "lovable.dev", "replit.com", "dify.ai", "coze.cn", "coze.com",
    "n8n.io", "make.com", "zapier.com", "openrouter.ai", "siliconflow.cn",
    "groq.com", "together.ai", "deepseek.com", "chat.deepseek.com", "chatgpt.com",
    "openai.com", "claude.ai", "anthropic.com", "gemini.google.com", "aistudio.google.com",
    "perplexity.ai", "poe.com", "kimi.moonshot.cn", "kimi.com", "doubao.com",
    "yuanbao.tencent.com", "tongyi.aliyun.com", "qwen.ai", "chat.qwen.ai",
    "notebooklm.google.com", "figma.com", "canva.com", "excalidraw.com",
    "mermaid.live", "vercel.com", "cloudflare.com", "supabase.com", "railway.app",
    "ollama.com", "lmstudio.ai", "comfy.org", "openart.ai", "pollo.ai",
    "elevenlabs.io", "heygen.com",
}
TECH_SITE_HOSTS = {
    "arxiv.org", "paperswithcode.com", "openreview.net", "semanticscholar.org",
    "news.ycombinator.com", "lobste.rs", "v2ex.com", "linux.do", "juejin.cn",
    "zhihu.com", "zhuanlan.zhihu.com", "csdn.net", "blog.csdn.net", "cnblogs.com",
    "segmentfault.com", "oschina.net", "gitee.com", "gitlab.com", "bitbucket.org",
    "stackoverflow.com", "stackexchange.com", "dev.to", "medium.com", "substack.com",
    "hashnode.dev", "producthunt.com", "reddit.com", "npmjs.com", "pypi.org",
    "crates.io", "pkg.go.dev", "docker.com", "hub.docker.com", "developer.mozilla.org",
    "docs.python.org", "learn.microsoft.com", "cloud.google.com", "aws.amazon.com",
    "langchain.com", "sspai.com", "ruanyifeng.com", "infoq.cn", "36kr.com",
    "woshipm.com", "ithome.com", "qbitai.com", "jiqizhixin.com",
}
_NOISE_MEETING_HOSTS = (
    "vc.feishu.cn", "vc.larksuite.com", "vc.larkoffice.com",
    "meeting.tencent.com", "voovmeeting.com", "meet.google.com", "meeting.dingtalk.com",
)
_NOISE_REMOTE_ASSIST_HOSTS = (
    "todesk.com", "sunlogin.oray.com", "sunlogin.com", "sl.oray.com",
    "uuyc.163.com", "gameviewer.163.com", "start.teamviewer.com", "go.anydesk.com",
)
_NOISE_STATIC_CDN_HOSTS = (
    "qpic.cn", "qlogo.cn", "multimedia.nt.qq.com.cn",
    "byteimg.com", "douyinpic.com", "feishucdn.com", "internal-api-drive-stream.feishu.cn",
    "pbs.twimg.com", "abs.twimg.com", "avatars.githubusercontent.com", "camo.githubusercontent.com",
    "hdslb.com", "xhscdn.com", "sinaimg.cn", "img.shields.io",
)
_STATIC_ASSET_EXT_RE = re.compile(
    r"\.(?:png|jpe?g|gif|webp|svg|ico|bmp|avif|woff2?|ttf|eot)(?:$|[?#])",
    re.I,
)
_GITHUB_RESERVED = {"orgs", "settings", "login", "logout", "join", "marketplace", "features", "explore", "topics",
                    "sponsors", "trending", "about", "pricing", "notifications", "new", "search", "collections",
                    "events", "enterprise", "issues", "pulls", "apps", "site", "security", "customer-stories",
                    "codespaces", "copilot", "readme", "team", "users", "organizations", "account"}
_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_REPO = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_TRAIL = "，。；;、）)】]》>\"'”’！!？?…,."


# ---------------------------------------------------------------- 分类（纯规则）

def normalize_url(url: str) -> str:
    """去掉首尾空白和中文标点；没有 scheme 的域名补成 https://。不保证合法。"""
    u = str(url or "").strip().strip("<>").rstrip(_TRAIL)
    if not u:
        return ""
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", u) and re.match(r"^(?:[\w-]+\.)+[a-zA-Z]{2,}(?:[:/?#]|$)", u):
        u = "https://" + u
    return u


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _match_host(host: str, table: dict[str, str]) -> str | None:
    for domain, name in table.items():
        if host == domain or host.endswith("." + domain):
            return name
    return None


def _match_domains(host: str, domains: tuple[str, ...] | set[str]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def detect_netdisk_provider(url: str) -> str | None:
    """统一 14 网盘 + other_netdisk 后缀匹配，返回标准英文 provider 标识或 None。

    返回值范围：quark / baidu / uc / xunlei / aliyun / caiyun / google_drive /
    123pan / lanzou / tianyi / 115 / guangya / wukong / pikpak / other_netdisk。
    """
    u = normalize_url(url)
    try:
        parts = urlsplit(u)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https"):
        return None
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return None
    path = parts.path or "/"
    if _LANZOU.search(host):
        return "lanzou"
    for slug, domains in _NETDISK_PROVIDER_DOMAINS:
        if _match_domains(host, domains):
            return slug
    if host in ("quark.cn", "www.quark.cn") and path.startswith("/s/"):
        return "quark"
    if host.endswith(".baidu.com") and path.startswith(("/s/", "/share/")):
        return "baidu"
    if host == "guangya.cn" and path.startswith("/s/"):
        return "guangya"
    return None


def netdisk_provider(url: str) -> str | None:
    """网盘中文显示名（兼容旧接口，与 detect_netdisk_provider 100% 同步）。"""
    u = normalize_url(url)
    host = _host(u)
    if not host:
        return None
    if host in NETDISK_HOSTS:
        return NETDISK_HOSTS[host]
    for suffix, name in _NETDISK_SUFFIX:
        if host.endswith(suffix):
            return name
    slug = detect_netdisk_provider(u)
    return _NETDISK_DISPLAY_BY_SLUG.get(slug) if slug else None


def github_repo(url: str) -> tuple[str, str] | None:
    """github.com/<owner>/<repo>[/...] → (owner, repo)；不是仓库页面时返回 None。"""
    u = normalize_url(url)
    host = _host(u)
    parts = [p for p in urlsplit(u).path.split("/") if p] if host else []
    if host == "raw.githubusercontent.com" and len(parts) >= 2:
        owner, repo = parts[0], parts[1]
    elif host in ("github.com", "www.github.com") and len(parts) >= 2:
        owner, repo = parts[0], parts[1]
    else:
        return None
    repo = re.sub(r"\.git$", "", repo)
    if owner.lower() in _GITHUB_RESERVED or not _NAME.match(owner) or not _REPO.match(repo) or repo in (".", ".."):
        return None
    return owner, repo


def x_status(url: str) -> tuple[str, str] | None:
    """x.com/<user>/status/<id> → (user, id)。"""
    u = normalize_url(url)
    if _host(u) not in X_HOSTS:
        return None
    m = re.match(r"^/(?:([A-Za-z0-9_]{1,30})|i/web|i)/status(?:es)?/(\d{1,25})(?:[/?#]|$)", urlsplit(u).path)
    if not m:
        return None
    return (m.group(1) or "i"), m.group(2)


def _noise_subkind(host: str, path: str) -> str | None:
    if _match_domains(host, _NOISE_MEETING_HOSTS):
        return "meeting"
    if (host == "zoom.us" or host.endswith(".zoom.us")) and path.startswith(("/j/", "/s/", "/wc/")):
        return "meeting"
    if host == "teams.microsoft.com" and path.startswith("/l/meetup-join"):
        return "meeting"
    if host == "n.dingtalk.com" and "meeting" in path.lower():
        return "meeting"
    if _match_domains(host, _NOISE_REMOTE_ASSIST_HOSTS):
        return "remote_assist"
    if host == "uu.163.com" and path.lower().startswith(("/remote", "/yc", "/gameviewer")):
        return "remote_assist"
    if host == "support.weixin.qq.com":
        return "placeholder"
    if _match_domains(host, _NOISE_STATIC_CDN_HOSTS):
        return "static_cdn"
    return None


def classify_link_v2(url: str) -> tuple[str, str | None]:
    """全量链接细粒度分类，返回 (kind, sub_kind_or_provider)。纯规则，不联网。

    覆盖：netdisk / github / x / wechat_article / pan_search / tool_site / tech_site /
    tg_channel / doc（含 feishu.cn/share）/ video / short / web / noise / other。
    """
    u = normalize_url(url)
    try:
        parts = urlsplit(u)
    except ValueError:
        return "other", None
    if parts.scheme.lower() not in ("http", "https"):
        return "other", None
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return "other", None
    path = parts.path or "/"

    # 1. 噪音精准分流（会议链、远程协助链、微信占位链、静图 CDN/头像域）
    noise_sub = _noise_subkind(host, path)
    if noise_sub:
        return "noise", noise_sub

    # 2. 网盘（14 主流网盘 + other_netdisk）
    nd = detect_netdisk_provider(u)
    if nd:
        return "netdisk", nd

    # 3. GitHub / X / 公众号 / Telegram 频道
    if host in ("github.com", "www.github.com", "raw.githubusercontent.com", "gist.github.com"):
        if github_repo(u):
            return "github", "repo"
        if host == "gist.github.com":
            return "github", "gist"
        return "github", "github"
    if host in X_HOSTS:
        return "x", "status" if x_status(u) else "profile"
    if host == "mp.weixin.qq.com" and (path.startswith("/s") or path.startswith("/mp/appmsg")):
        return "wechat_article", "mp"
    if host in TG_HOSTS:
        return "tg_channel", "telegram"

    # 4. 视频 & 在线文档（含 feishu.cn/share）
    if host == "weixin.qq.com" and path.startswith("/sph/"):
        return "video", "weixin_finder"
    vid = _match_host(host, VIDEO_HOSTS)
    if vid:
        return "video", _VIDEO_SLUG.get(vid, vid)
    doc = _match_host(host, DOC_HOSTS)
    if doc:
        if doc == "飞书文档" and not _FEISHU_DOC_PATH.match(path):
            return "web", None
        return "doc", _DOC_SLUG.get(doc, doc)

    # 5. 短链 / 搜盘站 / 工具站 / 技术社区
    if host in SHORT_HOSTS:
        return "short", host
    if _match_domains(host, PAN_SEARCH_HOSTS) or _PAN_SEARCH_HOST_RE.search(host):
        return "pan_search", host
    if _match_domains(host, TOOL_SITE_HOSTS):
        return "tool_site", host
    if _match_domains(host, TECH_SITE_HOSTS):
        return "tech_site", host

    # 6. 其余普通站点上的纯静图/字体资源文件归入 noise
    if _STATIC_ASSET_EXT_RE.search(path):
        return "noise", "static_asset"

    return "web", None


_V2_TO_V1_KIND: dict[str, str] = {
    "github": "github",
    "x": "x",
    "wechat_article": "wechat_article",
    "netdisk": "netdisk",
    "video": "video",
    "doc": "doc",
    "other": "other",
}


def classify_link(url: str) -> str:
    """链接类别（兼容 v1 LinkKind）：github / x / wechat_article / netdisk / video / doc / web / other。"""
    kind, _ = classify_link_v2(url)
    return _V2_TO_V1_KIND.get(kind, "web")


def link_provider(url: str) -> str | None:
    """平台中文名（网盘 / 视频 / 文档），其它返回 None。"""
    u = normalize_url(url)
    host = _host(u)
    if host == "weixin.qq.com" and urlsplit(u).path.startswith("/sph/"):
        return "视频号"
    return netdisk_provider(u) or _match_host(host, VIDEO_HOSTS) or _match_host(host, DOC_HOSTS)


# ---------------------------------------------------------------- 提取码

_CODE_PARAMS = ("pwd", "password", "passcode", "code", "extract_code", "access_code", "sharepwd", "pass")
_CODE_TEXT = re.compile(
    r"(?:(?:提取码|访问码|提取密码|分享码|密码|(?<![邀请验证代编号条暗口识维解源乱机注册激活兑换优惠])码)\s*[:：=＝]?"
    r"|(?<![A-Za-z])(?:pwd|passcode|password)\s*[:：=＝])"
    r"\s*[\"“'‘【\[(（]?\s*([A-Za-z0-9]{4,8})(?![A-Za-z0-9])",
    re.I)


def extract_code(url: str, context_text: str = "") -> str | None:
    """网盘提取码：先看 url 的 pwd= 等参数，再看上下文里的「提取码/码/密码：xxxx」。原样返回，不改大小写。"""
    u = normalize_url(url)
    try:
        parts = urlsplit(u)
    except ValueError:
        parts = None
    if parts is not None:
        for src in (parts.query, parts.fragment):
            qs = parse_qs(src or "", keep_blank_values=False)
            for name in _CODE_PARAMS:
                for val in qs.get(name, []):
                    if re.fullmatch(r"[A-Za-z0-9]{3,12}", val.strip()):
                        return val.strip()
        if parts.fragment:
            fm = _CODE_TEXT.search(parts.fragment)
            if fm:
                return fm.group(1)
    text = str(context_text or "")
    if not text:
        return None
    for needle in dict.fromkeys(x for x in (str(url or "").strip(), u) if x):
        idx = text.find(needle)
        if idx >= 0:
            m = _CODE_TEXT.search(text[idx + len(needle): idx + len(needle) + 160])
            if m:
                return m.group(1)
            break
    found = list(dict.fromkeys(m.group(1) for m in _CODE_TEXT.finditer(text)))
    return found[0] if len(found) == 1 else None


# ---------------------------------------------------------------- 增强

def _cache(ctx: ResearchContext) -> JsonCache:
    return JsonCache(Path(ctx.data_dir) / "cache" / "enrich", ENRICH_TTL)


def _secret(ctx: ResearchContext, key: str) -> str:
    return str(((ctx.secrets or {}).get("research") or {}).get(key) or "").strip()


_NET_CALLS: contextvars.ContextVar[list[int] | None] = contextvars.ContextVar("enrich_net_calls", default=None)
_HOST_HEALTH_BY_CTX: weakref.WeakKeyDictionary[Any, dict[str, dict[str, float]]] = weakref.WeakKeyDictionary()


def _host_health_map(ctx: ResearchContext) -> dict[str, dict[str, float]]:
    try:
        table = _HOST_HEALTH_BY_CTX.get(ctx)
        if table is None:
            table = {}
            _HOST_HEALTH_BY_CTX[ctx] = table
        return table
    except TypeError:
        table = getattr(ctx, "_host_health_state", None)
        if not isinstance(table, dict):
            table = {}
            setattr(ctx, "_host_health_state", table)
        return table


async def _get(ctx: ResearchContext, url: str, *, headers: dict[str, str] | None = None,
               max_bytes: int = PAGE_MAX_BYTES):
    host = _host(url)
    health = _host_health_map(ctx)
    st = health.get(host)
    now = time.monotonic()
    if st is not None:
        until = float(st.get("until", 0.0))
        if until > now:
            ctx.down_hosts.add(host)
            raise FetchError(f"{host} 连续失败 {int(st.get('fails', HOST_FAIL_THRESHOLD))} 次，5 分钟退避期内已跳过")
        if until > 0.0:
            # 退避窗到期，重置计数并解除封禁以允许恢复探测
            st["fails"] = 0
            st["until"] = 0.0
            ctx.down_hosts.discard(host)
    elif host in ctx.down_hosts:
        raise FetchError(f"{host} 当前处于退避状态，已跳过")
    counter = _NET_CALLS.get()
    if counter is not None:
        counter[0] += 1
    try:
        resp = await safe_get(url, transport=ctx.transport, resolver=ctx.resolver, timeout=TIMEOUT,
                              max_bytes=max_bytes, headers=headers)
    except FetchError as exc:
        if exc.retryable and host:
            # 连续失败达到阈值（默认 3 次）后对该单域退避 5 分钟，不再因单次抖动全轮封杀
            entry = health.setdefault(host, {"fails": 0, "until": 0.0})
            entry["fails"] = int(entry.get("fails", 0)) + 1
            if entry["fails"] >= HOST_FAIL_THRESHOLD:
                entry["until"] = time.monotonic() + HOST_BACKOFF_SECONDS
                ctx.down_hosts.add(host)
                ctx.logger.info(
                    "链接增强：%s 连续失败 %d 次（%s），单域退避 %d 秒",
                    host, entry["fails"], exc.message, int(HOST_BACKOFF_SECONDS),
                )
        raise
    else:
        if host in health:
            health[host]["fails"] = 0
            health[host]["until"] = 0.0
        ctx.down_hosts.discard(host)
        return resp


def _json(resp) -> Any:
    try:
        return json.loads(resp.content.decode("utf-8", "replace"))
    except ValueError:
        return None


_GH_STARS_RE = re.compile(r'([0-9][0-9,\.]*[kKmM]?)\s*stars?\b', re.I)
_GH_LANG_RE = re.compile(r'itemprop="programmingLanguage"[^>]*>([^<]+)<', re.I)


def _parse_star_count(raw: str) -> int | None:
    s = (raw or "").strip().replace(",", "").lower()
    try:
        if s.endswith("k"):
            return int(float(s[:-1]) * 1000)
        if s.endswith("m"):
            return int(float(s[:-1]) * 1_000_000)
        return int(float(s))
    except ValueError:
        return None


async def _github_og_fallback(ctx: ResearchContext, url: str, owner: str, name: str) -> LinkMeta | None:
    """GitHub API 限流或异常时，通过页面 og: 元标签兜底提取简介、星数与语言。"""
    page_url = f"https://github.com/{quote(owner, safe='')}/{quote(name, safe='')}"
    try:
        resp = await _get(ctx, page_url)
    except (UnsafeURLError, FetchError):
        return None
    if resp.status != 200:
        return None
    ctype = resp.content_type
    if ctype and "html" not in ctype and "xml" not in ctype:
        return None
    html = resp.text()
    doc = html_to_markdown(html)
    og_title = (doc.meta.get("og:title") or doc.title or "").strip()
    og_desc = (doc.meta.get("og:description") or doc.meta.get("description") or "").strip()
    if not (og_title or og_desc):
        return None
    meta: dict[str, Any] = {"owner": owner, "repo": name, "full_name": f"{owner}/{name}", "source": "og_fallback"}
    sm = _GH_STARS_RE.search(html)
    if sm:
        stars = _parse_star_count(sm.group(1))
        if stars is not None:
            meta["stars"] = stars
    lm = _GH_LANG_RE.search(html)
    if lm:
        meta["language"] = lm.group(1).strip()
    return LinkMeta(url=url, kind="github", title=f"{owner}/{name}", description=og_desc or None, meta=meta)


async def _summarize_github_with_active_llm(ctx: ResearchContext, meta: LinkMeta) -> LinkMeta:
    """使用当前激活模型（follow_llm，不绑死 DeepSeek）提炼中文简介与核心卖点，严格受预算护栏约束并记账。"""
    provider = getattr(ctx, "llm_provider", None)
    if provider is None or getattr(provider, "name", "offline") == "offline":
        return meta
    if not meta.ok or not meta.description:
        return meta
    if ctx.is_budget_exhausted():
        ctx.logger.info("触发预算护栏，跳过 GitHub 仓库中文提炼：%s", meta.title)
        return meta
    try:
        from bureau.llm.base import parse_json_text

        prompt = (
            f"GitHub 仓库：{meta.title}\n"
            f"语言：{meta.meta.get('language') or '未知'}；Stars：{meta.meta.get('stars') or '未知'}\n"
            f"原始简介：{meta.description}\n"
            '请用简体中文输出 JSON：{"cn_summary": "一句话中文简介(<=40字)", "highlights": ["核心卖点1", "核心卖点2"]}'
        )
        res = await provider.complete_json(
            "你是技术情报提炼助手，只输出合法 JSON。",
            prompt,
            {
                "type": "object",
                "properties": {
                    "cn_summary": {"type": "string"},
                    "highlights": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["cn_summary"],
            },
            max_tokens=220,
            temperature=0.2,
            task="github_enrich",
        )
        usage = getattr(res, "usage", None) or {}
        ctx.record_llm_usage(
            int(usage.get("input_tokens") or 0),
            int(usage.get("output_tokens") or 0),
            float(getattr(res, "cost", 0.0) or 0.0),
        )
        parsed = res.parsed if isinstance(res.parsed, dict) else parse_json_text(res.text)
        if isinstance(parsed, dict):
            cn = str(parsed.get("cn_summary") or "").strip()
            highlights = [str(x).strip() for x in (parsed.get("highlights") or []) if str(x).strip()][:4]
            new_meta = dict(meta.meta)
            if cn:
                new_meta["cn_summary"] = cn
            if highlights:
                new_meta["highlights"] = highlights
            new_meta["summarized_by"] = getattr(provider, "name", "llm")
            return meta.model_copy(update={"description": cn or meta.description, "meta": new_meta})
    except Exception:  # noqa: BLE001 — 模型提炼失败时静默保留 GitHub 原始简介
        return meta
    return meta


async def _github(ctx: ResearchContext, url: str) -> LinkMeta:
    repo = github_repo(url)
    if not repo:
        return LinkMeta(url=url, kind="github", title=urlsplit(url).path.strip("/") or "GitHub")
    owner, name = repo
    base = LinkMeta(url=url, kind="github", title=f"{owner}/{name}", meta={"owner": owner, "repo": name})
    if research_settings(ctx).get("github_enrich") is False:
        return base
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    token = _secret(ctx, "github_token")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    resp = await _get(ctx, GITHUB_API.format(owner=quote(owner, safe=""), repo=quote(name, safe="")), headers=headers)
    if resp.status == 404:
        return base.model_copy(update={"ok": False, "error": "GitHub 上找不到这个仓库（可能已删除或为私有仓库）"})
    if resp.status in (403, 429):
        og = await _github_og_fallback(ctx, url, owner, name)
        if og is not None:
            return og
        hint = "" if token else "，可在 secrets.yaml 的 research.github_token 填写令牌提高额度"
        return base.model_copy(update={"ok": False, "error": f"GitHub 接口限流（HTTP {resp.status}）{hint}"})
    data = _json(resp)
    if resp.status != 200 or not isinstance(data, dict):
        og = await _github_og_fallback(ctx, url, owner, name)
        if og is not None:
            return og
        return base.model_copy(update={"ok": False, "error": f"GitHub 接口返回 HTTP {resp.status}"})
    meta = {
        "owner": owner, "repo": name, "full_name": data.get("full_name") or f"{owner}/{name}",
        "stars": data.get("stargazers_count"), "forks": data.get("forks_count"), "language": data.get("language"),
        "updated_at": data.get("updated_at"), "pushed_at": data.get("pushed_at"),
        "topics": list(data.get("topics") or [])[:12], "archived": bool(data.get("archived")),
        "license": ((data.get("license") or {}).get("spdx_id") if isinstance(data.get("license"), dict) else None),
        "homepage": data.get("homepage") or None,
    }
    return LinkMeta(url=url, kind="github", title=str(data.get("full_name") or f"{owner}/{name}"),
                    description=(str(data.get("description") or "").strip() or None),
                    meta={k: v for k, v in meta.items() if v is not None and v != "" and v != []})


async def _x(ctx: ResearchContext, url: str) -> LinkMeta:
    st = x_status(url)
    if not st:
        return LinkMeta(url=url, kind="x", title=None)
    user, tid = st
    base = LinkMeta(url=url, kind="x", title=f"@{user}" if user != "i" else None, meta={"id": tid})
    if research_settings(ctx).get("x_enrich") is False:
        return base
    resp = await _get(ctx, FXTWITTER_API.format(user=quote(user, safe=""), id=tid),
                      headers={"Accept": "application/json"})
    data = _json(resp)
    # 旧版接口返回 {code, message, tweet: {..., retweets}}；FxEmbed 新版 schema 是 {code, status: {..., reposts}}
    tweet = (data.get("tweet") or data.get("status")) if isinstance(data, dict) else None
    if resp.status != 200 or not isinstance(tweet, dict):
        msg = str((data or {}).get("message") or "") if isinstance(data, dict) else ""
        return base.model_copy(update={"ok": False, "error": f"读取推文失败（HTTP {resp.status}{'，' + msg[:40] if msg else ''}）"})
    author = tweet.get("author") if isinstance(tweet.get("author"), dict) else {}
    handle = str(author.get("screen_name") or user)
    text = str(tweet.get("text") or "").strip()
    if not text and isinstance(tweet.get("raw_text"), dict):
        text = str(tweet["raw_text"].get("text") or "").strip()
    meta = {"id": tid, "author": author.get("name"), "screen_name": handle, "text": text,
            "likes": tweet.get("likes"),
            "retweets": tweet.get("retweets") if tweet.get("retweets") is not None else tweet.get("reposts"),
            "replies": tweet.get("replies"),
            "views": tweet.get("views"), "created_at": tweet.get("created_at"),
            "created_timestamp": tweet.get("created_timestamp"), "lang": tweet.get("lang")}
    snippet = re.sub(r"\s+", " ", text)[:60]
    return LinkMeta(url=url, kind="x", title=f"@{handle}：{snippet}" if snippet else f"@{handle}",
                    description=text or None, meta={k: v for k, v in meta.items() if v not in (None, "")})


def _word_count(md: str) -> int:
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", md or "")
    cjk = len(re.findall(r"[㐀-鿿豈-﫿]", text))
    latin = len(re.findall(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*", text))
    return cjk + latin


_WX_BLOCK = ("环境异常", "完成验证后即可继续访问", "该内容已被发布者删除", "此内容因违规无法查看", "该公众号已迁移")


async def _wechat(ctx: ResearchContext, url: str) -> LinkMeta:
    resp = await _get(ctx, url, max_bytes=WECHAT_MAX_BYTES)
    if resp.status >= 400:
        return LinkMeta(url=url, kind="wechat_article", ok=False, error=f"公众号页面返回 HTTP {resp.status}")
    page = resp.text()
    doc = html_to_markdown(page, root_id="js_content")
    has_body = 'id="js_content"' in page or "id='js_content'" in page
    title = (doc.meta.get("og:title") or doc.meta.get("twitter:title") or doc.meta.get("wx:msg_title")
             or doc.title or "").strip() or None
    if not has_body:
        reason = next((w for w in _WX_BLOCK if w in page), None)
        return LinkMeta(url=url, kind="wechat_article", title=title, ok=False,
                        error=f"公众号页面无法读取正文（{reason or '可能需要验证或文章已删除'}）")
    author = (doc.meta.get("og:article:author") or doc.meta.get("author") or doc.meta.get("wx:author") or "").strip()
    account = (doc.meta.get("wx:nickname") or doc.meta.get("og:site_name") or "").strip()
    desc = (doc.meta.get("og:description") or doc.meta.get("description") or doc.meta.get("wx:msg_desc") or "").strip()
    meta = {"author": author or account or None, "account": account or None, "words": _word_count(doc.markdown)}
    if resp.truncated:
        meta["words_note"] = "页面过大，字数只统计了前 4 MB"
    return LinkMeta(url=url, kind="wechat_article", title=title, description=desc or None,
                    meta={k: v for k, v in meta.items() if v not in (None, "")})


_TITLE_SUFFIX = re.compile(r"(?:_哔哩哔哩_bilibili| - YouTube| - 抖音|_抖音| - 飞书云文档| - 飞书文档| · 语雀|"
                           r" - 腾讯文档|_腾讯文档)\s*$")
_LOGIN_TITLES = {"登录", "飞书", "Feishu", "Lark", "腾讯文档", "语雀", "抖音", "Sign in", "Log in"}


async def _page_meta(ctx: ResearchContext, url: str, kind: str) -> LinkMeta:
    provider = link_provider(url)
    base_meta = {"provider": provider} if provider else {}
    if kind == "video" and _match_host(_host(url), {"youtube.com": "y", "youtu.be": "y"}):
        resp = await _get(ctx, YOUTUBE_OEMBED.format(url=quote(url, safe="")), headers={"Accept": "application/json"})
        data = _json(resp)
        if resp.status == 200 and isinstance(data, dict) and data.get("title"):
            return LinkMeta(url=url, kind="video", title=str(data["title"]),
                            meta=base_meta | {k: v for k, v in (("author", data.get("author_name")),) if v})
    resp = await _get(ctx, url)
    if resp.status >= 400:
        return LinkMeta(url=url, kind=kind, meta=base_meta, ok=False, error=f"网页返回 HTTP {resp.status}")
    ctype = resp.content_type
    if ctype and "html" not in ctype and "xml" not in ctype:
        return LinkMeta(url=url, kind=kind, meta=base_meta | {"content_type": ctype})
    doc = html_to_markdown(resp.text())
    title = (doc.meta.get("og:title") or doc.meta.get("twitter:title") or doc.title or "").strip()
    title = _TITLE_SUFFIX.sub("", title).strip()
    if title in _LOGIN_TITLES:
        title = ""
    desc = (doc.meta.get("og:description") or doc.meta.get("description") or "").strip()
    return LinkMeta(url=url, kind=kind, title=title or None, description=desc[:300] or None,
                    meta=base_meta | ({"final_url": resp.url} if resp.url != url else {}))


def _offline_meta(url: str, kind: str) -> LinkMeta:
    """不联网能从链接本身得到的信息（联网失败时返回它）。"""
    if kind == "github" and (repo := github_repo(url)):
        return LinkMeta(url=url, kind="github", title=f"{repo[0]}/{repo[1]}", meta={"owner": repo[0], "repo": repo[1]})
    if kind == "x" and (st := x_status(url)):
        return LinkMeta(url=url, kind="x", title=f"@{st[0]}" if st[0] != "i" else None,
                        meta={"id": st[1]} | ({"screen_name": st[0]} if st[0] != "i" else {}))
    provider = link_provider(url)
    return LinkMeta(url=url, kind=kind, meta={"provider": provider} if provider else {})  # type: ignore[arg-type]


async def enrich_link(ctx: ResearchContext, url: str, *, context_text: str = "") -> LinkMeta:
    """识别链接类别并补充元数据。不抛异常：失败时 ok=False，error 为中文。"""
    u = normalize_url(url)
    kind = classify_link(u)
    if kind == "netdisk":
        return LinkMeta(url=u, kind="netdisk", meta={"provider": netdisk_provider(u)},
                        code=extract_code(u, context_text) or extract_code(url, context_text))
    if kind == "other" or not u:
        return LinkMeta(url=u or str(url or ""), kind="other")
    cache = _cache(ctx)
    ckey = f"enrich|{u}"
    cached = cache.get(ckey)
    if isinstance(cached, dict):
        try:
            return LinkMeta(**cached)
        except (TypeError, ValueError):
            pass
    counter = [0]
    token = _NET_CALLS.set(counter)
    try:
        if kind == "github":
            meta = await _github(ctx, u)
        elif kind == "x":
            meta = await _x(ctx, u)
        elif kind == "wechat_article":
            meta = await _wechat(ctx, u)
        else:
            meta = await _page_meta(ctx, u, kind)
    except UnsafeURLError as exc:
        ctx.logger.info("链接增强已拒绝：%s", exc)
        return _offline_meta(u, kind).model_copy(update={"ok": False, "error": str(exc)})
    except FetchError as exc:
        return _offline_meta(u, kind).model_copy(update={"ok": False, "error": exc.message})
    except Exception as exc:  # noqa: BLE001 — 约定不抛异常
        ctx.logger.warning("链接增强出错（%s）：%s", kind, type(exc).__name__)
        return LinkMeta(url=u, kind=kind, ok=False, error=f"链接增强出错（{type(exc).__name__}）")  # type: ignore[arg-type]
    finally:
        _NET_CALLS.reset(token)
    # 只缓存真正联网拿到的结果（关闭增强或无法解析链接时不缓存，以免之后打开开关也拿不到数据）
    if counter[0] and (meta.ok or (kind == "github" and meta.error and "找不到" in meta.error)):
        cache.set(ckey, meta.model_dump())
    return meta
