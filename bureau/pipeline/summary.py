"""推送版（docs/V2_KNOWLEDGE.md §3.5）：summary_md ≤ 1800 字，summary_text 为纯文本。
投递时先投文档类通道拿到链接，再用 doc_links 重新生成一次（deliver 阶段和重新投递接口共用）。
严禁输出任何回环地址（127.0.0.1 / localhost / ::1 / 0.0.0.0）死链，并强过滤涉密条目。"""

from __future__ import annotations

import ipaddress
import re
from typing import Any
from urllib.parse import urlsplit

from bureau.pipeline.mdblocks import md_inline

SUMMARY_LIMIT = 1800
RES_KEYS = (("github", "🐙 GitHub", "项"), ("x", "🐦 X", "条"), ("wechat_article", "📑 公众号", "篇"), ("netdisk", "💾 网盘", "套"))
_HIGH_RISK_FLAGS = frozenset({"违法高危", "合规风险", "账号风险", "金钱风险", "广告引流", "版权风险"})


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


def _field(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _is_confidential(obj: Any) -> bool:
    val = _field(obj, "confidential", False)
    if isinstance(val, str):
        if val.strip().lower() in ("1", "true", "yes"):
            return True
        if val.strip().lower() in ("", "0", "false", "no"):
            val = False
    if bool(val):
        return True
    meta = _field(obj, "meta", None)
    if isinstance(meta, dict) and bool(meta.get("confidential")):
        return True
    return False


def _is_high_risk(res: Any) -> bool:
    flags = set(_field(res, "risk_flags", None) or ())
    if flags & _HIGH_RISK_FLAGS:
        return True
    if str(_field(res, "risk_flag", "") or "").strip().lower() == "blocked":
        return True
    if str(_field(res, "license_grade", "") or "").strip().lower() == "red":
        return True
    meta = _field(res, "meta", None)
    if isinstance(meta, dict):
        if str(meta.get("license_grade") or "").lower() == "red":
            return True
        if str(meta.get("risk_level") or "").lower() == "high":
            return True
    return False


_VAULT_KIND_LABELS: dict[str, str] = {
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


def format_vault_highlights(links: list[Any] | None, *, max_items: int = 3) -> list[dict[str, Any]]:
    """从非涉密链接金库条目中精炼至多 max_items（默认 3）条高价值资源亮点，强滤涉密/高危/回环死链。"""
    lim = max(0, int(max_items))
    if not links or lim == 0:
        return []
    ranked: list[tuple[int, int, int, int, dict[str, Any]]] = []
    seen: set[str] = set()
    for idx, item in enumerate(links):
        if _is_confidential(item) or _is_high_risk(item):
            continue
        kind = str(_field(item, "kind", "web") or "web").strip().lower()
        if kind in ("noise", "manual_lead"):
            continue
        raw_url = _field(item, "final_url") or _field(item, "norm_url") or _field(item, "url") or ""
        url = _public_http_url(raw_url)
        meta = _field(item, "meta", None)
        meta = meta if isinstance(meta, dict) else {}
        code = str(_field(item, "passcode", "") or _field(item, "code", "") or meta.get("code") or "").strip()
        passphrase = str(_field(item, "share_token", "") or _field(item, "passphrase", "") or meta.get("passphrase") or "").strip()
        if not url and not (kind == "netdisk" and passphrase):
            continue
        dedupe_key = (url or passphrase).strip()
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        lgrade = str(_field(item, "license_grade", "") or meta.get("license_grade") or "").strip().lower()
        raw_stars = _field(item, "stars", None)
        if raw_stars is None:
            raw_stars = meta.get("stars")
        try:
            stars = int(raw_stars or 0)
        except (TypeError, ValueError):
            stars = 0
        try:
            mentions = int(_field(item, "mention_count", 0) or 0)
        except (TypeError, ValueError):
            mentions = 0
        provider = str(_field(item, "provider", "") or meta.get("provider") or "").strip()
        label = provider if (kind == "netdisk" and provider) else _VAULT_KIND_LABELS.get(kind, "精选")
        title = _short(str(_field(item, "title", "") or url or label), 34)
        summary_cn = _short(str(_field(item, "summary_cn", "") or _field(item, "summary", "") or _field(item, "note", "") or ""), 44)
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
            "url": url or "",
            "summary": summary_cn,
            "code": code,
            "passphrase": passphrase,
            "stars": stars,
            "license_grade": lgrade,
        }))
    ranked.sort(key=lambda t: (-t[0], -t[1], -t[2], -t[3]))
    return [t[4] for t in ranked[:lim]]


def _short(text: str, limit: int) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(s) <= limit:
        return s
    return s[: max(1, limit - 1)] + "…"


def _extract_highlights(resources: list[Any], *, max_netdisk: int = 5, max_links: int = 5) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    pub = [r for r in (resources or []) if not _is_confidential(r)]
    nd_out: list[dict[str, Any]] = []
    cand_links: list[tuple[int, int, dict[str, Any]]] = []
    seen_nd: set[str] = set()
    seen_lk: set[str] = set()

    for idx, r in enumerate(pub):
        kind = str(_field(r, "kind", "other") or "other")
        url = _public_http_url(_field(r, "url", ""))
        meta = _field(r, "meta", None)
        meta = meta if isinstance(meta, dict) else {}
        title = _short(str(_field(r, "title", "") or url or "未命名资源"), 36)
        if kind == "netdisk":
            if _is_high_risk(r):
                continue
            code = str(_field(r, "code", "") or meta.get("code") or "").strip()
            passphrase = str(meta.get("passphrase") or meta.get("command") or "").strip()
            if not url and not passphrase:
                continue
            dedupe_key = (url or passphrase).strip()
            if dedupe_key in seen_nd:
                continue
            seen_nd.add(dedupe_key)
            provider = str(meta.get("provider") or "网盘").strip()
            nd_out.append({
                "title": title,
                "provider": provider,
                "url": url or "",
                "code": code,
                "passphrase": passphrase,
            })
        elif kind in ("github", "wechat_article", "x", "doc", "web"):
            if not url or _is_high_risk(r):
                continue
            if url in seen_lk:
                continue
            seen_lk.add(url)
            stars = int(meta.get("stars") or 0) if str(meta.get("stars") or "").isdigit() else 0
            pri = 2 if kind == "github" else (1 if kind == "wechat_article" else 0)
            cand_links.append((pri, stars, {
                "kind": kind,
                "title": title,
                "url": url,
                "stars": stars,
                "idx": idx,
            }))

    cand_links.sort(key=lambda t: (-t[0], -t[1], t[2]["idx"]))
    lk_out = [{k: v for k, v in item.items() if k != "idx"} for _, _, item in cand_links[:max_links]]
    return nd_out[:max_netdisk], lk_out


def summary_meta(*, groups: list[str], date_label: str, titles: list[str], resources: list[dict[str, Any]],
                 risky: int, dashboard_url: str, dashboard_base: str, demo: bool,
                 warnings: list[str] | None = None, confidential: bool | int = 0,
                 vault_highlights: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    if confidential:
        return {
            "groups": [],
            "date_label": date_label,
            "titles": [],
            "res_counts": {k: 0 for k, _, _ in RES_KEYS},
            "risky": 0,
            "dashboard_url": "",
            "kb_url": "",
            "demo": demo,
            "confidential": True,
            "netdisk_highlights": [],
            "link_highlights": [],
        }

    pub_resources = [r for r in (resources or []) if not _is_confidential(r)]
    counts = {k: sum(1 for r in pub_resources if _field(r, "kind") == k) for k, _, _ in RES_KEYS}
    clean_base = str(dashboard_base or "").strip().rstrip("/")
    kb_url = f"{clean_base}/kb" if clean_base and not _is_loopback_url(clean_base) else ""
    clean_dash = _public_http_url(dashboard_url) or ""
    nd_hi, lk_hi = _extract_highlights(pub_resources)
    out: dict[str, Any] = {
        "groups": groups,
        "date_label": date_label,
        "titles": titles,
        "res_counts": counts,
        "risky": risky,
        "dashboard_url": clean_dash,
        "kb_url": kb_url,
        "demo": demo,
        "netdisk_highlights": nd_hi,
        "link_highlights": lk_hi,
    }
    if vault_highlights:
        vh = format_vault_highlights(vault_highlights, max_items=3)
        if vh:
            out["vault_highlights"] = vh
    clean_warnings = [str(w).strip() for w in (warnings or []) if str(w).strip()]
    if clean_warnings:
        out["warnings"] = clean_warnings
    return out


def _scope(groups: list[str]) -> str:
    """§3.5 的「{群范围}」：一个群写群名，多个群写「N 群」。"""
    if len(groups) == 1:
        return f"「{groups[0]}」"
    return f" {len(groups)} 群" if groups else ""


def render_summary(meta: dict[str, Any], doc_links: dict[str, str] | None = None, *, title_len: int = 40,
                   max_titles: int | None = None, max_netdisk: int = 3, max_links: int = 3,
                   max_vault_highlights: int = 3) -> str:
    if _is_confidential(meta):
        return "🔒 涉密签约群内参已保存至本机工作台（严禁外传）。"
    links = doc_links or {}
    titles = meta.get("titles") or []
    shown = titles if max_titles is None else titles[:max_titles]
    day = str(meta.get("date_label") or "").split("（", 1)[0]      # date_label 带星期，如「2026-10-30（周五）」
    L = [f"今日{_scope(meta.get('groups') or [])}风向标（{day}）已更新！"
         + ("（演示数据）" if meta.get("demo") else ""), ""]
    if titles:
        L.append(f"📌 今日 {len(titles)} 篇深度实操拆解：")
        L += [f"{i}. {md_inline(_short(t, title_len))}" for i, t in enumerate(shown, 1)]
        if len(shown) < len(titles):
            L.append(f"…… 等共 {len(titles)} 篇")
    else:
        L.append("📌 今日没有专题文章。")
    c = meta.get("res_counts") or {}
    L += ["", "🔥 外部精选资源：" + " · ".join(f"{label} {c.get(k, 0)} {unit}" for k, label, unit in RES_KEYS)]

    # 手机可读精华：Top 网盘 & Top 绿灯链接（强滤涉密与回环死链）
    nd_raw = meta.get("netdisk_highlights")
    lk_raw = meta.get("link_highlights")
    if nd_raw is None or lk_raw is None:
        fb_nd, fb_lk = _extract_highlights(meta.get("resources") or [])
        if nd_raw is None:
            nd_raw = fb_nd
        if lk_raw is None:
            lk_raw = fb_lk

    nd_list = [x for x in (nd_raw or []) if not _is_confidential(x) and not _is_high_risk(x)][:max(0, max_netdisk)]
    if nd_list:
        L += ["", "💾 热门网盘直存："]
        for item in nd_list:
            u = _public_http_url(_field(item, "url", ""))
            code = str(_field(item, "code", "") or "").strip()
            passphrase = str(_field(item, "passphrase", "") or "").strip()
            provider = str(_field(item, "provider", "") or "网盘").strip()
            title = md_inline(_short(str(_field(item, "title", "") or provider), 28))
            target = u or passphrase
            if not target:
                continue
            code_part = f" · 提取码 `{code}`" if code else ""
            L.append(f"- [{provider}] {title}：{target}{code_part}")

    lk_list = [x for x in (lk_raw or []) if not _is_confidential(x) and not _is_high_risk(x)][:max(0, max_links)]
    valid_lk = []
    for item in lk_list:
        u = _public_http_url(_field(item, "url", ""))
        if not u:
            continue
        stars = _field(item, "stars", 0) or 0
        title = md_inline(_short(str(_field(item, "title", "") or u), 32))
        star_txt = f"（⭐{stars}）" if stars else ""
        valid_lk.append(f"- [{title}]({u}){star_txt}")
    if valid_lk:
        L += ["", "🔗 精选绿灯外链：", *valid_lk]

    raw_vh = meta.get("vault_highlights")
    if raw_vh and max_vault_highlights > 0:
        vh_items = format_vault_highlights(list(raw_vh), max_items=max_vault_highlights)
        vh_lines: list[str] = []
        for item in vh_items:
            target = item["url"] or item["passphrase"]
            if not target:
                continue
            label = md_inline(item["label"])
            title_t = md_inline(_short(item["title"], 28))
            star_t = f"（⭐{item['stars']}）" if item.get("stars") else ""
            sum_t = f" — {md_inline(_short(item['summary'], 36))}" if item.get("summary") else ""
            code_t = f" · 提取码 `{item['code']}`" if item.get("code") else ""
            vh_lines.append(f"- [{label}] {title_t}{star_t}{sum_t}：{target}{code_t}")
        if vh_lines:
            L += ["", "💎 链接金库精选亮点：", *vh_lines]

    if meta.get("risky"):
        L += ["", f"⚠️ {meta['risky']} 条带风险提示（详见风险板块）"]
    for warn in (meta.get("warnings") or [])[:3]:
        L += ["", f"🚨 采集异常：{md_inline(str(warn)[:120])}"]

    doc = (
        _public_http_url(links.get("feishu_doc"))
        or next((_public_http_url(v) for k, v in links.items() if k != "feishu_wiki" and _public_http_url(v)), None)
        or _public_http_url(links.get("feishu_wiki"))
        or _public_http_url(meta.get("remote_url"))
        or _public_http_url(meta.get("dashboard_url"))
    )
    if doc:
        L += ["", f"👉 今日风向标直达：{doc}"]
    else:
        L += ["", "📄 完整归档已保存至本机工作台"]

    kb = (
        _public_http_url(links.get("feishu_wiki"))
        or _public_http_url(links.get("feishu_doc"))
        or _public_http_url(meta.get("kb_url"))
    )
    if kb:
        L += ["", f"👉 知识库目录：{kb}"]
    return "\n".join(L)


def build_summary(meta: dict[str, Any], doc_links: dict[str, str] | None = None) -> tuple[str, str]:
    md = render_summary(meta, doc_links)
    for kw in (
        {"title_len": 28, "max_netdisk": 3, "max_links": 2, "max_vault_highlights": 2},
        {"title_len": 20, "max_titles": 10, "max_netdisk": 2, "max_links": 2, "max_vault_highlights": 1},
        {"title_len": 16, "max_titles": 6, "max_netdisk": 2, "max_links": 1, "max_vault_highlights": 0},
        {"title_len": 14, "max_titles": 5, "max_netdisk": 0, "max_links": 0, "max_vault_highlights": 0},
    ):
        if len(md) <= SUMMARY_LIMIT:
            break
        md = render_summary(meta, doc_links, **kw)
    if len(md) > SUMMARY_LIMIT:
        # 优先按换行边界裁剪，避免截断 URL
        cut = md.rfind("\n", 0, SUMMARY_LIMIT)
        md = md[: cut if cut >= SUMMARY_LIMIT // 2 else SUMMARY_LIMIT].rstrip()
    return md, to_plain(md)


def to_plain(md: str) -> str:
    t = re.sub(r"\*\*(.+?)\*\*", r"\1", md)
    t = re.sub(r"`([^`\n]+)`", r"\1", t)
    t = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1 \2", t)
    t = re.sub(r"\\([\\`*_\[\]|<>])", r"\1", t)
    return re.sub(r"^#+\s*", "", t, flags=re.M)
