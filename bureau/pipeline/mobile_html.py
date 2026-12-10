"""离线流式手机单页 HTML 生成器（零外部依赖 / 无 JS 全展开可读 / ≤3KB 渐进增强 JS / Pillow WebP 内联控体积）。"""

from __future__ import annotations

import base64
import html
import io
import re
from pathlib import Path
from typing import Any

from bureau.pipeline.mobile_digest import _field, _is_conf, _public_http_url, build_mobile_sections

_IMG_EXT = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"})

_CSS = """
:root{--bg:#ffffff;--bg2:#f4f7fb;--card:#ffffff;--text:#0b1220;--muted:#2d3748;--accent:#0747a6;
--code-bg:#eef2f7;--border:#cbd5e1;--pill-bg:#e2e8f0;--pill-act:#0747a6;--pill-act-tx:#ffffff;--ok:#065f46}
@media (prefers-color-scheme:dark){
:root{--bg:#070b14;--bg2:#0d1424;--card:#111a2e;--text:#f3f6fc;--muted:#cbd5e1;--accent:#7dd3fc;
--code-bg:#080e1c;--border:#2b3d60;--pill-bg:#1a2742;--pill-act:#7dd3fc;--pill-act-tx:#070b14;--ok:#6ee7b7}}
*{box-sizing:border-box}
html,body{margin:0;padding:0;background:var(--bg);color:var(--text);
font:15px/1.65 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei UI","Segoe UI",sans-serif;
-webkit-font-smoothing:antialiased}
.wrap{max-width:720px;margin:0 auto;padding:14px 12px 48px}
.hdr{background:var(--bg2);border:1px solid var(--border);border-radius:12px;padding:16px}
.hdr h1{margin:0 0 6px;font-size:20px;line-height:1.35}
.meta{margin:0;font-size:13px;color:var(--muted)}
.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-top:12px}
.kpi{background:var(--card);border:1px solid var(--border);border-radius:8px;padding:8px 6px;text-align:center}
.kpi span{display:block;font-size:11px;color:var(--muted)}
.kpi b{font-size:17px;color:var(--accent);font-family:Consolas,monospace}
.toolbar{position:sticky;top:0;z-index:5;background:var(--bg);padding:10px 0 8px;border-bottom:1px solid var(--border);margin:10px 0}
.search{width:100%;padding:10px 12px;font-size:15px;border:1px solid var(--border);border-radius:8px;
background:var(--card);color:var(--text)}
.pills{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
.pill{border:1px solid var(--border);background:var(--pill-bg);color:var(--text);border-radius:16px;
padding:5px 12px;font-size:13px;cursor:pointer}
.pill.active{background:var(--pill-act);color:var(--pill-act-tx);border-color:var(--pill-act);font-weight:600}
details.sec{margin:14px 0;background:var(--bg2);border:1px solid var(--border);border-radius:10px;padding:10px 12px}
details.sec>summary{font-size:16px;font-weight:700;cursor:pointer;list-style:none}
details.sec>summary::-webkit-details-marker{display:none}
.card-item{background:var(--card);border:1px solid var(--border);border-radius:8px;padding:12px;margin:10px 0}
.card-item[hidden]{display:none!important}
.card-title{font-size:15px;font-weight:700;margin:0 0 4px;word-break:break-word}
.badge{display:inline-block;padding:1px 7px;border-radius:10px;font-size:11px;border:1px solid var(--border);
color:var(--muted);margin-left:6px;vertical-align:middle}
pre.copy-box{margin:8px 0 6px;padding:10px;background:var(--code-bg);border:1px dashed var(--border);border-radius:6px;
font:13px/1.55 Consolas,Menlo,monospace;white-space:pre-wrap;word-break:break-all;color:var(--text)}
.btn-copy{display:inline-block;padding:6px 12px;font-size:13px;border:1px solid var(--accent);border-radius:6px;
background:transparent;color:var(--accent);cursor:pointer;font-weight:600}
.btn-copy.done{border-color:var(--ok);color:var(--ok)}
a{color:var(--accent);word-break:break-all;text-decoration:none}
a:hover{text-decoration:underline}
.art-body{margin-top:8px;font-size:14px;color:var(--text)}
.art-body h3,.art-body h4{margin:12px 0 4px;font-size:15px}
.art-body p{margin:6px 0}
.art-body ul,.art-body ol{margin:4px 0 8px;padding-left:20px}
.art-body blockquote{margin:8px 0;padding:6px 10px;border-left:3px solid var(--accent);background:var(--code-bg)}
.art-img{display:block;max-width:100%;height:auto;border-radius:8px;border:1px solid var(--border);margin:8px 0}
.art-fig{margin:10px 0;padding:8px;border:1px solid var(--border);border-radius:8px;background:var(--bg2)}
.art-fig figcaption{margin-top:6px;font-size:12px;color:var(--muted)}
.vid-card{margin:10px 0;padding:10px;border:1px solid var(--border);border-radius:8px;background:var(--bg2)}
.vid-meta{font-size:12px;color:var(--muted);margin-bottom:6px}
.art-nav{display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;padding:6px 0;margin:6px 0;border-top:1px dashed var(--border);border-bottom:1px dashed var(--border);font-size:12.5px}
.toc-list,.pool-list{margin:6px 0;padding-left:18px;font-size:13.5px}
.toc-list li,.pool-list li{margin:4px 0}
.badge.warn{border-color:#d97706;color:#b45309}
.badge.ok{border-color:var(--ok);color:var(--ok)}
.img-fallback{padding:8px 10px;margin:6px 0;border:1px dashed var(--border);border-radius:6px;font-size:13px;color:var(--muted)}
.empty-hint{display:none;text-align:center;padding:24px;color:var(--muted);font-size:14px}
footer{margin-top:24px;padding-top:12px;border-top:1px solid var(--border);font-size:12px;color:var(--muted);text-align:center}
@media (max-width:480px){.kpis{grid-template-columns:repeat(2,1fr)}}
""".strip()

# 渐进增强 Vanilla JS：严控 ≤ 3072 bytes（含 file:// 双重复制回退）
_JS = (
    "(function(){var q=document.getElementById('q'),ps=document.querySelectorAll('.pill'),"
    "cs=document.querySelectorAll('.card-item'),eh=document.getElementById('empty-hint'),cat='all';"
    "function apply(){var kw=(q&&q.value||'').trim().toLowerCase(),shown=0;"
    "for(var i=0;i<cs.length;i++){var el=cs[i],c=el.getAttribute('data-cat')||'',"
    "s=(el.getAttribute('data-search')||'').toLowerCase();"
    "var ok=(cat==='all'||c===cat)&&(!kw||s.indexOf(kw)>=0);el.hidden=!ok;if(ok)shown++;}"
    "if(eh)eh.style.display=shown?'none':'block';}"
    "if(q)q.addEventListener('input',apply);"
    "for(var i=0;i<ps.length;i++){ps[i].addEventListener('click',function(){"
    "cat=this.getAttribute('data-cat')||'all';"
    "for(var j=0;j<ps.length;j++)ps[j].classList.toggle('active',ps[j]===this);apply();});}"
    "function fbCopy(t,cb){try{var a=document.createElement('textarea');a.value=t;"
    "a.setAttribute('readonly','');a.style.cssText='position:fixed;left:-9999px;opacity:0';"
    "document.body.appendChild(a);a.select();a.setSelectionRange(0,t.length);"
    "var ok=document.execCommand('copy');document.body.removeChild(a);cb(!!ok);}catch(e){cb(false);}}"
    "function copyText(t,btn){var done=function(ok){if(!btn)return;var o=btn.textContent;"
    "btn.textContent=ok?'已复制':'请长按复制';btn.classList.toggle('done',ok);"
    "setTimeout(function(){btn.textContent=o;btn.classList.remove('done');},1600);};"
    "if(navigator.clipboard&&navigator.clipboard.writeText){"
    "navigator.clipboard.writeText(t).then(function(){done(true);},function(){fbCopy(t,done);});"
    "}else{fbCopy(t,done);}}"
    "document.addEventListener('click',function(ev){var b=ev.target;"
    "if(!b||!b.classList||!b.classList.contains('btn-copy'))return;"
    "var raw=b.getAttribute('data-copy');if(raw!==null)copyText(raw,b);});"
    "})();"
)


def _inline_md_html(text: str) -> str:
    s = html.escape(text, quote=True)
    s = re.sub(r"`([^`\n]+)`", lambda m: f"<code>{m.group(1)}</code>", s)
    s = re.sub(r"\*\*(.+?)\*\*", lambda m: f"<strong>{m.group(1)}</strong>", s)

    def _repl_link(m: re.Match[str]) -> str:
        label, raw_url = m.group(1), html.unescape(m.group(2))
        pub = _public_http_url(raw_url)
        if not pub:
            return label
        return f'<a href="{html.escape(pub, quote=True)}" target="_blank" rel="noopener noreferrer">{label}</a>'

    s = re.sub(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)", _repl_link, s)
    return s


def _md_to_safe_html(md: str, *, max_chars: int = 4000) -> str:
    raw = (md or "").strip()
    if len(raw) > max_chars:
        raw = raw[:max_chars].rstrip() + "\n\n（后文已按单页体积精简，完整正文见工作台）"
    out: list[str] = []
    in_code = False
    code_buf: list[str] = []
    list_tag: str | None = None

    def close_list() -> None:
        nonlocal list_tag
        if list_tag:
            out.append(f"</{list_tag}>")
            list_tag = None

    for line in raw.splitlines():
        s = line.rstrip()
        if s.lstrip().startswith(("```", "~~~")):
            close_list()
            if not in_code:
                in_code = True
                code_buf = []
            else:
                in_code = False
                code_txt = "\n".join(code_buf)
                out.append(f'<pre class="copy-box">{html.escape(code_txt)}</pre>')
            continue
        if in_code:
            code_buf.append(line)
            continue
        if not s.strip():
            close_list()
            continue
        m_h = re.match(r"^\s{0,3}(#{1,6})\s+(.*)$", s)
        m_ul = re.match(r"^\s*[-*+]\s+(.*)$", s)
        m_ol = re.match(r"^\s*\d+[.)]\s+(.*)$", s)
        if m_h:
            close_list()
            lvl = max(3, min(5, len(m_h.group(1)) + 1))
            out.append(f"<h{lvl}>{_inline_md_html(m_h.group(2))}</h{lvl}>")
        elif m_ul or m_ol:
            tag = "ul" if m_ul else "ol"
            if list_tag != tag:
                close_list()
                out.append(f"<{tag}>")
                list_tag = tag
            out.append(f"<li>{_inline_md_html((m_ul or m_ol).group(1))}</li>")
        elif s.lstrip().startswith(">"):
            close_list()
            out.append(f"<blockquote>{_inline_md_html(s.lstrip()[1:].strip())}</blockquote>")
        elif re.match(r"^\s*!\[[^\]]*\]\([^)]+\)\s*$", s):
            close_list()
            # 绝不渲染未内联的相对路径图片
            continue
        else:
            close_list()
            out.append(f"<p>{_inline_md_html(s)}</p>")

    if in_code and code_buf:
        out.append(f'<pre class="copy-box">{html.escape(chr(10).join(code_buf))}</pre>')
    close_list()
    return "".join(out)


def _resolve_assets_dir(report: Any) -> Path | None:
    ad = _field(report, "assets_dir", None)
    if ad:
        p = Path(str(ad))
        if p.is_dir():
            return p.resolve()
    hp = _field(report, "html_path", None)
    rid = str(_field(report, "report_id", "") or _field(report, "id", "") or "").strip()
    if hp and rid:
        cand = Path(str(hp)).parent / f"{rid}_assets"
        if cand.is_dir():
            return cand.resolve()
    return None


def _encode_image_webp(path: Path, *, max_dim: int = 720, quality: int = 72) -> str | None:
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(path) as img:
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGB")
            w, h = img.size
            if max(w, h) > max_dim:
                img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="WEBP", quality=quality, method=4)
            data = buf.getvalue()
        if not data:
            return None
        b64 = base64.b64encode(data).decode("ascii")
        return f"data:image/webp;base64,{b64}"
    except OSError:
        return None


def _safe_asset_path(base_dir: Path, rel: str) -> Path | None:
    try:
        from urllib.parse import unquote

        raw = str(rel or "").strip()
        if not raw:
            return None
        # 剥离 ?token=... 与 #fragment；兼容后端 /api/reports/{id}/assets/{name} 同源路径
        clean = raw.split("#", 1)[0].split("?", 1)[0].strip()
        if "/assets/" in clean:
            fname = unquote(clean.rsplit("/assets/", 1)[1]).strip()
            if not fname or "/" in fname or "\\" in fname or fname in (".", "..") or ".." in fname:
                return None
            p = Path(fname)
        else:
            p = Path(clean)
        base_resolved = base_dir.resolve()
        target = (p if p.is_absolute() else base_resolved / p).resolve()
        if target.parent == base_resolved or base_resolved in target.parents:
            if target.suffix.lower() in _IMG_EXT and target.is_file():
                return target
    except OSError:
        return None
    return None


def _build_html_doc(
    sec: dict[str, Any],
    *,
    article_limit: int,
    article_body_chars: int,
    include_images: bool,
    encoded_imgs: dict[str, str],
) -> str:
    e = html.escape
    k = sec["kpis"]
    kpi_html = "".join(
        f'<div class="kpi"><span>{e(lbl)}</span><b>{e(val)}</b></div>'
        for lbl, val in (
            ("有效消息", f"{k['messages_clean']}/{k['messages_raw']}"),
            ("专题", str(k["articles"])),
            ("网盘", str(k["netdisk"])),
            ("精选外链", str(k["links"])),
        )
    )

    body_parts: list[str] = []

    # 1. 一句话 & 风向 & 编号专题直达目录（总览四件套）
    shown_arts = sec["articles"][:article_limit]
    if sec["summary_line"] or sec["trends"] or shown_arts:
        trend_lis = "".join(f"<li>{e(t)}</li>" for t in sec["trends"][:4])
        sum_p = f'<p class="card-title">一句话：{e(sec["summary_line"])}</p>' if sec["summary_line"] else ""
        tr_ol = f"<ol>{trend_lis}</ol>" if trend_lis else ""
        toc_html = ""
        if shown_arts:
            toc_lis = "".join(
                f'<li><a href="#art-{a["seq"]:02d}">{a["seq"]:02d}. {e(a["title"])}</a>'
                + (' <span class="badge">备忘录</span>' if a.get("is_memo") else "")
                + '</li>'
                for a in shown_arts
            )
            toc_html = f'<div id="toc-articles"><p class="meta"><strong>编号专题直达目录（{len(shown_arts)} 篇）</strong></p><ul class="toc-list">{toc_lis}</ul></div>'
        body_parts.append(
            '<details class="sec" open><summary>今日风向与专题直达目录</summary>'
            f'<div class="card-item" data-cat="trends" data-search="{e(sec["summary_line"] + " " + " ".join(sec["trends"]))}">'
            f'{sum_p}{tr_ol}{toc_html}</div></details>'
        )

    # 2. 网盘资源（带独立复制框 + 双重复制按钮 + 变现清洗状态标）
    if sec["netdisk"]:
        nd_cards: list[str] = []
        for idx, item in enumerate(sec["netdisk"], 1):
            search_txt = " ".join(
                x for x in (item["provider"], item["title"], item.get("group_name"), item.get("note"), item.get("code")) if x
            )
            code_badge = f'<span class="badge">提取码 {e(item["code"])}</span>' if item.get("code") else ""
            m_lbl = str(item.get("monetize_label") or "待洗内阅线索")
            m_cls = "ok" if item.get("monetize_status") in ("ready", "monetize_ready") else "warn"
            m_badge = f'<span class="badge {m_cls}">{e(m_lbl)}</span>'
            src = f'<p class="meta">来源：{e(item["group_name"])}</p>' if item.get("group_name") else ""
            nd_cards.append(
                f'<div class="card-item" data-cat="netdisk" data-search="{e(search_txt)}">'
                f'<div class="card-title">{idx}. [{e(item["provider"])}] {e(item["title"])}{code_badge}{m_badge}</div>'
                f'{src}'
                f'<pre class="copy-box">{e(item["copy_text"])}</pre>'
                f'<button type="button" class="btn-copy" data-copy="{e(item["copy_text"])}">一键复制链接与提取码</button>'
                '</div>'
            )
        body_parts.append(
            f'<details class="sec" open><summary>热门网盘直存（{len(sec["netdisk"])}）</summary>{"".join(nd_cards)}</details>'
        )

    # 3. 精选 GitHub 与外链（四大资源池无宽表 ul/li 管道符）
    if sec["links"]:
        lk_cards: list[str] = []
        for idx, item in enumerate(sec["links"], 1):
            badge = f"★ {item['stars']}" if item.get("stars") else item["kind_label"]
            meta_obj = item.get("meta") if isinstance(item.get("meta"), dict) else {}
            parts_meta: list[str] = []
            if item.get("kind") == "github" and item.get("stars"):
                parts_meta.append(f"★ {item['stars']}")
            if item.get("kind") == "x":
                if meta_obj.get("likes") is not None:
                    parts_meta.append(f"赞 {meta_obj['likes']}")
                if meta_obj.get("retweets") is not None:
                    parts_meta.append(f"转 {meta_obj['retweets']}")
            if item.get("kind") == "wechat_article" and meta_obj.get("words"):
                parts_meta.append(f"{meta_obj['words']} 字")
            if item.get("note"):
                parts_meta.append(str(item["note"]))
            note_p = f'<p class="meta">{e(" ｜ ".join(parts_meta))}</p>' if parts_meta else ""
            search_txt = " ".join(x for x in (item["kind_label"], item["title"], item.get("note"), item.get("group_name")) if x)
            lk_cards.append(
                f'<div class="card-item" data-cat="links" data-search="{e(search_txt)}">'
                f'<div class="card-title">{idx}. <a href="{e(item["url"])}" target="_blank" rel="noopener noreferrer">{e(item["title"])}</a>'
                f'<span class="badge">{e(badge)}</span></div>{note_p}</div>'
            )
        body_parts.append(
            f'<details class="sec" open><summary>精选 GitHub 与外链（{len(sec["links"])}）</summary>{"".join(lk_cards)}</details>'
        )

    # 4. 专题文章（原生 <details open> 无需 JS 也完整展开，带顶底连读导航 + 视频关键帧卡）
    if shown_arts:
        art_cards: list[str] = []
        for idx_a, a in enumerate(shown_arts):
            prev_a = shown_arts[idx_a - 1] if idx_a > 0 else None
            next_a = shown_arts[idx_a + 1] if idx_a + 1 < len(shown_arts) else None
            nav_parts: list[str] = []
            if prev_a:
                nav_parts.append(f'<a href="#art-{prev_a["seq"]:02d}">← 上一篇 {prev_a["seq"]:02d}</a>')
            else:
                nav_parts.append('<span class="meta">已到首篇</span>')
            nav_parts.append('<a href="#toc-articles">目录</a>')
            if next_a:
                nav_parts.append(f'<a href="#art-{next_a["seq"]:02d}">下一篇 {next_a["seq"]:02d} →</a>')
            else:
                nav_parts.append('<span class="meta">已到末篇</span>')
            nav_html = f'<nav class="art-nav" aria-label="专题连读">{" ｜ ".join(nav_parts)}</nav>'

            src_line = " · ".join(a.get("sources") or [])
            search_txt = " ".join(x for x in (a["title"], a["hook"], a.get("category"), src_line) if x)
            img_html_parts: list[str] = []
            for img_rel in a.get("image_paths") or []:
                if include_images and img_rel in encoded_imgs:
                    img_html_parts.append(
                        f'<figure class="art-fig"><img class="art-img" src="{encoded_imgs[img_rel]}" alt="{e(Path(img_rel).name)}">'
                        f'<figcaption>{e(Path(img_rel).name)}</figcaption></figure>'
                    )
                else:
                    img_html_parts.append(
                        f'<div class="img-fallback">附图：{e(Path(img_rel).name)}（离线精简文字卡）</div>'
                    )
            vid_html_parts: list[str] = []
            for v in a.get("videos") or []:
                v_name = str(v.get("name") or "群视频")
                v_poster = str(v.get("poster_url") or "")
                v_meta_bits: list[str] = []
                if float(v.get("duration_sec") or 0) > 0:
                    v_meta_bits.append(f"{float(v['duration_sec']):.1f}s")
                if int(v.get("width") or 0) > 0 and int(v.get("height") or 0) > 0:
                    v_meta_bits.append(f"{int(v['width'])}×{int(v['height'])}")
                if v.get("why"):
                    v_meta_bits.append(str(v["why"]))
                poster_img = ""
                if include_images and v_poster and v_poster in encoded_imgs:
                    poster_img = f'<img class="art-img" src="{encoded_imgs[v_poster]}" alt="{e(v_name)} 关键帧">'
                vid_html_parts.append(
                    f'<div class="vid-card"><div class="vid-meta">视频：{e(v_name)}'
                    + (f'（{e(" · ".join(v_meta_bits))}）' if v_meta_bits else "")
                    + '</div>'
                    + poster_img
                    + '<p class="meta">离线单页未内嵌大体积视频流，请在本机工作台点击展开原视频播放。</p></div>'
                )
            body_html = _md_to_safe_html(a.get("body_md") or a["one_liner"], max_chars=article_body_chars)
            art_cards.append(
                f'<div id="art-{a["seq"]:02d}" class="card-item" data-cat="articles" data-search="{e(search_txt)}">'
                f'{nav_html}'
                f'<div class="card-title">{a["seq"]:02d}. {e(a["title"])}'
                + (f'<span class="badge">{e(a["category"])}</span>' if a.get("category") else "")
                + ('<span class="badge">备忘录</span>' if a.get("is_memo") else "")
                + '</div>'
                + (f'<p class="meta">{e(src_line)}</p>' if src_line else "")
                + f'<div class="art-body">{body_html}{"".join(img_html_parts)}{"".join(vid_html_parts)}</div>'
                + f'{nav_html}</div>'
            )
        body_parts.append(
            f'<details class="sec" open><summary>专题实操拆解（{len(shown_arts)}）</summary>{"".join(art_cards)}</details>'
        )
    elif sec.get("summary_md") or sec.get("full_md"):
        raw_md = (sec.get("full_md") or sec.get("summary_md") or "").strip()
        safe_body = _md_to_safe_html(raw_md, max_chars=article_body_chars)
        body_parts.append(
            '<details class="sec" open><summary>报告正文</summary>'
            f'<div class="card-item" data-cat="articles" data-search="{e(sec["title"])}">'
            f'<div class="art-body">{safe_body}</div></div></details>'
        )

    # 底部合法外部链接（仅非回环）
    footer_links: list[str] = []
    for k_name, lbl in (("feishu_doc", "打开飞书云文档"), ("feishu_wiki", "打开知识库")):
        u = _public_http_url((sec.get("doc_links") or {}).get(k_name))
        if u:
            footer_links.append(f'<a href="{e(u)}" target="_blank" rel="noopener noreferrer">{lbl}</a>')
    if sec.get("dashboard_url"):
        footer_links.append(f'<a href="{e(sec["dashboard_url"])}" target="_blank" rel="noopener noreferrer">打开工作台</a>')
    footer_extra = (" ｜ ".join(footer_links) + " · ") if footer_links else ""

    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{e(sec["title"])}</title>'
        f'<style>{_CSS}</style></head><body><div class="wrap">'
        f'<header class="hdr"><h1>{e(sec["title"])}</h1>'
        f'<p class="meta">{e(sec["date_label"])}'
        + (f' · {e(sec["window_label"])}' if sec["window_label"] else "")
        + '</p>'
        f'<div class="kpis">{kpi_html}</div></header>'
        '<div class="toolbar">'
        '<input id="q" class="search" type="search" placeholder="输入关键词筛选网盘、项目或专题…">'
        '<div class="pills">'
        '<button type="button" class="pill active" data-cat="all">全部</button>'
        '<button type="button" class="pill" data-cat="netdisk">网盘</button>'
        '<button type="button" class="pill" data-cat="links">外链</button>'
        '<button type="button" class="pill" data-cat="articles">专题</button>'
        '</div></div>'
        '<div id="empty-hint" class="empty-hint">未找到匹配的条目</div>'
        + "".join(body_parts)
        + f'<footer>{footer_extra}完整归档已保存至本机工作台 · 单文件离线手机版（零外链依赖）</footer>'
        + f'</div><script>{_JS}</script></body></html>'
    )


def render_mobile_html(report: Any, *, max_size_kb: int = 1536) -> str:
    """生成零外部依赖、暗/昼自适应（>=7:1）、无 JS 全展开可读、<=3KB JS、WebP 控体积的离线手机 HTML。"""
    max_bytes = max(4 * 1024, int(max_size_kb) * 1024)
    sec = build_mobile_sections(report, max_netdisk=10, max_links=10)

    if sec["confidential"]:
        return (
            '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>涉密内参已隔离</title><style>{_CSS}</style></head>'
            '<body><div class="wrap"><div class="hdr"><h1>涉密签约群内参已隔离</h1>'
            '<p class="meta">涉密内参严禁导出为离线手机文件，请在本机工作台使用独立涉密密钥查阅。</p>'
            '</div></div></body></html>'
        )

    # 先按文字版测量基线体积，再在剩余预算内逐张内联 <=720px WebP 图片
    assets_dir = _resolve_assets_dir(report)
    encoded_imgs: dict[str, str] = {}
    base_html = _build_html_doc(
        sec,
        article_limit=len(sec["articles"]),
        article_body_chars=3500,
        include_images=False,
        encoded_imgs={},
    )
    used_bytes = len(base_html.encode("utf-8"))

    if assets_dir is not None and used_bytes < max_bytes - 4096:
        candidate_rels: list[str] = []
        for a in sec["articles"]:
            for rel in a.get("image_paths") or []:
                if rel and rel not in candidate_rels:
                    candidate_rels.append(rel)
            for v in a.get("videos") or []:
                p_rel = str(v.get("poster_url") or "")
                if p_rel and p_rel not in candidate_rels:
                    candidate_rels.append(p_rel)
        for rel in candidate_rels[:12]:
            p = _safe_asset_path(assets_dir, rel)
            if p is None:
                continue
            data_uri = _encode_image_webp(p, max_dim=720, quality=72)
            if not data_uri:
                continue
            # 估算嵌入 data URI 带来的额外字节（约 URI 长度 + img 标签开销，减去 fallback 文本）
            delta = len(data_uri.encode("utf-8")) + 64
            if used_bytes + delta <= max_bytes:
                encoded_imgs[rel] = data_uri
                used_bytes += delta
            else:
                break

    # 按预算尝试：先带内联图 -> 超限则降级为纯文字卡 -> 继续超限则裁剪正文长度
    attempts: list[tuple[bool, int, int]] = []
    if encoded_imgs:
        attempts.append((True, len(sec["articles"]), 3500))
    attempts.extend([
        (False, len(sec["articles"]), 3500),
        (False, len(sec["articles"]), 1200),
        (False, min(6, len(sec["articles"])), 600),
        (False, min(3, len(sec["articles"])), 280),
        (False, 0, 200),
    ])
    for inc_img, art_lim, body_lim in attempts:
        doc = _build_html_doc(
            sec,
            article_limit=art_lim,
            article_body_chars=body_lim,
            include_images=inc_img,
            encoded_imgs=encoded_imgs,
        )
        if len(doc.encode("utf-8")) <= max_bytes:
            return doc

    # 极端小 max_size_kb 下的硬保底
    sec_trim = dict(sec)
    sec_trim["netdisk"] = sec["netdisk"][:3]
    sec_trim["links"] = sec["links"][:3]
    sec_trim["articles"] = []
    doc = _build_html_doc(sec_trim, article_limit=0, article_body_chars=120, include_images=False, encoded_imgs={})
    if len(doc.encode("utf-8")) <= max_bytes:
        return doc
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>摘要</title></head>'
        f'<body><h1>{html.escape(sec["title"][:40])}</h1><p>完整归档已保存至本机工作台。</p></body></html>'
    )


__all__ = ["render_mobile_html"]
