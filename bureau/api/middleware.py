"""安全中间件与远程认证原语（纯 ASGI，不缓冲 SSE）：Host 校验、令牌/Cookie 校验、反代探测、PBKDF2 口令与限流。"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import secrets
import threading
import time
from typing import Any, Mapping
from urllib.parse import parse_qs, urlsplit

from bureau.api.errors import error_body
from bureau.core.public_url import is_loopback_url
from bureau.core.security import host_allowed, token_ok

PUBLIC_API = {
    "/api/session",
    "/api/health",
    "/api/ingest/onebot",
    "/api/auth/login",
    "/api/auth/logout",
}
CSP = "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; font-src 'self' data:"
SECURITY_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"content-security-policy", CSP.encode()),
]

SESSION_COOKIE_NAME = "bureau_session"
SESSION_COOKIE_TTL = 7 * 24 * 3600
PBKDF2_ITERATIONS = 600_000
MIN_PASSWORD_LENGTH = 10
LOGIN_MAX_FAILURES = 5
LOGIN_LOCK_SECONDS = 15 * 60

_PROXY_HEADER_EXACT = frozenset({"cf-connecting-ip", "x-real-ip", "forwarded"})


# ---------------------------------------------------------------- PBKDF2 口令哈希

def hash_password(password: str, *, iterations: int = PBKDF2_ITERATIONS) -> str:
    """使用 PBKDF2-SHA256（默认 600,000 轮）生成加盐口令哈希。"""
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH or not password.strip():
        raise ValueError(f"访问口令长度不得少于 {MIN_PASSWORD_LENGTH} 位")
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iterations))
    return f"pbkdf2_sha256${int(iterations)}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """常量时间校验 PBKDF2-SHA256 口令哈希。"""
    if not isinstance(password, str) or not isinstance(stored_hash, str):
        return False
    parts = stored_hash.strip().split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        iterations = int(parts[1])
        salt = bytes.fromhex(parts[2])
        expected_hex = parts[3].lower()
    except ValueError:
        return False
    if iterations < 100_000 or not salt or len(expected_hex) != 64:
        return False
    computed = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations).hex()
    return hmac.compare_digest(computed, expected_hex)


# ---------------------------------------------------------------- 反代头与回环来源探测

def has_proxy_headers(headers: Mapping[str, str]) -> bool:
    """检测是否存在任何常见反向代理 / 隧道头（CF-Connecting-IP / X-Forwarded-* / X-Real-IP / Forwarded）。"""
    for k, v in headers.items():
        if not str(v or "").strip():
            continue
        kl = str(k).lower()
        if kl in _PROXY_HEADER_EXACT or kl.startswith("x-forwarded-"):
            return True
    return False


def is_loopback_peer(host: str | None) -> bool:
    """判断 TCP 对端地址是否为纯本机回环（含 TestClient 虚拟客户端）。"""
    if not host:
        return False
    h = str(host).strip().lower()
    if h in ("localhost", "testclient"):
        return True
    try:
        ip = ipaddress.ip_address(h.split("%", 1)[0].strip("[]"))
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_loopback)


def _ctx_remote_mode(ctx: Any) -> str:
    if hasattr(ctx, "remote_mode") and callable(ctx.remote_mode):
        return str(ctx.remote_mode() or "local_only").strip().lower()
    return str(ctx.config.get("remote.mode", "local_only") or "local_only").strip().lower()


def _ctx_has_password(ctx: Any) -> bool:
    if hasattr(ctx, "has_remote_password") and callable(ctx.has_remote_password):
        return bool(ctx.has_remote_password())
    stored = str(ctx.config.secret("remote.access_password_hash") or "").strip()
    return stored.startswith("pbkdf2_sha256$") and stored.count("$") == 3


def is_remote_context(ctx: Any, headers: Mapping[str, str], client_host: str | None) -> bool:
    """判定当前请求是否处于远程模式、经过反代/隧道，或来自非回环对端/非回环 Host。"""
    if _ctx_remote_mode(ctx) != "local_only":
        return True
    if has_proxy_headers(headers):
        return True
    if not is_loopback_peer(client_host):
        return True
    host_hdr = ""
    for k, v in headers.items():
        if str(k).lower() == "host":
            host_hdr = str(v or "").strip()
            break
    if host_hdr and not is_loopback_url(f"http://{host_hdr}"):
        return True
    return False


def session_auth_required(ctx: Any, headers: Mapping[str, str], client_host: str | None) -> bool:
    """只要开启远程模式、设了访问口令、带反代头或来自非回环源，就必须禁止免密下发 token。"""
    return is_remote_context(ctx, headers, client_host) or _ctx_has_password(ctx)


def client_ip_for_rate_limit(headers: Mapping[str, str], client_host: str | None) -> str:
    """提取用于登录限流的客户端 IP：直连非回环时拒绝信任伪造代理头；本机隧道时取代理传递源 IP。"""
    peer = str(client_host or "").strip()
    if peer and not is_loopback_peer(peer):
        return peer
    lowered = {str(k).lower(): str(v or "").strip() for k, v in headers.items()}
    for hname in ("cf-connecting-ip", "x-real-ip"):
        if lowered.get(hname):
            return lowered[hname]
    xff = lowered.get("x-forwarded-for", "")
    if xff:
        first = xff.split(",", 1)[0].strip()
        if first:
            return first
    return peer or "127.0.0.1"


# ---------------------------------------------------------------- 签名 HttpOnly Session Cookie

def parse_cookies(cookie_header: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    if not cookie_header:
        return out
    for part in str(cookie_header).split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip()
        if k:
            out[k] = v.strip().strip('"')
    return out


def _cookie_signing_key(ctx: Any) -> bytes:
    tok = str(ctx.config.token or "")
    pwh = str(ctx.config.secret("remote.access_password_hash") or "")
    return hashlib.sha256(f"bureau-session-v1:{tok}:{pwh}".encode("utf-8")).digest()


def issue_session_cookie(ctx: Any, *, ttl: int = SESSION_COOKIE_TTL, now: int | None = None) -> str:
    cur = int(time.time()) if now is None else int(now)
    exp = cur + max(60, int(ttl))
    nonce = secrets.token_hex(8)
    sig = hmac.new(_cookie_signing_key(ctx), f"sess:{exp}:{nonce}".encode("utf-8"), hashlib.sha256).hexdigest()[:40]
    return f"{exp}.{nonce}.{sig}"


def verify_session_cookie(cookie_val: str | None, ctx: Any, *, now: int | None = None) -> bool:
    if not cookie_val:
        return False
    parts = str(cookie_val).strip().split(".")
    if len(parts) != 3:
        return False
    exp_s, nonce, sig = parts
    if not nonce or len(sig) != 40:
        return False
    try:
        exp = int(exp_s)
    except ValueError:
        return False
    cur = int(time.time()) if now is None else int(now)
    if cur > exp:
        return False
    expected = hmac.new(
        _cookie_signing_key(ctx), f"sess:{exp}:{nonce}".encode("utf-8"), hashlib.sha256
    ).hexdigest()[:40]
    return hmac.compare_digest(sig.lower(), expected)


# ---------------------------------------------------------------- 单 IP 登录防爆破限流器

class LoginRateLimiter:
    """单 IP 连续失败 5 次锁定 15 分钟。"""

    def __init__(self, *, max_failures: int = LOGIN_MAX_FAILURES, lock_seconds: int = LOGIN_LOCK_SECONDS) -> None:
        self.max_failures = max(1, int(max_failures))
        self.lock_seconds = max(1, int(lock_seconds))
        self._lock = threading.Lock()
        self._state: dict[str, tuple[int, float]] = {}

    def locked_remaining(self, ip: str, *, now: float | None = None) -> int:
        cur = time.monotonic() if now is None else float(now)
        with self._lock:
            entry = self._state.get(ip)
            if not entry:
                return 0
            count, locked_until = entry
            if locked_until > cur:
                return max(1, int(locked_until - cur))
            if locked_until > 0 and locked_until <= cur:
                # 锁定已过期，清理状态
                self._state.pop(ip, None)
            return 0

    def record_failure(self, ip: str, *, now: float | None = None) -> tuple[int, int]:
        cur = time.monotonic() if now is None else float(now)
        with self._lock:
            count, locked_until = self._state.get(ip, (0, 0.0))
            if locked_until > 0 and locked_until <= cur:
                count = 0
                locked_until = 0.0
            count += 1
            if count >= self.max_failures:
                locked_until = cur + self.lock_seconds
                self._state[ip] = (count, locked_until)
                return count, self.lock_seconds
            self._state[ip] = (count, 0.0)
            return count, 0

    def reset(self, ip: str) -> None:
        with self._lock:
            self._state.pop(ip, None)

    def clear(self) -> None:
        with self._lock:
            self._state.clear()


# ---------------------------------------------------------------- 请求鉴权与 Host 白名单

def _query_token_allowed(path: str, method: str) -> bool:
    """SSE 用 ?token=；报告导出、报告图片、公开 Word 导出和二维码（<img src>/下载无法带请求头）也允许。"""
    if method not in ("GET", "HEAD"):
        return False
    if path in ("/api/events", "/api/v2/export-docx", "/api/v2/auth/qr", "/api/v2/cli/qrcode"):
        return True
    parts = path.split("/")
    # /api/reports/{id}/export  ·  /api/reports/{id}/assets/{name}
    return len(parts) >= 5 and parts[1:3] == ["api", "reports"] and (
        (len(parts) == 5 and parts[4] == "export") or (len(parts) == 6 and parts[4] == "assets"))


def is_request_authenticated(
    ctx: Any,
    headers: Mapping[str, str],
    *,
    query_string: bytes | str = b"",
    path: str = "",
    method: str = "GET",
) -> bool:
    """校验 X-Bureau-Token（含允许的 ?token=）或签名 HttpOnly Cookie。"""
    lowered = {str(k).lower(): str(v) for k, v in headers.items()}
    provided = lowered.get("x-bureau-token")
    if not provided and path and _query_token_allowed(path, method):
        qs_raw = query_string.decode("latin-1") if isinstance(query_string, (bytes, bytearray)) else str(query_string)
        qs = parse_qs(qs_raw)
        provided = (qs.get("token") or [None])[0]
    accepted = (
        ctx.config.accepted_tokens()
        if hasattr(ctx.config, "accepted_tokens")
        else [ctx.config.token]
    )
    if provided and any(token_ok(provided, expected) for expected in accepted):
        return True
    cookies = parse_cookies(lowered.get("cookie"))
    return verify_session_cookie(cookies.get(SESSION_COOKIE_NAME), ctx)


def extra_allowed_hosts(ctx: Any) -> list[str]:
    """合并 app.allowed_hosts 与远程模式下配置的 public_base_url 主机名（仍防 DNS 重绑定）。"""
    extra: list[str] = [str(h) for h in (ctx.config.get("app.allowed_hosts", []) or []) if h]
    if _ctx_remote_mode(ctx) != "local_only":
        pub = str(ctx.config.get("remote.public_base_url", "") or "").strip()
        if pub.lower().startswith(("http://", "https://")):
            try:
                parts = urlsplit(pub)
                if parts.netloc:
                    extra.append(parts.netloc.lower())
                if parts.hostname and (parts.port is None or parts.port in (80, 443)):
                    extra.append(parts.hostname.lower())
            except ValueError:
                pass
    return extra


class SecurityMiddleware:
    def __init__(self, app: Any, *, ctx: Any) -> None:
        self.app = app
        self.ctx = ctx

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        if not host_allowed(headers.get("host"), self.ctx.port, extra_allowed_hosts(self.ctx)):
            await self._reject(send, 403, "host_not_allowed", "不允许的 Host 头",
                               f"请通过 http://127.0.0.1:{self.ctx.port} 访问工作台")
            return
        path: str = scope.get("path", "")
        if path.startswith("/api/") and path not in PUBLIC_API:
            if not is_request_authenticated(
                self.ctx,
                headers,
                query_string=scope.get("query_string", b""),
                path=path,
                method=scope.get("method", "GET"),
            ):
                await self._reject(
                    send,
                    401,
                    "unauthorized",
                    "缺少或错误的访问令牌",
                    "请先登录工作台（POST /api/auth/login）或在本机请求 GET /api/session 获取 token 并在请求头 X-Bureau-Token 中携带",
                )
                return

        async def send_wrapper(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                hs = list(message.get("headers") or [])
                names = {k.lower() for k, _ in hs}
                hs += [(k, v) for k, v in SECURITY_HEADERS if k not in names]
                if path.startswith("/api/") and b"cache-control" not in names:
                    hs.append((b"cache-control", b"no-store"))
                message["headers"] = hs
            await send(message)

        await self.app(scope, receive, send_wrapper)

    @staticmethod
    async def _reject(send: Any, status: int, code: str, message: str, hint: str) -> None:
        body = json.dumps(error_body(code, message, hint), ensure_ascii=False).encode("utf-8")
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json; charset=utf-8"),
                                (b"content-length", str(len(body)).encode()), *SECURITY_HEADERS]})
        await send({"type": "http.response.body", "body": body})
