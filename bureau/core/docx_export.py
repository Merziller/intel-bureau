"""公开群 FTS5 检索与知识库一键导出 .docx（硬锁 WHERE confidential = 0）。

严格遵循锁死契约：
- GET /api/v2/export-docx?confidential=0&q=<keyword>：强制 WHERE confidential = 0，RFC5987 UTF-8 Content-Disposition，返回合法 .docx 二进制流；
- POST /api/v2/export-docx?confidential=0：兼容总控台 T05 传入 { confidential: 0, topic, item_ids }。
"""

from __future__ import annotations

import hashlib
import io
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from docx import Document

from bureau.core.textutil import desensitize

_PII_KINDS = ["phone", "email", "idcard", "bankcard", "wechat_id"]
_SAFE_NAME_RE = re.compile(r"[^\w\u4e00-\u9fff\-]+")


def rfc5987_content_disposition(utf8_filename: str, *, fallback_ascii: str = "intel-public-export.docx") -> str:
    """构造标准 RFC5987 UTF-8 Content-Disposition 头，同时提供纯 ASCII fallback。"""
    encoded = quote(utf8_filename, safe="")
    return f"attachment; filename=\"{fallback_ascii}\"; filename*=UTF-8''{encoded}"


def build_export_filename(keyword: str, now_dt: datetime) -> str:
    stamp = now_dt.strftime("%Y%m%d-%H%M%S")
    clean = _SAFE_NAME_RE.sub("_", (keyword or "").strip()).strip("_")[:24]
    base = f"禾杨情报公开干货_{clean}_{stamp}" if clean else f"禾杨情报公开干货_{stamp}"
    return f"{base}.docx"


def collect_public_export_records(
    app: Any,
    *,
    q: str = "",
    item_ids: list[str] | None = None,
    limit: int = 50,
    scope: str = "live",
) -> dict[str, Any]:
    """仅从 confidential = 0 且与目标 scope 一致（默认生产 live，严禁混入 demo）的公开知识库、公开情报与公开群 FTS5 收集待导出内容。"""
    kw = (q or "").strip()[:100]
    lim = max(1, min(int(limit or 50), 200))
    ids = [str(x).strip() for x in (item_ids or []) if str(x).strip()]
    sc = "demo" if str(scope or "live").strip().lower() == "demo" else "live"
    demo_flag = 1 if sc == "demo" else 0

    # 1. 公开知识库条目（kb_articles + kb_fts，硬锁当前 scope 且 confidential = 0，绝不跨 live/demo 混合）
    kb_rows: list[dict[str, Any]] = []
    seen_kb: set[str] = set()
    rows, _ = app.store.kb_list(sc, q=kw or None, limit=lim, offset=0, confidential=0)
    for r in rows:
        if r["id"] in seen_kb:
            continue
        full = app.store.kb_get(r["id"])
        if full is None or int(full.get("confidential") or 0) != 0 or full.get("scope") != sc:
            continue
        seen_kb.add(r["id"])
        kb_rows.append(full)
        if len(kb_rows) >= lim:
            break

    # 2. 按 item_ids 显式指定的公开情报条目或知识库条目（硬锁 confidential = 0 且与当前 scope 一致）
    selected_items: list[dict[str, Any]] = []
    if ids:
        for item_id in ids[:lim]:
            it = app.store.get_item(item_id, confidential=0)
            if it is not None and int(it.get("confidential") or 0) == 0:
                rid = str(it.get("report_id") or "")
                rep = app.store.get_report(rid) if rid else None
                if rep is None or bool(rep.get("is_demo")) != bool(demo_flag):
                    continue
                selected_items.append(it)
                continue
            kb = app.store.kb_get(item_id)
            if (kb is not None and int(kb.get("confidential") or 0) == 0
                    and kb.get("scope") == sc and kb["id"] not in seen_kb):
                seen_kb.add(kb["id"])
                kb_rows.append(kb)

    # 3. 公开群 FTS5 原始消息摘录（硬锁 m.confidential = 0 AND g.confidential = 0 AND g.is_demo = demo_flag AND g.whitelisted = 1）
    if kw:
        msg_rows = app.store.search_messages(kw, limit=lim, confidential=0, is_demo=demo_flag, whitelisted_only=True)
    else:
        msg_rows = app.db.query(
            "SELECT m.id, m.group_key, COALESCE(NULLIF(g.alias, ''), g.name) AS group_name, "
            "m.platform, m.sender_name, m.sent_at, m.text, m.confidential "
            "FROM messages m JOIN groups g ON g.key=m.group_key "
            "WHERE m.confidential=0 AND g.confidential=0 AND g.is_demo=? AND g.whitelisted=1 "
            "ORDER BY m.ts DESC, m.id DESC LIMIT ?",
            (demo_flag, min(lim, 30)),
        )
    # 二次兜底校验：绝不放行任何 confidential != 0 记录
    msg_rows = [m for m in msg_rows if int(m.get("confidential") or 0) == 0]
    kb_rows = [k for k in kb_rows if int(k.get("confidential") or 0) == 0 and k.get("scope") == sc]
    selected_items = [i for i in selected_items if int(i.get("confidential") or 0) == 0]

    return {
        "keyword": kw,
        "kb_articles": kb_rows,
        "items": selected_items,
        "messages": msg_rows,
        "matched_count": len(kb_rows) + len(selected_items) + len(msg_rows),
    }


def render_public_docx_bytes(app: Any, *, q: str = "", item_ids: list[str] | None = None,
                             limit: int = 50) -> tuple[bytes, dict[str, Any]]:
    """生成合法 .docx 二进制流与统计元数据（仅包含 confidential = 0 公开数据）。"""
    bundle = collect_public_export_records(app, q=q, item_ids=item_ids, limit=limit)
    doc = Document()
    title = f"禾杨情报局 · 公开干货汇编（{bundle['keyword']}）" if bundle["keyword"] else "禾杨情报局 · 公开干货汇编"
    doc.add_heading(title, level=0)
    doc.add_paragraph(
        f"导出时间：{app.now().isoformat(timespec='seconds')} | 密级边界：公开群（confidential=0） | "
        f"命中总数：{bundle['matched_count']} 条"
    )
    doc.add_paragraph(
        "安全声明：本资料由禾杨情报局公开 FTS5 检索自动汇编，严格过滤涉密签约群（confidential=1），并对个人隐私字段执行脱敏。"
    )

    if bundle["items"]:
        doc.add_heading(f"一、精选公开情报条目（{len(bundle['items'])}）", level=1)
        for idx, it in enumerate(bundle["items"], start=1):
            doc.add_heading(f"{idx}. {it.get('title') or '未命名情报'}", level=2)
            meta = (
                f"分类：{it.get('category') or '未分类'} | 综合分：{it.get('score', 0)} | "
                f"商业热度：{it.get('arbitrage_score', 0)} | 合规风险：{it.get('compliance_risk_score', 0)}"
            )
            doc.add_paragraph(meta)
            for field_name in ("hook", "summary"):
                val = str(it.get(field_name) or "").strip()
                if val:
                    clean_val, _ = desensitize(val, _PII_KINDS)
                    doc.add_paragraph(clean_val)
            for step in it.get("steps") or []:
                clean_s, _ = desensitize(str(step), _PII_KINDS)
                doc.add_paragraph(f"- {clean_s}")

    if bundle["kb_articles"]:
        doc.add_heading(f"二、公开知识库专题（{len(bundle['kb_articles'])}）", level=1)
        for idx, art in enumerate(bundle["kb_articles"], start=1):
            doc.add_heading(f"{idx}. {art.get('title') or '未命名专题'}", level=2)
            doc.add_paragraph(
                f"分类：{art.get('category') or '未分类'} | 更新时间：{art.get('updated_at') or ''}"
            )
            body, _ = desensitize(str(art.get("body_md") or art.get("hook") or ""), _PII_KINDS)
            for line in body.splitlines():
                s = line.strip()
                if s:
                    doc.add_paragraph(s)

    if bundle["messages"]:
        doc.add_heading(f"三、公开群 FTS5 原文干货摘录（{len(bundle['messages'])}）", level=1)
        for idx, m in enumerate(bundle["messages"], start=1):
            clean_txt, _ = desensitize(str(m.get("text") or ""), _PII_KINDS)
            gname = str(m.get("group_name") or m.get("group_key") or "公开群")
            sender, _ = desensitize(str(m.get("sender_name") or "群友"), _PII_KINDS)
            sent_at = str(m.get("sent_at") or "")
            doc.add_paragraph(f"{idx}. [{gname}] {sender} ({sent_at})：{clean_txt}")

    if bundle["matched_count"] == 0:
        doc.add_heading("检索结果为空", level=1)
        doc.add_paragraph("当前公开群（confidential=0）范围内未检索到与关键词匹配的公开内容。")

    buf = io.BytesIO()
    doc.save(buf)
    raw = buf.getvalue()
    filename = build_export_filename(bundle["keyword"], app.now())
    meta = {
        "keyword": bundle["keyword"],
        "matched_count": bundle["matched_count"],
        "kb_count": len(bundle["kb_articles"]),
        "item_count": len(bundle["items"]),
        "message_count": len(bundle["messages"]),
        "filename": filename,
        "size_bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    return raw, meta


def save_public_docx_artifact(app: Any, raw: bytes, filename: str) -> Path:
    """将导出的公开 .docx 写入 data/exports/ 供总控台 T05 读取。"""
    export_dir = Path(app.paths.data) / "exports"
    export_dir.mkdir(parents=True, exist_ok=True)
    target = export_dir / filename
    target.write_bytes(raw)
    return target
