"""全量链接金库 API：查询、今日金矿、手动贴正文挖链、三源回填、NDA 出口群授权与合规导出。"""

from __future__ import annotations

import asyncio
import csv
import inspect
import io
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request

from bureau.api.deps import as_bool, assert_public_only, get_ctx, json_body, page
from bureau.api.errors import ApiError
from bureau.core.app import AppContext
from bureau.core.store.links import SITE_KINDS
from bureau.core.timeutil import iso

router = APIRouter(prefix="/api")

_ALLOWED_EXPORT_FILTERS = frozenset(
    {"kind", "provider", "track", "license_grade", "commercial_fit", "handled", "q", "since_days"}
)
_VALID_HANDLED = frozenset({"all", "new", "exported", "ignored", "handled", "archived", "unhandled"})
_VALID_SORTS = frozenset({"recent", "mentions", "stars"})
_VALID_STATES = frozenset({"new", "exported", "ignored"})
_VALID_FORMATS = frozenset({"manifest_json", "csv", "csv_raw", "txt", "bundle_md", "list_md"})
_VALID_ENRICH_MODES = frozenset({"auto", "metadata_only", "llm"})
_FORBIDDEN_BULK_KEYS = frozenset({"all", "select_all", "allow_all", "enable_all", "export_all", "set_all"})
_FORBIDDEN_EXPORT_PATH_KEYS = frozenset({"manifest_path", "local_manifest_path", "output_path", "target_path", "path", "file_path"})

_DEFAULT_EXPORT_LIMIT = 5000
_MAX_EXPORT_LIMIT = 10000

_HIGH_RISK_WORDS: tuple[str, ...] = (
    "vip",
    "付费",
    "签约",
    "训练营",
    "内部",
    "星球",
    "私密",
    "保密",
    "机密",
    "nda",
    "会员",
    "内训",
    "核心群",
    "高管",
    "法务",
    "财务",
    "闭门",
)

# 清洗 CSV 字段中可能被下游误判为纯文本粘贴的“链接：”字样
_LINK_PREFIX_RE = re.compile(r"链接\s*[:：]")

_CSV_HEADERS_RAW = [
    "title",
    "share_url",
    "passcode",
    "provider",
    "category",
    "tags",
    "aliases",
    "summary",
    "source_group",
    "license_grade",
    "discovered_at",
]
_CSV_HEADERS_CN = [
    "标题",
    "链接地址",
    "提取码",
    "来源平台",
    "分类",
    "标签",
    "别名",
    "中文简介",
    "来源群",
    "开源许可",
    "发现时间",
]

_PROVIDER_LABELS_CN: dict[str, str] = {
    "quark": "夸克网盘",
    "baidu": "百度网盘",
    "uc": "UC 网盘",
    "xunlei": "迅雷云盘",
    "aliyun": "阿里云盘",
    "alipan": "阿里云盘",
    "caiyun": "移动云盘",
    "123pan": "123 云盘",
    "lanzou": "蓝奏云",
    "tianyi": "天翼云盘",
    "115": "115 网盘",
    "google_drive": "Google Drive",
    "guangya": "光鸭云盘",
    "wukong": "悟空网盘",
    "pikpak": "PikPak",
    "other_netdisk": "其他网盘",
}

_KIND_LABELS_CN: dict[str, str] = {
    "netdisk": "网盘资源",
    "github": "GitHub 开源",
    "wechat_article": "公众号文章",
    "x": "X 推文",
    "pan_search": "搜盘站",
    "tool_site": "工具站",
    "tech_site": "技术站",
    "tg_channel": "TG 频道",
    "doc": "在线文档",
    "video": "视频",
    "short": "短链",
    "web": "精品网站",
    "other": "精品网站",
    "manual_lead": "待复核线索",
    "noise": "噪音池",
}

_LICENSE_GRADE_CN: dict[str, str] = {
    "green": "绿灯可商用",
    "yellow": "黄灯需附源码",
    "red": "红灯禁商用",
    "pending_verify": "待核验",
    "unknown": "待核验",
}

_SITE_KIND_SET = frozenset(SITE_KINDS)


def _as_list(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return []
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except ValueError:
            pass
        return [p.strip() for p in s.split(",") if p.strip()]
    if isinstance(val, (list, tuple, set)):
        return [str(x).strip() for x in val if str(x).strip()]
    return []


def _as_dict(val: Any) -> dict[str, Any]:
    if isinstance(val, dict):
        return dict(val)
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {}


def _clean_csv_cell(val: Any) -> str:
    text = _LINK_PREFIX_RE.sub("", str(val or ""))
    return " ".join(text.splitlines()).strip()


def _detect_high_risk_reasons(name: str, alias: str | None = None) -> list[str]:
    hay = f"{name or ''} {alias or ''}".lower()
    hits = [w for w in _HIGH_RISK_WORDS if w in hay]
    if not hits:
        return []
    return [f"群名包含高敏警示词（{'/'.join(dict.fromkeys(hits))}），授权导出前请人工核实版权与合规范围"]


def _backfill_lock(ctx: AppContext) -> asyncio.Lock:
    lock = getattr(ctx, "_vault_backfill_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        setattr(ctx, "_vault_backfill_lock", lock)
    return lock


def _ensure_link_vault() -> Any:
    try:
        from bureau.pipeline import link_vault  # type: ignore[import-not-found]
    except ImportError:
        raise ApiError(
            501,
            "not_implemented",
            "链接金库提取模块尚未安装（bureau.pipeline.link_vault）",
            "请等待数据库与提取层落盘后再试",
        ) from None
    return link_vault


def _ensure_store_links(ctx: AppContext) -> None:
    if not hasattr(ctx.store, "query_links"):
        raise ApiError(
            501,
            "not_implemented",
            "链接金库存取接口尚未就绪（bureau.core.store.links）",
            "请等待存储层落盘后再试",
        )


def _call_compatible(fn: Any, *pos_candidates: Any, **kw_candidates: Any) -> Any:
    sig = inspect.signature(fn)
    params = sig.parameters
    accepts_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs = {k: v for k, v in kw_candidates.items() if accepts_varkw or k in params}
    if pos_candidates:
        return fn(*pos_candidates, **kwargs)
    return fn(**kwargs)


def _ensure_link_enricher() -> Any:
    try:
        from bureau.research import link_enricher  # type: ignore[import-not-found]
    except ImportError:
        raise ApiError(
            501,
            "not_implemented",
            "链接深度解析模块尚未安装（bureau.research.link_enricher）",
            "请等待 M3 链接增强模块落盘后再试",
        ) from None
    return link_enricher


def _is_paid_model_blocked(exc: BaseException) -> bool:
    if exc.__class__.__name__ == "PaidModelBlockedError":
        return True
    try:
        from bureau.llm import factory as llm_factory  # type: ignore[import-not-found]

        cls = getattr(llm_factory, "PaidModelBlockedError", None)
        if isinstance(cls, type) and isinstance(exc, cls):
            return True
    except ImportError:
        pass
    return False


def _parse_positive_link_ids(raw_ids: Any, *, required: bool = True) -> list[int]:
    if raw_ids is None:
        if required:
            raise ApiError(400, "invalid_link_ids", "link_ids 不能为空，必须是正整数数组")
        return []
    if not isinstance(raw_ids, list):
        raise ApiError(400, "invalid_link_ids", "link_ids 必须是正整数数组")
    out: list[int] = []
    for x in raw_ids:
        if isinstance(x, bool) or not isinstance(x, int) or x <= 0:
            raise ApiError(400, "invalid_link_ids", "link_ids 中的每一项都必须是正整数")
        if x not in out:
            out.append(x)
    if required and not out:
        raise ApiError(400, "invalid_link_ids", "link_ids 至少包含一条链接 ID")
    return out


async def _call_maybe_async(fn: Any, *pos_candidates: Any, **kw_candidates: Any) -> Any:
    res = _call_compatible(fn, *pos_candidates, **kw_candidates)
    if inspect.isawaitable(res):
        return await res
    return res


def _normalize_link_item(raw: dict[str, Any]) -> dict[str, Any]:
    item = dict(raw)
    tracks = _as_list(item.get("biz_tracks"))
    meta = _as_dict(item.get("meta") if item.get("meta") is not None else item.get("meta_json"))
    ext_sync = _as_dict(item.get("external_sync") if item.get("external_sync") is not None else item.get("external_sync_json"))
    item["biz_tracks"] = tracks
    if ext_sync:
        item.setdefault("external_sync", ext_sync)
    if meta:
        item.setdefault("meta", meta)
        for mk in ("stars", "language", "has_win_release", "readme_warnings", "article_card", "site_profile"):
            if item.get(mk) is None and mk in meta:
                item[mk] = meta[mk]
    if not item.get("source_group"):
        mentions = item.get("mentions")
        if isinstance(mentions, list) and mentions:
            item["source_group"] = mentions[0].get("group_name") or ""
    item["source_group_name"] = str(item.get("source_group_name") or item.get("source_group") or "")
    item["child_count"] = int(item.get("child_count") or 0)
    item["child_netdisk_count"] = int(item.get("child_netdisk_count") or 0)
    exp_flag = bool(item["export_safe"]) if "export_safe" in item else bool(item.get("exportable", False))
    item["exportable"] = exp_flag
    item["export_safe"] = exp_flag
    raw_unauth = item.get("unauthorized_group_names")
    item["unauthorized_group_names"] = [str(g).strip() for g in (raw_unauth or []) if str(g).strip()] if isinstance(raw_unauth, (list, tuple)) else []
    return item


def _resolve_track_options(ctx: AppContext, raw_tracks: Any = None) -> list[dict[str, Any]]:
    if isinstance(raw_tracks, list) and raw_tracks:
        return list(raw_tracks)
    try:
        from bureau.pipeline import link_vault  # type: ignore[import-not-found]

        cfg_fn = getattr(link_vault, "load_tracks_config", None) or getattr(link_vault, "get_tracks_config", None)
        if callable(cfg_fn):
            cfg = cfg_fn(ctx.paths.config if hasattr(ctx, "paths") else None)
            tracks = cfg.get("tracks") if isinstance(cfg, dict) else cfg
            if isinstance(tracks, list) and tracks:
                return [
                    {"key": str(t.get("id") or t.get("key") or ""), "label": str(t.get("name") or t.get("label") or t.get("id") or "")}
                    for t in tracks
                    if isinstance(t, dict) and (t.get("id") or t.get("key"))
                ]
    except Exception:  # noqa: BLE001
        pass
    if hasattr(ctx, "paths"):
        for fname in ("tracks.yaml", "tracks.example.yaml"):
            fp = ctx.paths.config / fname
            if fp.is_file():
                try:
                    import yaml

                    data = yaml.safe_load(fp.read_text(encoding="utf-8")) or {}
                    tracks = data.get("tracks") or []
                    if isinstance(tracks, list) and tracks:
                        return [
                            {"key": str(t.get("id") or t.get("key") or ""), "label": str(t.get("name") or t.get("label") or t.get("id") or "")}
                            for t in tracks
                            if isinstance(t, dict) and (t.get("id") or t.get("key"))
                        ]
                except Exception:  # noqa: BLE001
                    pass
    return []


def _normalize_counts(raw: Any) -> dict[str, int]:
    c = dict(raw) if isinstance(raw, dict) else {}
    return {
        "all": int(c.get("all") or 0),
        "netdisk": int(c.get("netdisk") or 0),
        "github": int(c.get("github") or 0),
        "x": int(c.get("x") or 0),
        "wechat_article": int(c.get("wechat_article") or 0),
        "sites": int(c.get("sites") or 0),
        "manual_lead": int(c.get("manual_lead") or 0),
        "noise": int(c.get("noise") or 0),
    }


def _atomic_write_json(target: Path, payload: dict[str, Any], *, allowed_root: Path | None = None) -> Path:
    resolved_target = target.resolve()
    if allowed_root is not None:
        try:
            resolved_target.relative_to(allowed_root.resolve())
        except ValueError:
            raise ApiError(400, "invalid_export_path", "导出目标路径越界，仅允许写入受控 data/exports 目录") from None
    resolved_target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{resolved_target.stem}.", suffix=".tmp", dir=str(resolved_target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, resolved_target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return resolved_target


def _format_manifest_json(
    items: list[dict[str, Any]],
    exported_at: str,
    *,
    write_local: bool,
    export_target: Path,
    allowed_root: Path | None = None,
) -> tuple[dict[str, Any], list[int]]:
    manifest_items = []
    exported_ids: list[int] = []
    for raw in items:
        x = _normalize_link_item(raw)
        if x.get("id") is not None:
            exported_ids.append(int(x["id"]))
        meta = _as_dict(x.get("meta") if x.get("meta") is not None else x.get("meta_json"))
        tracks = _as_list(x.get("biz_tracks"))
        aliases = _as_list(x.get("aliases") or meta.get("aliases"))
        tags = _as_list(x.get("tags")) or tracks
        manifest_items.append(
            {
                "title": str(x.get("title") or x.get("norm_url") or ""),
                "shareUrl": str(x.get("norm_url") or ""),
                "passcode": str(x.get("passcode") or ""),
                "provider": str(x.get("provider") or x.get("kind") or ""),
                "category": str(x.get("category") or (tracks[0] if tracks else "general")),
                "aliases": aliases,
                "tags": tags,
                "summary": str(x.get("summary_cn") or x.get("summary") or ""),
                "sourceGroup": str(x.get("source_group") or ""),
                "mentionCount": int(x.get("mention_count") or 1),
                "licenseGrade": str(x.get("license_grade") or "unknown"),
                "discoveredAt": str(x.get("first_seen_at") or exported_at),
            }
        )
    manifest = {
        "schema": "intel-bureau-netdisk-manifest/v1",
        "exportedAt": exported_at,
        "items": manifest_items,
    }
    res: dict[str, Any] = {
        "ok": True,
        "format": "manifest_json",
        "count": len(manifest_items),
        "filename": f"intel-bureau-manifest-{exported_at[:10]}.json",
        "content": json.dumps(manifest, ensure_ascii=False, indent=2),
        "manifest": manifest,
    }
    if write_local:
        written = _atomic_write_json(export_target, manifest, allowed_root=allowed_root)
        rel_or_abs = str(written)
        res["manifest_path"] = rel_or_abs
        res["local_manifest_path"] = rel_or_abs
    return res, exported_ids


def _friendly_category_label(item: dict[str, Any]) -> str:
    kind = str(item.get("kind") or "web").strip().lower()
    if kind == "netdisk":
        prov = str(item.get("provider") or "").strip().lower()
        return _PROVIDER_LABELS_CN.get(prov, prov or "网盘")
    if kind == "github":
        spdx = str(item.get("license_spdx") or "").strip()
        return f"GitHub 开源 · {spdx}" if spdx else "GitHub 开源"
    return _KIND_LABELS_CN.get(kind, "精品网站")


def _friendly_license_label(item: dict[str, Any]) -> str:
    grade = str(item.get("license_grade") or "").strip().lower()
    spdx = str(item.get("license_spdx") or "").strip()
    label = _LICENSE_GRADE_CN.get(grade, "")
    if spdx and label:
        return f"{spdx}（{label}）"
    return spdx or label or ""


def _parse_export_filters(body: dict[str, Any]) -> dict[str, Any]:
    """解析导出/筛选参数，同时兼容标准 filters 字典与别名字段（category/status/days/date_scope/platform）。"""
    raw_filters = body.get("filters")
    if raw_filters is not None and not isinstance(raw_filters, dict):
        raise ApiError(400, "invalid_filters", "filters 必须是对象")
    merged: dict[str, Any] = {}
    # 若顶层直接传了筛选字段且 filters 中未指定，同样兼容读取
    for key in (
        "kind", "category", "provider", "platform", "track",
        "license_grade", "commercial_fit", "handled", "status",
        "q", "since_days", "days", "date_scope",
    ):
        if key in body and body[key] not in (None, ""):
            merged[key] = body[key]
    if isinstance(raw_filters, dict):
        for k, v in raw_filters.items():
            if v not in (None, ""):
                merged[k] = v

    if "kind" not in merged and "category" in merged:
        merged["kind"] = merged["category"]
    if "provider" not in merged and "platform" in merged:
        merged["provider"] = merged["platform"]
    if "handled" not in merged and "status" in merged:
        merged["handled"] = merged["status"]
    if "since_days" not in merged and "days" in merged:
        merged["since_days"] = merged["days"]
    if "since_days" not in merged and "date_scope" in merged:
        scope = str(merged["date_scope"] or "").strip().lower()
        scope_map = {"today": 1, "1d": 1, "7d": 7, "week": 7, "30d": 30, "month": 30}
        if scope in scope_map:
            merged["since_days"] = scope_map[scope]

    filters = {
        k: v
        for k, v in merged.items()
        if k in _ALLOWED_EXPORT_FILTERS and v not in (None, "")
    }
    if "handled" in filters:
        h_val = str(filters["handled"]).strip().lower()
        if h_val not in _VALID_HANDLED:
            raise ApiError(400, "invalid_filters", f"filters.handled 非法：{h_val}")
        filters["handled"] = h_val
    if "since_days" in filters:
        raw_sd = filters["since_days"]
        if isinstance(raw_sd, bool):
            raise ApiError(400, "invalid_filters", "filters.since_days 必须是正整数")
        try:
            sd = int(raw_sd)
            if sd < 1:
                raise ApiError(400, "invalid_filters", "filters.since_days 必须是正整数")
            filters["since_days"] = sd
        except (TypeError, ValueError):
            raise ApiError(400, "invalid_filters", "filters.since_days 必须是正整数") from None
    return filters


def _format_csv(
    items: list[dict[str, Any]],
    exported_at: str,
    *,
    raw_headers: bool = False,
) -> tuple[dict[str, Any], list[int]]:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(_CSV_HEADERS_RAW if raw_headers else _CSV_HEADERS_CN)
    exported_ids: list[int] = []
    for raw in items:
        x = _normalize_link_item(raw)
        if x.get("id") is not None:
            exported_ids.append(int(x["id"]))
        meta = _as_dict(x.get("meta") if x.get("meta") is not None else x.get("meta_json"))
        tracks = _as_list(x.get("biz_tracks"))
        aliases = _as_list(x.get("aliases") or meta.get("aliases"))
        tags = _as_list(x.get("tags")) or tracks
        kind = str(x.get("kind") or "web").strip().lower()
        prov_raw = str(x.get("provider") or kind)
        if raw_headers:
            prov_cell = prov_raw
            cat_cell = str(x.get("category") or (tracks[0] if tracks else "general"))
            lic_cell = str(x.get("license_grade") or "unknown")
        else:
            prov_cell = _PROVIDER_LABELS_CN.get(prov_raw.lower(), _KIND_LABELS_CN.get(prov_raw.lower(), prov_raw))
            cat_cell = _KIND_LABELS_CN.get(kind, str(x.get("category") or "精品网站"))
            lic_cell = _friendly_license_label(x) if kind == "github" else ""
        writer.writerow(
            [
                _clean_csv_cell(x.get("title") or x.get("norm_url")),
                _clean_csv_cell(x.get("norm_url")),
                _clean_csv_cell(x.get("passcode")),
                _clean_csv_cell(prov_cell),
                _clean_csv_cell(cat_cell),
                _clean_csv_cell("|".join(tags)),
                _clean_csv_cell("|".join(aliases)),
                _clean_csv_cell(x.get("summary_cn") or x.get("summary")),
                _clean_csv_cell(x.get("source_group")),
                _clean_csv_cell(lic_cell),
                _clean_csv_cell(x.get("first_seen_at") or exported_at),
            ]
        )
    body_text = buf.getvalue().rstrip("\n")
    content = body_text if raw_headers else ("\ufeff" + body_text)
    return (
        {
            "ok": True,
            "format": "csv_raw" if raw_headers else "csv",
            "count": len(items),
            "filename": f"intel-bureau-links-{exported_at[:10]}.csv",
            "content": content,
        },
        exported_ids,
    )


def _format_txt(items: list[dict[str, Any]], exported_at: str) -> tuple[dict[str, Any], list[int]]:
    blocks: list[str] = []
    exported_ids: list[int] = []
    for raw in items:
        x = _normalize_link_item(raw)
        if x.get("id") is not None:
            exported_ids.append(int(x["id"]))
        cat_label = _friendly_category_label(x)
        title = " ".join(str(x.get("title") or x.get("norm_url") or "").split()).strip()
        summary = " ".join(str(x.get("summary_cn") or x.get("summary") or "").split()).strip()
        if summary and summary != title:
            if len(summary) > 160:
                summary = summary[:157] + "..."
            line1 = f"[{cat_label}] {title} — {summary}"
        else:
            line1 = f"[{cat_label}] {title}"
        url = str(x.get("norm_url") or "").strip()
        passcode = str(x.get("passcode") or "").strip()
        line2 = f"{url} 提取码：{passcode}" if passcode else url
        block_lines = [line1, line2]
        src_group = str(x.get("source_group") or "").strip()
        stars = x.get("stars")
        meta_parts: list[str] = []
        if src_group:
            meta_parts.append(f"来源群：{src_group}")
        if str(x.get("kind") or "").lower() == "github" and stars is not None:
            meta_parts.append(f"Stars：{int(stars):,}")
        if meta_parts:
            block_lines.append(" ｜ ".join(meta_parts))
        blocks.append("\n".join(block_lines))
    return (
        {
            "ok": True,
            "format": "txt",
            "count": len(blocks),
            "filename": f"intel-bureau-links-{exported_at[:10]}.txt",
            "content": "\n\n".join(blocks),
        },
        exported_ids,
    )


def _list_md_bucket(kind: str) -> str:
    k = (kind or "web").strip().lower()
    if k == "netdisk":
        return "netdisk"
    if k == "github":
        return "github"
    if k in ("wechat_article", "x"):
        return "articles"
    if k in _SITE_KIND_SET:
        return "sites"
    return "leads"


def _format_list_md(items: list[dict[str, Any]], exported_at: str) -> tuple[dict[str, Any], list[int]]:
    """全分类通用中文 Markdown 资料清单（按 5 大分类分组，清晰可读）。"""
    bucket_order = (
        ("netdisk", "网盘资源"),
        ("github", "GitHub 开源项目"),
        ("articles", "公众号与 X 精选"),
        ("sites", "精品网站与文档"),
        ("leads", "待复核线索"),
    )
    grouped: dict[str, list[dict[str, Any]]] = {k: [] for k, _ in bucket_order}
    exported_ids: list[int] = []
    for raw in items:
        x = _normalize_link_item(raw)
        if x.get("id") is not None:
            exported_ids.append(int(x["id"]))
        grouped[_list_md_bucket(str(x.get("kind") or "web"))].append(x)

    summary_parts = [f"{label} {len(grouped[bkey])} 条" for bkey, label in bucket_order if grouped[bkey]]
    lines = [
        f"# 资料链接清单（{exported_at[:10]}）",
        "",
        f"> 共导出 **{len(items)}** 条已授权公开资料" + (f"：{' · '.join(summary_parts)}" if summary_parts else ""),
        "",
    ]
    for bkey, label in bucket_order:
        bucket_items = grouped[bkey]
        if not bucket_items:
            continue
        lines.extend([f"## {label}（{len(bucket_items)} 条）", ""])
        for idx, x in enumerate(bucket_items, start=1):
            title = " ".join(str(x.get("title") or x.get("norm_url") or "未命名资料").split()).strip()
            summary = " ".join(str(x.get("summary_cn") or x.get("summary") or "").split()).strip()
            url = str(x.get("final_url") or x.get("norm_url") or "").strip()
            passcode = str(x.get("passcode") or "").strip()
            kind = str(x.get("kind") or "web").strip().lower()
            src_group = str(x.get("source_group") or "").strip()
            disc_at = str(x.get("first_seen_at") or x.get("last_seen_at") or "").strip()
            disc_fmt = disc_at[:16].replace("T", " ") if len(disc_at) >= 16 else disc_at

            lines.append(f"### {idx}. {title}")
            if summary and summary != title:
                lines.append(f"- **简介**：{summary}")
            if kind == "netdisk":
                prov_label = _PROVIDER_LABELS_CN.get(str(x.get("provider") or "").lower(), str(x.get("provider") or "网盘"))
                link_line = f"- **网盘链接**：{url}（{prov_label}）"
                if passcode:
                    link_line += f" ｜ **提取码**：`{passcode}`"
                lines.append(link_line)
            else:
                lines.append(f"- **链接**：{url}")
            if kind == "github":
                gh_parts: list[str] = []
                lic_txt = _friendly_license_label(x)
                if lic_txt:
                    gh_parts.append(f"**开源协议**：{lic_txt}")
                stars = x.get("stars")
                if stars is not None:
                    gh_parts.append(f"**Stars**：{int(stars):,}")
                lang = str(x.get("language") or "").strip()
                if lang:
                    gh_parts.append(f"**语言**：{lang}")
                if gh_parts:
                    lines.append("- " + " ｜ ".join(gh_parts))
            foot_parts: list[str] = []
            if src_group:
                foot_parts.append(f"**来源群**：{src_group}")
            if disc_fmt:
                foot_parts.append(f"**发现时间**：{disc_fmt}")
            if foot_parts:
                lines.append("- " + " ｜ ".join(foot_parts))
            lines.append("")

    return (
        {
            "ok": True,
            "format": "list_md",
            "count": len(items),
            "filename": f"intel-bureau-list-{exported_at[:10]}.md",
            "content": "\n".join(lines).rstrip() + "\n",
        },
        exported_ids,
    )


def _format_bundle_md(items: list[dict[str, Any]], exported_at: str) -> tuple[dict[str, Any], list[int]]:
    compliant: list[dict[str, Any]] = []
    exported_ids: list[int] = []
    for raw in items:
        x = _normalize_link_item(raw)
        if str(x.get("license_grade") or "").lower() == "green" and str(x.get("commercial_fit") or "").lower() == "green":
            compliant.append(x)
            if x.get("id") is not None:
                exported_ids.append(int(x["id"]))

    lines = [
        f"# 开源合规资源整理单（{exported_at[:10]}）",
        "",
        "> 合规声明：本整理单仅包含已核验为绿灯开源协议且绿灯可商用的公开项目，属于开源代整理非官方出品；二次使用与分发请严格保留原仓地址并遵守对应 SPDX 开源协议。",
        "",
    ]
    if not compliant:
        lines.append("（当前所选或已授权公开资源中暂无同时满足 `license_grade == green` 与 `commercial_fit == green` 的条目。）")
    else:
        for idx, x in enumerate(compliant, start=1):
            spdx = str(x.get("license_spdx") or "MIT / Apache-2.0")
            url = str(x.get("final_url") or x.get("norm_url") or "")
            summary = str(x.get("summary_cn") or "公开绿灯开源项目")
            lines.extend(
                [
                    f"## {idx}. {x.get('title') or url}",
                    f"- 原仓 URL：{url}",
                    f"- SPDX 协议：`{spdx}`",
                    "- 归属声明：开源代整理非官方出品，版权归原仓库作者所有",
                    f"- 项目简介：{summary}",
                    "",
                ]
            )
    return (
        {
            "ok": True,
            "format": "bundle_md",
            "count": len(compliant),
            "skipped_non_green": len(items) - len(compliant),
            "filename": f"intel-bureau-open-source-bundle-{exported_at[:10]}.md",
            "content": "\n".join(lines).rstrip() + "\n",
        },
        exported_ids,
    )


@router.get("/links")
async def list_links(
    kind: str | None = None,
    provider: str | None = None,
    track: str | None = None,
    license_grade: str | None = None,
    exportable_only: str | None = None,
    handled: str | None = None,
    q: str | None = None,
    since_days: int | None = None,
    sort: str | None = None,
    limit: int | None = None,
    offset: int | None = None,
    confidential: str | None = None,
    ctx: AppContext = Depends(get_ctx),
) -> dict[str, Any]:
    assert_public_only(confidential, "公开链接金库接口严禁请求涉密签约群数据")
    _ensure_store_links(ctx)

    handled_val = (handled or "all").strip().lower()
    if handled_val not in _VALID_HANDLED:
        raise ApiError(
            400,
            "invalid_handled",
            f"handled 必须是 all / new / exported / ignored / handled / archived / unhandled，收到：{handled_val}",
        )

    sort_val = (sort or "recent").strip().lower()
    if sort_val not in _VALID_SORTS:
        raise ApiError(400, "invalid_sort", f"sort 必须是 recent / mentions / stars，收到：{sort_val}")

    if since_days is not None and since_days < 1:
        raise ApiError(400, "invalid_since_days", "since_days 必须是大于 0 的整数")

    lim, off = page(limit, offset, default=50, cap=500)
    exp_only = bool(as_bool(exportable_only))

    res = await asyncio.to_thread(
        ctx.store.query_links,
        kind=(kind or "").strip() or None,
        provider=(provider or "").strip() or None,
        track=(track or "").strip() or None,
        license_grade=(license_grade or "").strip() or None,
        exportable_only=exp_only,
        handled=handled_val,
        q=(q or "").strip() or None,
        since_days=since_days,
        sort=sort_val,
        limit=lim,
        offset=off,
    )

    if isinstance(res, dict):
        raw_items = res.get("items") or []
        total = int(res.get("total") or 0)
        counts = _normalize_counts(res.get("counts"))
        tracks = _resolve_track_options(ctx, res.get("tracks"))
    else:
        raw_items, total = res
        counts = _normalize_counts(None)
        tracks = _resolve_track_options(ctx)

    gstats_fn = getattr(ctx.store, "get_export_group_stats", None)
    gstats = await asyncio.to_thread(gstats_fn) if callable(gstats_fn) else {}

    return {
        "ok": True,
        "items": [_normalize_link_item(x) for x in raw_items],
        "total": total,
        "counts": counts,
        "tracks": tracks,
        "group_stats": {
            "authorized_groups_count": int(gstats.get("authorized_groups_count") or 0),
            "unauthorized_groups_count": int(gstats.get("unauthorized_groups_count") or 0),
            "unauthorized_netdisk_groups": int(gstats.get("unauthorized_netdisk_groups") or 0),
            "total_public_groups": int(gstats.get("total_public_groups") or 0),
            "exportable_links": int(gstats.get("exportable_links") or 0),
        },
    }


@router.get("/links/stats")
async def links_stats(
    confidential: str | None = None,
    ctx: AppContext = Depends(get_ctx),
) -> dict[str, Any]:
    """全 Tab 统一链接与公开群授权统计（严守实时 NDA 隔离）。"""
    assert_public_only(confidential, "公开链接统计接口严禁请求涉密签约群数据")
    _ensure_store_links(ctx)
    stats_fn = getattr(ctx.store, "get_link_stats", None)
    if callable(stats_fn):
        data = await asyncio.to_thread(stats_fn)
    else:
        data = {}
    return {
        "ok": True,
        "total_links": int(data.get("total_links") or 0),
        "exportable_links": int(data.get("exportable_links") or 0),
        "public_netdisk": int(data.get("public_netdisk") or 0),
        "exportable_netdisk": int(data.get("exportable_netdisk") or 0),
        "counts": _normalize_counts(data.get("counts")),
        "authorized_groups_count": int(data.get("authorized_groups_count") or 0),
        "unauthorized_groups_count": int(data.get("unauthorized_groups_count") or 0),
        "unauthorized_netdisk_groups": int(data.get("unauthorized_netdisk_groups") or 0),
        "total_public_groups": int(data.get("total_public_groups") or 0),
        "link_groups_total": int(data.get("link_groups_total") or 0),
    }


@router.get("/links/today-gold")
async def today_gold(
    include_handled: str | None = None,
    confidential: str | None = None,
    ctx: AppContext = Depends(get_ctx),
) -> dict[str, Any]:
    assert_public_only(confidential, "公开今日金矿接口严禁请求涉密签约群数据")
    _ensure_store_links(ctx)

    inc = bool(as_bool(include_handled))
    data = await asyncio.to_thread(_call_compatible, ctx.store.get_today_gold, include_handled=inc)
    stats_raw = dict(data.get("stats") or {})
    return {
        "ok": True,
        "netdisk_top10": [_normalize_link_item(x) for x in (data.get("netdisk_top10") or [])],
        "github_top5": [_normalize_link_item(x) for x in (data.get("github_top5") or [])],
        "sites_and_articles_top5": [_normalize_link_item(x) for x in (data.get("sites_and_articles_top5") or [])],
        "stats": {
            "total_links": int(stats_raw.get("total_links") or 0),
            "exportable_links": int(stats_raw.get("exportable_links") or 0),
            "public_netdisk": int(stats_raw.get("public_netdisk") or 0),
            "exportable_netdisk": int(stats_raw.get("exportable_netdisk") or 0),
            "unauthorized_netdisk_groups": int(stats_raw.get("unauthorized_netdisk_groups") or 0),
            "authorized_groups_count": int(stats_raw.get("authorized_groups_count") or 0),
            "unauthorized_groups_count": int(stats_raw.get("unauthorized_groups_count") or 0),
            "total_public_groups": int(stats_raw.get("total_public_groups") or 0),
        },
    }


@router.post("/links/backfill")
async def backfill_links(request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    _ensure_store_links(ctx)
    link_vault = _ensure_link_vault()
    body = await json_body(request)

    batch_size = body.get("batch_size", 200)
    sleep_sec = body.get("sleep_sec", 0.05)
    try:
        bs = max(10, min(int(batch_size), 500))
        sl = max(0.0, min(float(sleep_sec), 1.0))
    except (TypeError, ValueError):
        raise ApiError(400, "invalid_request", "batch_size 与 sleep_sec 必须为有效数值") from None

    fn = getattr(link_vault, "backfill_three_sources", None)
    if not callable(fn):
        raise ApiError(501, "not_implemented", "缺少 link_vault.backfill_three_sources 实现")

    async with _backfill_lock(ctx):
        stats = await asyncio.to_thread(
            _call_compatible,
            fn,
            ctx.store,
            batch_size=bs,
            sleep_sec=sl,
            config_dir=ctx.paths.config,
        )
    ctx.bus.publish("overview.dirty", {})
    try:
        from bureau.research.link_enricher import schedule_lightweight_l1_enrich

        schedule_lightweight_l1_enrich(ctx, reason="links_backfill")
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "stats": dict(stats or {})}


@router.post("/links/manual-paste")
async def manual_paste_links(request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    _ensure_store_links(ctx)
    link_vault = _ensure_link_vault()
    body = await json_body(request)

    text = str(body.get("text") or "").strip()
    if not text:
        raise ApiError(400, "empty_text", "请先粘贴需要提取链接的正文文本")

    source_title = str(body.get("source_title") or "").strip() or None
    raw_surl = str(body.get("source_url") or "").strip()
    if raw_surl and not raw_surl.lower().startswith(("http://", "https://")):
        raise ApiError(400, "invalid_source_url", "source_url 必须以 http:// 或 https:// 开头")
    source_url = raw_surl or None

    fn = getattr(link_vault, "extract_manual_paste", None) or getattr(link_vault, "ingest_manual_paste", None)
    if callable(fn):
        res = await asyncio.to_thread(
            _call_compatible,
            fn,
            ctx.store,
            text=text,
            source_title=source_title or "",
            source_url=source_url or "",
            source_field="manual_paste",
            confidential=0,
            config_dir=ctx.paths.config,
        )
        extracted = list(res.get("extracted") if isinstance(res, dict) else res or [])
    else:
        extract_fn = getattr(link_vault, "extract_from_text", None)
        if not callable(extract_fn):
            raise ApiError(501, "not_implemented", "缺少 link_vault 手动贴正文提取接口")
        res = await asyncio.to_thread(
            _call_compatible,
            extract_fn,
            ctx.store,
            text=text,
            source_title=source_title,
            source_url=source_url,
            source_field="manual_paste",
            confidential=0,
        )
        extracted = list(res or [])

    items = [_normalize_link_item(x) for x in extracted]
    return {"ok": True, "extracted": items, "count": len(items)}


@router.get("/links/export-safe-groups")
@router.get("/links/export-groups")
async def list_export_safe_groups(ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    _ensure_store_links(ctx)
    rows = await asyncio.to_thread(ctx.store.list_export_safe_groups)
    enriched: list[dict[str, Any]] = []
    for raw in rows or []:
        g = dict(raw)
        gname = str(g.get("group_name") or g.get("name") or g.get("group_key") or "")
        alias = g.get("alias")
        reasons = list(g.get("risk_reasons") or [])
        matched = [str(m) for m in (g.get("high_risk_matched") or []) if str(m)]
        if matched and not reasons:
            reasons.append(f"群名包含高敏警示词（{'/'.join(matched)}），授权导出前请人工核实版权与合规范围")
        auto_reasons = _detect_high_risk_reasons(gname, alias)
        for r in auto_reasons:
            if r not in reasons:
                reasons.append(r)
        is_conf = bool(g.get("confidential"))
        high_risk = bool(g.get("high_risk_hint")) or bool(auto_reasons) or is_conf
        netdisk_cnt = int(g.get("netdisk_count") or 0)
        raw_link_cnt = g.get("total_link_count") if g.get("total_link_count") is not None else g.get("link_count")
        tot_cnt = int(raw_link_cnt if raw_link_cnt is not None else netdisk_cnt)
        kind_counts = dict(g.get("kind_counts") or {}) if isinstance(g.get("kind_counts"), dict) else {}
        if not kind_counts:
            kind_counts = {
                "netdisk": netdisk_cnt,
                "github": 0,
                "wechat_article": 0,
                "x": 0,
                "articles": 0,
                "sites": max(0, tot_cnt - netdisk_cnt),
                "manual_lead": 0,
            }
        enriched.append(
            {
                **g,
                "group_key": str(g.get("group_key") or g.get("key") or ""),
                "group_name": gname,
                "confidential": is_conf,
                "export_safe": False if is_conf else bool(g.get("export_safe")),
                "netdisk_count": netdisk_cnt,
                "total_link_count": tot_cnt,
                "link_count": tot_cnt,
                "kind_counts": kind_counts,
                "high_risk_hint": high_risk,
                "risk_reasons": reasons,
            }
        )
    enriched.sort(
        key=lambda x: (
            -int(x.get("netdisk_count") or 0),
            -int(x.get("total_link_count") or 0),
            str(x.get("group_name") or ""),
        )
    )
    gstats_fn = getattr(ctx.store, "get_export_group_stats", None)
    gstats = await asyncio.to_thread(gstats_fn) if callable(gstats_fn) else {}
    return {
        "ok": True,
        "groups": enriched,
        "items": enriched,
        "summary": {
            "authorized_groups_count": int(gstats.get("authorized_groups_count") or 0),
            "unauthorized_groups_count": int(gstats.get("unauthorized_groups_count") or 0),
            "unauthorized_netdisk_groups": int(gstats.get("unauthorized_netdisk_groups") or 0),
            "total_public_groups": int(gstats.get("total_public_groups") or 0),
            "link_groups_total": int(gstats.get("link_groups_total") or 0),
        },
    }


@router.put("/links/export-safe-groups")
async def update_export_safe_groups(request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    _ensure_store_links(ctx)
    body = await json_body(request)

    if any(k in body for k in _FORBIDDEN_BULK_KEYS):
        raise ApiError(
            400,
            "bulk_export_safe_forbidden",
            "严禁一键全选放行出口授权，请逐群显式确认",
        )

    updates = body.get("updates")
    if not isinstance(updates, list) or not updates:
        raise ApiError(400, "invalid_request", "请求体必须包含非空 updates 数组：[{group_key, export_safe}]")

    validated: list[tuple[str, bool]] = []
    for idx, item in enumerate(updates):
        if not isinstance(item, dict):
            raise ApiError(400, "invalid_request", f"updates[{idx}] 必须是 JSON 对象")
        gkey = str(item.get("group_key") or "").strip()
        exp_safe = item.get("export_safe")
        if not gkey or not isinstance(exp_safe, bool):
            raise ApiError(400, "invalid_request", f"updates[{idx}] 必须包含字符串 group_key 与布尔值 export_safe")
        grp = ctx.store.get_group(gkey)
        if grp is None:
            raise ApiError(404, "group_not_found", f"群不存在：{gkey}")
        if bool(grp.get("confidential")) and exp_safe:
            raise ApiError(
                400,
                "CONFIDENTIAL_EXPORT_FORBIDDEN",
                f"群「{grp.get('name') or gkey}」为涉密签约群（confidential=1），严禁开启出口放行",
            )
        validated.append((gkey, exp_safe))

    updated = 0
    for gkey, exp_safe in validated:
        await asyncio.to_thread(ctx.store.set_group_export_safe, gkey, exp_safe)
        updated += 1
    return {"ok": True, "updated": updated}


@router.post("/links/export")
async def export_links(request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    _ensure_store_links(ctx)
    body = await json_body(request)

    if any(k in body for k in _FORBIDDEN_EXPORT_PATH_KEYS):
        raise ApiError(
            400,
            "custom_manifest_path_forbidden",
            "禁止外部指定本地导出路径，仅允许写入受控 data/exports/netdisk_manifest.json",
        )

    fmt = str(body.get("format") or "manifest_json").strip().lower()
    if fmt not in _VALID_FORMATS:
        raise ApiError(400, "invalid_format", "format 只能是 manifest_json / csv / csv_raw / txt / bundle_md / list_md")

    raw_ids = body.get("link_ids") if "link_ids" in body else body.get("ids")
    link_ids: list[int] | None = None
    if raw_ids is not None:
        if not isinstance(raw_ids, list):
            raise ApiError(400, "invalid_link_ids", "link_ids 必须是整数数组")
        parsed_ids: list[int] = []
        for x in raw_ids:
            if isinstance(x, bool) or not isinstance(x, int) or x <= 0:
                raise ApiError(400, "invalid_link_ids", "link_ids 中的每一项都必须是正整数")
            parsed_ids.append(x)
        # 空数组视作未勾选，回退为按当前 filters 全量导出
        link_ids = parsed_ids if parsed_ids else None

    filters = _parse_export_filters(body)

    raw_limit = body.get("limit", _DEFAULT_EXPORT_LIMIT)
    if isinstance(raw_limit, bool):
        raise ApiError(400, "invalid_limit", f"limit 必须是 1~{_MAX_EXPORT_LIMIT} 之间的正整数")
    try:
        export_limit = int(raw_limit)
    except (TypeError, ValueError):
        raise ApiError(400, "invalid_limit", f"limit 必须是 1~{_MAX_EXPORT_LIMIT} 之间的正整数") from None
    if export_limit < 1 or export_limit > _MAX_EXPORT_LIMIT:
        raise ApiError(400, "invalid_limit", f"limit 必须是 1~{_MAX_EXPORT_LIMIT} 之间的正整数")

    write_local = bool(body.get("write_local_manifest", False))
    mark_exported = bool(body.get("mark_exported", False))

    # 强制走 store.links.get_exportable_links(...) 实时 NDA 双闸，绝不信任前端过滤
    pool = await asyncio.to_thread(
        _call_compatible,
        ctx.store.get_exportable_links,
        link_ids=link_ids,
        limit=export_limit,
        **filters,
    )
    items = list(pool or [])
    if not items:
        raise ApiError(
            400,
            "nda_export_blocked",
            "当前选中或筛选的条目暂无已授权公开群可导出资源",
            "请先在「出口群授权（NDA 闸）」中逐群开启公开群授权，涉密群链接会被实时双闸永久拦截",
        )

    exported_at = iso(ctx.now(), ctx.tz) or ctx.store.now_iso()
    if fmt == "manifest_json":
        target = ctx.paths.data / "exports" / "netdisk_manifest.json"
        payload, exported_ids = await asyncio.to_thread(
            _format_manifest_json,
            items,
            exported_at,
            write_local=write_local,
            export_target=target,
            allowed_root=ctx.paths.data,
        )
    elif fmt == "csv":
        payload, exported_ids = _format_csv(items, exported_at, raw_headers=False)
    elif fmt == "csv_raw":
        payload, exported_ids = _format_csv(items, exported_at, raw_headers=True)
    elif fmt == "txt":
        payload, exported_ids = _format_txt(items, exported_at)
    elif fmt == "list_md":
        payload, exported_ids = _format_list_md(items, exported_at)
    else:
        payload, exported_ids = _format_bundle_md(items, exported_at)

    if mark_exported and exported_ids:
        bulk_fn = getattr(ctx.store, "bulk_set_handled_state", None)
        if callable(bulk_fn):
            await asyncio.to_thread(_call_compatible, bulk_fn, exported_ids, "exported", public_only=True)
        else:
            for lid in exported_ids:
                await asyncio.to_thread(_call_compatible, ctx.store.set_handled_state, lid, "exported", public_only=True)

    return payload


@router.post("/links/enrich-batch")
async def enrich_links_batch(request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    """M3：后台异步增强一批公开链接（严守免费白名单与日预算硬闸，涉密链接自动跳过）。"""
    _ensure_store_links(ctx)
    enricher = _ensure_link_enricher()
    body = await json_body(request)

    raw_limit = body.get("limit", 20)
    if isinstance(raw_limit, bool) or not isinstance(raw_limit, int) or raw_limit < 1 or raw_limit > 200:
        raise ApiError(400, "invalid_limit", "limit 必须是 1~200 之间的正整数")

    mode_val = str(body.get("mode") or "auto").strip().lower()
    if mode_val not in _VALID_ENRICH_MODES:
        raise ApiError(400, "invalid_mode", "mode 只能是 auto / metadata_only / llm")

    fn = getattr(enricher, "enrich_batch", None)
    if not callable(fn):
        raise ApiError(501, "not_implemented", "缺少 link_enricher.enrich_batch 实现")

    try:
        res = await _call_maybe_async(fn, ctx.store, ctx, limit=raw_limit, mode=mode_val)
    except Exception as exc:  # noqa: BLE001
        if _is_paid_model_blocked(exc):
            raise ApiError(
                403,
                "paid_model_blocked",
                str(exc) or "自动批跑策略为 free_only，已拦截付费模型调用",
                "可在系统设置中保持免费白名单模型，或手动对单条链接发起显式深度解析",
            ) from None
        raise

    data = dict(res) if isinstance(res, dict) else {}
    raw_items = data.get("items") if isinstance(data.get("items"), list) else []
    enriched_cnt = int(data.get("enriched") or 0)
    metadata_cnt = int(data.get("metadata_enriched") if data.get("metadata_enriched") is not None else enriched_cnt)
    llm_cnt = int(data.get("llm_enriched") if data.get("llm_enriched") is not None else (data.get("ai_enriched") or 0))
    skipped_cnt = int(data.get("skipped") or 0)
    failed_cnt = int(data.get("failed") or 0)
    blocked_paid_cnt = int(data.get("blocked_paid") or 0)
    processed_cnt = int(data.get("processed") if data.get("processed") is not None else (enriched_cnt + skipped_cnt + failed_cnt))
    tokens_used = int(data.get("tokens_used") or 0)
    detail_msg = str(data.get("detail") or "").strip()

    return {
        "ok": True,
        "mode": str(data.get("mode") or mode_val),
        "processed": processed_cnt,
        "enriched": enriched_cnt,
        "metadata_enriched": metadata_cnt,
        "llm_enriched": llm_cnt,
        "ai_enriched": llm_cnt,
        "skipped": skipped_cnt,
        "failed": failed_cnt,
        "blocked_paid": blocked_paid_cnt,
        "tokens_used": tokens_used,
        "ai_skipped_reason": data.get("ai_skipped_reason"),
        "detail": detail_msg,
        "items": [_normalize_link_item(x) if isinstance(x, dict) and "norm_url" in x else x for x in raw_items],
    }


@router.get("/links/connectors/pan-workbench/status")
async def pan_workbench_status(ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    """M3：查询可选外部网盘连接器启用态与在线健康状态（开源默认关闭，不打扰社区用户）。"""
    from bureau.connectors.pan_workbench import ConnectorError, check_health

    try:
        health = await check_health(ctx)
    except ConnectorError as exc:
        raise ApiError(exc.status_code, exc.code, exc.message, exc.hint) from None
    return {"ok": True, **health}


@router.post("/links/connectors/pan-workbench/test")
async def pan_workbench_test_and_enable(request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    """原地一键开启/更新配置并测活本机《禾杨云盘工坊》连接器（复用全部配置校验与 SSRF 护栏）。"""
    from bureau.api.routes_config import _is_non_local_admin_request, apply_settings
    from bureau.connectors.pan_workbench import ConnectorError, check_health, resolve_connector_config

    body = await json_body(request)
    has_patch_fields = any(k in body for k in ("enabled", "base_url", "pan_access_token", "clear_pan_access_token"))
    should_save = bool(body.get("save", has_patch_fields))
    saved = False

    if should_save and has_patch_fields:
        pw_patch: dict[str, Any] = {}
        for k in ("enabled", "base_url", "pan_access_token", "clear_pan_access_token"):
            if k in body:
                pw_patch[k] = body[k]
        apply_settings(
            ctx,
            {"connectors": {"pan_workbench": pw_patch}},
            remote_request=_is_non_local_admin_request(request, ctx),
        )
        ctx.overview_cache.clear()
        ctx.bus.publish("overview.dirty", {})
        saved = True
        try:
            health = await check_health(ctx)
        except ConnectorError as exc:
            raise ApiError(exc.status_code, exc.code, exc.message, exc.hint) from None
        return {"ok": True, "saved": saved, **health}

    # 仅测试连接（不改配置）
    cur = resolve_connector_config(ctx)
    temp_cfg: dict[str, Any] = {
        "connectors": {
            "pan_workbench": {
                "enabled": True if body.get("enabled") is None else bool(body.get("enabled")),
                "base_url": str(body.get("base_url") or cur["base_url"]),
                "timeout_sec": cur["timeout_sec"],
            }
        },
        "secrets": {
            "connectors": {
                "pan_workbench": {
                    "pan_access_token": str(body.get("pan_access_token") if body.get("pan_access_token") is not None else cur["pan_access_token"]),
                }
            }
        },
    }
    try:
        health = await check_health(temp_cfg)
    except ConnectorError as exc:
        raise ApiError(exc.status_code, exc.code, exc.message, exc.hint) from None
    return {"ok": True, "saved": False, **health}


@router.post("/links/connectors/pan-workbench/check-and-relay")
async def pan_workbench_check_and_relay(request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    """M3：可选外部网盘连接器测活并四线分流（支持显式 link_ids 或按当前 filters 自动捞取合规网盘）。"""
    from bureau.connectors.pan_workbench import ConnectorError, check_and_relay, resolve_connector_config

    _ensure_store_links(ctx)
    if not resolve_connector_config(ctx)["enabled"]:
        raise ApiError(
            400,
            "connector_disabled",
            "可选外部网盘连接器尚未启用",
            "请先在「系统设置 → 链接拓展与可选连接器」或本页一键对接弹窗中开启后再试",
        )

    body = await json_body(request)
    raw_ids = body.get("link_ids")
    has_filters = isinstance(body.get("filters"), dict) or bool(body.get("use_filters"))
    if raw_ids is not None and (not isinstance(raw_ids, list) or len(raw_ids) > 0 or not has_filters):
        link_ids = _parse_positive_link_ids(raw_ids, required=True)
    elif has_filters:
        filters = _parse_export_filters(body)
        filters["kind"] = "netdisk"
        pool = await asyncio.to_thread(
            _call_compatible,
            ctx.store.get_exportable_links,
            limit=200,
            **filters,
        )
        link_ids = [int(r["id"]) for r in (pool or []) if r.get("id") is not None]
        if not link_ids:
            return {
                "ok": True,
                "dry_check_only": bool(body.get("dry_check_only", False)),
                "matched_count": 0,
                "task_id": None,
                "core_relayed": [],
                "extended_checked": [],
                "skipped_blocked": [],
                "detail": "当前筛选条件下暂无已授权公开群的可发送网盘链接",
            }
    else:
        link_ids = _parse_positive_link_ids(raw_ids, required=True)

    raw_targets = body.get("target_providers")
    target_providers: list[str] | None = None
    if raw_targets is not None:
        if not isinstance(raw_targets, list) or not all(isinstance(x, str) and x.strip() for x in raw_targets):
            raise ApiError(400, "invalid_target_providers", "target_providers 必须是非空字符串数组")
        target_providers = [x.strip().lower() for x in raw_targets]

    dry_check_only = bool(body.get("dry_check_only", False))
    inspect_tree = body.get("inspect_tree")
    if inspect_tree is not None and not isinstance(inspect_tree, bool):
        raise ApiError(400, "invalid_request", "inspect_tree 必须是布尔值")
    force = bool(body.get("force", False))

    try:
        res = await check_and_relay(
            ctx.store,
            ctx,
            link_ids=link_ids,
            target_providers=target_providers,
            dry_check_only=dry_check_only,
            inspect_tree=inspect_tree,
            force=force,
        )
    except ConnectorError as exc:
        raise ApiError(exc.status_code, exc.code, exc.message, exc.hint) from None
    if isinstance(res, dict):
        res.setdefault("matched_count", len(link_ids))
    return res


@router.post("/links/connectors/pan-workbench/import-sources")
async def pan_workbench_import_sources(request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    """M3 轨 3：扩充外部搜盘聚合站（pan_search）与 Telegram 频道（tg_channel），支持先探测预览后确认注册。"""
    from bureau.connectors.pan_workbench import ConnectorError, import_sources, resolve_connector_config

    _ensure_store_links(ctx)
    if not resolve_connector_config(ctx)["enabled"]:
        raise ApiError(
            400,
            "connector_disabled",
            "可选外部网盘连接器尚未启用",
            "请先在「系统设置 → 链接拓展与可选连接器」中开启后再试",
        )

    body = await json_body(request)
    link_ids = _parse_positive_link_ids(body.get("link_ids"), required=True)
    confirm_register = bool(body.get("confirm_register", False))

    try:
        res = await import_sources(
            ctx.store,
            ctx,
            link_ids=link_ids,
            confirm_register=confirm_register,
        )
    except ConnectorError as exc:
        raise ApiError(exc.status_code, exc.code, exc.message, exc.hint) from None
    return res


@router.post("/links/connectors/pan-workbench/github-bundle")
async def pan_workbench_github_bundle(request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    """M3 轨 4：为已授权公开且绿灯合规的 GitHub 项目生成开源打包清单（含 来源声明.txt 与 Release 直链）。"""
    from bureau.connectors.pan_workbench import build_github_bundle_manifest

    _ensure_store_links(ctx)
    body = await json_body(request)
    raw_ids = body.get("link_ids")
    link_ids = _parse_positive_link_ids(raw_ids, required=False) if raw_ids is not None else None
    allow_review = bool(body.get("allow_review", False))
    return await asyncio.to_thread(
        build_github_bundle_manifest,
        ctx.store,
        link_ids=link_ids,
        allow_review=allow_review,
    )


@router.get("/links/{link_id:int}")
async def get_link_detail(
    link_id: int,
    confidential: str | None = None,
    ctx: AppContext = Depends(get_ctx),
) -> dict[str, Any]:
    assert_public_only(confidential, "公开链接详情接口严禁访问涉密数据")
    _ensure_store_links(ctx)
    getter = getattr(ctx.store, "get_link", None)
    if callable(getter):
        item = await asyncio.to_thread(_call_compatible, getter, link_id, public_only=True)
    else:
        res = await asyncio.to_thread(ctx.store.query_links, limit=1, offset=0)
        rows = res.get("items") if isinstance(res, dict) else res[0]
        item = next((r for r in rows if int(r.get("id") or 0) == link_id), None)
    if item is None:
        raise ApiError(404, "link_not_found", f"链接不存在或受 NDA 隔离保护：{link_id}")
    normed = _normalize_link_item(item)
    get_mentions = getattr(ctx.store, "get_link_mentions", None)
    if callable(get_mentions) and not normed.get("mentions"):
        normed["mentions"] = await asyncio.to_thread(_call_compatible, get_mentions, link_id, public_only=True)
    get_children = getattr(ctx.store, "get_child_links", None)
    if callable(get_children) and not normed.get("child_links"):
        children = [_normalize_link_item(c) for c in await asyncio.to_thread(_call_compatible, get_children, link_id, public_only=True)]
        normed["child_links"] = children
        normed["sub_links"] = children
    return {"ok": True, "item": normed}


@router.post("/links/{link_id:int}/state")
async def update_link_state(link_id: int, request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    _ensure_store_links(ctx)
    body = await json_body(request)
    state = str(body.get("handled_state") or "").strip().lower()
    if state not in _VALID_STATES:
        raise ApiError(400, "invalid_state", "handled_state 必须是 new / exported / ignored")
    try:
        res = await asyncio.to_thread(_call_compatible, ctx.store.set_handled_state, link_id, state, public_only=True)
    except KeyError:
        raise ApiError(404, "link_not_found", f"链接不存在或受 NDA 隔离保护：{link_id}") from None
    except ValueError as exc:
        raise ApiError(400, "invalid_state", str(exc)) from None
    if res is False or res is None:
        raise ApiError(404, "link_not_found", f"链接不存在：{link_id}")
    return {"ok": True, "link_id": link_id, "handled_state": state}


@router.post("/links/{link_id:int}/enrich")
async def enrich_single_link_route(
    link_id: int,
    request: Request,
    confidential: str | None = None,
    ctx: AppContext = Depends(get_ctx),
) -> dict[str, Any]:
    """M3：触发单条公开链接的深度解析（涉密返回 404，严禁外发请求）。"""
    assert_public_only(confidential, "公开链接深度解析接口严禁访问涉密数据")
    _ensure_store_links(ctx)
    existing = await asyncio.to_thread(_call_compatible, ctx.store.get_link, link_id, public_only=True)
    if existing is None:
        raise ApiError(404, "link_not_found", f"链接不存在或受 NDA 隔离保护：{link_id}")

    enricher = _ensure_link_enricher()
    fn = getattr(enricher, "enrich_single_link", None)
    if not callable(fn):
        raise ApiError(501, "not_implemented", "缺少 link_enricher.enrich_single_link 实现")

    body = await json_body(request)
    user_explicit = bool(body.get("user_explicit", False))

    try:
        res = await _call_maybe_async(fn, ctx.store, ctx, link_id, user_explicit=user_explicit)
    except Exception as exc:  # noqa: BLE001
        if _is_paid_model_blocked(exc):
            raise ApiError(
                403,
                "paid_model_blocked",
                str(exc) or "当前策略仅允许免费白名单模型，已拦截付费模型调用",
                "请手动勾选显式单条解析并确认费率，或切换至免费白名单模型",
            ) from None
        raise

    res_dict = dict(res) if isinstance(res, dict) else {}
    refreshed = await asyncio.to_thread(_call_compatible, ctx.store.get_link, link_id, public_only=True)
    raw_item = refreshed or (res_dict.get("item") if isinstance(res_dict.get("item"), dict) else existing)
    normed = _normalize_link_item(raw_item)
    meta = _as_dict(normed.get("meta"))

    warnings = _as_list(res_dict.get("warnings") or res_dict.get("readme_warnings") or meta.get("readme_warnings"))
    article_card = res_dict.get("article_card") if res_dict.get("article_card") is not None else meta.get("article_card")
    site_profile = res_dict.get("site_profile") if res_dict.get("site_profile") is not None else meta.get("site_profile")
    if warnings and "readme_warnings" not in meta:
        meta["readme_warnings"] = warnings
    if article_card is not None and "article_card" not in meta:
        meta["article_card"] = article_card
    if site_profile is not None and "site_profile" not in meta:
        meta["site_profile"] = site_profile
    normed["meta"] = meta
    if warnings:
        normed["readme_warnings"] = warnings
    if article_card is not None:
        normed["article_card"] = article_card
    if site_profile is not None:
        normed["site_profile"] = site_profile

    get_children = getattr(ctx.store, "get_child_links", None)
    if callable(get_children):
        children = [_normalize_link_item(c) for c in await asyncio.to_thread(_call_compatible, get_children, link_id, public_only=True)]
        normed["child_links"] = children
        normed["sub_links"] = children
        child_count = len(children)
    else:
        child_count = int(res_dict.get("child_count") or normed.get("child_count") or 0)

    return {
        "ok": True,
        "item": normed,
        "warnings": warnings,
        "estimated_cost_note": str(res_dict.get("estimated_cost_note") or ""),
        "article_card": article_card,
        "site_profile": site_profile,
        "child_count": child_count,
        "enrich_status": str(res_dict.get("enrich_status") or normed.get("enrich_status") or "done"),
    }


@router.get("/links/{link_id:int}/license-notice")
async def get_link_license_notice(
    link_id: int,
    confidential: str | None = None,
    ctx: AppContext = Depends(get_ctx),
) -> dict[str, Any]:
    """M3：为公开链接生成规范的开源协议与非官方免责声明 `来源声明.txt`（涉密返回 404）。"""
    from bureau.connectors.pan_workbench import build_fallback_license_notice

    assert_public_only(confidential, "公开协议声明接口严禁访问涉密数据")
    _ensure_store_links(ctx)
    item = await asyncio.to_thread(_call_compatible, ctx.store.get_link, link_id, public_only=True)
    if item is None:
        raise ApiError(404, "link_not_found", f"链接不存在或受 NDA 隔离保护：{link_id}")
    normed = _normalize_link_item(item)
    content = build_fallback_license_notice(normed)
    return {
        "ok": True,
        "link_id": link_id,
        "filename": "来源声明.txt",
        "content": content,
    }
