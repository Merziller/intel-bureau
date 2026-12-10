"""联网搜索与网页正文：DeepSeek Search / Fetch API，Fetch 不可用时直接 GET 网页（带 SSRF 防护）。

按 https://api-docs.deepseek.com/guides/search 、/api/search 、/api/fetch 核实（2026-10-30）：
- ``POST https://api.deepseek.com/v1/tools/search``，``Authorization: Bearer <key>``，body
  ``{query(1~128 字), count(1~50，默认 10), need_content(bool), ori_question?, localization?}`` →
  ``{results: [{rerank_score, title, url, snippet, summary, content, site_name, site_icon, date, authority}]}``。
- ``POST https://api.deepseek.com/v1/tools/fetch``，body ``{url}`` → ``{title, content(Markdown)}``。
- 错误为 OpenAI 格式 ``{error: {message, type, param, code}}``；400 参数错、401 key 无效、402 余额不足、
  403 被安全策略拒绝、404 抓不到可用内容、408/429/5xx 可等待后重试。
- 计费：两者都按"成功请求"计，每千次 0.75 美元；只有 HTTP 200 且有结果（Search 的 results 非空、
  Fetch 有正文）才计费。QPS：Search 100、Fetch 25（另有按域名的限制）。
"""

from __future__ import annotations

import asyncio
import base64
import re
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

import httpx

from bureau.integrations.htmltext import html_to_markdown
from bureau.integrations.netsafe import FetchError, HostResolveError, UnsafeURLError, check_url, safe_get
from bureau.research.cache import JsonCache
from bureau.research.models import PageContent, ResearchContext, SearchHit

SEARCH_URL = "https://api.deepseek.com/v1/tools/search"
FETCH_URL = "https://api.deepseek.com/v1/tools/fetch"
MAGPIE_BASE_URL = "http://127.0.0.1:3425/v1"
GENERIC_SEARCH_URL = "https://cn.bing.com/search?q={query}&setlang=zh-Hans"
GENERIC_SEARCH_ENDPOINTS: tuple[str, ...] = (
    "https://cn.bing.com/search?q={query}&setlang=zh-Hans",
    "https://www.baidu.com/s?wd={query}&rn=10",
    "https://html.duckduckgo.com/html/?q={query}",
)
RESEARCH_PROVIDERS = ("follow_llm", "magpie", "deepseek", "none")
PRICE_PER_CALL_USD = 0.75 / 1000          # Search 与 Fetch 同价：每千次成功请求 0.75 美元
RETRY_DELAY = 2.0                          # 429 / 5xx 之后等多久再试一次（测试里改成 0）
API_TIMEOUT = 30.0
PAGE_TIMEOUT = 15.0
PAGE_MAX_BYTES = 2 * 1024 * 1024
MAX_QUERY_CHARS = 128
SEARCH_TTL = 12 * 3600
FETCH_TTL = 24 * 3600
CACHE_CHARS = 60000                        # 缓存里最多保存的正文字数

_PHONE = re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d(?:[- ]?\d{4}){2}(?!\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_STATUS_CN = {
    400: "请求参数不正确", 401: "DeepSeek API Key 无效或缺失", 402: "DeepSeek 账户余额不足，请充值",
    403: "该网页被 DeepSeek 的安全策略拒绝抓取", 404: "DeepSeek 没能抓到这个网页的可用内容",
    408: "请求超时", 413: "请求体过大", 429: "请求过于频繁（QPS 超限）", 500: "DeepSeek 服务内部错误",
    504: "DeepSeek 下游请求超时",
}


# ---------------------------------------------------------------- 设置与密钥

def research_settings(ctx: ResearchContext) -> dict[str, Any]:
    s = ctx.settings or {}
    sec = s.get("research")
    return sec if isinstance(sec, dict) else s


def cloud_consent(ctx: ResearchContext) -> bool:
    s = ctx.settings or {}
    privacy = s.get("privacy") if isinstance(s.get("privacy"), dict) else {}
    return bool(privacy.get("cloud_llm_consent", s.get("cloud_llm_consent", False)))


def api_key(ctx: ResearchContext) -> str:
    """DeepSeek Search / Fetch 独立密钥：严格只读 secrets.research.deepseek_api_key，绝不偷借 llm.openai_compat.api_key。"""
    sec = ctx.secrets or {}
    return str(((sec.get("research") or {}).get("deepseek_api_key")) or "").strip()


def _magpie_api_key(ctx: ResearchContext) -> str:
    """仅读取明确属于本机 Magpie 网关的可选密钥，绝不误把 research.deepseek_api_key 或云端 Key 发往 Magpie。"""
    sec = ctx.secrets or {}
    explicit = str(((sec.get("research") or {}).get("magpie_api_key")) or "").strip()
    if explicit:
        return explicit
    s = ctx.settings or {}
    llm = s.get("llm") if isinstance(s.get("llm"), dict) else {}
    oc = llm.get("openai_compat") if isinstance(llm.get("openai_compat"), dict) else {}
    preset = str(oc.get("preset") or "").strip().lower()
    burl = str(oc.get("base_url") or "").strip().lower()
    is_magpie = preset == "magpie" and (not burl or "127.0.0.1" in burl or "localhost" in burl)
    if is_magpie:
        return str((((sec.get("llm") or {}).get("openai_compat") or {}).get("api_key")) or "").strip()
    return ""


def _magpie_base_url(ctx: ResearchContext) -> str:
    s = ctx.settings or {}
    rs = research_settings(ctx)
    raw = str(rs.get("magpie_base_url") or "").strip()
    if raw:
        return raw.rstrip("/")
    oc = ((s.get("llm") or {}).get("openai_compat") or {}) if isinstance(s.get("llm"), dict) else {}
    burl = str(oc.get("base_url") or "").strip()
    if burl and ("127.0.0.1:3425" in burl or "localhost:3425" in burl):
        return burl.rstrip("/")
    return MAGPIE_BASE_URL


def resolve_search_mode(ctx: ResearchContext) -> str:
    """解析联网搜索执行模式：follow_llm（默认免费内置通用抓取）/ magpie / deepseek / none。

    - follow_llm：统一走免费内置 netsafe 通用网页抓取 + 当前所选/覆盖模型提炼，绝不因主模型是 DeepSeek 而暗调付费 DeepSeek Search；
    - magpie：仅用户显式选 magpie 时优先尝试本机 Magpie 搜索端点，不可用降级通用抓取；
    - deepseek：仅用户显式选 deepseek 且配好独立 research.deepseek_api_key 时调用 DeepSeek Search/Fetch；
    - none：不联网搜索。
    """
    rs = research_settings(ctx)
    if rs.get("enabled") is False:
        return "none"
    raw = str(rs.get("provider") or "follow_llm").strip().lower()
    if raw == "none":
        return "none"
    if raw == "deepseek":
        return "deepseek"
    if raw == "magpie":
        return "magpie"
    return "generic_web"


def search_unavailable(ctx: ResearchContext) -> str | None:
    """返回当前模式下不能联网搜索的原因（中文）；可用时返回 None。"""
    rs = research_settings(ctx)
    if rs.get("enabled") is False:
        return "联网研究已关闭（research.enabled=false）"
    mode = resolve_search_mode(ctx)
    if mode == "none":
        return "联网研究提供方为 none"
    if not cloud_consent(ctx):
        return "未同意使用云端服务（privacy.cloud_llm_consent=false）"
    if mode == "deepseek" and not api_key(ctx):
        return "没有配置独立 DeepSeek Search API Key（research.deepseek_api_key）"
    return None


def deepseek_unavailable(ctx: ResearchContext) -> str | None:
    """返回不能调用 DeepSeek Search/Fetch 的原因（中文）；仅显式选 deepseek 且配好独立密钥时返回 None。"""
    rs = research_settings(ctx)
    if rs.get("enabled") is False:
        return "联网研究已关闭（research.enabled=false）"
    raw = str(rs.get("provider") or "follow_llm").strip().lower()
    if raw == "none":
        return "联网研究提供方为 none"
    if raw != "deepseek":
        return f"当前联网搜索模式为 {raw}，不调用按次计费的 DeepSeek Search/Fetch"
    if not cloud_consent(ctx):
        return "未同意使用云端服务（privacy.cloud_llm_consent=false）"
    if not api_key(ctx):
        return "没有配置独立 DeepSeek Search API Key（research.deepseek_api_key）"
    return None


def clean_query(query: str) -> tuple[str, bool]:
    """去掉手机号、邮箱，压缩空白，截到 128 字。返回 (检索词, 是否删除过隐私内容)。"""
    q = str(query or "")
    scrubbed = _PHONE.sub(" ", q)
    scrubbed = _EMAIL.sub(" ", scrubbed)
    q2 = re.sub(r"\s+", " ", scrubbed).strip()[:MAX_QUERY_CHARS].strip()
    return q2, scrubbed != q


# ---------------------------------------------------------------- HTTP

def _error_message(resp: httpx.Response) -> str:
    base = _STATUS_CN.get(resp.status_code, f"HTTP {resp.status_code}")
    try:
        msg = str(((resp.json() or {}).get("error") or {}).get("message") or "")
    except (ValueError, AttributeError):
        msg = ""
    key_like = re.compile(r"sk-[A-Za-z0-9]{6,}")
    msg = key_like.sub("***", msg)[:120]
    return f"{base}（{msg}）" if msg and resp.status_code not in (401,) else base


async def _post(ctx: ResearchContext, url: str, body: dict[str, Any]) -> tuple[int, Any, str]:
    """POST JSON，429 / 408 / 5xx 时退避后重试 1 次。返回 (状态码, JSON, 中文错误)；网络错误状态码为 0。"""
    headers = {"Authorization": f"Bearer {api_key(ctx)}", "Content-Type": "application/json"}
    for attempt in range(2):
        try:
            async with httpx.AsyncClient(transport=ctx.transport, timeout=httpx.Timeout(API_TIMEOUT, connect=10.0),
                                         follow_redirects=False) as client:
                resp = await client.post(url, json=body, headers=headers)
        except (httpx.TimeoutException, httpx.ConnectError) as exc:
            # 还没拿到响应（官方说明超时和失败请求不计费），可以重试
            status, data = 0, None
            err = "连接 DeepSeek 超时" if isinstance(exc, httpx.TimeoutException) else "连不上 DeepSeek"
        except httpx.HTTPError as exc:
            # 已经收到响应但读取 / 解码失败：服务端可能已计费，不重试
            return 0, None, f"读取 DeepSeek 响应失败（{type(exc).__name__}）"
        else:
            if resp.status_code == 200:
                try:
                    return 200, resp.json(), ""
                except ValueError:
                    return 200, None, "DeepSeek 返回的不是 JSON"
            status, data, err = resp.status_code, None, _error_message(resp)
            if status in (429, 408) or status >= 500:
                if attempt == 0:
                    delay = RETRY_DELAY
                    ra = resp.headers.get("retry-after", "").strip()
                    if RETRY_DELAY > 0 and ra.isdigit():
                        delay = min(max(float(ra), RETRY_DELAY), 10.0)
                    ctx.logger.info("DeepSeek 返回 %s，%.1f 秒后重试一次", status, delay)
                    if delay > 0:
                        await asyncio.sleep(delay)
                    continue
            return status, data, err
        if attempt == 0:
            if RETRY_DELAY > 0:
                await asyncio.sleep(RETRY_DELAY)
            continue
        return status, data, err
    return 0, None, "DeepSeek 请求失败"


def _cache(ctx: ResearchContext, name: str, ttl: float) -> JsonCache:
    return JsonCache(Path(ctx.data_dir) / "cache" / "research" / name, ttl)


# ---------------------------------------------------------------- web_search

def _hit(r: dict[str, Any]) -> SearchHit | None:
    url = str(r.get("url") or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return None
    content = str(r.get("content") or "").strip() or None
    return SearchHit(
        title=str(r.get("title") or "").strip() or url,
        url=url,
        summary=str(r.get("summary") or r.get("snippet") or "").strip(),
        content=content[:CACHE_CHARS] if content else None,
        site=(str(r.get("site_name") or "").strip() or None),
        published_at=(str(r.get("date") or "").strip() or None),
    )


_DDG_LINK = re.compile(
    r'<a[^>]+class="[^"]*result__a[^"]*"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.I | re.S
)
_DDG_SNIP = re.compile(
    r'class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</(?:a|div|span)>', re.I | re.S
)
_BING_ITEM = re.compile(r'<li[^>]+class="[^"]*\bb_algo\b[^"]*"[^>]*>(.*?)</li>', re.I | re.S)
_BING_H2_LINK = re.compile(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.I | re.S)
_BING_SNIP = re.compile(r'<p[^>]*>(.*?)</p>', re.I | re.S)
_BAIDU_H3_LINK = re.compile(r'<h3[^>]*>.*?<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>.*?</h3>', re.I | re.S)
_BAIDU_SNIP = re.compile(r'class="[^"]*(?:content-right|c-abstract|c-span)[^"]*"[^>]*>(.*?)</(?:div|span)>', re.I | re.S)
_HTML_TAG = re.compile(r"<[^>]+>")
_ANTI_BOT_RE = re.compile(
    r"(?:wappass\.baidu\.com|百度安全验证|网络不给力，请稍后重试|您的访问异常|"
    r"verify you are human|anomaly-modal|cf-challenge|enable javascript and cookies|"
    r"captcha(?:-container|-form|_img)?|access denied|too many requests)",
    re.I,
)


def _clean_html_text(raw: str) -> str:
    return re.sub(r"\s+", " ", _HTML_TAG.sub("", unescape(raw or ""))).strip()


def _is_anti_bot_html(html: str) -> bool:
    """检测搜索引擎是否返回了反爬/安全验证拦截页（严格遵守不绕过验证码原则，立即熔断该源）。"""
    sample = (html or "")[:12000]
    if not sample.strip():
        return False
    return bool(_ANTI_BOT_RE.search(sample))


def _unwrap_search_url(href: str) -> str:
    raw = unescape(href or "").strip()
    if raw.startswith("//"):
        raw = "https:" + raw
    parsed = urlparse(raw)
    if parsed.path.startswith("/l/") or "uddg=" in parsed.query:
        uddg = parse_qs(parsed.query).get("uddg")
        if uddg:
            return unquote(uddg[0]).strip()
    # Bing 重定向链接 /ck/a?...&u=a1<urlsafe_base64> 标准参数还原真实目标地址
    if parsed.path.startswith("/ck/a") and "u=" in parsed.query:
        u_vals = parse_qs(parsed.query).get("u")
        if u_vals:
            token = u_vals[0].strip()
            if token.startswith("a1") and len(token) > 6:
                b64 = token[2:]
                b64 += "=" * (-len(b64) % 4)
                try:
                    decoded = base64.urlsafe_b64decode(b64.encode("ascii")).decode("utf-8", errors="ignore").strip()
                    if decoded.lower().startswith(("http://", "https://")):
                        return decoded
                except Exception:  # noqa: BLE001
                    pass
    return raw


def _parse_generic_search_html(html: str, limit: int) -> list[SearchHit]:
    hits: list[SearchHit] = []
    seen: set[str] = set()
    body = html or ""

    def _add(raw_url: str, raw_title: str, raw_snip: str) -> bool:
        url = _unwrap_search_url(raw_url)
        if not url.lower().startswith(("http://", "https://")) or url in seen:
            return False
        seen.add(url)
        title = _clean_html_text(raw_title) or url
        summary = _clean_html_text(raw_snip)
        site = urlparse(url).hostname
        hits.append(SearchHit(title=title, url=url, summary=summary, site=site))
        return len(hits) >= limit

    # 1. DuckDuckGo HTML
    snips = [_clean_html_text(m.group(1)) for m in _DDG_SNIP.finditer(body)]
    for idx, m in enumerate(_DDG_LINK.finditer(body)):
        if _add(m.group(1), m.group(2), snips[idx] if idx < len(snips) else ""):
            return hits
    if hits:
        return hits

    # 2. Bing 中国 (cn.bing.com) HTML
    for blk in _BING_ITEM.finditer(body):
        chunk = blk.group(1)
        lm = _BING_H2_LINK.search(chunk)
        if not lm:
            continue
        sm = _BING_SNIP.search(chunk)
        if _add(lm.group(1), lm.group(2), sm.group(1) if sm else ""):
            return hits
    if hits:
        return hits

    # 3. 百度网页搜索 (www.baidu.com) HTML
    b_snips = [_clean_html_text(m.group(1)) for m in _BAIDU_SNIP.finditer(body)]
    for idx, m in enumerate(_BAIDU_H3_LINK.finditer(body)):
        if _add(m.group(1), m.group(2), b_snips[idx] if idx < len(b_snips) else ""):
            return hits
    return hits


def _search_endpoints(ctx: ResearchContext) -> list[str]:
    """返回通用搜索源降级链：用户自定义搜索网关优先，其次国内可达检索源（Bing 中国 → 百度 → DuckDuckGo 兜底）。"""
    rs = research_settings(ctx)
    custom = str(rs.get("search_url") or "").strip()
    out: list[str] = []
    if custom and "{query}" in custom:
        out.append(custom)
    for ep in GENERIC_SEARCH_ENDPOINTS:
        if ep not in out:
            out.append(ep)
    return out


def _resolve_ctx_llm_provider(ctx: ResearchContext) -> Any:
    """获取当前研究上下文的大模型：优先显式注入的 ctx.llm_provider，其次按统一严格锁模工厂解析（支持 research.llm_override）。"""
    provider = getattr(ctx, "llm_provider", None)
    if provider is not None:
        return provider
    try:
        from pathlib import Path
        from bureau.llm.factory import resolve_research_provider

        tmp_dir = (Path(ctx.data_dir) / "tmp") if getattr(ctx, "data_dir", None) else None
        res = resolve_research_provider(
            ctx.settings or {},
            secrets=ctx.secrets or {},
            transport=ctx.transport,
            tmp_dir=tmp_dir,
        )
        if res.ready and res.provider.name != "offline":
            return res.provider
    except Exception:  # noqa: BLE001
        return None
    return None


async def _refine_hits_with_active_llm(ctx: ResearchContext, query: str, hits: list[SearchHit]) -> list[SearchHit]:
    """真正调用当前激活模型（或研究覆盖模型）提炼检索要点，并将 token/费用计入预算与 rc.add_usage。"""
    provider = _resolve_ctx_llm_provider(ctx)
    if not hits or provider is None or getattr(provider, "name", "offline") == "offline":
        return hits
    if ctx.is_budget_exhausted():
        ctx.logger.info("触发预算护栏，跳过搜索要点模型提炼")
        return hits
    sample = [
        {"index": i, "title": h.title[:100], "url": h.url, "snippet": (h.summary or "")[:240]}
        for i, h in enumerate(hits[:5])
    ]
    try:
        import json as _json
        from bureau.llm.base import parse_json_text

        prompt = (
            f"检索主题：{query}\n"
            f"候选搜索结果：{_json.dumps(sample, ensure_ascii=False)}\n"
            '请为每条结果提炼一句简体中文要点（<=60字，忠于标题与摘要，不编造），严格输出 JSON：'
            '{"items": [{"index": 0, "summary": "要点"}]}'
        )
        schema = {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "index": {"type": "integer"},
                            "summary": {"type": "string"},
                        },
                        "required": ["index", "summary"],
                    },
                }
            },
            "required": ["items"],
        }
        res = await provider.complete_json(
            "你是联网检索要点提炼助手，只输出合法 JSON。",
            prompt,
            schema,
            max_tokens=400,
            temperature=0.2,
            task="research_search_refine",
        )
        usage = getattr(res, "usage", None) or {}
        ctx.record_llm_usage(
            int(usage.get("input_tokens") or 0),
            int(usage.get("output_tokens") or 0),
            float(getattr(res, "cost", 0.0) or 0.0),
        )
        parsed = res.parsed if isinstance(res.parsed, dict) else parse_json_text(res.text)
        if isinstance(parsed, dict) and isinstance(parsed.get("items"), list):
            for entry in parsed["items"]:
                if not isinstance(entry, dict):
                    continue
                idx = entry.get("index")
                summ = str(entry.get("summary") or "").strip()
                if isinstance(idx, int) and 0 <= idx < len(hits) and summ:
                    hits[idx].summary = summ[:180]
    except Exception as exc:  # noqa: BLE001 — 模型提炼失败时保留原始摘要/标题
        ctx.logger.info("联网搜索要点模型提炼跳过：%s", type(exc).__name__)
    for h in hits:
        if not h.summary:
            h.summary = h.title
    return hits


async def _magpie_search(ctx: ResearchContext, query: str, count: int) -> list[SearchHit] | None:
    """仅当显式选择 magpie 时调用本机 Magpie (:3425) 搜索；绝不把 research.deepseek_api_key 发给 Magpie。"""
    base = _magpie_base_url(ctx)
    headers = {"Content-Type": "application/json"}
    key = _magpie_api_key(ctx)
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        async with httpx.AsyncClient(
            transport=ctx.transport,
            timeout=httpx.Timeout(12.0, connect=3.0),
            follow_redirects=False,
            trust_env=False,
        ) as client:
            resp = await client.post(
                f"{base}/tools/search",
                json={"query": query, "count": count, "need_content": True},
                headers=headers,
            )
            if resp.status_code == 200:
                data = resp.json()
                results = data.get("results") if isinstance(data, dict) else None
                if isinstance(results, list):
                    return [h for h in (_hit(r) for r in results if isinstance(r, dict)) if h][:count]
    except (httpx.HTTPError, ValueError):
        return None
    return None


async def _generic_web_search(ctx: ResearchContext, query: str, count: int) -> list[SearchHit]:
    """通用模式：按国内可达检索源降级链走 netsafe.py 安全抓取；单源命中反爬立即在本轮熔断跳过。"""
    hits: list[SearchHit] = []
    blocked_hosts: set[str] = getattr(ctx, "_blocked_search_hosts", None) or set()
    try:
        setattr(ctx, "_blocked_search_hosts", blocked_hosts)
    except Exception:  # noqa: BLE001
        pass
    for template in _search_endpoints(ctx):
        url = template.format(query=quote_plus(query))
        host = (urlparse(url).hostname or "").lower()
        if host and host in blocked_hosts:
            continue
        try:
            resp = await safe_get(url, transport=ctx.transport, resolver=ctx.resolver, timeout=PAGE_TIMEOUT,
                                  max_bytes=PAGE_MAX_BYTES)
        except (UnsafeURLError, FetchError) as exc:
            ctx.logger.info("通用联网搜索源抓取失败（%s）：%s", host, exc)
            continue
        if resp.status in (403, 429):
            if host:
                blocked_hosts.add(host)
            ctx.logger.warning("通用联网搜索源（%s）返回 HTTP %s，疑似触发反爬，本轮跳过该源", host, resp.status)
            continue
        if resp.status >= 400:
            ctx.logger.info("通用联网搜索源（%s）返回 HTTP %s，尝试下一降级源", host, resp.status)
            continue
        ctype = resp.content_type
        if ctype == "application/json" or ctype.endswith("+json"):
            try:
                data = resp.json()
            except ValueError:
                data = None
            raw_list = (data.get("results") or data.get("items")) if isinstance(data, dict) else None
            if isinstance(raw_list, list):
                hits = [h for h in (_hit(r) for r in raw_list if isinstance(r, dict)) if h][:count]
                if hits:
                    break
        body_text = resp.text()
        if _is_anti_bot_html(body_text):
            if host:
                blocked_hosts.add(host)
            ctx.logger.warning("通用联网搜索源（%s）返回安全验证/反爬页面，本轮已熔断跳过", host)
            continue
        hits = _parse_generic_search_html(body_text, count)
        if hits:
            break
    if not hits:
        return []
    return await _refine_hits_with_active_llm(ctx, query, hits)


async def web_search(ctx: ResearchContext, query: str, *, count: int = 5) -> list[SearchHit]:
    """联网搜索（默认 follow_llm：Magpie 号池优先，通用走 netsafe.py 安全网页抓取，向下兼容 DeepSeek）。"""
    q, scrubbed = clean_query(query)
    if scrubbed:
        ctx.logger.warning("检索词里有手机号或邮箱，已删除后再搜索")
    if not q:
        return []
    reason = search_unavailable(ctx)
    if reason:
        ctx.logger.info("跳过联网搜索：%s", reason)
        return []
    mode = resolve_search_mode(ctx)
    n = max(1, min(int(count or 5), 50))
    cache = _cache(ctx, "search", SEARCH_TTL)
    ckey = f"search|{mode}|{n}|{q}"
    cached = cache.get(ckey)
    if isinstance(cached, list):
        return [SearchHit(**h) for h in cached if isinstance(h, dict)]
    if ctx.used_searches >= ctx.max_searches:
        ctx.logger.info("联网搜索已达本次上限（%d 次），跳过", ctx.max_searches)
        return []
    ctx.used_searches += 1
    hits: list[SearchHit] = []
    if mode == "deepseek":
        status, data, err = await _post(ctx, SEARCH_URL, {"query": q, "count": n, "need_content": True})
        if status != 200 or not isinstance(data, dict):
            ctx.logger.warning("联网搜索失败：%s", err or "返回格式不正确")
            return []
        results = data.get("results")
        if not isinstance(results, list):
            ctx.logger.warning("联网搜索返回格式不正确（缺少 results）")
            return []
        hits = [h for h in (_hit(r) for r in results if isinstance(r, dict)) if h]
        if results:
            ctx.cost_usd += PRICE_PER_CALL_USD
    elif mode == "magpie":
        magpie_hits = await _magpie_search(ctx, q, n)
        if magpie_hits is not None:
            hits = magpie_hits
        else:
            ctx.logger.info("本机 Magpie 搜索端点不可用，降级为内置 netsafe 通用网页抓取")
            hits = await _generic_web_search(ctx, q, n)
    else:
        hits = await _generic_web_search(ctx, q, n)
    cache.set(ckey, [h.model_dump() for h in hits])
    ctx.logger.info("联网搜索完成（%s）：%d 条结果", mode, len(hits))
    return hits[:n]


# ---------------------------------------------------------------- fetch_page

def _clip(md: str, max_chars: int) -> str:
    md = (md or "").strip()
    if len(md) <= max_chars:
        return md
    return md[:max_chars].rstrip() + f"\n\n（正文过长，已截断，原文约 {len(md)} 字）"


async def _direct_fetch(ctx: ResearchContext, url: str) -> PageContent:
    try:
        resp = await safe_get(url, transport=ctx.transport, resolver=ctx.resolver, timeout=PAGE_TIMEOUT,
                              max_bytes=PAGE_MAX_BYTES)
    except UnsafeURLError as exc:
        return PageContent(url=url, title=None, markdown="", ok=False, error=str(exc))
    except FetchError as exc:
        return PageContent(url=url, title=None, markdown="", ok=False, error=exc.message)
    if resp.status >= 400:
        return PageContent(url=url, title=None, markdown="", ok=False, error=f"网页返回 HTTP {resp.status}")
    ctype = resp.content_type
    if ctype in ("text/plain", "text/markdown", "application/json") or ctype.endswith("+json"):
        text = resp.text()
        return PageContent(url=resp.url, title=None, markdown=text[:CACHE_CHARS], ok=bool(text.strip()),
                           error=None if text.strip() else "网页没有正文")
    if ctype and "html" not in ctype and "xml" not in ctype:
        return PageContent(url=url, title=None, markdown="", ok=False, error=f"不支持的内容类型：{ctype}")
    root = "js_content" if "mp.weixin.qq.com" in resp.url else None
    doc = html_to_markdown(resp.text(), root_id=root)
    title = doc.meta.get("og:title") or doc.meta.get("wx:msg_title") or doc.title
    md = doc.markdown
    if resp.truncated:
        md += "\n\n（网页超过 2 MB，只读取了前面部分）"
    if not md.strip():
        return PageContent(url=resp.url, title=title, markdown="", ok=False, error="网页没有可提取的正文")
    return PageContent(url=resp.url, title=title, markdown=md[:CACHE_CHARS], ok=True)


async def fetch_page(ctx: ResearchContext, url: str, *, max_chars: int = 12000) -> PageContent:
    """读取网页正文（Markdown）。优先 DeepSeek Fetch；不可用或失败时直接 GET。不抛异常。"""
    url = str(url or "").strip()
    max_chars = max(200, int(max_chars or 12000))
    try:
        await check_url(url, resolver=ctx.resolver)
        resolvable = True
    except HostResolveError:
        resolvable = False
    except UnsafeURLError as exc:
        ctx.logger.warning("拒绝抓取网页：%s", exc)
        return PageContent(url=url, title=None, markdown="", ok=False, error=str(exc))
    rs = research_settings(ctx)
    if rs.get("enabled") is False:
        return PageContent(url=url, title=None, markdown="", ok=False, error="联网研究已关闭")
    if not cloud_consent(ctx):
        return PageContent(url=url, title=None, markdown="", ok=False, error="未同意使用云端服务（privacy.cloud_llm_consent=false）")
    cache = _cache(ctx, "fetch", FETCH_TTL)
    cached = cache.get(f"fetch|{url}")
    if isinstance(cached, dict) and cached.get("ok"):
        page = PageContent(**cached)
        return page.model_copy(update={"markdown": _clip(page.markdown, max_chars)})
    if ctx.used_fetches >= ctx.max_fetches:
        ctx.logger.info("网页抓取已达本次上限（%d 次），跳过", ctx.max_fetches)
        return PageContent(url=url, title=None, markdown="", ok=False, error=f"已达本次抓取上限（{ctx.max_fetches} 次）")
    ctx.used_fetches += 1
    page: PageContent | None = None
    reason = deepseek_unavailable(ctx)
    if reason is None:
        status, data, err = await _post(ctx, FETCH_URL, {"url": url})
        content = str((data or {}).get("content") or "").strip() if isinstance(data, dict) else ""
        if status == 200 and content:
            ctx.cost_usd += PRICE_PER_CALL_USD
            page = PageContent(url=url, title=str(data.get("title") or "").strip() or None,
                               markdown=content[:CACHE_CHARS], ok=True)
        else:
            ctx.logger.info("DeepSeek Fetch 未取到内容（%s），改为直接读取网页", err or "正文为空")
    else:
        ctx.logger.info("不使用 DeepSeek Fetch：%s；改为直接读取网页", reason)
    if page is None:
        if not resolvable:
            return PageContent(url=url, title=None, markdown="", ok=False, error="域名解析失败")
        page = await _direct_fetch(ctx, url)
    if page.ok:
        cache.set(f"fetch|{url}", page.model_dump())
        return page.model_copy(update={"markdown": _clip(page.markdown, max_chars)})
    ctx.logger.info("网页抓取失败：%s", page.error)
    return page
