"""存量脏库安全清洗工具（bureau/core/store/kb_sanitize.py）。

职责：
1. `--dry-run`（默认）使用 SQLite 物理只读 URI（`?mode=ro`）打开，仅只读审计并输出结构化清理计划，绝对 0 改库；
2. `--apply` 先用 SQLite 在线一致性冷备 API 备份数据库并校验大小 >0，再在单事务中执行：
   - 清理存量离线降级垃圾稿（含其 kb_versions）及关联的无主低质 topic_memory，并同步置空 `reports.v2_data.articles[].kb_id` 防止前端 404；
   - 将超长黑洞条目（默认 >15,000 字或 >5 次跨日更新）完整封卷快照写入 kb_versions，
     并按时间顺序每满 <=max_chars 或 <=max_updates 无损拆分为多卷（Vol.1..Vol.N-1 保留在 kb_articles 置首打「已封卷」+`#sealed`，Vol.N 为活跃续卷），主表与 FTS5 100% 零丢字；
   - 将膨胀的 keywords（>20 词）瘦身冻结至前 20 核心词；
   - 若存在 kb_fts 全文索引表，自动 rebuild 保持一致。

用法：
  python -m bureau.core.store.kb_sanitize --db <path/to/bureau.db> --dry-run
  python -m bureau.core.store.kb_sanitize --db <path/to/bureau.db> --apply [--backup-dir <dir>] [--json]
"""

from __future__ import annotations

import argparse
import json
import re
import secrets
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from bureau.core.store.base import jdump, jload
from bureau.core.store.kb import (
    KB_MAX_BODY_CHARS,
    KB_MAX_KEYWORDS,
    KB_MAX_UPDATES,
    KB_SEALED_FP_SUFFIX,
    KB_SEALED_TAG,
    freeze_keywords,
    is_sealed_kb,
    split_updates,
)

# 离线空壳稿典型固定模板话术（命中 >=2 条，或关联报告记录 provider='offline' 且无高质量更新即判定为离线垃圾稿）
_OFFLINE_MARKERS: tuple[str, ...] = (
    "原文没有给出成本或收益数字",
    "本话题没有提示词或参数原文",
    "本次未做联网扩展",
    "没有可用的大模型，本篇只保留群里原有的要点",
    "以下直接列出群里收集到的要点",
    "未调用大模型改写",
)
_OFFLINE_UNVERIFIED_RE = re.compile(r"整理自\s*\d+\s*位群友.*?未经独立验证")


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone()
    return row is not None


def _table_has_column(conn: sqlite3.Connection, table: str, col: str) -> bool:
    if not _table_exists(conn, table):
        return False
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(str(r[1]) == col for r in rows)


def _collect_offline_kb_ids_from_reports(conn: sqlite3.Connection, scope: str) -> tuple[set[str], set[str]]:
    """从 reports.v2_data 反查 (纯离线/备忘录关联的 kb_id, 曾有高质量在线 LLM 产出的 kb_id)。"""
    offline_ids: set[str] = set()
    online_ids: set[str] = set()
    if not _table_exists(conn, "reports"):
        return offline_ids, online_ids
    for (raw_v2,) in conn.execute("SELECT v2_data FROM reports WHERE v2_data IS NOT NULL"):
        v2 = jload(raw_v2, {})
        if not isinstance(v2, dict):
            continue
        for a in v2.get("articles") or []:
            if not isinstance(a, dict):
                continue
            kb_id = str(a.get("kb_id") or "").strip()
            if not kb_id:
                continue
            prov = str(a.get("provider") or "").strip().lower()
            is_off = prov in ("offline", "memo") or bool(a.get("degraded_offline")) or bool(a.get("is_memo"))
            if is_off:
                offline_ids.add(kb_id)
            elif prov:
                online_ids.add(kb_id)
    return offline_ids - online_ids, online_ids


def detect_offline_garbage(
    row: dict[str, Any],
    *,
    report_offline_ids: set[str],
    report_online_ids: set[str],
) -> str | None:
    """判断一条 kb_articles 记录是否为存量离线垃圾稿；命中返回中文原因，否则返回 None。"""
    kb_id = str(row.get("id") or "")
    body = str(row.get("body_md") or "")
    if kb_id in report_offline_ids:
        return "关联报告明确标注为 offline 降级或 memo 备忘录"
    if kb_id in report_online_ids:
        return None
    hits = [m for m in _OFFLINE_MARKERS if m in body]
    if _OFFLINE_UNVERIFIED_RE.search(body):
        hits.append("离线空壳免责模板")
    if len(hits) >= 2:
        return f"命中 {len(hits)} 项离线空壳模板特征（{' / '.join(hits[:3])}）"
    if len(hits) == 1 and len(body.strip()) < 480:
        return f"极短空壳离线稿（{len(body.strip())} 字，含「{hits[0]}」）"
    return None


def _backup_sqlite_db(db_path: Path, backup_dir: Path | None = None) -> Path:
    """使用 SQLite 官方 backup API 做一致性冷备并校验文件大小 >0。"""
    target_dir = (backup_dir or db_path.parent / "backups").resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    dst = target_dir / f"{db_path.stem}.pre-sanitize-{ts}-{secrets.token_hex(2)}.db"
    src_conn = sqlite3.connect(str(db_path))
    try:
        dst_conn = sqlite3.connect(str(dst))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()
    if not dst.is_file() or dst.stat().st_size <= 0:
        raise RuntimeError(f"数据库冷备校验失败，备份文件无效：{dst}")
    return dst


def _split_long_chunk(text: str, limit: int) -> list[str]:
    """将单段超过 limit 的长文本按段落/换行无损切分为多块，绝不丢弃任何字符。"""
    raw = (text or "").strip()
    if not raw:
        return []
    if len(raw) <= limit:
        return [raw]
    pieces: list[str] = []
    paras = raw.split("\n\n")
    buf = ""
    for para in paras:
        if len(para) > limit:
            if buf:
                pieces.append(buf)
                buf = ""
            # 按单行切，仍超则按固定步长无损切分
            lines = para.splitlines()
            lbuf = ""
            for ln in lines:
                if len(ln) > limit:
                    if lbuf:
                        pieces.append(lbuf)
                        lbuf = ""
                    for i in range(0, len(ln), limit):
                        pieces.append(ln[i:i + limit])
                elif not lbuf:
                    lbuf = ln
                elif len(lbuf) + 1 + len(ln) <= limit:
                    lbuf += "\n" + ln
                else:
                    pieces.append(lbuf)
                    lbuf = ln
            if lbuf:
                pieces.append(lbuf)
        elif not buf:
            buf = para
        elif len(buf) + 2 + len(para) <= limit:
            buf += "\n\n" + para
        else:
            pieces.append(buf)
            buf = para
    if buf:
        pieces.append(buf)
    return pieces


def _build_split_volumes(
    row: dict[str, Any],
    *,
    max_chars: int,
    max_updates: int,
) -> list[dict[str, Any]]:
    """按时间顺序无损拆分为多卷（Vol.1..Vol.N-1 均保留在 kb_articles 封卷，Vol.N 为活跃续卷），主表与 FTS5 100% 零丢字。"""
    body = str(row.get("body_md") or "")
    first_day = str(row.get("first_day") or row.get("last_day") or _now_iso()[:10])
    last_day = str(row.get("last_day") or first_day)
    base, ups = split_updates(body)

    # 留出小幅余量给卷首续卷注记，确保拼装后严格 <= max_chars
    eff_limit = max(1200, max_chars - 120)

    # 按时间顺序展平为 (day, text, is_update) 原子块，超长块无损切分不丢任何文字
    segments: list[tuple[str, str, bool]] = []
    if base.strip():
        for part in _split_long_chunk(base, eff_limit):
            segments.append((first_day, part, False))
    for d in sorted(ups.keys()):
        sec_text = f"## {d} 更新\n\n{ups[d].strip()}"
        if len(sec_text) <= eff_limit:
            segments.append((d, sec_text, True))
        else:
            head_prefix = f"## {d} 更新\n\n"
            sub_lim = max(800, eff_limit - len(head_prefix))
            sub_parts = _split_long_chunk(ups[d].strip(), sub_lim)
            for idx_p, sp in enumerate(sub_parts):
                p_txt = f"{head_prefix}{sp}" if idx_p == 0 else f"## {d} 更新（续 {idx_p + 1}）\n\n{sp}"
                segments.append((d, p_txt, idx_p == 0))

    if not segments:
        return [{
            "body_md": body.rstrip() + "\n",
            "first_day": first_day,
            "last_day": last_day,
            "updates_count": 0,
            "sealed": False,
        }]

    # 顺序打包为多卷：每卷严格 <= max_chars 且跨日更新数 <= max_updates
    volumes: list[dict[str, Any]] = []
    cur_parts: list[str] = []
    cur_len = 0
    cur_updates = 0
    cur_first = segments[0][0]
    cur_last = segments[0][0]

    for seg_day, seg_txt, is_upd in segments:
        add_len = len(seg_txt) + (2 if cur_parts else 0)
        next_updates = cur_updates + (1 if is_upd else 0)
        if cur_parts and (cur_len + add_len > max_chars or next_updates > max_updates):
            volumes.append({
                "body_md": "\n\n".join(cur_parts).rstrip() + "\n",
                "first_day": cur_first,
                "last_day": cur_last,
                "updates_count": cur_updates,
                "sealed": True,
            })
            cur_parts = [seg_txt]
            cur_len = len(seg_txt)
            cur_updates = 1 if is_upd else 0
            cur_first = seg_day
            cur_last = seg_day
        else:
            cur_parts.append(seg_txt)
            cur_len += add_len
            cur_updates = next_updates
            cur_last = max(cur_last, seg_day)

    if cur_parts:
        volumes.append({
            "body_md": "\n\n".join(cur_parts).rstrip() + "\n",
            "first_day": cur_first,
            "last_day": cur_last,
            "updates_count": cur_updates,
            "sealed": False,
        })

    # Vol.1..Vol.N-1 均标记为 sealed，仅最后一卷 Vol.N 为活跃续卷（若仅 1 卷则按超限与否标记）
    if len(volumes) >= 2:
        for v in volumes[:-1]:
            v["sealed"] = True
        volumes[-1]["sealed"] = False
    return volumes


def _clear_dangling_kb_ids(conn: sqlite3.Connection, removed_ids: set[str]) -> int:
    """删除离线垃圾稿后同步置空 reports.v2_data.articles[].kb_id（及 items.kb_id），避免前端点击 404。"""
    if not removed_ids:
        return 0
    cleared = 0
    if _table_exists(conn, "reports"):
        for r_id, raw_v2 in conn.execute("SELECT id, v2_data FROM reports WHERE v2_data IS NOT NULL").fetchall():
            v2 = jload(raw_v2, None)
            if not isinstance(v2, dict):
                continue
            arts = v2.get("articles")
            if not isinstance(arts, list):
                continue
            changed = False
            for a in arts:
                if isinstance(a, dict) and str(a.get("kb_id") or "") in removed_ids:
                    a["kb_id"] = None
                    changed = True
                    cleared += 1
            if changed:
                conn.execute("UPDATE reports SET v2_data=? WHERE id=?", (jdump(v2), r_id))
    if _table_has_column(conn, "items", "kb_id"):
        placeholders = ",".join("?" for _ in removed_ids)
        conn.execute(f"UPDATE items SET kb_id=NULL WHERE kb_id IN ({placeholders})", tuple(removed_ids))
    return cleared


def _open_sqlite(path: Path, *, dry_run: bool) -> sqlite3.Connection:
    if dry_run:
        # 物理只读 URI：操作系统/SQLite 内核级确保 dry-run 绝不写盘或创建 WAL
        uri = f"file:{quote(path.as_posix(), safe='/:')}?mode=ro"
        return sqlite3.connect(uri, uri=True)
    return sqlite3.connect(str(path))


def sanitize_kb_database(
    db_path: str | Path,
    *,
    dry_run: bool = True,
    scope: str = "live",
    backup_dir: str | Path | None = None,
    max_chars: int = KB_MAX_BODY_CHARS,
    max_keywords: int = KB_MAX_KEYWORDS,
    max_updates: int = KB_MAX_UPDATES,
) -> dict[str, Any]:
    """安全审计或清洗指定 SQLite 知识库（含离线垃圾清理、无损多卷拆黑洞、悬空 kb_id 清理、关键词瘦身）。"""
    path = Path(db_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"数据库文件不存在：{path}")

    max_chars = max(2000, int(max_chars))
    max_keywords = max(5, int(max_keywords))
    max_updates = max(1, int(max_updates))

    backup_path: str | None = None
    if not dry_run:
        backup_path = str(_backup_sqlite_db(path, Path(backup_dir) if backup_dir else None))

    conn = _open_sqlite(path, dry_run=dry_run)
    conn.row_factory = sqlite3.Row
    try:
        if not _table_exists(conn, "kb_articles"):
            return {
                "ok": True,
                "dry_run": dry_run,
                "db_path": str(path),
                "backup_path": backup_path,
                "scope": scope,
                "before_articles": 0,
                "after_articles": 0,
                "offline_removed_count": 0,
                "offline_removed": [],
                "dangling_report_kb_refs_cleared": 0,
                "blackholes_split_count": 0,
                "blackholes_split": [],
                "keywords_trimmed_count": 0,
                "keywords_trimmed": [],
                "memory_removed": 0,
            }

        report_off, report_on = _collect_offline_kb_ids_from_reports(conn, scope)
        raw_rows = conn.execute(
            "SELECT * FROM kb_articles WHERE scope=? ORDER BY rid ASC", (scope,)
        ).fetchall()
        rows: list[dict[str, Any]] = []
        for r in raw_rows:
            d = dict(r)
            for col in ("tags", "risk_flags", "keywords", "links", "sources"):
                d[col] = jload(d.get(col), [])
            rows.append(d)

        offline_removed: list[dict[str, Any]] = []
        blackholes_split: list[dict[str, Any]] = []
        keywords_trimmed: list[dict[str, Any]] = []
        remove_ids: set[str] = set()
        now = _now_iso()
        today = now[:10]

        for row in rows:
            kb_id = str(row["id"])
            body = str(row.get("body_md") or "")
            kws = list(row.get("keywords") or [])
            reason = detect_offline_garbage(row, report_offline_ids=report_off, report_online_ids=report_on)
            if reason:
                remove_ids.add(kb_id)
                offline_removed.append({
                    "id": kb_id,
                    "title": row.get("title") or "",
                    "chars": len(body),
                    "reason": reason,
                })
                continue

            _, ups = split_updates(body)
            is_blackhole = len(body) > max_chars or (len(ups) > max_updates and not is_sealed_kb(row))
            if is_blackhole:
                volumes = _build_split_volumes(row, max_chars=max_chars, max_updates=max_updates)
                trimmed_kws = freeze_keywords([], kws, max_keywords)
                total_after_chars = sum(len(v["body_md"]) for v in volumes)
                blackholes_split.append({
                    "id": kb_id,
                    "title": row.get("title") or "",
                    "before_chars": len(body),
                    "before_updates": len(ups),
                    "volumes_count": len(volumes),
                    "after_total_chars": total_after_chars,
                    "after_sealed_chars": len(volumes[0]["body_md"]),
                    "created_continuation": len(volumes) >= 2,
                    "continuation_chars": len(volumes[-1]["body_md"]) if len(volumes) >= 2 else 0,
                    "before_keywords": len(kws),
                    "after_keywords": len(trimmed_kws),
                    "_volumes": volumes,
                    "_trimmed_kws": trimmed_kws,
                    "_row": row,
                })
            elif len(kws) > max_keywords:
                trimmed_kws = freeze_keywords([], kws, max_keywords)
                keywords_trimmed.append({
                    "id": kb_id,
                    "title": row.get("title") or "",
                    "before_keywords": len(kws),
                    "after_keywords": len(trimmed_kws),
                    "_trimmed_kws": trimmed_kws,
                })

        # 检测待清理的明显脏 topic_memory（标题或关键词为空）
        dirty_mem_ids: list[int] = []
        if _table_exists(conn, "topic_memory"):
            for mr in conn.execute("SELECT id, title, keywords FROM topic_memory WHERE scope=?", (scope,)):
                m_title = str(mr["title"] or "").strip()
                m_kws = jload(mr["keywords"], [])
                if not m_title or not m_kws:
                    dirty_mem_ids.append(int(mr["id"]))

        # 干跑时预估悬空 kb_id 引用数
        dangling_refs_cleared = 0
        if dry_run and remove_ids and _table_exists(conn, "reports"):
            for (raw_v2,) in conn.execute("SELECT v2_data FROM reports WHERE v2_data IS NOT NULL"):
                v2 = jload(raw_v2, None)
                if isinstance(v2, dict) and isinstance(v2.get("articles"), list):
                    for a in v2["articles"]:
                        if isinstance(a, dict) and str(a.get("kb_id") or "") in remove_ids:
                            dangling_refs_cleared += 1

        extra_volumes_created = sum(max(0, b["volumes_count"] - 1) for b in blackholes_split)

        if not dry_run:
            with conn:
                # 1. 删除离线垃圾稿及其版本，并置空历史报告中悬空的 kb_id
                for kb_id in remove_ids:
                    conn.execute("DELETE FROM kb_versions WHERE kb_id=?", (kb_id,))
                    conn.execute("DELETE FROM kb_articles WHERE id=?", (kb_id,))
                dangling_refs_cleared = _clear_dangling_kb_ids(conn, remove_ids)

                # 2. 黑洞条目：先完整封存原始快照进 kb_versions，再按时间顺序无损拆为 Vol.1..Vol.N
                for b in blackholes_split:
                    row = b["_row"]
                    kb_id = str(row["id"])
                    orig_body = str(row.get("body_md") or "")
                    base_title = str(row.get("title") or "未命名")
                    volumes: list[dict[str, Any]] = b["_volumes"]
                    n_vols = len(volumes)
                    # 先完整保存原始正文到 kb_versions，确保零信息丢失
                    conn.execute(
                        "INSERT INTO kb_versions(kb_id, report_id, day, note, title, body_md, created_at) "
                        "VALUES(?,?,?,?,?,?,?)",
                        (
                            kb_id,
                            "kb-sanitize",
                            today,
                            f"{today} 脏库清洗前完整封卷归档快照（原 {len(orig_body)} 字 / {b['before_updates']} 次更新，拆为 {n_vols} 卷）",
                            base_title,
                            orig_body,
                            now,
                        ),
                    )
                    old_fp = str(row.get("fingerprint") or "").removesuffix(KB_SEALED_FP_SUFFIX)
                    sealed_fp = f"{old_fp}{KB_SEALED_FP_SUFFIX}"
                    # KB_SEALED_TAG 置首，绝不被 [:12] 截断
                    sealed_tags = list(dict.fromkeys([KB_SEALED_TAG, *(row.get("tags") or [])]))[:12]
                    active_tags = [t for t in dict.fromkeys(row.get("tags") or []) if t != KB_SEALED_TAG][:12]

                    # Vol.1 原地更新原 kb_id
                    v0 = volumes[0]
                    v0_title = f"{base_title}（卷 1/{n_vols}）" if n_vols >= 2 else base_title
                    conn.execute(
                        "UPDATE kb_articles SET title=?, tags=?, fingerprint=?, keywords=?, body_md=?, first_day=?, last_day=?, updated_at=? WHERE id=?",
                        (
                            v0_title,
                            jdump(sealed_tags if v0["sealed"] or n_vols >= 2 else active_tags),
                            sealed_fp if (v0["sealed"] or n_vols >= 2) else old_fp,
                            jdump(b["_trimmed_kws"]),
                            v0["body_md"],
                            v0["first_day"],
                            v0["last_day"],
                            now,
                            kb_id,
                        ),
                    )
                    # Vol.2..Vol.N-1（已封卷）与 Vol.N（最新活跃续卷）全部保留在 kb_articles 与 kb_fts 中，100% 零丢字
                    vol_ids: list[str] = [kb_id]
                    for v_idx, vol in enumerate(volumes[1:], start=2):
                        is_last = (v_idx == n_vols)
                        vol_id = f"kb-{vol['first_day'].replace('-', '')}-{secrets.token_hex(3)}"
                        vol_ids.append(vol_id)
                        vol_title = f"{base_title}（卷 {v_idx}/{n_vols}）"
                        vol_fp = old_fp if is_last else f"{old_fp}-v{v_idx}{KB_SEALED_FP_SUFFIX}"
                        vol_tags = active_tags if is_last else sealed_tags
                        conn.execute(
                            "INSERT INTO kb_articles(id, scope, title, category, tags, hook, risk_flags, fingerprint, "
                            "keywords, links, body_md, sources, first_day, last_day, confidential, created_at, updated_at) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                vol_id,
                                scope,
                                vol_title,
                                row.get("category") or "",
                                jdump(vol_tags),
                                row.get("hook") or "",
                                jdump(row.get("risk_flags") or []),
                                vol_fp,
                                jdump(b["_trimmed_kws"]),
                                jdump(row.get("links") or []),
                                vol["body_md"],
                                jdump((row.get("sources") or [])[-30:]),
                                vol["first_day"],
                                vol["last_day"],
                                int(row.get("confidential") or 0),
                                now,
                                now,
                            ),
                        )
                        conn.execute(
                            "INSERT INTO kb_versions(kb_id, report_id, day, note, title, body_md, created_at) "
                            "VALUES(?,?,?,?,?,?,?)",
                            (
                                vol_id,
                                "kb-sanitize",
                                today,
                                f"{today} 由黑洞条目 {kb_id} 无损拆卷第 {v_idx}/{n_vols} 卷（{'活跃续卷' if is_last else '已封卷归档'}）",
                                vol_title,
                                vol["body_md"],
                                now,
                            ),
                        )
                    b["volume_ids"] = vol_ids
                    if len(vol_ids) >= 2:
                        b["continuation_id"] = vol_ids[-1]

                # 3. 关键词瘦身
                for kt in keywords_trimmed:
                    conn.execute(
                        "UPDATE kb_articles SET keywords=?, updated_at=? WHERE id=?",
                        (jdump(kt["_trimmed_kws"]), now, kt["id"]),
                    )

                # 4. 清理空壳脏 topic_memory
                for mid in dirty_mem_ids:
                    conn.execute("DELETE FROM topic_memory WHERE id=?", (mid,))

                # 5. 重建 FTS 索引（如存在）
                if _table_exists(conn, "kb_fts"):
                    try:
                        conn.execute("INSERT INTO kb_fts(kb_fts) VALUES('rebuild')")
                    except sqlite3.DatabaseError:
                        pass

        # 剔除内部字段再输出审计报告
        clean_bh = [{k: v for k, v in b.items() if not k.startswith("_")} for b in blackholes_split]
        clean_kw = [{k: v for k, v in kt.items() if not k.startswith("_")} for kt in keywords_trimmed]
        before_n = len(rows)
        after_n = before_n - len(offline_removed) + extra_volumes_created
        return {
            "ok": True,
            "dry_run": dry_run,
            "db_path": str(path),
            "backup_path": backup_path,
            "scope": scope,
            "before_articles": before_n,
            "after_articles": after_n,
            "offline_removed_count": len(offline_removed),
            "offline_removed": offline_removed,
            "dangling_report_kb_refs_cleared": dangling_refs_cleared,
            "blackholes_split_count": len(clean_bh),
            "blackholes_split": clean_bh,
            "keywords_trimmed_count": len(clean_kw),
            "keywords_trimmed": clean_kw,
            "memory_removed": len(dirty_mem_ids),
        }
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="禾杨情报局存量知识库安全清洗工具（支持物理只读干跑审计与冷备无损拆卷）")
    parser.add_argument("--db", required=True, help="SQLite 数据库文件路径（例如 data/bureau.db）")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="物理只读审计输出清理计划，不修改数据库（默认）")
    mode.add_argument("--apply", action="store_true", help="先冷备数据库再事务执行无损清洗")
    parser.add_argument("--scope", default="live", help="目标 scope（默认 live）")
    parser.add_argument("--backup-dir", default="", help="冷备目录（默认 <db 同级>/backups）")
    parser.add_argument("--max-chars", type=int, default=KB_MAX_BODY_CHARS, help="黑洞单卷字数封顶阈值（默认 15000）")
    parser.add_argument("--max-keywords", type=int, default=KB_MAX_KEYWORDS, help="核心词上限（默认 20）")
    parser.add_argument("--max-updates", type=int, default=KB_MAX_UPDATES, help="单卷最大跨日更新数（默认 5）")
    parser.add_argument("--json", action="store_true", dest="as_json", help="以 JSON 格式输出完整审计报告")
    args = parser.parse_args(argv)

    dry_run = not args.apply
    report = sanitize_kb_database(
        args.db,
        dry_run=dry_run,
        scope=args.scope,
        backup_dir=args.backup_dir or None,
        max_chars=args.max_chars,
        max_keywords=args.max_keywords,
        max_updates=args.max_updates,
    )
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        tag = "DRY-RUN 只读审计计划" if dry_run else "APPLY 无损清洗完成"
        print(f"[{tag}] 数据库：{report['db_path']}（scope={report['scope']}）")
        if report["backup_path"]:
            print(f"  - 冷备文件：{report['backup_path']}")
        print(
            f"  - 知识库条目：{report['before_articles']} -> {report['after_articles']}"
            f"（待清离线垃圾 {report['offline_removed_count']} 条 / 清理悬空报告引用 {report['dangling_report_kb_refs_cleared']} 处"
            f" / 黑洞无损多卷拆分 {report['blackholes_split_count']} 条 / 关键词瘦身 {report['keywords_trimmed_count']} 条"
            f" / 脏记忆 {report['memory_removed']} 条）"
        )
        for b in report["blackholes_split"]:
            print(
                f"    * 黑洞 [{b['id']}] {b['title']}: {b['before_chars']} 字/{b['before_updates']} 次更新"
                f" -> 无损拆为 {b['volumes_count']} 卷（主表保留 {b['after_total_chars']} 字）"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
