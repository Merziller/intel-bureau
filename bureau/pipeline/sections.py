"""报告的 12 个板块（docs/V2_KNOWLEDGE.md §3.1，key 与顺序固定）。

每个板块是一组块（mdblocks），同时渲染成 Markdown（sections[key]、full_md）和 HTML（render_html）。
同时生成 API 的 v2 字段：articles（ArticleDTO）、resources（ResourceDTO）、media（MediaDTO）、groups、section_counts。
所有计数、序号由代码算；提示词、链接、提取码来自核验阶段从数据库原文截取的内容。
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

from bureau.core.constants import (CONFIDENTIAL_WATERMARK, DISCLAIMER, ILLEGAL_NOTE, RESOURCE_GROUPS,
                                   SECTION_KEYS, SECTION_TITLES)
from bureau.core.store.links import NOT_CONFIDENTIAL_SQL
from bureau.core.textutil import fmt_int, truncate
from bureau.pipeline import mdblocks as mb
from bureau.pipeline.compose_article import (KIND_LABELS, _netdisk_status_label, _video_meta_text,
                                             article_blocks, plat_label, src_line, when)
from bureau.pipeline.models import Item, RunContext
from bureau.pipeline.report_model import confidential_stats_of
from bureau.pipeline.risk import has_risk, is_illegal


def is_risky(it: Item) -> bool:
    return has_risk(it.risk_flags) or it.category.startswith("08") or bool(it.unverified)


def flags_text(flags: list[str]) -> str:
    return "".join(f"〔{f}〕" for f in flags)


def who(x: dict[str, Any]) -> str:
    return " · ".join(s for s in (x.get("sender") or x.get("shared_by") or "", x.get("group_name") or "",
                                  when(x.get("sent_at"))) if s)


def legal(items: list[Item]) -> list[Item]:
    return [it for it in items if not is_illegal(it)]


def _url_match_key(url: str) -> str:
    """大小写保留 path/query、仅规整 scheme/host 与尾斜杠，用于回查 extracted_links 换链状态。"""
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        sp = urlsplit(raw)
    except ValueError:
        return raw.rstrip("/")
    path = sp.path.rstrip("/") if sp.path != "/" else "/"
    q = f"?{sp.query}" if sp.query else ""
    return f"{sp.scheme.lower()}://{sp.netloc.lower()}{path}{q}"


def _lookup_public_netdisk_sync(store: Any, urls: list[str]) -> dict[str, dict[str, Any]]:
    """仅对公开报告，从本机 extracted_links（带实时 NDA 一票否决）批量回查 pan_workbench 轨 1 换链状态。"""
    db = getattr(store, "db", None)
    if db is None or not urls:
        return {}
    clean_urls = [str(u or "").strip() for u in urls if str(u or "").strip()]
    if not clean_urls:
        return {}
    variants: set[str] = set()
    for u in clean_urls:
        variants.add(u)
        variants.add(u.rstrip("/"))
        variants.add(_url_match_key(u))
    q_list = [v for v in variants if v]
    if not q_list:
        return {}
    out: dict[str, dict[str, Any]] = {}
    try:
        for i in range(0, len(q_list), 200):
            chunk = q_list[i : i + 200]
            ph = ",".join("?" for _ in chunk)
            rows = db.query(
                f"SELECT l.norm_url, l.final_url, l.external_sync_json FROM extracted_links l "
                f"WHERE l.external_sync_json IS NOT NULL AND l.external_sync_json != '' "
                f"AND (l.norm_url IN ({ph}) OR l.final_url IN ({ph})) "
                f"AND {NOT_CONFIDENTIAL_SQL}",
                tuple(chunk) + tuple(chunk),
            )
            for row in rows:
                raw_sync = row.get("external_sync_json")
                try:
                    ext = json.loads(raw_sync) if isinstance(raw_sync, str) else (raw_sync or {})
                except (TypeError, ValueError):
                    continue
                if not isinstance(ext, dict):
                    continue
                for col in (row.get("norm_url"), row.get("final_url")):
                    if col:
                        out[str(col).strip()] = ext
                        out[_url_match_key(str(col))] = ext
    except Exception:                                        # noqa: BLE001  兼容精简/Mock store
        return {}
    return out


def _hydrate_items_netdisk_sync(store: Any, items: list[Item], *, confidential: int = 0) -> None:
    """在生成专题正文与资源池前，将本机 extracted_links 中已完成轨 1 换链的状态回填到公开网盘链接。"""
    if int(confidential) or store is None:
        return
    nd_urls = [
        str(x.get("url") or "").strip()
        for it in legal(items)
        if not int(getattr(it, "confidential", 0))
        for x in it.links
        if (x.get("kind") or "other") == "netdisk" and str(x.get("url") or "").strip()
    ]
    sync_map = _lookup_public_netdisk_sync(store, nd_urls)
    if not sync_map:
        return
    for it in legal(items):
        if int(getattr(it, "confidential", 0)):
            continue
        for x in it.links:
            if (x.get("kind") or "other") != "netdisk":
                continue
            u = str(x.get("url") or "").strip()
            ext = sync_map.get(u) or sync_map.get(_url_match_key(u))
            if not ext:
                continue
            meta = dict(x.get("meta") or {})
            meta["external_sync"] = ext
            pw = ext.get("pan_workbench") if isinstance(ext.get("pan_workbench"), dict) else {}
            if str(pw.get("relay_status") or "").strip().lower() in ("relayed", "completed", "done", "success"):
                meta["monetize_ready"] = True
                meta["monetized"] = True
            x["meta"] = meta


# ---------------- 资源库 ----------------
def collect_resources(items: list[Item], *, store: Any = None, confidential: int = 0) -> list[dict[str, Any]]:
    if store is not None and not int(confidential):
        _hydrate_items_netdisk_sync(store, items, confidential=confidential)
    seen: set[str] = set()
    out = []
    for it in legal(items):
        for x in it.links:
            k = x["url"].strip().rstrip("/").lower()
            if k in seen:
                continue
            seen.add(k)
            meta = dict(x.get("meta") or {})
            kind = x.get("kind") or "other"
            d: dict[str, Any] = {"kind": kind, "title": x.get("title") or x["url"], "url": x["url"],
                                 "meta": meta, "note": x.get("description") or it.title,
                                 "shared_by": x.get("shared_by"), "group_name": x.get("group_name"),
                                 "sent_at": x.get("sent_at"), "item_id": it.id, "risk_flags": list(it.risk_flags)}
            if x.get("code"):
                d["code"] = x["code"]
            if kind == "netdisk":
                st_label, st_cls = _netdisk_status_label(d)
                d["monetize_status"] = "ready" if st_cls == "ready" else "pending_wash"
                d["monetize_label"] = st_label
            out.append({k2: v for k2, v in d.items() if v is not None})
    return out


def _res_bullet(kind: str, r: dict[str, Any]) -> list[Any]:
    """无宽表手机适配：全部采用 <ul><li> + 管道符「｜」（<table>=0）。"""
    m = r.get("meta") or {}
    seg: list[Any] = [mb.link(truncate(r["title"], 44), r["url"])]
    if has_risk(r.get("risk_flags") or []):
        seg.append(" ⚠")
    if kind == "github":
        parts = []
        if m.get("stars") not in (None, ""):
            parts.append(f"★ {m['stars']}")
        if m.get("language"):
            parts.append(str(m["language"]))
        if r.get("note"):
            parts.append(truncate(r["note"], 44))
        for p in parts:
            seg.append(f" ｜ {p}")
    elif kind == "x":
        if m.get("author"):
            seg.append(f" ｜ {m['author']}")
        if m.get("likes") not in (None, "") or m.get("retweets") not in (None, ""):
            seg.append(f" ｜ 赞 {m.get('likes', '—')} / 转 {m.get('retweets', '—')}")
        if r.get("note"):
            seg.append(f" ｜ {truncate(r['note'], 44)}")
    elif kind == "wechat_article":
        if m.get("author"):
            seg.append(f" ｜ {m['author']}")
        if m.get("words") not in (None, ""):
            seg.append(f" ｜ {m['words']} 字")
        if r.get("note"):
            seg.append(f" ｜ {truncate(r['note'], 44)}")
    elif kind == "netdisk":
        prov = str(m.get("provider") or "网盘")
        seg.append(f" ｜ {prov}")
        if r.get("code"):
            seg += [" ｜ 提取码 ", ("code", r["code"])]
        st_label, st_cls = _netdisk_status_label(r)
        seg += [" ｜ ", mb.pill(st_label, st_cls)]
        if r.get("note"):
            seg.append(f" ｜ {truncate(r['note'], 36)}")
    else:
        seg.append(f" ｜ {KIND_LABELS.get(r['kind'], '其它')}")
        if r.get("note"):
            seg.append(f" ｜ {truncate(r['note'], 44)}")
    w = who(r)
    if w:
        seg += [" ｜ ", mb.pill(w, "src")]
    return seg


def resources_blocks(resources: list[dict[str, Any]], *, core_only: bool = False) -> list[mb.Block]:
    """全局资源池（四大核心池优先：GitHub / X / 公众号 / 合规网盘），全部采用 <ul><li> + 管道符「｜」，<table>=0。"""
    B: list[mb.Block] = []
    groups = RESOURCE_GROUPS[:4] if core_only else RESOURCE_GROUPS
    for key, label, kinds in groups:
        rows = [r for r in resources if r["kind"] in kinds]
        if not rows:
            continue
        heading = "合规网盘" if key == "netdisk" else label
        B.append(mb.h(3 if not core_only else 4, f"{heading}（{len(rows)}）"))
        B.append(mb.ul([_res_bullet(key, r) for r in rows[: (8 if core_only else 60)]]))
    if not B:
        return [] if core_only else mb.p("今日没有分享链接。")
    if not core_only and any(has_risk(r.get("risk_flags") or []) for r in resources):
        B.append(mb.note("⚠ 表示来自带风险标签的话题。" + DISCLAIMER, "disclaimer"))
    return B


def _risk_tail(it: Item) -> list[mb.Block]:
    return [mb.note(f"{flags_text(it.risk_flags)} {DISCLAIMER}", "disclaimer")] if has_risk(it.risk_flags) else []


# ---------------- 提示词 / SOP / 工具 / 数据 / 金句 ----------------
def prompts_blocks(items: list[Item]) -> tuple[list[mb.Block], int]:
    B: list[mb.Block] = []
    n = 0
    for it in legal(items):
        for x in it.prompts:
            n += 1
            B.append(mb.h(3, f"{n}. {x.get('purpose') or it.title}"))
            B.append(mb.note(f"{who(x)}｜话题：{it.title}" + ("" if x.get("verbatim", True) else
                                                            "｜原文含个人信息，已脱敏"), "meta"))
            B.append(mb.code(x["text"]))
            B += _risk_tail(it)
    return (B or mb.p("今日群里没有出现完整的提示词。")), n


def sops_blocks(items: list[Item]) -> tuple[list[mb.Block], int]:
    B: list[mb.Block] = []
    n = 0
    for it in legal(items):
        steps = it.sop_steps or (it.steps if len(it.steps) >= 3 else [])
        if not steps:
            continue
        n += 1
        src = "；".join(src_line(e) for e in it.evidence[:2])
        B.append(mb.h(3, f"{n}. {it.title}"))
        B.append(mb.ol(steps))
        B.append(mb.note(("群友验证过的流程" if it.sop_steps else "原文给出的步骤") + f"｜{src}", "meta"))
        B += _risk_tail(it)
    return (B or mb.p("今日没有被验证过的成套做法。")), n


def tools_blocks(items: list[Item]) -> tuple[list[mb.Block], int]:
    rows = [[t["tool"], t["scene"] or it.title, t["verdict"], who(t)] for it in legal(items) for t in it.tool_notes]
    if not rows:
        named = sorted({t for it in legal(items) for t in it.tools})
        if not named:
            return mb.p("今日没有工具与模型的实测结论。"), 0
        return [mb.note("今日没有成型的实测结论；被讨论到的工具：" + "、".join(named))], 0
    B = [mb.table(["工具 / 模型", "场景", "结论（原文）", "谁 · 时间"], rows, show=10)]
    if any(has_risk(it.risk_flags) and it.tool_notes for it in items):
        B.append(mb.note(DISCLAIMER, "disclaimer"))
    return B, len(rows)


def data_blocks(items: list[Item]) -> tuple[list[mb.Block], int]:
    rows = []
    for it in legal(items):
        for d in it.data_points:
            rows.append([d["label"] or it.title, f"{d['value']}{d['unit']}", truncate(it.title, 24), who(d)])
    if not rows:
        return mb.p("今日没有群友自述的收益或数据。"), 0
    B = [mb.note("以下数字均为群友自述，非平台口径，未经核实。", "warn"),
         mb.table(["项", "数值", "话题", "谁 · 时间"], rows, show=10)]
    if any(has_risk(it.risk_flags) and it.data_points for it in items):
        B.append(mb.note(DISCLAIMER, "disclaimer"))
    return B, len(rows)


def quotes_blocks(items: list[Item]) -> tuple[list[mb.Block], int]:
    qs = [(q, it) for it in legal(items) for q in it.quotes]
    if len(qs) < 3:                                    # 原话太少时，用头条话题的第一条证据补
        used = {q["quote"] for q, _ in qs}
        qs += [(e, it) for it in legal(items) if it.is_headline for e in it.evidence[:1] if e["quote"] not in used][:3]
    B = [mb.quote(q["quote"], f"{who(q)}｜{it.title}") for q, it in qs[:20]]
    return (B or mb.p("今日没有可摘录的原话。")), len(B)


# ---------------- 风险与踩坑 ----------------
def risks_blocks(items: list[Item]) -> tuple[list[mb.Block], int]:
    rs = [it for it in items if is_risky(it)]
    rs.sort(key=lambda it: (not is_illegal(it), it.rank))
    B: list[mb.Block] = []
    for n, it in enumerate(rs, start=1):
        inner: list[mb.Block] = [mb.h(3, f"{n}. {it.title} {flags_text(it.risk_flags)}".strip())]
        inner += mb.p(it.hook if it.hook != it.title else it.summary)
        if it.summary and it.summary != it.hook:
            inner += mb.p(truncate(it.summary, 300))
        for e in it.evidence[:2]:
            inner.append(mb.quote(e["quote"], f"{e['sender']} · {e['group_name']} · {when(e['sent_at'])}"))
        if it.unverified:
            inner.append(mb.note(f"待核实的数字：{'、'.join(it.unverified)}", "warn"))
        if is_illegal(it):
            inner.append(mb.note(ILLEGAL_NOTE, "warn"))
        elif it.is_feature:
            inner.append(mb.note([f"完整内容见专题 {it.seq:02d}「", mb.anchor(it.title, article_anchor(it.seq)), "」。"],
                                 "meta"))
        src = "、".join(f"{plat_label(s['platform'])}·{s['group_name']}" for s in it.sources[:3])
        inner.append(mb.note(f"来源：{src}", "meta"))
        inner.append(mb.note(DISCLAIMER, "disclaimer"))
        B.append(mb.card(inner, "risk illegal" if is_illegal(it) else "risk"))
    return (B or mb.p("今日没有需要特别提示的风险。")), len(rs)


def article_anchor(seq: int) -> str:
    return f"a{int(seq):02d}"


# ---------------- 图片、视频与文档 ----------------
def media_dto(m: dict[str, Any]) -> dict[str, Any]:
    d = {
        "kind": m["kind"], "name": m.get("name") or m["ref"], "url": m.get("url"),
        "poster_url": m.get("poster_url"), "duration_sec": m.get("duration_sec"),
        "width": m.get("width"), "height": m.get("height"),
        "ocr_text": m.get("ocr_text") or None,
        "summary": m.get("summary") or ("；".join(m.get("points") or []) or None), "why": m.get("why") or None,
        "group_name": m.get("group_name"), "sender": m.get("sender"), "sent_at": m.get("sent_at"),
        "article_seq": m.get("article_seq"), "note": m.get("note") or None,
    }
    return {k: v for k, v in d.items() if v not in (None, "")}


def media_blocks(media: list[dict[str, Any]]) -> list[mb.Block]:
    imgs = [m for m in media if m["kind"] == "image"]
    vids = [m for m in media if m["kind"] == "video"]
    docs = [m for m in media if m["kind"] == "file"]
    B: list[mb.Block] = []
    if imgs:
        B.append(mb.h(3, f"图片（{len(imgs)}）"))
        cards = []
        for m in imgs:
            inner: list[mb.Block] = []
            if m.get("asset"):
                inner.append(mb.img(m["asset"], m.get("name") or "群内图片"))
            pts = m.get("points") or []
            inner.append(mb.note(f"{m.get('why') or '群内图片'}｜{who(m)}", "meta"))
            if pts:
                inner.append(mb.ul(pts[:4]))
            elif m.get("note"):
                inner.append(mb.note(m["note"]))
            cards.append(mb.card(inner, "thumb"))
        B.append(mb.card(cards, "grid"))
    if vids:
        B.append(mb.h(3, f"视频（{len(vids)}）"))
        for m in vids:
            vblk = mb.video(
                m.get("asset") or "",
                poster=m.get("poster_asset") or "",
                title=m.get("name") or m["ref"],
                meta=_video_meta_text(m),
                caption=m.get("why") or m.get("note") or f"来源：{who(m)}",
            )
            B.append(mb.card([vblk], "vid"))
    if docs:
        B.append(mb.h(3, f"文档（{len(docs)}）"))
        for m in docs:
            name = m.get("name") or m["ref"]
            ext = name.rsplit(".", 1)[-1].upper() if "." in name else "文件"
            inner = [mb.h(4, f"{name}（{ext}）"), mb.note(f"{m.get('why') or '群内文件'}｜{who(m)}", "meta")]
            pts = m.get("points") or []
            inner.append(mb.ul(pts[:6]) if pts else mb.note(m.get("note") or "没有读取到正文"))
            B.append(mb.card(inner, "doc"))
    return B or mb.p("今日没有被引用的图片、视频或文档。")


# ---------------- 分群摘要 / 快讯 ----------------
def groups_blocks(digests: list[dict[str, Any]]) -> list[mb.Block]:
    B: list[mb.Block] = []
    for g in digests:
        c = g["counts"]
        inner: list[mb.Block] = [mb.h(3, f"{plat_label(g['platform'])}·{g['group_name']}"), *mb.p(g["summary"])]
        if g["highlights"]:
            inner.append(mb.ol(g["highlights"]))
        inner.append(mb.note(f"消息 {fmt_int(g['messages'])}｜链接 {c['links']}｜提示词 {c['prompts']}｜"
                             f"SOP {c['sops']}｜数据 {c['data']}", "meta"))
        B.append(mb.card(inner, "group"))
    return B or mb.p("今日没有达到摘要门槛的活跃群。")


def overview_blocks(rc: RunContext, items: list[Item], feats: list[Item], resources: list[dict[str, Any]], *,
                    confidential: int = 0) -> list[mb.Block]:
    """总览四件套：① 采集数据口径块 → ② 3~4 条今日风向速览 → ③ 编号专题直达目录 → ④ 底部四大全局资源池（<table>=0）。"""
    cval = 1 if int(confidential) else 0
    st = confidential_stats_of(rc, items) if cval else rc.stats
    groups = len(st.get("top_groups", []))
    n_res = len(resources)
    kpis = [("消息", fmt_int(st.get("messages_raw", 0))), ("群", str(groups)), ("情报", str(len(items))),
            ("专题", str(len(feats))), ("资源", str(n_res))]
    if cval:
        lead_titles = "、".join(f"「{it.title}」" for it in feats[:3])
        summary_txt = (
            f"本期涉密签约群内参统计 {groups} 个涉密群、{fmt_int(st.get('messages_clean', 0))} 条有效消息，"
            f"整理出 {len(items)} 条涉密情报、{len(feats)} 篇涉密专题"
            + (f"，重点包括{lead_titles}" if lead_titles else "")
            + "（仅限本地授权查阅，严禁外传）。"
        )
    else:
        summary_txt = rc.v2.get("summary") or "今日没有足够的信息形成总结。"
    privacy = 0 if cval else int(rc.v2.get("privacy_dropped") or 0)
    # ① 采集数据口径块
    B: list[mb.Block] = [*mb.p([("b", "一句话"), "：" + summary_txt])]
    kpi_card = mb.card([mb.card([mb.note(k, "k"), mb.note(v, "v")], "kpi") for k, v in kpis], "kpis")
    kpi_card["md"] = "数据卡：" + " · ".join(f"{k} {v}" for k, v in kpis)
    B.append(kpi_card)
    B.append(mb.note(f"数据口径：覆盖 {groups} 个活跃群｜有效消息 {fmt_int(st.get('messages_clean', 0))} / {fmt_int(st.get('messages_raw', 0))}"
                     f"（信噪比 {100 * st.get('snr', 0):.1f}%）" + (f"｜隐私内容剔除 {privacy} 条" if privacy else ""), "meta"))
    # ② 3~4 条今日风向速览
    B.append(mb.h(3, "今日风向速览"))
    if cval:
        c_trends = getattr(rc, "confidential_macro_trends", None) or []
        if c_trends:
            B.append(mb.ol([[("b", t["text"]), f"（依据：{t.get('basis') or '涉密签约群'}）"] for t in c_trends[:4]]))
        else:
            heads = [it for it in items if it.is_headline] or items[:3]
            if heads:
                B.append(mb.ol([
                    [("b", it.title), f"（涉密群来源：{'、'.join(s['group_name'] for s in it.sources[:3]) or '涉密签约群'}）"]
                    for it in heads[:4]
                ]))
            else:
                B += mb.p("涉密签约群内参独立成册，不混入公开风向标趋势判断。")
    elif rc.judgments:
        B.append(mb.ol([[("b", j["text"]), f"（依据：{j.get('basis') or '—'}）"] for j in rc.judgments[:4]]))
    else:
        B += mb.p("今日没有足够的信息形成判断。")
    # ③ 编号专题直达目录
    B.append(mb.h(3, f"今日 {len(feats)} 篇专题直达目录"))
    if feats:
        B.append(mb.ol([[
            mb.anchor(f"{it.seq:02d}. {it.article.get('title') or it.title}", article_anchor(it.seq)),
            f" ｜ {it.category}",
            *([" ｜ ", mb.pill("排障备忘录", "memo")] if getattr(it, "is_memo", False) else []),
            *([f" ｜ {flags_text(it.risk_flags)}"] if it.risk_flags else []),
        ] for it in feats]))
    else:
        B += mb.p("今日没有适合写成专题的话题。")
    # ④ 底部四大全局资源池（全部 <ul><li> + 管道符「｜」，<table>=0）
    pool_blocks = resources_blocks(resources, core_only=True)
    if pool_blocks:
        B.append(mb.h(3, "今日四大全局资源池"))
        B.extend(pool_blocks)
    return B


def article_dto(it: Item, report_id: str) -> dict[str, Any]:
    art = it.article
    cval = 1 if int(getattr(it, "confidential", 0)) else 0
    if cval:
        aid = f"{report_id}-a{it.seq:02d}" if report_id.endswith("-nda") else f"{report_id}-nda-a{it.seq:02d}"
    else:
        aid = f"{report_id}-a{it.seq:02d}"
    videos = [
        {
            "name": m.get("name") or m["ref"],
            "url": m.get("url"),
            "poster_url": m.get("poster_url"),
            "duration_sec": m.get("duration_sec"),
            "width": m.get("width"),
            "height": m.get("height"),
            "why": m.get("why") or "",
            "sender": m.get("sender") or "",
            "group_name": m.get("group_name") or "",
            "sent_at": m.get("sent_at") or "",
        }
        for m in it.media
        if m.get("kind") == "video" and (m.get("url") or m.get("poster_url"))
    ]
    return {"id": aid, "seq": it.seq, "title": art.get("title") or it.title,
            "hook": art.get("hook") or it.hook, "category": it.category, "body_md": art.get("body_md", ""),
            "risk_flags": list(it.risk_flags), "risk_note": art.get("risk_note") or None,
            "arbitrage_score": float(getattr(it, "arbitrage_score", 0.0)),
            "compliance_risk_score": float(getattr(it, "compliance_risk_score", 0.0)),
            "confidential": cval,
            "is_memo": bool(getattr(it, "is_memo", False) or art.get("is_memo")),
            "outline": list(getattr(it, "outline", None) or []),
            "sources": [{"group_name": s["group_name"], "platform": s["platform"], "sender": s["sender"],
                         "sent_at": s["sent_at"]} for s in art.get("sources") or []],
            "source_lines": [src_line(s) for s in (art.get("sources") or [])[:6]],
            "images": [m["asset_name"] for m in it.media if m.get("asset_name") and m["kind"] == "image"],
            "videos": videos,
            "kb_id": it.kb_id, "research_refs": [{"n": r["n"], "title": r["title"], "url": r["url"]} for r in it.research],
            "item_id": it.id, "provider": art.get("provider") or "offline",
            "degraded_offline": bool(art.get("degraded_offline", False))}


def build_sections(rc: RunContext, items: list[Item], report_id: str, *, confidential: int = 0) -> dict[str, Any]:
    """返回 {blocks: {key: [块]}, articles: [ArticleDTO], resources, media, counts, feats}。"""
    cval = 1 if int(confidential) else 0
    store = getattr(getattr(rc, "app", None), "store", None)
    if not cval and store is not None:
        _hydrate_items_netdisk_sync(store, items, confidential=cval)
    feats = sorted((it for it in items if it.is_feature and it.article), key=lambda x: x.seq)
    for idx, it in enumerate(feats):
        prev_it = feats[idx - 1] if idx > 0 else None
        next_it = feats[idx + 1] if idx + 1 < len(feats) else None
        nav_prev = (article_anchor(prev_it.seq), prev_it.article.get("title") or prev_it.title) if prev_it else None
        nav_next = (article_anchor(next_it.seq), next_it.article.get("title") or next_it.title) if next_it else None
        it.article["blocks"] = article_blocks(
            it, it.article, it.article.get("sources") or [], nav_prev=nav_prev, nav_next=nav_next,
        )
        it.article["body_md"] = mb.to_md(it.article["blocks"]) + "\n"
    resources = collect_resources(items, store=store, confidential=cval)
    item_media = [m for m in rc.media if (1 if int(getattr(rc.by_ref.get(m.get("ref", "")), "confidential", 0)) else 0) == cval]
    digests = [] if cval else rc.digests
    blocks: dict[str, list[mb.Block]] = {}
    counts: dict[str, int] = {}
    blocks["overview"] = overview_blocks(rc, items, feats, resources, confidential=cval)
    counts["overview"] = len([it for it in items if it.is_headline] or items[:3]) if cval else len(rc.judgments)
    blocks["articles"] = [b for it in feats for b in (it.article.get("blocks") or [])] or \
        mb.p("今日没有适合写成专题的话题。")
    counts["articles"] = len(feats)
    blocks["resources"], counts["resources"] = resources_blocks(resources), len(resources)
    for key, fn in (("prompts", prompts_blocks), ("sops", sops_blocks), ("tools", tools_blocks), ("data", data_blocks),
                    ("risks", risks_blocks), ("quotes", quotes_blocks)):
        blocks[key], counts[key] = fn(items)
    blocks["media"], counts["media"] = media_blocks(item_media), len(item_media)
    blocks["groups"], counts["groups"] = groups_blocks(digests), len(digests)
    blocks["briefs"], counts["briefs"] = briefs_blocks(items)
    return {"blocks": {k: blocks[k] for k in SECTION_KEYS}, "counts": {k: counts[k] for k in SECTION_KEYS},
            "articles": [article_dto(it, report_id) for it in feats if it.article], "resources": resources,
            "media": [media_dto(m) for m in item_media], "feats": feats}


def section_markdown(model: dict[str, Any]) -> dict[str, str]:
    """sections[key]：板块正文 Markdown（不含板块标题；板块内小标题从 ### 起，专题从 ## 起）。"""
    out = {}
    for k in SECTION_KEYS:
        hoff = 1 if k == "articles" else 0
        out[k] = mb.to_md(model["blocks"][k], hoff)
    return out


def full_markdown(title: str, header: str, demo: bool, model: dict[str, Any], *, confidential: int = 0) -> str:
    parts = [f"# {title}", "", f"> {header}", ""]
    if int(confidential):
        parts += [f"> {CONFIDENTIAL_WATERMARK}", ""]
    if demo:
        parts += ["> 本报告由演示数据生成，群名、人物和对话均为虚构。", ""]
    for k in SECTION_KEYS:
        parts += [f"## {SECTION_TITLES[k]}（{model['counts'][k]}）", "", mb.to_md(model["blocks"][k], 2 if k == "articles" else 0), ""]
    return "\n".join(parts).rstrip() + "\n"


def briefs_blocks(items: list[Item]) -> tuple[list[mb.Block], int]:
    rest = [it for it in items if not it.is_feature and not is_risky(it)]
    lines = []
    for it in rest:
        src = "、".join(s["group_name"] for s in it.sources[:2])
        hook = "" if it.hook == it.title else "：" + truncate(it.hook, 40)
        lines.append(f"{it.title}{hook}（{src}）")
    return ([mb.ol(lines)] if lines else mb.p("今日没有其余快讯。")), len(lines)
