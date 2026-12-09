"""公开链接解析、本机回环识别、局域网/Tailnet IP 探测与只读报告 HMAC 签名短链。

供通道推送、手机端渲染引擎及远程只读报告路由共用：
- 涉密报告（confidential=True）恒不生成外链（返回 None）。
- 本机模式（remote.mode == "local_only"）且开启 hide_loopback_links 时，零容忍消除 127.0.0.1 / localhost / ::1 死链。
- 远程模式下为公开单篇报告签发有时效、常量时间校验的最小权限只读短链 ``/r/{report_id}?exp=&sig=``。
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import socket
import time
from typing import Any
from urllib.parse import quote, urlsplit

_TUN_FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")
_WSL_DOCKER_NET = ipaddress.ip_network("172.16.0.0/12")
_TAILNET_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_LAN_192_NET = ipaddress.ip_network("192.168.0.0/16")
_LAN_10_NET = ipaddress.ip_network("10.0.0.0/8")

_LOOPBACK_HOSTS = frozenset({"localhost", "0.0.0.0", "::", "::1"})


def _parse_url_hostname(url: str) -> str | None:
    if not isinstance(url, str):
        return None
    raw = url.strip()
    if not raw:
        return None
    target = raw if "://" in raw else f"http://{raw}"
    try:
        parts = urlsplit(target)
    except ValueError:
        return None
    host = (parts.hostname or "").strip().rstrip(".").lower()
    return host or None


def is_loopback_url(url: str) -> bool:
    """识别 127.0.0.1、localhost、::1、0.0.0.0 及 127.x.x.x 等本机回环/未指定地址。"""
    host = _parse_url_hostname(url)
    if not host:
        return False
    if host in _LOOPBACK_HOSTS or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0].strip("[]"))
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_loopback or ip.is_unspecified)


def _is_physical_lan_ipv4(ip_str: str) -> bool:
    """判定是否为物理局域网 IPv4（显式剔除 198.18.0.0/15 TUN 与 172.16.0.0/12 WSL/Docker 及 CGNAT）。"""
    try:
        ip = ipaddress.ip_address(str(ip_str).split("%", 1)[0].strip("[]"))
    except ValueError:
        return False
    if not isinstance(ip, ipaddress.IPv4Address):
        return False
    if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        return False
    if ip in _TUN_FAKE_IP_NET or ip in _WSL_DOCKER_NET or ip in _TAILNET_CGNAT_NET:
        return False
    return ip in _LAN_192_NET or ip in _LAN_10_NET


def _is_tailnet_ipv4(ip_str: str) -> bool:
    """判定是否为 Tailscale CGNAT 网段（100.64.0.0/10）地址。"""
    try:
        ip = ipaddress.ip_address(str(ip_str).split("%", 1)[0].strip("[]"))
    except ValueError:
        return False
    return isinstance(ip, ipaddress.IPv4Address) and ip in _TAILNET_CGNAT_NET


def _udp_probe_source_ip(target_ip: str, port: int = 80) -> str | None:
    """通过无发包 UDP connect 探测系统路由选出的本机源 IP。"""
    sock: socket.socket | None = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.5)
        sock.connect((target_ip, port))
        local_ip = sock.getsockname()[0]
        return str(local_ip) if local_ip else None
    except OSError:
        return None
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def _local_ipv4_candidates() -> list[str]:
    """收集本机网卡 IPv4 候选列表（优先标准库，可选 psutil 补充）。"""
    out: list[str] = []

    def _add(val: str | None) -> None:
        if val and val not in out:
            out.append(val)

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            _add(str(info[4][0]))
    except OSError:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            _add(str(ip))
    except OSError:
        pass
    try:
        import psutil  # type: ignore[import-untyped]

        for addrs in psutil.net_if_addrs().values():
            for addr in addrs:
                if addr.family == socket.AF_INET and addr.address:
                    _add(str(addr.address))
    except Exception:  # noqa: BLE001 — psutil 为可选依赖
        pass
    return out


def detect_lan_ip() -> str | None:
    """UDP 探测物理局域网 IP，显式剔除 198.18.0.0/15 TUN 与 172.16.0.0/12 WSL/Docker。"""
    for target in ("223.5.5.5", "114.114.114.114", "8.8.8.8"):
        ip = _udp_probe_source_ip(target, 80)
        if ip and _is_physical_lan_ipv4(ip):
            return ip
    # TUN 开启时默认路由可能落到虚拟网卡，回退扫描本机网卡地址并优先 192.168.x.x
    candidates = [ip for ip in _local_ipv4_candidates() if _is_physical_lan_ipv4(ip)]
    for ip in candidates:
        if ipaddress.IPv4Address(ip) in _LAN_192_NET:
            return ip
    return candidates[0] if candidates else None


def detect_tailnet_ip() -> str | None:
    """扫描本机 100.64.0.0/10 Tailscale 地址。"""
    for ip in _local_ipv4_candidates():
        if _is_tailnet_ipv4(ip):
            return ip
    # 回退向 Tailscale MagicDNS 地址（100.100.100.100）做零发包 UDP 路由探测
    probed = _udp_probe_source_ip("100.100.100.100", 53)
    if probed and _is_tailnet_ipv4(probed):
        return probed
    return None


def _sign_report_hmac(report_id: str, exp: int, signing_key: str) -> str:
    msg = f"r:{report_id}:{exp}".encode("utf-8")
    return hmac.new(signing_key.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:32]


def build_signed_report_url(base_url: str, report_id: str, signing_key: str, ttl_hours: int = 72) -> str:
    """生成只读报告 HMAC 签名短链：{base}/r/{report_id}?exp={ts}&sig={hmac_sha256_hex[:32]}。"""
    base = str(base_url or "").strip().rstrip("/")
    rid = str(report_id or "").strip()
    key = str(signing_key or "")
    if not base or not rid or not key:
        raise ValueError("base_url、report_id 和 signing_key 均不能为空")
    exp = int(time.time()) + max(0, int(ttl_hours)) * 3600
    sig = _sign_report_hmac(rid, exp, key)
    safe_rid = quote(rid, safe="-_.")
    return f"{base}/r/{safe_rid}?exp={exp}&sig={sig}"


def verify_signed_report_sig(
    report_id: str,
    exp: int,
    sig: str,
    signing_key: str,
    *,
    now: int | None = None,
) -> bool:
    """常量时间校验只读报告 HMAC 签名及过期时间。"""
    rid = str(report_id or "").strip()
    key = str(signing_key or "")
    provided = str(sig or "").strip().lower()
    if not rid or not key or len(provided) != 32:
        return False
    try:
        exp_ts = int(exp)
    except (TypeError, ValueError):
        return False
    if exp_ts <= 0:
        return False
    cur = int(time.time()) if now is None else int(now)
    if cur > exp_ts:
        return False
    expected = _sign_report_hmac(rid, exp_ts, key)
    return hmac.compare_digest(provided, expected)


def _dict_get_path(tree: Any, dotted: str, default: Any = None) -> Any:
    cur = tree
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def _cfg_get(cfg: Any, dotted: str, default: Any = None) -> Any:
    if cfg is None:
        return default
    if hasattr(cfg, "config") and hasattr(cfg.config, "get"):
        return cfg.config.get(dotted, default)
    if hasattr(cfg, "get") and not isinstance(cfg, dict):
        try:
            return cfg.get(dotted, default)
        except TypeError:
            return default
    if isinstance(cfg, dict):
        return _dict_get_path(cfg, dotted, default)
    return default


def _cfg_signing_key(cfg: Any) -> str:
    if cfg is None:
        return ""
    if hasattr(cfg, "ensure_share_signing_key") and callable(cfg.ensure_share_signing_key):
        return str(cfg.ensure_share_signing_key() or "")
    if hasattr(cfg, "config") and hasattr(cfg.config, "secret"):
        return str(cfg.config.secret("remote.share_signing_key", "") or "")
    if hasattr(cfg, "secret") and callable(cfg.secret):
        return str(cfg.secret("remote.share_signing_key", "") or "")
    if isinstance(cfg, dict):
        for path in ("secrets.remote.share_signing_key", "remote.share_signing_key", "share_signing_key"):
            val = _dict_get_path(cfg, path, "")
            if val:
                return str(val)
    return ""


def _is_http_url(url: str) -> bool:
    low = url.strip().lower()
    return low.startswith("http://") or low.startswith("https://")


def resolve_public_url(
    cfg: Any,
    raw_url: str | None = None,
    *,
    report_id: str | None = None,
    confidential: bool = False,
) -> str | None:
    """解析面向手机端的安全公开访问链接。

    - ``confidential=True`` 时恒返回 ``None``。
    - ``remote.mode != "local_only"`` 且存在有效非回环 ``remote.public_base_url``、``report_id``
      及 ``share_link_ttl_hours > 0`` 时，签发 ``/r/{report_id}?exp=&sig=`` 只读短链。
    - ``remote.mode == "local_only"`` 且 ``delivery.hide_loopback_links=True`` 时，对回环 URL 返回 ``None``。
    - 其余情况若 ``raw_url`` 为合法非回环 URL 则原样返回。
    """
    if confidential:
        return None

    remote_mode = str(_cfg_get(cfg, "remote.mode", "local_only") or "local_only").strip().lower()
    hide_loopback = _cfg_get(cfg, "delivery.hide_loopback_links", True)
    hide_loopback = True if hide_loopback is None else bool(hide_loopback)

    if remote_mode != "local_only":
        public_base = str(_cfg_get(cfg, "remote.public_base_url", "") or "").strip().rstrip("/")
        raw_ttl = _cfg_get(cfg, "remote.share_link_ttl_hours", 72)
        try:
            ttl_hours = int(72 if raw_ttl is None else raw_ttl)
        except (TypeError, ValueError):
            ttl_hours = 0
        if public_base and _is_http_url(public_base) and not is_loopback_url(public_base):
            if report_id and ttl_hours > 0:
                signing_key = _cfg_signing_key(cfg)
                if signing_key:
                    return build_signed_report_url(public_base, report_id, signing_key, ttl_hours=ttl_hours)

    raw = str(raw_url or "").strip()
    if not raw or not _is_http_url(raw):
        return None
    if is_loopback_url(raw):
        if hide_loopback:
            return None
        return raw
    return raw


class PublicUrlResolver:
    """面向对象的便捷封装，透传至模块级 resolve_public_url / is_loopback_url。"""

    def __init__(self, cfg: Any) -> None:
        self.cfg = cfg

    def resolve(
        self,
        raw_url: str | None = None,
        *,
        report_id: str | None = None,
        confidential: bool = False,
    ) -> str | None:
        return resolve_public_url(self.cfg, raw_url, report_id=report_id, confidential=confidential)


__all__ = [
    "PublicUrlResolver",
    "build_signed_report_url",
    "detect_lan_ip",
    "detect_tailnet_ip",
    "is_loopback_url",
    "resolve_public_url",
    "verify_signed_report_sig",
]
