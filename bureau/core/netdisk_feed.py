"""公开群网盘进货流提取器（硬锁 WHERE confidential = 0，服务于 GET /api/v2/netdisk-feed）。

锁死契约字段（对照 opc-commander/shared/contracts.mjs 与派工书第二节）：
- source_disk: "baidu" | "quark" | "xunlei"
- 返回每条包含：{ id, source_disk, url, extract_code, group_name, sender, context_before_after, detected_at }
- 自动正则提取百度/夸克/迅雷链接，匹配提取码（本消息 + 同群公开前后 3 条上下文），并对发送者与上下文做 PII 脱敏。
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlsplit

from bureau.core.textutil import desensitize, norm_url
from bureau.research.links import extract_code as extract_netdisk_code

_TRAIL = "，。；;、）)】]》>\"'”’！!？?…,."

_DISK_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("baidu", re.compile(r"https?://(?:pan|yun)\.baidu\.com/(?:s|share)/[^\s<>\"'，。；、）)】\]]+", re.I)),
    ("quark", re.compile(r"https?://pan\.quark\.cn/s/[^\s<>\"'，。；、）)】\]]+", re.I)),
    ("xunlei", re.compile(r"https?://pan\.xunlei\.com/s/[^\s<>\"'，。；、）)】\]]+", re.I)),
]

_PII_KINDS = ["phone", "email", "idcard", "bankcard", "wechat_id"]
_CONTEXT_COUNT = 3


def detect_source_disk(url: str) -> str | None:
    """只识别三大公开进货网盘：baidu / quark / xunlei。"""
    try:
        parts = urlsplit((url or "").strip())
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https"):
        return None
    host = (parts.hostname or "").lower().rstrip(".")
    path = parts.path or ""
    if host in ("pan.baidu.com", "yun.baidu.com") and path.startswith(("/s/", "/share/")):
        return "baidu"
    if host == "pan.quark.cn" and path.startswith("/s/"):
        return "quark"
    if host == "pan.xunlei.com" and path.startswith("/s/"):
        return "xunlei"
    return None


def extract_disk_links(text: str, attachments: list[dict[str, Any]] | None = None) -> list[tuple[str, str]]:
    """从消息正文和附件中提取 [(source_disk, url)]（去重保序）。"""
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    body = str(text or "")
    for disk, pat in _DISK_PATTERNS:
        for m in pat.finditer(body):
            u = m.group(0).rstrip(_TRAIL)
            key = norm_url(u)
            if u and key not in seen:
                seen.add(key)
                found.append((disk, u))
    for att in attachments or []:
        if not isinstance(att, dict):
            continue
        raw_u = str(att.get("url") or "").strip().rstrip(_TRAIL)
        disk = detect_source_disk(raw_u)
        if disk:
            key = norm_url(raw_u)
            if key not in seen:
                seen.add(key)
                found.append((disk, raw_u))
    return found


def mask_sender(name: str) -> str:
    """发送者脱敏：清除手机号/微信号/邮箱等 PII，并对普通昵称保留辨识度同时避免暴露真实全名。"""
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


def _format_context(before: list[dict[str, Any]], focus: dict[str, Any], after: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for tag, rows in (("前", before[-_CONTEXT_COUNT:]), ("本条", [focus]), ("后", after[:_CONTEXT_COUNT])):
        for r in rows:
            txt, _ = desensitize(str(r.get("text") or "").replace("\n", " ").strip(), _PII_KINDS)
            if len(txt) > 120:
                txt = txt[:120] + "…"
            who = mask_sender(str(r.get("sender_name") or ""))
            lines.append(f"[{tag}] {who}: {txt}")
    return "\n".join(lines)


def query_public_netdisk_feed(app: Any, *, limit: int = 50, q: str | None = None) -> list[dict[str, Any]]:
    """查询公开群网盘进货流。硬锁 WHERE m.confidential = 0 AND g.confidential = 0 AND g.is_demo = 0 AND g.whitelisted = 1！"""
    lim = max(1, min(int(limit or 50), 200))
    scan_limit = max(lim * 12, 300)
    where = [
        "m.confidential = 0",
        "g.confidential = 0",
        "g.is_demo = 0",
        "g.whitelisted = 1",
        "(m.text LIKE '%pan.baidu.com%' OR m.text LIKE '%yun.baidu.com%' "
        "OR m.text LIKE '%pan.quark.cn%' OR m.text LIKE '%pan.xunlei.com%' "
        "OR m.attachments LIKE '%pan.baidu.com%' OR m.attachments LIKE '%yun.baidu.com%' "
        "OR m.attachments LIKE '%pan.quark.cn%' OR m.attachments LIKE '%pan.xunlei.com%')",
    ]
    params: list[Any] = []
    kw = (q or "").strip()
    if kw:
        where.append("(m.text LIKE ? OR g.name LIKE ? OR g.alias LIKE ?)")
        like = f"%{kw}%"
        params.extend([like, like, like])
    rows = app.db.query(
        "SELECT m.id, m.group_key, COALESCE(NULLIF(g.alias, ''), g.name) AS group_name, "
        "m.sender_name, m.sent_at, m.text, m.attachments "
        "FROM messages m JOIN groups g ON g.key = m.group_key "
        f"WHERE {' AND '.join(where)} ORDER BY m.ts DESC, m.id DESC LIMIT ?",
        [*params, scan_limit],
    )
    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for row in rows:
        raw_atts = row.get("attachments")
        if isinstance(raw_atts, str):
            try:
                atts = json.loads(raw_atts) or []
            except ValueError:
                atts = []
        else:
            atts = raw_atts if isinstance(raw_atts, list) else []
        links = extract_disk_links(row.get("text") or "", atts)
        if not links:
            continue
        # 严格只取同群 confidential = 0 的前后 3 条上下文
        ctx = app.store.message_context(int(row["id"]), _CONTEXT_COUNT, confidential=0)
        before = ctx.get("before") or []
        after = ctx.get("after") or []
        ctx_text_for_code = "\n".join(
            [str(row.get("text") or "")]
            + [str(m.get("text") or "") for m in after[:_CONTEXT_COUNT]]
            + [str(m.get("text") or "") for m in reversed(before[-_CONTEXT_COUNT:])]
        )
        summary = _format_context(before, row, after)
        for idx, (disk, url) in enumerate(links):
            ukey = f"{disk}|{norm_url(url)}"
            if ukey in seen_urls:
                continue
            seen_urls.add(ukey)
            code = extract_netdisk_code(url, row.get("text") or "") or extract_netdisk_code(url, ctx_text_for_code) or ""
            items.append({
                "id": f"nd-{row['id']}-{idx}",
                "source_disk": disk,
                "url": url,
                "extract_code": code,
                "group_name": str(row.get("group_name") or row["group_key"]),
                "sender": mask_sender(str(row.get("sender_name") or "")),
                "context_before_after": summary,
                "detected_at": str(row.get("sent_at") or ""),
            })
            if len(items) >= lim:
                return items
    return items
