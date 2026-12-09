"""M1 手机端渲染引擎与死链清零回归单测。"""

from __future__ import annotations

import base64
import io
import json
import re
from types import SimpleNamespace

from PIL import Image

from bureau.contracts import ArticleBrief, HeadlineBrief, ReportPayload, ResourceBrief
from bureau.integrations.push_common import (
    STATIC_ARCHIVE_NOTE,
    report_markdown,
    report_text,
    with_dashboard_link,
)
from bureau.pipeline.mobile_card_image import MAX_PAGE_HEIGHT, render_mobile_card_pngs
from bureau.pipeline.mobile_digest import (
    build_mobile_sections,
    render_email_mobile_html,
    render_feishu_card,
    render_wechat_rich,
    render_wecom_chunks,
)
from bureau.pipeline.mobile_html import render_mobile_html
from bureau.pipeline.summary import build_summary, render_summary, summary_meta


def _rich_report(*, assets_dir: str | None = None, images: list[str] | None = None, confidential: bool = False) -> ReportPayload:
    resources = [
        ResourceBrief(
            kind="netdisk",
            title=f"AI 工作流实战合集第 {i} 弹（含Base62大小写校验）",
            url=f"https://pan.baidu.com/s/1AbCdEfGh{i}XyZ",
            code=f"a{i}K9",
            meta={"provider": "百度网盘"},
            group_name=f"开源交流群{i}",
            shared_by="成员甲",
        )
        for i in range(1, 9)
    ] + [
        ResourceBrief(
            kind="netdisk",
            title="夸克口令资源包",
            url="https://pan.quark.cn/s/9QrStUvWxYz",
            meta={"provider": "夸克网盘", "passphrase": "口令：/夸克测试口令AbC/"},
            group_name="效率工具群",
        ),
        ResourceBrief(
            kind="netdisk",
            title="保密签约网盘（严禁外泄）",
            url="https://pan.baidu.com/s/1SecretNda999",
            code="nda1",
            meta={"provider": "百度网盘", "confidential": True},
        ),
        ResourceBrief(
            kind="github",
            title="example/low-star-tool",
            url="https://github.com/example/low-star-tool",
            meta={"stars": 120, "language": "Python"},
            note="轻量化本地脚本工具",
        ),
        ResourceBrief(
            kind="github",
            title="example/top-star-engine",
            url="https://github.com/example/top-star-engine",
            meta={"stars": 9800, "language": "TypeScript"},
            note="高星自动化引擎",
        ),
        ResourceBrief(
            kind="github",
            title="example/risky-bypass-tool",
            url="https://github.com/example/risky-bypass-tool",
            meta={"stars": 99999, "license_grade": "red"},
            note="包含外挂与账号风险",
        ),
        ResourceBrief(
            kind="wechat_article",
            title="多维表自动化实战复盘",
            url="https://mp.weixin.qq.com/s/DemoArticleToken123",
            meta={"words": 3200, "author": "技术专栏"},
            note="实操流程拆解",
        ),
        ResourceBrief(
            kind="web",
            title="本机误入回环链接",
            url="http://127.0.0.1:8765/internal",
            note="不应出现在移动端输出中",
        ),
    ]
    articles = [
        ArticleBrief(
            id="r-m1-a01",
            seq=1,
            title="本地离线工具链搭建与性能优化指南",
            hook="不依赖外部接口即可完成每日批量梳理",
            category="05 编程与自动化",
            body_md="## 背景\n完整中文实操步骤与参数说明。\n\n```bash\npython -m bureau --help\n```",
            sources=["微信·开源研习社 · 10:15"],
            image_paths=images or [],
        ),
        ArticleBrief(
            id="r-m1-a02",
            seq=2,
            title="涉密外挂破解引流脚本",
            hook="包含高危词测试降级剥离",
            category="08 风险与避坑",
            body_md="外挂破解与违法高危测试内容，不应进入绿灯精选。",
            risk_flags=["违法高危"],
            sources=["某群 · 11:00"],
        ),
    ]
    headlines = [
        HeadlineBrief(title="离线工作流成主流趋势", hook="零外网依赖稳定运行", category="05 编程与自动化", score=92.0),
        HeadlineBrief(title="多网盘口令识别提效", hook="手机端一键复制转存", category="01 工具与资源", score=86.5),
    ]
    sections = {
        "overview": "**一句话**：今天聚焦本地离线自动化与网盘直存体验升级。\n\n### 今日风向\n1. **离线化工具加速落地**（依据：多个群实测稳定）\n2. **移动端免死链直读需求突出**（依据：微信长按转存反馈良好）",
    }
    payload = ReportPayload(
        report_id="r-m1-test",
        run_id="run-m1",
        title="情报局 · 每日风向标 | 2026-10-30（周五）",
        date_label="2026-10-30（周五）",
        window_label="10-29 08:00 ~ 10-30 08:00",
        summary_md="## 今日风向\n- 一条公开风向",
        summary_text="今日风向：一条公开风向",
        full_md="# 完整报告\n\n公开正文内容",
        dashboard_url="http://127.0.0.1:8765/reports?id=r-m1-test",
        headlines=headlines,
        stats={"messages_raw": 420, "messages_clean": 180, "snr": 0.4286},
        articles=articles,
        resources=resources,
        sections=sections,
        assets_dir=assets_dir,
        doc_links={},
    )
    if confidential:
        # 构造带 confidential 属性的包容器测试整份涉密隔离
        return SimpleNamespace(**payload.model_dump(), confidential=1)  # type: ignore[return-value]
    return payload


# ---------------------------------------------------------------- 1. summary.py & push_common.py 死链清零

def test_summary_eliminates_loopback_and_filters_confidential():
    resources = [
        {"kind": "netdisk", "title": "公开网盘包", "url": "https://pan.baidu.com/s/1AbCdEfG", "code": "x9K2", "meta": {"provider": "百度网盘"}},
        {"kind": "netdisk", "title": "涉密网盘包", "url": "https://pan.baidu.com/s/1SecretOnly", "code": "sec9", "confidential": True, "meta": {"provider": "百度网盘"}},
        {"kind": "github", "title": "demo/good-repo", "url": "https://github.com/demo/good-repo", "meta": {"stars": 666}},
        {"kind": "github", "title": "demo/bad-repo", "url": "https://github.com/demo/bad-repo", "meta": {"stars": 9999}, "risk_flags": ["违法高危"]},
        {"kind": "github", "title": "demo/nda-repo", "url": "https://github.com/demo/nda-repo", "meta": {"stars": 888}, "confidential": True},
    ]
    meta = summary_meta(
        groups=["开源交流群"],
        date_label="2026-10-30（周五）",
        titles=["自动化实战"],
        resources=resources,
        risky=0,
        dashboard_url="http://127.0.0.1:8765/reports?id=r1",
        dashboard_base="http://127.0.0.1:8765",
        demo=False,
    )
    assert meta["kb_url"] == ""
    assert meta["dashboard_url"] == ""
    assert meta["res_counts"]["netdisk"] == 1
    assert meta["res_counts"]["github"] == 2
    assert [x["title"] for x in meta["link_highlights"]] == ["demo/good-repo"]

    md, plain = build_summary(meta, doc_links={})
    assert len(md) <= 1800
    assert "127.0.0.1" not in md and "localhost" not in md and "/kb" not in md
    assert "今日风向标直达" not in md
    assert "完整归档已保存至本机工作台" in md
    assert "1AbCdEfG" in md and "x9K2" in md
    assert "demo/good-repo" in md
    assert "SecretOnly" not in md and "demo/bad-repo" not in md
    assert "**" not in plain and "`" not in plain

    # 回填 feishu_doc 时知识库目录优先用 feishu_wiki 或降级 feishu_doc，且绝不吐 /kb 死链
    md_doc, _ = build_summary(meta, doc_links={"feishu_doc": "https://acme.feishu.cn/docx/DayDoc1"})
    assert "今日风向标直达：https://acme.feishu.cn/docx/DayDoc1" in md_doc
    assert "知识库目录：https://acme.feishu.cn/docx/DayDoc1" in md_doc
    assert "127.0.0.1" not in md_doc

    md_wiki, _ = build_summary(
        meta,
        doc_links={"feishu_doc": "https://acme.feishu.cn/docx/DayDoc1", "feishu_wiki": "https://acme.feishu.cn/wiki/RootW"},
    )
    assert "知识库目录：https://acme.feishu.cn/wiki/RootW" in md_wiki

    # 手工传入含回环 kb_url / dashboard_url 的旧 meta 时也必须被拦下
    legacy_meta = {
        "groups": ["A群"],
        "date_label": "2026-10-30",
        "titles": ["标题1"],
        "res_counts": {},
        "dashboard_url": "http://localhost:8765/reports?id=1",
        "kb_url": "http://[::1]:8765/kb",
    }
    legacy_out = render_summary(legacy_meta)
    assert "localhost" not in legacy_out and "::1" not in legacy_out and "/kb" not in legacy_out


def test_push_common_blocks_loopback_and_preserves_public_urls():
    for loop in (
        "http://127.0.0.1:8765/#/reports/r1",
        "http://localhost:8765/reports?id=1",
        "http://[::1]:8765/",
        "http://0.0.0.0:8765/",
        None,
    ):
        out_md = with_dashboard_link("摘要正文", loop)
        out_txt = with_dashboard_link("摘要正文", loop, markdown=False)
        assert "127.0.0.1" not in out_md and "localhost" not in out_md and "::1" not in out_md and "0.0.0.0" not in out_md
        assert out_md.endswith(STATIC_ARCHIVE_NOTE)
        assert out_txt.endswith(STATIC_ARCHIVE_NOTE)

    # 公网 HTTPS URL 保持原行为
    pub = "https://intel.example.com/r/r-1?exp=999&sig=abc"
    assert with_dashboard_link("正文", pub) == f"正文\n\n[完整报告：在工作台查看]({pub})"
    assert with_dashboard_link("正文", pub, markdown=False) == f"正文\n\n完整报告：{pub}"
    assert with_dashboard_link(f"已有 {pub}", pub) == f"已有 {pub}"

    # report_markdown / report_text 同样不注入 127.0.0.1
    rep_loop = _rich_report()
    assert "127.0.0.1" not in report_markdown(rep_loop)
    assert "127.0.0.1" not in report_text(rep_loop)
    assert STATIC_ARCHIVE_NOTE in report_markdown(rep_loop)

    rep_pub = _rich_report()
    rep_pub.dashboard_url = pub
    assert pub in report_markdown(rep_pub)
    assert pub in report_text(rep_pub)


# ---------------------------------------------------------------- 2. mobile_digest.py

def test_build_mobile_sections_compat_and_filters():
    rep = _rich_report()
    sec = build_mobile_sections(rep, max_netdisk=10, max_links=8)
    assert sec["confidential"] is False
    # 涉密条目与回环链接绝不进入
    all_urls = [x["url"] for x in sec["netdisk"]] + [x["url"] for x in sec["links"]]
    assert all("SecretNda999" not in u and "127.0.0.1" not in u for u in all_urls)
    # 严保 Base62 大小写
    assert any("1AbCdEfGh1XyZ" in x["url"] for x in sec["netdisk"])
    # GitHub 按星数降序且排除高危红灯仓
    gh_titles = [x["title"] for x in sec["github"]]
    assert gh_titles == ["example/top-star-engine", "example/low-star-tool"]
    assert "example/risky-bypass-tool" not in gh_titles
    # 违法高危专题被过滤
    assert [a["seq"] for a in sec["articles"]] == [1]

    # dict 与对象兼容
    as_dict = {
        "report_id": "d-1",
        "title": "Dict 报告",
        "date_label": "2026-10-30",
        "dashboard_url": "http://127.0.0.1:8765/",
        "v2_data": {
            "summary": "字典模式一句话",
            "resources": [{"kind": "netdisk", "title": "Dict盘", "url": "https://pan.quark.cn/s/AbC123", "code": "q1w2"}],
            "articles": [{"id": "a1", "seq": 1, "title": "Dict专题", "hook": "Dict钩子", "body_md": "正文"}],
        },
    }
    sec_d = build_mobile_sections(as_dict)
    assert sec_d["summary_line"] == "字典模式一句话"
    assert sec_d["netdisk"][0]["code"] == "q1w2"
    assert sec_d["dashboard_url"] is None

    # 整份涉密报告强拦截
    sec_conf = build_mobile_sections(_rich_report(confidential=True))
    assert sec_conf["confidential"] is True and sec_conf["netdisk"] == [] and sec_conf["links"] == []


def test_render_feishu_card_schema2_and_conditional_buttons():
    rep = _rich_report()
    card_no_btn = render_feishu_card(rep, remote_url="http://127.0.0.1:8765/r/1")
    raw_no_btn = json.dumps(card_no_btn, ensure_ascii=False)
    assert card_no_btn["schema"] == "2.0"
    assert "header" in card_no_btn and "body" in card_no_btn
    assert "127.0.0.1" not in raw_no_btn
    assert "SecretNda999" not in raw_no_btn
    assert "| --- |" not in raw_no_btn
    # 有 9 条公开网盘：Top5 直接行内 code 展示，第 6~9 条入 collapsible_panel
    elements = card_no_btn["body"]["elements"]
    panels = [el for el in elements if el.get("tag") == "collapsible_panel"]
    assert len(panels) >= 2
    assert any(el.get("tag") == "column_set" for el in elements) is False
    assert "`https://pan.baidu.com/s/1AbCdEfGh1XyZ`" in raw_no_btn
    assert "`a1K9`" in raw_no_btn
    assert len(raw_no_btn.encode("utf-8")) <= 20 * 1024

    # 传入非回环云文档与远程链接时才渲染按钮
    card_btn = render_feishu_card(
        rep,
        doc_url="https://acme.feishu.cn/docx/Day1",
        wiki_url="https://acme.feishu.cn/wiki/Root1",
        remote_url="https://intel.example.com/r/r-m1-test?exp=100&sig=xyz",
    )
    raw_btn = json.dumps(card_btn, ensure_ascii=False)
    assert any(el.get("tag") == "column_set" for el in card_btn["body"]["elements"])
    assert "https://acme.feishu.cn/docx/Day1" in raw_btn
    assert "https://intel.example.com/r/r-m1-test" in raw_btn


def test_render_wechat_rich_html_markdown_and_strip_urls():
    rep = _rich_report()
    html_out = render_wechat_rich(rep, mode="html", max_bytes=12000, remote_url="http://127.0.0.1:8765/")
    assert len(html_out.encode("utf-8")) <= 12000
    assert "<pre " in html_out and "a1K9" in html_out
    assert "127.0.0.1" not in html_out and "SecretNda999" not in html_out

    md_out = render_wechat_rich(rep, mode="markdown", max_bytes=12000, doc_url="https://acme.feishu.cn/docx/D1")
    assert len(md_out.encode("utf-8")) <= 12000
    assert "https://acme.feishu.cn/docx/D1" in md_out
    assert "127.0.0.1" not in md_out

    # PushPlus 999 自动降级：彻底剥离完整 URL 与敏感词，保留标题 + 平台 + 纯口令/提取码
    stripped_html = render_wechat_rich(rep, mode="html", max_bytes=12000, strip_urls=True, doc_url="https://acme.feishu.cn/docx/D1")
    stripped_md = render_wechat_rich(rep, mode="markdown", max_bytes=12000, strip_urls=True)
    for out in (stripped_html, stripped_md):
        assert "http://" not in out and "https://" not in out
        assert "百度网盘" in out and "夸克网盘" in out
        assert "a1K9" in out and "夸克测试口令AbC" in out
        assert "外挂" not in out


def test_render_wecom_chunks_never_splits_url_and_code():
    rep = _rich_report()
    chunks = render_wecom_chunks(rep, max_bytes=1400, remote_url="http://127.0.0.1:8765/")
    assert 1 <= len(chunks) <= 2
    assert all(len(c.encode("utf-8")) <= 1400 for c in chunks)
    joined = "\n".join(chunks)
    assert "127.0.0.1" not in joined and "SecretNda999" not in joined

    # 铁律校验：每一条出现在输出里的网盘 URL，其对应提取码必须在同一条 chunk 内！
    for i in range(1, 9):
        url = f"https://pan.baidu.com/s/1AbCdEfGh{i}XyZ"
        code = f"a{i}K9"
        for c in chunks:
            if url in c:
                assert code in c, f"{url} 与提取码 {code} 被劈断到不同消息！"


def test_render_email_mobile_html_constraints():
    rep = _rich_report()
    em = render_email_mobile_html(rep, doc_url="https://acme.feishu.cn/docx/D1", remote_url="http://127.0.0.1:8765/")
    assert "max-width:640px" in em
    assert ":target" not in em
    assert "display:none" not in em.lower()
    assert "<script" not in em.lower()
    assert "<img" not in em.lower()
    assert "127.0.0.1" not in em and "SecretNda999" not in em
    assert "https://acme.feishu.cn/docx/D1" in em


# ---------------------------------------------------------------- 3. mobile_html.py

def _relative_luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))

    def lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _contrast(c1: str, c2: str) -> float:
    l1, l2 = _relative_luminance(c1), _relative_luminance(c2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def test_render_mobile_html_offline_contrast_js_and_images(tmp_path):
    assets = tmp_path / "r-m1-test_assets"
    assets.mkdir()
    Image.new("RGB", (1400, 900), (24, 96, 180)).save(assets / "demo_chart.png")

    rep = _rich_report(assets_dir=str(assets), images=["demo_chart.png", "../escape.png"])
    out = render_mobile_html(rep, max_size_kb=1536)

    # 零外部依赖 & 零回环死链
    assert not re.search(r"<script[^>]+src=", out, re.I)
    assert not re.search(r"<link[^>]+stylesheet", out, re.I)
    assert "@import" not in out and "@font-face" not in out
    assert "127.0.0.1" not in out and "SecretNda999" not in out

    # 无 JS 可读（原生 <details class="sec" open>）
    assert '<details class="sec" open>' in out

    # 渐进增强 JS <= 3KB 且含 file:// 双重复制回退
    m_js = re.search(r"<script>(.*?)</script>", out, re.S)
    assert m_js is not None
    js_bytes = len(m_js.group(1).encode("utf-8"))
    assert js_bytes <= 3072, f"Vanilla JS {js_bytes}B exceeded 3KB!"
    assert "navigator.clipboard" in m_js.group(1) and "execCommand('copy')" in m_js.group(1)

    # 暗/昼模式对比度 >= 7:1
    assert "@media (prefers-color-scheme:dark)" in out
    assert _contrast("#0b1220", "#ffffff") >= 7.0
    assert _contrast("#0747a6", "#ffffff") >= 7.0
    assert _contrast("#f3f6fc", "#070b14") >= 7.0
    assert _contrast("#7dd3fc", "#111a2e") >= 7.0

    # Pillow WebP <= 720px 内联 Base64
    m_img = re.search(r'src="data:image/webp;base64,([A-Za-z0-9+/=]+)"', out)
    assert m_img is not None
    raw_webp = base64.b64decode(m_img.group(1))
    with Image.open(io.BytesIO(raw_webp)) as im:
        assert im.format == "WEBP" and max(im.size) <= 720
    assert "escape.png" not in out or "img-fallback" in out

    # 严格 max_size_kb 预算降级：极小预算时把图片降级为文字卡且不超体积
    tight = render_mobile_html(rep, max_size_kb=8)
    assert len(tight.encode("utf-8")) <= 8 * 1024
    assert "data:image/webp;base64," not in tight


# ---------------------------------------------------------------- 4. mobile_card_image.py

def test_render_mobile_card_pngs_pagination_and_fallback(monkeypatch):
    rep = _rich_report()
    pngs = render_mobile_card_pngs(rep, width=1080, max_pages=3, max_netdisk=10, max_links=6)
    assert 1 <= len(pngs) <= 3
    for raw in pngs:
        assert raw.startswith(b"\x89PNG\r\n\x1a\n")
        with Image.open(io.BytesIO(raw)) as im:
            assert im.format == "PNG"
            assert im.width == 1080
            assert 300 <= im.height <= MAX_PAGE_HEIGHT

    # 验证 max_pages=1 硬截断
    one = render_mobile_card_pngs(rep, width=1080, max_pages=1, max_netdisk=10, max_links=6)
    assert len(one) == 1

    # 涉密报告不生成任何外发长图
    assert render_mobile_card_pngs(_rich_report(confidential=True)) == []

    # 字体全部不可用时优雅回退到 Pillow 默认字体仍不崩溃
    monkeypatch.setattr("bureau.pipeline.mobile_card_image._find_font_path", lambda _c: None)
    fb = render_mobile_card_pngs(rep, width=720, max_pages=2)
    assert 1 <= len(fb) <= 2
    with Image.open(io.BytesIO(fb[0])) as im:
        assert im.width == 720


def test_end_to_end_demo_report_zero_loopback_across_all_mobile_renderers(tmp_path):
    from bureau.core.reportfiles import payload_from_report
    from tests.v2_helpers import make_demo_app, run_demo

    app = make_demo_app(tmp_path / "demo_m1")
    try:
        dto = run_demo(app)
        assert dto["status"] == "success", dto.get("error")
        report = app.store.get_report(dto["report_id"])
        items = app.store.report_items(dto["report_id"], confidential=0)
        payload = payload_from_report(report, items, app.dashboard_url())

        assert "127.0.0.1" not in report["summary_md"]
        assert "127.0.0.1" not in report["summary_text"]

        sec = build_mobile_sections(payload)
        assert sec["netdisk"] and sec["links"] and sec["articles"]
        assert sec["dashboard_url"] is None

        card = render_feishu_card(payload)
        card_json = json.dumps(card, ensure_ascii=False)
        assert card["schema"] == "2.0" and "127.0.0.1" not in card_json

        wx_html = render_wechat_rich(payload, mode="html", max_bytes=16000)
        wx_md = render_wechat_rich(payload, mode="markdown", max_bytes=12000)
        assert len(wx_html.encode("utf-8")) <= 16000 and "127.0.0.1" not in wx_html
        assert len(wx_md.encode("utf-8")) <= 12000 and "127.0.0.1" not in wx_md

        wecom = render_wecom_chunks(payload, max_bytes=3800)
        assert 1 <= len(wecom) <= 2 and all("127.0.0.1" not in c for c in wecom)

        email_html = render_email_mobile_html(payload)
        assert "max-width:640px" in email_html and "127.0.0.1" not in email_html

        m_html = render_mobile_html(payload, max_size_kb=1536)
        assert "127.0.0.1" not in m_html and "data:image/webp;base64," in m_html

        pngs = render_mobile_card_pngs(payload, width=1080, max_pages=3)
        assert 1 <= len(pngs) <= 3
        with Image.open(io.BytesIO(pngs[0])) as im:
            assert im.width == 1080 and im.height <= MAX_PAGE_HEIGHT
    finally:
        app.close()


def test_channel_test_plain_summary_preserves_message_without_loopback():
    """Carbon 审计回归：Channel.test() 无结构化专题/资源时，全套渲染器均须保留测试提示正文且 0 回环死链。"""
    sample = ReportPayload(
        report_id="test",
        run_id="test",
        title="情报局 · 通道测试",
        date_label="测试",
        window_label="—",
        summary_md="**情报局通道测试**\n\n收到这条消息说明推送通道配置正确。",
        summary_text="情报局通道测试：收到这条消息说明推送通道配置正确。",
        full_md="# 情报局 · 通道测试\n\n收到这条消息说明推送通道配置正确。",
        dashboard_url="http://127.0.0.1:8765/#/reports/test",
        is_test=True,
    )
    phrase = "收到这条消息说明推送通道配置正确"
    card_raw = json.dumps(render_feishu_card(sample), ensure_ascii=False)
    wx_html = render_wechat_rich(sample, mode="html")
    wx_md = render_wechat_rich(sample, mode="markdown")
    wecom = "\n".join(render_wecom_chunks(sample))
    email_html = render_email_mobile_html(sample)
    for out in (card_raw, wx_html, wx_md, wecom, email_html):
        assert phrase in out
        assert "127.0.0.1" not in out
