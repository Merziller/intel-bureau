"""M1 安全底座与网络防穿透回归测试。

覆盖：
1. bureau.core.public_url（回环识别、LAN/Tailnet 探测过滤 TUN/WSL、HMAC 短链签发与校验、resolve_public_url）
2. bureau.integrations.netsafe & bureau.media.fetch（80/443 端口锁、nip.io/sslip.io/localtest.me 封杀、
   trust_env=False、TUN 198.18.0.0/15 + IP 字面量 DoH 验真、6 域白名单代理、短链重定向逐跳复检、拦截日志透出）
3. 远程认证与涉密硬隔离（/api/session 反代/口令禁吐 token、PBKDF2 600k 登录 + 5 次锁 15 分钟 + HttpOnly Cookie、
   Fail-Closed 配置与 CLI 启动拦截、/r/{report_id} 只读短链与涉密 403、X-Confidential-Key 独立高熵鉴权、
   pan_access_token/proxy_url 含凭据/remote 密钥全入 secrets.yaml 零明文落 settings.yaml）
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from bureau.api import create_app
from bureau.api.middleware import (
    PBKDF2_ITERATIONS,
    SESSION_COOKIE_NAME,
    hash_password,
    verify_password,
)
from bureau.cli import validate_serve_binding
from bureau.core import public_url as pub_mod
from bureau.core.public_url import (
    build_signed_report_url,
    detect_lan_ip,
    detect_tailnet_ip,
    is_loopback_url,
    resolve_public_url,
    verify_signed_report_sig,
)
from bureau.integrations import netsafe
from bureau.media import fetch_media

BASE = "http://127.0.0.1:8765"


@pytest.fixture(autouse=True)
def _clean_netsafe_defaults():
    yield
    netsafe.reset_netsafe_config()


def _run(coro):
    return asyncio.run(coro)


# ================================================================
# 1. bureau/core/public_url.py
# ================================================================

def test_is_loopback_url_matrix():
    for u in (
        "http://127.0.0.1:8765",
        "http://127.0.0.1:8765/reports?id=r1",
        "https://localhost:8765/",
        "http://sub.localhost:8765/x",
        "http://[::1]:8765/",
        "http://0.0.0.0:8765/",
        "http://127.25.30.40/path",
        "http://[::ffff:127.0.0.1]:8765/",
        "127.0.0.1:8765",
        "localhost:8765",
    ):
        assert is_loopback_url(u) is True, u
    for u in (
        "https://example.com/r/1",
        "http://192.168.1.50:8765",
        "http://100.64.1.2:8765",
        "https://docs.feishu.cn/docx/abc",
        "",
        "   ",
    ):
        assert is_loopback_url(u) is False, u


def test_detect_lan_and_tailnet_ip_filters_tun_and_wsl(monkeypatch):
    # UDP 探测命中 TUN 198.18.0.1 时必须剔除，回退网卡并剔除 WSL/Docker 172.17/172.24 与 CGNAT 100.64
    monkeypatch.setattr(pub_mod, "_udp_probe_source_ip", lambda target, port=80: "198.18.0.1" if target != "100.100.100.100" else "100.88.1.2")
    monkeypatch.setattr(
        pub_mod,
        "_local_ipv4_candidates",
        lambda: ["127.0.0.1", "198.18.0.1", "198.19.10.2", "172.17.0.1", "172.28.16.1", "100.64.9.9", "192.168.31.88"],
    )
    assert detect_lan_ip() == "192.168.31.88"
    assert detect_tailnet_ip() == "100.64.9.9"

    # 若网卡列表没有 100.64/10，回退探测 MagicDNS 100.100.100.100 仍能拿到 Tailnet IP
    monkeypatch.setattr(pub_mod, "_local_ipv4_candidates", lambda: ["192.168.31.88", "172.17.0.1"])
    assert detect_tailnet_ip() == "100.88.1.2"

    # 仅有 TUN 与 WSL/Docker 时，detect_lan_ip 返回 None
    monkeypatch.setattr(pub_mod, "_udp_probe_source_ip", lambda target, port=80: "172.22.0.1")
    monkeypatch.setattr(pub_mod, "_local_ipv4_candidates", lambda: ["198.18.0.2", "172.17.0.1", "172.31.0.5"])
    assert detect_lan_ip() is None
    assert detect_tailnet_ip() is None


def test_signed_report_url_and_verify():
    key = "test-signing-key-mock-0123456789abcdef"
    url = build_signed_report_url("https://intel.example.com/", "rpt-20261209-01", key, ttl_hours=24)
    parts = urlsplit(url)
    assert parts.scheme == "https" and parts.netloc == "intel.example.com"
    assert parts.path == "/r/rpt-20261209-01"
    qs = parse_qs(parts.query)
    exp = int(qs["exp"][0])
    sig = qs["sig"][0]
    assert len(sig) == 32
    assert verify_signed_report_sig("rpt-20261209-01", exp, sig, key, now=exp - 10) is True
    assert verify_signed_report_sig("rpt-20261209-01", exp, sig, key, now=exp + 1) is False
    assert verify_signed_report_sig("rpt-other", exp, sig, key, now=exp - 10) is False
    assert verify_signed_report_sig("rpt-20261209-01", exp + 1, sig, key, now=exp - 10) is False
    assert verify_signed_report_sig("rpt-20261209-01", exp, "0" * 32, key, now=exp - 10) is False
    assert verify_signed_report_sig("rpt-20261209-01", exp, sig, "wrong-key", now=exp - 10) is False


def test_resolve_public_url_rules():
    key = "mock-share-signing-key-000111222333"
    local_cfg = {
        "remote": {"mode": "local_only", "public_base_url": "", "share_link_ttl_hours": 72},
        "delivery": {"hide_loopback_links": True},
    }
    assert resolve_public_url(local_cfg, "http://127.0.0.1:8765/reports?id=r1", report_id="r1") is None
    assert resolve_public_url(local_cfg, "http://localhost:8765/kb") is None
    assert resolve_public_url(local_cfg, "https://docs.feishu.cn/docx/abc") == "https://docs.feishu.cn/docx/abc"
    assert resolve_public_url(local_cfg, "https://docs.feishu.cn/docx/abc", confidential=True) is None

    show_loopback_cfg = {
        "remote": {"mode": "local_only"},
        "delivery": {"hide_loopback_links": False},
    }
    assert resolve_public_url(show_loopback_cfg, "http://127.0.0.1:8765/r1") == "http://127.0.0.1:8765/r1"

    remote_cfg = {
        "remote": {
            "mode": "public_tunnel",
            "public_base_url": "https://intel.example.com",
            "share_link_ttl_hours": 72,
            "share_signing_key": key,
        },
        "delivery": {"hide_loopback_links": True},
    }
    signed = resolve_public_url(remote_cfg, "http://127.0.0.1:8765/reports?id=r1", report_id="r1")
    assert signed is not None and signed.startswith("https://intel.example.com/r/r1?exp=")
    # 涉密报告即使在远程模式下也恒返回 None
    assert resolve_public_url(remote_cfg, "https://docs.feishu.cn/docx/abc", report_id="r1", confidential=True) is None

    # share_link_ttl_hours=0 时不签发短链，回环原链返回 None，非回环原链原样返回
    zero_ttl = {
        "remote": {"mode": "lan", "public_base_url": "http://192.168.1.50:8765", "share_link_ttl_hours": 0, "share_signing_key": key},
        "delivery": {"hide_loopback_links": True},
    }
    assert resolve_public_url(zero_ttl, "http://127.0.0.1:8765/reports?id=r1", report_id="r1") is None
    assert resolve_public_url(zero_ttl, "https://example.org/doc", report_id="r1") == "https://example.org/doc"


# ================================================================
# 2. bureau/integrations/netsafe.py & bureau/media/fetch.py
# ================================================================

@pytest.mark.parametrize("bad_url", [
    "http://example.com:10392/api/chat",
    "http://example.com:43120/api/links",
    "http://example.com:8765/api/session",
    "http://example.com:3425/v1/models",
    "http://example.com:1933/health",
    "https://example.com:8443/x",
    "http://example.com:0/",
    "http://127-0-0-1.nip.io/",
    "http://127-0-0-1.nip.io:10392/",
    "https://10.0.0.1.sslip.io/",
    "http://app.localtest.me/",
    "http://printer.local/",
    "http://service.internal/",
    "http://198.18.0.1/",
])
def test_check_url_static_blocks_non_80_443_ports_and_rebind_domains(bad_url):
    with pytest.raises(netsafe.UnsafeURLError):
        netsafe.check_url_static(bad_url)


def test_check_url_static_allows_80_and_443():
    assert netsafe.check_url_static("http://example.com/a")[2] == 80
    assert netsafe.check_url_static("https://example.com/a")[2] == 443
    assert netsafe.check_url_static("http://example.com:80/a")[2] == 80
    assert netsafe.check_url_static("https://example.com:443/a")[2] == 443


def test_tun_fake_ip_doh_verification_and_ssrf_block(caplog):
    async def tun_resolver(_host: str, _port: int) -> list[str]:
        return ["198.18.0.42"]

    blocked_events: list[tuple[str, str]] = []

    # 1. allow_tun_fake_ip=False 时直接拦截 198.18.0.42 并记录日志
    with caplog.at_level(logging.WARNING, logger="bureau.netsafe"):
        with pytest.raises(netsafe.UnsafeURLError):
            _run(netsafe.check_url(
                "https://github.com/org/repo",
                resolver=tun_resolver,
                allow_tun_fake_ip=False,
                on_blocked=lambda u, r: blocked_events.append((u, r)),
            ))
    assert blocked_events and "github.com" in blocked_events[-1][0]
    assert any("SSRF/安全拦截" in rec.message for rec in caplog.records)

    # 2. allow_tun_fake_ip=True 且 DoH 验真返回纯公网 IP -> 放行
    async def doh_public(_host: str) -> list[str]:
        return ["140.82.113.4"]

    ok_url = _run(netsafe.check_url(
        "https://github.com/org/repo",
        resolver=tun_resolver,
        allow_tun_fake_ip=True,
        doh_resolver=doh_public,
    ))
    assert ok_url == "https://github.com/org/repo"

    # 3. allow_tun_fake_ip=True 但 DoH 验真返回任一内网/回环/保留 IP -> 立刻拦截！
    for evil_ips in (["127.0.0.1"], ["140.82.113.4", "10.0.0.5"], ["192.168.1.1"], ["198.18.0.99"], ["::1"], []):
        async def doh_evil(_host: str, _ips=evil_ips) -> list[str]:
            return list(_ips)

        with pytest.raises(netsafe.UnsafeURLError):
            _run(netsafe.check_url(
                "https://tricky.example.org/payload",
                resolver=tun_resolver,
                allow_tun_fake_ip=True,
                doh_resolver=doh_evil,
            ))


def test_doh_resolve_via_ip_literal_mock_transport():
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        assert req.url.host == "223.5.5.5" and req.url.path == "/resolve"
        rtype = req.url.params.get("type")
        if rtype == "A":
            return httpx.Response(200, json={"Status": 0, "Answer": [{"name": "example.org", "type": 1, "data": "93.184.216.34"}]})
        if rtype == "AAAA":
            return httpx.Response(200, json={"Status": 0, "Answer": [{"name": "example.org", "type": 28, "data": "2606:2800:220:1:248:1893:25c8:1946"}]})
        return httpx.Response(404)

    ips = _run(netsafe.doh_resolve("example.org", endpoints=("https://223.5.5.5/resolve",), transport=httpx.MockTransport(handler)))
    assert ips == ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"]
    assert any("type=A" in u for u in seen) and any("type=AAAA" in u for u in seen)


def test_six_domain_proxy_whitelist_and_redirect_recheck(monkeypatch):
    proxy = "http://127.0.0.1:7897"
    for host in (
        "api.github.com",
        "github.com",
        "raw.githubusercontent.com",
        "api.fxtwitter.com",
        "api.vxtwitter.com",
        "cdn.syndication.twimg.com",
    ):
        assert netsafe.select_proxy_for_url(f"https://{host}/x", proxy_url=proxy) == proxy

    for host in ("example.com", "evil.github.com", "api.github.com.evil.com", "x.com", "t.co"):
        assert netsafe.select_proxy_for_url(f"https://{host}/x", proxy_url=proxy) is None

    async def pub_dns(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34"]

    direct_hits: list[tuple[str, str | None]] = []
    proxy_hits: list[tuple[str, str | None]] = []

    def direct_handler(req: httpx.Request) -> httpx.Response:
        direct_hits.append((str(req.url), req.headers.get("authorization")))
        if req.url.host == "t.co":
            return httpx.Response(302, headers={"location": "http://example.com:10392/secret"})
        return httpx.Response(200, text="direct-ok")

    def proxy_handler(req: httpx.Request) -> httpx.Response:
        proxy_hits.append((str(req.url), req.headers.get("authorization")))
        if req.url.host == "github.com":
            return httpx.Response(302, headers={"location": "https://example.org/final"})
        return httpx.Response(200, text="proxy-ok")

    # 1. 白名单域走代理，跨跳重定向至非白名单域自动切回直连且剥离 Authorization
    resp = _run(netsafe.safe_get(
        "https://github.com/org/repo",
        transport=httpx.MockTransport(direct_handler),
        proxy_transport=httpx.MockTransport(proxy_handler),
        resolver=pub_dns,
        proxy_url=proxy,
        headers={"Authorization": "Bearer secret-mock-token"},
    ))
    assert resp.status == 200 and resp.text() == "direct-ok"
    assert proxy_hits == [("https://github.com/org/repo", "Bearer secret-mock-token")]
    assert direct_hits == [("https://example.org/final", None)]

    # 2. 外域短链 302 跳往非 80/443 端口：禁自动跟随，Location 经复检立刻抛 UnsafeURLError
    with pytest.raises(netsafe.UnsafeURLError):
        _run(netsafe.safe_get(
            "https://t.co/short1",
            transport=httpx.MockTransport(direct_handler),
            proxy_transport=httpx.MockTransport(proxy_handler),
            resolver=pub_dns,
            proxy_url=proxy,
        ))

    # 3. 确认无代理客户端始终设 trust_env=False（即使环境变量设了 HTTP_PROXY）
    captured_trust_env: list[bool] = []
    real_async_client = httpx.AsyncClient

    class SpyClient(real_async_client):
        def __init__(self, *args, **kwargs):
            captured_trust_env.append(bool(kwargs.get("trust_env", True)))
            super().__init__(*args, **kwargs)

    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9999")
    monkeypatch.setattr(netsafe.httpx, "AsyncClient", SpyClient)
    resp2 = _run(netsafe.safe_get(
        "https://example.org/direct",
        transport=httpx.MockTransport(direct_handler),
        resolver=pub_dns,
    ))
    assert resp2.status == 200 and captured_trust_env == [False]


def test_media_fetch_respects_port_lock_and_tun_config(tmp_path, monkeypatch):
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

    async def pub_dns(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34"]

    async def tun_dns(_host: str, _port: int) -> list[str]:
        return ["198.18.0.77"]

    async def fake_doh(host: str, **_kw) -> list[str]:
        return ["93.184.216.34"]

    http = httpx.MockTransport(lambda _r: httpx.Response(200, content=png, headers={"content-type": "image/png"}))
    bad = {"kind": "image", "extra": {"fetch": {"type": "url", "url": "https://cdn.example.com:8443/a.png"}}}
    res = _run(fetch_media({}, {}, "qq", bad, tmp_path / "m1", transport=http, resolver=pub_dns))
    assert res.ok is False and "80 / 443" in (res.error or "")

    monkeypatch.setattr(netsafe, "doh_resolve", fake_doh)
    good = {"kind": "image", "extra": {"fetch": {"type": "url", "url": "https://cdn.example.com/a.png"}}}
    res_tun = _run(fetch_media({"research": {"allow_tun_fake_ip": True}}, {}, "qq", good, tmp_path / "m2", transport=http, resolver=tun_dns))
    assert res_tun.ok is True and res_tun.mime == "image/png"


# ================================================================
# 3. /api/session、PBKDF2 口令登录、限流、Fail-Closed、/r/{id}、X-Confidential-Key、密钥保护
# ================================================================

def test_session_hides_token_on_proxy_headers_or_password_and_login_rate_limit(app):
    # 1. local_only 无口令无反代直连：100% 兼容原有免密返回 token
    with TestClient(create_app(app, background=False), base_url=BASE) as c:
        s = c.get("/api/session").json()
        assert s["ok"] is True and s["token"] == app.config.token and s["auth_required"] is False and s["authenticated"] is True

        # 2. 携带任一反代头：绝不返回 token！
        for hdr_name, hdr_val in (
            ("CF-Connecting-IP", "203.0.113.10"),
            ("X-Forwarded-For", "203.0.113.11"),
            ("X-Forwarded-Host", "intel.example.com"),
            ("X-Forwarded-Proto", "https"),
            ("X-Real-IP", "203.0.113.12"),
            ("Forwarded", "for=203.0.113.13;proto=https"),
        ):
            r = c.get("/api/session", headers={hdr_name: hdr_val})
            assert r.status_code == 200
            body = r.json()
            assert body["ok"] is True and body["auth_required"] is True and body["authenticated"] is False
            assert "token" not in body and app.config.token not in r.text

        # 3. 通过设置接口设置 ≥10 位口令并切到 remote.mode=public_tunnel
        c.headers["X-Bureau-Token"] = app.config.token
        pw = "StrongBureauPass2026!"
        r_set = c.put(
            "/api/settings",
            json={
                "remote": {
                    "mode": "public_tunnel",
                    "public_base_url": "https://intel.example.com",
                    "share_link_ttl_hours": 48,
                    "access_password": pw,
                }
            },
        )
        assert r_set.status_code == 200, r_set.text
        rem = r_set.json()["remote"]
        assert rem["mode"] == "public_tunnel" and rem["has_password"] is True and rem["access_password"] == "••••"
        assert pw not in r_set.text
        # 校验 PBKDF2-SHA256 600k 哈希存于 secrets.yaml 且绝不落 settings.yaml
        stored_hash = app.config.secret("remote.access_password_hash")
        assert stored_hash.startswith(f"pbkdf2_sha256${PBKDF2_ITERATIONS}$")
        assert verify_password(pw, stored_hash) is True
        assert verify_password("wrong-pass-000", stored_hash) is False
        settings_raw = app.paths.settings.read_text(encoding="utf-8")
        assert pw not in settings_raw and "access_password" not in settings_raw and "share_signing_key" not in settings_raw

    # 4. 新建无 Token 客户端测试远程口令登录 + HttpOnly Cookie + 5 次失败锁 15 分钟
    with TestClient(create_app(app, background=False), base_url=BASE) as anon:
        s2 = anon.get("/api/session").json()
        assert "token" not in s2 and s2["auth_required"] is True and s2["authenticated"] is False
        assert anon.get("/api/overview").status_code == 401

        # 5 次错误口令（同 IP）-> 第 6 次即使口令正确也必须 429 锁定 15 分钟！
        attacker_hdr = {"CF-Connecting-IP": "198.51.100.77"}
        for i in range(5):
            bad = anon.post("/api/auth/login", json={"password": f"wrong-pass-{i}"}, headers=attacker_hdr)
            assert bad.status_code == 401
        locked = anon.post("/api/auth/login", json={"password": pw}, headers=attacker_hdr)
        assert locked.status_code == 429
        assert locked.json()["error"]["code"] == "too_many_attempts"
        assert int(locked.headers["retry-after"]) > 800

        # 另一正常 IP 可以成功登录并获得 HttpOnly; SameSite=Strict Cookie
        ok_hdr = {"CF-Connecting-IP": "198.51.100.88"}
        login = anon.post("/api/auth/login", json={"password": pw}, headers=ok_hdr)
        assert login.status_code == 200 and login.json()["authenticated"] is True
        set_cookie = login.headers.get("set-cookie", "")
        assert SESSION_COOKIE_NAME in set_cookie
        assert "httponly" in set_cookie.lower()
        assert "samesite=strict" in set_cookie.lower()

        # 凭 Cookie 无需 X-Bureau-Token 即可访问 /api/overview，且 /api/session 显示 authenticated=True 但仍不吐 token
        assert anon.get("/api/overview", headers=ok_hdr).status_code == 200
        s3 = anon.get("/api/session", headers=ok_hdr).json()
        assert s3["auth_required"] is True and s3["authenticated"] is True and "token" not in s3

        # 登出清 Cookie 后再次访问被拒
        assert anon.post("/api/auth/logout", headers=ok_hdr).status_code == 200
        assert anon.get("/api/overview", headers=ok_hdr).status_code == 401


def test_fail_closed_settings_and_cli_and_detect_network(app, monkeypatch):
    with TestClient(create_app(app, background=False), base_url=BASE) as c:
        c.headers["X-Bureau-Token"] = app.config.token

        # 无口令禁止切非 local_only 或绑定 0.0.0.0
        r1 = c.put("/api/settings", json={"remote": {"mode": "lan"}})
        assert r1.status_code == 400 and r1.json()["error"]["code"] == "remote_password_required"

        r2 = c.put("/api/settings", json={"remote": {"mode": "lan", "access_password": "short999"}})
        assert r2.status_code == 400 and r2.json()["error"]["code"] == "weak_password"

        r3 = c.put("/api/settings", json={"app": {"host": "0.0.0.0"}})
        assert r3.status_code == 400

        # CLI Fail-Closed：无口令强改 settings.yaml 到 lan 或传入 --host 0.0.0.0 必须拒绝启动
        with pytest.raises(ValueError, match="Fail-Closed"):
            validate_serve_binding(app, cli_host="0.0.0.0")
        app.config.update_settings({"remote": {"mode": "lan"}})
        with pytest.raises(ValueError, match="Fail-Closed"):
            validate_serve_binding(app)
        app.config.update_settings({"remote": {"mode": "local_only"}})

        # 设置 ≥10 位口令后允许 lan 模式及 CLI 启动绑定
        r_ok = c.put("/api/settings", json={"remote": {"mode": "lan", "access_password": "ValidLanPassword2026"}})
        assert r_ok.status_code == 200
        assert validate_serve_binding(app) == "0.0.0.0"

        # 处于 lan 模式时禁止删除口令（Fail-Closed）
        r_del = c.put("/api/settings", json={"remote": {"access_password": None}})
        assert r_del.status_code == 400 and r_del.json()["error"]["code"] == "remote_password_required"

        # /api/config/remote/detect-network 返回探测结果
        monkeypatch.setattr("bureau.api.routes_config.detect_lan_ip", lambda: "192.168.50.10")
        monkeypatch.setattr("bureau.api.routes_config.detect_tailnet_ip", lambda: "100.64.20.30")
        net = c.get("/api/config/remote/detect-network").json()
        assert net == {
            "ok": True,
            "lan_ip": "192.168.50.10",
            "tailnet_ip": "100.64.20.30",
            "port": app.port,
            "lan_url": f"http://192.168.50.10:{app.port}",
            "tailnet_url": f"http://100.64.20.30:{app.port}",
        }


def test_readonly_report_route_and_confidential_blocked(app):
    day_dir = app.paths.reports / "2026-12-09"
    assets_dir = day_dir / "rpt-pub-share_assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    png_data = b"\x89PNG\r\n\x1a\nfakeimg"
    (assets_dir / "chart.png").write_bytes(png_data)
    desktop_html = day_dir / "rpt-pub-share.html"
    desktop_html.write_text('<html><body><img src="rpt-pub-share_assets/chart.png"><p>DESKTOP_OK</p></body></html>', encoding="utf-8")

    app.store.save_report(
        {
            "id": "rpt-pub-share",
            "run_id": "run-pub-1",
            "title": "公开日报",
            "date_label": "2026-12-09",
            "window_label": "24h",
            "window_start": "2026-12-08T08:00:00+08:00",
            "window_end": "2026-12-09T08:00:00+08:00",
            "full_md": "# 公开日报",
            "files": {"html": str(desktop_html)},
            "v2_data": {"media": [{"url": "/api/reports/rpt-pub-share/assets/chart.png"}]},
            "confidential": 0,
        },
        [],
    )
    app.store.save_report(
        {
            "id": "rpt-nda-share",
            "run_id": "run-nda-1",
            "title": "涉密内参",
            "date_label": "2026-12-09",
            "window_label": "24h",
            "window_start": "2026-12-08T08:00:00+08:00",
            "window_end": "2026-12-09T08:00:00+08:00",
            "full_md": "# 涉密绝密内容",
            "confidential": 1,
        },
        [],
    )

    skey = app.ensure_share_signing_key()
    signed_pub = build_signed_report_url(BASE, "rpt-pub-share", skey, ttl_hours=24)
    qs_pub = urlsplit(signed_pub).query
    signed_nda = build_signed_report_url(BASE, "rpt-nda-share", skey, ttl_hours=24)
    qs_nda = urlsplit(signed_nda).query

    with TestClient(create_app(app, background=False), base_url=BASE) as anon:
        # 无签名 / 篡改签名 / 过期签名均 403
        assert anon.get("/r/rpt-pub-share").status_code == 403
        assert anon.get(f"/r/rpt-pub-share?exp={int(time.time()) + 3600}&sig={'a' * 32}").status_code == 403
        assert anon.get(f"/r/rpt-pub-share?exp={int(time.time()) - 10}&sig={'a' * 32}").status_code == 403

        # 合法 HMAC 读取桌面 HTML 时图片路径已重写到 /r/{id}/assets/{name}?exp=&sig=
        r_html = anon.get(f"/r/rpt-pub-share?{qs_pub}")
        assert r_html.status_code == 200
        assert "DESKTOP_OK" in r_html.text
        assert f'src="/r/rpt-pub-share/assets/chart.png?{qs_pub}"' in r_html.text

        # 存在 .mobile.html 时优先返回 .mobile.html
        mobile_html = day_dir / "rpt-pub-share.mobile.html"
        mobile_html.write_text("<html><body>MOBILE_PREFERRED_OK</body></html>", encoding="utf-8")
        r_mob = anon.get(f"/r/rpt-pub-share?{qs_pub}")
        assert r_mob.status_code == 200 and "MOBILE_PREFERRED_OK" in r_mob.text

        # 合法 HMAC 读取该报告已登记资源成功，但防路径穿越且 0 权限访问 /api/*
        r_img = anon.get(f"/r/rpt-pub-share/assets/chart.png?{qs_pub}")
        assert r_img.status_code == 200 and r_img.content == png_data
        assert anon.get(f"/r/rpt-pub-share/assets/..%2Fsecrets.yaml?{qs_pub}").status_code in (400, 404)
        assert anon.get(f"/api/overview?{qs_pub}").status_code == 401
        assert anon.get(f"/api/settings?{qs_pub}").status_code == 401
        assert anon.get(f"/api/reports?{qs_pub}").status_code == 401

        # 涉密报告即使携带合法 HMAC 或合法 Token 也一律 403 CONFIDENTIAL_BLOCKED！
        r_nda_hmac = anon.get(f"/r/rpt-nda-share?{qs_nda}")
        assert r_nda_hmac.status_code == 403 and r_nda_hmac.json()["error"]["code"] == "CONFIDENTIAL_BLOCKED"
        r_nda_tok = anon.get("/r/rpt-nda-share", headers={"X-Bureau-Token": app.config.token})
        assert r_nda_tok.status_code == 403 and r_nda_tok.json()["error"]["code"] == "CONFIDENTIAL_BLOCKED"

        # 远程登录后凭有效 HttpOnly Cookie 可看公开 /r/{id}，但涉密 /r/{nda_id} 仍 403 CONFIDENTIAL_BLOCKED
        pw = "CookieSharePass2026!"
        app.config.update_secrets({"remote": {"access_password_hash": hash_password(pw)}})
        assert anon.post("/api/auth/login", json={"password": pw}).status_code == 200
        assert anon.get("/r/rpt-pub-share").status_code == 200
        assert anon.get("/r/rpt-nda-share").status_code == 403
        assert anon.get("/r/rpt-nda-share").json()["error"]["code"] == "CONFIDENTIAL_BLOCKED"


def test_confidential_key_and_remote_confidential_forbidden(app):
    with TestClient(create_app(app, background=False), base_url=BASE) as c:
        c.headers["X-Bureau-Token"] = app.config.token

        # 1. 本机直连：自动懒生成 X-Confidential-Key，且绝不下发 /api/session
        conf_key = app.ensure_confidential_key()
        assert len(conf_key) >= 32
        assert conf_key not in c.get("/api/session").text
        assert conf_key not in c.get("/api/settings").text

        # 本机直连：X-Confidential-Key 放行，错误 Key 403，兼容旧 X-Confidential-Access: 1
        assert c.get("/api/v2/confidential/briefings", headers={"X-Confidential-Key": conf_key}).status_code == 200
        assert c.get("/api/v2/confidential/briefings", headers={"X-Confidential-Key": "wrong-key", "X-Confidential-Access": "1"}).status_code == 403
        assert c.get("/api/v2/confidential/briefings", headers={"X-Confidential-Access": "1"}).status_code == 200

        # 2. 存在反代头且默认 allow_confidential_remote=false：无论旧头还是正确 Key 一律 403 REMOTE_CONFIDENTIAL_FORBIDDEN
        r_proxy_legacy = c.get(
            "/api/v2/confidential/briefings",
            headers={"X-Forwarded-For": "203.0.113.5", "X-Confidential-Access": "1"},
        )
        assert r_proxy_legacy.status_code == 403 and r_proxy_legacy.json()["error"]["code"] == "REMOTE_CONFIDENTIAL_FORBIDDEN"

        r_proxy_key = c.get(
            "/api/v2/confidential/briefings",
            headers={"CF-Connecting-IP": "203.0.113.5", "X-Confidential-Key": conf_key},
        )
        assert r_proxy_key.status_code == 403 and r_proxy_key.json()["error"]["code"] == "REMOTE_CONFIDENTIAL_FORBIDDEN"

        # 3. 显式开启 allow_confidential_remote=true 后：旧 X-Confidential-Access: 1 仍 403 REMOTE_CONFIDENTIAL_FORBIDDEN，仅放行正确 X-Confidential-Key
        app.config.update_settings({"remote": {"allow_confidential_remote": True}})
        r_still_blocked = c.get(
            "/api/v2/confidential/briefings",
            headers={"X-Forwarded-For": "203.0.113.5", "X-Confidential-Access": "1"},
        )
        assert r_still_blocked.status_code == 403 and r_still_blocked.json()["error"]["code"] == "REMOTE_CONFIDENTIAL_FORBIDDEN"

        r_allowed = c.get(
            "/api/v2/confidential/briefings",
            headers={"X-Forwarded-For": "203.0.113.5", "X-Confidential-Key": conf_key},
        )
        assert r_allowed.status_code == 200


def test_secrets_protection_no_plaintext_in_settings_yaml(app):
    with TestClient(create_app(app, background=False), base_url=BASE) as c:
        c.headers["X-Bureau-Token"] = app.config.token

        cred_proxy = "http://mockuser:mockpass999@127.0.0.1:7897"
        pan_tok = "pan-mock-token-abcd9876"
        sign_key = "custom-mock-signing-key-123456"
        conf_key = "custom-mock-conf-key-654321"

        r = c.put(
            "/api/settings",
            json={
                "research": {
                    "allow_tun_fake_ip": True,
                    "proxy_url": cred_proxy,
                    "pan_access_token": pan_tok,
                },
                "remote": {
                    "mode": "lan",
                    "public_base_url": "http://192.168.1.50:8765",
                    "access_password": "TestPassword2026!",
                    "share_signing_key": sign_key,
                    "confidential_key": conf_key,
                },
            },
        )
        assert r.status_code == 200, r.text
        resp_text = r.text
        for secret_val in (cred_proxy, "mockpass999", pan_tok, sign_key, conf_key, "TestPassword2026!"):
            assert secret_val not in resp_text, f"API 响应泄漏明文：{secret_val}"

        settings_text = app.paths.settings.read_text(encoding="utf-8")
        for secret_val in (cred_proxy, "mockpass999", pan_tok, sign_key, conf_key, "TestPassword2026!", "access_password_hash"):
            assert secret_val not in settings_text, f"settings.yaml 泄漏明文：{secret_val}"

        sec = yaml.safe_load(app.paths.secrets.read_text(encoding="utf-8"))
        assert sec["research"]["proxy_url"] == cred_proxy
        assert sec["research"]["pan_access_token"] == pan_tok
        assert sec["remote"]["share_signing_key"] == sign_key
        assert sec["remote"]["confidential_key"] == conf_key
        assert sec["remote"]["access_password_hash"].startswith("pbkdf2_sha256$")

        # 掩码回传保持密钥不丢失
        r_echo = c.put("/api/settings", json={"research": {"proxy_url": r.json()["research"]["proxy_url"]}})
        assert r_echo.status_code == 200
        assert app.config.secret("research.proxy_url") == cred_proxy

        # 在任意未注册位置夹带含凭据 URL 或密钥名都会被 400 secret_in_settings 拦截
        r_leak = c.put("/api/settings", json={"app": {"dashboard_url": "http://u:p@example.com"}})
        assert r_leak.status_code == 400 and r_leak.json()["error"]["code"] == "secret_in_settings"

        # delivery 配置读写与非法枚举校验
        r_deliv = c.put(
            "/api/settings",
            json={
                "delivery": {
                    "hide_loopback_links": True,
                    "feishu_doc_fallback": "single",
                    "mobile_html": {"enabled": True, "max_size_kb": 1024},
                    "qq_style": "html_file",
                    "embed_top_netdisk": 12,
                }
            },
        )
        assert r_deliv.status_code == 200
        d = r_deliv.json()["delivery"]
        assert d["qq_style"] == "html_file" and d["embed_top_netdisk"] == 12 and d["mobile_html"]["max_size_kb"] == 1024
        assert c.put("/api/settings", json={"delivery": {"qq_style": "invalid"}}).status_code == 400


def test_non_loopback_peer_ip_blocks_session_token_confidential_and_xff_spoof(app):
    """直接非回环 TCP 对端（192.168.1.99）必须禁吐 token、禁旧涉密头、且不可靠伪造 X-Forwarded-For 绕过登录限流。"""
    pw = "DirectLanPass2026!"
    app.config.update_secrets({"remote": {"access_password_hash": hash_password(pw)}})
    fastapi_app = create_app(app, background=False)

    async def scenario():
        transport = httpx.ASGITransport(app=fastapi_app, client=("192.168.1.99", 54321))
        async with httpx.AsyncClient(transport=transport, base_url=BASE) as ac:
            s = await ac.get("/api/session")
            assert s.status_code == 200
            body = s.json()
            assert body["auth_required"] is True and body["authenticated"] is False and "token" not in body

            # 非回环源携带旧 X-Confidential-Access: 1 一律 403 REMOTE_CONFIDENTIAL_FORBIDDEN
            c_resp = await ac.get(
                "/api/v2/confidential/briefings",
                headers={"X-Bureau-Token": app.config.token, "X-Confidential-Access": "1"},
            )
            assert c_resp.status_code == 403 and c_resp.json()["error"]["code"] == "REMOTE_CONFIDENTIAL_FORBIDDEN"

            # 非回环直连尝试每次伪造不同 X-Forwarded-For 绕过限流 -> 第 6 次仍按真实对端 IP 锁定 429
            for i in range(5):
                r_bad = await ac.post(
                    "/api/auth/login",
                    json={"password": f"bad-attempt-{i}"},
                    headers={"X-Forwarded-For": f"198.51.100.{i + 1}"},
                )
                assert r_bad.status_code == 401
            r_locked = await ac.post(
                "/api/auth/login",
                json={"password": pw},
                headers={"X-Forwarded-For": "198.51.100.250"},
            )
            assert r_locked.status_code == 429 and r_locked.json()["error"]["code"] == "too_many_attempts"

    _run(scenario())


def test_remote_cookie_session_cannot_escalate_confidential_or_downgrade_password(app):
    """Carbon 审计回归：远程 Cookie 会话或带反代头请求严禁通过 PUT /api/settings 开启涉密远程、篡改 confidential_key 或清空口令。"""
    pw = "RemoteAdminPass2026!"
    with TestClient(create_app(app, background=False), base_url=BASE) as local_c:
        local_c.headers["X-Bureau-Token"] = app.config.token
        orig_conf_key = app.ensure_confidential_key()

        # 本机直连也拦截弱 confidential_key 与回环 public_base_url
        r_weak = local_c.put("/api/settings", json={"remote": {"confidential_key": "short-key"}})
        assert r_weak.status_code == 400 and r_weak.json()["error"]["code"] == "weak_secret_key"

        r_loop = local_c.put("/api/settings", json={
            "remote": {"mode": "lan", "public_base_url": "http://127.0.0.1:8765", "access_password": pw}
        })
        assert r_loop.status_code == 400

        r_ok = local_c.put("/api/settings", json={
            "remote": {"mode": "public_tunnel", "public_base_url": "https://intel.example.com", "access_password": pw}
        })
        assert r_ok.status_code == 200

    # 远程端凭口令登录（仅有 HttpOnly Cookie，无 X-Bureau-Token）
    with TestClient(create_app(app, background=False), base_url=BASE) as remote_c:
        proxy_hdr = {"CF-Connecting-IP": "198.51.100.120"}
        assert remote_c.post("/api/auth/login", json={"password": pw}, headers=proxy_hdr).status_code == 200

        # 1. 企图开启 allow_confidential_remote -> 403
        r_esc1 = remote_c.put("/api/settings", json={"remote": {"allow_confidential_remote": True}}, headers=proxy_hdr)
        assert r_esc1.status_code == 403 and r_esc1.json()["error"]["code"] == "REMOTE_CONFIDENTIAL_FORBIDDEN"

        # 2. 企图覆写 confidential_key -> 403（即使不带反代头、纯 TCP 隧道仅凭 Cookie 同样拦截）
        r_esc2 = remote_c.put("/api/settings", json={"remote": {"confidential_key": "attacker-known-key-0123456789"}})
        assert r_esc2.status_code == 403 and r_esc2.json()["error"]["code"] == "REMOTE_CONFIDENTIAL_FORBIDDEN"
        assert app.config.secret("remote.confidential_key") == orig_conf_key

        # 3. 企图清空访问口令 -> 403
        r_down = remote_c.put("/api/settings", json={"remote": {"mode": "local_only", "access_password": None}})
        assert r_down.status_code == 403 and r_down.json()["error"]["code"] == "REMOTE_SECURITY_DOWNGRADE_FORBIDDEN"

        # 4. 非法包含反斜杠或 .. 的 report_id 访问 /r/{id} -> 400（绝不抛 500）
        r_bad_id = remote_c.get("/r/foo%5cbar")
        assert r_bad_id.status_code == 400 and r_bad_id.json()["error"]["code"] == "invalid_report_id"


def test_runner_records_netsafe_blocks_into_run_logs(tmp_path, monkeypatch):
    """Carbon 审计回归：流水线运行期间触发 UnsafeURLError 时必须同步写入 run_logs。"""
    from bureau.pipeline import STAGE_FUNCS
    from bureau.pipeline.runner import RunRequest
    from tests.v2_helpers import make_demo_app

    demo = make_demo_app(tmp_path / "run_netsafe_log")
    orig_collect = STAGE_FUNCS["collect"]

    async def patched_collect(rc):
        with pytest.raises(netsafe.UnsafeURLError):
            await netsafe.check_url("http://127-0-0-1.nip.io:10392/api")
        return await orig_collect(rc)

    monkeypatch.setitem(STAGE_FUNCS, "collect", patched_collect)
    try:
        dto = _run(demo.runner.run(RunRequest(demo=True, dry_run=True)))
        assert dto["status"] == "success"
        logs = demo.store.run_logs(dto["id"])
        assert any(lg["source"] == "NETSAFE" and "127-0-0-1.nip.io" in lg["message"] for lg in logs)
    finally:
        demo.close()

