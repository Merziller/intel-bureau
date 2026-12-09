"""对外 HTTP 请求的 SSRF 防护：仅允许 http/https 的 80/443 端口，DoH 绕 TUN 劫持验真，6 域白名单代理，重定向逐跳复查。

research（网页抓取、链接增强）和 media（按 URL 下载图片 / 文件）共用。

规则：
- 只允许 http / https，URL 里不得带用户名密码，端口硬锁仅允许 80 / 443。
- 主机名：拒绝 localhost、*.local / *.internal / *.nip.io / *.sslip.io / *.localtest.me 等内网或回环重绑定后缀、
  单段主机名、非标准写法的数字 IP（如 0x7f.1）。
- IP（字面量或 DNS 解析结果）：只要有一个不是全局单播地址（回环、私网、链路本地、CGNAT、保留、组播、
  未指定等）就拒绝；IPv4 映射 / 6to4 / NAT64 形式的 IPv6 先还原成 IPv4 再判断。
- TUN Fake-IP 兼容：当系统 DNS 解析落入 198.18.0.0/15 且 allow_tun_fake_ip=True 时，通过 IP 字面量直连公共 DoH
  （默认 https://223.5.5.5/resolve?name={host}&type=A|AAAA，不触发本机 TUN DNS 劫持）查询真实 A/AAAA 记录并逐一过
  ip_blocked()，存在任何内网/回环/保留 IP 立刻拦截；验真全部为公网 IP 后放行。
- 代理隔离：所有无代理 httpx.AsyncClient 强制 trust_env=False；仅对 6 域白名单启用显式配置的本地代理。
- 重定向不交给 httpx 自动跟随（follow_redirects=False）：每一跳都重新完整校验，跨主机时去掉 Authorization。
- 整条请求链共用一个总超时；正文边读边计数，超过上限截断或报错（解压后的大小）。
"""

from __future__ import annotations

import asyncio
import contextvars
import ipaddress
import logging
import re
import socket
from dataclasses import dataclass
from typing import Awaitable, Callable, Literal, Sequence
from urllib.parse import urljoin, urlsplit

import httpx

log = logging.getLogger("bureau.netsafe")

Resolver = Callable[[str, int], Awaitable[list[str]]]
DohResolver = Callable[[str], Awaitable[list[str]]]
BlockListener = Callable[[str, str], None]

DEFAULT_TIMEOUT = 15.0
DEFAULT_MAX_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 5
ALLOWED_PORTS = frozenset({80, 443})
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/130.0 Safari/537.36")

_BLOCKED_HOSTS = frozenset({"localhost", "nip.io", "sslip.io", "localtest.me"})
_BLOCKED_SUFFIXES = (
    ".localhost", ".local", ".localdomain", ".internal", ".intranet", ".lan", ".home",
    ".corp", ".home.arpa", ".in-addr.arpa", ".ip6.arpa",
    ".nip.io", ".sslip.io", ".localtest.me",
)
_NUMERIC_LABEL = re.compile(r"0x[0-9a-f]*|\d+")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_TUN_FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")
_REDIRECT_CODES = {301, 302, 303, 307, 308}

DEFAULT_DOH_ENDPOINTS: tuple[str, ...] = (
    "https://223.5.5.5/resolve",
    "https://223.6.6.6/resolve",
)

PROXY_WHITELIST_DOMAINS = frozenset({
    "api.github.com",
    "github.com",
    "raw.githubusercontent.com",
    "api.fxtwitter.com",
    "api.vxtwitter.com",
    "cdn.syndication.twimg.com",
})
_VALID_PROXY_SCHEMES = frozenset({"http", "https", "socks5", "socks5h"})

_RUNTIME_CONFIG: dict[str, object] = {
    "allow_tun_fake_ip": False,
    "proxy_url": "",
    "doh_endpoints": DEFAULT_DOH_ENDPOINTS,
}
_BLOCK_LISTENER: contextvars.ContextVar[BlockListener | None] = contextvars.ContextVar(
    "netsafe_block_listener", default=None
)


def configure_netsafe(
    *,
    allow_tun_fake_ip: bool | None = None,
    proxy_url: str | None = None,
    doh_endpoints: Sequence[str] | None = None,
) -> None:
    """更新运行期默认网络防护参数（由 AppContext 启动及设置保存时同步）。"""
    if allow_tun_fake_ip is not None:
        _RUNTIME_CONFIG["allow_tun_fake_ip"] = bool(allow_tun_fake_ip)
    if proxy_url is not None:
        _RUNTIME_CONFIG["proxy_url"] = str(proxy_url).strip()
    if doh_endpoints is not None:
        cleaned = tuple(str(ep).strip() for ep in doh_endpoints if str(ep or "").strip())
        _RUNTIME_CONFIG["doh_endpoints"] = cleaned or DEFAULT_DOH_ENDPOINTS


def reset_netsafe_config() -> None:
    """重置运行期默认配置（测试隔离用）。"""
    _RUNTIME_CONFIG["allow_tun_fake_ip"] = False
    _RUNTIME_CONFIG["proxy_url"] = ""
    _RUNTIME_CONFIG["doh_endpoints"] = DEFAULT_DOH_ENDPOINTS


def set_block_listener(listener: BlockListener | None) -> contextvars.Token[BlockListener | None]:
    """在当前异步上下文注册 SSRF 拦截回调（如写入 RunLogger / run_logs）。"""
    return _BLOCK_LISTENER.set(listener)


def reset_block_listener(token: contextvars.Token[BlockListener | None]) -> None:
    """恢复当前异步上下文的 SSRF 拦截回调。"""
    _BLOCK_LISTENER.reset(token)


class UnsafeURLError(ValueError):
    """URL 不允许访问（非 http/https、非 80/443 端口、指向本机或内网等）。str(exc) 是中文说明。"""


class HostResolveError(UnsafeURLError):
    """域名解析失败（不一定是不安全，只是无法确认）。"""


class FetchError(Exception):
    """请求失败（网络、超时、超过大小上限、重定向过多）。message 是中文。"""

    def __init__(self, message: str, *, status: int | None = None, retryable: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.retryable = retryable


def _safe_url_label(url: str) -> str:
    """脱敏摘要（仅保留 scheme://host[:port]/path_prefix，不落 query 参数和凭据）。"""
    raw = str(url or "").strip()
    try:
        parts = urlsplit(raw)
        host = parts.hostname or "?"
        port = f":{parts.port}" if parts.port is not None else ""
        path = (parts.path or "/")[:60]
        scheme = parts.scheme or "?"
        return f"{scheme}://{host}{port}{path}"
    except ValueError:
        return raw[:80]


def _emit_blocked(url: str, reason: str, on_blocked: BlockListener | None = None) -> None:
    label = _safe_url_label(url)
    log.warning("SSRF/安全拦截 [%s]: %s", label, reason)
    cb = on_blocked or _BLOCK_LISTENER.get()
    if cb is not None:
        try:
            cb(label, reason)
        except Exception:  # noqa: BLE001 — 回调异常不得掩盖 UnsafeURLError
            pass


async def system_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(i[4][0]) for i in infos))


def _normalize_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        ip = ipaddress.ip_address(str(value).split("%", 1)[0].strip("[]"))
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return ip.ipv4_mapped
        if ip.sixtofour is not None:
            return ip.sixtofour
        if ip in _NAT64:
            return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip


def is_tun_fake_ip(value: str) -> bool:
    """判断是否为 TUN Fake-IP 段（198.18.0.0/15，RFC 2544）。"""
    ip = _normalize_ip(value)
    return isinstance(ip, ipaddress.IPv4Address) and ip in _TUN_FAKE_IP_NET


def ip_blocked(value: str) -> bool:
    """True 表示该 IP 不是可以访问的公网地址。无法解析的字符串也视为不允许。"""
    ip = _normalize_ip(value)
    if ip is None:
        return True
    return (not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
            or ip.is_reserved or ip.is_unspecified)


def _literal_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host.strip("[]").split("%", 1)[0])
    except ValueError:
        return None


def is_proxy_whitelisted(host: str) -> bool:
    """严格 6 域精确匹配（禁止子域通配），判定该主机是否允许走显式本地代理。"""
    return (host or "").strip().rstrip(".").lower() in PROXY_WHITELIST_DOMAINS


def _clean_proxy_url(proxy_url: str | None) -> str | None:
    raw = str(proxy_url or "").strip()
    if not raw:
        return None
    try:
        parts = urlsplit(raw)
    except ValueError:
        return None
    if (parts.scheme or "").lower() not in _VALID_PROXY_SCHEMES or not parts.hostname:
        return None
    return raw


def select_proxy_for_url(url: str, proxy_url: str | None = None) -> str | None:
    """若目标主机严格命中 6 域白名单且配置了合法 proxy_url，返回代理地址，否则返回 None（强制直连）。"""
    eff_proxy = _clean_proxy_url(
        _RUNTIME_CONFIG["proxy_url"] if proxy_url is None else proxy_url  # type: ignore[arg-type]
    )
    if not eff_proxy:
        return None
    try:
        host = (urlsplit(url.strip()).hostname or "").rstrip(".").lower()
    except ValueError:
        return None
    return eff_proxy if is_proxy_whitelisted(host) else None


def check_url_static(url: str) -> tuple[str, str, int]:
    """不做 DNS 的静态检查，返回 (url, host, port)；不允许时抛 UnsafeURLError。"""
    if not isinstance(url, str) or not url.strip():
        raise UnsafeURLError("链接为空")
    url = url.strip()
    if len(url) > 8192:
        raise UnsafeURLError("链接过长")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise UnsafeURLError("链接格式不正确") from None
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise UnsafeURLError("只允许访问 http / https 链接")
    if parts.username or parts.password or "@" in (parts.netloc or ""):
        raise UnsafeURLError("链接里不允许带用户名或密码")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise UnsafeURLError("链接缺少主机名")
    lit = _literal_ip(host)
    if lit is None:
        if host in _BLOCKED_HOSTS or host.endswith(_BLOCKED_SUFFIXES) or "." not in host:
            raise UnsafeURLError("不允许访问本机或内网主机名")
        if all(_NUMERIC_LABEL.fullmatch(lbl) for lbl in host.split(".") if lbl):
            raise UnsafeURLError("不允许非标准写法的 IP 地址")
    elif ip_blocked(str(lit)):
        raise UnsafeURLError("不允许访问本机、内网或保留地址")
    effective_port = port if port is not None else (443 if scheme == "https" else 80)
    if effective_port not in ALLOWED_PORTS:
        raise UnsafeURLError(f"只允许访问 80 / 443 端口，已拒绝非标端口 :{effective_port}")
    return url, host, effective_port


def _valid_doh_endpoint(ep: str) -> bool:
    """DoH 端点必须为 https:// 公网 IP 字面量（绕过本机 TUN DNS 劫持且防 SSRF）。"""
    try:
        parts = urlsplit(ep.strip())
    except ValueError:
        return False
    if (parts.scheme or "").lower() != "https":
        return False
    host = (parts.hostname or "").strip()
    lit = _literal_ip(host)
    if lit is None or ip_blocked(str(lit)):
        return False
    port = parts.port
    return port is None or port == 443


async def doh_resolve(
    host: str,
    *,
    endpoints: Sequence[str] | None = None,
    timeout: float = 5.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[str]:
    """通过 IP 字面量直连公共 DoH（JSON DNS API）查询真实 A / AAAA 记录，绕过 TUN DNS 劫持。"""
    eps = [str(e).strip() for e in (endpoints or DEFAULT_DOH_ENDPOINTS) if str(e or "").strip()]
    eps = [e for e in eps if _valid_doh_endpoint(e)]
    if not eps:
        return []
    req_timeout = httpx.Timeout(timeout, connect=min(timeout, 3.0))
    headers = {"Accept": "application/dns-json", "User-Agent": USER_AGENT}
    for ep in eps:
        found: list[str] = []
        any_ok = False
        try:
            async with httpx.AsyncClient(
                transport=transport,
                timeout=req_timeout,
                trust_env=False,
                follow_redirects=False,
            ) as client:
                for rtype in ("A", "AAAA"):
                    try:
                        resp = await client.get(ep, params={"name": host, "type": rtype}, headers=headers)
                    except httpx.HTTPError:
                        continue
                    if resp.status_code != 200:
                        continue
                    any_ok = True
                    try:
                        payload = resp.json()
                    except ValueError:
                        continue
                    if not isinstance(payload, dict):
                        continue
                    for ans in payload.get("Answer") or []:
                        if not isinstance(ans, dict):
                            continue
                        if ans.get("type") not in (1, 28):
                            continue
                        raw_ip = str(ans.get("data") or "").strip()
                        if _literal_ip(raw_ip) is not None and raw_ip not in found:
                            found.append(raw_ip)
        except httpx.HTTPError:
            continue
        if found:
            return found
        if any_ok:
            # 该 DoH 节点正常响应但未返回任何有效 A/AAAA 记录，继续尝试下一个节点以防单节点异常
            continue
    return []


async def check_url(
    url: str,
    *,
    resolver: Resolver | None = None,
    dns_timeout: float = 8.0,
    allow_tun_fake_ip: bool | None = None,
    doh_endpoints: Sequence[str] | None = None,
    doh_resolver: DohResolver | None = None,
    doh_transport: httpx.AsyncBaseTransport | None = None,
    on_blocked: BlockListener | None = None,
) -> str:
    """完整检查（含 80/443 端口锁、DNS 解析与 TUN Fake-IP DoH 验真），返回规范去空白 URL；不安全抛 UnsafeURLError。"""
    try:
        url, host, port = check_url_static(url)
    except UnsafeURLError as exc:
        _emit_blocked(url, str(exc), on_blocked)
        raise
    if _literal_ip(host) is not None:
        return url
    try:
        ips = await asyncio.wait_for((resolver or system_resolver)(host, port), dns_timeout)
    except (OSError, asyncio.TimeoutError, UnicodeError, ValueError):
        err = HostResolveError("域名解析失败")
        _emit_blocked(url, str(err), on_blocked)
        raise err from None
    if not ips:
        err = HostResolveError("域名解析失败")
        _emit_blocked(url, str(err), on_blocked)
        raise err

    blocked_ips = [ip for ip in ips if ip_blocked(ip)]
    if not blocked_ips:
        return url

    use_tun = bool(_RUNTIME_CONFIG["allow_tun_fake_ip"]) if allow_tun_fake_ip is None else bool(allow_tun_fake_ip)
    all_blocked_are_tun = all(is_tun_fake_ip(ip) for ip in blocked_ips)
    if all_blocked_are_tun and use_tun:
        eps = doh_endpoints if doh_endpoints is not None else _RUNTIME_CONFIG["doh_endpoints"]  # type: ignore[assignment]
        try:
            if doh_resolver is not None:
                real_ips = await asyncio.wait_for(doh_resolver(host), min(dns_timeout, 6.0))
            else:
                real_ips = await asyncio.wait_for(
                    doh_resolve(host, endpoints=eps, timeout=min(dns_timeout, 5.0), transport=doh_transport),
                    min(dns_timeout, 6.0),
                )
        except (OSError, asyncio.TimeoutError, ValueError, httpx.HTTPError):
            real_ips = []
        if not real_ips:
            reason = "该域名解析到 TUN 虚拟地址（198.18.0.0/15）且 DoH 验真失败，已拒绝访问"
            _emit_blocked(url, reason, on_blocked)
            raise UnsafeURLError(reason)
        if any(ip_blocked(ip) for ip in real_ips):
            reason = "该域名经 DoH 验真解析到本机、内网或保留地址，已拒绝访问"
            _emit_blocked(url, reason, on_blocked)
            raise UnsafeURLError(reason)
        return url

    if all_blocked_are_tun:
        reason = "该域名解析到本机、内网或保留地址（TUN 198.18.0.0/15），已拒绝访问"
    else:
        reason = "该域名解析到本机、内网或保留地址，已拒绝访问"
    _emit_blocked(url, reason, on_blocked)
    raise UnsafeURLError(reason)


@dataclass
class SafeResponse:
    url: str                    # 跟随重定向后的最终地址
    status: int
    headers: httpx.Headers
    content: bytes
    truncated: bool = False

    @property
    def content_type(self) -> str:
        return (self.headers.get("content-type") or "").split(";", 1)[0].strip().lower()

    def text(self) -> str:
        return decode_text(self.content, self.headers.get("content-type"))


_CHARSET_ALIASES = {"gb2312": "gb18030", "gbk": "gb18030", "x-gbk": "gb18030", "utf8": "utf-8"}


def decode_text(content: bytes, content_type: str | None = None) -> str:
    """按 Content-Type / <meta charset> 解码，失败时依次尝试 utf-8、gb18030。"""
    charset = None
    m = re.search(r"charset=[\"']?([\w.-]+)", content_type or "", re.I)
    if m:
        charset = m.group(1)
    if not charset:
        head = content[:4096].decode("ascii", "ignore")
        m = re.search(r"<meta[^>]+charset=[\"']?([\w.-]+)", head, re.I)
        if m:
            charset = m.group(1)
    tried = []
    for enc in (charset, "utf-8", "gb18030"):
        if not enc:
            continue
        enc = _CHARSET_ALIASES.get(enc.lower(), enc.lower())
        if enc in tried:
            continue
        tried.append(enc)
        try:
            return content.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return content.decode("utf-8", "replace")


async def safe_get(
    url: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    proxy_transport: httpx.AsyncBaseTransport | None = None,
    resolver: Resolver | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_bytes: int = DEFAULT_MAX_BYTES,
    headers: dict[str, str] | None = None,
    max_redirects: int = MAX_REDIRECTS,
    oversize: Literal["truncate", "error"] = "truncate",
    allow_tun_fake_ip: bool | None = None,
    doh_endpoints: Sequence[str] | None = None,
    doh_resolver: DohResolver | None = None,
    doh_transport: httpx.AsyncBaseTransport | None = None,
    proxy_url: str | None = None,
    on_blocked: BlockListener | None = None,
) -> SafeResponse:
    """带 SSRF 防护的 GET。不安全时抛 UnsafeURLError，网络/超时/超限抛 FetchError。"""
    try:
        async with asyncio.timeout(timeout):
            return await _get_chain(
                url,
                transport=transport,
                proxy_transport=proxy_transport,
                resolver=resolver,
                timeout=timeout,
                max_bytes=max_bytes,
                headers=headers or {},
                max_redirects=max_redirects,
                oversize=oversize,
                allow_tun_fake_ip=allow_tun_fake_ip,
                doh_endpoints=doh_endpoints,
                doh_resolver=doh_resolver,
                doh_transport=doh_transport,
                proxy_url=proxy_url,
                on_blocked=on_blocked,
            )
    except TimeoutError:
        raise FetchError(f"请求超时（{timeout:g} 秒）", retryable=True) from None


async def _get_chain(
    url: str,
    *,
    transport: httpx.AsyncBaseTransport | None,
    proxy_transport: httpx.AsyncBaseTransport | None,
    resolver: Resolver | None,
    timeout: float,
    max_bytes: int,
    headers: dict[str, str],
    max_redirects: int,
    oversize: str,
    allow_tun_fake_ip: bool | None,
    doh_endpoints: Sequence[str] | None,
    doh_resolver: DohResolver | None,
    doh_transport: httpx.AsyncBaseTransport | None,
    proxy_url: str | None,
    on_blocked: BlockListener | None,
) -> SafeResponse:
    hdrs = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
    }
    hdrs.update(headers)
    current = url
    first_host = (urlsplit(url.strip()).hostname or "").lower()
    req_timeout = httpx.Timeout(timeout, connect=min(timeout, 8.0))

    direct_client: httpx.AsyncClient | None = None
    proxied_client: httpx.AsyncClient | None = None
    proxied_for: str | None = None
    try:
        for _hop in range(max_redirects + 1):
            current = await check_url(
                current,
                resolver=resolver,
                allow_tun_fake_ip=allow_tun_fake_ip,
                doh_endpoints=doh_endpoints,
                doh_resolver=doh_resolver,
                doh_transport=doh_transport,
                on_blocked=on_blocked,
            )
            req_headers = dict(hdrs)
            if (urlsplit(current).hostname or "").lower() != first_host:
                req_headers = {k: v for k, v in req_headers.items() if k.lower() != "authorization"}

            hop_proxy = select_proxy_for_url(current, proxy_url=proxy_url)
            if hop_proxy:
                if proxied_client is None or proxied_for != hop_proxy:
                    if proxied_client is not None:
                        await proxied_client.aclose()
                    if proxy_transport is not None:
                        proxied_client = httpx.AsyncClient(
                            transport=proxy_transport,
                            timeout=req_timeout,
                            follow_redirects=False,
                            trust_env=False,
                        )
                    elif transport is not None:
                        proxied_client = httpx.AsyncClient(
                            transport=transport,
                            timeout=req_timeout,
                            follow_redirects=False,
                            trust_env=False,
                        )
                    else:
                        proxied_client = httpx.AsyncClient(
                            proxy=hop_proxy,
                            timeout=req_timeout,
                            follow_redirects=False,
                            trust_env=False,
                        )
                    proxied_for = hop_proxy
                client = proxied_client
            else:
                if direct_client is None:
                    direct_client = httpx.AsyncClient(
                        transport=transport,
                        timeout=req_timeout,
                        follow_redirects=False,
                        trust_env=False,
                    )
                client = direct_client

            try:
                async with client.stream("GET", current, headers=req_headers) as resp:
                    location = resp.headers.get("location")
                    if resp.status_code in _REDIRECT_CODES and location:
                        current = urljoin(current, location.strip())
                        continue
                    declared = resp.headers.get("content-length")
                    if oversize == "error" and declared and declared.isdigit() and int(declared) > max_bytes:
                        raise FetchError(f"文件超过大小上限（{max_bytes // 1024} KB）", status=resp.status_code)
                    buf = bytearray()
                    truncated = False
                    async for chunk in resp.aiter_bytes():
                        buf += chunk
                        if len(buf) > max_bytes:
                            if oversize == "error":
                                raise FetchError(
                                    f"文件超过大小上限（{max_bytes // 1024} KB）",
                                    status=resp.status_code,
                                )
                            del buf[max_bytes:]
                            truncated = True
                            break
                    return SafeResponse(
                        url=current,
                        status=resp.status_code,
                        headers=resp.headers,
                        content=bytes(buf),
                        truncated=truncated,
                    )
            except httpx.TimeoutException:
                raise FetchError("连接或读取超时", retryable=True) from None
            except httpx.HTTPError as exc:
                raise FetchError(f"网络错误（{type(exc).__name__}）", retryable=True) from None
        raise FetchError(f"重定向次数超过 {max_redirects} 次")
    finally:
        if direct_client is not None:
            await direct_client.aclose()
        if proxied_client is not None:
            await proxied_client.aclose()
