"""链接金库（extracted_links / link_mentions / message_media_map）存储层与实时 NDA 双闸。

安全铁律：
- 严禁依赖容易漂移的冗余布尔列判定导出权限！
- 所有公开浏览强制实时过滤 ``NOT EXISTS`` 涉密关联；
- 所有导出/外发查询强制实时联表双闸（``EXISTS(export_safe=1 & confidential=0) AND NOT EXISTS(confidential=1)``）。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import timedelta
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit

from bureau.core.store.base import chunked, jdump, jload, placeholders
from bureau.core.timeutil import iso, now

VALID_HANDLED_STATES = frozenset({"new", "exported", "ignored"})
_PASSCODE_CONF_RANK = {"none": 0, "inferred": 1, "explicit": 2}
_RISK_RANK = {"none": 0, "warn": 1, "blocked": 2}

SITE_KINDS: tuple[str, ...] = (
    "pan_search",
    "tool_site",
    "tech_site",
    "tg_channel",
    "doc",
    "video",
    "short",
    "web",
    "other",
)

DEFAULT_HIGH_RISK_GROUP_KEYWORDS: tuple[str, ...] = (
    "VIP",
    "付费",
    "签约",
    "训练营",
    "内部",
    "星球",
    "私密",
    "保密",
    "机密",
    "NDA",
    "会员",
    "内训",
    "核心群",
    "高管",
    "法务",
    "财务",
    "闭门",
)

_PLACEHOLDER_TITLE_RE = re.compile(
    r"^(?:网盘|夸克网盘|百度网盘|UC\s*网盘|迅雷云盘|阿里云盘|移动云盘|123\s*云盘|蓝奏云|蓝奏云优享|"
    r"天翼云盘|115\s*网盘|光鸭云盘|悟空网盘|PikPak|其他网盘|公众号文章|GitHub|X|链接|未命名|分享|网页|"
    r"quark|baidu|uc|xunlei|aliyun|caiyun|google_drive|123pan|lanzou|tianyi|115|guangya|wukong|pikpak|other_netdisk)"
    r"(?:\s*(?:口令)?(?:分享|链接|资源))?$",
    re.I,
)

def _not_confidential_sql(alias: str = "l") -> str:
    """实时 NDA 涉密一票否决（含 30 天消息清理后 message_id IS NULL 仍保留 group_key 与 confidential 的记录）。"""
    return (
        "NOT EXISTS ("
        "SELECT 1 FROM link_mentions lm "
        "LEFT JOIN groups g ON g.key = lm.group_key "
        f"WHERE lm.link_id = {alias}.id "
        "AND (lm.confidential = 1 OR COALESCE(g.confidential, 0) = 1)"
        ")"
    )


NOT_CONFIDENTIAL_SQL = _not_confidential_sql("l")

# 实时 NDA 出口双闸 SQL：必须至少存在一条显式开启 export_safe=1 的公开群 mention（或用户显式手动粘贴的公开记录），且绝无任何涉密 mention/群
EXPORTABLE_SQL = (
    "("
    "EXISTS ("
    "SELECT 1 FROM link_mentions lm "
    "JOIN groups g ON g.key = lm.group_key "
    "WHERE lm.link_id = l.id "
    "AND lm.confidential = 0 "
    "AND g.confidential = 0 "
    "AND g.export_safe = 1"
    ") OR EXISTS ("
    "SELECT 1 FROM link_mentions lm "
    "WHERE lm.link_id = l.id "
    "AND lm.source_field = 'manual_paste' "
    "AND lm.group_key = '' "
    "AND lm.confidential = 0"
    ")"
    ") AND " + NOT_CONFIDENTIAL_SQL
)

_GENERIC_KINDS = frozenset({"", "other", "web", "manual_lead"})


def url_hash(norm_url: str) -> str:
    """对已规范化且严格保留大小写的 URL 生成 SHA-256 哈希。"""
    return hashlib.sha256((norm_url or "").encode("utf-8")).hexdigest()


def _extract_host(url: str) -> str:
    try:
        return (urlsplit(url or "").hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _is_placeholder_title(title: str, host: str = "", norm_url: str = "") -> bool:
    t = (title or "").strip()
    if not t:
        return True
    if _PLACEHOLDER_TITLE_RE.match(t):
        return True
    tl = t.lower().rstrip("/")
    if host and tl == host.lower().rstrip("/"):
        return True
    if norm_url and tl == norm_url.strip().lower().rstrip("/"):
        return True
    return False


def _pick_better_title(existing: str, incoming: str, *, host: str = "", norm_url: str = "") -> str:
    old = (existing or "").strip()
    new = (incoming or "").strip()
    if not new:
        return old
    if not old:
        return new
    old_ph = _is_placeholder_title(old, host, norm_url)
    new_ph = _is_placeholder_title(new, host, norm_url)
    if old_ph and not new_ph:
        return new
    if not old_ph and new_ph:
        return old
    return old


def _pick_better_kind(existing: str, incoming: str) -> str:
    old = (existing or "web").strip()
    new = (incoming or "").strip()
    if not new:
        return old
    if old in _GENERIC_KINDS and new not in _GENERIC_KINDS:
        return new
    return old


def _merge_passcode(
    old_code: str | None,
    old_conf: str,
    new_code: str | None,
    new_conf: str,
) -> tuple[str | None, str]:
    oc = (old_code or "").strip() or None
    nc = (new_code or "").strip() or None
    o_conf = old_conf if old_conf in _PASSCODE_CONF_RANK else ("explicit" if oc else "none")
    n_conf = new_conf if new_conf in _PASSCODE_CONF_RANK else ("explicit" if nc else "none")
    if not nc:
        return oc, o_conf if oc else "none"
    if not oc:
        return nc, n_conf if n_conf != "none" else "explicit"
    if _PASSCODE_CONF_RANK[n_conf] > _PASSCODE_CONF_RANK[o_conf]:
        return nc, n_conf
    return oc, o_conf


def _merge_risk(old_risk: str, new_risk: str) -> str:
    o = old_risk if old_risk in _RISK_RANK else "none"
    n = new_risk if new_risk in _RISK_RANK else "none"
    return n if _RISK_RANK[n] > _RISK_RANK[o] else o


def _merge_tracks(old_tracks: list[str], new_tracks: Iterable[str] | None) -> list[str]:
    out = [str(x).strip() for x in (old_tracks or []) if str(x).strip()]
    seen = set(out)
    for item in new_tracks or []:
        s = str(item).strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _decode_link_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    meta = jload(out.get("meta_json"), {})
    if not isinstance(meta, dict):
        meta = {}
    tracks = jload(out.get("biz_tracks"), [])
    if not isinstance(tracks, list):
        tracks = []
    ext_sync = jload(out.get("external_sync_json"), {})
    if not isinstance(ext_sync, dict):
        ext_sync = {}
    out["meta"] = meta
    out["biz_tracks"] = [str(x) for x in tracks if str(x).strip()]
    out["external_sync"] = ext_sync
    out["mention_count"] = int(out.get("mention_count") or 0)
    out["hop_depth"] = int(out.get("hop_depth") or 0)
    out["enrich_tier"] = int(out.get("enrich_tier") or 0)
    out["retry_count"] = int(out.get("retry_count") or 0)
    out["stars"] = meta.get("stars")
    out["language"] = meta.get("language")
    return out


def _kind_filter_sql(kind: str | None, *, include_noise: bool) -> tuple[str, list[Any]]:
    k = (kind or "").strip().lower()
    if not k or k == "all":
        if include_noise:
            return "", []
        return "l.kind <> 'noise'", []
    if k == "sites":
        return f"l.kind IN ({placeholders(len(SITE_KINDS))})", list(SITE_KINDS)
    if k == "x_and_wechat":
        return "l.kind IN ('x', 'wechat_article')", []
    if k == "lead_and_noise":
        return "l.kind IN ('manual_lead', 'noise')", []
    return "l.kind = ?", [k]


def _match_high_risk_keywords(name: str, alias: str | None, keywords: Iterable[str]) -> list[str]:
    haystack = f"{name or ''} {alias or ''}".lower()
    matched: list[str] = []
    seen: set[str] = set()
    for kw in keywords:
        raw = str(kw or "").strip()
        low = raw.lower()
        if raw and low not in seen and low in haystack:
            seen.add(low)
            matched.append(raw)
    return matched


class LinkStore:
    """`store.links` 命名空间视图，委托给底层 `Store`（`LinkMixin`）。"""

    def __init__(self, store: Any) -> None:
        self._store = store

    def upsert_extracted_link(self, *args: Any, **kwargs: Any) -> tuple[int, bool]:
        return self._store.upsert_extracted_link(*args, **kwargs)

    def upsert_link_mention(self, *args: Any, **kwargs: Any) -> tuple[int, bool]:
        return self._store.upsert_link_mention(*args, **kwargs)

    def get_link(self, *args: Any, **kwargs: Any) -> dict[str, Any] | None:
        return self._store.get_link(*args, **kwargs)

    def get_link_by_hash(self, *args: Any, **kwargs: Any) -> dict[str, Any] | None:
        return self._store.get_link_by_hash(*args, **kwargs)

    def get_link_mentions(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return self._store.get_link_mentions(*args, **kwargs)

    def get_child_links(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return self._store.get_child_links(*args, **kwargs)

    def query_links(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._store.query_links(*args, **kwargs)

    def get_today_gold(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._store.get_today_gold(*args, **kwargs)

    def set_handled_state(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._store.set_handled_state(*args, **kwargs)

    def bulk_set_handled_state(self, *args: Any, **kwargs: Any) -> int:
        return self._store.bulk_set_handled_state(*args, **kwargs)

    def set_group_export_safe(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._store.set_group_export_safe(*args, **kwargs)

    def list_export_safe_groups(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return self._store.list_export_safe_groups(*args, **kwargs)

    def get_export_group_stats(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._store.get_export_group_stats(*args, **kwargs)

    def get_link_stats(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._store.get_link_stats(*args, **kwargs)

    def get_exportable_links(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return self._store.get_exportable_links(*args, **kwargs)

    def sync_local_manifest_if_exists(self, *args: Any, **kwargs: Any) -> bool:
        return self._store.sync_local_manifest_if_exists(*args, **kwargs)

    def upsert_media_map(self, *args: Any, **kwargs: Any) -> int:
        return self._store.upsert_media_map(*args, **kwargs)

    def list_unscanned_public_media(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return self._store.list_unscanned_public_media(*args, **kwargs)

    def mark_media_scanned(self, *args: Any, **kwargs: Any) -> None:
        return self._store.mark_media_scanned(*args, **kwargs)


class LinkMixin:
    """链接金库与媒体安全归属存储 Mixin（混入 Store，并暴露 `store.links`）。"""

    db: Any
    now_iso: Any
    tz: str

    @property
    def links(self) -> LinkStore:
        cached = getattr(self, "_link_store", None)
        if cached is None:
            cached = LinkStore(self)
            self._link_store = cached
        return cached

    # ---------------- 写入与合并 ----------------

    def upsert_extracted_link(
        self,
        norm_url: str,
        *,
        raw_url: str = "",
        final_url: str | None = None,
        host: str = "",
        kind: str = "web",
        sub_kind: str | None = None,
        provider: str | None = None,
        passcode: str | None = None,
        passcode_confidence: str = "none",
        share_token: str | None = None,
        parent_link_id: int | None = None,
        hop_depth: int = 0,
        title: str = "",
        summary_cn: str = "",
        meta: dict[str, Any] | None = None,
        license_spdx: str | None = None,
        license_grade: str = "unknown",
        release_readiness: str = "unknown",
        commercial_fit: str = "unknown",
        risk_flag: str = "none",
        biz_tracks: Iterable[str] | None = None,
        external_sync: dict[str, Any] | None = None,
        enrich_status: str | None = None,
        enrich_tier: int | None = None,
        seen_at: str | None = None,
        norm_url_hash: str | None = None,
    ) -> tuple[int, bool]:
        """按 norm_url_hash 幂等写入或安全合并链接资产，返回 (link_id, created)。"""
        nurl = (norm_url or "").strip()
        if not nurl:
            raise ValueError("norm_url 不能为空")
        nhash = (norm_url_hash or "").strip() or url_hash(nurl)
        raw_first = (raw_url or nurl).strip()
        resolved_host = (host or _extract_host(nurl)).strip().lower()
        ts = (seen_at or "").strip() or self.now_iso()
        in_code = (passcode or "").strip() or None
        in_conf = passcode_confidence if passcode_confidence in _PASSCODE_CONF_RANK else ("explicit" if in_code else "none")
        if not in_code:
            in_conf = "none"
        in_token = (share_token or "").strip() or None
        in_meta = dict(meta or {})
        in_tracks = _merge_tracks([], biz_tracks)
        in_ext = dict(external_sync or {})
        in_risk = risk_flag if risk_flag in _RISK_RANK else "none"
        in_enrich = (enrich_status or "pending").strip() or "pending"
        in_tier = int(enrich_tier or 0)

        with self.db.tx():
            existing = self.db.query_one("SELECT * FROM extracted_links WHERE norm_url_hash=?", (nhash,))
            if existing is None:
                cur = self.db.execute(
                    "INSERT INTO extracted_links("
                    "norm_url_hash, norm_url, raw_url_first, final_url, host, kind, sub_kind, provider, "
                    "passcode, passcode_confidence, share_token, parent_link_id, hop_depth, "
                    "title, summary_cn, meta_json, license_spdx, license_grade, release_readiness, "
                    "commercial_fit, risk_flag, biz_tracks, external_sync_json, "
                    "enrich_status, enrich_tier, retry_count, next_retry_at, handled_state, "
                    "mention_count, first_seen_at, last_seen_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,NULL,'new',0,?,?)",
                    (
                        nhash,
                        nurl,
                        raw_first,
                        (final_url or "").strip() or None,
                        resolved_host,
                        (kind or "web").strip(),
                        (sub_kind or "").strip() or None,
                        (provider or "").strip() or None,
                        in_code,
                        in_conf,
                        in_token,
                        parent_link_id,
                        max(0, int(hop_depth or 0)),
                        (title or "").strip(),
                        (summary_cn or "").strip(),
                        jdump(in_meta),
                        (license_spdx or "").strip() or None,
                        (license_grade or "unknown").strip(),
                        (release_readiness or "unknown").strip(),
                        (commercial_fit or "unknown").strip(),
                        in_risk,
                        jdump(in_tracks),
                        jdump(in_ext),
                        in_enrich,
                        in_tier,
                        ts,
                        ts,
                    ),
                )
                return int(cur.lastrowid), True

            link_id = int(existing["id"])
            merged_kind = _pick_better_kind(existing.get("kind") or "web", kind)
            merged_sub = existing.get("sub_kind") or ((sub_kind or "").strip() or None)
            if merged_kind != existing.get("kind") and sub_kind:
                merged_sub = sub_kind.strip() or merged_sub
            merged_provider = existing.get("provider") or ((provider or "").strip() or None)
            merged_code, merged_pconf = _merge_passcode(
                existing.get("passcode"),
                str(existing.get("passcode_confidence") or "none"),
                in_code,
                in_conf,
            )
            merged_token = existing.get("share_token") or in_token
            merged_final = existing.get("final_url") or ((final_url or "").strip() or None)
            merged_parent = existing.get("parent_link_id") if existing.get("parent_link_id") is not None else parent_link_id
            merged_hop = int(existing.get("hop_depth") or 0)
            if existing.get("parent_link_id") is None and parent_link_id is not None:
                merged_hop = max(merged_hop, max(0, int(hop_depth or 0)))

            merged_title = _pick_better_title(
                str(existing.get("title") or ""),
                title,
                host=existing.get("host") or resolved_host,
                norm_url=nurl,
            )
            merged_summary = str(existing.get("summary_cn") or "").strip() or (summary_cn or "").strip()

            old_meta = jload(existing.get("meta_json"), {})
            if not isinstance(old_meta, dict):
                old_meta = {}
            merged_meta = {**old_meta, **{k: v for k, v in in_meta.items() if v is not None and v != ""}}

            old_tracks = jload(existing.get("biz_tracks"), [])
            if not isinstance(old_tracks, list):
                old_tracks = []
            merged_tracks = _merge_tracks(old_tracks, in_tracks)

            old_ext = jload(existing.get("external_sync_json"), {})
            if not isinstance(old_ext, dict):
                old_ext = {}
            merged_ext = {**old_ext, **in_ext}

            merged_spdx = existing.get("license_spdx") or ((license_spdx or "").strip() or None)
            merged_lgrade = str(existing.get("license_grade") or "unknown")
            if merged_lgrade == "unknown" and license_grade and license_grade != "unknown":
                merged_lgrade = license_grade
            merged_ready = str(existing.get("release_readiness") or "unknown")
            if merged_ready == "unknown" and release_readiness and release_readiness != "unknown":
                merged_ready = release_readiness
            merged_cfit = str(existing.get("commercial_fit") or "unknown")
            if merged_cfit == "unknown" and commercial_fit and commercial_fit != "unknown":
                merged_cfit = commercial_fit

            merged_risk = _merge_risk(str(existing.get("risk_flag") or "none"), in_risk)
            merged_enrich = str(existing.get("enrich_status") or "pending")
            if enrich_status and merged_enrich == "pending":
                merged_enrich = enrich_status
            merged_tier = max(int(existing.get("enrich_tier") or 0), in_tier)

            old_first = str(existing.get("first_seen_at") or ts)
            old_last = str(existing.get("last_seen_at") or ts)
            first_seen = min(old_first, ts) if (old_first and ts) else (old_first or ts)
            last_seen = max(old_last, ts) if (old_last and ts) else (old_last or ts)

            self.db.execute(
                "UPDATE extracted_links SET "
                "final_url=?, host=?, kind=?, sub_kind=?, provider=?, passcode=?, passcode_confidence=?, "
                "share_token=?, parent_link_id=?, hop_depth=?, title=?, summary_cn=?, meta_json=?, "
                "license_spdx=?, license_grade=?, release_readiness=?, commercial_fit=?, risk_flag=?, "
                "biz_tracks=?, external_sync_json=?, enrich_status=?, enrich_tier=?, "
                "first_seen_at=?, last_seen_at=? WHERE id=?",
                (
                    merged_final,
                    existing.get("host") or resolved_host,
                    merged_kind,
                    merged_sub,
                    merged_provider,
                    merged_code,
                    merged_pconf,
                    merged_token,
                    merged_parent,
                    merged_hop,
                    merged_title,
                    merged_summary,
                    jdump(merged_meta),
                    merged_spdx,
                    merged_lgrade,
                    merged_ready,
                    merged_cfit,
                    merged_risk,
                    jdump(merged_tracks),
                    jdump(merged_ext),
                    merged_enrich,
                    merged_tier,
                    first_seen,
                    last_seen,
                    link_id,
                ),
            )
            became_blocked = merged_risk == "blocked" and str(existing.get("risk_flag") or "none") != "blocked"
        if became_blocked:
            self.sync_local_manifest_if_exists()
        return link_id, False

    def upsert_link_mention(
        self,
        link_id: int,
        *,
        message_id: int | None = None,
        group_key: str = "",
        group_name: str = "",
        platform: str = "",
        sender_masked: str = "",
        sent_at: str = "",
        source_field: str = "text",
        extract_code: str | None = None,
        share_token: str | None = None,
        context_snippet: str = "",
        confidential: int | bool = 0,
        passcode_confidence: str = "explicit",
    ) -> tuple[int, bool]:
        """幂等写入链接溯源记录，自动按群实时密级校准 confidential，并精确同步 mention_count。"""
        gkey = (group_key or "").strip()
        sfield = (source_field or "text").strip() or "text"
        sent = (sent_at or "").strip() or self.now_iso()
        ecode = (extract_code or "").strip() or None
        stoken = (share_token or "").strip() or None
        snippet = (context_snippet or "").strip()
        cval = 1 if int(bool(confidential)) else 0

        result_mid: int
        result_created: bool
        tainted_conf = False
        with self.db.tx():
            # 强校准：只要所属群当前为涉密群，mention 入库瞬间即刻拉升为 confidential=1
            if gkey:
                g_row = self.db.query_one(
                    "SELECT confidential, name, alias, platform FROM groups WHERE key=?",
                    (gkey,),
                )
                if g_row is not None:
                    if int(g_row.get("confidential") or 0) == 1:
                        cval = 1
                    if not group_name:
                        group_name = str(g_row.get("alias") or g_row.get("name") or "")
                    if not platform:
                        platform = str(g_row.get("platform") or "")

            existing: dict[str, Any] | None = None
            if message_id is not None:
                existing = self.db.query_one(
                    "SELECT id, extract_code, share_token, context_snippet, confidential "
                    "FROM link_mentions WHERE link_id=? AND message_id=? AND source_field=?",
                    (int(link_id), int(message_id), sfield),
                )
            else:
                existing = self.db.query_one(
                    "SELECT id, extract_code, share_token, context_snippet, confidential "
                    "FROM link_mentions WHERE link_id=? AND message_id IS NULL "
                    "AND group_key=? AND sent_at=? AND source_field=? AND context_snippet=?",
                    (int(link_id), gkey, sent, sfield, snippet),
                )
                if existing is None and (sfield.startswith("report:") or sfield.startswith("kb:")):
                    existing = self.db.query_one(
                        "SELECT id, extract_code, share_token, context_snippet, confidential "
                        "FROM link_mentions WHERE link_id=? AND message_id IS NULL "
                        "AND group_key=? AND sent_at=? AND source_field=?",
                        (int(link_id), gkey, sent, sfield),
                    )

            if existing is not None:
                mid = int(existing["id"])
                new_conf = max(int(existing.get("confidential") or 0), cval)
                new_code = existing.get("extract_code") or ecode
                new_token = existing.get("share_token") or stoken
                new_snip = existing.get("context_snippet") or snippet
                self.db.execute(
                    "UPDATE link_mentions SET extract_code=?, share_token=?, context_snippet=?, confidential=? WHERE id=?",
                    (new_code, new_token, new_snip, new_conf, mid),
                )
                if ecode or stoken:
                    self._sync_link_code_and_counts_in_tx(
                        int(link_id),
                        sent_at=sent,
                        passcode=ecode,
                        passcode_confidence=passcode_confidence,
                        share_token=stoken,
                    )
                result_mid, result_created = mid, False
                tainted_conf = new_conf == 1
            else:
                cur = self.db.execute(
                    "INSERT INTO link_mentions("
                    "link_id, message_id, group_key, group_name, platform, sender_masked, "
                    "sent_at, source_field, extract_code, share_token, context_snippet, confidential"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        int(link_id),
                        int(message_id) if message_id is not None else None,
                        gkey,
                        (group_name or "").strip(),
                        (platform or "").strip(),
                        (sender_masked or "").strip(),
                        sent,
                        sfield,
                        ecode,
                        stoken,
                        snippet,
                        cval,
                    ),
                )
                self._sync_link_code_and_counts_in_tx(
                    int(link_id),
                    sent_at=sent,
                    passcode=ecode,
                    passcode_confidence=passcode_confidence,
                    share_token=stoken,
                )
                result_mid, result_created = int(cur.lastrowid), True
                tainted_conf = cval == 1
        if tainted_conf:
            self.sync_local_manifest_if_exists()
        return result_mid, result_created

    def _sync_link_code_and_counts_in_tx(
        self,
        link_id: int,
        *,
        sent_at: str = "",
        passcode: str | None = None,
        passcode_confidence: str = "explicit",
        share_token: str | None = None,
    ) -> None:
        row = self.db.query_one(
            "SELECT passcode, passcode_confidence, share_token, first_seen_at, last_seen_at "
            "FROM extracted_links WHERE id=?",
            (link_id,),
        )
        if row is None:
            return
        cnt = int(self.db.scalar("SELECT COUNT(*) FROM link_mentions WHERE link_id=?", (link_id,), 0) or 0)
        m_code, m_conf = _merge_passcode(
            row.get("passcode"),
            str(row.get("passcode_confidence") or "none"),
            passcode,
            passcode_confidence,
        )
        m_token = row.get("share_token") or share_token
        first_seen = str(row.get("first_seen_at") or sent_at)
        last_seen = str(row.get("last_seen_at") or sent_at)
        if sent_at:
            first_seen = min(first_seen, sent_at) if first_seen else sent_at
            last_seen = max(last_seen, sent_at) if last_seen else sent_at
        self.db.execute(
            "UPDATE extracted_links SET mention_count=?, passcode=?, passcode_confidence=?, "
            "share_token=?, first_seen_at=?, last_seen_at=? WHERE id=?",
            (max(1, cnt), m_code, m_conf, m_token, first_seen, last_seen, link_id),
        )

    # ---------------- 内部聚合水合（无 N+1） ----------------

    def _hydrate_links(
        self,
        rows: list[dict[str, Any]],
        *,
        exportable_only_groups: bool = False,
    ) -> list[dict[str, Any]]:
        if not rows:
            return []
        items = [_decode_link_row(r) for r in rows]
        ids = [int(it["id"]) for it in items]

        # 1. 实时计算每条记录的 exportable 双闸状态
        exportable_ids: set[int] = set()
        for part in chunked(ids):
            erows = self.db.query(
                f"SELECT l.id FROM extracted_links l WHERE l.id IN ({placeholders(len(part))}) AND ({EXPORTABLE_SQL})",
                list(part),
            )
            exportable_ids.update(int(r["id"]) for r in erows)

        # 2. 批量查公开 mention 摘要（若为导出模式，仅允许露出 export_safe=1 授权群名或手动粘贴来源名）
        mentions_by_link: dict[int, list[dict[str, Any]]] = {lid: [] for lid in ids}
        for part in chunked(ids):
            if exportable_only_groups:
                mrows = self.db.query(
                    "SELECT lm.link_id, lm.group_key, "
                    "COALESCE(NULLIF(g.alias, ''), NULLIF(g.name, ''), lm.group_name) AS resolved_group_name, "
                    "lm.sender_masked, lm.sent_at, lm.context_snippet, lm.source_field "
                    "FROM link_mentions lm "
                    "LEFT JOIN groups g ON g.key = lm.group_key "
                    f"WHERE lm.link_id IN ({placeholders(len(part))}) "
                    "AND lm.confidential = 0 AND COALESCE(g.confidential, 0) = 0 "
                    "AND ((g.key IS NOT NULL AND g.export_safe = 1) OR (lm.source_field = 'manual_paste' AND lm.group_key = '')) "
                    "ORDER BY lm.sent_at DESC, lm.id DESC",
                    list(part),
                )
            else:
                mrows = self.db.query(
                    "SELECT lm.link_id, lm.group_key, "
                    "COALESCE(NULLIF(g.alias, ''), NULLIF(g.name, ''), lm.group_name) AS resolved_group_name, "
                    "COALESCE(g.export_safe, 0) AS group_export_safe, "
                    "lm.sender_masked, lm.sent_at, lm.context_snippet, lm.source_field "
                    "FROM link_mentions lm "
                    "LEFT JOIN groups g ON g.key = lm.group_key "
                    f"WHERE lm.link_id IN ({placeholders(len(part))}) "
                    "AND lm.confidential = 0 AND COALESCE(g.confidential, 0) = 0 "
                    "ORDER BY lm.sent_at DESC, lm.id DESC",
                    list(part),
                )
            for mr in mrows:
                mentions_by_link[int(mr["link_id"])].append(mr)

        # 3. 批量统计公开子链数（2-hop 总数与子网盘数，零 N+1）
        child_counts: dict[int, int] = {}
        child_netdisk_counts: dict[int, int] = {}
        for part in chunked(ids):
            crows = self.db.query(
                "SELECT l.parent_link_id AS pid, "
                "COUNT(*) AS cnt, "
                "SUM(CASE WHEN l.kind = 'netdisk' AND l.risk_flag <> 'blocked' THEN 1 ELSE 0 END) AS netdisk_cnt "
                "FROM extracted_links l "
                f"WHERE l.parent_link_id IN ({placeholders(len(part))}) AND ({NOT_CONFIDENTIAL_SQL}) "
                "GROUP BY l.parent_link_id",
                list(part),
            )
            for cr in crows:
                pid = int(cr["pid"])
                child_counts[pid] = int(cr["cnt"] or 0)
                child_netdisk_counts[pid] = int(cr["netdisk_cnt"] or 0)

        for it in items:
            lid = int(it["id"])
            mlist = mentions_by_link.get(lid, [])
            groups_seen: list[str] = []
            unauth_groups_seen: list[str] = []
            for m in mlist:
                gname = str(m.get("resolved_group_name") or "").strip()
                if gname and gname not in groups_seen:
                    groups_seen.append(gname)
                if not exportable_only_groups:
                    gkey = str(m.get("group_key") or "").strip()
                    sfield = str(m.get("source_field") or "").strip()
                    if gkey and sfield != "manual_paste" and int(m.get("group_export_safe") or 0) == 0:
                        uname = gname or gkey
                        if uname and uname not in unauth_groups_seen:
                            unauth_groups_seen.append(uname)
            exp_flag = lid in exportable_ids and it.get("risk_flag") != "blocked"
            it["exportable"] = exp_flag
            it["export_safe"] = exp_flag
            it["source_groups"] = groups_seen
            it["source_group"] = groups_seen[0] if groups_seen else ""
            it["source_group_name"] = it["source_group"]
            it["unauthorized_group_names"] = [] if exportable_only_groups else unauth_groups_seen
            it["latest_context"] = str(mlist[0].get("context_snippet") or "") if mlist else ""
            it["latest_sender"] = str(mlist[0].get("sender_masked") or "") if mlist else ""
            it["child_count"] = child_counts.get(lid, 0)
            it["child_netdisk_count"] = child_netdisk_counts.get(lid, 0)
        return items

    # ---------------- 读取与筛选 ----------------

    def get_link(self, link_id: int, *, public_only: bool = True) -> dict[str, Any] | None:
        where = ["l.id = ?"]
        if public_only:
            where.append(NOT_CONFIDENTIAL_SQL)
        row = self.db.query_one(
            f"SELECT l.* FROM extracted_links l WHERE {' AND '.join(where)}",
            (int(link_id),),
        )
        if row is None:
            return None
        return self._hydrate_links([row])[0]

    def get_link_by_hash(self, norm_url_hash: str, *, public_only: bool = True) -> dict[str, Any] | None:
        where = ["l.norm_url_hash = ?"]
        if public_only:
            where.append(NOT_CONFIDENTIAL_SQL)
        row = self.db.query_one(
            f"SELECT l.* FROM extracted_links l WHERE {' AND '.join(where)}",
            (norm_url_hash,),
        )
        if row is None:
            return None
        return self._hydrate_links([row])[0]

    def get_link_mentions(
        self,
        link_id: int,
        *,
        public_only: bool = True,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit or 50), 200))
        if public_only:
            # 若该链接沾染任意涉密 mention，整体返回空列表
            safe = self.db.scalar(
                f"SELECT 1 FROM extracted_links l WHERE l.id=? AND ({NOT_CONFIDENTIAL_SQL})",
                (int(link_id),),
            )
            if not safe:
                return []
            rows = self.db.query(
                "SELECT lm.*, COALESCE(NULLIF(g.alias, ''), NULLIF(g.name, ''), lm.group_name) AS resolved_group_name "
                "FROM link_mentions lm LEFT JOIN groups g ON g.key = lm.group_key "
                "WHERE lm.link_id=? AND lm.confidential=0 AND COALESCE(g.confidential, 0)=0 "
                "ORDER BY lm.sent_at DESC, lm.id DESC LIMIT ?",
                (int(link_id), lim),
            )
        else:
            rows = self.db.query(
                "SELECT lm.*, COALESCE(NULLIF(g.alias, ''), NULLIF(g.name, ''), lm.group_name) AS resolved_group_name "
                "FROM link_mentions lm LEFT JOIN groups g ON g.key = lm.group_key "
                "WHERE lm.link_id=? ORDER BY lm.sent_at DESC, lm.id DESC LIMIT ?",
                (int(link_id), lim),
            )
        for mr in rows:
            if mr.get("resolved_group_name"):
                mr["group_name"] = mr["resolved_group_name"]
        return rows

    def get_child_links(self, parent_link_id: int, *, public_only: bool = True) -> list[dict[str, Any]]:
        where = ["l.parent_link_id = ?"]
        if public_only:
            where.append(NOT_CONFIDENTIAL_SQL)
        rows = self.db.query(
            f"SELECT l.* FROM extracted_links l WHERE {' AND '.join(where)} ORDER BY l.mention_count DESC, l.id ASC",
            (int(parent_link_id),),
        )
        return self._hydrate_links(rows)

    def _build_common_filters(
        self,
        *,
        provider: str | None = None,
        track: str | None = None,
        license_grade: str | None = None,
        commercial_fit: str | None = None,
        exportable_only: bool = False,
        handled: str = "all",
        q: str | None = None,
        since_days: int | None = None,
        include_blocked: bool = False,
        public_only: bool = True,
    ) -> tuple[list[str], list[Any]]:
        where: list[str] = ["1=1"]
        params: list[Any] = []

        if exportable_only:
            where.append(EXPORTABLE_SQL)
        elif public_only:
            where.append(NOT_CONFIDENTIAL_SQL)

        if not include_blocked:
            where.append("l.risk_flag <> 'blocked'")

        if provider:
            where.append("LOWER(COALESCE(l.provider, '')) = ?")
            params.append(provider.strip().lower())

        if track:
            where.append("EXISTS (SELECT 1 FROM json_each(l.biz_tracks) WHERE value = ?)")
            params.append(track.strip())

        if license_grade:
            lg = license_grade.strip().lower()
            if lg in ("unknown", "pending_verify"):
                where.append("LOWER(COALESCE(l.license_grade, '')) IN ('unknown', 'pending_verify', '')")
            else:
                where.append("LOWER(COALESCE(l.license_grade, '')) = ?")
                params.append(lg)

        if commercial_fit:
            where.append("l.commercial_fit = ?")
            params.append(commercial_fit.strip().lower())

        h = (handled or "all").strip().lower()
        if h in VALID_HANDLED_STATES:
            where.append("l.handled_state = ?")
            params.append(h)
        elif h in ("handled", "archived"):
            where.append("l.handled_state IN ('exported', 'ignored')")
        elif h in ("unhandled", "active"):
            where.append("l.handled_state NOT IN ('exported', 'ignored')")

        if since_days is not None and int(since_days) > 0:
            cutoff = iso(now(self.tz) - timedelta(days=int(since_days)), self.tz) or ""
            where.append("l.last_seen_at >= ?")
            params.append(cutoff)

        kw = (q or "").strip()
        if kw:
            like = f"%{kw}%"
            where.append(
                "(l.title LIKE ? OR l.summary_cn LIKE ? OR l.norm_url LIKE ? OR l.host LIKE ? "
                "OR COALESCE(l.provider, '') LIKE ? OR COALESCE(l.passcode, '') LIKE ? "
                "OR EXISTS (SELECT 1 FROM link_mentions lmq LEFT JOIN groups gq ON gq.key = lmq.group_key "
                "WHERE lmq.link_id = l.id AND lmq.confidential = 0 AND COALESCE(gq.confidential, 0) = 0 "
                "AND (lmq.context_snippet LIKE ? OR COALESCE(NULLIF(gq.alias, ''), NULLIF(gq.name, ''), lmq.group_name) LIKE ?)))"
            )
            params.extend([like] * 8)

        return where, params

    def query_links(
        self,
        *,
        kind: str | None = None,
        provider: str | None = None,
        track: str | None = None,
        license_grade: str | None = None,
        exportable_only: bool = False,
        handled: str = "all",
        q: str | None = None,
        since_days: int | None = None,
        sort: str = "recent",
        limit: int = 50,
        offset: int = 0,
        include_noise: bool = False,
        include_blocked: bool = False,
        public_only: bool = True,
    ) -> dict[str, Any]:
        """分页查询链接金库，返回 `{items, total, counts}`，强制实时 NDA 隔离。"""
        lim = max(1, min(int(limit or 50), 500))
        off = max(0, int(offset or 0))

        base_where, base_params = self._build_common_filters(
            provider=provider,
            track=track,
            license_grade=license_grade,
            exportable_only=exportable_only,
            handled=handled,
            q=q,
            since_days=since_days,
            include_blocked=include_blocked,
            public_only=public_only,
        )

        # 分桶计数（同一安全与筛选基座下统计全部分类，供前端 Tab 徽标使用）
        base_cond = " AND ".join(base_where)
        count_rows = self.db.query(
            f"SELECT l.kind, COUNT(*) AS cnt FROM extracted_links l WHERE {base_cond} GROUP BY l.kind",
            base_params,
        )
        counts = {
            "all": 0,
            "netdisk": 0,
            "github": 0,
            "x": 0,
            "wechat_article": 0,
            "sites": 0,
            "manual_lead": 0,
            "noise": 0,
        }
        site_set = set(SITE_KINDS)
        for cr in count_rows:
            k_name = str(cr["kind"] or "web")
            c_val = int(cr["cnt"] or 0)
            if k_name == "noise":
                counts["noise"] += c_val
                continue
            counts["all"] += c_val
            if k_name in ("netdisk", "github", "x", "wechat_article", "manual_lead"):
                counts[k_name] += c_val
            elif k_name in site_set:
                counts["sites"] += c_val
            else:
                counts["sites"] += c_val

        list_where = list(base_where)
        list_params = list(base_params)
        ksql, kparams = _kind_filter_sql(kind, include_noise=include_noise)
        if ksql:
            list_where.append(ksql)
            list_params.extend(kparams)
        cond = " AND ".join(list_where)

        total = int(self.db.scalar(f"SELECT COUNT(*) FROM extracted_links l WHERE {cond}", list_params, 0) or 0)

        s = (sort or "recent").strip().lower()
        if s == "mentions":
            order_sql = "l.mention_count DESC, l.last_seen_at DESC, l.id DESC"
        elif s == "stars":
            order_sql = (
                "CAST(COALESCE(json_extract(l.meta_json, '$.stars'), 0) AS INTEGER) DESC, "
                "l.mention_count DESC, l.last_seen_at DESC, l.id DESC"
            )
        else:
            order_sql = "l.last_seen_at DESC, l.id DESC"

        rows = self.db.query(
            f"SELECT l.* FROM extracted_links l WHERE {cond} ORDER BY {order_sql} LIMIT ? OFFSET ?",
            [*list_params, lim, off],
        )
        items = self._hydrate_links(rows, exportable_only_groups=exportable_only)
        return {"items": items, "total": total, "counts": counts}

    def get_today_gold(
        self,
        *,
        days: int = 1,
        include_handled: bool = False,
    ) -> dict[str, Any]:
        """今日 5 分钟金矿视图（强制实时 NDA 隔离，默认排除已处理/忽略项）。"""
        cutoff = iso(now(self.tz) - timedelta(days=max(1, int(days or 1))), self.tz) or ""
        handled_sql = "" if include_handled else " AND l.handled_state NOT IN ('exported', 'ignored')"

        # 1. 今日公开网盘 Top10（今日优先，其次可导出/有提取码/热度高）
        nd_rows = self.db.query(
            "SELECT l.* FROM extracted_links l "
            f"WHERE l.kind = 'netdisk' AND l.risk_flag <> 'blocked' AND ({NOT_CONFIDENTIAL_SQL}){handled_sql} "
            f"ORDER BY (CASE WHEN l.last_seen_at >= ? THEN 1 ELSE 0 END) DESC, "
            f"(CASE WHEN ({EXPORTABLE_SQL}) THEN 1 ELSE 0 END) DESC, "
            "(CASE WHEN COALESCE(l.passcode, '') <> '' OR COALESCE(l.share_token, '') <> '' THEN 1 ELSE 0 END) DESC, "
            "l.mention_count DESC, l.last_seen_at DESC, l.id DESC LIMIT 10",
            (cutoff,),
        )

        # 2. 今日开源 GitHub Top5（绿灯优先，再看今日活跃与星数/热度）
        gh_rows = self.db.query(
            "SELECT l.* FROM extracted_links l "
            f"WHERE l.kind = 'github' AND l.risk_flag <> 'blocked' AND ({NOT_CONFIDENTIAL_SQL}){handled_sql} "
            "ORDER BY (CASE WHEN l.license_grade = 'green' THEN 2 WHEN l.license_grade = 'unknown' THEN 1 ELSE 0 END) DESC, "
            "(CASE WHEN l.last_seen_at >= ? THEN 1 ELSE 0 END) DESC, "
            "CAST(COALESCE(json_extract(l.meta_json, '$.stars'), 0) AS INTEGER) DESC, "
            "l.mention_count DESC, l.last_seen_at DESC, l.id DESC LIMIT 5",
            (cutoff,),
        )

        # 3. 今日精选干货与精品站 Top5（含 X / 公众号 / 搜盘站 / 工具站 / 技术站 / TG 频道 / 文档 / 网站）
        sa_kinds = ("wechat_article", "x", *SITE_KINDS)
        child_safe_sql = _not_confidential_sql("c")
        sa_rows = self.db.query(
            f"SELECT l.* FROM extracted_links l "
            f"WHERE l.kind IN ({placeholders(len(sa_kinds))}) AND l.risk_flag <> 'blocked' "
            f"AND ({NOT_CONFIDENTIAL_SQL}){handled_sql} "
            "ORDER BY (CASE WHEN l.last_seen_at >= ? THEN 1 ELSE 0 END) DESC, "
            f"(SELECT COUNT(*) FROM extracted_links c WHERE c.parent_link_id = l.id AND c.risk_flag <> 'blocked' AND ({child_safe_sql})) DESC, "
            "l.mention_count DESC, l.last_seen_at DESC, l.id DESC LIMIT 5",
            [*sa_kinds, cutoff],
        )

        # 4. 实时统计（全 Tab 统一授权群口径 + 兼容原网盘统计）
        gstats = self.get_export_group_stats()

        return {
            "netdisk_top10": self._hydrate_links(nd_rows),
            "github_top5": self._hydrate_links(gh_rows),
            "sites_and_articles_top5": self._hydrate_links(sa_rows),
            "stats": {
                "total_links": gstats["total_links"],
                "exportable_links": gstats["exportable_links"],
                "public_netdisk": gstats["public_netdisk"],
                "exportable_netdisk": gstats["exportable_netdisk"],
                "unauthorized_netdisk_groups": gstats["unauthorized_netdisk_groups"],
                "authorized_groups_count": gstats["authorized_groups_count"],
                "unauthorized_groups_count": gstats["unauthorized_groups_count"],
                "total_public_groups": gstats["total_public_groups"],
            },
        }

    def get_export_group_stats(self, *, include_demo: bool = False) -> dict[str, Any]:
        """全 Tab 统一实时统计：覆盖含任意分类链接的群授权状态与全量可导出链接数。"""
        demo_sql = "" if include_demo else " AND g.is_demo = 0"
        total_links = int(
            self.db.scalar(
                f"SELECT COUNT(*) FROM extracted_links l "
                f"WHERE l.kind <> 'noise' AND l.risk_flag <> 'blocked' AND ({NOT_CONFIDENTIAL_SQL})",
                (),
                0,
            )
            or 0
        )
        exportable_links = int(
            self.db.scalar(
                f"SELECT COUNT(*) FROM extracted_links l "
                f"WHERE l.kind <> 'noise' AND l.risk_flag <> 'blocked' AND ({EXPORTABLE_SQL})",
                (),
                0,
            )
            or 0
        )
        public_netdisk = int(
            self.db.scalar(
                f"SELECT COUNT(*) FROM extracted_links l "
                f"WHERE l.kind = 'netdisk' AND l.risk_flag <> 'blocked' AND ({NOT_CONFIDENTIAL_SQL})",
                (),
                0,
            )
            or 0
        )
        exportable_netdisk = int(
            self.db.scalar(
                f"SELECT COUNT(*) FROM extracted_links l "
                f"WHERE l.kind = 'netdisk' AND l.risk_flag <> 'blocked' AND ({EXPORTABLE_SQL})",
                (),
                0,
            )
            or 0
        )
        total_public_groups = int(
            self.db.scalar(
                f"SELECT COUNT(*) FROM groups g WHERE g.whitelisted = 1{demo_sql} AND g.confidential = 0",
                (),
                0,
            )
            or 0
        )
        authorized_groups_count = int(
            self.db.scalar(
                f"SELECT COUNT(*) FROM groups g WHERE g.whitelisted = 1{demo_sql} AND g.confidential = 0 AND g.export_safe = 1",
                (),
                0,
            )
            or 0
        )
        unauthorized_groups_count = int(
            self.db.scalar(
                "SELECT COUNT(DISTINCT g.key) "
                "FROM groups g "
                "JOIN link_mentions lm ON lm.group_key = g.key "
                "JOIN extracted_links l ON l.id = lm.link_id "
                f"WHERE g.whitelisted = 1{demo_sql} "
                "AND g.confidential = 0 AND g.export_safe = 0 "
                "AND lm.confidential = 0 AND l.kind <> 'noise' AND l.risk_flag <> 'blocked' "
                f"AND ({NOT_CONFIDENTIAL_SQL})",
                (),
                0,
            )
            or 0
        )
        link_groups_total = int(
            self.db.scalar(
                "SELECT COUNT(DISTINCT g.key) "
                "FROM groups g "
                "JOIN link_mentions lm ON lm.group_key = g.key "
                "JOIN extracted_links l ON l.id = lm.link_id "
                f"WHERE g.whitelisted = 1{demo_sql} "
                "AND g.confidential = 0 "
                "AND lm.confidential = 0 AND l.kind <> 'noise' AND l.risk_flag <> 'blocked' "
                f"AND ({NOT_CONFIDENTIAL_SQL})",
                (),
                0,
            )
            or 0
        )
        unauthorized_netdisk_groups = int(
            self.db.scalar(
                "SELECT COUNT(DISTINCT g.key) "
                "FROM groups g "
                "JOIN link_mentions lm ON lm.group_key = g.key "
                "JOIN extracted_links l ON l.id = lm.link_id "
                f"WHERE g.whitelisted = 1{demo_sql} "
                "AND g.confidential = 0 AND g.export_safe = 0 "
                "AND lm.confidential = 0 AND l.kind = 'netdisk' AND l.risk_flag <> 'blocked' "
                f"AND ({NOT_CONFIDENTIAL_SQL})",
                (),
                0,
            )
            or 0
        )
        return {
            "total_links": total_links,
            "exportable_links": exportable_links,
            "public_netdisk": public_netdisk,
            "exportable_netdisk": exportable_netdisk,
            "total_public_groups": total_public_groups,
            "link_groups_total": link_groups_total,
            "authorized_groups_count": authorized_groups_count,
            "unauthorized_groups_count": unauthorized_groups_count,
            "unauthorized_netdisk_groups": unauthorized_netdisk_groups,
        }

    def get_link_stats(self, *, include_demo: bool = False) -> dict[str, Any]:
        """全量公开链接分类统计 + 全 Tab 统一未授权群统计（严守实时 NDA 隔离）。"""
        gstats = self.get_export_group_stats(include_demo=include_demo)
        count_rows = self.db.query(
            f"SELECT l.kind, COUNT(*) AS cnt FROM extracted_links l "
            f"WHERE l.risk_flag <> 'blocked' AND ({NOT_CONFIDENTIAL_SQL}) GROUP BY l.kind"
        )
        counts = {
            "all": 0,
            "netdisk": 0,
            "github": 0,
            "x": 0,
            "wechat_article": 0,
            "sites": 0,
            "manual_lead": 0,
            "noise": 0,
        }
        site_set = set(SITE_KINDS)
        for cr in count_rows:
            k_name = str(cr["kind"] or "web")
            c_val = int(cr["cnt"] or 0)
            if k_name == "noise":
                counts["noise"] += c_val
                continue
            counts["all"] += c_val
            if k_name in ("netdisk", "github", "x", "wechat_article", "manual_lead"):
                counts[k_name] += c_val
            elif k_name in site_set:
                counts["sites"] += c_val
            else:
                counts["sites"] += c_val
        return {**gstats, "counts": counts}

    # ---------------- 状态与 NDA 出口管理 ----------------

    def set_handled_state(self, link_id: int, state: str, *, public_only: bool = True) -> dict[str, Any]:
        s = (state or "").strip().lower()
        if s not in VALID_HANDLED_STATES:
            raise ValueError(f"非法的处理状态：{state!r}，仅支持 new / exported / ignored")
        nda_cond = f" AND ({_not_confidential_sql('extracted_links')})" if public_only else ""
        with self.db.tx():
            cur = self.db.execute(
                f"UPDATE extracted_links SET handled_state=? WHERE id=?{nda_cond}",
                (s, int(link_id)),
            )
            if cur.rowcount == 0:
                raise KeyError(f"链接不存在或受 NDA 隔离保护：{link_id}")
        row = self.get_link(int(link_id), public_only=public_only)
        if row is None:
            raise KeyError(f"链接不存在或受 NDA 隔离保护：{link_id}")
        return row

    def bulk_set_handled_state(self, link_ids: Iterable[int], state: str, *, public_only: bool = True) -> int:
        s = (state or "").strip().lower()
        if s not in VALID_HANDLED_STATES:
            raise ValueError(f"非法的处理状态：{state!r}，仅支持 new / exported / ignored")
        ids = sorted({int(x) for x in link_ids})
        if not ids:
            return 0
        nda_cond = f" AND ({_not_confidential_sql('extracted_links')})" if public_only else ""
        updated = 0
        with self.db.tx():
            for part in chunked(ids):
                cur = self.db.execute(
                    f"UPDATE extracted_links SET handled_state=? WHERE id IN ({placeholders(len(part))}){nda_cond}",
                    [s, *part],
                )
                updated += cur.rowcount
        return updated

    def sync_local_manifest_if_exists(self, data_dir: Path | str | None = None) -> bool:
        """当群涉密标记 0→1 反转、撤回出口授权或链接沾染涉密时，自动按最新实时 NDA 双闸净化已落盘的 netdisk_manifest.json。"""
        base_dir: Path | None = None
        if data_dir is not None:
            base_dir = Path(data_dir)
        else:
            db_path = str(getattr(self.db, "path", "") or "")
            if db_path and db_path != ":memory:":
                base_dir = Path(db_path).resolve().parent
        if base_dir is None:
            return False
        target = base_dir / "exports" / "netdisk_manifest.json"
        if not target.is_file():
            return False
        try:
            current = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(current, dict) or not isinstance(current.get("items"), list):
            return False

        orig_items = [it for it in current["items"] if isinstance(it, dict)]
        share_urls = sorted({str(it.get("shareUrl") or "").strip() for it in orig_items if str(it.get("shareUrl") or "").strip()})
        safe_by_url: dict[str, dict[str, Any]] = {}
        if share_urls:
            matched_rows: list[dict[str, Any]] = []
            for part in chunked(share_urls, 400):
                rows = self.db.query(
                    f"SELECT l.* FROM extracted_links l "
                    f"WHERE l.norm_url IN ({placeholders(len(part))}) "
                    f"AND l.risk_flag <> 'blocked' AND ({EXPORTABLE_SQL})",
                    list(part),
                )
                matched_rows.extend(rows)
            for hyd in self._hydrate_links(matched_rows, exportable_only_groups=True):
                safe_by_url[str(hyd["norm_url"])] = hyd

        cleaned_items: list[dict[str, Any]] = []
        changed = False
        for it in orig_items:
            surl = str(it.get("shareUrl") or "").strip()
            safe_row = safe_by_url.get(surl)
            if safe_row is None:
                changed = True
                continue
            new_group = str(safe_row.get("source_group") or "")
            if it.get("sourceGroup") != new_group:
                it = {**it, "sourceGroup": new_group}
                changed = True
            cleaned_items.append(it)

        if not changed and len(cleaned_items) == len(orig_items):
            return False

        updated_manifest = {
            "schema": str(current.get("schema") or "intel-bureau-netdisk-manifest/v1"),
            "exportedAt": self.now_iso(),
            "items": cleaned_items,
        }
        text = json.dumps(updated_manifest, ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{target.stem}.", suffix=".tmp", dir=str(target.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, target)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return True

    def list_export_safe_groups(
        self,
        *,
        high_risk_keywords: Iterable[str] | None = None,
        include_demo: bool = False,
    ) -> list[dict[str, Any]]:
        """列出全部白名单群（含网盘/GitHub/文章/网站全分类统计与分布），附带高危群名标红提示。"""
        kws = tuple(high_risk_keywords) if high_risk_keywords is not None else DEFAULT_HIGH_RISK_GROUP_KEYWORDS
        demo_sql = "" if include_demo else " AND g.is_demo = 0"
        site_ph = placeholders(len(SITE_KINDS))
        rows = self.db.query(
            "SELECT g.key, g.platform, g.native_id, g.name, g.alias, g.whitelisted, "
            "g.confidential, g.export_safe, g.member_count, g.last_message_at, "
            "COUNT(DISTINCT CASE WHEN l.kind = 'netdisk' AND l.risk_flag <> 'blocked' THEN lm.link_id END) AS netdisk_count, "
            "COUNT(DISTINCT CASE WHEN l.kind = 'github' AND l.risk_flag <> 'blocked' THEN lm.link_id END) AS github_count, "
            "COUNT(DISTINCT CASE WHEN l.kind = 'wechat_article' AND l.risk_flag <> 'blocked' THEN lm.link_id END) AS wechat_article_count, "
            "COUNT(DISTINCT CASE WHEN l.kind = 'x' AND l.risk_flag <> 'blocked' THEN lm.link_id END) AS x_count, "
            f"COUNT(DISTINCT CASE WHEN l.kind IN ({site_ph}) AND l.risk_flag <> 'blocked' THEN lm.link_id END) AS sites_count, "
            "COUNT(DISTINCT CASE WHEN l.kind = 'manual_lead' AND l.risk_flag <> 'blocked' THEN lm.link_id END) AS manual_lead_count, "
            "COUNT(DISTINCT CASE WHEN l.kind <> 'noise' AND l.risk_flag <> 'blocked' THEN lm.link_id END) AS total_link_count "
            "FROM groups g "
            "LEFT JOIN link_mentions lm ON lm.group_key = g.key "
            "LEFT JOIN extracted_links l ON l.id = lm.link_id "
            f"WHERE g.whitelisted = 1{demo_sql} "
            "GROUP BY g.key "
            "ORDER BY netdisk_count DESC, total_link_count DESC, g.confidential ASC, g.name ASC",
            list(SITE_KINDS),
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            matched = _match_high_risk_keywords(str(r.get("name") or ""), r.get("alias"), kws)
            conf = bool(r.get("confidential"))
            nd_cnt = int(r.get("netdisk_count") or 0)
            gh_cnt = int(r.get("github_count") or 0)
            wx_cnt = int(r.get("wechat_article_count") or 0)
            x_cnt = int(r.get("x_count") or 0)
            st_cnt = int(r.get("sites_count") or 0)
            ml_cnt = int(r.get("manual_lead_count") or 0)
            tot_cnt = int(r.get("total_link_count") or 0)
            out.append(
                {
                    "group_key": r["key"],
                    "key": r["key"],
                    "platform": r["platform"],
                    "native_id": r["native_id"],
                    "name": r.get("name") or r["native_id"],
                    "alias": r.get("alias"),
                    "whitelisted": bool(r.get("whitelisted")),
                    "confidential": conf,
                    "export_safe": False if conf else bool(r.get("export_safe")),
                    "netdisk_count": nd_cnt,
                    "total_link_count": tot_cnt,
                    "link_count": tot_cnt,
                    "kind_counts": {
                        "netdisk": nd_cnt,
                        "github": gh_cnt,
                        "wechat_article": wx_cnt,
                        "x": x_cnt,
                        "articles": wx_cnt + x_cnt,
                        "sites": st_cnt,
                        "manual_lead": ml_cnt,
                    },
                    "high_risk_hint": bool(matched),
                    "high_risk_matched": matched,
                }
            )
        return out

    def get_exportable_links(
        self,
        *,
        link_ids: Iterable[int] | None = None,
        kind: str | None = None,
        provider: str | None = None,
        track: str | None = None,
        license_grade: str | None = None,
        commercial_fit: str | None = None,
        handled: str | None = None,
        q: str | None = None,
        since_days: int | None = None,
        limit: int = 5000,
        offset: int = 0,
        include_blocked: bool = False,
    ) -> list[dict[str, Any]]:
        """严格通过实时 NDA 双闸 SQL 的可导出链接列表（绝不信任前端传入的 link_ids 过滤）。"""
        lim = max(1, min(int(limit or 5000), 10000))
        off = max(0, int(offset or 0))
        where, params = self._build_common_filters(
            provider=provider,
            track=track,
            license_grade=license_grade,
            commercial_fit=commercial_fit,
            exportable_only=True,
            handled=handled or "all",
            q=q,
            since_days=since_days,
            include_blocked=include_blocked,
            public_only=True,
        )
        ksql, kparams = _kind_filter_sql(kind, include_noise=False)
        if ksql:
            where.append(ksql)
            params.extend(kparams)

        if link_ids is not None:
            ids = sorted({int(x) for x in link_ids})
            if not ids:
                return []
            # 分块查询兼容超长 link_ids
            if len(ids) <= 400:
                where.append(f"l.id IN ({placeholders(len(ids))})")
                params.extend(ids)
            else:
                collected: list[dict[str, Any]] = []
                for part in chunked(ids, 400):
                    p_where = [*where, f"l.id IN ({placeholders(len(part))})"]
                    p_params = [*params, *part]
                    rows = self.db.query(
                        f"SELECT l.* FROM extracted_links l WHERE {' AND '.join(p_where)} "
                        "ORDER BY l.last_seen_at DESC, l.id DESC",
                        p_params,
                    )
                    collected.extend(rows)
                collected.sort(key=lambda r: (str(r.get("last_seen_at") or ""), int(r["id"])), reverse=True)
                return self._hydrate_links(collected[off: off + lim], exportable_only_groups=True)

        rows = self.db.query(
            f"SELECT l.* FROM extracted_links l WHERE {' AND '.join(where)} "
            "ORDER BY l.last_seen_at DESC, l.id DESC LIMIT ? OFFSET ?",
            [*params, lim, off],
        )
        return self._hydrate_links(rows, exportable_only_groups=True)

    # ---------------- 媒体归属安全映射表（message_media_map） ----------------

    def upsert_media_map(
        self,
        *,
        message_id: int | None,
        group_key: str,
        media_sha: str,
        file_name: str = "",
        media_type: str = "file",
        confidential: int | bool = 0,
    ) -> int:
        """登记落盘媒体与消息/群的 NDA 归属映射，自动以群实时密级校准 confidential。"""
        sha = (media_sha or "").strip().lower()
        if not sha:
            raise ValueError("media_sha 不能为空")
        gkey = (group_key or "").strip()
        mtype = (media_type or "file").strip().lower()
        cval = 1 if int(bool(confidential)) else 0

        with self.db.tx():
            if gkey:
                gconf = int(self.db.scalar("SELECT confidential FROM groups WHERE key=?", (gkey,), 0) or 0)
                if gconf == 1:
                    cval = 1

            existing = None
            if message_id is not None:
                existing = self.db.query_one(
                    "SELECT id, confidential, file_name FROM message_media_map WHERE message_id=? AND media_sha=?",
                    (int(message_id), sha),
                )
            else:
                existing = self.db.query_one(
                    "SELECT id, confidential, file_name FROM message_media_map "
                    "WHERE message_id IS NULL AND group_key=? AND media_sha=?",
                    (gkey, sha),
                )
            if existing is not None:
                row_id = int(existing["id"])
                new_conf = max(int(existing.get("confidential") or 0), cval)
                new_name = existing.get("file_name") or (file_name or "").strip()
                self.db.execute(
                    "UPDATE message_media_map SET confidential=?, file_name=? WHERE id=?",
                    (new_conf, new_name, row_id),
                )
                return row_id

            cur = self.db.execute(
                "INSERT INTO message_media_map(message_id, group_key, media_sha, file_name, media_type, confidential) "
                "VALUES(?,?,?,?,?,?)",
                (
                    int(message_id) if message_id is not None else None,
                    gkey,
                    sha,
                    (file_name or "").strip(),
                    mtype,
                    cval,
                ),
            )
            return int(cur.lastrowid)

    def list_unscanned_public_media(
        self,
        *,
        media_type: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """仅列出明确归属于白名单公开群且同 SHA 未沾染涉密群的未扫描落盘媒体。"""
        lim = max(1, min(int(limit or 100), 1000))
        where = [
            "mm.confidential = 0",
            "g.confidential = 0",
            "g.whitelisted = 1",
            "mm.scanned_at IS NULL",
            "NOT EXISTS ("
            "SELECT 1 FROM message_media_map mm2 "
            "LEFT JOIN groups g2 ON g2.key = mm2.group_key "
            "WHERE mm2.media_sha = mm.media_sha "
            "AND (mm2.confidential = 1 OR COALESCE(g2.confidential, 0) = 1)"
            ")",
        ]
        params: list[Any] = []
        if media_type:
            where.append("mm.media_type = ?")
            params.append(media_type.strip().lower())
        return self.db.query(
            "SELECT mm.*, COALESCE(NULLIF(g.alias, ''), g.name) AS group_name, g.platform AS platform "
            "FROM message_media_map mm "
            "JOIN groups g ON g.key = mm.group_key "
            f"WHERE {' AND '.join(where)} ORDER BY mm.id ASC LIMIT ?",
            [*params, lim],
        )

    def mark_media_scanned(self, map_id: int, scanned_at: str | None = None) -> None:
        ts = (scanned_at or "").strip() or self.now_iso()
        self.db.execute("UPDATE message_media_map SET scanned_at=? WHERE id=?", (ts, int(map_id)))


__all__ = [
    "DEFAULT_HIGH_RISK_GROUP_KEYWORDS",
    "EXPORTABLE_SQL",
    "NOT_CONFIDENTIAL_SQL",
    "SITE_KINDS",
    "VALID_HANDLED_STATES",
    "LinkMixin",
    "LinkStore",
    "url_hash",
]
