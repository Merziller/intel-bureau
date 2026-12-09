"""可选外部网盘工作台四线连接器（默认关闭，100% 开源中性）。

职责与安全铁律：
1. 仅由 Python 后端代调用户显式配置的 `connectors.pan_workbench.base_url`
   （默认 `http://127.0.0.1:43120`，规避浏览器 CSP `default-src 'self'`），
   携带 `Authorization: Bearer <token>` 与 `X-Pan-Token` 认证头（来自 secrets.yaml）。
2. 所有数据外发前必须经 `store.get_exportable_links(...)` 实时 NDA 双闸校验，
   同时硬拦截 `risk_flag == 'blocked'` 与命中高危合规词的条目；
   NDA 拦截项绝不在响应体中暴露原始 URL、标题或提取码。
3. 四线严格分流：
   - 轨 1（6 核心盘：`quark`/`baidu`/`uc`/`xunlei`/`aliyun`/`caiyun`）：
     `POST /api/discover/check-links` → 可选 `POST /api/discover/inspect-share` 抽检防广告壳
     → `POST /api/discover/relay`（`async: true, saveToLibrary: true, cleanAds: true, attachBrandKit: true`），
     并将 `pan_task_id`/`relay_status`/`checked_at` 写回 `extracted_links.external_sync_json` 防重。
     严禁将未换链外部网盘链接直接推送至 `/api/library/import`！
   - 轨 2（7 扩展盘：`123pan`/`lanzou`/`tianyi`/`115`/`guangya`/`wukong`/`pikpak` + `google_drive` + `other_netdisk`）：
     仅走 `POST /api/discover/check-links` 免登录测活并标记 `manual_bundle_candidate`，
     绝不推送 `/api/discover/relay`。
   - 轨 3（搜盘聚合站 `pan_search` & Telegram 频道 `tg_channel`）：
     `pan_search` 调 `POST /api/sources/detect-html`（确认后调 `POST /api/sources`）；
     `tg_channel` 确认后调 `POST /api/sources/telegram/import-channels`（`mode: "merge"`）。
   - 轨 4（绿灯 GitHub 绿色包）：
     生成结构化开源打包清单（含 `来源声明.txt` + Release 直链），供本地合规归档。
"""

from __future__ import annotations

import ipaddress
import json
import re
import socket
from datetime import datetime, timezone
from typing import Any, Iterable
from urllib.parse import urlsplit

import httpx

from bureau.research.links import detect_netdisk_provider, github_repo

DEFAULT_BASE_URL = "http://127.0.0.1:43120"
DEFAULT_TIMEOUT_SEC = 15.0

CORE_PROVIDERS: frozenset[str] = frozenset({
    "quark",
    "baidu",
    "uc",
    "xunlei",
    "aliyun",
    "caiyun",
})

EXTENDED_PROVIDERS: frozenset[str] = frozenset({
    "123pan",
    "lanzou",
    "tianyi",
    "115",
    "guangya",
    "wukong",
    "pikpak",
    "google_drive",
    "other_netdisk",
})

_PROVIDER_ALIASES: dict[str, str] = {
    "quark": "quark",
    "夸克": "quark",
    "夸克网盘": "quark",
    "baidu": "baidu",
    "百度": "baidu",
    "百度网盘": "baidu",
    "uc": "uc",
    "uc网盘": "uc",
    "uc 网盘": "uc",
    "xunlei": "xunlei",
    "迅雷": "xunlei",
    "迅雷云盘": "xunlei",
    "aliyun": "aliyun",
    "alipan": "aliyun",
    "阿里": "aliyun",
    "阿里云盘": "aliyun",
    "caiyun": "caiyun",
    "139": "caiyun",
    "移动": "caiyun",
    "移动云盘": "caiyun",
    "和彩云": "caiyun",
    "123pan": "123pan",
    "123": "123pan",
    "123云盘": "123pan",
    "123 云盘": "123pan",
    "lanzou": "lanzou",
    "蓝奏": "lanzou",
    "蓝奏云": "lanzou",
    "蓝奏云优享": "lanzou",
    "tianyi": "tianyi",
    "189": "tianyi",
    "天翼": "tianyi",
    "天翼云盘": "tianyi",
    "115": "115",
    "115网盘": "115",
    "115 网盘": "115",
    "guangya": "guangya",
    "光鸭": "guangya",
    "光鸭云盘": "guangya",
    "wukong": "wukong",
    "悟空": "wukong",
    "悟空网盘": "wukong",
    "pikpak": "pikpak",
    "google_drive": "google_drive",
    "googledrive": "google_drive",
    "google drive": "google_drive",
    "gdrive": "google_drive",
    "other_netdisk": "other_netdisk",
    "其它网盘": "other_netdisk",
    "其他网盘": "other_netdisk",
}

_COMPLIANCE_BLOCK_RE = re.compile(
    r"(?:破解版|破解补丁|免激活|激活工具|注册机|盗版|盗卖|外挂|木马|后门|黑产|灰产|"
    r"社工库|接码平台|刷单|洗钱|赌博|博彩|钓鱼站点|账号贩卖|违法高危|"
    r"\bcrack\b|\bkeygen\b|\bpirated\b)",
    re.I,
)

_AD_SHELL_NAME_RE = re.compile(
    r"(?:更多资源|关注公众号|加微信|防失联|防走丢|扫码|二维码|免费领|资源群|群公告|"
    r"引流|广告|免责声明|必看|说明\.txt|\.url$|\.lnk$)",
    re.I,
)

_TG_HOST_SET = frozenset({"t.me", "www.t.me", "telegram.me", "www.telegram.me", "telegram.dog"})
_TG_RESERVED_PATHS = frozenset({"joinchat", "addstickers", "addemoji", "proxy", "socks", "iv", "share", "bg", "login", "c"})
_TG_CHANNEL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,63}$")

_FORBIDDEN_ENDPOINTS = frozenset({"/api/library/import"})
_FORBIDDEN_CONNECTOR_PORTS = frozenset({
    21, 22, 23, 25, 53, 110, 135, 139, 143, 445,
    1433, 1521, 3306, 3389, 5432, 6379, 11211, 27017,
})


class ConnectorError(Exception):
    """连接器业务或通信异常。"""

    def __init__(self, status_code: int, code: str, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.code = str(code)
        self.message = str(message)
        self.hint = hint


class ConnectorDisabledError(ConnectorError):
    """连接器未启用（HTTP 400 connector_disabled）。"""

    def __init__(self, message: str = "可选外部网盘连接器尚未启用") -> None:
        super().__init__(
            400,
            "connector_disabled",
            message,
            "请先在「系统设置 → 链接拓展与可选连接器」中开启并保存后再试",
        )


class ConnectorUnavailableError(ConnectorError):
    """连接器远端不可达或返回错误。"""

    def __init__(self, message: str, *, status_code: int = 502, code: str = "connector_unavailable", hint: str | None = None) -> None:
        super().__init__(status_code, code, message, hint)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _as_dict(val: Any) -> dict[str, Any]:
    if isinstance(val, dict):
        return dict(val)
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {}


def _as_list(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return []
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except ValueError:
            pass
        return [x.strip() for x in s.split(",") if x.strip()]
    if isinstance(val, (list, tuple, set)):
        return [str(x).strip() for x in val if str(x).strip()]
    return []


def _is_forbidden_connector_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str.split("%", 1)[0])
    except ValueError:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    # 允许本地回环与局域网/Tailnet 自托管地址，硬拦截云元数据 link-local (169.254.0.0/16, fe80::/10)、0.0.0.0/::、多播与广播
    if ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        return True
    if isinstance(ip, ipaddress.IPv4Address) and str(ip) == "255.255.255.255":
        return True
    return False


def validate_connector_base_url(raw: Any) -> str:
    s = str(raw or "").strip().rstrip("/")
    if not s:
        return DEFAULT_BASE_URL
    if re.search(r"[\s<>\"']", s):
        raise ConnectorError(400, "invalid_connector_url", "连接器 base_url 包含非法空白或特殊字符")
    try:
        parts = urlsplit(s)
        port = parts.port
    except ValueError:
        raise ConnectorError(400, "invalid_connector_url", f"连接器 base_url 格式无效：{s}") from None
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if scheme not in ("http", "https") or not host:
        raise ConnectorError(400, "invalid_connector_url", "连接器 base_url 必须是合法的 http:// 或 https:// 地址")
    if parts.username or parts.password or "@" in (parts.netloc or ""):
        raise ConnectorError(400, "invalid_connector_url", "连接器 base_url 禁止内嵌账号密码（请使用 pan_access_token）")
    if parts.query or parts.fragment:
        raise ConnectorError(400, "invalid_connector_url", "连接器 base_url 禁止包含查询参数或锚点")
    eff_port = port or (443 if scheme == "https" else 80)
    if eff_port in _FORBIDDEN_CONNECTOR_PORTS:
        raise ConnectorError(400, "ssrf_blocked_port", f"连接器 base_url 禁止访问高危非 HTTP 端口：{eff_port}")
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
        is_ip_literal = True
    except ValueError:
        is_ip_literal = False
    if is_ip_literal and _is_forbidden_connector_ip(host):
        raise ConnectorError(
            400,
            "ssrf_blocked_host",
            f"安全铁律拦截非法连接器地址（严禁访问云元数据、未指定或多播地址）：{host}",
        )
    return s


def _normalize_base_url(raw: Any) -> str:
    return validate_connector_base_url(raw)


def _assert_connector_dns_safe(base_url: str) -> None:
    parts = urlsplit(base_url)
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host or host == "localhost":
        return
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
        if _is_forbidden_connector_ip(host):
            raise ConnectorError(400, "ssrf_blocked_host", f"安全铁律拦截非法连接器 IP：{host}")
        return
    except ValueError:
        pass
    port = parts.port or (443 if (parts.scheme or "").lower() == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return
    for info in infos:
        addr = info[4][0] if info and len(info) >= 5 and info[4] else ""
        if addr and _is_forbidden_connector_ip(addr):
            raise ConnectorError(
                400,
                "ssrf_blocked_host",
                f"安全铁律拦截连接器域名 {host} 解析至受禁地址：{addr}",
            )


def resolve_connector_config(cfg: Any) -> dict[str, Any]:
    """统一从 AppContext / ConfigManager / dict 提取 connectors.pan_workbench 配置与密钥。"""
    enabled = False
    base_url_raw: Any = DEFAULT_BASE_URL
    timeout_sec = DEFAULT_TIMEOUT_SEC
    inspect_tree = False
    default_targets: list[str] = []
    token = ""

    cm = getattr(cfg, "config", None) if cfg is not None else None
    source = cm if (cm is not None and hasattr(cm, "get")) else cfg

    if source is not None and hasattr(source, "get") and hasattr(source, "secret"):
        # ConfigManager 实例
        block = source.get("connectors.pan_workbench", {}) or {}
        if isinstance(block, dict):
            enabled = bool(block.get("enabled", False))
            base_url_raw = block.get("base_url") or DEFAULT_BASE_URL
            timeout_sec = float(block.get("timeout_sec") or DEFAULT_TIMEOUT_SEC)
            inspect_tree = bool(block.get("inspect_tree", False))
            default_targets = _as_list(block.get("default_target_providers"))
        token = str(
            source.secret("connectors.pan_workbench.pan_access_token")
            or source.secret("connectors.pan_workbench.access_token")
            or source.secret("research.pan_access_token")
            or ""
        ).strip()
    elif isinstance(source, dict):
        conns = source.get("connectors")
        if isinstance(conns, dict) and isinstance(conns.get("pan_workbench"), dict):
            block = conns["pan_workbench"]
        elif isinstance(source.get("pan_workbench"), dict):
            block = source["pan_workbench"]
        else:
            block = source
        enabled = bool(block.get("enabled", False))
        base_url_raw = block.get("base_url") or DEFAULT_BASE_URL
        timeout_sec = float(block.get("timeout_sec") or DEFAULT_TIMEOUT_SEC)
        inspect_tree = bool(block.get("inspect_tree", False))
        default_targets = _as_list(block.get("default_target_providers"))
        secrets_node = source.get("secrets") if isinstance(source.get("secrets"), dict) else {}
        sec_conns = secrets_node.get("connectors") if isinstance(secrets_node.get("connectors"), dict) else {}
        sec_pw = sec_conns.get("pan_workbench") if isinstance(sec_conns.get("pan_workbench"), dict) else {}
        sec_res = secrets_node.get("research") if isinstance(secrets_node.get("research"), dict) else {}
        token = str(
            sec_pw.get("pan_access_token")
            or sec_pw.get("access_token")
            or sec_res.get("pan_access_token")
            or block.get("pan_access_token")
            or block.get("access_token")
            or source.get("pan_access_token")
            or ""
        ).strip()

    base_url = _normalize_base_url(base_url_raw)
    return {
        "enabled": enabled,
        "base_url": base_url,
        "timeout_sec": max(1.0, min(timeout_sec, 120.0)),
        "inspect_tree": inspect_tree,
        "default_target_providers": default_targets,
        "pan_access_token": token,
    }


def _build_headers(token: str) -> dict[str, str]:
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
        headers["X-Pan-Token"] = token
    return headers


def normalize_provider(raw_provider: Any, url: str = "") -> str | None:
    """将网盘 provider 归一化为标准英文 slug；未知时按 URL 兜底识别。"""
    raw = str(raw_provider or "").strip().lower()
    if raw:
        mapped = _PROVIDER_ALIASES.get(raw)
        if mapped:
            return mapped
        if raw in CORE_PROVIDERS or raw in EXTENDED_PROVIDERS:
            return raw
    if url:
        return detect_netdisk_provider(url)
    return None


def classify_netdisk_track(link: dict[str, Any]) -> tuple[str | None, str | None]:
    """判定网盘链接归属轨道：返回 ('core' | 'extended' | None, provider_slug)。"""
    url = str(link.get("norm_url") or link.get("final_url") or link.get("url") or "").strip()
    prov = normalize_provider(link.get("provider"), url)
    if prov in CORE_PROVIDERS:
        return "core", prov
    if prov in EXTENDED_PROVIDERS:
        return "extended", prov
    if str(link.get("kind") or "").lower() == "netdisk":
        return "extended", prov or "other_netdisk"
    return None, prov


def _has_compliance_violation(link: dict[str, Any]) -> str | None:
    if str(link.get("risk_flag") or "none").strip().lower() == "blocked":
        return "risk_blocked"
    text = " ".join(
        str(link.get(k) or "")
        for k in ("title", "summary_cn", "latest_context")
    )
    if text.strip() and _COMPLIANCE_BLOCK_RE.search(text):
        return "compliance_filtered"
    return None


def _extract_tg_channel(url: str) -> str | None:
    raw = str(url or "").strip()
    if not raw:
        return None
    try:
        parts = urlsplit(raw)
    except ValueError:
        return None
    host = (parts.hostname or "").lower().rstrip(".")
    if host not in _TG_HOST_SET:
        return None
    segs = [s for s in (parts.path or "").split("/") if s]
    if not segs:
        return None
    cand = segs[1] if (segs[0].lower() == "s" and len(segs) >= 2) else segs[0]
    cand = cand.lstrip("@").strip()
    if not cand or cand.startswith("+") or cand.lower() in _TG_RESERVED_PATHS:
        return None
    if not _TG_CHANNEL_RE.match(cand):
        return None
    return cand


def _is_ad_shell_tree(payload: dict[str, Any]) -> bool:
    """检查 /api/discover/inspect-share 顶层目录响应是否为疑似纯广告壳/空目录。"""
    if not isinstance(payload, dict) or not payload.get("ok"):
        return False
    entries = (
        payload.get("entries")
        or payload.get("files")
        or payload.get("items")
        or payload.get("list")
        or (payload.get("data") or {}).get("list")
    )
    if not isinstance(entries, list):
        return False
    if len(entries) == 0:
        return True
    names: list[str] = []
    has_dir = False
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if bool(entry.get("isDir") or entry.get("is_dir") or entry.get("dir") or entry.get("type") == "dir"):
            has_dir = True
        name = str(entry.get("name") or entry.get("fileName") or entry.get("file_name") or "").strip()
        if name:
            names.append(name)
    if has_dir or not names:
        return False
    return all(bool(_AD_SHELL_NAME_RE.search(n)) for n in names)


async def _request_json(
    method: str,
    base_url: str,
    path: str,
    *,
    headers: dict[str, str],
    json_body: dict[str, Any] | None = None,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    http_client: Any = None,
) -> tuple[int, dict[str, Any]]:
    norm_path = "/" + path.lstrip("/")
    if norm_path.rstrip("/") in _FORBIDDEN_ENDPOINTS:
        raise ConnectorError(
            400,
            "forbidden_endpoint",
            f"安全铁律禁止调用未换链直推端点：{norm_path}",
            "核心盘必须经 /api/discover/check-links 与 /api/discover/relay 转存换链",
        )
    safe_base = validate_connector_base_url(base_url)
    owned = http_client is None
    if owned:
        _assert_connector_dns_safe(safe_base)
    url = safe_base.rstrip("/") + norm_path
    client = http_client or httpx.AsyncClient(timeout=timeout_sec, trust_env=False, follow_redirects=False)
    try:
        if method.upper() == "GET":
            resp = await client.get(url, headers=headers)
        else:
            resp = await client.post(url, headers=headers, json=json_body)
    except httpx.HTTPError as exc:
        raise ConnectorUnavailableError(f"无法连接外部网盘工作台（{url}）：{exc}") from exc
    except Exception as exc:  # noqa: BLE001
        raise ConnectorUnavailableError(f"连接外部网盘工作台异常（{url}）：{exc}") from exc
    finally:
        if owned:
            await client.aclose()

    status = int(getattr(resp, "status_code", 0) or 0)
    try:
        data = resp.json()
        if not isinstance(data, dict):
            data = {"raw": data}
    except Exception:  # noqa: BLE001
        text = str(getattr(resp, "text", "") or "")[:300]
        data = {"ok": False, "message": text}
    return status, data


def _update_external_sync(store: Any, link_id: int, patch: dict[str, Any]) -> dict[str, Any]:
    """安全合并写入 extracted_links.external_sync_json['pan_workbench']，不触碰其他字段。"""
    db = getattr(store, "db", None)
    if db is None:
        return {"pan_workbench": dict(patch)}
    with db.tx():
        row = db.query_one("SELECT external_sync_json FROM extracted_links WHERE id=?", (int(link_id),))
        existing = _as_dict(row.get("external_sync_json") if row else None)
        pw = _as_dict(existing.get("pan_workbench"))
        pw.update({k: v for k, v in patch.items() if v is not None})
        existing["pan_workbench"] = pw
        db.execute(
            "UPDATE extracted_links SET external_sync_json=? WHERE id=?",
            (json.dumps(existing, ensure_ascii=False), int(link_id)),
        )
    return existing


def _parse_check_result(raw: dict[str, Any]) -> dict[str, Any]:
    status = str(raw.get("status") or "").strip().lower()
    source_deleted = bool(raw.get("sourceDeleted") or raw.get("source_deleted"))
    alive = raw.get("alive")
    is_void = bool(raw.get("is_void"))
    if source_deleted or is_void or status in ("dead", "deleted", "invalid", "expired") or alive is False:
        norm_status = "dead"
    elif status in ("needs_pwd", "need_pwd", "passcode_required", "pwd_error"):
        norm_status = "needs_pwd"
    elif status in ("alive", "ok", "valid") or alive is True:
        norm_status = "alive"
    else:
        norm_status = "unknown"
    return {
        "check_status": norm_status,
        "source_deleted": source_deleted,
        "message": str(raw.get("message") or raw.get("reason") or "").strip(),
    }


def _match_check_results(
    ordered_links: list[dict[str, Any]],
    results_payload: list[Any],
) -> dict[int, dict[str, Any]]:
    by_url: dict[str, dict[str, Any]] = {}
    for entry in results_payload:
        if not isinstance(entry, dict):
            continue
        u = str(entry.get("url") or entry.get("shareUrl") or entry.get("inputUrl") or "").strip()
        if u and u not in by_url:
            by_url[u] = entry

    mapped: dict[int, dict[str, Any]] = {}
    for idx, link in enumerate(ordered_links):
        lid = int(link["id"])
        u = str(link.get("norm_url") or "").strip()
        raw = by_url.get(u)
        if raw is None and idx < len(results_payload) and isinstance(results_payload[idx], dict):
            raw = results_payload[idx]
        mapped[lid] = _parse_check_result(raw or {})
    return mapped


async def check_health(cfg: Any, http_client: Any = None) -> dict[str, Any]:
    """探测外部网盘工作台 /api/health，返回 `{ enabled, online, version, base_url }`。"""
    conf = resolve_connector_config(cfg)
    base_url = conf["base_url"]
    if not conf["enabled"]:
        return {
            "enabled": False,
            "online": False,
            "version": None,
            "base_url": base_url,
        }

    headers = _build_headers(conf["pan_access_token"])
    try:
        status, data = await _request_json(
            "GET",
            base_url,
            "/api/health",
            headers=headers,
            timeout_sec=min(conf["timeout_sec"], 10.0),
            http_client=http_client,
        )
    except ConnectorError as exc:
        if exc.code in ("invalid_connector_url", "ssrf_blocked_host", "ssrf_blocked_port"):
            raise
        return {
            "enabled": True,
            "online": False,
            "version": None,
            "base_url": base_url,
            "error": exc.message,
            "detail": exc.message,
        }

    online = status == 200 and bool(data.get("ok", True))
    version = str(data.get("version") or "").strip() or None
    out: dict[str, Any] = {
        "enabled": True,
        "online": online,
        "version": version,
        "base_url": base_url,
    }
    if not online:
        err_msg = str(data.get("message") or f"HTTP {status}")
        out["error"] = err_msg
        out["detail"] = err_msg
    return out


async def check_and_relay(
    store: Any,
    cfg: Any,
    *,
    link_ids: Iterable[int],
    target_providers: list[str] | None = None,
    dry_check_only: bool = False,
    inspect_tree: bool | None = None,
    force: bool = False,
    http_client: Any = None,
) -> dict[str, Any]:
    """轨 1（6 核心盘测活→可选抽检→异步转存换链）与轨 2（7 扩展盘仅测活归拼包池）严格分流。"""
    conf = resolve_connector_config(cfg)
    if not conf["enabled"]:
        raise ConnectorDisabledError()

    req_ids = [int(x) for x in dict.fromkeys(link_ids) if int(x) > 0]
    if not req_ids:
        raise ConnectorError(400, "invalid_link_ids", "请至少选择一条待处理的网盘链接")

    # 安全铁律：强制走 store.get_exportable_links 实时 NDA 双闸 + risk_flag != 'blocked'
    exportable_rows = list(store.get_exportable_links(link_ids=req_ids, limit=max(len(req_ids), 50)) or [])
    exportable_by_id = {int(r["id"]): r for r in exportable_rows}

    core_candidates: list[tuple[dict[str, Any], str]] = []
    ext_candidates: list[tuple[dict[str, Any], str]] = []
    skipped_blocked: list[dict[str, Any]] = []

    for lid in req_ids:
        row = exportable_by_id.get(lid)
        if row is None:
            # 严禁泄露涉密或未授权条目的 URL/标题/提取码
            skipped_blocked.append({
                "link_id": lid,
                "reason": "nda_or_unauthorized",
                "detail": "未通过实时 NDA 出口双闸（涉密隔离、未开启出口授权或已封禁）",
            })
            continue

        viol = _has_compliance_violation(row)
        if viol:
            skipped_blocked.append({
                "link_id": lid,
                "reason": viol,
                "detail": "命中风险封禁或合规敏感词，已拦截不推送至外部连接器",
            })
            continue

        track, prov = classify_netdisk_track(row)
        if track is None or prov is None:
            skipped_blocked.append({
                "link_id": lid,
                "reason": "unsupported_kind",
                "detail": f"非网盘链接（kind={row.get('kind') or 'unknown'}），请使用对应轨道处理",
            })
            continue

        if track == "core":
            prev_pw = _as_dict(_as_dict(row.get("external_sync") or row.get("external_sync_json")).get("pan_workbench"))
            if not dry_check_only and not force and str(prev_pw.get("relay_status") or "") in ("queued", "relayed", "completed"):
                skipped_blocked.append({
                    "link_id": lid,
                    "reason": "already_relayed",
                    "detail": f"该链接已同步至外部工作台（task_id={prev_pw.get('pan_task_id') or '-'}），自动跳过防重",
                })
                continue
            core_candidates.append((row, prov))
        else:
            ext_candidates.append((row, prov))

    all_to_check = [row for row, _ in core_candidates] + [row for row, _ in ext_candidates]
    if not all_to_check:
        return {
            "ok": True,
            "dry_check_only": bool(dry_check_only),
            "task_id": None,
            "core_relayed": [],
            "extended_checked": [],
            "skipped_blocked": skipped_blocked,
        }

    headers = _build_headers(conf["pan_access_token"])
    check_payload = {
        "links": [
            {
                "url": str(r.get("norm_url") or ""),
                "passcode": str(r.get("passcode") or ""),
            }
            for r in all_to_check
        ],
        "concurrency": 5,
    }
    status_code, check_resp = await _request_json(
        "POST",
        conf["base_url"],
        "/api/discover/check-links",
        headers=headers,
        json_body=check_payload,
        timeout_sec=conf["timeout_sec"],
        http_client=http_client,
    )
    if status_code >= 400 or check_resp.get("ok") is False:
        raise ConnectorUnavailableError(
            f"外部工作台测活失败（HTTP {status_code}）：{check_resp.get('message') or '未知错误'}",
            status_code=502,
            code="connector_check_failed",
        )

    raw_results = check_resp.get("results") if isinstance(check_resp.get("results"), list) else []
    check_map = _match_check_results(all_to_check, raw_results)
    checked_at = _utc_now_iso()
    do_inspect = conf["inspect_tree"] if inspect_tree is None else bool(inspect_tree)

    # 轨 2（7 扩展盘 + Google Drive）：仅测活标 manual_bundle_candidate，绝不推 /api/discover/relay
    extended_checked: list[dict[str, Any]] = []
    for row, prov in ext_candidates:
        lid = int(row["id"])
        chk = check_map.get(lid, {"check_status": "unknown", "source_deleted": False, "message": ""})
        bundle_role = "dead" if chk["check_status"] == "dead" else "manual_bundle_candidate"
        _update_external_sync(
            store,
            lid,
            {
                "track": "extended_check_only",
                "provider": prov,
                "check_status": chk["check_status"],
                "source_deleted": chk["source_deleted"],
                "bundle_role": bundle_role,
                "checked_at": checked_at,
            },
        )
        extended_checked.append({
            "link_id": lid,
            "title": str(row.get("title") or row.get("norm_url") or ""),
            "url": str(row.get("norm_url") or ""),
            "provider": prov,
            "check_status": chk["check_status"],
            "bundle_role": bundle_role,
            "source_deleted": chk["source_deleted"],
        })

    # 轨 1（6 核心盘）：先剔除死链 + 可选目录树防广告壳抽检
    alive_core: list[tuple[dict[str, Any], str, dict[str, Any]]] = []
    for row, prov in core_candidates:
        lid = int(row["id"])
        chk = check_map.get(lid, {"check_status": "unknown", "source_deleted": False, "message": ""})
        if chk["check_status"] == "dead" or chk["source_deleted"]:
            _update_external_sync(
                store,
                lid,
                {
                    "track": "core_relay",
                    "provider": prov,
                    "check_status": "dead",
                    "source_deleted": chk["source_deleted"],
                    "relay_status": "skipped_dead",
                    "checked_at": checked_at,
                },
            )
            skipped_blocked.append({
                "link_id": lid,
                "reason": "dead_link",
                "detail": chk["message"] or "测活已失效或源分享已删除",
            })
            continue

        if do_inspect and chk["check_status"] == "alive":
            try:
                istatus, iresp = await _request_json(
                    "POST",
                    conf["base_url"],
                    "/api/discover/inspect-share",
                    headers=headers,
                    json_body={
                        "shareUrl": str(row.get("norm_url") or ""),
                        "url": str(row.get("norm_url") or ""),
                        "passcode": str(row.get("passcode") or ""),
                        "provider": prov,
                    },
                    timeout_sec=conf["timeout_sec"],
                    http_client=http_client,
                )
                if istatus == 200 and _is_ad_shell_tree(iresp):
                    _update_external_sync(
                        store,
                        lid,
                        {
                            "track": "core_relay",
                            "provider": prov,
                            "check_status": chk["check_status"],
                            "relay_status": "skipped_ad_shell",
                            "ad_shell_suspected": True,
                            "checked_at": checked_at,
                        },
                    )
                    skipped_blocked.append({
                        "link_id": lid,
                        "reason": "ad_shell_suspected",
                        "detail": "目录树抽检疑似纯广告壳或空目录，已拦截不转存",
                    })
                    continue
            except ConnectorError:
                pass

        alive_core.append((row, prov, chk))

    core_relayed: list[dict[str, Any]] = []
    task_id: str | None = None

    if alive_core and dry_check_only:
        for row, prov, chk in alive_core:
            lid = int(row["id"])
            _update_external_sync(
                store,
                lid,
                {
                    "track": "core_relay",
                    "provider": prov,
                    "check_status": chk["check_status"],
                    "relay_status": "dry_checked",
                    "checked_at": checked_at,
                },
            )
            core_relayed.append({
                "link_id": lid,
                "title": str(row.get("title") or row.get("norm_url") or ""),
                "url": str(row.get("norm_url") or ""),
                "provider": prov,
                "check_status": chk["check_status"],
                "relay_status": "dry_checked",
                "task_id": None,
                "ad_shell_suspected": False,
            })
    elif alive_core:
        eff_targets = [
            p for p in (target_providers if target_providers is not None else conf["default_target_providers"])
            if p in CORE_PROVIDERS
        ]
        relay_items: list[dict[str, Any]] = []
        for row, prov, _chk in alive_core:
            meta = _as_dict(row.get("meta") if row.get("meta") is not None else row.get("meta_json"))
            tracks = _as_list(row.get("biz_tracks"))
            aliases = _as_list(row.get("aliases") or meta.get("aliases"))
            relay_items.append({
                "shareUrl": str(row.get("norm_url") or ""),
                "url": str(row.get("norm_url") or ""),
                "passcode": str(row.get("passcode") or ""),
                "provider": prov,
                "title": str(row.get("title") or row.get("norm_url") or ""),
                "category": str(row.get("category") or (tracks[0] if tracks else "general")),
                "tags": tracks,
                "aliases": aliases,
                "summary": str(row.get("summary_cn") or ""),
                "meta": {
                    "source": "intel_bureau",
                    "link_id": int(row["id"]),
                    "sourceGroup": str(row.get("source_group") or ""),
                },
            })

        relay_body: dict[str, Any] = {
            "async": True,
            "saveToLibrary": True,
            "cleanAds": True,
            "attachBrandKit": True,
            "items": relay_items,
        }
        if eff_targets:
            relay_body["targetProviders"] = eff_targets

        r_status, r_resp = await _request_json(
            "POST",
            conf["base_url"],
            "/api/discover/relay",
            headers=headers,
            json_body=relay_body,
            timeout_sec=conf["timeout_sec"],
            http_client=http_client,
        )
        if r_status >= 400 or r_resp.get("ok") is False:
            raise ConnectorUnavailableError(
                f"外部工作台转存换链提交失败（HTTP {r_status}）：{r_resp.get('message') or '未知错误'}",
                status_code=502,
                code="connector_relay_failed",
            )

        task_obj = r_resp.get("task") if isinstance(r_resp.get("task"), dict) else {}
        raw_tid = task_obj.get("id") or r_resp.get("taskId") or r_resp.get("task_id")
        task_id = str(raw_tid).strip() if raw_tid is not None and str(raw_tid).strip() else None
        relay_state = "queued" if (r_status == 202 or r_resp.get("queued") or task_id) else "relayed"
        relayed_at = _utc_now_iso()

        for row, prov, chk in alive_core:
            lid = int(row["id"])
            _update_external_sync(
                store,
                lid,
                {
                    "track": "core_relay",
                    "provider": prov,
                    "check_status": chk["check_status"],
                    "relay_status": relay_state,
                    "pan_task_id": task_id,
                    "checked_at": checked_at,
                    "relayed_at": relayed_at,
                },
            )
            core_relayed.append({
                "link_id": lid,
                "title": str(row.get("title") or row.get("norm_url") or ""),
                "url": str(row.get("norm_url") or ""),
                "provider": prov,
                "check_status": chk["check_status"],
                "relay_status": relay_state,
                "task_id": task_id,
                "ad_shell_suspected": False,
            })

    return {
        "ok": True,
        "dry_check_only": bool(dry_check_only),
        "task_id": task_id,
        "core_relayed": core_relayed,
        "extended_checked": extended_checked,
        "skipped_blocked": skipped_blocked,
    }


async def import_sources(
    store: Any,
    cfg: Any,
    *,
    link_ids: Iterable[int],
    confirm_register: bool = False,
    http_client: Any = None,
) -> dict[str, Any]:
    """轨 3：将已授权公开的搜盘聚合站（pan_search）与 Telegram 频道（tg_channel）导入外部工作台。

    - confirm_register=False：仅对 pan_search 调 POST /api/sources/detect-html 探测预览，
      并对 tg_channel 解析频道名做预览，不写入外部工作台配置；
    - confirm_register=True：探测通过的 pan_search 调 POST /api/sources 注册，
      tg_channel 合并去重后调 POST /api/sources/telegram/import-channels（mode='merge'）。
    """
    conf = resolve_connector_config(cfg)
    if not conf["enabled"]:
        raise ConnectorDisabledError()

    req_ids = [int(x) for x in dict.fromkeys(link_ids) if int(x) > 0]
    if not req_ids:
        raise ConnectorError(400, "invalid_link_ids", "请至少选择一条待扩源的搜盘站或 Telegram 频道链接")

    exportable_rows = list(store.get_exportable_links(link_ids=req_ids, limit=max(len(req_ids), 50)) or [])
    exportable_by_id = {int(r["id"]): r for r in exportable_rows}

    pan_search_rows: list[dict[str, Any]] = []
    tg_rows: list[tuple[dict[str, Any], str]] = []
    skipped_blocked: list[dict[str, Any]] = []

    for lid in req_ids:
        row = exportable_by_id.get(lid)
        if row is None:
            skipped_blocked.append({
                "link_id": lid,
                "reason": "nda_or_unauthorized",
                "detail": "未通过实时 NDA 出口双闸（涉密隔离或未开启出口授权）",
            })
            continue

        viol = _has_compliance_violation(row)
        if viol:
            skipped_blocked.append({
                "link_id": lid,
                "reason": viol,
                "detail": "命中风险封禁或合规敏感词，已拦截不扩源",
            })
            continue

        kind = str(row.get("kind") or "").strip().lower()
        url = str(row.get("norm_url") or "").strip()
        if kind == "pan_search":
            pan_search_rows.append(row)
        elif kind == "tg_channel" or _extract_tg_channel(url):
            ch = _extract_tg_channel(url)
            if not ch:
                skipped_blocked.append({
                    "link_id": lid,
                    "reason": "invalid_tg_channel",
                    "detail": "未能解析出有效的公开 Telegram 频道标识（忽略私密邀请链或非频道链接）",
                })
                continue
            tg_rows.append((row, ch))
        else:
            skipped_blocked.append({
                "link_id": lid,
                "reason": "unsupported_kind",
                "detail": f"仅支持搜盘聚合站（pan_search）与 Telegram 频道（tg_channel），收到：{kind or 'unknown'}",
            })

    headers = _build_headers(conf["pan_access_token"])
    pan_search_results: list[dict[str, Any]] = []
    now_ts = _utc_now_iso()

    for row in pan_search_rows:
        lid = int(row["id"])
        url = str(row.get("norm_url") or "").strip()
        title = str(row.get("title") or row.get("host") or url)
        d_status, d_resp = await _request_json(
            "POST",
            conf["base_url"],
            "/api/sources/detect-html",
            headers=headers,
            json_body={"url": url},
            timeout_sec=conf["timeout_sec"],
            http_client=http_client,
        )
        detected_ok = d_status < 400 and bool(d_resp.get("ok"))
        suggested = d_resp.get("source") or d_resp.get("suggestedSource") or d_resp.get("config") or {}
        if not isinstance(suggested, dict):
            suggested = {}
        search_tpl = str(
            suggested.get("searchUrlTemplate")
            or d_resp.get("searchUrlTemplate")
            or d_resp.get("template")
            or url
        ).strip()
        source_name = str(
            suggested.get("name")
            or d_resp.get("siteName")
            or d_resp.get("siteTitle")
            or d_resp.get("name")
            or title
        ).strip()
        preview_items = (
            d_resp.get("samples")
            or d_resp.get("preview")
            or d_resp.get("sampleResults")
            or d_resp.get("items")
            or []
        )
        raw_preview_cnt = d_resp.get("sampleCount") if d_resp.get("sampleCount") is not None else d_resp.get("count")
        preview_count = len(preview_items) if isinstance(preview_items, list) and preview_items else int(raw_preview_cnt or 0)

        registered = False
        source_id: str | None = None
        msg = str(d_resp.get("message") or ("探测成功，可确认注册为搜盘源" if detected_ok else "网页结构探测未通过"))

        if confirm_register and detected_ok:
            raw_type = str(suggested.get("type") or "custom_html").strip().lower().replace("-", "_")
            create_payload: dict[str, Any] = {
                **suggested,
                "name": source_name,
                "type": raw_type or "custom_html",
                "baseUrl": str(suggested.get("baseUrl") or d_resp.get("siteUrl") or url),
                "searchUrlTemplate": search_tpl,
                "enabled": True,
            }
            for opt_key in ("siteUrl", "charset", "queryEncoding", "followDetailPages"):
                if opt_key not in create_payload and d_resp.get(opt_key) is not None:
                    create_payload[opt_key] = d_resp[opt_key]
            c_status, c_resp = await _request_json(
                "POST",
                conf["base_url"],
                "/api/sources",
                headers=headers,
                json_body=create_payload,
                timeout_sec=conf["timeout_sec"],
                http_client=http_client,
            )
            if c_status < 400 and c_resp.get("ok") is not False:
                registered = True
                src_obj = c_resp.get("source") if isinstance(c_resp.get("source"), dict) else {}
                raw_sid = src_obj.get("id") or c_resp.get("id")
                source_id = str(raw_sid).strip() if raw_sid is not None and str(raw_sid).strip() else None
                msg = str(c_resp.get("message") or "已成功注册为外部搜盘源")
                _update_external_sync(
                    store,
                    lid,
                    {
                        "track": "source_import",
                        "source_kind": "pan_search",
                        "registered": True,
                        "source_id": source_id,
                        "synced_at": now_ts,
                    },
                )
            else:
                msg = str(c_resp.get("message") or f"注册搜盘源失败（HTTP {c_status}）")

        pan_search_results.append({
            "link_id": lid,
            "title": title,
            "url": url,
            "detected_ok": detected_ok,
            "source_name": source_name,
            "search_url_template": search_tpl,
            "preview_count": preview_count,
            "registered": registered,
            "source_id": source_id,
            "message": msg,
        })

    # Telegram 频道汇总去重导入
    unique_channels: list[str] = []
    seen_ch: set[str] = set()
    for _row, ch in tg_rows:
        low = ch.lower()
        if low not in seen_ch:
            seen_ch.add(low)
            unique_channels.append(ch)

    tg_executed = False
    tg_imported_count = 0
    tg_skipped_count = 0
    tg_msg = "已解析频道列表，确认后将按 merge 模式导入"

    if confirm_register and unique_channels:
        t_status, t_resp = await _request_json(
            "POST",
            conf["base_url"],
            "/api/sources/telegram/import-channels",
            headers=headers,
            json_body={"channels": unique_channels, "mode": "merge"},
            timeout_sec=conf["timeout_sec"],
            http_client=http_client,
        )
        if t_status >= 400 or t_resp.get("ok") is False:
            raise ConnectorUnavailableError(
                f"Telegram 频道导入失败（HTTP {t_status}）：{t_resp.get('message') or '未知错误'}",
                status_code=502,
                code="connector_tg_import_failed",
            )
        tg_executed = True
        raw_tg_added = (
            t_resp.get("addedCount")
            if t_resp.get("addedCount") is not None
            else t_resp.get("added")
            if t_resp.get("added") is not None
            else t_resp.get("importedCount")
            if t_resp.get("importedCount") is not None
            else t_resp.get("imported")
        )
        tg_imported_count = int(raw_tg_added if raw_tg_added is not None else len(unique_channels))
        raw_tg_skipped = t_resp.get("skipped") if t_resp.get("skipped") is not None else t_resp.get("existing")
        if raw_tg_skipped is None and t_resp.get("importedCount") is not None and t_resp.get("addedCount") is not None:
            tg_skipped_count = max(0, int(t_resp["importedCount"]) - int(t_resp["addedCount"]))
        else:
            tg_skipped_count = int(raw_tg_skipped or 0)
        tg_msg = str(t_resp.get("message") or f"已按 merge 模式导入 {len(unique_channels)} 个频道")
        for row, ch in tg_rows:
            _update_external_sync(
                store,
                int(row["id"]),
                {
                    "track": "source_import",
                    "source_kind": "tg_channel",
                    "channel": ch,
                    "imported": True,
                    "mode": "merge",
                    "synced_at": now_ts,
                },
            )

    tg_channel_results = [
        {
            "link_id": int(row["id"]),
            "title": str(row.get("title") or f"t.me/{ch}"),
            "url": str(row.get("norm_url") or ""),
            "channel": ch,
            "imported": tg_executed,
            "mode": "merge",
            "message": tg_msg,
        }
        for row, ch in tg_rows
    ]

    return {
        "ok": True,
        "confirm_register": bool(confirm_register),
        "pan_search": pan_search_results,
        "tg_channels": tg_channel_results,
        "tg_import_summary": {
            "channels": unique_channels,
            "mode": "merge",
            "executed": tg_executed,
            "imported_count": tg_imported_count,
            "skipped_count": tg_skipped_count,
        },
        "skipped_blocked": skipped_blocked,
    }


def build_fallback_license_notice(link: dict[str, Any]) -> str:
    """生成开源合规 `来源声明.txt`（若 bureau.research.link_enricher 存在则优先调用其实现）。"""
    try:
        from bureau.research import link_enricher  # type: ignore[import-not-found]

        fn = getattr(link_enricher, "build_license_notice_txt", None)
        if callable(fn):
            res = fn(link)
            if isinstance(res, str) and res.strip():
                return res
    except ImportError:
        pass

    url = str(link.get("final_url") or link.get("norm_url") or "").strip()
    meta = _as_dict(link.get("meta") if link.get("meta") is not None else link.get("meta_json"))
    parsed = github_repo(url) if url else None
    owner = str(meta.get("owner") or (parsed[0] if parsed else "") or "原项目作者").strip()
    repo_name = str(meta.get("full_name") or (f"{parsed[0]}/{parsed[1]}" if parsed else "") or link.get("title") or url).strip()
    spdx = str(link.get("license_spdx") or meta.get("license") or "待核验（请查阅原仓 LICENSE 文件）").strip()
    grade = str(link.get("license_grade") or "unknown").strip().lower()
    warnings = _as_list(meta.get("readme_warnings") or meta.get("warnings"))

    lines = [
        "================ 开源项目来源与合规声明 ================",
        f"项目名称：{repo_name}",
        f"原作者 / 组织：{owner}",
        f"原始仓库地址：{url}",
        f"开源协议（SPDX）：{spdx}",
        f"版权合规分级：{grade}",
        "",
        "【非官方声明与商标免责】",
        "1. 本资源包系基于公开开源仓库进行的开源代整理与便携归档，并非原项目官方出品，与原作者及项目组织无从属或背书关系。",
        "2. 项目源代码、二进制发行包及商标权均归原仓库作者及相关权利人所有。",
        "3. 二次使用、修改或分发时，必须完整保留原作者版权声明、原始仓库链接与对应 LICENSE 协议全文。",
    ]
    if grade == "yellow":
        lines.extend([
            "",
            "【强传染性协议（Copyleft）特别提示】",
            "- 本项目采用 GPL / AGPL / LGPL / MPL / EPL 类开源协议，严禁闭源打包收费分发；若对外分发二进制或修改版，必须同步公开对应完整源代码与修改说明。",
        ])
    elif grade == "red":
        lines.extend([
            "",
            "【红灯高风险提示】",
            "- 本项目协议限制商业用途或未明确授予开源许可，严禁任何形式的打包分发或商业变现，请仅作个人学习参考。",
        ])
    if warnings:
        lines.extend(["", "【README 隐雷与使用提醒】"])
        for w in warnings:
            lines.append(f"- {w}")
    lines.append("========================================================")
    return "\n".join(lines) + "\n"


def build_github_bundle_manifest(
    store: Any,
    *,
    link_ids: Iterable[int] | None = None,
    allow_review: bool = False,
) -> dict[str, Any]:
    """轨 4：为已通过 NDA 实时双闸的绿灯 GitHub 项目生成结构化开源打包清单（含 来源声明.txt + Release 直链）。"""
    rows = list(
        store.get_exportable_links(
            link_ids=list(link_ids) if link_ids is not None else None,
            kind="github",
            limit=200,
        )
        or []
    )
    allowed_fits = {"green", "review"} if allow_review else {"green"}
    items: list[dict[str, Any]] = []
    skipped_non_green: list[dict[str, Any]] = []

    for row in rows:
        lid = int(row["id"])
        grade = str(row.get("license_grade") or "unknown").strip().lower()
        fit = str(row.get("commercial_fit") or "unknown").strip().lower()
        viol = _has_compliance_violation(row)
        if viol or grade != "green" or fit not in allowed_fits:
            skipped_non_green.append({
                "link_id": lid,
                "title": str(row.get("title") or ""),
                "license_grade": grade,
                "commercial_fit": fit,
                "reason": viol or f"license_grade={grade}, commercial_fit={fit}",
            })
            continue

        meta = _as_dict(row.get("meta") if row.get("meta") is not None else row.get("meta_json"))
        url = str(row.get("final_url") or row.get("norm_url") or "").strip()
        release_info = meta.get("latest_release") if isinstance(meta.get("latest_release"), dict) else {}
        assets = (
            release_info.get("assets")
            if isinstance(release_info.get("assets"), list)
            else meta.get("release_assets")
            if isinstance(meta.get("release_assets"), list)
            else (meta.get("win_assets") or [])
        )
        win_assets = [
            a for a in assets
            if isinstance(a, dict) and str(a.get("download_url") or a.get("browser_download_url") or "").startswith(("http://", "https://"))
        ]
        rel_tag = str(
            release_info.get("tag_name")
            or meta.get("release_tag")
            or meta.get("latest_release_tag")
            or ""
        )
        rel_url = str(
            release_info.get("html_url")
            or meta.get("release_url")
            or meta.get("latest_release_url")
            or (f"{url.rstrip('/')}/releases/tag/{rel_tag}" if url and rel_tag else "")
        )
        items.append({
            "link_id": lid,
            "title": str(row.get("title") or url),
            "repo_url": url,
            "license_spdx": str(row.get("license_spdx") or meta.get("license") or ""),
            "license_grade": grade,
            "commercial_fit": fit,
            "release_readiness": str(row.get("release_readiness") or "unknown"),
            "release_tag": rel_tag,
            "release_url": rel_url,
            "release_assets": win_assets,
            "warnings": _as_list(meta.get("readme_warnings") or meta.get("warnings")),
            "notice_filename": "来源声明.txt",
            "notice_content": build_fallback_license_notice(row),
        })

    return {
        "ok": True,
        "schema": "intel-bureau-github-bundle/v1",
        "generated_at": _utc_now_iso(),
        "count": len(items),
        "items": items,
        "skipped_non_green": skipped_non_green,
    }


__all__ = [
    "CORE_PROVIDERS",
    "DEFAULT_BASE_URL",
    "EXTENDED_PROVIDERS",
    "ConnectorDisabledError",
    "ConnectorError",
    "ConnectorUnavailableError",
    "build_fallback_license_notice",
    "build_github_bundle_manifest",
    "check_and_relay",
    "check_health",
    "classify_netdisk_track",
    "import_sources",
    "normalize_provider",
    "resolve_connector_config",
    "validate_connector_base_url",
]
