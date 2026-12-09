"""M2 并发工人 1/4 专项单测：零漏 URL/口令/提取码提取、Base62 规范化、14 网盘与分类 v2、退避与解耦、采集清洗补漏。"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from datetime import timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest

from bureau.collectors.feishu_lark import normalize_content
from bureau.contracts import MessageKind
from bureau.core.textutil import (
    URL_RE,
    canonicalize_url,
    extract_passcode,
    extract_share_tokens,
    extract_urls,
    norm_for_dedupe,
    norm_url,
)
from bureau.integrations.chat_formats import wda_message_to_raw, weflow_message_to_raw
from bureau.integrations.onebot import parse_json_card, parse_json_card_urls, segments_to_text
from bureau.llm.base import LLMResult
from bureau.pipeline.clean import clean_rows
from bureau.pipeline.compose_research import _is_placeholder_title, run_enrich
from bureau.pipeline.models import CleanMsg, Item, RunContext
from bureau.research import links as research_links
from bureau.research.links import (
    _summarize_github_with_active_llm,
    classify_link,
    classify_link_v2,
    detect_netdisk_provider,
    enrich_link,
    extract_code,
    netdisk_provider,
)
from bureau.research.models import LinkMeta, ResearchContext
from tests.factories import T0, row

TZ8 = ZoneInfo("Asia/Shanghai")
PUBLIC_IP = "93.184.216.34"

CLEAN_CFG = {
    "drop_kinds": ["system", "recall", "redpacket", "sticker"],
    "min_chars": 4,
    "dedupe_min_chars": 12,
    "low_info_patterns": [r"^(收到|好的?|\+1|6+|哈+)[!！。.~\s]*$", r"^\[(图片|表情)\]$", "拍了拍"],
    "desensitize": True,
}
CLEAN_PRIV = {"desensitize": ["phone", "email", "idcard", "bankcard", "wechat_id"]}


async def _fake_resolver(_host: str, _port: int = 443) -> list[str]:
    return [PUBLIC_IP]


# ---------------------------------------------------------------- 1. textutil: URL_RE / canonicalize_url / extract_urls


def test_url_re_excludes_cjk_fullwidth_and_supports_balanced_parens():
    # CJK 粘连不再破坏链接
    s1 = "资料来了https://pan.quark.cn/s/AbCd1234提取码9xYz，快存"
    assert extract_urls(s1) == ["https://pan.quark.cn/s/AbCd1234"]

    s2 = "推荐项目https://github.com/owner/RepoName（很好用）还有https://pan.baidu.com/s/1XyZ99🔥必看"
    assert extract_urls(s2) == ["https://github.com/owner/RepoName", "https://pan.baidu.com/s/1XyZ99"]

    # 平衡圆括号（Wikipedia）
    wiki = "https://en.wikipedia.org/wiki/Python_(programming_language)"
    assert extract_urls(f"参考词条：{wiki}。") == [wiki]
    assert extract_urls(f"看这里（{wiki}）") == [wiki]
    assert extract_urls(f"[Python]({wiki})") == [wiki]
    assert extract_urls("(see https://example.com/docs/v2)") == ["https://example.com/docs/v2"]
    assert URL_RE.search(f"{wiki}中文说明").group(0) == wiki


def test_canonicalize_url_preserves_base62_case_and_mobile_spa_hash():
    # 仅小写 scheme 与 host，严格保留 path 与 query 的 Base62 大小写
    u_upper = "HTTPS://PAN.BAIDU.COM/s/1AbCdEfGh?pwd=XyZ9&utm_source=wx&from=singlemessage&isappinstalled=0"
    assert canonicalize_url(u_upper) == "https://pan.baidu.com/s/1AbCdEfGh?pwd=XyZ9"
    assert norm_url("https://pan.baidu.com/s/1AbCd") != norm_url("https://pan.baidu.com/s/1abcd")

    # 剥离公众号与常见跟踪参数（spm / chksm / poc_token / utm_*）与 #wechat_redirect
    wx = (
        "https://MP.WEIXIN.QQ.COM/s?__biz=MzI1AbC==&mid=100&idx=1&sn=AbCdEf"
        "&chksm=deadbeef&poc_token=tok123&spm=a.b.c&utm_campaign=test#wechat_redirect"
    )
    assert canonicalize_url(wx) == "https://mp.weixin.qq.com/s?__biz=MzI1AbC==&mid=100&idx=1&sn=AbCdEf"

    # 保留移动云盘 yun.139.com / caiyun.139.com 的 #/ SPA 路由，仅剥离 #提取码:... 伪锚点
    m1 = "HTTPS://YUN.139.COM/shareweb/#/w/i/2q5CAbCdEf"
    assert canonicalize_url(m1) == "https://yun.139.com/shareweb/#/w/i/2q5CAbCdEf"

    m2 = "https://caiyun.139.com/m/i?1A5CwAbCd#提取码:9xYz"
    assert canonicalize_url(m2) == "https://caiyun.139.com/m/i?1A5CwAbCd"

    m3 = "https://yun.139.com/shareweb/#/w/i/2q5CAbCdEf#提取码:a7k2"
    assert canonicalize_url(m3) == "https://yun.139.com/shareweb/#/w/i/2q5CAbCdEf"

    q_pseudo = "https://pan.quark.cn/s/AbCd1234#提取码:k8m3"
    assert canonicalize_url(q_pseudo) == "https://pan.quark.cn/s/AbCd1234"


def test_extract_urls_bare_domains_deobfuscation_and_no_false_positives():
    # 高置信裸域名提取
    text = (
        "看这几个：github.com/owner/cool-repo 还有 pan.quark.cn/s/AbCd1234 "
        "pan.baidu.com/s/1XyZ99 drive.uc.cn/s/UcTest12 x.com/jack/status/20 "
        "t.me/open_tech_channel 和 183123.mshare.123pan.cn/s/AbC12"
    )
    urls = extract_urls(text)
    assert urls == [
        "https://github.com/owner/cool-repo",
        "https://pan.quark.cn/s/AbCd1234",
        "https://pan.baidu.com/s/1XyZ99",
        "https://drive.uc.cn/s/UcTest12",
        "https://x.com/jack/status/20",
        "https://t.me/open_tech_channel",
        "https://183123.mshare.123pan.cn/s/AbC12",
    ]

    # 绝不误伤版本号、配置文件名、JS/源码文件名、邮箱、普通中文时间
    noise = "升级 v1.0.22，修改 config.yaml、node.js、index.ts、README.md、bureau.db，联系 dev@github.com，下午3点开会"
    assert extract_urls(noise) == []

    # 谐音 / 空格 / 全角符号 / Base64 还原
    b64 = base64.b64encode(b"https://pan.quark.cn/s/B64Share99").decode("ascii")
    obf = (
        f"1) hxxps://pan.quark.cn/s/Hxxp01\n"
        f"2) https：//pan.baidu.com/s/1FullWidth\n"
        f"3) https://pan[.]quark[.]cn/s/Bracket02\n"
        f"4) github点com/foo/bar\n"
        f"5) pan点quark点cn/s/CnDot03\n"
        f"6) https://pan.quark.cn /s/Space04\n"
        f"7) 隐藏地址：{b64} 请解码"
    )
    recovered = extract_urls(obf)
    for expected in (
        "https://pan.quark.cn/s/Hxxp01",
        "https://pan.baidu.com/s/1FullWidth",
        "https://pan.quark.cn/s/Bracket02",
        "https://github.com/foo/bar",
        "https://pan.quark.cn/s/CnDot03",
        "https://pan.quark.cn/s/Space04",
        "https://pan.quark.cn/s/B64Share99",
    ):
        assert expected in recovered, recovered


def test_extract_share_tokens_quark_and_baidu():
    text = (
        "我用夸克网盘分享了「开源资料包」，复制整段内容打开夸克APP：/~AbCd1234Ef56~:/\n"
        "另附复制这段内容后打开百度网盘App 8:/XyZ9876543\n"
        "以及 百度网盘口令：1#MnOpQr7890"
    )
    tokens = extract_share_tokens(text)
    by_prov = [(t["provider"], t["token"]) for t in tokens]
    assert ("quark", "/~AbCd1234Ef56~:/") in by_prov
    assert ("baidu", "8:/XyZ9876543") in by_prov
    assert ("baidu", "1#MnOpQr7890") in by_prov
    assert all(set(t) == {"provider", "token", "raw"} and t["raw"] for t in tokens)


def test_extract_passcode_explicit_and_strict_bare_guards():
    # 明确引导词与 URL 参数
    assert extract_passcode("链接 https://pan.baidu.com/s/1Ab?pwd=x9k2") == ("x9k2", "explicit")
    assert extract_passcode("提取码：Ab12") == ("Ab12", "explicit")
    assert extract_passcode("访问码 ma7q") == ("ma7q", "explicit")
    assert extract_passcode("密码: 【9xYz】") == ("9xYz", "explicit")
    assert extract_passcode("口令：k8m3") == ("k8m3", "explicit")
    assert extract_passcode("pwd=zz99") == ("zz99", "explicit")
    assert extract_passcode("code: QwEr") == ("QwEr", "explicit")
    # 拒绝伪引导词
    assert extract_passcode("用 Claude Code 2024 写的") == (None, "none")
    assert extract_passcode("邀请码：ZZZZ 验证码：8392") == (None, "none")

    # strict_bare=False 不接受裸 4 位
    assert extract_passcode("a7k2", strict_bare=False) == (None, "none")

    # strict_bare=True 接受合法 4 位字母数字
    assert extract_passcode("a7k2", strict_bare=True) == ("a7k2", "inferred")
    assert extract_passcode("【9xYz】", strict_bare=True) == ("9xYz", "inferred")
    assert extract_passcode("xkqm", strict_bare=True) == ("xkqm", "inferred")
    assert extract_passcode("忘发了 a7k2", strict_bare=True) == ("a7k2", "inferred")

    # strict_bare=True 严格排除年份 2020-2035、顺口溜/连号、常见短词与带单位数字
    for rejected in (
        "2020", "2024", "2026", "2035",
        "6666", "8888", "1234", "0000", "4321", "9999", "aaaa",
        "test", "done", "http", "true", "null", "none", "demo", "free",
        "TEST", "HTTP", "abc123", "花了3500元", "This repo looks very nice",
    ):
        assert extract_passcode(rejected, strict_bare=True) == (None, "none"), f"不应误判为提取码：{rejected}"


def test_norm_for_dedupe_includes_case_sensitive_urls():
    k1 = norm_for_dedupe("免费资源合集分享给你", ["https://pan.baidu.com/s/1AbCd"])
    k2 = norm_for_dedupe("免费资源合集分享给你", ["https://pan.baidu.com/s/1abcd"])
    k3 = norm_for_dedupe("免费资源合集分享给你！", ["https://pan.baidu.com/s/1AbCd?utm_source=wx"])
    assert k1 != k2
    assert k1 == k3


# ---------------------------------------------------------------- 2. research/links.py: 14 网盘、分类 v2、退避与解耦


@pytest.mark.parametrize("url,expected", [
    ("https://pan.quark.cn/s/AbCd1234", "quark"),
    ("https://pan.baidu.com/s/1AbCd", "baidu"),
    ("https://yun.baidu.com/s/1AbCd", "baidu"),
    ("https://pan.baidu.com/share/link?shareid=123&uk=456", "baidu"),
    ("https://drive.uc.cn/s/abc123", "uc"),
    ("https://fast.uc.cn/s/abc123", "uc"),
    ("https://pan.xunlei.com/s/VN123", "xunlei"),
    ("https://www.alipan.com/s/xyz", "aliyun"),
    ("https://www.aliyundrive.com/s/xyz", "aliyun"),
    ("https://yun.139.com/shareweb/#/w/i/2q5CAbC", "caiyun"),
    ("https://caiyun.139.com/m/i?1A5C", "caiyun"),
    ("https://drive.google.com/file/d/abc/view", "google_drive"),
    ("https://www.123pan.com/s/abc", "123pan"),
    ("https://183123456.mshare.123pan.cn/s/abc", "123pan"),
    ("https://www.123684.com/s/abc", "123pan"),
    ("https://www.123865.com/s/abc", "123pan"),
    ("https://www.123912.com/s/abc", "123pan"),
    ("https://www.123592.com/s/abc", "123pan"),
    ("https://wwi.lanzoue.com/iAbc", "lanzou"),
    ("https://www.ilanzou.com/s/abc", "lanzou"),
    ("https://cloud.189.cn/t/abc", "tianyi"),
    ("https://h5.cloud.189.cn/t/abc", "tianyi"),
    ("https://115.com/s/sw1", "115"),
    ("https://115cdn.com/s/sw1", "115"),
    ("https://anxia.com/s/sw1", "115"),
    ("https://guangyapan.com/s/abc", "guangya"),
    ("https://wukongwp.com/s/abc", "wukong"),
    ("https://pan.wkbrowser.com/s/abc", "wukong"),
    ("https://mypikpak.com/s/VNabc", "pikpak"),
    ("https://www.feijipan.com/s/abc", "other_netdisk"),
    ("https://www.wenshushu.cn/f/abc", "other_netdisk"),
    ("https://share.weiyun.com/abc", "other_netdisk"),
    ("https://www.dropbox.com/s/abc/file.zip", "other_netdisk"),
    ("https://github.com/owner/repo", None),
])
def test_detect_netdisk_provider_all_14_plus_other(url, expected):
    assert detect_netdisk_provider(url) == expected
    if expected is not None:
        assert netdisk_provider(url) is not None
        assert classify_link(url) == "netdisk"
        assert classify_link_v2(url) == ("netdisk", expected)


@pytest.mark.parametrize("url,expected_kind,expected_sub", [
    ("https://pan.quark.cn/s/AbC", "netdisk", "quark"),
    ("https://github.com/owner/repo", "github", "repo"),
    ("https://x.com/jack/status/20", "x", "status"),
    ("https://mp.weixin.qq.com/s/AbCdEf", "wechat_article", "mp"),
    ("https://pansou.vip/s/keyword", "pan_search", "pansou.vip"),
    ("https://huggingface.co/owner/model", "tool_site", "huggingface.co"),
    ("https://arxiv.org/abs/2501.00001", "tech_site", "arxiv.org"),
    ("https://t.me/open_resources", "tg_channel", "telegram"),
    ("https://demo.feishu.cn/share/base/form/shrcn123", "doc", "feishu"),
    ("https://demo.feishu.cn/docx/Abc", "doc", "feishu"),
    ("https://www.bilibili.com/video/BV1xx", "video", "bilibili"),
    ("https://t.cn/A6AbCd", "short", "t.cn"),
    ("https://example.org/article/1", "web", None),
    # 噪音精准分流
    ("https://vc.feishu.cn/j/123456789", "noise", "meeting"),
    ("https://meeting.tencent.com/dm/abc", "noise", "meeting"),
    ("https://sos.todesk.com/abc", "noise", "remote_assist"),
    ("https://sunlogin.oray.com/share/abc", "noise", "remote_assist"),
    ("https://uuyc.163.com/invite/abc", "noise", "remote_assist"),
    ("https://mmbiz.qpic.cn/mmbiz_png/abc/640", "noise", "static_cdn"),
    ("https://avatars.githubusercontent.com/u/12345", "noise", "static_cdn"),
    ("https://support.weixin.qq.com/cgi-bin/mmsupport-bin/readtemplate?t=page/common_page__upgrade", "noise", "placeholder"),
])
def test_classify_link_v2_all_categories(url, expected_kind, expected_sub):
    assert classify_link_v2(url) == (expected_kind, expected_sub)


def test_extract_code_supports_hash_pseudo_anchor():
    assert extract_code("https://pan.quark.cn/s/AbC#提取码:9xYz") == "9xYz"


def test_down_hosts_requires_3_consecutive_failures_and_5min_backoff(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(research_links.time, "monotonic", lambda: clock[0])

    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        if req.url.host == "api.fxtwitter.com":
            if clock[0] < 1300.0:
                raise httpx.ConnectTimeout("timeout", request=req)
            return httpx.Response(200, json={
                "code": 200, "message": "OK",
                "status": {"id": "99", "text": "recovered", "author": {"name": "u", "screen_name": "u"}, "likes": 1},
            })
        return httpx.Response(200, html="<title>其它域正常</title>")

    ctx = ResearchContext(
        settings={"research": {"enabled": True}}, secrets={}, data_dir=tmp_path,
        max_searches=5, max_fetches=5, logger=logging.getLogger("test.m2.backoff"),
        transport=httpx.MockTransport(handler), resolver=_fake_resolver,
    )

    # 第 1、2 次失败不会封杀该域名，第 3 次连续失败后触发 5 分钟单域退避
    m1 = asyncio.run(enrich_link(ctx, "https://x.com/u/status/1"))
    m2 = asyncio.run(enrich_link(ctx, "https://x.com/u/status/2"))
    assert not m1.ok and not m2.ok
    assert "api.fxtwitter.com" not in ctx.down_hosts
    assert len(calls) == 2

    m3 = asyncio.run(enrich_link(ctx, "https://x.com/u/status/3"))
    assert not m3.ok and "api.fxtwitter.com" in ctx.down_hosts and len(calls) == 3

    # 第 4 次在 5 分钟退避期内直接跳过（不发请求）
    m4 = asyncio.run(enrich_link(ctx, "https://x.com/u/status/4"))
    assert not m4.ok and "退避" in (m4.error or "") and len(calls) == 3

    # 其它域名不受影响（单域隔离）
    other = asyncio.run(enrich_link(ctx, "https://example.org/ok"))
    assert other.ok and other.title == "其它域正常"

    # 5 分钟（300 秒）后退避自动过期，恢复探测并成功
    clock[0] += 301.0
    m5 = asyncio.run(enrich_link(ctx, "https://x.com/u/status/99"))
    assert m5.ok and "api.fxtwitter.com" not in ctx.down_hosts

    # 2 次失败后 1 次成功会清零连续失败计数，不会误触发退避
    fail_once = [0]

    def flaky_handler(req: httpx.Request) -> httpx.Response:
        fail_once[0] += 1
        if fail_once[0] in (1, 2, 4, 5):
            raise httpx.ConnectTimeout("blip", request=req)
        return httpx.Response(200, html="<title>恢复成功</title>")

    ctx2 = ResearchContext(
        settings={"research": {"enabled": True}}, secrets={}, data_dir=tmp_path / "flaky",
        max_searches=5, max_fetches=5, transport=httpx.MockTransport(flaky_handler), resolver=_fake_resolver,
    )
    assert not asyncio.run(enrich_link(ctx2, "https://flaky.example.org/1")).ok
    assert not asyncio.run(enrich_link(ctx2, "https://flaky.example.org/2")).ok
    assert asyncio.run(enrich_link(ctx2, "https://flaky.example.org/3")).ok      # 清零计数
    assert not asyncio.run(enrich_link(ctx2, "https://flaky.example.org/4")).ok
    assert not asyncio.run(enrich_link(ctx2, "https://flaky.example.org/5")).ok
    assert "flaky.example.org" not in ctx2.down_hosts
    assert asyncio.run(enrich_link(ctx2, "https://flaky.example.org/6")).ok


def test_github_enrich_decoupled_from_sync_llm_calls(tmp_path):
    class SpyLLM:
        name = "spy_llm"

        def __init__(self) -> None:
            self.calls = 0

        async def complete_json(self, *_a, **_kw):
            self.calls += 1
            return LLMResult(
                text='{"cn_summary": "中文摘要", "highlights": ["快"]}',
                parsed={"cn_summary": "中文摘要", "highlights": ["快"]},
                provider=self.name, model="mock",
            )

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/repos/demo/api-ok":
            return httpx.Response(200, json={
                "full_name": "demo/api-ok", "stargazers_count": 500, "language": "Python",
                "description": "Raw GitHub description",
            })
        if req.url.host == "api.github.com":
            return httpx.Response(403, json={"message": "rate limited"})
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=(
            '<html><head><meta property="og:title" content="demo/og-only">'
            '<meta property="og:description" content="OG fallback description"></head></html>'
        ))

    spy = SpyLLM()
    ctx = ResearchContext(
        settings={"research": {"github_enrich": True}}, secrets={}, data_dir=tmp_path,
        max_searches=5, max_fetches=5, transport=httpx.MockTransport(handler),
        resolver=_fake_resolver, llm_provider=spy,
    )
    m1 = asyncio.run(enrich_link(ctx, "https://github.com/demo/api-ok"))
    m2 = asyncio.run(enrich_link(ctx, "https://github.com/demo/og-only"))
    assert m1.ok and m1.description == "Raw GitHub description" and m1.meta["stars"] == 500
    assert m2.ok and m2.description == "OG fallback description" and m2.meta["source"] == "og_fallback"
    assert spy.calls == 0

    # 独立辅助函数仍可按需显式调用
    summarized = asyncio.run(_summarize_github_with_active_llm(ctx, m1))
    assert summarized.description == "中文摘要" and spy.calls == 1


# ---------------------------------------------------------------- 3. compose_research.py: 占位标题不再遮挡真标题


def test_compose_research_placeholder_title_overwritten_by_real_meta_title(tmp_path, monkeypatch):
    assert _is_placeholder_title("公众号文章", "https://mp.weixin.qq.com/s/AbC", "wechat_article")
    assert _is_placeholder_title("X · @jack", "https://x.com/jack/status/20", "x")
    assert _is_placeholder_title("bilibili.com/video", "https://www.bilibili.com/video/BV1", "video")
    assert _is_placeholder_title("example.com", "https://example.com/post", "web")
    assert _is_placeholder_title("百度网盘 分享", "https://pan.baidu.com/s/1AbC", "netdisk")
    assert not _is_placeholder_title("自定义高价值专题标题", "https://example.com/post", "web")

    fake_metas = {
        "https://mp.weixin.qq.com/s/AbC": LinkMeta(url="https://mp.weixin.qq.com/s/AbC", kind="wechat_article", title="真实公众号文章标题"),
        "https://x.com/jack/status/20": LinkMeta(url="https://x.com/jack/status/20", kind="x", title="@jack：真实推文标题"),
        "https://example.com/keep": LinkMeta(url="https://example.com/keep", kind="web", title="页面标题"),
        "https://abc.feishu.cn/docx/X": LinkMeta(url="https://abc.feishu.cn/docx/X", kind="doc", title=None),
    }

    async def fake_enrich(_ctx, url: str, *, context_text: str = "") -> LinkMeta:
        return fake_metas[url]

    fake_mod = SimpleNamespace(ResearchContext=ResearchContext, enrich_link=fake_enrich)
    monkeypatch.setattr("bureau.pipeline.compose_research.research_api", lambda: (fake_mod, ""))

    it = Item(
        id="i1", title="测试话题", hook="h", summary="s", category="01 工具与资源", kind="工具资源",
        steps=[], tools=[], evidence=[], participants=["甲"], llm_scores={}, risk_flags=[], tags=[],
        links=[
            {"url": "https://mp.weixin.qq.com/s/AbC", "kind": "wechat_article", "title": "公众号文章", "msg": "m1"},
            {"url": "https://x.com/jack/status/20", "kind": "x", "title": "X · @jack", "msg": "m1"},
            {"url": "https://example.com/keep", "kind": "web", "title": "群友总结的精准标题", "msg": "m1"},
            {"url": "https://abc.feishu.cn/docx/X", "kind": "doc", "title": "abc.feishu.cn/docx", "msg": "m1"},
        ],
    )
    fake_app = SimpleNamespace(
        config=SimpleNamespace(secrets_tree=lambda: {}),
        paths=SimpleNamespace(data=tmp_path),
    )
    fake_log = SimpleNamespace(info=lambda *a, **k: None, warn=lambda *a, **k: None)
    rc = RunContext(
        app=fake_app, run_id="r1", trigger="manual", schedule_id=None, dry_run=True, demo=False,
        start=T0, end=T0 + timedelta(hours=1), platforms=[], group_keys=[], channel_ids=None, top_n=5,
        settings={"privacy": {"cloud_llm_consent": True}, "research": {"enabled": True}},
        log=fake_log,
        clean=[CleanMsg(id=1, ref="m1", group_key="qq:g1", group_name="群1", platform="qq", native_id="n1",
                        sender="甲", sent_at=T0.isoformat(), ts=1, kind="text", text="测试", raw_text="测试")],
        items=[it],
    )

    stats = asyncio.run(run_enrich(rc, {}))
    assert stats["enriched"] == 4
    by_url = {x["url"]: x["title"] for x in it.links}
    assert by_url["https://mp.weixin.qq.com/s/AbC"] == "真实公众号文章标题"
    assert by_url["https://x.com/jack/status/20"] == "@jack：真实推文标题"
    assert by_url["https://example.com/keep"] == "群友总结的精准标题"
    assert by_url["https://abc.feishu.cn/docx/X"] == "abc.feishu.cn/docx"


# ---------------------------------------------------------------- 4. clean.py: quote_text / att_urls 先提防误杀 / URL 纳入去重


def test_clean_rows_quote_text_att_urls_and_url_aware_dedupe():
    r_parent = row(1, "开源新工具发布 https://pan.quark.cn/s/FullShareToken999 赶紧收藏")
    r_quote_emoji = {
        **row(2, "👍", kind="reply", reply_to="n1"),
        "quote_text": "用户1：开源新工具发布 https://pan.quark.cn/s/FullShare...",
    }
    r_att_low_info = row(
        3, "收到", kind="link",
        attachments=[{"kind": "link", "url": "https://github.com/owner/project-a"}],
    )
    r_same_caption_a = row(
        4, "免费 AI 效率工具大合集推荐给大家使用", kind="link",
        attachments=[{"kind": "link", "url": "https://pan.baidu.com/s/1AbCd"}],
    )
    r_same_caption_b = row(
        5, "免费 AI 效率工具大合集推荐给大家使用", kind="link",
        attachments=[{"kind": "link", "url": "https://pan.baidu.com/s/1abcd"}],
    )
    r_same_caption_dup = row(
        6, "免费 AI 效率工具大合集推荐给大家使用", kind="link", group="wechat:g2",
        attachments=[{"kind": "link", "url": "https://pan.baidu.com/s/1AbCd?utm_source=wx"}],
    )
    r_pure_emoji = row(7, "😂😂😂")

    out, info = clean_rows(
        [r_parent, r_quote_emoji, r_att_low_info, r_same_caption_a, r_same_caption_b, r_same_caption_dup, r_pure_emoji],
        CLEAN_CFG,
        CLEAN_PRIV,
    )
    by_nid = {m.native_id: m for m in out}
    # 带 quote_text 链接的纯表情回复不被误杀，且通过 reply_to 补全截断 URL
    assert "n2" in by_nid
    assert by_nid["n2"].urls == ["https://pan.quark.cn/s/FullShareToken999"]
    # 带 att_urls 的低信息量词“收到”不被误杀
    assert "n3" in by_nid
    assert by_nid["n3"].urls == ["https://github.com/owner/project-a"]
    # 同文案不同 Base62 大小写链接不被误合并，同链接（仅差 utm）正常跨群去重
    assert "n4" in by_nid and "n5" in by_nid and "n6" not in by_nid
    assert by_nid["n4"].spread_groups == ["wechat:g2"]
    assert "n7" not in by_nid and info["drops"].get("emoji") == 1


# ---------------------------------------------------------------- 5. chat_formats.py: WeFlow XML & 微信 finder 视频号


def test_weflow_xml_preserves_url_and_title():
    xml_payload = (
        "<msg><appmsg><title><![CDATA[ComfyUI 新节点合集]]></title>"
        "<des>整理了一批常用节点</des>"
        "<url><![CDATA[https://github.com/demo/comfy-nodes?tab=readme&amp;v=2]]></url>"
        "</appmsg></msg>"
    )
    raw = weflow_message_to_raw(
        {"serverId": "wf_1", "localType": (5 << 32) | 49, "createTime": 1761610000,
         "senderUsername": "wxid_a", "content": xml_payload},
        group_id="100001@chatroom", group_name="测试群", tz=TZ8,
    )
    assert raw is not None and raw.kind is MessageKind.LINK
    assert "ComfyUI 新节点合集" in raw.text
    assert "https://github.com/demo/comfy-nodes?tab=readme&v=2" in raw.text
    assert raw.attachments[0].url == "https://github.com/demo/comfy-nodes?tab=readme&v=2"
    assert raw.attachments[0].title == "ComfyUI 新节点合集"


def test_wechat_finder_strips_support_placeholder_url_keeps_title_and_source():
    placeholder = "https://support.weixin.qq.com/cgi-bin/mmsupport-bin/readtemplate?t=page/common_page__upgrade&text=text005"
    # WDA finder 卡片
    wda_raw = wda_message_to_raw(
        {"serverIdStr": "9001", "createTime": 1761610000, "renderType": "link", "linkType": "finder",
         "title": "开源大模型本地部署实测", "from": "技术观察频道", "url": placeholder, "content": ""},
        group_id="100001@chatroom", group_name="测试群", tz=TZ8,
    )
    assert wda_raw is not None and wda_raw.kind is MessageKind.CARD
    assert "[视频号]" in wda_raw.text and "开源大模型本地部署实测" in wda_raw.text and "技术观察频道" in wda_raw.text
    assert "support.weixin.qq.com" not in wda_raw.text
    assert wda_raw.attachments[0].url is None
    assert wda_raw.attachments[0].extra == {"linkType": "finder", "from": "技术观察频道"}

    # WeFlow finder XML 卡片同样剥离 support.weixin.qq.com
    finder_xml = (
        f"<msg><appmsg><type>51</type><title>视频号演示</title><url>{placeholder}</url>"
        "<finderFeed><nickname>演示作者</nickname></finderFeed></appmsg></msg>"
    )
    wf_raw = weflow_message_to_raw(
        {"serverId": "wf_finder_1", "localType": (51 << 32) | 49, "createTime": 1761610000,
         "senderUsername": "wxid_a", "content": finder_xml},
        group_id="100001@chatroom", group_name="测试群", tz=TZ8,
    )
    assert wf_raw is not None and wf_raw.kind is MessageKind.CARD
    assert "[视频号]" in wf_raw.text and "视频号演示" in wf_raw.text and "演示作者" in wf_raw.text
    assert "support.weixin.qq.com" not in wf_raw.text
    assert wf_raw.attachments[0].url is None


# ---------------------------------------------------------------- 6. onebot.py: JSON/XML 全量 URL & 合并转发放宽


def test_onebot_json_xml_multi_urls_and_forward_preserves_embedded_links():
    # JSON 多子对象 + 多 URL 字段（不因首条 break 截断，且跳过 preview 缩略图）
    multi_card = json.dumps({
        "app": "com.tencent.structmsg",
        "meta": {
            "news": {
                "title": "本周精选工具",
                "preview": "https://cdn.qpic.cn/thumb.jpg",
                "jumpUrl": "https://github.com/owner/repo-one",
                "qqdocurl": "https://pan.quark.cn/s/CardLinkOne",
            },
            "extra_card": {
                "title": "补充仓库",
                "url": "https://github.com/owner/repo-two",
            },
        },
    }, ensure_ascii=False)
    title, urls, kind = parse_json_card_urls(multi_card)
    assert title == "本周精选工具" and kind == "link"
    assert urls == [
        "https://github.com/owner/repo-one",
        "https://pan.quark.cn/s/CardLinkOne",
        "https://github.com/owner/repo-two",
    ]
    assert parse_json_card(multi_card) == ("本周精选工具", "https://github.com/owner/repo-one", "link")

    text, msg_kind, atts, _, _ = segments_to_text([{"type": "json", "data": {"data": multi_card}}])
    assert msg_kind is MessageKind.LINK
    for u in urls:
        assert u in text
    assert [a.url for a in atts] == urls

    # XML 多条 url / actionData
    xml_card = (
        '<msg><title>双链卡片</title>'
        '<item url="https://example.org/a?x=1&amp;y=2" actionData="https://pan.baidu.com/s/1XmlLinkA"/>'
        '<item url="https://github.com/owner/xml-repo"/></msg>'
    )
    x_text, x_kind, x_atts, _, _ = segments_to_text([{"type": "xml", "data": {"data": xml_card}}])
    assert x_kind is MessageKind.LINK and "双链卡片" in x_text
    assert [a.url for a in x_atts] == [
        "https://example.org/a?x=1&y=2",
        "https://pan.baidu.com/s/1XmlLinkA",
        "https://github.com/owner/xml-repo",
    ]

    # 合并转发超过 3 条且含超长 URL 时不截断链接
    long_url = "https://pan.quark.cn/s/VeryLongForwardShareTokenAbCdEfGh1234567890"
    fwd_nodes = [
        {"sender": {"nickname": f"成员{i}"}, "message": [{"type": "text", "data": {"text": f"铺垫消息第 {i} 条"}}]}
        for i in range(1, 5)
    ]
    fwd_nodes.append({
        "sender": {"nickname": "分享者"},
        "message": [{"type": "text", "data": {"text": f"这是一段比较长的说明文字，用来确认超过三十字后内嵌链接也绝不会被截断：{long_url} 提取码 Ab12"}}],
    })
    f_text, f_kind, f_atts, _, _ = segments_to_text([{"type": "forward", "data": {"id": "f9", "content": fwd_nodes}}])
    assert f_kind is MessageKind.FORWARD
    assert long_url in f_text
    assert any(a.url == long_url for a in f_atts)


# ---------------------------------------------------------------- 7. feishu_lark.py: _TAG 剥标签前提取属性内链接


def test_feishu_normalize_content_extracts_html_attr_links_before_stripping_tags():
    raw_card = (
        '<card><header>每日推荐</header>'
        '<p>开源项目：<a href="https://github.com/owner/demo?a=1&amp;b=2">点击查看</a></p>'
        '<button url="https://pan.quark.cn/s/FeishuCardAbC123">领取资料</button>'
        '</card>'
    )
    text, atts = normalize_content("interactive", raw_card)
    assert "https://github.com/owner/demo?a=1&b=2" in text
    assert "https://pan.quark.cn/s/FeishuCardAbC123" in text
    assert "<a " not in text and "<button" not in text
    assert [a.url for a in atts] == [
        "https://github.com/owner/demo?a=1&b=2",
        "https://pan.quark.cn/s/FeishuCardAbC123",
    ]
    assert atts[0].title == "点击查看"
