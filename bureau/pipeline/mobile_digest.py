"""手机端全通道渲染引擎：统一抽取非涉密移动精华结构，并输出飞书 2.0 卡片 / 微信 H5 & Markdown / 企微块 / 手机邮件 HTML。

所有导出函数严格执行：
1. 强过滤 confidential=True 条目（整份报告涉密时只返回安全提示，绝不输出任何涉密数据）；
2. 零回环死链（127.0.0.1 / localhost / ::1 / 0.0.0.0 一律屏蔽）；
3. 严格保留 Base62 网盘 URL 大小写（仅对 scheme/host 做小写去重）；
4. 100% 开源中性，无个人路径或硬编码域名。
"""

from __future__ import annotations

import html
import ipaddress
import json
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

_HIGH_RISK_FLAGS = frozenset({"违法高危", "合规风险", "账号风险", "金钱风险", "广告引流", "版权风险"})
_URL_RE = re.compile(r"https?://[^\s<>\"'\]\)）]+", re.I)
_MD_LINK_RE = re.compile(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)")
_SENSITIVE_WORD_RE = re.compile(
    r"(?:违法高危|实名号|黑产|灰产|刷单|套现|套利|外挂|破解版?|盗号|社工库|跑分|洗钱|翻墙|机场节点|VPN|博彩|赌博|色情|诈骗|引流)",
    re.I,
)
_NETDISK_HOST_LABELS: tuple[tuple[str, str], ...] = (
    ("pan.baidu.com", "百度网盘"),
    ("yun.baidu.com", "百度网盘"),
    ("pan.quark.cn", "夸克网盘"),
    ("fast.uc.cn", "UC 网盘"),
    ("drive.uc.cn", "UC 网盘"),
    ("alipan.com", "阿里云盘"),
    ("aliyundrive.com", "阿里云盘"),
    ("123pan.com", "123 云盘"),
    ("123684.com", "123 云盘"),
    ("123592.com", "123 云盘"),
    ("123865.com", "123 云盘"),
    ("cloud.189.cn", "天翼云盘"),
    ("pan.xunlei.com", "迅雷云盘"),
    ("yun.139.com", "移动云盘"),
    ("ilanzou.com", "蓝奏云"),
    ("feijipan.com", "小飞机网盘"),
    ("weiyun.com", "微云"),
    ("share.weiyun.com", "微云"),
)
_KIND_LABELS: dict[str, str] = {
    "github": "GitHub",
    "wechat_article": "公众号",
    "x": "X / 推特",
    "doc": "文档",
    "web": "精选站",
    "video": "视频",
    "netdisk": "网盘",
    "other": "链接",
}


def _fallback_is_loopback_url(url: str) -> bool:
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        host = (urlsplit(raw).hostname or "").strip().lower().rstrip(".")
    except ValueError:
        return False
    if not host:
        return False
    if host in ("localhost", "localhost.localdomain", "0.0.0.0", "::1", "::"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_unspecified


def _is_loopback_url(url: str) -> bool:
    try:
        from bureau.core.public_url import is_loopback_url
        return bool(is_loopback_url(url))
    except ImportError:
        return _fallback_is_loopback_url(url)


def _public_http_url(url: Any) -> str | None:
    u = str(url or "").strip()
    if not u or not u.startswith(("http://", "https://")):
        return None
    if re.search(r"[\s<>\"']", u):
        return None
    if _is_loopback_url(u):
        return None
    return u


def _dedupe_url_key(url: str) -> str:
    """仅小写 scheme/host，严保 Base62 path/query 大小写！"""
    try:
        sp = urlsplit(url.strip())
    except ValueError:
        return url.strip()
    path = sp.path.rstrip("/") if sp.path != "/" else "/"
    q = f"?{sp.query}" if sp.query else ""
    frag = f"#{sp.fragment}" if sp.fragment else ""
    return f"{sp.scheme.lower()}://{sp.netloc.lower()}{path}{q}{frag}"


def _field(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _is_conf(obj: Any) -> bool:
    if obj is None:
        return False
    val = _field(obj, "confidential", False)
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("1", "true", "yes"):
            return True
        if s in ("", "0", "false", "no"):
            val = False
    if bool(val):
        return True
    meta = _field(obj, "meta", None)
    if isinstance(meta, dict) and bool(meta.get("confidential")):
        return True
    v2 = _field(obj, "v2_data", None)
    if isinstance(v2, dict) and bool(v2.get("confidential")):
        return True
    return False


def _is_high_risk(obj: Any) -> bool:
    flags = set(_field(obj, "risk_flags", None) or ())
    if flags & _HIGH_RISK_FLAGS:
        return True
    if str(_field(obj, "risk_flag", "") or "").strip().lower() == "blocked":
        return True
    if str(_field(obj, "license_grade", "") or "").strip().lower() == "red":
        return True
    meta = _field(obj, "meta", None)
    if isinstance(meta, dict):
        if str(meta.get("license_grade") or "").lower() == "red":
            return True
        if str(meta.get("risk_level") or "").lower() == "high":
            return True
    return False


_VAULT_HIGHLIGHT_LABELS: dict[str, str] = {
    "github": "GitHub",
    "netdisk": "网盘",
    "wechat_article": "公众号",
    "x": "X",
    "pan_search": "搜盘站",
    "tool_site": "工具站",
    "tech_site": "技术站",
    "tg_channel": "频道",
    "doc": "文档",
    "web": "精选站",
}


def _extract_vault_highlights(raw_items: list[Any] | None, *, max_items: int = 3) -> list[dict[str, Any]]:
    """安全抽取可选 3 行链接金库高价值亮点（强滤涉密、高危、red 协议与回环死链）。"""
    lim = max(0, int(max_items))
    if not raw_items or lim == 0:
        return []
    ranked: list[tuple[int, int, int, int, dict[str, Any]]] = []
    seen: set[str] = set()
    for idx, r in enumerate(raw_items):
        if _is_conf(r) or _is_high_risk(r):
            continue
        kind = str(_field(r, "kind", "web") or "web").strip().lower()
        if kind in ("noise", "manual_lead"):
            continue
        raw_url = str(_field(r, "final_url", "") or _field(r, "norm_url", "") or _field(r, "url", "") or "").strip()
        if raw_url and _is_loopback_url(raw_url):
            continue
        pub_url = _public_http_url(raw_url)
        meta = _field(r, "meta", None)
        meta = dict(meta) if isinstance(meta, dict) else {}
        code = str(_field(r, "passcode", "") or _field(r, "code", "") or meta.get("code") or _extract_pwd_from_url(pub_url or "")).strip()
        passphrase = str(_field(r, "share_token", "") or _field(r, "passphrase", "") or meta.get("passphrase") or "").strip()
        if not pub_url and not (kind == "netdisk" and passphrase):
            continue
        dkey = _dedupe_url_key(pub_url) if pub_url else passphrase
        if dkey in seen:
            continue
        seen.add(dkey)
        lgrade = str(_field(r, "license_grade", "") or meta.get("license_grade") or "").strip().lower()
        stars = _safe_int(_field(r, "stars", None) if _field(r, "stars", None) is not None else meta.get("stars"), 0)
        mentions = _safe_int(_field(r, "mention_count", 0), 0)
        provider = _infer_provider(pub_url or "", meta) if kind == "netdisk" else ""
        label = provider if provider else _VAULT_HIGHLIGHT_LABELS.get(kind, "精选")
        title = _short(str(_field(r, "title", "") or pub_url or label), 40)
        summary = _short(str(_field(r, "summary_cn", "") or _field(r, "summary", "") or _field(r, "note", "") or ""), 54)
        if kind == "github" and lgrade == "green":
            pri = 4
        elif kind == "netdisk" and (code or passphrase):
            pri = 3
        elif kind == "github":
            pri = 2
        elif kind in ("netdisk", "wechat_article", "x", "tool_site", "pan_search"):
            pri = 1
        else:
            pri = 0
        ranked.append((pri, stars, mentions, -idx, {
            "kind": kind,
            "label": label,
            "title": title,
            "url": pub_url or "",
            "summary": summary,
            "code": code,
            "passphrase": passphrase,
            "stars": stars,
            "license_grade": lgrade,
        }))
    ranked.sort(key=lambda t: (-t[0], -t[1], -t[2], -t[3]))
    return [t[4] for t in ranked[:lim]]


def _infer_provider(url: str, meta: dict[str, Any]) -> str:
    p = str(meta.get("provider") or "").strip()
    if p:
        return p
    if url:
        try:
            host = (urlsplit(url).hostname or "").lower()
        except ValueError:
            host = ""
        for domain, label in _NETDISK_HOST_LABELS:
            if host == domain or host.endswith("." + domain):
                return label
        if "lanzou" in host:
            return "蓝奏云"
    return "网盘"


def _extract_pwd_from_url(url: str) -> str:
    if not url:
        return ""
    try:
        qs = parse_qs(urlsplit(url).query)
        vals = qs.get("pwd") or qs.get("code") or []
        return str(vals[0]).strip() if vals else ""
    except ValueError:
        return ""


def _short(text: Any, limit: int = 48) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(s) <= limit:
        return s
    return s[: max(1, limit - 1)] + "…"


def _esc_md(text: Any) -> str:
    return re.sub(r"([\\`*_\[\]<>])", r"\\\1", str(text or "").replace("\r", "").replace("\n", " "))


def _safe_int(v: Any, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _parse_overview_trends(overview_md: str, summary_md: str) -> tuple[str, list[str]]:
    summary_line = ""
    trends: list[str] = []
    ov = (overview_md or "").strip()
    if ov:
        m = re.search(r"\*\*一句话\*\*[：:]\s*(.+)", ov)
        if m:
            summary_line = m.group(1).strip()
        sec = re.search(r"###\s*今日风向(?:速览)?\s*\n(.*?)(?:\n###|\Z)", ov, re.S)
        if sec:
            for line in sec.group(1).splitlines():
                line = line.strip()
                m_item = re.match(r"^(?:\d+[.)]|[-*+])\s+(.+)$", line)
                if m_item:
                    txt = re.sub(r"\*\*(.+?)\*\*", r"\1", m_item.group(1)).strip()
                    if txt and "没有足够的信息" not in txt:
                        trends.append(txt)
    if not trends and summary_md:
        for line in summary_md.splitlines():
            s = line.strip()
            m_b = re.match(r"^(?:[-*+]|\d+[.)])\s+(.+)$", s)
            if m_b:
                item = re.sub(r"\*\*(.+?)\*\*", r"\1", m_b.group(1)).strip()
                if item and not _URL_RE.search(item) and "127.0.0.1" not in item:
                    trends.append(item)
    return summary_line, trends[:5]


def _extract_fallback_notes(title: str, summary_md: str, summary_text: str) -> list[str]:
    """当报告无结构化专题/资源/风向列表（如通道测试消息或纯文本简报）时，提取无死链概要段落。"""
    raw = (summary_md or summary_text or "").strip()
    if not raw:
        return []
    norm_title = re.sub(r"[\s#*·|｜:：-]+", "", title or "")
    notes: list[str] = []
    for line in raw.splitlines():
        s = line.strip()
        if not s or "完整归档已保存至本机工作台" in s:
            continue
        # 剥离 Markdown 链接中的回环死链或裸回环 URL
        s = _MD_LINK_RE.sub(lambda m: m.group(1) if _is_loopback_url(m.group(2)) else m.group(0), s)
        s = _URL_RE.sub(lambda m: "" if _is_loopback_url(m.group(0)) else m.group(0), s).strip()
        s = re.sub(r"^#{1,6}\s+", "", s)
        s = re.sub(r"^\*\*(.+?)\*\*$", r"\1", s).strip()
        if not s:
            continue
        if not notes and norm_title and re.sub(r"[\s#*·|｜:：-]+", "", s) == norm_title:
            continue
        notes.append(_short(s, 140))
        if len(notes) >= 6:
            break
    return notes


def _normalize_doc_links(report: Any) -> dict[str, str]:
    raw = _field(report, "doc_links", None)
    if not raw and isinstance(_field(report, "v2_data", None), dict):
        raw = report["v2_data"].get("doc_links")
    out: dict[str, str] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            u = _public_http_url(v)
            if u:
                out[str(k)] = u
    return out


def _resolve_cta_urls(
    sections: dict[str, Any],
    *,
    doc_url: str | None = None,
    wiki_url: str | None = None,
    remote_url: str | None = None,
) -> tuple[str | None, str | None, str | None]:
    dl = sections.get("doc_links") or {}
    d = _public_http_url(doc_url) or _public_http_url(dl.get("feishu_doc")) or next(
        (_public_http_url(v) for k, v in dl.items() if k != "feishu_wiki" and _public_http_url(v)), None
    )
    w = _public_http_url(wiki_url) or _public_http_url(dl.get("feishu_wiki"))
    r = _public_http_url(remote_url) or _public_http_url(sections.get("dashboard_url"))
    return d, w, r


def _scrub_for_wechat(text: str) -> str:
    s = _MD_LINK_RE.sub(r"\1", str(text or ""))
    s = _URL_RE.sub("", s)
    s = re.sub(r"\bwww\.[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:/[^\s]*)?", "", s, flags=re.I)
    s = _SENSITIVE_WORD_RE.sub("[合规提示]", s)
    s = re.sub(r"[ \t]{2,}", " ", s)
    return s.strip()


def build_mobile_sections(report: Any, *, max_netdisk: int = 10, max_links: int = 8) -> dict[str, Any]:
    """抽取手机端所需结构化内容（兼容 ReportPayload / dict / 普通对象），强滤涉密与回环死链。"""
    title = str(_field(report, "title", "") or "每日情报风向标").strip()
    date_label = str(_field(report, "date_label", "") or "").strip()
    window_label = str(_field(report, "window_label", "") or "").strip()
    report_id = str(_field(report, "report_id", "") or _field(report, "id", "") or "").strip()

    if _is_conf(report):
        return {
            "report_id": report_id,
            "title": "🔒 涉密内参（仅限本机授权查阅）",
            "date_label": date_label,
            "window_label": window_label,
            "confidential": True,
            "summary_line": "该报告属于涉密签约群内参，严禁外发至任何移动端通道。",
            "kpis": {"messages_raw": 0, "messages_clean": 0, "snr": 0.0, "articles": 0, "netdisk": 0, "github": 0, "links": 0},
            "trends": [],
            "headlines": [],
            "articles": [],
            "netdisk": [],
            "github": [],
            "articles_links": [],
            "links": [],
            "resource_pools": {"github": [], "x": [], "wechat_article": [], "netdisk": []},
            "vault_highlights": [],
            "fallback_notes": [],
            "dashboard_url": None,
            "doc_links": {},
            "summary_md": "",
            "summary_text": "",
            "full_md": "",
        }

    v2 = _field(report, "v2_data", None)
    v2 = v2 if isinstance(v2, dict) else {}
    sections_map = _field(report, "sections", None)
    if not isinstance(sections_map, dict):
        sections_map = v2.get("sections") if isinstance(v2.get("sections"), dict) else {}
    stats = _field(report, "stats", None)
    stats = stats if isinstance(stats, dict) else {}

    raw_articles = list(_field(report, "articles", None) or v2.get("articles") or [])
    raw_resources = list(_field(report, "resources", None) or v2.get("resources") or [])
    raw_headlines = list(_field(report, "headlines", None) or [])
    raw_judgments = list(_field(report, "judgments", None) or [])

    summary_md = str(_field(report, "summary_md", "") or "")
    summary_text = str(_field(report, "summary_text", "") or "")
    full_md = str(_field(report, "full_md", "") or "")

    ov_line, parsed_trends = _parse_overview_trends(str(sections_map.get("overview") or ""), summary_md)
    summary_line = str(v2.get("summary") or ov_line or "").strip()

    trends: list[str] = []
    for j in raw_judgments:
        if _is_conf(j):
            continue
        jt = str(_field(j, "text", "") or "").strip()
        if jt:
            jb = str(_field(j, "basis", "") or "").strip()
            trends.append(f"{jt}（{jb}）" if jb else jt)
    if not trends:
        trends = parsed_trends

    headlines: list[dict[str, Any]] = []
    for h in raw_headlines:
        if _is_conf(h):
            continue
        ht = str(_field(h, "title", "") or "").strip()
        if not ht:
            continue
        flags = list(_field(h, "risk_flags", None) or [])
        if "违法高危" in flags:
            continue
        headlines.append({
            "title": ht,
            "hook": str(_field(h, "hook", "") or "").strip(),
            "category": str(_field(h, "category", "") or "").strip(),
            "score": float(_field(h, "score", 0.0) or 0.0),
            "sources": list(_field(h, "sources", None) or []),
            "risk_flags": flags,
            "links": [u for u in (_public_http_url(x) for x in (_field(h, "links", None) or [])) if u],
        })
    if not trends and headlines:
        trends = [f"{h['title']}：{h['hook']}" if h["hook"] and h["hook"] != h["title"] else h["title"] for h in headlines[:4]]
    if not summary_line and headlines:
        summary_line = f"今日聚焦 {headlines[0]['title']}" + (f"：{headlines[0]['hook']}" if headlines[0]["hook"] else "")

    articles: list[dict[str, Any]] = []
    for a in raw_articles:
        if _is_conf(a):
            continue
        flags = list(_field(a, "risk_flags", None) or [])
        if "违法高危" in flags:
            continue
        atitle = str(_field(a, "title", "") or "").strip()
        if not atitle:
            continue
        ahook = str(_field(a, "hook", "") or "").strip()
        srcs = list(_field(a, "sources", None) or _field(a, "source_lines", None) or [])
        src_strs: list[str] = []
        for s in srcs[:3]:
            if isinstance(s, str):
                src_strs.append(s)
            elif isinstance(s, dict):
                parts = [str(s.get("group_name") or ""), str(s.get("sender") or "")]
                src_strs.append(" · ".join(x for x in parts if x))
        raw_vids = list(_field(a, "videos", None) or [])
        videos: list[dict[str, Any]] = []
        for v in raw_vids:
            if not isinstance(v, dict) or _is_conf(v):
                continue
            videos.append({
                "name": str(v.get("name") or "群视频"),
                "url": str(v.get("url") or ""),
                "poster_url": str(v.get("poster_url") or ""),
                "duration_sec": float(v.get("duration_sec") or 0.0),
                "width": _safe_int(v.get("width"), 0),
                "height": _safe_int(v.get("height"), 0),
                "why": str(v.get("why") or ""),
                "group_name": str(v.get("group_name") or ""),
                "sender": str(v.get("sender") or ""),
            })
        articles.append({
            "id": str(_field(a, "id", "") or ""),
            "seq": _safe_int(_field(a, "seq", len(articles) + 1), len(articles) + 1),
            "title": atitle,
            "hook": ahook,
            "one_liner": ahook or atitle,
            "category": str(_field(a, "category", "") or "").strip(),
            "body_md": str(_field(a, "body_md", "") or ""),
            "risk_flags": flags,
            "sources": [x for x in src_strs if x],
            "image_paths": list(_field(a, "image_paths", None) or _field(a, "images", None) or []),
            "videos": videos,
            "is_memo": bool(_field(a, "is_memo", False)),
        })
    articles.sort(key=lambda x: x["seq"])

    netdisk: list[dict[str, Any]] = []
    seen_nd: set[str] = set()
    github_candidates: list[tuple[int, int, dict[str, Any]]] = []
    other_candidates: list[tuple[int, int, dict[str, Any]]] = []
    seen_links: set[str] = set()

    for idx, r in enumerate(raw_resources):
        if _is_conf(r):
            continue
        kind = str(_field(r, "kind", "other") or "other").strip().lower()
        meta = _field(r, "meta", None)
        meta = dict(meta) if isinstance(meta, dict) else {}
        raw_url = str(_field(r, "url", "") or "").strip()
        if raw_url and _is_loopback_url(raw_url):
            continue
        pub_url = _public_http_url(raw_url)
        flags = list(_field(r, "risk_flags", None) or [])
        r_title = str(_field(r, "title", "") or pub_url or "精选资源").strip()
        note = str(_field(r, "note", "") or "").strip()
        group_name = str(_field(r, "group_name", "") or "").strip()
        shared_by = str(_field(r, "shared_by", "") or "").strip()

        if kind == "netdisk":
            if "违法高危" in flags:
                continue
            code = str(_field(r, "code", "") or meta.get("code") or _extract_pwd_from_url(pub_url or "")).strip()
            passphrase = str(meta.get("passphrase") or meta.get("command") or meta.get("kouling") or "").strip()
            if not pub_url and not passphrase:
                continue
            dkey = _dedupe_url_key(pub_url) if pub_url else passphrase
            if dkey in seen_nd:
                continue
            seen_nd.add(dkey)
            provider = _infer_provider(pub_url or "", meta)
            if pub_url and code:
                copy_text = f"{pub_url}\n提取码：{code}"
            elif passphrase and pub_url:
                copy_text = f"{passphrase}\n{pub_url}"
            else:
                copy_text = pub_url or passphrase
            ext_sync = meta.get("external_sync") if isinstance(meta.get("external_sync"), dict) else {}
            pw_sync = ext_sync.get("pan_workbench") if isinstance(ext_sync.get("pan_workbench"), dict) else {}
            raw_mstatus = str(_field(r, "monetize_status", "") or "").strip().lower()
            is_ready = (
                raw_mstatus in ("ready", "monetize_ready")
                or bool(meta.get("monetize_ready") or meta.get("monetized") or meta.get("relayed") or meta.get("own_link"))
                or str(pw_sync.get("relay_status") or "").strip().lower() in ("relayed", "completed", "done", "success")
            )
            netdisk.append({
                "title": r_title,
                "provider": provider,
                "url": pub_url or "",
                "code": code,
                "passphrase": passphrase,
                "copy_text": copy_text,
                "group_name": group_name,
                "shared_by": shared_by,
                "note": note,
                "risk_flags": flags,
                "monetize_status": "ready" if is_ready else "pending_wash",
                "monetize_label": "创收可用" if is_ready else "待洗内阅线索",
            })
        else:
            if not pub_url or _is_high_risk(r):
                continue
            dkey = _dedupe_url_key(pub_url)
            if dkey in seen_links:
                continue
            seen_links.add(dkey)
            stars = _safe_int(meta.get("stars"), 0)
            lang = str(meta.get("language") or "").strip()
            author = str(meta.get("author") or "").strip()
            entry = {
                "kind": kind,
                "kind_label": _KIND_LABELS.get(kind, "链接"),
                "title": r_title,
                "url": pub_url,
                "stars": stars,
                "language": lang,
                "author": author,
                "note": note,
                "group_name": group_name,
                "shared_by": shared_by,
                "meta": meta,
            }
            if kind == "github":
                github_candidates.append((stars, 1 if note else 0, entry))
            else:
                pri = {"wechat_article": 4, "doc": 3, "x": 2, "web": 2, "video": 1}.get(kind, 0)
                other_candidates.append((pri, -idx, entry))

    netdisk.sort(key=lambda x: (0 if (x["code"] or x["passphrase"]) else 1, 0 if x["note"] else 1))
    netdisk = netdisk[: max(0, int(max_netdisk))]

    github_candidates.sort(key=lambda t: (-t[0], -t[1], t[2]["title"].lower()))
    other_candidates.sort(key=lambda t: (-t[0], -t[1]))

    github_list = [t[2] for t in github_candidates[: max(0, int(max_links))]]
    art_links_list = [t[2] for t in other_candidates[: max(0, int(max_links))]]
    x_list = [t[2] for t in other_candidates if t[2].get("kind") == "x"][: max(0, int(max_links))]
    wx_list = [t[2] for t in other_candidates if t[2].get("kind") == "wechat_article"][: max(0, int(max_links))]

    # 合并精选链接：优先 GitHub（按星数），再穿插文章/精品站
    combined_links: list[dict[str, Any]] = []
    limit_links = max(0, int(max_links))
    if limit_links > 0:
        gh_quota = min(len(github_list), max(1, (limit_links * 2 + 2) // 3)) if art_links_list else len(github_list)
        combined_links.extend(github_list[:gh_quota])
        for item in art_links_list:
            if len(combined_links) >= limit_links:
                break
            combined_links.append(item)
        for item in github_list[gh_quota:]:
            if len(combined_links) >= limit_links:
                break
            combined_links.append(item)

    raw_n = _safe_int(stats.get("messages_raw"), 0)
    clean_n = _safe_int(stats.get("messages_clean"), 0)
    snr_val = float(stats.get("snr") or 0.0)
    doc_links = _normalize_doc_links(report)
    dash_url = _public_http_url(_field(report, "dashboard_url", None))
    raw_vh = _field(report, "vault_highlights", None)
    if raw_vh is None:
        raw_vh = v2.get("vault_highlights")
    if raw_vh is None and isinstance(v2.get("summary_meta"), dict):
        raw_vh = v2["summary_meta"].get("vault_highlights")
    if raw_vh is None:
        raw_vh = stats.get("vault_highlights")
    vault_highlights = _extract_vault_highlights(list(raw_vh) if isinstance(raw_vh, list) else [], max_items=3)
    has_structured = bool(summary_line or trends or netdisk or combined_links or articles or vault_highlights)
    fallback_notes = [] if has_structured else _extract_fallback_notes(title, summary_md, summary_text)

    return {
        "report_id": report_id,
        "title": title,
        "date_label": date_label,
        "window_label": window_label,
        "confidential": False,
        "summary_line": summary_line,
        "kpis": {
            "messages_raw": raw_n,
            "messages_clean": clean_n,
            "snr": snr_val,
            "articles": len(articles),
            "netdisk": len(netdisk),
            "github": len(github_list),
            "links": len(combined_links),
        },
        "trends": trends,
        "headlines": headlines,
        "articles": articles,
        "netdisk": netdisk,
        "github": github_list,
        "articles_links": art_links_list,
        "links": combined_links,
        "resource_pools": {
            "github": github_list,
            "x": x_list,
            "wechat_article": wx_list,
            "netdisk": netdisk,
        },
        "vault_highlights": vault_highlights,
        "fallback_notes": fallback_notes,
        "dashboard_url": dash_url,
        "doc_links": doc_links,
        "summary_md": summary_md,
        "summary_text": summary_text,
        "full_md": full_md,
    }


# ---------------------------------------------------------------- 1. 飞书 Schema 2.0 互动卡片

def _feishu_netdisk_lines(items: list[dict[str, Any]], start_idx: int = 1) -> str:
    blocks: list[str] = []
    for idx, item in enumerate(items, start=start_idx):
        src = f" · {item['group_name']}" if item.get("group_name") else ""
        head = f"**{idx}. [{_esc_md(item['provider'])}] {_esc_md(_short(item['title'], 42))}**{_esc_md(src)}"
        code_parts: list[str] = []
        if item.get("url"):
            code_parts.append(f"`{item['url']}`")
        if item.get("passphrase"):
            code_parts.append(f"口令：`{item['passphrase']}`")
        if item.get("code"):
            code_parts.append(f"提取码：`{item['code']}`")
        blocks.append(head + "\n" + "  ".join(code_parts))
    return "\n\n".join(blocks)


def render_feishu_card(
    report: Any,
    *,
    doc_url: str | None = None,
    wiki_url: str | None = None,
    remote_url: str | None = None,
    max_netdisk: int = 10,
    max_links: int = 8,
) -> dict[str, Any]:
    """返回合法飞书 Schema 2.0 互动卡片 JSON（header + KPI + 独立行内 code 网盘 + collapsible_panel + 条件化按钮）。"""
    sec = build_mobile_sections(report, max_netdisk=max_netdisk, max_links=max_links)
    if sec["confidential"]:
        return {
            "schema": "2.0",
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {"tag": "plain_text", "content": "🔒 涉密内参已隔离归档"},
                "template": "red",
            },
            "body": {"elements": [{"tag": "markdown", "content": sec["summary_line"]}]},
        }

    k = sec["kpis"]
    elements: list[dict[str, Any]] = []

    # KPI + 风向
    kpi_line = (
        f"**📊 情报速览**：有效消息 {k['messages_clean']}/{k['messages_raw']}"
        + (f"（信噪比 {k['snr'] * 100:.1f}%）" if k["messages_raw"] else "")
        + f"｜专题 {k['articles']} 篇｜网盘 {k['netdisk']} 套｜精选 {k['links']} 条"
    )
    top_parts = [kpi_line]
    if sec["summary_line"]:
        top_parts.append(f"> **一句话**：{_esc_md(_short(sec['summary_line'], 140))}")
    if sec["trends"]:
        t_lines = ["**🧭 今日风向**"] + [f"{i}. {_esc_md(_short(t, 90))}" for i, t in enumerate(sec["trends"][:4], 1)]
        top_parts.append("\n".join(t_lines))
    elif sec.get("fallback_notes"):
        top_parts.append("\n\n".join(_esc_md(p) for p in sec["fallback_notes"]))
    elements.append({"tag": "markdown", "content": "\n\n".join(top_parts)})

    # Top 5 网盘（绝不用挤成一团的 Markdown 表格）
    nd = sec["netdisk"]
    if nd:
        elements.append({"tag": "hr"})
        top_nd = nd[:5]
        elements.append({
            "tag": "markdown",
            "content": f"**💾 热门网盘直存（Top {len(top_nd)}）**\n\n" + _feishu_netdisk_lines(top_nd, 1),
        })
        if len(nd) > 5:
            rest_nd = nd[5:]
            elements.append({
                "tag": "collapsible_panel",
                "expanded": False,
                "header": {"title": {"tag": "plain_text", "content": f"展开第 6~{5 + len(rest_nd)} 条网盘资源"}},
                "border": {"color": "grey", "corner_radius": "6px"},
                "padding": "8px 12px",
                "elements": [{"tag": "markdown", "content": _feishu_netdisk_lines(rest_nd, 6)}],
            })

    # Top 5 精选 GitHub / 外链
    top_links = sec["links"][:5]
    if top_links:
        elements.append({"tag": "hr"})
        lk_lines = ["**🔗 精选 GitHub 与绿灯外链**"]
        for i, item in enumerate(top_links, 1):
            badge = f" ⭐{item['stars']}" if item.get("stars") else f" · {item['kind_label']}"
            note = f" — {_esc_md(_short(item['note'], 48))}" if item.get("note") else ""
            lk_lines.append(f"{i}. [{_esc_md(_short(item['title'], 40))}]({item['url']}){badge}{note}")
        elements.append({"tag": "markdown", "content": "\n".join(lk_lines)})

    # 可选 3 行链接金库亮点（仅当报告含非涉密高价值链接摘要时渲染）
    vh_items = sec.get("vault_highlights") or []
    if vh_items:
        elements.append({"tag": "hr"})
        vh_lines = ["**💎 链接金库精选亮点**"]
        for i, item in enumerate(vh_items[:3], 1):
            star_txt = f" ⭐{item['stars']}" if item.get("stars") else ""
            sum_txt = f" — {_esc_md(_short(item['summary'], 44))}" if item.get("summary") else ""
            code_txt = f" · 提取码 `{item['code']}`" if item.get("code") else ""
            if item.get("url"):
                vh_lines.append(
                    f"{i}. **[{_esc_md(item['label'])}]** [{_esc_md(_short(item['title'], 36))}]({item['url']}){star_txt}{sum_txt}{code_txt}"
                )
            elif item.get("passphrase"):
                vh_lines.append(
                    f"{i}. **[{_esc_md(item['label'])}]** {_esc_md(_short(item['title'], 36))} 口令：`{item['passphrase']}`{sum_txt}"
                )
        if len(vh_lines) > 1:
            elements.append({"tag": "markdown", "content": "\n".join(vh_lines)})

    # 专题要点折叠卡
    if sec["articles"]:
        art_lines = [
            f"**{a['seq']:02d}. {_esc_md(_short(a['title'], 40))}**：{_esc_md(_short(a['one_liner'], 70))}"
            for a in sec["articles"][:10]
        ]
        elements.append({
            "tag": "collapsible_panel",
            "expanded": False,
            "header": {"title": {"tag": "plain_text", "content": f"📌 今日专题要点（{len(sec['articles'])} 篇）"}},
            "border": {"color": "grey", "corner_radius": "6px"},
            "padding": "8px 12px",
            "elements": [{"tag": "markdown", "content": "\n\n".join(art_lines)}],
        })

    # 条件化底部按钮：仅当存在合法非回环链接时才渲染按钮
    d_url, w_url, r_url = _resolve_cta_urls(sec, doc_url=doc_url, wiki_url=wiki_url, remote_url=remote_url)
    btn_specs: list[tuple[str, str, str]] = []
    if d_url:
        btn_specs.append(("查看飞书云文档", d_url, "primary"))
    if w_url and w_url != d_url:
        btn_specs.append(("打开知识库目录", w_url, "default"))
    if r_url:
        btn_specs.append(("在工作台查看", r_url, "default" if btn_specs else "primary"))

    if btn_specs:
        elements.append({"tag": "hr"})
        elements.append({
            "tag": "column_set",
            "flex_mode": "none",
            "horizontal_spacing": "small",
            "columns": [
                {
                    "tag": "column",
                    "width": "auto",
                    "elements": [{
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": label},
                        "type": btype,
                        "behaviors": [{"type": "open_url", "default_url": url}],
                    }],
                }
                for label, url, btype in btn_specs
            ],
        })
    else:
        elements.append({"tag": "markdown", "content": "> 📄 完整归档已保存至本机工作台（手机无死链直读版）"})

    sub_parts = [p for p in (sec["date_label"], "手机直读精华") if p]
    card: dict[str, Any] = {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": _short(sec["title"], 96)},
            "subtitle": {"tag": "plain_text", "content": " · ".join(sub_parts)[:96]},
            "template": "blue",
        },
        "body": {"elements": elements},
    }

    # 硬保 20 KB Webhook 上限内（保留 1.5 KB 给签名与外层信封）
    while len(json.dumps(card, ensure_ascii=False).encode("utf-8")) > 18500 and len(elements) > 2:
        # 优先移除折叠面板，再精简列表
        removed = False
        for i in range(len(elements) - 1, 0, -1):
            if elements[i].get("tag") == "collapsible_panel":
                elements.pop(i)
                removed = True
                break
        if not removed:
            elements.pop(-2 if len(elements) > 2 else -1)
    return card


# ---------------------------------------------------------------- 2. 微信服务号（HTML / Markdown / 999 降级）

def _fit_utf8(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[: max(1, max_bytes)].decode("utf-8", errors="ignore").rstrip()


def _wechat_html_doc(
    sec: dict[str, Any],
    *,
    nd_items: list[dict[str, Any]],
    lk_items: list[dict[str, Any]],
    art_items: list[dict[str, Any]],
    trend_items: list[str],
    doc_url: str | None,
    remote_url: str | None,
    strip_urls: bool,
    vh_items: list[dict[str, Any]] | None = None,
) -> str:
    e = html.escape
    clean_t = _scrub_for_wechat if strip_urls else (lambda x: str(x or ""))
    k = sec["kpis"]
    parts: list[str] = [
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{e(_short(clean_t(sec["title"]), 60))}</title></head>'
        '<body style="margin:0;padding:12px;background:#f5f7fa;color:#0f172a;'
        'font-family:-apple-system,BlinkMacSystemFont,PingFang SC,Microsoft YaHei UI,sans-serif;line-height:1.65;">'
        '<div style="max-width:640px;margin:0 auto;background:#ffffff;border:1px solid #d0d7de;'
        'border-radius:10px;padding:16px;">'
        f'<h1 style="margin:0 0 6px;font-size:19px;line-height:1.4;color:#0f172a;">{e(clean_t(sec["title"]))}</h1>'
        f'<p style="margin:0 0 12px;font-size:13px;color:#334155;">{e(sec["date_label"])}'
        f' · 专题 {k["articles"]} · 网盘 {k["netdisk"]} · 精选 {k["links"]}</p>'
    ]
    if sec["summary_line"]:
        parts.append(
            '<div style="padding:10px 12px;margin:0 0 12px;background:#eff6ff;border-left:4px solid #1d4ed8;'
            f'border-radius:4px;font-size:14px;color:#1e293b;"><strong>一句话：</strong>{e(_short(clean_t(sec["summary_line"]), 160))}</div>'
        )
    if trend_items:
        lis = "".join(f'<li style="margin:4px 0;">{e(_short(clean_t(t), 100))}</li>' for t in trend_items)
        parts.append(
            '<h2 style="margin:14px 0 8px;font-size:16px;color:#0f172a;border-bottom:1px solid #e2e8f0;padding-bottom:4px;">今日风向</h2>'
            f'<ol style="margin:0 0 12px;padding-left:20px;font-size:14px;color:#1e293b;">{lis}</ol>'
        )
    elif sec.get("fallback_notes"):
        ps = "".join(f'<p style="margin:6px 0;font-size:14px;color:#1e293b;">{e(clean_t(p))}</p>' for p in sec["fallback_notes"])
        parts.append(f'<div style="margin:8px 0 12px;">{ps}</div>')
    if nd_items:
        parts.append(
            '<h2 style="margin:14px 0 8px;font-size:16px;color:#0f172a;border-bottom:1px solid #e2e8f0;padding-bottom:4px;">'
            '热门网盘（长按下方方框直接复制）</h2>'
        )
        for item in nd_items:
            t = e(_short(clean_t(item["title"]), 42))
            prov = e(item["provider"])
            grp = f' · {e(clean_t(item["group_name"]))}' if item.get("group_name") else ""
            if strip_urls:
                box_lines: list[str] = [f"[{prov}] {clean_t(item['title'])}"]
                if item.get("passphrase"):
                    p_clean = _scrub_for_wechat(item["passphrase"])
                    if p_clean:
                        box_lines.append(f"口令：{p_clean}")
                if item.get("code"):
                    box_lines.append(f"提取码：{item['code']}")
                if not item.get("passphrase") and not item.get("code"):
                    box_lines.append("完整链接已脱敏，请在本机工作台查看")
                box_text = "\n".join(box_lines)
            else:
                box_text = item["copy_text"]
            parts.append(
                '<div style="margin:8px 0 12px;padding:10px;background:#f8fafc;border:1px solid #cbd5e1;border-radius:8px;">'
                f'<div style="font-size:14px;font-weight:600;color:#0f172a;">[{prov}] {t}'
                f'<span style="font-weight:400;font-size:12px;color:#475569;">{grp}</span></div>'
                '<pre style="margin:6px 0 0;padding:8px 10px;background:#ffffff;border:1px dashed #64748b;'
                'border-radius:6px;font-family:Consolas,Menlo,monospace;font-size:13px;line-height:1.5;'
                f'white-space:pre-wrap;word-break:break-all;color:#0f172a;">{e(box_text)}</pre></div>'
            )
    if lk_items:
        parts.append(
            '<h2 style="margin:14px 0 8px;font-size:16px;color:#0f172a;border-bottom:1px solid #e2e8f0;padding-bottom:4px;">'
            '精选 GitHub 与外链</h2><ul style="margin:0 0 12px;padding-left:18px;font-size:14px;">'
        )
        for item in lk_items:
            stars = f' <span style="color:#0369a1;">(★{item["stars"]})</span>' if item.get("stars") else ""
            title_txt = e(_short(clean_t(item["title"]), 44))
            note_txt = f' — <span style="color:#334155;">{e(_short(clean_t(item["note"]), 50))}</span>' if item.get("note") else ""
            if strip_urls:
                parts.append(f'<li style="margin:5px 0;"><strong>{title_txt}</strong>{stars}{note_txt}</li>')
            else:
                parts.append(
                    f'<li style="margin:5px 0;"><a href="{e(item["url"])}" style="color:#1d4ed8;text-decoration:none;font-weight:600;">'
                    f'{title_txt}</a>{stars}{note_txt}</li>'
                )
        parts.append("</ul>")
    if vh_items:
        parts.append(
            '<h2 style="margin:14px 0 8px;font-size:16px;color:#0f172a;border-bottom:1px solid #e2e8f0;padding-bottom:4px;">'
            '链接金库精选亮点</h2><ul style="margin:0 0 12px;padding-left:18px;font-size:14px;">'
        )
        for item in vh_items[:3]:
            lbl = e(item["label"])
            title_txt = e(_short(clean_t(item["title"]), 40))
            sum_txt = f' — <span style="color:#334155;">{e(_short(clean_t(item["summary"]), 48))}</span>' if item.get("summary") else ""
            code_txt = f' · 提取码 <code>{e(item["code"])}</code>' if item.get("code") else ""
            if strip_urls or not item.get("url"):
                parts.append(f'<li style="margin:5px 0;"><strong>[{lbl}] {title_txt}</strong>{code_txt}{sum_txt}</li>')
            else:
                parts.append(
                    f'<li style="margin:5px 0;">[{lbl}] <a href="{e(item["url"])}" style="color:#1d4ed8;text-decoration:none;font-weight:600;">'
                    f'{title_txt}</a>{code_txt}{sum_txt}</li>'
                )
        parts.append("</ul>")
    if art_items:
        parts.append(
            '<h2 style="margin:14px 0 8px;font-size:16px;color:#0f172a;border-bottom:1px solid #e2e8f0;padding-bottom:4px;">专题一句话</h2>'
        )
        for a in art_items:
            parts.append(
                f'<p style="margin:6px 0;font-size:13px;color:#1e293b;"><strong>{a["seq"]:02d}. {e(_short(clean_t(a["title"]), 38))}</strong>：'
                f'{e(_short(clean_t(a["one_liner"]), 75))}</p>'
            )

    body_so_far = "".join(parts)
    eff_doc = doc_url if (doc_url and doc_url not in body_so_far) else None
    eff_rem = remote_url if (remote_url and remote_url not in body_so_far) else None
    if not strip_urls and (eff_doc or eff_rem):
        links_html: list[str] = []
        if eff_doc:
            links_html.append(f'<a href="{e(eff_doc)}" style="color:#1d4ed8;font-weight:600;">查看飞书云文档</a>')
        if eff_rem:
            links_html.append(f'<a href="{e(eff_rem)}" style="color:#1d4ed8;font-weight:600;">打开工作台完整报告</a>')
        parts.append(
            '<div style="margin-top:14px;padding-top:10px;border-top:1px solid #e2e8f0;font-size:13px;">'
            + " ｜ ".join(links_html) + "</div>"
        )
    elif strip_urls or not (doc_url or remote_url):
        parts.append(
            '<p style="margin:14px 0 0;padding-top:10px;border-top:1px solid #e2e8f0;font-size:12px;color:#475569;">'
            '完整归档已保存至本机工作台</p>'
        )
    parts.append("</div></body></html>")
    return "".join(parts)


def _wechat_markdown_doc(
    sec: dict[str, Any],
    *,
    nd_items: list[dict[str, Any]],
    lk_items: list[dict[str, Any]],
    art_items: list[dict[str, Any]],
    trend_items: list[str],
    doc_url: str | None,
    remote_url: str | None,
    strip_urls: bool,
    vh_items: list[dict[str, Any]] | None = None,
) -> str:
    clean_t = _scrub_for_wechat if strip_urls else (lambda x: str(x or ""))
    k = sec["kpis"]
    lines: list[str] = [
        f"# {clean_t(sec['title'])}",
        "",
        f"> {sec['date_label']} · 专题 {k['articles']} 篇 · 网盘 {k['netdisk']} 套 · 精选 {k['links']} 条",
        "",
    ]
    if sec["summary_line"]:
        lines += [f"**一句话**：{clean_t(sec['summary_line'])}", ""]
    if trend_items:
        lines.append("### 今日风向")
        lines += [f"{i}. {_short(clean_t(t), 100)}" for i, t in enumerate(trend_items, 1)]
        lines.append("")
    elif sec.get("fallback_notes"):
        for p in sec["fallback_notes"]:
            lines += [clean_t(p), ""]
    if nd_items:
        lines.append("### 热门网盘（长按代码块复制）")
        lines.append("")
        for i, item in enumerate(nd_items, 1):
            grp = f" · {clean_t(item['group_name'])}" if item.get("group_name") else ""
            lines.append(f"**{i}. [{item['provider']}] {_short(clean_t(item['title']), 40)}**{grp}")
            if strip_urls:
                seg: list[str] = [f"[{item['provider']}] {clean_t(item['title'])}"]
                if item.get("passphrase"):
                    p_clean = _scrub_for_wechat(item["passphrase"])
                    if p_clean:
                        seg.append(f"口令：{p_clean}")
                if item.get("code"):
                    seg.append(f"提取码：{item['code']}")
                lines += ["```text", " | ".join(seg), "```", ""]
            else:
                lines += ["```text", item["copy_text"], "```", ""]
    if lk_items:
        lines.append("### 精选 GitHub 与外链")
        for i, item in enumerate(lk_items, 1):
            stars = f"（⭐{item['stars']}）" if item.get("stars") else ""
            title_txt = _short(clean_t(item["title"]), 44)
            if strip_urls:
                lines.append(f"- {i}. **{title_txt}**{stars}")
            else:
                lines.append(f"- {i}. [{title_txt}]({item['url']}){stars}")
        lines.append("")
    if vh_items:
        lines.append("### 链接金库精选亮点")
        for i, item in enumerate(vh_items[:3], 1):
            title_txt = _short(clean_t(item["title"]), 40)
            sum_txt = f" — {_short(clean_t(item['summary']), 44)}" if item.get("summary") else ""
            code_txt = f" · 提取码 `{item['code']}`" if item.get("code") else ""
            if strip_urls or not item.get("url"):
                lines.append(f"- {i}. **[{item['label']}] {title_txt}**{code_txt}{sum_txt}")
            else:
                lines.append(f"- {i}. [{item['label']}] [{title_txt}]({item['url']}){code_txt}{sum_txt}")
        lines.append("")
    if art_items:
        lines.append("### 专题要点")
        for a in art_items:
            lines.append(f"- **{a['seq']:02d}. {_short(clean_t(a['title']), 36)}**：{_short(clean_t(a['one_liner']), 75)}")
        lines.append("")

    body_so_far = "\n".join(lines)
    eff_doc = doc_url if (doc_url and doc_url not in body_so_far) else None
    eff_rem = remote_url if (remote_url and remote_url not in body_so_far) else None
    if not strip_urls and (eff_doc or eff_rem):
        if eff_doc:
            lines.append(f"👉 [查看飞书云文档]({eff_doc})")
        if eff_rem:
            lines.append(f"👉 [在工作台查看完整报告]({eff_rem})")
    elif strip_urls or not (doc_url or remote_url):
        lines.append("完整归档已保存至本机工作台")
    return "\n".join(lines).strip()


def render_wechat_rich(
    report: Any,
    *,
    mode: str = "markdown",
    doc_url: str | None = None,
    remote_url: str | None = None,
    max_bytes: int = 12000,
    strip_urls: bool = False,
    max_netdisk: int = 10,
    max_links: int = 8,
) -> str:
    """渲染微信服务号专用单条消息（PushPlus/WxPusher HTML 或 Server酱 Markdown），支持 999 脱敏去 URL 降级。"""
    sec = build_mobile_sections(report, max_netdisk=max_netdisk, max_links=max_links)
    budget = max(256, int(max_bytes))
    is_html = str(mode or "markdown").strip().lower() == "html"

    if sec["confidential"]:
        msg = "🔒 涉密签约群内参已保存至本机工作台（严禁外传）。"
        out = f"<!doctype html><html><body style='padding:16px;font-family:sans-serif;'><p>{html.escape(msg)}</p></body></html>" if is_html else msg
        return _fit_utf8(out, budget)

    d_url, _w_url, r_url = _resolve_cta_urls(sec, doc_url=doc_url, remote_url=remote_url)
    if strip_urls:
        d_url, r_url = None, None

    nd_all = sec["netdisk"]
    lk_all = sec["links"]
    art_all = sec["articles"]
    tr_all = sec["trends"]
    vh_all = sec.get("vault_highlights") or []

    # 渐进裁剪，确保单条严格 <= max_bytes（保住 Server酱 Turbo 日额 5 条与 PushPlus 单条限制）
    schedules = [
        (len(nd_all), len(lk_all), len(art_all), len(tr_all), len(vh_all)),
        (len(nd_all), min(6, len(lk_all)), min(6, len(art_all)), min(4, len(tr_all)), min(3, len(vh_all))),
        (min(6, len(nd_all)), min(5, len(lk_all)), min(4, len(art_all)), min(3, len(tr_all)), min(2, len(vh_all))),
        (min(5, len(nd_all)), min(4, len(lk_all)), min(2, len(art_all)), min(3, len(tr_all)), min(1, len(vh_all))),
        (min(3, len(nd_all)), min(3, len(lk_all)), 0, min(2, len(tr_all)), 0),
        (min(2, len(nd_all)), min(1, len(lk_all)), 0, 1, 0),
        (1 if nd_all else 0, 0, 0, 0, 0),
        (0, 0, 0, 0, 0),
    ]
    builder = _wechat_html_doc if is_html else _wechat_markdown_doc
    out = ""
    for n_nd, n_lk, n_art, n_tr, n_vh in schedules:
        candidate = builder(
            sec,
            nd_items=nd_all[:n_nd],
            lk_items=lk_all[:n_lk],
            art_items=art_all[:n_art],
            trend_items=tr_all[:n_tr],
            doc_url=d_url,
            remote_url=r_url,
            strip_urls=strip_urls,
            vh_items=vh_all[:n_vh],
        )
        out = candidate
        if len(candidate.encode("utf-8")) <= budget:
            break

    if len(out.encode("utf-8")) > budget:
        if is_html:
            minimal = (
                '<!doctype html><html><body style="font-family:sans-serif;padding:12px;">'
                f'<p>{html.escape(_short(sec["title"], 40))} — 完整归档已保存至本机工作台</p></body></html>'
            )
            out = minimal if len(minimal.encode("utf-8")) <= budget else _fit_utf8(minimal, budget)
        else:
            out = _fit_utf8(out, budget)

    if strip_urls:
        # 二次兜底：确保任何残余 URL 被完全剔除
        out = _URL_RE.sub("", out)
    return out


# ---------------------------------------------------------------- 3. 企业微信（1~2 条 markdown_v2）

def _wecom_atomic_netdisk_block(idx: int, item: dict[str, Any]) -> str:
    """单条网盘原子块：URL 与提取码/口令永不拆散！"""
    title = _esc_md(_short(item["title"], 38))
    lines = [f"{idx}. **[{_esc_md(item['provider'])}] {title}**"]
    parts: list[str] = []
    if item.get("url"):
        parts.append(f"`{item['url']}`")
    if item.get("passphrase"):
        parts.append(f"口令：`{item['passphrase']}`")
    if item.get("code"):
        parts.append(f"提取码：`{item['code']}`")
    lines.append("   " + " · ".join(parts))
    return "\n".join(lines)


def _pack_wecom_blocks(blocks: list[str], max_bytes: int) -> list[str]:
    chunks: list[str] = []
    cur = ""
    for blk in blocks:
        b = blk.strip()
        if not b:
            continue
        cand = f"{cur}\n\n{b}" if cur else b
        if len(cand.encode("utf-8")) <= max_bytes:
            cur = cand
            continue
        if cur:
            chunks.append(cur)
        if len(b.encode("utf-8")) <= max_bytes:
            cur = b
        else:
            cur = _fit_utf8(b, max_bytes)
    if cur:
        chunks.append(cur)
    return chunks


def render_wecom_chunks(
    report: Any,
    *,
    doc_url: str | None = None,
    remote_url: str | None = None,
    max_bytes: int = 3800,
    max_netdisk: int = 10,
    max_links: int = 8,
) -> list[str]:
    """按逻辑块边界拆分为 1~2 条 markdown_v2（每条 ≤ max_bytes UTF-8 字节），绝不把同条网盘 URL 和提取码劈到两条里。"""
    budget = max(256, int(max_bytes))
    sec = build_mobile_sections(report, max_netdisk=max_netdisk, max_links=max_links)
    if sec["confidential"]:
        return [_fit_utf8("🔒 涉密签约群内参已保存至本机工作台（严禁外传）。", budget)]

    d_url, w_url, r_url = _resolve_cta_urls(sec, doc_url=doc_url, remote_url=remote_url)
    footer_lines: list[str] = []
    if d_url:
        footer_lines.append(f"👉 [查看飞书云文档]({d_url})")
    if w_url and w_url != d_url:
        footer_lines.append(f"👉 [打开知识库目录]({w_url})")
    if r_url:
        footer_lines.append(f"👉 [在工作台查看完整报告]({r_url})")
    if not footer_lines:
        footer_lines.append("📄 完整归档已保存至本机工作台")
    footer_block = "\n".join(footer_lines)

    nd_all = sec["netdisk"]
    lk_all = sec["links"]
    art_all = sec["articles"]
    tr_all = sec["trends"]
    vh_all = sec.get("vault_highlights") or []
    k = sec["kpis"]

    best_chunks: list[str] = []
    plans = [
        (len(nd_all), len(lk_all), min(6, len(art_all)), min(4, len(tr_all)), len(vh_all)),
        (len(nd_all), min(5, len(lk_all)), min(3, len(art_all)), min(3, len(tr_all)), min(2, len(vh_all))),
        (min(6, len(nd_all)), min(4, len(lk_all)), 0, min(2, len(tr_all)), 0),
        (min(4, len(nd_all)), min(3, len(lk_all)), 0, 1, 0),
        (min(2, len(nd_all)), min(1, len(lk_all)), 0, 0, 0),
        (1 if nd_all else 0, 0, 0, 0, 0),
        (0, 0, 0, 0, 0),
    ]
    for n_nd, n_lk, n_art, n_tr, n_vh in plans:
        blocks: list[str] = []
        head = f"# {_esc_md(_short(sec['title'], 56))}\n> {_esc_md(sec['date_label'])} · 专题 {k['articles']} · 网盘 {k['netdisk']} · 精选 {k['links']}"
        if sec["summary_line"]:
            head += f"\n\n**一句话**：{_esc_md(_short(sec['summary_line'], 120))}"
        if n_tr and tr_all[:n_tr]:
            head += "\n\n**今日风向**：\n" + "\n".join(f"- {_esc_md(_short(t, 80))}" for t in tr_all[:n_tr])
        elif sec.get("fallback_notes"):
            head += "\n\n" + "\n\n".join(_esc_md(p) for p in sec["fallback_notes"])
        blocks.append(head)

        if n_nd and nd_all[:n_nd]:
            nd_items = nd_all[:n_nd]
            blocks.append("### 💾 热门网盘直存\n\n" + _wecom_atomic_netdisk_block(1, nd_items[0]))
            for idx, item in enumerate(nd_items[1:], start=2):
                blocks.append(_wecom_atomic_netdisk_block(idx, item))

        if n_lk and lk_all[:n_lk]:
            lk_lines = ["### 🔗 精选 GitHub 与外链"]
            for i, item in enumerate(lk_all[:n_lk], 1):
                stars = f"（⭐{item['stars']}）" if item.get("stars") else ""
                lk_lines.append(f"{i}. [{_esc_md(_short(item['title'], 40))}]({item['url']}){stars}")
            blocks.append("\n".join(lk_lines))

        if n_vh and vh_all[:n_vh]:
            vh_lines = ["### 💎 链接金库精选亮点"]
            for i, item in enumerate(vh_all[:n_vh], 1):
                sum_t = f" — {_esc_md(_short(item['summary'], 40))}" if item.get("summary") else ""
                code_t = f" · 提取码 `{item['code']}`" if item.get("code") else ""
                if item.get("url"):
                    vh_lines.append(f"{i}. [{_esc_md(item['label'])}] [{_esc_md(_short(item['title'], 34))}]({item['url']}){code_t}{sum_t}")
                elif item.get("passphrase"):
                    vh_lines.append(f"{i}. [{_esc_md(item['label'])}] {_esc_md(_short(item['title'], 34))} 口令：`{item['passphrase']}`{sum_t}")
            if len(vh_lines) > 1:
                blocks.append("\n".join(vh_lines))

        if n_art and art_all[:n_art]:
            art_lines = ["### 📌 专题要点"] + [
                f"- **{a['seq']:02d}. {_esc_md(_short(a['title'], 32))}**：{_esc_md(_short(a['one_liner'], 60))}"
                for a in art_all[:n_art]
            ]
            blocks.append("\n".join(art_lines))

        blocks.append(footer_block)
        chunks = _pack_wecom_blocks(blocks, budget)
        best_chunks = chunks
        if len(chunks) <= 2:
            return chunks

    return best_chunks[:2] if len(best_chunks) > 2 else best_chunks


# ---------------------------------------------------------------- 4. 手机内联邮件 HTML

def render_email_mobile_html(
    report: Any,
    *,
    doc_url: str | None = None,
    remote_url: str | None = None,
    max_netdisk: int = 10,
    max_links: int = 8,
) -> str:
    """100% 内联 style 单列 max-width:640px 响应式手机邮件 HTML：零 :target、零 display:none、零相对路径图片。"""
    e = html.escape
    sec = build_mobile_sections(report, max_netdisk=max_netdisk, max_links=max_links)
    if sec["confidential"]:
        return (
            '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"></head>'
            '<body style="margin:0;padding:24px;background-color:#f4f6f9;font-family:-apple-system,Segoe UI,Microsoft YaHei,sans-serif;">'
            '<div style="max-width:640px;margin:0 auto;background-color:#ffffff;border:1px solid #e5e7eb;border-radius:10px;padding:20px;color:#111827;">'
            '<h1 style="margin:0 0 8px;font-size:18px;color:#b91c1c;">🔒 涉密签约群内参已隔离</h1>'
            '<p style="margin:0;font-size:14px;line-height:1.6;color:#374151;">涉密内参仅限本机工作台独立密钥授权查阅，严禁通过邮件或移动端外发。</p>'
            '</div></body></html>'
        )

    k = sec["kpis"]
    d_url, w_url, r_url = _resolve_cta_urls(sec, doc_url=doc_url, remote_url=remote_url)

    kpi_cells = [
        ("有效消息", f"{k['messages_clean']}/{k['messages_raw']}"),
        ("专题", str(k["articles"])),
        ("网盘", str(k["netdisk"])),
        ("精选外链", str(k["links"])),
    ]
    kpi_html = "".join(
        '<td style="width:25%;padding:8px 4px;text-align:center;background-color:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;">'
        f'<div style="font-size:11px;color:#475569;">{e(lbl)}</div>'
        f'<div style="font-size:16px;font-weight:700;color:#0f172a;margin-top:2px;">{e(val)}</div>'
        '</td>'
        for lbl, val in kpi_cells
    )

    sections_html: list[str] = []
    if sec["summary_line"]:
        sections_html.append(
            '<div style="margin:14px 0;padding:12px 14px;background-color:#eff6ff;border-left:4px solid #1d4ed8;border-radius:6px;'
            f'font-size:14px;line-height:1.65;color:#1e293b;"><strong>一句话总结：</strong>{e(sec["summary_line"])}</div>'
        )

    if sec["trends"]:
        t_items = "".join(f'<li style="margin:5px 0;color:#1e293b;">{e(t)}</li>' for t in sec["trends"])
        sections_html.append(
            '<h2 style="margin:18px 0 8px;font-size:16px;color:#0f172a;border-bottom:1px solid #e2e8f0;padding-bottom:6px;">今日风向</h2>'
            f'<ol style="margin:0;padding-left:20px;font-size:14px;line-height:1.65;">{t_items}</ol>'
        )
    elif sec.get("fallback_notes"):
        fb_ps = "".join(f'<p style="margin:8px 0;font-size:14px;line-height:1.65;color:#1e293b;">{e(p)}</p>' for p in sec["fallback_notes"])
        sections_html.append(f'<div style="margin:14px 0;">{fb_ps}</div>')

    if sec["netdisk"]:
        nd_cards: list[str] = []
        for idx, item in enumerate(sec["netdisk"], 1):
            meta_txt = " · ".join(x for x in (item.get("group_name"), item.get("shared_by")) if x)
            meta_html = f'<div style="font-size:12px;color:#475569;margin-top:2px;">来源：{e(meta_txt)}</div>' if meta_txt else ""
            code_badge = (
                f' <span style="display:inline-block;padding:2px 8px;background-color:#dbeafe;color:#1e40af;'
                f'border-radius:4px;font-family:Consolas,monospace;font-size:12px;font-weight:700;">提取码 {e(item["code"])}</span>'
                if item.get("code") else ""
            )
            nd_cards.append(
                '<div style="margin:10px 0;padding:12px;background-color:#f8fafc;border:1px solid #cbd5e1;border-radius:8px;">'
                f'<div style="font-size:14px;font-weight:700;color:#0f172a;">{idx}. [{e(item["provider"])}] {e(item["title"])}{code_badge}</div>'
                f'{meta_html}'
                '<pre style="margin:8px 0 0;padding:8px 10px;background-color:#ffffff;border:1px dashed #64748b;border-radius:6px;'
                'font-family:Consolas,Menlo,monospace;font-size:13px;line-height:1.5;white-space:pre-wrap;word-break:break-all;color:#0f172a;">'
                f'{e(item["copy_text"])}</pre></div>'
            )
        sections_html.append(
            '<h2 style="margin:18px 0 8px;font-size:16px;color:#0f172a;border-bottom:1px solid #e2e8f0;padding-bottom:6px;">'
            '热门网盘直存（长按复制整框内容）</h2>' + "".join(nd_cards)
        )

    if sec["links"]:
        lk_rows: list[str] = []
        for idx, item in enumerate(sec["links"], 1):
            badge = f'★ {item["stars"]}' if item.get("stars") else item["kind_label"]
            note_html = f'<div style="font-size:13px;color:#334155;margin-top:3px;">{e(_short(item["note"], 80))}</div>' if item.get("note") else ""
            lk_rows.append(
                '<div style="padding:10px 0;border-bottom:1px solid #f1f5f9;">'
                f'<div style="font-size:14px;line-height:1.5;">{idx}. '
                f'<a href="{e(item["url"])}" style="color:#1d4ed8;font-weight:600;text-decoration:none;word-break:break-all;">'
                f'{e(item["title"])}</a> '
                f'<span style="display:inline-block;padding:1px 7px;background-color:#ecfdf5;color:#047857;border:1px solid #a7f3d0;'
                f'border-radius:10px;font-size:11px;">{e(badge)}</span></div>'
                f'{note_html}</div>'
            )
        sections_html.append(
            '<h2 style="margin:18px 0 8px;font-size:16px;color:#0f172a;border-bottom:1px solid #e2e8f0;padding-bottom:6px;">'
            '精选 GitHub 与绿灯外链</h2>' + "".join(lk_rows)
        )

    if sec.get("vault_highlights"):
        vh_rows: list[str] = []
        for idx, item in enumerate(sec["vault_highlights"][:3], 1):
            code_badge = (
                f' <span style="display:inline-block;padding:1px 6px;background-color:#dbeafe;color:#1e40af;'
                f'border-radius:4px;font-family:Consolas,monospace;font-size:11px;">提取码 {e(item["code"])}</span>'
                if item.get("code") else ""
            )
            sum_html = f'<div style="font-size:13px;color:#334155;margin-top:3px;">{e(_short(item["summary"], 72))}</div>' if item.get("summary") else ""
            if item.get("url"):
                title_part = (
                    f'<a href="{e(item["url"])}" style="color:#1d4ed8;font-weight:600;text-decoration:none;word-break:break-all;">'
                    f'{e(item["title"])}</a>'
                )
            else:
                title_part = f'<strong>{e(item["title"])}</strong>'
            vh_rows.append(
                '<div style="padding:10px 0;border-bottom:1px solid #f1f5f9;">'
                f'<div style="font-size:14px;line-height:1.5;">{idx}. [{e(item["label"])}] {title_part}{code_badge}</div>'
                f'{sum_html}</div>'
            )
        sections_html.append(
            '<h2 style="margin:18px 0 8px;font-size:16px;color:#0f172a;border-bottom:1px solid #e2e8f0;padding-bottom:6px;">'
            '链接金库精选亮点</h2>' + "".join(vh_rows)
        )

    if sec["articles"]:
        art_cards: list[str] = []
        for a in sec["articles"]:
            src_txt = " · ".join(a["sources"][:2]) if a.get("sources") else ""
            src_html = f'<div style="font-size:12px;color:#475569;margin-top:4px;">{e(src_txt)}</div>' if src_txt else ""
            art_cards.append(
                '<div style="margin:10px 0;padding:12px;background-color:#ffffff;border:1px solid #e2e8f0;border-radius:8px;">'
                f'<div style="font-size:14px;font-weight:700;color:#0f172a;">{a["seq"]:02d}. {e(a["title"])}</div>'
                f'<div style="font-size:13px;color:#1e293b;margin-top:4px;line-height:1.6;">{e(a["one_liner"])}</div>'
                f'{src_html}</div>'
            )
        sections_html.append(
            '<h2 style="margin:18px 0 8px;font-size:16px;color:#0f172a;border-bottom:1px solid #e2e8f0;padding-bottom:6px;">'
            f'专题实操拆解（{len(sec["articles"])} 篇）</h2>' + "".join(art_cards)
        )

    cta_btns: list[str] = []
    if d_url:
        cta_btns.append(
            f'<a href="{e(d_url)}" style="display:inline-block;margin:4px 8px 4px 0;padding:10px 16px;background-color:#1d4ed8;'
            'color:#ffffff;text-decoration:none;border-radius:6px;font-size:14px;font-weight:600;">打开飞书云文档</a>'
        )
    if w_url and w_url != d_url:
        cta_btns.append(
            f'<a href="{e(w_url)}" style="display:inline-block;margin:4px 8px 4px 0;padding:10px 16px;background-color:#f8fafc;'
            'color:#0f172a;border:1px solid #cbd5e1;text-decoration:none;border-radius:6px;font-size:14px;font-weight:600;">打开知识库目录</a>'
        )
    if r_url:
        cta_btns.append(
            f'<a href="{e(r_url)}" style="display:inline-block;margin:4px 0;padding:10px 16px;background-color:#0f172a;'
            'color:#ffffff;text-decoration:none;border-radius:6px;font-size:14px;font-weight:600;">在工作台查看完整报告</a>'
        )
    footer_cta = (
        f'<div style="margin-top:20px;padding-top:14px;border-top:1px solid #e2e8f0;">{"".join(cta_btns)}</div>'
        if cta_btns
        else '<div style="margin-top:20px;padding-top:14px;border-top:1px solid #e2e8f0;font-size:13px;color:#475569;">完整归档已保存至本机工作台（如需手机离线检索完整正文，可打开附件 report-mobile.html）。</div>'
    )

    win_html = f' · {e(sec["window_label"])}' if sec["window_label"] else ""
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{e(sec["title"])}</title></head>'
        '<body style="margin:0;padding:14px 8px;background-color:#f4f6f9;color:#0f172a;'
        'font-family:-apple-system,BlinkMacSystemFont,PingFang SC,Microsoft YaHei UI,Segoe UI,sans-serif;line-height:1.65;">'
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="max-width:640px;margin:0 auto;'
        'background-color:#ffffff;border:1px solid #e2e8f0;border-radius:12px;">'
        '<tr><td style="padding:20px 18px;">'
        f'<h1 style="margin:0 0 6px;font-size:20px;line-height:1.4;color:#0f172a;">{e(sec["title"])}</h1>'
        f'<p style="margin:0 0 14px;font-size:13px;color:#475569;">{e(sec["date_label"])}{win_html}</p>'
        '<table role="presentation" cellpadding="0" cellspacing="6" border="0" width="100%" style="border-collapse:separate;border-spacing:6px 0;">'
        f'<tr>{kpi_html}</tr></table>'
        + "".join(sections_html)
        + footer_cta
        + '<p style="margin:14px 0 0;font-size:12px;color:#64748b;">由「情报局工作台」自动排版生成 · 零外链死链手机直读版</p>'
        '</td></tr></table></body></html>'
    )


__all__ = [
    "build_mobile_sections",
    "render_feishu_card",
    "render_wechat_rich",
    "render_wecom_chunks",
    "render_email_mobile_html",
]
