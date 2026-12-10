"""阶段 10 render（v2，docs/V2_KNOWLEDGE.md §3.1、§4）：
- 图片复制到 data/reports/<date>/<report_id>_assets/，HTML 和 Markdown 用相对路径引用；
- full_md（按 12 个板块分节）、sections、articles（§3.2 模板的 body_md）、resources、media、分群摘要；
- 自包含 HTML（左侧板块标签页，纯 CSS 切换）；
- 推送版 summary_md / summary_text（§3.5）。
文件写入 data/reports/<date>/<report_id>.{md,html,json}。
"""

from __future__ import annotations

import asyncio
import re
import shutil
from pathlib import Path
from typing import Any

from bureau.contracts import ArticleBrief, HeadlineBrief, PLATFORM_LABELS, Platform, ReportPayload, ResourceBrief
from bureau.core.reportfiles import assets_dir_for, write_report_files
from bureau.core.timeutil import iso
from bureau.pipeline.models import RunContext, StageResult
from bureau.pipeline.render_page import render_page
from bureau.pipeline.report_model import build_context, item_dto
from bureau.pipeline.risk import has_risk, policy_of
from bureau.pipeline.score import report_day
from bureau.pipeline.sections import build_sections, full_markdown, section_markdown
from bureau.pipeline.summary import build_summary, summary_meta

IMG_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
VID_EXT = {".mp4", ".webm", ".mov", ".m4v"}
DOC_EXT = {".pdf", ".docx", ".xlsx", ".pptx", ".txt", ".md", ".csv"}


def _allowed_roots(rc: RunContext) -> list[Path]:
    """只从这些目录复制媒体（取回的媒体缓存、演示素材），不跟随任意路径。"""
    return [rc.app.paths.media_cache.resolve(), rc.app.paths.demo_media.resolve()]


def copy_assets(rc: RunContext, assets: Path) -> int:
    """把取回的公开图片/视频（含关键帧缩略图）/文档复制到报告的 assets 目录。严禁复制涉密媒体。"""
    roots = _allowed_roots(rc)
    conf_root = (rc.app.paths.media_cache / "confidential").resolve()
    n = 0
    for m in rc.media:
        if int(m.get("confidential") or 0) or int(getattr(rc.by_ref.get(m.get("ref", "")), "confidential", 0)):
            continue
        if not m.get("ok") or not m.get("path"):
            continue
        src = Path(m["path"]).resolve()
        if src == conf_root or conf_root in src.parents:
            continue
        allowed = IMG_EXT if m["kind"] == "image" else (VID_EXT if m["kind"] == "video" else DOC_EXT)
        if src.suffix.lower() not in allowed or not src.is_file() or not any(r in src.parents for r in roots):
            continue
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{m['ref']}{src.suffix.lower()}")
        assets.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, assets / name)
        m["asset_name"] = name
        m["url"] = f"/api/reports/{rc.report['id']}/assets/{name}"
        if m["kind"] in ("image", "video"):                # 图片与视频正文内联，文档供下载
            m["asset"] = f"{assets.name}/{name}"
        # 视频伴随复制关键帧缩略图 poster
        if m["kind"] == "video" and m.get("poster_path"):
            psrc = Path(str(m["poster_path"])).resolve()
            if (
                psrc != conf_root
                and conf_root not in psrc.parents
                and psrc.suffix.lower() in IMG_EXT
                and psrc.is_file()
                and any(r in psrc.parents for r in roots)
            ):
                pname = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{m['ref']}_poster{psrc.suffix.lower()}")
                shutil.copyfile(psrc, assets / pname)
                m["poster_asset_name"] = pname
                m["poster_asset"] = f"{assets.name}/{pname}"
                m["poster_url"] = f"/api/reports/{rc.report['id']}/assets/{pname}"
        n += 1
    return n


def build_payload(rc: RunContext, ctx: dict[str, Any], v2: dict[str, Any], assets: Path | None) -> ReportPayload:
    r = rc.report
    heads = [HeadlineBrief(title=it.title, hook=it.hook, category=it.category, score=it.score, trend=it.trend,  # type: ignore[arg-type]
                           sources=[f"{PLATFORM_LABELS[Platform(s['platform'])]}·{s['group_name']}" for s in it.sources[:3]],
                           risk_flags=it.risk_flags, links=[x["url"] for x in it.links])
             for it in ctx["heads"]]
    arts = [ArticleBrief(id=a["id"], seq=a["seq"], title=a["title"], hook=a["hook"], category=a["category"],
                         body_md=a["body_md"], risk_flags=a["risk_flags"], risk_note=a.get("risk_note"),
                         sources=a["source_lines"], image_paths=a["images"], kb_id=a.get("kb_id"))
            for a in v2["articles"]]
    res = [ResourceBrief(**{k: x[k] for k in ("kind", "title", "url", "code", "meta", "note", "shared_by", "group_name",
                                              "sent_at") if k in x}) for x in v2["resources"]]
    return ReportPayload(report_id=r["id"], run_id=rc.run_id, title=r["title"], date_label=r["date_label"],
                         window_label=r["window_label"], summary_md=r["summary_md"], summary_text=r["summary_text"],
                         full_md=r["full_md"], html_path=(r.get("files") or {}).get("html"),
                         dashboard_url=ctx["dashboard_url"], headlines=heads,
                         stats={k: rc.stats.get(k) for k in ("messages_raw", "messages_clean", "snr", "speakers", "by_platform")},
                         articles=arts, resources=res, sections=dict(v2["sections"]),
                         assets_dir=str(assets) if assets is not None and assets.is_dir() else None, doc_links={})


async def run(rc: RunContext) -> StageResult:
    # 闸 2：公开风向标（confidential=0）与红锁水印涉密内参（confidential=1）彻底分拆渲染
    pub_items = [it for it in rc.items if not int(getattr(it, "confidential", 0))]
    conf_items = [it for it in rc.items if int(getattr(it, "confidential", 0))]
    ctx = build_context(rc, items_override=pub_items, confidential=0)
    report_id = ctx["report_id"]
    rc.report["id"] = report_id
    day = report_day(rc)
    assets = assets_dir_for(rc.app.paths.reports / day / f"{report_id}.html", report_id)
    copied = await asyncio.to_thread(copy_assets, rc, assets)
    model = build_sections(rc, ctx["items"], report_id, confidential=0)
    sections = section_markdown(model)
    full_md = full_markdown(ctx["title"], ctx["header"], rc.demo, model, confidential=0)
    html_text = render_page(ctx, model)
    policy = policy_of(rc)
    items = [item_dto(it, report_id, policy) for it in ctx["items"]]
    risky = sum(1 for it in ctx["items"] if has_risk(it.risk_flags))
    groups = [g.get("alias") or g["name"] for g in rc.groups
              if not int(g.get("confidential") or 0) and any(s["group_key"] == g["key"] for it in ctx["items"]
                                                             for s in it.sources)] or [g["name"] for g in rc.stats.get("top_groups", [])]
    meta = summary_meta(groups=groups, date_label=ctx["date_label"], titles=[a["title"] for a in model["articles"]],
                        resources=model["resources"], risky=risky, dashboard_url=ctx["dashboard_url"],
                        dashboard_base=rc.app.dashboard_url(), demo=rc.demo,
                        warnings=list(getattr(rc, "collect_warnings", []) or []))
    summary_md, summary_text = build_summary(meta)
    v2 = {"version": 2, "sections": sections, "section_counts": model["counts"], "articles": model["articles"],
          "resources": model["resources"], "media": model["media"], "groups": rc.digests,
          "summary": rc.v2.get("summary", ""), "summary_meta": meta, "doc_links": {},
          "risk_policy": policy, "privacy_dropped": int(rc.v2.get("privacy_dropped") or 0),
          "collect_warnings": list(getattr(rc, "collect_warnings", []) or []),
          "collect_notices": list(getattr(rc, "collect_notices", []) or []),
          "assets": copied, "confidential": 0}
    rc.report.update({
        "id": report_id, "run_id": rc.run_id, "title": ctx["title"], "date_label": ctx["date_label"],
        "window_label": ctx["window_label"], "window_start": iso(rc.start, rc.tz), "window_end": iso(rc.end, rc.tz),
        "is_demo": rc.demo, "dry_run": rc.dry_run, "confidential": 0, "created_at": rc.app.store.now_iso(),
        "headlines": [{"title": it.title, "category": it.category, "score": it.score} for it in ctx["heads"]],
        "judgments": [{"text": j["text"], "basis": j.get("basis", ""), "item_ids": j.get("item_ids", [])}
                      for j in rc.judgments],
        "stats": rc.stats, "full_md": full_md, "summary_md": summary_md, "summary_text": summary_text,
        "items": items, "v2_data": v2,
    })
    json_obj = {k: v for k, v in rc.report.items() if k != "files"}
    json_obj["header"] = ctx["header"]
    files = await asyncio.to_thread(write_report_files, rc.app.paths.reports, day, report_id,
                                    md=full_md, html_text=html_text, json_obj=json_obj)
    rc.report["files"] = files
    rc.payload = build_payload(rc, ctx, v2, assets if copied else None)

    # 涉密签约群（confidential=1）独立输出红锁水印涉密内参，绝不混入公开风向标与公开外发通道
    if conf_items:
        nda_id = f"{report_id}-nda"
        c_ctx = build_context(rc, items_override=conf_items, confidential=1, report_id_override=nda_id)
        c_model = build_sections(rc, c_ctx["items"], nda_id, confidential=1)
        c_sections = section_markdown(c_model)
        c_full_md = full_markdown(c_ctx["title"], c_ctx["header"], rc.demo, c_model, confidential=1)
        c_html = render_page(c_ctx, c_model)
        c_items = [item_dto(it, nda_id, policy) for it in c_ctx["items"]]
        c_v2 = {"version": 2, "sections": c_sections, "section_counts": c_model["counts"],
                "articles": c_model["articles"], "resources": c_model["resources"], "media": c_model["media"],
                "groups": [], "summary": "涉密签约群内参，严禁外传。", "doc_links": {},
                "risk_policy": policy, "confidential": 1, "watermark": True}
        rc.confidential_report = {
            "id": nda_id, "run_id": rc.run_id, "title": c_ctx["title"], "date_label": c_ctx["date_label"],
            "window_label": c_ctx["window_label"], "window_start": iso(rc.start, rc.tz), "window_end": iso(rc.end, rc.tz),
            "is_demo": rc.demo, "dry_run": rc.dry_run, "confidential": 1, "created_at": rc.app.store.now_iso(),
            "headlines": [{"title": it.title, "category": it.category, "score": it.score} for it in c_ctx["heads"]],
            "judgments": [], "stats": c_ctx["stats"], "full_md": c_full_md,
            "summary_md": f"🔒 涉密签约群内参（{len(c_items)} 条，仅限本地查阅）",
            "summary_text": f"涉密签约群内参（{len(c_items)} 条，仅限本地查阅）",
            "items": c_items, "v2_data": c_v2,
        }
        c_json = {k: v for k, v in rc.confidential_report.items() if k != "files"}
        c_json["header"] = c_ctx["header"]
        rc.confidential_report["files"] = await asyncio.to_thread(
            write_report_files, rc.app.paths.reports, day, nda_id,
            md=c_full_md, html_text=c_html, json_obj=c_json,
        )
        rc.log.info("WRITER", f"涉密签约群内参已独立生成红锁水印报告：{nda_id}（{len(c_items)} 条）", "render",
                    confidential=1)

    c = model["counts"]
    rc.log.info("WRITER", f"报告已排版：12 个板块，专题 {c['articles']} 篇、资源 {c['resources']} 条、提示词 {c['prompts']} 段、"
                          f"风险 {c['risks']} 条、图片与文档 {c['media']} 个（复制图片 {copied} 张）；推送版 {len(summary_md)} 字",
                "render")
    return StageResult(metrics={"items": len(items), "confidential_items": len(conf_items),
                                "headlines": len(ctx["heads"]), "features": c["articles"],
                                "resources": c["resources"], "prompts": c["prompts"], "risks": c["risks"],
                                "media": c["media"], "assets": copied, "full_md_chars": len(full_md),
                                "summary_chars": len(summary_md), "html_kb": round(len(html_text.encode("utf-8")) / 1024, 1)},
                       message=f"{len(full_md):,} 字 · 专题 {c['articles']}")
