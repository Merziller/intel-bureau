"""QQ / 移动端高清长图卡片生成（仅依赖本机 Pillow，零额外依赖）。

生成 1080px 宽深色高对比竖版分页情报卡片 PNG：
- 自动探测 Windows / macOS / Linux 中文字体并优雅回退；
- 按像素宽度精准中文自动换行（绝不右侧溢出）；
- 清晰排版风向标题 + Top 网盘（大号高亮提取码）+ Top GitHub/精选；
- 严格遵守每页硬高度上限与 max_pages 限制，单页逐张绘制即释放，低内存占用；
- 强过滤 confidential=True 与一切回环死链。
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bureau.pipeline.mobile_digest import build_mobile_sections

FONT_CANDIDATES: tuple[str, ...] = (
    # Windows
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/simsun.ttc",
    # macOS
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    # Linux
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)

MONO_CANDIDATES: tuple[str, ...] = (
    "C:/Windows/Fonts/consola.ttf",
    "C:/Windows/Fonts/msyh.ttc",
    "/System/Library/Fonts/Menlo.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    *FONT_CANDIDATES,
)

# 深色高对比调色板（对比度 >= 7:1）
_BG = (8, 13, 26)
_HEADER_BG = (13, 23, 46)
_CARD_BG = (16, 26, 50)
_CARD_BORDER = (43, 66, 108)
_TEXT_MAIN = (241, 245, 249)      # ~16.5:1 on _CARD_BG
_TEXT_SUB = (203, 213, 225)       # ~11.2:1 on _CARD_BG
_TEXT_MUTED = (148, 163, 184)     # ~7.1:1 on _BG
_CYAN = (56, 189, 248)
_CYAN_DARK = (11, 45, 76)
_AMBER_BG = (45, 34, 8)
_AMBER_BORDER = (250, 204, 21)
_AMBER_TEXT = (254, 240, 138)     # 大号提取码高亮
_GREEN_BG = (9, 54, 34)
_GREEN_TEXT = (134, 239, 172)

MAX_PAGE_HEIGHT = 2400


def _find_font_path(candidates: tuple[str, ...]) -> str | None:
    for p in candidates:
        if Path(p).is_file():
            return p
    return None


def _load_font(path: str | None, size: int) -> Any:
    from PIL import ImageFont

    sz = max(10, int(size))
    if path:
        try:
            return ImageFont.truetype(path, sz)
        except OSError:
            pass
    try:
        return ImageFont.load_default(size=sz)
    except TypeError:
        return ImageFont.load_default()


def _text_width(draw: Any, text: str, font: Any) -> float:
    if not text:
        return 0.0
    try:
        return float(draw.textlength(text, font=font))
    except Exception:  # noqa: BLE001
        try:
            box = font.getbbox(text)
            return float(box[2] - box[0])
        except Exception:  # noqa: BLE001
            return float(len(text) * 14)


def _wrap_text(draw: Any, text: str, font: Any, max_px: int, *, max_lines: int | None = None) -> list[str]:
    """按像素宽度精确换行，适配中英文混排与长 URL。"""
    raw = str(text or "").replace("\r", "")
    if not raw.strip():
        return []
    lines: list[str] = []
    budget = max(60, int(max_px))
    paras = [p for p in raw.split("\n") if p]
    truncated = False
    for p_idx, para in enumerate(paras):
        if max_lines is not None and len(lines) >= max_lines:
            truncated = True
            break
        cur = ""
        for c_idx, ch in enumerate(para):
            cand = cur + ch
            if cur and _text_width(draw, cand, font) > budget:
                lines.append(cur)
                cur = ch
                if max_lines is not None and len(lines) >= max_lines:
                    truncated = True
                    cur = ""
                    break
            else:
                cur = cand
        if truncated:
            break
        if cur:
            lines.append(cur)
            if max_lines is not None and len(lines) >= max_lines and p_idx < len(paras) - 1:
                truncated = True
                break
    if truncated and lines:
        last = lines[-1]
        while len(last) > 1 and _text_width(draw, last + "…", font) > budget:
            last = last[:-1]
        if not last.endswith("…"):
            lines[-1] = last + "…"
    return lines


@dataclass
class _CardBlock:
    kind: str               # "trends" | "section" | "netdisk" | "link" | "article"
    height: int
    data: dict[str, Any]


class _FontSet:
    def __init__(self, scale: float) -> None:
        cjk = _find_font_path(FONT_CANDIDATES)
        mono = _find_font_path(MONO_CANDIDATES) or cjk
        self.title = _load_font(cjk, round(38 * scale))
        self.h2 = _load_font(cjk, round(30 * scale))
        self.item_title = _load_font(cjk, round(26 * scale))
        self.code = _load_font(mono, round(30 * scale))
        self.body = _load_font(cjk, round(23 * scale))
        self.meta = _load_font(cjk, round(20 * scale))
        self.scale = scale


def _measure_blocks(sec: dict[str, Any], draw: Any, fonts: _FontSet, width: int) -> list[_CardBlock]:
    sc = fonts.scale
    pad_x = round(36 * sc)
    inner_w = width - pad_x * 2 - round(44 * sc)
    blocks: list[_CardBlock] = []

    # 1. 一句话 + 今日风向卡片
    summary_lines = _wrap_text(draw, sec["summary_line"], fonts.body, inner_w, max_lines=3) if sec["summary_line"] else []
    trend_wrapped: list[list[str]] = [
        _wrap_text(draw, f"{i}. {t}", fonts.body, inner_w, max_lines=2)
        for i, t in enumerate(sec["trends"][:4], 1)
    ]
    if summary_lines or trend_wrapped:
        h = round(26 * sc)
        if summary_lines:
            h += round(38 * sc) + len(summary_lines) * round(32 * sc) + round(10 * sc)
        if trend_wrapped:
            h += round(42 * sc) + sum(len(ls) * round(32 * sc) + round(6 * sc) for ls in trend_wrapped)
        h += round(20 * sc)
        blocks.append(_CardBlock("trends", h, {"summary_lines": summary_lines, "trends": trend_wrapped}))

    # 2. 网盘卡片（含大号提取码）
    if sec["netdisk"]:
        blocks.append(_CardBlock("section", round(54 * sc), {"title": f"热门网盘直存（Top {len(sec['netdisk'])}）", "color": _CYAN}))
        for idx, item in enumerate(sec["netdisk"], 1):
            t_lines = _wrap_text(draw, f"{idx}. [{item['provider']}] {item['title']}", fonts.item_title, inner_w, max_lines=2)
            url_txt = item.get("url") or item.get("passphrase") or ""
            url_lines = _wrap_text(draw, url_txt, fonts.meta, inner_w, max_lines=2) if url_txt else []
            has_code = bool(item.get("code"))
            src_txt = f"来源：{item['group_name']}" if item.get("group_name") else ""
            h = round(22 * sc) + len(t_lines) * round(35 * sc)
            if url_lines:
                h += round(8 * sc) + len(url_lines) * round(28 * sc)
            if has_code:
                h += round(14 * sc) + round(56 * sc)
            if src_txt:
                h += round(8 * sc) + round(26 * sc)
            h += round(22 * sc)
            blocks.append(_CardBlock("netdisk", h, {
                "title_lines": t_lines,
                "url_lines": url_lines,
                "code": item.get("code") or "",
                "src": src_txt,
            }))

    # 3. 精选 GitHub / 外链
    if sec["links"]:
        blocks.append(_CardBlock("section", round(54 * sc), {"title": f"精选 GitHub 与绿灯外链（Top {len(sec['links'])}）", "color": _GREEN_TEXT}))
        for idx, item in enumerate(sec["links"], 1):
            badge = f"★ {item['stars']}" if item.get("stars") else item["kind_label"]
            t_lines = _wrap_text(draw, f"{idx}. {item['title']}  [{badge}]", fonts.item_title, inner_w, max_lines=2)
            u_lines = _wrap_text(draw, item["url"], fonts.meta, inner_w, max_lines=2)
            n_lines = _wrap_text(draw, item.get("note") or "", fonts.body, inner_w, max_lines=2) if item.get("note") else []
            h = round(20 * sc) + len(t_lines) * round(34 * sc) + len(u_lines) * round(27 * sc) + len(n_lines) * round(30 * sc) + round(24 * sc)
            blocks.append(_CardBlock("link", h, {"title_lines": t_lines, "url_lines": u_lines, "note_lines": n_lines}))

    # 4. 专题要点
    if sec["articles"]:
        blocks.append(_CardBlock("section", round(54 * sc), {"title": f"今日专题要点（{len(sec['articles'])} 篇）", "color": _CYAN}))
        for a in sec["articles"][:8]:
            t_lines = _wrap_text(draw, f"{a['seq']:02d}. {a['title']}", fonts.item_title, inner_w, max_lines=2)
            o_lines = _wrap_text(draw, a["one_liner"], fonts.body, inner_w, max_lines=2) if a.get("one_liner") else []
            h = round(18 * sc) + len(t_lines) * round(34 * sc) + len(o_lines) * round(30 * sc) + round(20 * sc)
            blocks.append(_CardBlock("article", h, {"title_lines": t_lines, "one_lines": o_lines}))

    return blocks


def _paginate_blocks(
    blocks: list[_CardBlock],
    *,
    header_h: int,
    cont_header_h: int,
    top_pad: int,
    footer_h: int,
    gap: int,
    max_page_h: int,
    max_pages: int,
) -> tuple[list[list[_CardBlock]], int]:
    pages: list[list[_CardBlock]] = [[]]
    cur_h = header_h + top_pad
    consumed = 0
    for blk in blocks:
        page_limit = max_page_h - footer_h
        need = blk.height + (gap if pages[-1] else 0)
        if cur_h + need <= page_limit:
            pages[-1].append(blk)
            cur_h += need
            consumed += 1
        elif len(pages) < max_pages:
            # 避免 section 标题孤立留在页尾
            if pages[-1] and pages[-1][-1].kind == "section":
                orphan = pages[-1].pop()
                pages.append([orphan, blk])
                cur_h = cont_header_h + top_pad + orphan.height + gap + blk.height
            else:
                pages.append([blk])
                cur_h = cont_header_h + top_pad + blk.height
            consumed += 1
        else:
            # 达到 max_pages 上限
            if pages[-1] and pages[-1][-1].kind == "section":
                pages[-1].pop()
                consumed -= 1
            break
    dropped = max(0, len(blocks) - consumed)
    return pages, dropped


def _draw_page(
    sec: dict[str, Any],
    blocks: list[_CardBlock],
    *,
    page_idx: int,
    total_pages: int,
    dropped: int,
    width: int,
    fonts: _FontSet,
    max_page_h: int,
) -> bytes:
    from PIL import Image, ImageDraw

    sc = fonts.scale
    pad_x = round(36 * sc)
    gap = round(16 * sc)
    header_h = round(210 * sc) if page_idx == 1 else round(108 * sc)
    footer_h = round(74 * sc)
    content_h = sum(b.height for b in blocks) + max(0, len(blocks) - 1) * gap
    total_h = min(max_page_h, max(round(360 * sc), header_h + round(18 * sc) + content_h + footer_h))

    img = Image.new("RGB", (width, total_h), _BG)
    try:
        draw = ImageDraw.Draw(img)
        # 顶部横幅
        draw.rectangle([0, 0, width, header_h], fill=_HEADER_BG)
        draw.line([0, header_h, width, header_h], fill=_CYAN, width=max(2, round(3 * sc)))

        page_tag = f"第 {page_idx}/{total_pages} 页"
        tag_w = _text_width(draw, page_tag, fonts.meta)
        draw.text((width - pad_x - tag_w, round(24 * sc)), page_tag, fill=_CYAN, font=fonts.meta)

        if page_idx == 1:
            t_lines = _wrap_text(draw, sec["title"], fonts.title, width - pad_x * 2 - round(130 * sc), max_lines=2)
            y_t = round(24 * sc)
            for ln in t_lines:
                draw.text((pad_x, y_t), ln, fill=_TEXT_MAIN, font=fonts.title)
                y_t += round(48 * sc)
            sub = " · ".join(x for x in (sec["date_label"], sec["window_label"]) if x)
            if sub:
                draw.text((pad_x, round(128 * sc)), sub[:48], fill=_TEXT_MUTED, font=fonts.meta)
            k = sec["kpis"]
            kpi_line = f"有效消息 {k['messages_clean']}/{k['messages_raw']}   |   专题 {k['articles']} 篇   |   网盘 {k['netdisk']} 套   |   外链 {k['links']} 条"
            draw.text((pad_x, round(162 * sc)), kpi_line, fill=_CYAN, font=fonts.meta)
        else:
            t_lines = _wrap_text(draw, sec["title"], fonts.h2, width - pad_x * 2 - round(130 * sc), max_lines=1)
            if t_lines:
                draw.text((pad_x, round(28 * sc)), t_lines[0], fill=_TEXT_MAIN, font=fonts.h2)
            draw.text((pad_x, round(68 * sc)), f"{sec['date_label']} · 续页精选", fill=_TEXT_MUTED, font=fonts.meta)

        y = header_h + round(18 * sc)
        card_left = pad_x
        card_right = width - pad_x
        text_x = card_left + round(22 * sc)

        for blk in blocks:
            if y + blk.height > total_h - footer_h:
                break
            d = blk.data
            if blk.kind == "section":
                draw.rectangle([card_left, y + round(12 * sc), card_left + round(6 * sc), y + round(42 * sc)], fill=d["color"])
                draw.text((card_left + round(16 * sc), y + round(10 * sc)), d["title"], fill=d["color"], font=fonts.h2)
            else:
                draw.rounded_rectangle(
                    [card_left, y, card_right, y + blk.height],
                    radius=round(14 * sc),
                    fill=_CARD_BG,
                    outline=_CARD_BORDER,
                    width=max(1, round(2 * sc)),
                )
                cy = y + round(18 * sc)
                if blk.kind == "trends":
                    if d["summary_lines"]:
                        draw.text((text_x, cy), "一句话总结", fill=_CYAN, font=fonts.item_title)
                        cy += round(38 * sc)
                        for ln in d["summary_lines"]:
                            draw.text((text_x, cy), ln, fill=_TEXT_MAIN, font=fonts.body)
                            cy += round(32 * sc)
                        cy += round(10 * sc)
                    if d["trends"]:
                        draw.text((text_x, cy), "今日风向", fill=_CYAN, font=fonts.item_title)
                        cy += round(38 * sc)
                        for t_ls in d["trends"]:
                            for ln in t_ls:
                                draw.text((text_x, cy), ln, fill=_TEXT_SUB, font=fonts.body)
                                cy += round(32 * sc)
                            cy += round(6 * sc)
                elif blk.kind == "netdisk":
                    for ln in d["title_lines"]:
                        draw.text((text_x, cy), ln, fill=_TEXT_MAIN, font=fonts.item_title)
                        cy += round(35 * sc)
                    if d["url_lines"]:
                        cy += round(6 * sc)
                        for ln in d["url_lines"]:
                            draw.text((text_x, cy), ln, fill=_CYAN, font=fonts.meta)
                            cy += round(28 * sc)
                    if d["code"]:
                        cy += round(10 * sc)
                        code_txt = f"提取码：{d['code']}"
                        cw = min(card_right - text_x - round(16 * sc), round(_text_width(draw, code_txt, fonts.code) + 40 * sc))
                        draw.rounded_rectangle(
                            [text_x, cy, text_x + cw, cy + round(52 * sc)],
                            radius=round(10 * sc),
                            fill=_AMBER_BG,
                            outline=_AMBER_BORDER,
                            width=max(1, round(2 * sc)),
                        )
                        draw.text((text_x + round(18 * sc), cy + round(8 * sc)), code_txt, fill=_AMBER_TEXT, font=fonts.code)
                        cy += round(56 * sc)
                    if d["src"]:
                        cy += round(6 * sc)
                        draw.text((text_x, cy), d["src"], fill=_TEXT_MUTED, font=fonts.meta)
                elif blk.kind == "link":
                    for ln in d["title_lines"]:
                        draw.text((text_x, cy), ln, fill=_GREEN_TEXT, font=fonts.item_title)
                        cy += round(34 * sc)
                    for ln in d["url_lines"]:
                        draw.text((text_x, cy), ln, fill=_CYAN, font=fonts.meta)
                        cy += round(27 * sc)
                    for ln in d["note_lines"]:
                        draw.text((text_x, cy), ln, fill=_TEXT_SUB, font=fonts.body)
                        cy += round(30 * sc)
                elif blk.kind == "article":
                    for ln in d["title_lines"]:
                        draw.text((text_x, cy), ln, fill=_TEXT_MAIN, font=fonts.item_title)
                        cy += round(34 * sc)
                    for ln in d["one_lines"]:
                        draw.text((text_x, cy), ln, fill=_TEXT_SUB, font=fonts.body)
                        cy += round(30 * sc)
            y += blk.height + gap

        # 底部栏（绝不输出 127.0.0.1 死链）
        fy = total_h - footer_h + round(16 * sc)
        draw.line([pad_x, fy - round(10 * sc), width - pad_x, fy - round(10 * sc)], fill=_CARD_BORDER, width=1)
        if page_idx == total_pages and dropped > 0:
            foot_txt = f"已达到 {total_pages} 页上限（其余 {dropped} 项见完整归档） · 完整归档已保存至本机工作台"
        else:
            foot_txt = "完整归档已保存至本机工作台 · 长按图片可直接识别提取码与链接"
        draw.text((pad_x, fy + round(6 * sc)), foot_txt, fill=_TEXT_MUTED, font=fonts.meta)

        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    finally:
        img.close()


def render_mobile_card_pngs(
    report: Any,
    *,
    width: int = 1080,
    max_pages: int = 3,
    max_netdisk: int = 10,
    max_links: int = 6,
) -> list[bytes]:
    """生成 1080px 宽深色高对比分页竖版情报卡片 PNG 字节列表。"""
    from PIL import Image, ImageDraw

    w = max(480, min(2160, int(width)))
    pages_cap = max(1, int(max_pages))
    sec = build_mobile_sections(report, max_netdisk=max_netdisk, max_links=max_links)
    if sec["confidential"]:
        return []

    scale = w / 1080.0
    max_page_h = min(MAX_PAGE_HEIGHT, max(1200, round(MAX_PAGE_HEIGHT * scale)))
    fonts = _FontSet(scale)

    probe = Image.new("RGB", (w, 64), _BG)
    try:
        probe_draw = ImageDraw.Draw(probe)
        blocks = _measure_blocks(sec, probe_draw, fonts, w)
    finally:
        probe.close()

    if not blocks:
        fb_text = " ".join(sec.get("fallback_notes") or []) or sec.get("summary_text") or "完整归档已保存至本机工作台。"
        probe2 = Image.new("RGB", (w, 64), _BG)
        try:
            d2 = ImageDraw.Draw(probe2)
            inner_w = w - round(36 * scale) * 2 - round(44 * scale)
            o_lines = _wrap_text(d2, fb_text, fonts.body, inner_w, max_lines=4)
        finally:
            probe2.close()
        h = round(18 * scale) + round(34 * scale) + len(o_lines) * round(30 * scale) + round(24 * scale)
        blocks = [_CardBlock("article", max(round(120 * scale), h), {
            "title_lines": ["今日情报摘要已归档"],
            "one_lines": o_lines or ["完整归档已保存至本机工作台。"],
        })]

    pages, dropped = _paginate_blocks(
        blocks,
        header_h=round(210 * scale),
        cont_header_h=round(108 * scale),
        top_pad=round(18 * scale),
        footer_h=round(74 * scale),
        gap=round(16 * scale),
        max_page_h=max_page_h,
        max_pages=pages_cap,
    )
    total_pages = len(pages)
    return [
        _draw_page(
            sec,
            page_blocks,
            page_idx=i,
            total_pages=total_pages,
            dropped=dropped,
            width=w,
            fonts=fonts,
            max_page_h=max_page_h,
        )
        for i, page_blocks in enumerate(pages, 1)
    ]


__all__ = ["render_mobile_card_pngs", "FONT_CANDIDATES", "MAX_PAGE_HEIGHT"]
