"""群（白名单）存储。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from bureau.contracts import GroupInfo
from bureau.core.store.base import chunked, jdump, jload, placeholders
from bureau.core.store.links import LinkMixin
from bureau.core.timeutil import epoch


def _decode_group(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    row["tags"] = jload(row.get("tags"), [])
    extra = jload(row.get("extra"), {})
    row["extra"] = extra if isinstance(extra, dict) else {}
    row["whitelisted"] = bool(row.get("whitelisted"))
    row["is_demo"] = bool(row.get("is_demo"))
    row["confidential"] = bool(row.get("confidential"))
    row["export_safe"] = False if row["confidential"] else bool(row.get("export_safe"))
    row["stale_archived"] = bool(row["extra"].get("stale_archived", False))
    row["permanent_fail_count"] = int(row["extra"].get("permanent_fail_count") or 0)
    return row


class GroupMixin(LinkMixin):
    db: Any
    now_iso: Any

    def _cascade_group_confidential_in_tx(self, group_key: str, cval: int) -> None:
        """同事务级联刷新群密级到 messages / link_mentions / message_media_map；0→1 时强制重置 export_safe=0。"""
        self.db.execute("UPDATE messages SET confidential=? WHERE group_key=?", (cval, group_key))
        self.db.execute("UPDATE link_mentions SET confidential=? WHERE group_key=?", (cval, group_key))
        self.db.execute("UPDATE message_media_map SET confidential=? WHERE group_key=?", (cval, group_key))
        if cval == 1:
            self.db.execute("UPDATE groups SET export_safe=0 WHERE key=?", (group_key,))

    def upsert_group(self, g: GroupInfo, *, is_demo: bool = False,
                     whitelisted: bool | None = None,
                     confidential: bool | None = None) -> tuple[dict[str, Any], bool]:
        """插入或更新群信息；不会改动已有的白名单、涉密标记、权重、别名、标签。返回 (群, 是否新建)。"""
        key, ts = g.key, self.now_iso()
        with self.db.tx():
            existing = self.db.query_one("SELECT key, extra FROM groups WHERE key=?", (key,))
            if existing is None:
                self.db.execute(
                    "INSERT INTO groups(key, platform, native_id, name, member_count, avatar_url, whitelisted, "
                    "weight, tags, is_demo, confidential, export_safe, extra, created_at, updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (key, g.platform.value, g.native_id, g.name or g.native_id, g.member_count, g.avatar_url,
                     int(bool(whitelisted)), 1.0, "[]", int(is_demo), int(bool(confidential)), 0,
                     jdump(g.extra or {}), ts, ts),
                )
                created = True
            else:
                extra = jload(existing["extra"], {}) or {}
                extra.update(g.extra or {})
                self.db.execute(
                    "UPDATE groups SET name=COALESCE(NULLIF(?, ''), name), member_count=COALESCE(?, member_count), "
                    "avatar_url=COALESCE(?, avatar_url), extra=?, is_demo=?, updated_at=? WHERE key=?",
                    (g.name or "", g.member_count, g.avatar_url, jdump(extra), int(is_demo), ts, key),
                )
                if whitelisted is not None:
                    self.db.execute("UPDATE groups SET whitelisted=? WHERE key=?", (int(whitelisted), key))
                if confidential is not None:
                    cval = int(bool(confidential))
                    self.db.execute("UPDATE groups SET confidential=? WHERE key=?", (cval, key))
                    self._cascade_group_confidential_in_tx(key, cval)
                created = False
        if not created and confidential:
            self.sync_local_manifest_if_exists()
        return self.get_group(key), created  # type: ignore[return-value]

    def set_group_export_safe(self, group_key: str, export_safe: bool) -> dict[str, Any]:
        """显式设置单群外发授权开关：涉密群（confidential=1）强拒设 export_safe=1。"""
        val = 1 if bool(export_safe) else 0
        with self.db.tx():
            row = self.db.query_one("SELECT key, confidential FROM groups WHERE key=?", (group_key,))
            if row is None:
                raise KeyError(f"群不存在：{group_key}")
            if val == 1 and int(row.get("confidential") or 0) == 1:
                raise ValueError(f"涉密群严禁开启出口授权（export_safe）：{group_key}")
            self.db.execute(
                "UPDATE groups SET export_safe=?, updated_at=? WHERE key=?",
                (val, self.now_iso(), group_key),
            )
        if val == 0:
            self.sync_local_manifest_if_exists()
        updated = self.get_group(group_key)
        assert updated is not None
        return updated

    def get_group(self, key: str) -> dict[str, Any] | None:
        return _decode_group(self.db.query_one("SELECT * FROM groups WHERE key=?", (key,)))

    def list_groups(self, *, platform: str | None = None, whitelisted: bool | None = None, q: str | None = None,
                    is_demo: bool | None = None, confidential: bool | None = None,
                    limit: int | None = None, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        where, params = ["1=1"], []
        if platform:
            where.append("platform=?")
            params.append(platform)
        if whitelisted is not None:
            where.append("whitelisted=?")
            params.append(int(whitelisted))
        if is_demo is not None:
            where.append("is_demo=?")
            params.append(int(is_demo))
        if confidential is not None:
            where.append("confidential=?")
            params.append(int(bool(confidential)))
        if q:
            where.append("(name LIKE ? OR alias LIKE ? OR native_id LIKE ?)")
            like = f"%{q}%"
            params += [like, like, like]
        cond = " AND ".join(where)
        total = self.db.scalar(f"SELECT COUNT(*) FROM groups WHERE {cond}", params, 0)
        sql = f"SELECT * FROM groups WHERE {cond} ORDER BY whitelisted DESC, platform, name"
        if limit is not None:
            sql += f" LIMIT {int(limit)} OFFSET {int(offset)}"
        rows = [_decode_group(r) for r in self.db.query(sql, params)]
        return rows, int(total)  # type: ignore[return-value]

    def update_group(self, key: str, **fields: Any) -> dict[str, Any] | None:
        sets, params = [], []
        new_conf: int | None = None
        req_export_safe: int | None = None
        for k in ("whitelisted", "weight", "alias", "tags", "confidential", "export_safe"):
            if k in fields and fields[k] is not None:
                v = fields[k]
                if k == "whitelisted":
                    v = int(bool(v))
                elif k == "confidential":
                    v = int(bool(v))
                    new_conf = v
                elif k == "export_safe":
                    v = int(bool(v))
                    req_export_safe = v
                elif k == "tags":
                    v = jdump([str(t) for t in v])
                elif k == "weight":
                    v = max(0.0, min(5.0, float(v)))
                sets.append(f"{k}=?")
                params.append(v)
        if sets:
            sets.append("updated_at=?")
            params += [self.now_iso(), key]
            with self.db.tx():
                cur_row = self.db.query_one("SELECT key, confidential, extra FROM groups WHERE key=?", (key,))
                if cur_row is None:
                    return None
                effective_conf = new_conf if new_conf is not None else int(cur_row.get("confidential") or 0)
                if req_export_safe == 1 and effective_conf == 1:
                    raise ValueError(f"涉密群严禁开启出口授权（export_safe）：{key}")
                # 用户手动重新开启白名单时，自动清除旧的 stale_archived 归档标记与永久失败计数
                if fields.get("whitelisted") is True:
                    cur_extra = jload(cur_row.get("extra"), {})
                    if isinstance(cur_extra, dict) and (cur_extra.get("stale_archived") or cur_extra.get("permanent_fail_count")):
                        cur_extra.pop("stale_archived", None)
                        cur_extra.pop("stale_archived_at", None)
                        cur_extra.pop("stale_reason", None)
                        cur_extra["permanent_fail_count"] = 0
                        sets.insert(-1, "extra=?")
                        params.insert(-2, jdump(cur_extra))
                self.db.execute(f"UPDATE groups SET {', '.join(sets)} WHERE key=?", params)
                # 涉密级联：切换群密级时同事务刷新 messages / link_mentions / message_media_map，0→1 强制清零 export_safe
                if new_conf is not None:
                    self._cascade_group_confidential_in_tx(key, new_conf)
            if new_conf == 1 or req_export_safe == 0 or "alias" in fields:
                self.sync_local_manifest_if_exists()
        return self.get_group(key)

    def bulk_whitelist(self, keys: list[str], whitelisted: bool) -> int:
        n = 0
        ts = self.now_iso()
        with self.db.tx():
            if whitelisted:
                # 批量重新开启白名单时，同步清除 stale_archived 与永久失败计数，避免被 whitelisted_groups() 永久过滤死锁
                for key in keys:
                    row = self.db.query_one("SELECT key, extra FROM groups WHERE key=?", (key,))
                    if row is None:
                        continue
                    extra = jload(row.get("extra"), {})
                    if not isinstance(extra, dict):
                        extra = {}
                    extra.pop("stale_archived", None)
                    extra.pop("stale_archived_at", None)
                    extra.pop("stale_reason", None)
                    extra["permanent_fail_count"] = 0
                    cur = self.db.execute(
                        "UPDATE groups SET whitelisted=1, extra=?, updated_at=? WHERE key=?",
                        (jdump(extra), ts, key),
                    )
                    n += cur.rowcount
            else:
                for part in chunked(list(keys)):
                    cur = self.db.execute(f"UPDATE groups SET whitelisted=?, updated_at=? WHERE key IN ({placeholders(len(part))})",
                                          [0, ts, *part])
                    n += cur.rowcount
        return n

    def whitelisted_groups(self, *, platforms: list[str] | None = None, keys: list[str] | None = None,
                           is_demo: bool | None = None, confidential: bool | None = None,
                           include_stale: bool = False) -> list[dict[str, Any]]:
        rows, _ = self.list_groups(whitelisted=True, is_demo=is_demo, confidential=confidential)
        if not include_stale:
            rows = [r for r in rows if not r.get("stale_archived")]
        if platforms:
            rows = [r for r in rows if r["platform"] in platforms]
        if keys:
            ks = set(keys)
            rows = [r for r in rows if r["key"] in ks]
        return rows

    def record_group_permanent_failure(self, key: str, error: str, *, threshold: int = 2) -> dict[str, Any]:
        """记录群的永久不可访问错误（如已退群/无权限/群已解散）；连续达到 threshold 次自动标 stale_archived 并移出活跃采集。"""
        ts = self.now_iso()
        limit = max(1, int(threshold))
        with self.db.tx():
            row = self.db.query_one("SELECT key, whitelisted, extra FROM groups WHERE key=?", (key,))
            if row is None:
                return {"found": False, "count": 0, "archived": False, "group": None}
            extra = jload(row.get("extra"), {})
            if not isinstance(extra, dict):
                extra = {}
            count = int(extra.get("permanent_fail_count") or 0) + 1
            extra["permanent_fail_count"] = count
            extra["last_perm_error"] = str(error or "")[:240]
            extra["last_perm_error_at"] = ts
            archived = count >= limit
            if archived:
                extra["stale_archived"] = True
                extra["stale_archived_at"] = ts
                extra["stale_reason"] = str(error or "permanent_inaccessible")[:240]
                self.db.execute(
                    "UPDATE groups SET whitelisted=0, extra=?, updated_at=? WHERE key=?",
                    (jdump(extra), ts, key),
                )
            else:
                self.db.execute(
                    "UPDATE groups SET extra=?, updated_at=? WHERE key=?",
                    (jdump(extra), ts, key),
                )
        return {"found": True, "count": count, "archived": archived, "group": self.get_group(key)}

    def reset_group_permanent_failure(self, key: str) -> None:
        """群采集恢复成功时，清零历史永久失败计数。"""
        row = self.db.query_one("SELECT extra FROM groups WHERE key=?", (key,))
        if row is None:
            return
        extra = jload(row.get("extra"), {})
        if not isinstance(extra, dict):
            return
        if extra.get("permanent_fail_count") or extra.get("last_perm_error"):
            extra["permanent_fail_count"] = 0
            extra.pop("last_perm_error", None)
            extra.pop("last_perm_error_at", None)
            self.db.execute("UPDATE groups SET extra=?, updated_at=? WHERE key=?", (jdump(extra), self.now_iso(), key))

    def archive_stale_groups(self, keys: list[str], *, reason: str = "permanent_inaccessible") -> int:
        """批量将永久失效的旧群归档为 stale_archived 并移出活跃白名单（不删除历史消息）。"""
        ts = self.now_iso()
        n = 0
        with self.db.tx():
            for key in dict.fromkeys(keys):
                row = self.db.query_one("SELECT extra FROM groups WHERE key=?", (key,))
                if row is None:
                    continue
                extra = jload(row.get("extra"), {})
                if not isinstance(extra, dict):
                    extra = {}
                extra["stale_archived"] = True
                extra["stale_archived_at"] = ts
                extra["stale_reason"] = str(reason or "permanent_inaccessible")[:240]
                extra["permanent_fail_count"] = max(2, int(extra.get("permanent_fail_count") or 0))
                cur = self.db.execute(
                    "UPDATE groups SET whitelisted=0, extra=?, updated_at=? WHERE key=?",
                    (jdump(extra), ts, key),
                )
                n += cur.rowcount
        return n

    def list_stale_groups(self, *, platform: str | None = None) -> list[dict[str, Any]]:
        rows, _ = self.list_groups(platform=platform, is_demo=False)
        return [r for r in rows if r.get("stale_archived") or int(r.get("permanent_fail_count") or 0) > 0]

    def group_activity(self, keys: list[str], end: datetime) -> dict[str, dict[str, int]]:
        """每个群在 end 之前 24 小时和 7 天的消息数。"""
        out: dict[str, dict[str, int]] = {k: {"m24": 0, "m7d": 0} for k in keys}
        if not keys:
            return out
        e = epoch(end)
        s24, s7 = epoch(end - timedelta(hours=24)), epoch(end - timedelta(days=7))
        for part in chunked(list(keys)):
            rows = self.db.query(
                f"SELECT group_key, SUM(CASE WHEN ts>=? THEN 1 ELSE 0 END) AS m24, COUNT(*) AS m7d FROM messages "
                f"WHERE group_key IN ({placeholders(len(part))}) AND ts>=? AND ts<? GROUP BY group_key",
                [s24, *part, s7, e])
            for r in rows:
                out[r["group_key"]] = {"m24": int(r["m24"] or 0), "m7d": int(r["m7d"] or 0)}
        return out

    def touch_group_collected(self, key: str, at_iso: str) -> None:
        self.db.execute("UPDATE groups SET last_collect_at=? WHERE key=?", (at_iso, key))

    def delete_demo_groups(self) -> int:
        with self.db.tx():
            demo_link_ids = [
                int(r["link_id"])
                for r in self.db.query(
                    "SELECT DISTINCT link_id FROM link_mentions WHERE group_key IN (SELECT key FROM groups WHERE is_demo=1)"
                )
            ]
            self.db.execute("DELETE FROM link_mentions WHERE group_key IN (SELECT key FROM groups WHERE is_demo=1)")
            self.db.execute("DELETE FROM message_media_map WHERE group_key IN (SELECT key FROM groups WHERE is_demo=1)")
            for part in chunked(demo_link_ids):
                self.db.execute(
                    f"DELETE FROM extracted_links WHERE id IN ({placeholders(len(part))}) "
                    "AND NOT EXISTS (SELECT 1 FROM link_mentions lm WHERE lm.link_id = extracted_links.id)",
                    list(part),
                )
            self.db.execute("DELETE FROM messages WHERE group_key IN (SELECT key FROM groups WHERE is_demo=1)")
            deleted = self.db.execute("DELETE FROM groups WHERE is_demo=1").rowcount
        if deleted:
            self.sync_local_manifest_if_exists()
        return deleted
