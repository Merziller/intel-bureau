"""compose 子步骤 4：写风向标级叙事专题文章。

- 摒弃僵硬 7 节空模板：按 Stage 5.5 Editorial Planner 大纲输出 2~4 个叙事驱动 H2 章节，无提示词/无数据/无扩展研究时不印空废话节；
- `article_input` 完整透传链接 URL / 提取码 / 平台与带编号媒体列表（[IMG#1] 附 OCR 要点、[VID#1] 附时长与分辨率、[DOC#1] 附摘要）；
- 正文用行内胶囊渲染跨群发言人与来源群，对应段落就地插入 <figure><img ...><figcaption>结论图注</figcaption></figure> 与视频关键帧展开卡；
- 顶部与底部附「← 上一篇｜目录｜下一篇 →」连读导航；原始网盘链标注「待洗内阅线索」（经 pan_workbench 轨 1 换链后标「创收可用」）。
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from pydantic import ValidationError

from bureau.contracts import PLATFORM_LABELS, Platform
from bureau.core.constants import DISCLAIMER, ILLEGAL_NOTE
from bureau.core.textutil import number_supported, numbers_in, truncate
from bureau.core.timeutil import window_label
from bureau.llm.base import LLMError, parse_json_text
from bureau.llm.cache import LLMCache, cache_key
from bureau.llm.prompts import render_prompt
from bureau.llm.schemas import ARTICLE_SCHEMA, ArticleOut
from bureau.pipeline import mdblocks as mb
from bureau.pipeline.models import Item, RunContext
from bureau.pipeline.risk import is_illegal

KIND_LABELS = {"github": "GitHub", "x": "X", "wechat_article": "公众号", "netdisk": "网盘", "video": "视频",
               "doc": "文档", "web": "网页", "other": "其它"}


def plat_label(p: str) -> str:
    try:
        return PLATFORM_LABELS[Platform(p)]
    except (ValueError, KeyError):
        return str(p or "")


def when(s: str | None) -> str:
    return (s or "")[5:16].replace("T", " ")


def src_line(e: dict[str, Any]) -> str:
    return f"{plat_label(e.get('platform', ''))}·{e.get('group_name', '')}·{e.get('sender', '')}·{when(e.get('sent_at'))}"


def _fmt_duration(sec: Any) -> str:
    try:
        val = float(sec)
    except (TypeError, ValueError):
        return ""
    if val <= 0:
        return ""
    total = int(round(val))
    m, s = divmod(total, 60)
    return f"{m}:{s:02d}" if m else f"{s}s"


def _video_meta_text(m: dict[str, Any]) -> str:
    parts: list[str] = []
    dur = _fmt_duration(m.get("duration_sec"))
    if dur:
        parts.append(f"时长 {dur}")
    if m.get("width") and m.get("height"):
        parts.append(f"{m['width']}×{m['height']}")
    who_s = "·".join(x for x in (m.get("sender") or "", m.get("group_name") or "", when(m.get("sent_at"))) if x)
    if who_s:
        parts.append(who_s)
    return "｜".join(parts)


def media_catalog(it: Item) -> list[dict[str, Any]]:
    """为本专题所有媒体分配稳定编号：[IMG#1..]、[VID#1..]、[DOC#1..]。"""
    ci = cv = cd = 0
    out: list[dict[str, Any]] = []
    for m in it.media:
        k = m.get("kind")
        if k == "image":
            ci += 1
            code = f"IMG#{ci}"
        elif k == "video":
            cv += 1
            code = f"VID#{cv}"
        else:
            cd += 1
            code = f"DOC#{cd}"
        out.append({"code": code, "media": m})
    return out


def article_sources(it: Item) -> list[dict[str, Any]]:
    seen, out = set(), []
    default_platform = it.sources[0]["platform"] if it.sources else ""
    for e in [*it.evidence, *it.prompts, *it.links, *it.data_points]:
        k = (e.get("group_name"), e.get("sender") or e.get("shared_by"))
        if k in seen or not k[1]:
            continue
        seen.add(k)
        out.append({"group_name": e.get("group_name") or "", "platform": e.get("platform") or default_platform,
                    "sender": k[1], "sent_at": e.get("sent_at") or ""})
    return out


def _flag_numbers(text: str, source: str) -> str:
    bad = [n for n in numbers_in(text) if not number_supported(n, source)]
    return text + "（待核实）" if bad else text


def _group_name(it: Item, key: str) -> str:
    return next((s["group_name"] for s in it.sources if s["group_key"] == key), "")


def _netdisk_status_label(x: dict[str, Any]) -> tuple[str, str]:
    """原始网盘链标注「待洗内阅线索」；经 pan_workbench.py 轨 1 换链后才标「创收可用」。"""
    if str(x.get("monetize_status") or "").strip().lower() in ("ready", "monetize_ready"):
        return "创收可用", "ready"
    meta = x.get("meta") or {}
    ext = meta.get("external_sync") if isinstance(meta.get("external_sync"), dict) else {}
    pw = ext.get("pan_workbench") if isinstance(ext.get("pan_workbench"), dict) else {}
    if (
        bool(meta.get("monetize_ready") or meta.get("monetized") or meta.get("relayed") or meta.get("own_link"))
        or str(pw.get("relay_status") or "").strip().lower() in ("relayed", "completed", "done", "success")
    ):
        return "创收可用", "ready"
    return "待洗内阅线索", "lead"


_INLINE_MEDIA_TAG_RE = re.compile(
    r"(?:[（(]\s*(?:见|详见|如图|图见|参考)?\s*\[(?:IMG|VID|DOC)#\d+\](?:\s*[、,，]\s*\[(?:IMG|VID|DOC)#\d+\])*\s*[）)]"
    r"|(?:详见|如图|图见|见)\s*\[(?:IMG|VID|DOC)#\d+\]"
    r"|\[(?:IMG|VID|DOC)#\d+\])",
    re.I,
)


def _strip_inline_media_tags(text: str) -> str:
    """提取媒体编号后剥离正文中的 [IMG#1]/[VID#1]/[DOC#1] 占位符，避免正文中出现代码标记残留。"""
    s = _INLINE_MEDIA_TAG_RE.sub("", str(text or ""))
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r"\s+([，。；：、！？])", r"\1", s)
    s = re.sub(r"([（(])\s*([）)])", "", s)
    return s.strip()


# ---------------- 离线 / 结构化回退模板 ----------------
def offline_article(it: Item, research_note: str) -> dict[str, Any]:
    illegal = is_illegal(it)
    background = []
    for pt in it.points[:4]:
        g = _group_name(it, pt.get("group_key", ""))
        summary = pt["summary"]
        lead = "" if summary.startswith(pt["title"][:8]) else f"{pt['title']}："
        background.append(f"「{g}」：{lead}{summary}" if g else f"{lead}{summary}")
    practice, kind = (list(it.sop_steps) or list(it.steps)), "steps"
    if not practice and not illegal:
        practice, kind = [p["hook"] for p in it.points if p.get("hook") and p["hook"] != p["title"]][:5], "points"
    people, groups = len(it.participants), len(it.sources)
    scope = f"整理自 {people} 位群友在 {groups} 个群的讨论。" if (people or groups) else ""
    if it.unverified:
        scope += f"数字 {'、'.join(it.unverified)} 在原文中找不到出处，使用前请核实。"
    cost = "；".join(f"{d['label'] or '数字'} {d['value']}{d['unit']}" for d in it.data_points[:4])
    outline = list(getattr(it, "outline", None) or [])
    sections = _build_fallback_sections(it, background, practice, kind, outline)
    return {
        "title": it.title,
        "hook": getattr(it, "one_liner", "") or it.hook,
        "sections": sections,
        "background": background,
        "quote_refs": [],
        "practice": practice,
        "practice_kind": kind,
        "research": [],
        "research_note": research_note,
        "scope": scope,
        "cost": f"群友自述：{cost}。" if cost else "",
        "risk_note": risk_note_of(it),
        "media_notes": {},
        "is_memo": bool(getattr(it, "is_memo", False)),
        "provider": "memo" if getattr(it, "is_memo", False) else "offline",
    }


def _build_fallback_sections(
    it: Item,
    background: list[str],
    practice: list[str],
    practice_kind: str,
    outline: list[str],
) -> list[dict[str, Any]]:
    secs: list[dict[str, Any]] = []
    h1 = outline[0] if len(outline) >= 1 else "核心脉络与跨群观察"
    h2 = outline[1] if len(outline) >= 2 else "关键做法与落地路径"
    h3 = outline[2] if len(outline) >= 3 else "实测数据与工具反馈"
    cat = media_catalog(it)
    visual_codes = [c["code"] for c in cat if c["media"].get("kind") in ("image", "video")]
    s1_media = visual_codes[:2]
    s2_media = visual_codes[2:4]

    secs.append({
        "heading": h1,
        "paragraphs": background or ([it.summary] if it.summary else []),
        "bullets": [],
        "steps": [],
        "quote_msgs": [e["ref"] for e in it.evidence[:2] if e.get("ref")],
        "media_codes": s1_media,
        "media_captions": {},
    })
    if not is_illegal(it) and practice:
        secs.append({
            "heading": h2,
            "paragraphs": [],
            "bullets": [] if practice_kind == "steps" else practice,
            "steps": practice if practice_kind == "steps" else [],
            "quote_msgs": [],
            "media_codes": s2_media,
            "media_captions": {},
        })
    if it.data_points or it.tool_notes:
        bullets = [
            f"{d['label'] or '数据'}：{d['value']}{d['unit']}（群友自述 · {d['sender']} · {when(d['sent_at'])}）"
            for d in it.data_points[:5]
        ] + [
            f"{t['tool']}（{t['scene'] or it.title}）：{t['verdict']}（{t['sender']}）"
            for t in it.tool_notes[:4]
        ]
        secs.append({
            "heading": h3,
            "paragraphs": [],
            "bullets": bullets,
            "steps": [],
            "quote_msgs": [],
            "media_codes": visual_codes[4:6],
            "media_captions": {},
        })
    return secs[:4]


def risk_note_of(it: Item) -> str:
    flags = [f for f in it.risk_flags if f != "未核实"]
    parts = []
    if is_illegal(it):
        parts.append(ILLEGAL_NOTE)
    elif flags:
        parts.append(f"涉及{'、'.join(flags)}：群内讨论照常整理，是否采用请结合平台规则自行判断。")
    if "未核实" in it.risk_flags:
        parts.append("部分说法没有给出来源，使用前请核实。")
    return "".join(parts)


# ---------------- 叙事版式（代码安全组装） ----------------
def resource_line(x: dict[str, Any]) -> list[Any]:
    title = x.get("title") or x["url"]
    kind = x.get("kind") or "other"
    seg: list[Any] = [f"〔{KIND_LABELS.get(kind, '其它')}〕", mb.link(title, x["url"])]
    meta = x.get("meta") or {}
    if kind == "netdisk":
        if meta.get("provider"):
            seg += [" ｜ ", str(meta["provider"])]
        if x.get("code"):
            seg += [" ｜ 提取码 ", ("code", x["code"])]
        st_label, st_cls = _netdisk_status_label(x)
        seg += [" ｜ ", mb.pill(st_label, st_cls)]
    elif x.get("code"):
        seg += [" ｜ 提取码 ", ("code", x["code"])]
    extra = [
        f"★{meta['stars']}" if meta.get("stars") not in (None, "") else "",
        str(meta.get("language") or ""),
        f"赞 {meta['likes']}" if meta.get("likes") not in (None, "") else "",
        f"转 {meta['retweets']}" if meta.get("retweets") not in (None, "") else "",
        f"{meta['words']} 字" if meta.get("words") not in (None, "") else "",
    ]
    extra = [s for s in extra if s]
    if extra:
        seg += [" ｜ ", " · ".join(extra)]
    who_s = "·".join(s for s in (x.get("shared_by") or "", x.get("group_name") or "", when(x.get("sent_at"))) if s)
    if who_s:
        seg += [" ｜ ", mb.pill(who_s, "src")]
    return seg


def _render_media_block(m: dict[str, Any], caption_override: str = "") -> mb.Block | None:
    kind = m.get("kind")
    who_s = " · ".join(s for s in (m.get("sender") or "", m.get("group_name") or "", when(m.get("sent_at"))) if s)
    if kind == "image" and m.get("asset"):
        base_cap = caption_override or m.get("why") or ("；".join((m.get("points") or [])[:2])) or (m.get("name") or "群内实测图")
        cap = f"{base_cap}（{who_s}）" if who_s else base_cap
        return mb.img(m["asset"], m.get("name") or "群内图片", cap)
    if kind == "video" and (m.get("asset") or m.get("poster_asset")):
        cap = caption_override or m.get("why") or f"来源：{who_s}"
        return mb.video(
            m.get("asset") or "",
            poster=m.get("poster_asset") or "",
            title=m.get("name") or "群内视频",
            meta=_video_meta_text(m),
            caption=cap,
        )
    return None


def _source_pills(sources: list[dict[str, Any]]) -> list[Any]:
    segs: list[Any] = [("b", "跨群来源"), "："]
    for idx, s in enumerate(sources[:6]):
        if idx:
            segs.append(" ")
        txt = "·".join(x for x in (plat_label(s.get("platform", "")), s.get("group_name") or "", s.get("sender") or "") if x)
        if txt:
            segs.append(mb.pill(txt, "src"))
    if len(sources) > 6:
        segs.append(f" 等 {len(sources)} 处")
    return segs


def _memo_blocks(
    it: Item,
    art: dict[str, Any],
    sources: list[dict[str, Any]],
    *,
    nav_prev: tuple[str, str] | None = None,
    nav_next: tuple[str, str] | None = None,
) -> list[mb.Block]:
    """渲染固定 1 篇《今日社群实战排障与技巧备忘录》（按 5~6 个实战子类归档，紧凑无废话）。"""
    B: list[mb.Block] = []
    src = "；".join(src_line(s) for s in sources[:4]) + (f" 等 {len(sources)} 处" if len(sources) > 4 else "")
    B.append(mb.h(1, f"{it.seq:02d}-{art['title']}"))
    B.append(mb.note(f"分类：{it.category}｜实战排障备忘录（不入知识库）｜来源：{src or '—'}", "meta"))
    if nav_prev is not None or nav_next is not None:
        B.append(mb.nav(
            prev_anchor=nav_prev[0] if nav_prev else None,
            prev_title=nav_prev[1] if nav_prev else "",
            toc_anchor="overview",
            next_anchor=nav_next[0] if nav_next else None,
            next_title=nav_next[1] if nav_next else "",
        ))
    B += mb.p([("b", "一句话"), "：" + (art.get("hook") or it.hook or "汇总今日社群高频排障与实战小技巧。")])
    groups = getattr(it, "memo_groups", None) or {}
    if groups:
        for subcat, rows in groups.items():
            B.append(mb.h(2, f"{subcat}（{len(rows)}）"))
            items_ul: list[Any] = []
            for r in rows:
                seg: list[Any] = [("b", r.get("title") or "技巧")]
                if r.get("summary") and r.get("summary") != r.get("title"):
                    seg.append(f"：{r['summary']}")
                if r.get("steps"):
                    seg.append("｜步骤：" + " → ".join(r["steps"][:3]))
                who_s = "·".join(x for x in (r.get("group_name") or "", r.get("sender") or "") if x)
                if who_s:
                    seg += [" ", mb.pill(who_s, "src")]
                items_ul.append(seg)
            B.append(mb.ul(items_ul))
    else:
        for pt in it.points[:12]:
            B += mb.p([("b", pt["title"]), f"：{pt['summary']}"])
    B.append(mb.note(DISCLAIMER, "disclaimer"))
    if nav_prev is not None or nav_next is not None:
        B.append(mb.nav(
            prev_anchor=nav_prev[0] if nav_prev else None,
            prev_title=nav_prev[1] if nav_prev else "",
            toc_anchor="overview",
            next_anchor=nav_next[0] if nav_next else None,
            next_title=nav_next[1] if nav_next else "",
        ))
    return B


def article_blocks(
    it: Item,
    art: dict[str, Any],
    sources: list[dict[str, Any]],
    *,
    nav_prev: tuple[str, str] | None = None,
    nav_next: tuple[str, str] | None = None,
) -> list[mb.Block]:
    if getattr(it, "is_memo", False) or art.get("is_memo"):
        return _memo_blocks(it, art, sources, nav_prev=nav_prev, nav_next=nav_next)

    flags = "、".join(it.risk_flags)
    src = "；".join(src_line(s) for s in sources[:4]) + (f" 等 {len(sources)} 处" if len(sources) > 4 else "")
    dual_score = f"｜商业热度：{it.arbitrage_score:g}｜合规风险：{it.compliance_risk_score:g}"

    B: list[mb.Block] = []
    B.append(mb.h(1, f"{it.seq:02d}-{art['title']}"))
    B.append(mb.note(f"分类：{it.category}｜来源：{src or '—'}{dual_score}" + (f"｜{flags}" if flags else ""), "meta"))
    if nav_prev is not None or nav_next is not None:
        B.append(mb.nav(
            prev_anchor=nav_prev[0] if nav_prev else None,
            prev_title=nav_prev[1] if nav_prev else "",
            toc_anchor="overview",
            next_anchor=nav_next[0] if nav_next else None,
            next_title=nav_next[1] if nav_next else "",
        ))
    if sources:
        B.append(mb.note(_source_pills(sources), "pills-row"))
    B += mb.p([("b", "一句话"), "：" + (art.get("hook") or it.hook)])

    # 建立编号媒体索引，用于正文对应段落就地插 <figure> 与视频卡
    cat_entries = media_catalog(it)
    media_by_code = {c["code"].upper(): c["media"] for c in cat_entries}
    media_by_name = {(c["media"].get("name") or c["media"]["ref"]): c["media"] for c in cat_entries}
    placed_refs: set[str] = set()
    by_ref = {e["ref"]: e for e in it.evidence if e.get("ref")}
    used_quotes: set[str] = set()

    sections = list(art.get("sections") or [])
    if not sections:
        sections = _build_fallback_sections(
            it,
            list(art.get("background") or []),
            list(art.get("practice") or []),
            art.get("practice_kind") or "steps",
            list(getattr(it, "outline", None) or []),
        )

    # 叙事驱动 2~4 个主题 H2（无内容绝不硬凑空节）
    for sec in sections[:4]:
        heading = str(sec.get("heading") or "").strip()
        if not heading:
            continue
        paras = [str(p).strip() for p in (sec.get("paragraphs") or []) if str(p).strip()]
        if not paras and str(sec.get("body") or "").strip():
            paras = [str(sec["body"]).strip()]
        steps = [] if is_illegal(it) else [str(s).strip() for s in (sec.get("steps") or []) if str(s).strip()]
        bullets = [str(x).strip() for x in (sec.get("bullets") or []) if str(x).strip()]
        q_refs = [r for r in (sec.get("quote_msgs") or []) if r in by_ref and r not in used_quotes]
        m_codes = [str(c).strip().upper().strip("[]") for c in (sec.get("media_codes") or []) if str(c).strip()]
        for inline_tag in re.findall(r"\[((?:IMG|VID|DOC)#\d+)\]", heading + " " + " ".join(paras), re.I):
            up = inline_tag.upper()
            if up not in m_codes:
                m_codes.append(up)
        heading = _strip_inline_media_tags(heading) or heading
        paras = [p for p in (_strip_inline_media_tags(x) for x in paras) if p]
        m_caps = sec.get("media_captions") if isinstance(sec.get("media_captions"), dict) else {}
        if not (paras or steps or bullets or q_refs or m_codes):
            continue
        B.append(mb.h(2, heading))
        for para in paras:
            B += mb.p(para)
        if steps:
            B.append(mb.ol(steps))
        if bullets:
            B.append(mb.ul(bullets))
        for r in q_refs[:2]:
            ev = by_ref[r]
            used_quotes.add(r)
            B.append(mb.quote(ev["quote"], f"{ev['sender']} · {ev['group_name']} · {when(ev['sent_at'])}"))
        # 就地插入对应段落的 <figure> 图片与视频关键帧预览卡
        for code in m_codes:
            m = media_by_code.get(code)
            if m is None or m["ref"] in placed_refs:
                continue
            cap_ov = str(m_caps.get(code) or m_caps.get(f"[{code}]") or art.get("media_notes", {}).get(m.get("name") or m["ref"]) or "")
            blk = _render_media_block(m, cap_ov)
            if blk is not None:
                B.append(blk)
                placed_refs.add(m["ref"])

    # 若正文尚未插入原话但存在高质量证据，补充最多 2 条原话摘录（其余折叠）
    if not used_quotes and it.evidence:
        quotes = [by_ref[r] for r in (art.get("quote_refs") or []) if r in by_ref] or it.evidence[:3]
        qb = [mb.quote(e["quote"], f"{e['sender']} · {e['group_name']} · {when(e['sent_at'])}") for e in quotes]
        B += qb[:2]
        if len(qb) > 2:
            B.append(mb.details(f"更多群内原话（{len(qb) - 2} 条）", qb[2:]))

    # 若仍有未就地放置的有效图片/视频，紧跟叙事段落补放（结论型图注）
    leftover_visuals = [c["media"] for c in cat_entries if c["media"]["ref"] not in placed_refs and c["media"].get("kind") in ("image", "video")]
    for m in leftover_visuals:
        cap_ov = str(art.get("media_notes", {}).get(m.get("name") or m["ref"]) or "")
        blk = _render_media_block(m, cap_ov)
        if blk is not None:
            B.append(blk)
            placed_refs.add(m["ref"])

    # 以下扩展板块均为“按需渲染”——没有实质内容就绝不印空废话节！
    if it.prompts:
        B.append(mb.h(2, "提示词 / 参数原文"))
        for x in it.prompts:
            cite = f"{x['sender']} · {x['group_name']} · {when(x['sent_at'])}"
            B.append(mb.note(f"{x.get('purpose') or '原文'}（{cite}）" + ("" if x.get("verbatim", True) else
                                                                       "；原文含手机号等个人信息，已脱敏"), "meta"))
            B.append(mb.code(x["text"]))

    if art.get("research"):
        B.append(mb.h(2, "扩展研究与外部印证"))
        for f in art["research"]:
            seg: list[Any] = [f["text"], *(mb.ref(n) for n in f["refs"])]
            if f.get("conflict"):
                seg.append(f"（与群内说法不同：{f['conflict']}）")
            B += mb.p(seg)

    res_lines = [resource_line(x) for x in it.links]
    docs = [m for m in it.media if m.get("kind") == "file"]
    if res_lines or docs:
        B.append(mb.h(2, "资源与附件"))
        if res_lines:
            B.append(mb.ul(res_lines))
        for m in docs:
            pts = m.get("points") or []
            line = f"文档《{m.get('name') or m['ref']}》（{m['sender']} · {when(m['sent_at'])}）"
            B += mb.p(line + ("：" + "；".join(pts[:4]) if pts else f"：{m.get('note') or '未读取正文'}"))

    if it.data_points or art.get("cost") or (art.get("scope") and it.unverified):
        B.append(mb.h(2, "数据与适用边界"))
        if art.get("scope"):
            B += mb.p(art["scope"])
        if it.data_points:
            B.append(mb.ul([f"{d['label'] or '数字'}：{d['value']}{d['unit']}（群友自述，非平台口径；{d['sender']} · "
                            f"{when(d['sent_at'])}）" for d in it.data_points[:6]]))
        if art.get("cost"):
            B += mb.p(art["cost"])

    if flags or art.get("risk_note"):
        B.append(mb.h(2, "风险与边界提示"))
        B += mb.p(f"风险标签：{flags}。{art['risk_note']}" if flags else art["risk_note"])
    B.append(mb.note(DISCLAIMER, "disclaimer"))

    if it.research:
        B.append(mb.hr())
        B += mb.p([("b", "参考")])
        B.append(mb.ol([[r["title"] + " · ", mb.link(r["url"], r["url"])] for r in it.research]))

    if nav_prev is not None or nav_next is not None:
        B.append(mb.nav(
            prev_anchor=nav_prev[0] if nav_prev else None,
            prev_title=nav_prev[1] if nav_prev else "",
            toc_anchor="overview",
            next_anchor=nav_next[0] if nav_next else None,
            next_title=nav_next[1] if nav_next else "",
        ))
    return B


# ---------------- 模型输入与解析 ----------------
def article_input(it: Item) -> dict[str, Any]:
    """完整透传链接 URL / 提取码 / 平台、带编号媒体（[IMG#1]/[VID#1]/[DOC#1]）与 Planner 叙事大纲。"""
    cat = media_catalog(it)
    media_payload = []
    for entry in cat:
        code = entry["code"]
        m = entry["media"]
        item_m: dict[str, Any] = {
            "code": code,
            "tag": f"[{code}]",
            "name": m.get("name") or m["ref"],
            "kind": m["kind"],
            "why": m.get("why") or "",
            "sender": m.get("sender") or "",
            "group": m.get("group_name") or "",
        }
        if m["kind"] == "image":
            item_m["ocr"] = truncate(m.get("ocr_text") or "", 600)
        elif m["kind"] == "video":
            item_m["duration_sec"] = m.get("duration_sec")
            item_m["resolution"] = f"{m['width']}x{m['height']}" if (m.get("width") and m.get("height")) else ""
            item_m["has_poster"] = bool(m.get("poster_path") or m.get("poster_asset"))
        else:
            item_m["text"] = truncate(m.get("text") or m.get("summary") or "", 600)
        media_payload.append(item_m)

    return {
        "id": it.id, "title": it.title, "topic": it.topic, "category": it.category, "risk_flags": it.risk_flags,
        "outline": list(getattr(it, "outline", None) or []),
        "one_liner": getattr(it, "one_liner", "") or it.hook,
        "points": [{"title": p["title"], "summary": truncate(p["summary"], 300), "group": _group_name(it, p["group_key"]),
                    "steps": p.get("steps") or []} for p in it.points[:8]],
        "evidence": [{"msg": e["ref"], "sender": e["sender"], "group": e["group_name"], "time": when(e["sent_at"]),
                      "quote": e["quote"]} for e in it.evidence],
        "steps": it.steps, "sop_steps": it.sop_steps, "tools": it.tools,
        "prompts": [{"purpose": x.get("purpose") or "", "sender": x["sender"], "chars": len(x["text"])} for x in it.prompts],
        "links": [
            {
                "kind": x.get("kind") or "",
                "title": x.get("title") or "",
                "url": x.get("url") or "",
                "code": x.get("code") or "",
                "provider": (x.get("meta") or {}).get("provider") or "",
                "meta": x.get("meta") or {},
            }
            for x in it.links
        ],
        "data_points": [{"label": d["label"], "value": d["value"], "unit": d["unit"], "sender": d["sender"]}
                        for d in it.data_points],
        "tool_notes": [{"tool": t["tool"], "scene": t["scene"], "verdict": t["verdict"]} for t in it.tool_notes],
        "media": media_payload,
        "research": [{"n": r["n"], "title": r["title"], "url": r["url"], "excerpt": truncate(r["excerpt"], 1200)}
                     for r in it.research],
        "unverified_numbers": it.unverified,
    }


def from_llm(out: ArticleOut, it: Item, data_text: str, research_note: str, provider: str) -> dict[str, Any]:
    refs_ok = {r["n"] for r in it.research}
    research = []
    for f in out.research:
        refs = [n for n in f.refs if n in refs_ok]
        if refs and f.text.strip():
            research.append({"text": _flag_numbers(f.text.strip(), data_text), "refs": refs,
                             "conflict": _flag_numbers(f.conflict.strip(), data_text)})
    title = out.title.strip() if 2 <= len(out.title.strip()) <= 36 else it.title
    if [n for n in numbers_in(title) if not number_supported(n, data_text)]:
        title = it.title
    names = {m.get("name") or m["ref"] for m in it.media}
    valid_codes = {c["code"].upper() for c in media_catalog(it)}
    ev_refs = {e["ref"] for e in it.evidence if e.get("ref")}
    sections: list[dict[str, Any]] = []
    for s in out.sections[:4]:
        codes = [c.strip().upper().strip("[]") for c in s.media_codes if c.strip().upper().strip("[]") in valid_codes]
        caps = {k.strip().upper().strip("[]"): _flag_numbers(v, data_text)
                for k, v in s.media_captions.items() if k.strip().upper().strip("[]") in valid_codes}
        sections.append({
            "heading": s.heading,
            "paragraphs": [_flag_numbers(p, data_text) for p in s.paragraphs if p.strip()][:4],
            "bullets": [_flag_numbers(b, data_text) for b in s.bullets if b.strip()][:8],
            "steps": [] if is_illegal(it) else [_flag_numbers(st, data_text) for st in s.steps if st.strip()][:10],
            "quote_msgs": [r for r in s.quote_msgs if r in ev_refs][:3],
            "media_codes": codes,
            "media_captions": caps,
        })
    return {
        "title": title,
        "hook": _flag_numbers(out.hook.strip() or getattr(it, "one_liner", "") or it.hook, data_text),
        "sections": sections,
        "background": [_flag_numbers(b, data_text) for b in out.background if b.strip()][:4],
        "quote_refs": [r for r in out.quote_msgs if r in ev_refs][:4],
        "practice": [] if is_illegal(it) else [_flag_numbers(x, data_text) for x in out.practice][:12],
        "practice_kind": "steps",
        "research": research,
        "research_note": "" if research else (research_note or ""),
        "scope": _flag_numbers(out.scope.strip(), data_text),
        "cost": _flag_numbers(out.cost.strip(), data_text),
        "risk_note": _flag_numbers(out.risk_note.strip(), data_text) or risk_note_of(it),
        "media_notes": {n.name: n.note for n in out.media_notes if n.name in names},
        "is_memo": False,
        "provider": provider,
    }


async def llm_article(rc: RunContext, provider: Any, it: Item, cache: LLMCache, sem: asyncio.Semaphore,
                      research_note: str) -> dict[str, Any] | None:
    data_text = json.dumps(article_input(it), ensure_ascii=False)
    system, user = render_prompt(rc.app.paths.prompts, "article",
                                 {"data": data_text, "window": window_label(rc.start, rc.end, rc.tz)})
    conf_flag = 1 if int(getattr(it, "confidential", 0)) else 0
    key = cache_key("article_v3", f"conf:{conf_flag}", provider.name, provider.model, system, user)
    active_cache = LLMCache(cache.dir / "confidential", enabled=cache.enabled) if conf_flag else cache
    hit = active_cache.get(key)
    out: ArticleOut | None = None
    if hit is not None:
        try:
            out = ArticleOut.model_validate(hit["parsed"])
        except (ValidationError, KeyError, TypeError):
            out = None
    if out is None:
        prompt = user
        async with sem:
            for attempt in range(2):
                if rc.budget_exhausted(bucket="compose")[0]:
                    return None
                res = await provider.complete_json(system, prompt, ARTICLE_SCHEMA,
                                                   max_tokens=int(rc.cfg("llm.max_tokens", 4096)),
                                                   temperature=float(rc.cfg("llm.temperature", 0.2)), task="article")
                rc.add_usage(res.usage.get("input_tokens", 0), res.usage.get("output_tokens", 0), res.cost,
                             bucket="compose")
                try:
                    out = ArticleOut.model_validate(res.parsed if res.parsed is not None else parse_json_text(res.text))
                    break
                except (ValidationError, ValueError) as exc:
                    if attempt:
                        raise LLMError(f"专题输出两次都不合格：{str(exc)[:120]}") from exc
                    prompt = user + f"\n\n你上一次的输出没有通过校验：{str(exc)[:300]}\n请只输出符合要求的 JSON。"
        if out is None:
            return None
        active_cache.put(key, {"parsed": out.model_dump(), "provider": provider.name, "confidential": conf_flag})
    return from_llm(out, it, data_text, research_note, provider.name)
