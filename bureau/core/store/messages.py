"""消息存储（按 group_key + native_id 去重）。"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Iterable

from bureau.contracts import RawMessage
from bureau.core.store.base import chunked, jdump, jload, placeholders
from bureau.core.timeutil import ensure_aware, epoch, iso

log = logging.getLogger("bureau.store.messages")


def _decode_msg(row: dict[str, Any]) -> dict[str, Any]:
    row["mentions"] = jload(row.get("mentions"), [])
    row["attachments"] = jload(row.get("attachments"), [])
    row["is_self"] = bool(row.get("is_self"))
    row["confidential"] = int(row.get("confidential") or 0)
    return row


class MessageMixin:
    db: Any
    now_iso: Any
    tz: str

    def insert_messages(
        self,
        msgs: Iterable[RawMessage],
        *,
        source: str = "collect",
        extract_links: bool = True,
    ) -> tuple[int, int]:
        """批量入库，返回 (新增数, 重复跳过数)。缺失的群会先建一条占位记录；自动继承所属群的 confidential 密级。
        事务提交后对新入库的白名单非演示群消息触发 Layer 1 微批抽链（绝不拖慢或阻断主入库事务）。
        """
        msgs = list(msgs)
        if not msgs:
            return 0, 0
        ts_now = self.now_iso()
        inserted = 0
        touched: set[str] = set()
        group_conf: dict[str, int] = {}
        group_wl_live: dict[str, bool] = {}
        new_wl_msg_ids: list[int] = []
        with self.db.tx():
            for m in msgs:
                key = m.group_key
                if key not in touched:
                    self.db.execute(
                        "INSERT OR IGNORE INTO groups(key, platform, native_id, name, created_at, updated_at) "
                        "VALUES(?,?,?,?,?,?)",
                        (key, m.platform.value, m.group_native_id, m.group_name or m.group_native_id, ts_now, ts_now))
                    grow = self.db.query_one(
                        "SELECT confidential, whitelisted, is_demo FROM groups WHERE key=?",
                        (key,),
                    ) or {}
                    cval = int(grow.get("confidential") or 0)
                    group_conf[key] = cval
                    group_wl_live[key] = bool(grow.get("whitelisted")) and not bool(grow.get("is_demo"))
                    touched.add(key)
                sent = ensure_aware(m.sent_at, self.tz)
                conf = group_conf.get(key, 0)
                cur = self.db.execute(
                    "INSERT OR IGNORE INTO messages(group_key, platform, native_id, sender_id, sender_name, sent_at, ts, "
                    "kind, text, reply_to, quote_text, mentions, attachments, is_self, source, confidential, created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (key, m.platform.value, m.native_id, m.sender_id, m.sender_name or "", iso(sent, self.tz),
                     epoch(sent), m.kind.value, m.text or "", m.reply_to, m.quote_text, jdump(m.mentions),
                     jdump([a.model_dump(mode="json") for a in m.attachments]), int(m.is_self), source, conf, ts_now))
                if cur.rowcount > 0:
                    inserted += cur.rowcount
                    msg_id = int(cur.lastrowid) if cur.lastrowid else None
                    if msg_id is not None and group_wl_live.get(key):
                        new_wl_msg_ids.append(msg_id)
                    if msg_id is not None and m.attachments:
                        for att in m.attachments:
                            extra = att.extra if isinstance(att.extra, dict) else {}
                            sha = str(extra.get("media_sha") or extra.get("sha256") or "").strip().lower()
                            if sha:
                                self.db.execute(
                                    "INSERT OR IGNORE INTO message_media_map("
                                    "message_id, group_key, media_sha, file_name, media_type, confidential"
                                    ") VALUES(?,?,?,?,?,?)",
                                    (msg_id, key, sha, str(att.title or ""), str(att.kind or "file"), conf),
                                )
                elif any((a.extra or {}).get("fetch") for a in m.attachments):
                    # 已入库的旧消息（v1 采集器写的）没有附件取回信息：重新拉到带 extra.fetch 的版本时补写，其它字段不动
                    self.db.execute(
                        "UPDATE messages SET attachments=? WHERE group_key=? AND native_id=? "
                        "AND attachments NOT LIKE '%\"fetch\"%'",
                        (jdump([a.model_dump(mode="json") for a in m.attachments]), key, m.native_id))
            for key in touched:
                last = self.db.query_one("SELECT sent_at FROM messages WHERE group_key=? ORDER BY ts DESC LIMIT 1", (key,))
                if last:
                    self.db.execute("UPDATE groups SET last_message_at=? WHERE key=?", (last["sent_at"], key))
        if extract_links and new_wl_msg_ids:
            try:
                from bureau.pipeline.link_vault import extract_links_for_message_ids

                extract_links_for_message_ids(self, new_wl_msg_ids)
            except Exception:  # noqa: BLE001 — 后置微批抽链失败绝不阻断入库
                log.warning("消息入库后置抽链失败，已跳过以保护主入库", exc_info=True)
        return inserted, len(msgs) - inserted

    def messages_in_window(self, keys: list[str], start: datetime, end: datetime, *,
                           confidential: int | None = None) -> list[dict[str, Any]]:
        """[start, end) 内的消息，附带群名与密级、按时间升序。"""
        if not keys:
            return []
        out: list[dict[str, Any]] = []
        s, e = epoch(start), epoch(end)
        conf_sql = ""
        conf_params: list[Any] = []
        if confidential is not None:
            conf_sql = " AND m.confidential=? AND g.confidential=?"
            conf_params = [int(confidential), int(confidential)]
        for part in chunked(list(keys)):
            rows = self.db.query(
                "SELECT m.*, COALESCE(NULLIF(g.alias, ''), g.name) AS group_name, g.weight AS group_weight, "
                "MAX(m.confidential, g.confidential) AS confidential "
                f"FROM messages m JOIN groups g ON g.key=m.group_key WHERE m.group_key IN ({placeholders(len(part))}) "
                f"AND m.ts>=? AND m.ts<?{conf_sql} ORDER BY m.ts, m.id", [*part, s, e, *conf_params])
            out.extend(_decode_msg(r) for r in rows)
        out.sort(key=lambda r: (r["ts"], r["id"]))
        return out

    def count_messages(self, keys: list[str], start: datetime, end: datetime, *,
                       confidential: int | None = None) -> int:
        if not keys:
            return 0
        total = 0
        conf_sql = " AND m.confidential=? AND g.confidential=?" if confidential is not None else ""
        conf_params = [int(confidential), int(confidential)] if confidential is not None else []
        for part in chunked(list(keys)):
            total += int(self.db.scalar(
                f"SELECT COUNT(*) FROM messages m JOIN groups g ON g.key=m.group_key "
                f"WHERE m.group_key IN ({placeholders(len(part))}) AND m.ts>=? AND m.ts<?{conf_sql}",
                [*part, epoch(start), epoch(end), *conf_params], 0))
        return total

    def message_by_id(self, msg_id: int) -> dict[str, Any] | None:
        row = self.db.query_one(
            "SELECT m.*, COALESCE(NULLIF(g.alias, ''), g.name) AS group_name, "
            "MAX(m.confidential, g.confidential) AS confidential FROM messages m "
            "JOIN groups g ON g.key=m.group_key WHERE m.id=?", (msg_id,))
        return _decode_msg(row) if row else None

    def message_context(self, msg_id: int, n: int = 5, *,
                        confidential: int | None = None) -> dict[str, list[dict[str, Any]]]:
        row = self.db.query_one(
            "SELECT m.group_key, m.ts, m.id, MAX(m.confidential, g.confidential) AS conf "
            "FROM messages m JOIN groups g ON g.key=m.group_key WHERE m.id=?", (msg_id,))
        if not row:
            return {"before": [], "after": []}
        if confidential is not None and int(row["conf"] or 0) != int(confidential):
            return {"before": [], "after": []}
        cols = "m.id, m.group_key, m.platform, m.native_id, m.sender_name, m.sent_at, m.kind, m.text, m.reply_to"
        conf_sql = " AND m.confidential=? AND g.confidential=?" if confidential is not None else ""
        conf_p = [int(confidential), int(confidential)] if confidential is not None else []
        before = self.db.query(
            f"SELECT {cols} FROM messages m JOIN groups g ON g.key=m.group_key "
            f"WHERE m.group_key=? AND (m.ts<? OR (m.ts=? AND m.id<?)){conf_sql} ORDER BY m.ts DESC, m.id DESC LIMIT ?",
            (row["group_key"], row["ts"], row["ts"], row["id"], *conf_p, n))
        after = self.db.query(
            f"SELECT {cols} FROM messages m JOIN groups g ON g.key=m.group_key "
            f"WHERE m.group_key=? AND (m.ts>? OR (m.ts=? AND m.id>?)){conf_sql} ORDER BY m.ts, m.id LIMIT ?",
            (row["group_key"], row["ts"], row["ts"], row["id"], *conf_p, n))
        return {"before": list(reversed(before)), "after": after}

    def search_messages(self, q: str, limit: int = 50, *,
                        confidential: int = 0, is_demo: int | None = None,
                        whitelisted_only: bool = False) -> list[dict[str, Any]]:
        """FTS5 全文检索消息。默认强制 WHERE confidential = 0（涉密四闸隔离闸 3）。"""
        q = (q or "").strip()
        if not q:
            return []
        cval = 1 if int(confidential) == 1 else 0
        extra_conds: list[str] = []
        extra_params: list[Any] = []
        if is_demo is not None:
            extra_conds.append("g.is_demo=?")
            extra_params.append(1 if int(is_demo) else 0)
        if whitelisted_only:
            extra_conds.append("g.whitelisted=1")
        extra_sql = (" AND " + " AND ".join(extra_conds)) if extra_conds else ""
        if getattr(self.db, "fts_enabled", False) and (self.db.fts_tokenizer != "trigram" or len(q) >= 3):
            phrase = '"' + q.replace('"', '""') + '"'
            return self.db.query(
                "SELECT m.id, m.group_key, COALESCE(NULLIF(g.alias, ''), g.name) AS group_name, "
                "m.platform, m.sender_name, m.sent_at, m.text, m.confidential "
                "FROM messages_fts f JOIN messages m ON m.id=f.rowid JOIN groups g ON g.key=m.group_key "
                f"WHERE messages_fts MATCH ? AND m.confidential=? AND g.confidential=?{extra_sql} "
                "ORDER BY m.ts DESC LIMIT ?", (phrase, cval, cval, *extra_params, limit))
        return self.db.query(
            "SELECT m.id, m.group_key, COALESCE(NULLIF(g.alias, ''), g.name) AS group_name, "
            "m.platform, m.sender_name, m.sent_at, m.text, m.confidential "
            "FROM messages m JOIN groups g ON g.key=m.group_key "
            f"WHERE m.text LIKE ? AND m.confidential=? AND g.confidential=?{extra_sql} "
            "ORDER BY m.ts DESC LIMIT ?", (f"%{q}%", cval, cval, *extra_params, limit))

    def purge_messages_before(self, cutoff: datetime) -> int:
        """按保留期删除原始消息（演示群不删）。"""
        return self.db.execute(
            "DELETE FROM messages WHERE ts<? AND group_key IN (SELECT key FROM groups WHERE is_demo=0)",
            (epoch(cutoff),)).rowcount

    def latest_message_ts(self, keys: list[str]) -> int | None:
        if not keys:
            return None
        best = None
        for part in chunked(list(keys)):
            v = self.db.scalar(f"SELECT MAX(ts) FROM messages WHERE group_key IN ({placeholders(len(part))})", list(part))
            if v is not None and (best is None or v > best):
                best = int(v)
        return best

    # ---------- 游标 ----------
    def get_cursor(self, key: str) -> dict[str, Any] | None:
        return self.db.query_one("SELECT * FROM cursors WHERE group_key=?", (key,))

    def set_cursor(self, key: str, *, last_ts: str | None, last_native_id: str | None,
                   collector_cursor: str | None) -> None:
        self.db.execute(
            "INSERT INTO cursors(group_key, last_ts, last_native_id, collector_cursor, updated_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(group_key) DO UPDATE SET last_ts=COALESCE(excluded.last_ts, cursors.last_ts), "
            "last_native_id=COALESCE(excluded.last_native_id, cursors.last_native_id), "
            "collector_cursor=excluded.collector_cursor, updated_at=excluded.updated_at",
            (key, last_ts, last_native_id, collector_cursor, self.now_iso()))
