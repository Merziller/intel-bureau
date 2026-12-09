"""文本工具：URL 抽取、规范化、口令/提取码识别、脱敏、数字抽取、宽度计算。"""

from __future__ import annotations

import base64
import re
import unicodedata
from typing import Iterable
from urllib.parse import urlsplit, urlunsplit

# 排除空白、控制字符、尖括号/引号/括号、通用标点(U+2000..U+206F)、符号/Emoji、
# CJK 标点与全角字符(U+3000..U+303F, U+FF00..U+FFEF)及中日韩汉字区间，支持单层平衡圆括号
_URL_SEG = (
    r"[^\s<>\"'`{}\[\]()\x00-\x1f\x7f"
    r"\u2000-\u206f\u2600-\u27bf\u3000-\u303f"
    r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef"
    r"\U00010000-\U0010ffff]"
)
URL_RE = re.compile(rf"https?://{_URL_SEG}+(?:(?:\({_URL_SEG}*\)){_URL_SEG}*)*", re.I)
_TRAILING_NO_PAREN = ".,;:!?]}>'\"，。；：！？）】》」』…、"

# 常见广告/转发跟踪参数（小写比对）
_TRACKING_PARAMS = frozenset({
    "spm", "chksm", "poc_token", "from", "isappinstalled",
    "fbclid", "gclid", "msclkid", "igshid", "mc_cid", "mc_eid",
    "scene", "subscene", "clicktime", "enterid", "ascene", "devicetype",
    "wx_header", "mpshare", "sharer_shareinfo", "sharer_shareinfo_first",
    "vd_source", "share_source", "share_medium", "share_plat",
    "share_session_id", "share_tag", "srcid", "rd2werd",
})
_PSEUDO_ANCHOR_RE = re.compile(
    r"^(?:提取码|提取碼|访问码|提取密码|分享码|密码|口令|wechat_redirect|rd)(?:[:：=＝].*)?$",
    re.I,
)
_INLINE_PSEUDO_ANCHOR_RE = re.compile(
    r"#(?:提取码|提取碼|访问码|提取密码|分享码|密码|口令)(?:[:：=＝][^\s#]*)?$",
    re.I,
)
_SPA_HASH_HOSTS = frozenset({"yun.139.com", "caiyun.139.com"})

# 高置信裸域名白名单（必须带有效路径，绝不误伤 v1.0.22 / config.yaml / node.js 等文件名与版本号）
_BARE_PATH = rf"(?:{_URL_SEG}+(?:(?:\({_URL_SEG}*\)){_URL_SEG}*)*)"
_BARE_DOMAIN_RE = re.compile(
    r"(?<![A-Za-z0-9@/_.:-])("
    # 14 网盘高置信路径
    rf"(?:pan|drive)\.quark\.cn/s/{_BARE_PATH}"
    rf"|(?:pan|yun)\.baidu\.com/(?:s|share)/{_BARE_PATH}"
    rf"|(?:drive|fast)\.uc\.cn/s/{_BARE_PATH}"
    rf"|pan\.xunlei\.com/s/{_BARE_PATH}"
    rf"|(?:www\.)?(?:alipan|aliyundrive)\.com/s/{_BARE_PATH}"
    rf"|(?:caiyun|yun)\.139\.com/(?:m/i|w/i|shareweb/#/|{_BARE_PATH}){_URL_SEG}*"
    rf"|drive\.google\.com/(?:file/d|drive/folders|open){_BARE_PATH}"
    rf"|(?:(?:www|[a-z0-9-]+\.mshare)\.)?(?:123pan\.(?:com|cn)|123684\.com|123865\.com|123912\.com|123592\.com)/s/{_BARE_PATH}"
    rf"|(?:[a-z0-9-]+\.)?(?:lanzou[a-z0-9]*|lanzn|ilanzou|woozooo)\.com/{_BARE_PATH}"
    rf"|(?:h5\.)?cloud\.189\.cn/(?:t|web/share){_BARE_PATH}"
    rf"|(?:[a-z0-9-]+\.)?(?:115|115cdn|anxia)\.com/s/{_BARE_PATH}"
    rf"|(?:[a-z0-9-]+\.)?(?:guangyapan\.com|wukongwp\.com|wukongpan\.com|pan\.wkbrowser\.com|mypikpak\.com)/{_BARE_PATH}"
    rf"|(?:www\.)?(?:feijipan\.com|wenshushu\.cn|weiyun\.com|share\.weiyun\.com|dropbox\.com|cowtransfer\.com|mega\.nz|1drv\.ms)/{_BARE_PATH}"
    # 代码 / 社交 / 频道 / 文档 / 视频 / 学术
    rf"|(?:www\.)?github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/{_BARE_PATH})?"
    rf"|gist\.github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
    rf"|(?:www\.|mobile\.)?(?:x|twitter)\.com/[A-Za-z0-9_]{{1,30}}(?:/{_BARE_PATH})?"
    rf"|(?:www\.)?t\.me/[A-Za-z0-9_+]{{3,}}(?:/{_BARE_PATH})?"
    rf"|mp\.weixin\.qq\.com/s(?:/{_BARE_PATH}|\?{_BARE_PATH})"
    rf"|(?:www\.)?bilibili\.com/video/{_BARE_PATH}"
    rf"|b23\.tv/{_BARE_PATH}"
    rf"|(?:www\.)?youtube\.com/(?:watch\?{_BARE_PATH}|shorts/{_BARE_PATH}|@{_BARE_PATH})"
    rf"|youtu\.be/{_BARE_PATH}"
    rf"|v\.douyin\.com/{_BARE_PATH}"
    rf"|[a-z0-9-]+\.(?:feishu\.cn|larksuite\.com|larkoffice\.com)/(?:docx|docs|doc|wiki|sheets|sheet|base|share|drive|minutes|file)/{_BARE_PATH}"
    rf"|(?:docs\.qq\.com|www\.yuque\.com|yuque\.com|notion\.so|shimo\.im|kdocs\.cn)/{_BARE_PATH}"
    rf"|huggingface\.co/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/{_BARE_PATH})?"
    rf"|arxiv\.org/(?:abs|pdf)/[0-9.]+(?:v\d+)?"
    rf"|www\.[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|cn|org|net|io|ai|dev|app|cc|me|tv|gg|xyz|top|site|tools)(?:/{_BARE_PATH})?"
    r")",
    re.I,
)

# 轻量反混淆：Base64 还原、谐音/全角协议与点号、主机与路径间单空格
_B64_URL_RE = re.compile(r"(?<![A-Za-z0-9+/=_-])aHR0c(?:HM6|Dov)[A-Za-z0-9+/=_-]{6,}")
_DEOBF_PROTO_RE = re.compile(r"\bh\s*[tx]\s*[tx]\s*p\s*(s?)\s*[:：]\s*/\s*/\s*(?=[A-Za-z0-9])", re.I)
_DEOBF_FULLWIDTH_PROTO_RE = re.compile(r"\b(https?)\s*[:：]\s*/\s*/\s*(?=[A-Za-z0-9])", re.I)
_DEOBF_HTPS_RE = re.compile(r"\bhtps://(?=[A-Za-z0-9])", re.I)
_DEOBF_BRACKET_DOT_RE = re.compile(
    r"(?<=[A-Za-z0-9-])\s*(?:\[\.\]|\[dot\]|\(\.\)|\(dot\)|【点】|（点）|\[点\])\s*(?=[A-Za-z0-9-])",
    re.I,
)
_DEOBF_CN_DOT_RE = re.compile(
    r"(?<=[A-Za-z0-9-])(?:\s*点\s*|\s+\.\s+)(?=(?:com|cn|org|net|io|ai|me|tv|cc|gg|xyz|quark|baidu|uc|xunlei|"
    r"alipan|aliyundrive|123pan|139|189|weixin|qq|feishu|bilibili|github)(?![A-Za-z0-9]))",
    re.I,
)
_DEOBF_HOST_PATH_SPACE_RE = re.compile(
    r"(https?://[A-Za-z0-9.-]+\.(?:com|cn|org|net|io|me|tv|nz|im|so|site))\s+"
    rf"(/(?:s|share|t|w|m|video|docx|wiki|file|repos|status)/{_BARE_PATH})",
    re.I,
)

_WS_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[\s\W_]+", re.U)
_BRACKET_EMOJI_RE = re.compile(r"\[[一-龥a-zA-Z]{1,6}\]")

# 脱敏规则（URL 区间内不处理）
_DESENS: dict[str, tuple[re.Pattern[str], str]] = {
    "email": (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[邮箱]"),
    "idcard": (re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"), "[身份证]"),
    "bankcard": (re.compile(r"(?<!\d)(?:\d[ -]?){15,18}\d(?!\d)"), "[银行卡]"),
    "phone": (re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)"), "[手机号]"),
    "wechat_id": (re.compile(r"(?<![A-Za-z0-9])((?:微信号?|加[vV微]|[vV][xX]?|[wW][xX])(?:\s*[:：]\s*|\s+))"
                             r"[A-Za-z][-_A-Za-z0-9]{5,19}(?![A-Za-z0-9])"),
                  r"\1[微信号]"),
}
DESENS_ORDER = ("email", "idcard", "bankcard", "phone", "wechat_id")

_NUM_RE = re.compile(r"\d+(?:[.,]\d+)*(?:\.\d+)?")


def _strip_url_trailing(u: str) -> str:
    """清理 URL 尾部杂标点，同时保留平衡圆括号（如 Wikipedia 链接）并剥离空尾 #。"""
    s = (u or "").strip()
    while s:
        if s[-1] in _TRAILING_NO_PAREN:
            s = s[:-1]
        elif s[-1] == ")" and s.count(")") > s.count("("):
            s = s[:-1]
        elif s[-1] == "#" and not s.endswith("#/"):
            s = s[:-1]
        else:
            break
    return s


def _has_valid_host(u: str) -> bool:
    try:
        host = (urlsplit(u).hostname or "").strip(".")
    except ValueError:
        return False
    if not host:
        return False
    return "." in host or host in ("localhost",) or ":" in host


def _strip_tracking_query(query: str) -> str:
    if not query:
        return ""
    kept: list[str] = []
    for pair in query.split("&"):
        if not pair:
            continue
        key = pair.split("=", 1)[0].lower()
        if key.startswith("utm_") or key in _TRACKING_PARAMS:
            continue
        kept.append(pair)
    return "&".join(kept)


def canonicalize_url(url: str) -> str:
    """规范化 URL：仅小写 scheme 与 host，严格保留 Base62 path 与 query 大小写；
    保留移动云盘 yun.139.com / caiyun.139.com 的 #/ SPA 路由；
    仅剥离 #提取码:... 等伪锚点及 utm_*/spm/chksm/poc_token/from/isappinstalled 等跟踪参数。
    """
    raw = _strip_url_trailing(str(url or "").strip().strip("<>"))
    if not raw:
        return ""
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", raw):
        if re.match(r"^(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}(?:[:/?#]|$)", raw):
            raw = "https://" + raw
        else:
            return raw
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
    try:
        port = parts.port
    except ValueError:
        port = None
    host_fmt = f"[{host}]" if ":" in host else host
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        netloc = f"{host_fmt}:{port}"
    else:
        netloc = host_fmt
    if parts.username:
        userinfo = parts.username + (f":{parts.password}" if parts.password is not None else "")
        netloc = f"{userinfo}@{netloc}"

    # 严格保留 path 大小写
    path = parts.path or ""
    query = _strip_tracking_query(parts.query)

    # Fragment：保留移动云盘 #/ SPA 路由，剥离 #提取码:... 等伪锚点
    frag = parts.fragment or ""
    if frag:
        if _PSEUDO_ANCHOR_RE.match(frag.strip()):
            frag = ""
        else:
            frag = _INLINE_PSEUDO_ANCHOR_RE.sub("", frag).strip()
            if frag.startswith("/") and "?" in frag:
                f_path, f_qs = frag.split("?", 1)
                f_qs_clean = _strip_tracking_query(f_qs)
                frag = f"{f_path}?{f_qs_clean}" if f_qs_clean else f_path

    # 对移动云盘或显式 #/ SPA 路由保留紧邻 #/ 前的路径斜杠，其余剥离尾部 /
    if not (frag.startswith("/") and (host in _SPA_HASH_HOSTS or host.endswith(".139.com") or path.endswith("/"))):
        path = path.rstrip("/")

    out = urlunsplit((scheme, netloc, path, query, frag))
    return out.rstrip("/") if not query and not frag and not path.endswith("/") else out


def _deobfuscate_text(text: str) -> str:
    s = _DEOBF_PROTO_RE.sub(lambda m: f"http{m.group(1).lower()}://", text)
    s = _DEOBF_FULLWIDTH_PROTO_RE.sub(lambda m: f"{m.group(1).lower()}://", s)
    s = _DEOBF_HTPS_RE.sub("https://", s)
    s = _DEOBF_BRACKET_DOT_RE.sub(".", s)
    s = _DEOBF_CN_DOT_RE.sub(".", s)
    s = _DEOBF_HOST_PATH_SPACE_RE.sub(r"\1\2", s)
    return s


def _decode_base64_urls(text: str) -> list[str]:
    found: list[str] = []
    for m in _B64_URL_RE.finditer(text):
        token = m.group(0).replace("-", "+").replace("_", "/")
        pad_len = (-len(token)) % 4
        if pad_len:
            token += "=" * pad_len
        try:
            decoded = base64.b64decode(token, validate=False).decode("utf-8", errors="ignore")
        except Exception:  # noqa: BLE001
            continue
        for um in URL_RE.finditer(decoded):
            u = _strip_url_trailing(um.group(0))
            if len(u) > 10 and _has_valid_host(u) and u not in found:
                found.append(u)
    return found


def extract_urls(text: str) -> list[str]:
    """提取文本中全部 URL：标准 http(s):// + 高置信裸域名 + 轻量谐音/空格/Base64 还原。"""
    src = text or ""
    if not src:
        return []
    out: list[str] = []
    seen: set[str] = set()
    spans: list[tuple[int, int]] = []

    def _add(u: str) -> None:
        cleaned = _strip_url_trailing(u)
        if len(cleaned) <= 10 or not _has_valid_host(cleaned):
            return
        key = canonicalize_url(cleaned)
        if key not in seen:
            seen.add(key)
            out.append(cleaned)

    # 1. 标准 http(s):// URL
    for m in URL_RE.finditer(src):
        spans.append((m.start(), m.end()))
        _add(m.group(0))

    # 2. 高置信裸域名（跳过已被 http(s):// 覆盖的区间）
    for m in _BARE_DOMAIN_RE.finditer(src):
        ms, me = m.start(1), m.end(1)
        if any(s <= ms and me <= e for s, e in spans):
            continue
        _add("https://" + m.group(1))

    # 3. 轻量谐音 / 空格 / 全角符号反混淆
    deobf = _deobfuscate_text(src)
    if deobf != src:
        d_spans: list[tuple[int, int]] = []
        d_urls: list[str] = []
        for m in URL_RE.finditer(deobf):
            d_spans.append((m.start(), m.end()))
            d_urls.append(m.group(0))
        for m in _BARE_DOMAIN_RE.finditer(deobf):
            ms, me = m.start(1), m.end(1)
            if any(s <= ms and me <= e for s, e in d_spans):
                continue
            d_urls.append("https://" + m.group(1))
        for cand in d_urls:
            cleaned = _strip_url_trailing(cand)
            if len(cleaned) <= 10 or not _has_valid_host(cleaned):
                continue
            # 若原先因空格截断出裸主机（如 https://pan.quark.cn），用还原后的完整链接替换
            try:
                cp = urlsplit(cleaned)
                bare_root = f"{cp.scheme.lower()}://{(cp.hostname or '').lower()}"
            except ValueError:
                bare_root = ""
            if bare_root and cp.path and bare_root in seen:
                idx = next((i for i, existing in enumerate(out) if canonicalize_url(existing) == bare_root), None)
                if idx is not None:
                    seen.discard(bare_root)
                    out[idx] = cleaned
                    seen.add(canonicalize_url(cleaned))
                    continue
            _add(cleaned)

    # 4. Base64 aHR0cHM6 / aHR0cDov 还原
    for u in _decode_base64_urls(src):
        _add(u)

    return out


_QUARK_TOKEN_RE = re.compile(r"/~[A-Za-z0-9]{6,32}~:/")
_BAIDU_TOKEN_PATTERNS: tuple[re.Pattern[str], ...] = (
    # 百度网盘口令明确前缀句式，如「百度网盘口令：1#AbCdEf12」「复制...打开百度网盘... 8:/AbCdEf12」
    re.compile(
        r"((?:复制[^\n。]{0,30}打开[^\n。]{0,8})?百度网盘[^\n。]{0,30}?"
        r"(?:口令\s*[:：]?\s*)?([0-9]#[A-Za-z0-9]{6,24}#?|[￥$][A-Za-z0-9]{6,24}[￥$]|[0-9]:/[A-Za-z0-9]{6,24}))",
        re.I,
    ),
    re.compile(
        r"(百度网盘[^\n。]{0,16}口令\s*[:：=＝]?\s*([A-Za-z0-9#￥/_-]{6,32}))",
        re.I,
    ),
    re.compile(
        r"(复制[^\n]{0,36}打开[^\n]{0,8}百度网盘[^\n]{0,24}口令\s*[:：=＝]?\s*([A-Za-z0-9#￥/_-]{6,32}))",
        re.I,
    ),
)


def extract_share_tokens(text: str) -> list[dict[str, str]]:
    """提取夸克中文口令（/~xxxxxxxx~:/）与百度网盘口令句式。"""
    src = text or ""
    if not src:
        return []
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    for m in _QUARK_TOKEN_RE.finditer(src):
        tok = m.group(0)
        key = ("quark", tok)
        if key not in seen:
            seen.add(key)
            out.append({"provider": "quark", "token": tok, "raw": tok})

    for pat in _BAIDU_TOKEN_PATTERNS:
        for m in pat.finditer(src):
            raw = m.group(1).strip()
            tok = m.group(2).strip().rstrip(".,;:!?，。；！？）】")
            if len(tok) < 6:
                continue
            key = ("baidu", tok)
            if key not in seen:
                seen.add(key)
                out.append({"provider": "baidu", "token": tok, "raw": raw})

    return out


_PASSCODE_EXPLICIT_RE = re.compile(
    r"(?:(?:提取码|提取碼|提取密码|访问码|分享码|密码|口令"
    r"|(?<![邀请验证代编号条暗识维解源乱机注册激活兑换优惠二维付款收款])码)\s*[:：=＝]?"
    r"|(?<![A-Za-z])(?:pwd|passcode|password)\s*[:：=＝]?"
    r"|(?<![A-Za-z])code\s*[:：=＝])"
    r"\s*[\"“'‘【\[(（]?\s*([A-Za-z0-9]{4,8})(?![A-Za-z0-9])",
    re.I,
)
_PASSCODE_URL_QS_RE = re.compile(
    r"[?&#](?:pwd|password|passcode|extract_code|access_code|sharepwd)=([A-Za-z0-9]{4,8})(?![A-Za-z0-9])",
    re.I,
)
_BARE_4_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z0-9]{4})(?![A-Za-z0-9_])")
_BARE_UNIT_AFTER_RE = re.compile(r"^\s*(?:元|块|万|千|百|个|人|次|天|年|月|日|小时|分钟|秒|份|条|张|页|字|kb|mb|gb|tb|ms|px|fps|%|￥|\$)", re.I)
_BARE_EXCLUDED_WORDS = frozenset({
    "test", "done", "http", "true", "null", "none", "demo", "free",
    "good", "nice", "cool", "haha", "hehe", "yeah", "sure", "fine",
    "wait", "help", "info", "link", "open", "file", "save", "copy",
    "send", "play", "work", "code", "pass", "chat", "next", "prev",
    "back", "home", "page", "view", "edit", "list", "item", "data",
    "json", "html", "yaml", "toml", "text", "docs", "wiki", "blog",
    "news", "post", "user", "name", "time", "date", "year", "auto",
    "beta", "webp", "jpeg", "tiff", "xlsx", "docx", "pptx", "flac",
    "cuda", "rocm", "onnx", "gguf", "lora", "flux", "qwen", "kimi",
    "bash", "curl", "sudo", "grep", "diff", "push", "pull", "main",
    "init", "venv", "node", "rust", "java", "ruby", "perl", "dart",
    "tool", "apps", "plus", "mini", "nano", "mega", "high", "fast",
    "slow", "more", "less", "also", "just", "only", "very", "much",
    "many", "some", "this", "that", "with", "from", "have", "will",
    "been", "what", "when", "here", "then", "than", "them", "they",
    "your", "like", "love", "need", "want", "know", "look", "make",
    "take", "give", "find", "keep", "show", "tell", "read", "load",
    "exit", "stop", "fail", "warn", "ping", "pong", "fuck", "shit",
    "damn", "nope", "yeah", "okay", "todo", "fixme", "note", "tips",
    "repo", "fork", "star", "pull", "bugs", "logs", "conf", "port",
    "host", "path", "root", "user", "pass", "auth", "sign", "sync",
})
_BARE_SEQ_SET = frozenset({
    "0000", "1111", "2222", "3333", "4444", "5555", "6666", "7777", "8888", "9999",
    "0123", "1234", "2345", "3456", "4567", "5678", "6789",
    "9876", "8765", "7654", "6543", "5432", "4321", "3210",
    "1122", "2233", "5200", "5201", "1314", "1024", "1000", "2000", "3000", "4000", "5000",
    "abcd", "bcde", "cdef", "dcba", "qwer", "asdf", "zxcv",
})


def _is_valid_bare_passcode(tok: str) -> bool:
    if len(tok) != 4 or not tok.isascii() or not tok.isalnum():
        return False
    low = tok.lower()
    if low in _BARE_EXCLUDED_WORDS or low in _BARE_SEQ_SET:
        return False
    if len(set(low)) == 1:
        return False
    if tok.isdigit():
        val = int(tok)
        if 2020 <= val <= 2035:
            return False
        # 排除连续递增或递减数字（如 1234 / 4321）
        diffs = {int(tok[i + 1]) - int(tok[i]) for i in range(3)}
        if diffs in ({1}, {-1}):
            return False
    return True


def extract_passcode(text: str, *, strict_bare: bool = False) -> tuple[str | None, str]:
    """提取网盘提取码，返回 (code, "explicit" | "inferred" | "none")。

    优先匹配明确引导词（提取码/密码/访问码/口令/pwd/code）或链接内 ?pwd= 参数；
    当 strict_bare=True 时接受高置信 4 位裸字母数字，并严格排除年份（2020-2035）、
    顺口溜/连号（6666/8888/1234/0000 等）与常见短词（test/done/http/true/null/none/demo/free 等）。
    """
    src = (text or "").strip()
    if not src:
        return None, "none"

    # 1. URL 参数中的 pwd / passcode
    qm = _PASSCODE_URL_QS_RE.search(src)
    if qm:
        return qm.group(1), "explicit"

    # 去除 URL 与夸克口令后匹配明确引导词，防止 URL 路径误命中
    no_url = _QUARK_TOKEN_RE.sub(" ", URL_RE.sub(" ", src))
    em = _PASSCODE_EXPLICIT_RE.search(no_url)
    if em:
        return em.group(1), "explicit"

    if not strict_bare:
        return None, "none"

    # 2. 严格裸 4 位提取码
    stripped = no_url.strip(" \t\r\n【】[]()（）\"'“”‘’。！!？?，,、：:")
    if len(stripped) == 4 and _is_valid_bare_passcode(stripped):
        return stripped, "inferred"

    # 短消息内唯一的高置信裸 4 位（排除英文长句与带计量单位的数字）
    compact = collapse_ws(no_url)
    if len(compact) <= 24:
        cands: list[str] = []
        for m in _BARE_4_RE.finditer(compact):
            tok = m.group(1)
            if not _is_valid_bare_passcode(tok):
                continue
            after = compact[m.end():]
            if tok.isdigit() and _BARE_UNIT_AFTER_RE.match(after):
                continue
            has_alpha = any(c.isalpha() for c in tok)
            has_digit = any(c.isdigit() for c in tok)
            # 带周围文字时，要求是字母数字混合，或纯 4 位数字（且非单位金额）
            if (has_alpha and has_digit) or tok.isdigit():
                cands.append(tok)
        if len(cands) == 1:
            return cands[0], "inferred"

    return None, "none"


def norm_url(url: str) -> str:
    """URL 规范化（兼容旧入口，已升级为保留 Base62 大小写的 canonicalize_url）。"""
    return canonicalize_url(url)


def collapse_ws(text: str) -> str:
    return _WS_RE.sub(" ", text or "").strip()


def strip_ws(text: str) -> str:
    """去掉全部空白（证据比对用）。"""
    return _WS_RE.sub("", unicodedata.normalize("NFKC", text or ""))


def norm_for_dedupe(text: str, urls: Iterable[str] | None = None) -> str:
    """去重键：正文去空白和标点统一大小写，同时纳入规范化 URL（保留 Base62 大小写）防不同链接同文案误合并。"""
    src = text or ""
    found_urls = extract_urls(src)
    all_urls: list[str] = []
    seen_u: set[str] = set()
    for u in (*found_urls, *(urls or ())):
        cu = canonicalize_url(str(u or ""))
        if cu and cu not in seen_u:
            seen_u.add(cu)
            all_urls.append(cu)
    body = URL_RE.sub(" ", src)
    t = unicodedata.normalize("NFKC", body).lower()
    t = _BRACKET_EMOJI_RE.sub("", t)
    base = _PUNCT_RE.sub("", t)
    if not all_urls:
        return base
    return f"{base}|u:{','.join(sorted(all_urls))}"


def is_emoji_only(text: str) -> bool:
    t = _BRACKET_EMOJI_RE.sub("", text or "")
    t = _WS_RE.sub("", t)
    if not t:
        return True
    for ch in t:
        cat = unicodedata.category(ch)
        if cat.startswith(("L", "N")):
            return False
    return True


def info_chars(text: str) -> int:
    """有效字符数：字母、数字、汉字。"""
    t = _BRACKET_EMOJI_RE.sub("", text or "")
    return sum(1 for ch in t if unicodedata.category(ch).startswith(("L", "N")))


def desensitize(text: str, kinds: Iterable[str]) -> tuple[str, int]:
    """按配置脱敏，返回 (新文本, 替换次数)。URL 区间保持不变。"""
    kinds = [k for k in DESENS_ORDER if k in set(kinds)]
    if not text or not kinds:
        return text, 0
    spans = [(m.start(), m.end()) for m in URL_RE.finditer(text)]
    pieces: list[str] = []
    last = 0
    for s, e in spans:
        pieces.append(text[last:s])
        pieces.append("\x00URL\x00" + text[s:e] + "\x00")
        last = e
    pieces.append(text[last:])
    total = 0
    out: list[str] = []
    for p in pieces:
        if p.startswith("\x00URL\x00"):
            out.append(p[5:-1])
            continue
        for k in kinds:
            pat, repl = _DESENS[k]
            p, n = pat.subn(repl, p)
            total += n
        out.append(p)
    return "".join(out), total


def numbers_in(text: str) -> list[str]:
    """抽出文本中的数字（去掉千分位逗号）。只统计两位以上或带小数的数，单个数字常是序号。"""
    out: list[str] = []
    for m in _NUM_RE.finditer(text or ""):
        raw = m.group(0).replace(",", "")
        if raw.count(".") > 1:
            continue
        digits = raw.replace(".", "")
        if len(digits) < 2 and "." not in raw:
            continue
        if raw not in out:
            out.append(raw)
    return out


def number_supported(num: str, source_text: str) -> bool:
    """数字是否在原文里出现（忽略千分位逗号与空白）。"""
    src = strip_ws(source_text).replace(",", "").replace("，", "")
    if num in src:
        return True
    if num.endswith(".0") and num[:-2] in src:
        return True
    return False


_CODE_RE = re.compile(r"(?:提取码|提取碼|访问码|密码|口令|(?<![A-Za-z])pwd)\s*[:：=]?\s*([A-Za-z0-9]{4,8})(?![A-Za-z0-9])", re.I)
_PWD_QS = re.compile(r"[?&](?:pwd|password)=([A-Za-z0-9]{4,8})(?![A-Za-z0-9])", re.I)


def share_code(text: str, url: str | None = None) -> str | None:
    """网盘提取码（原文照录）：先看链接里的 ?pwd=，再看这条链接之后、下一条链接之前的「提取码 xxxx」。"""
    if url:
        m = _PWD_QS.search(url)
        if m:
            return m.group(1)
    t = text or ""
    start, end = 0, len(t)
    if url and url in t:
        start = t.find(url) + len(url)
        nxt = URL_RE.search(t, start)
        end = nxt.start() if nxt else len(t)
    m = _CODE_RE.search(t, start, end)
    if m is None and url and url in t:
        before = t[:t.find(url)]
        m = None if URL_RE.search(before) else _CODE_RE.search(before)     # 「提取码 xxxx：链接」的写法
    return m.group(1) if m else None


def fmt_int(n: int | float) -> str:
    return f"{int(round(n)):,}"


def fmt_pct(x: float, digits: int = 1) -> str:
    return f"{x * 100:.{digits}f}%"


def truncate(text: str, n: int, ellipsis: str = "…") -> str:
    text = text or ""
    return text if len(text) <= n else text[: max(0, n - len(ellipsis))] + ellipsis


def display_width(text: str) -> int:
    w = 0
    for ch in text:
        w += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return w


def pad(text: str, width: int) -> str:
    return text + " " * max(0, width - display_width(text))


def first_clause(text: str, max_len: int = 28) -> str:
    """取第一句（标题用），保持原文。"""
    t = collapse_ws(URL_RE.sub("", text or ""))
    t = t.lstrip("【[（(#*>-—·•、 ").strip()
    for sep in ("。", "！", "？", "!", "?", "\n", "；", ";"):
        idx = t.find(sep)
        if 4 <= idx:
            t = t[:idx]
            break
    if len(t) > max_len:
        cut = max((t.rfind(c, 0, max_len) for c in "，,：:、 "), default=-1)
        t = t[:cut] if cut >= 8 else t[:max_len]
    return t.strip(" ，,：:、")
