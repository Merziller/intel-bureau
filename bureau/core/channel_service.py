"""推送通道服务：通道类型、配置拆分（非密钥进数据库，密钥进 secrets.yaml）、构造与投递。"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import secrets as _secrets
from typing import Any
from urllib.parse import urlsplit

from bureau.channels import CHANNEL_REGISTRY, ChannelUnavailable, load_channel_class
from bureau.channels.base import Channel, ChannelContext
from bureau.contracts import DeliveryResult, ReportPayload
from bureau.core.constants import CHANNEL_FALLBACK_LABELS
from bureau.core.dto import channel_dto
from bureau.core.security import is_unchanged_secret, mask_secret

log = logging.getLogger("bureau.channels")
_SECRET_HINTS = ("token", "secret", "key", "password", "passwd", "webhook", "sendkey", "spt")
CONFIDENTIAL_BLOCK_MSG = "涉密签约群报告严禁外发，仅允许本地归档"

_LOOPBACK_URL_RE = re.compile(
    r"https?://(?:127\.\d{1,3}\.\d{1,3}\.\d{1,3}|localhost|\[::1\]|0\.0\.0\.0)(?::\d+)?(?:/[^\s)\"'>\]]*)?",
    re.IGNORECASE,
)
_LOOPBACK_MD_LINK_RE = re.compile(
    r"\[[^\]\n]*\]\(\s*https?://(?:127\.\d{1,3}\.\d{1,3}\.\d{1,3}|localhost|\[::1\]|0\.0\.0\.0)(?::\d+)?(?:/[^\s)]*)?\s*\)",
    re.IGNORECASE,
)
_LOOPBACK_HTML_LINK_RE = re.compile(
    r"<a\b[^>]*href=[\"']\s*https?://(?:127\.\d{1,3}\.\d{1,3}\.\d{1,3}|localhost|\[::1\]|0\.0\.0\.0)(?::\d+)?[^\"']*[\"'][^>]*>.*?</a>",
    re.IGNORECASE | re.DOTALL,
)
_LOOPBACK_DEAD_LINE_RE = re.compile(
    r"^\s*(?:👉\s*)?(?:今日风向标直达|知识库目录|完整报告|在工作台查看)[^\n]*https?://(?:127\.\d{1,3}\.\d{1,3}\.\d{1,3}|localhost|\[::1\]|0\.0\.0\.0)[^\n]*$",
    re.IGNORECASE | re.MULTILINE,
)


def is_confidential_report(report: Any) -> bool:
    """判断报告是否属于涉密签约群内参（支持 ReportPayload / dict / SimpleNamespace）。"""
    if report is None:
        return False

    def _truthy(val: Any) -> bool:
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return val != 0
        if isinstance(val, str):
            return val.strip().lower() in ("1", "true", "yes", "on")
        return bool(val)

    if isinstance(report, dict):
        if _truthy(report.get("confidential")):
            return True
        rid = str(report.get("report_id") or report.get("id") or "")
        stats = report.get("stats")
        v2 = report.get("v2_data")
        sections = report.get("sections")
    else:
        if _truthy(getattr(report, "confidential", False)):
            return True
        rid = str(getattr(report, "report_id", "") or getattr(report, "id", "") or "")
        stats = getattr(report, "stats", None)
        v2 = getattr(report, "v2_data", None)
        sections = getattr(report, "sections", None)

    if rid.lower().endswith("-nda"):
        return True
    if isinstance(stats, dict) and _truthy(stats.get("confidential")):
        return True
    if isinstance(v2, dict) and _truthy(v2.get("confidential")):
        return True
    if isinstance(sections, dict) and _truthy(sections.get("__confidential__")):
        return True
    return False


def safe_is_loopback_url(url: str | None) -> bool:
    """判断 URL 是否为回环/本机不可远程访问地址（优先调用 bureau.core.public_url.is_loopback_url）。"""
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        from bureau.core.public_url import is_loopback_url

        return bool(is_loopback_url(raw))
    except ImportError:
        pass
    try:
        host = (urlsplit(raw).hostname or "").strip().lower().strip("[]")
    except ValueError:
        return False
    if not host:
        return False
    if host in ("localhost", "localhost.localdomain", "0.0.0.0", "::1", "::"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_unspecified
    except ValueError:
        return False


def safe_http_url(url: str | None, *, hide_loopback: bool = True) -> str | None:
    """校验并返回合法 http(s) URL；开启 hide_loopback 时屏蔽回环地址。"""
    raw = str(url or "").strip()
    if not raw or not raw.lower().startswith(("http://", "https://")):
        return None
    if hide_loopback and safe_is_loopback_url(raw):
        return None
    return raw


def _dotted_get(obj: Any, dotted: str) -> Any:
    cur = obj
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def delivery_cfg(ctx: Any, key: str, default: Any = None) -> Any:
    """读取通道级或全局 delivery.* 配置（通道级优先，缺省回退 app.config delivery.* 与默认值）。"""
    settings = getattr(ctx, "settings", None) or {}
    if isinstance(settings, dict):
        if key in settings and settings[key] is not None:
            return settings[key]
        nested = _dotted_get(settings, key)
        if nested is not None:
            return nested
        in_delivery = _dotted_get(settings, f"delivery.{key}")
        if in_delivery is not None:
            return in_delivery
    app_cfg = getattr(ctx, "app_config", None)
    if app_cfg is not None:
        if isinstance(app_cfg, dict):
            val = _dotted_get(app_cfg, f"delivery.{key}")
            if val is not None:
                return val
        else:
            getter = getattr(app_cfg, "get", None)
            if callable(getter):
                val = getter(f"delivery.{key}", None)
                if val is not None:
                    return val
    return default


def resolve_channel_urls(ctx: Any, report: Any) -> dict[str, str | None]:
    """解析通道外发可用的合法外部链接（doc_url / wiki_url / remote_url / best_url），绝不泄回环死链。"""
    if is_confidential_report(report):
        return {"doc_url": None, "wiki_url": None, "remote_url": None, "best_url": None}
    hide_loopback = bool(delivery_cfg(ctx, "hide_loopback_links", True))
    links = getattr(report, "doc_links", None) or {}
    if not isinstance(links, dict):
        links = {}
    doc_raw = links.get("feishu_doc") or next((v for k, v in links.items() if k != "feishu_wiki" and v), None)
    wiki_raw = links.get("feishu_wiki")
    doc_url = safe_http_url(str(doc_raw) if doc_raw else None, hide_loopback=hide_loopback)
    wiki_url = safe_http_url(str(wiki_raw) if wiki_raw else None, hide_loopback=hide_loopback)

    raw_dash = getattr(report, "dashboard_url", None)
    report_id = getattr(report, "report_id", None)
    cfg = getattr(ctx, "app", None) or getattr(ctx, "app_config", None) or getattr(ctx, "settings", None)
    remote_url: str | None = None
    try:
        from bureau.core.public_url import resolve_public_url

        resolved = resolve_public_url(cfg, raw_url=raw_dash, report_id=report_id, confidential=False)
        remote_url = safe_http_url(resolved, hide_loopback=hide_loopback)
    except ImportError:
        remote_url = safe_http_url(raw_dash, hide_loopback=hide_loopback)
    except Exception:                                                 # noqa: BLE001
        remote_url = safe_http_url(raw_dash, hide_loopback=hide_loopback)

    best_url = doc_url or wiki_url or remote_url
    return {"doc_url": doc_url, "wiki_url": wiki_url, "remote_url": remote_url, "best_url": best_url}


def sanitize_no_loopback(text: str, *, hide_loopback: bool = True) -> str:
    """清理文本/HTML 中残留的 127.0.0.1 / localhost / ::1 / 0.0.0.0 回环死链。"""
    if not text or not hide_loopback:
        return text or ""
    if not _LOOPBACK_URL_RE.search(text):
        return text
    out = _LOOPBACK_DEAD_LINE_RE.sub("", text)
    out = _LOOPBACK_MD_LINK_RE.sub("", out)
    out = _LOOPBACK_HTML_LINK_RE.sub("", out)
    out = _LOOPBACK_URL_RE.sub("", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


def compute_channel_timeout(channel: Any, payload: Any, *, timeout: float | None = None) -> float:
    """文档类通道（is_document=True）按专题篇数动态放宽超时至 180~600 秒。"""
    is_doc = bool(getattr(channel, "is_document", False)) or getattr(channel, "kind", "") == "feishu_doc"
    if is_doc and (timeout is None or timeout == 120.0):
        articles = getattr(payload, "articles", None) or []
        return min(600.0, max(180.0, 60.0 + len(articles) * 10.0))
    return 120.0 if timeout is None else float(timeout)


def kind_info(kind: str) -> dict[str, Any]:
    label, plabel = CHANNEL_FALLBACK_LABELS.get(kind, (kind, "其他"))
    try:
        cls = load_channel_class(kind)
        return {"kind": kind, "label": getattr(cls, "label", label), "platform_label": getattr(cls, "platform_label", plabel),
                "config_schema": [f.model_dump(exclude_none=True) for f in cls.config_schema()], "available": True}
    except ChannelUnavailable as exc:
        return {"kind": kind, "label": f"{label}（未实现）", "platform_label": plabel, "config_schema": [],
                "available": False, "detail": str(exc)}
    except Exception as exc:                                          # noqa: BLE001
        log.warning("加载通道 %s 出错：%s", kind, exc)
        return {"kind": kind, "label": f"{label}（加载失败）", "platform_label": plabel, "config_schema": [],
                "available": False, "detail": f"通道 {kind} 加载失败：{exc}"}


def list_kinds() -> list[dict[str, Any]]:
    return [kind_info(k) for k in CHANNEL_REGISTRY]


def _types(kind: str) -> dict[str, str]:
    try:
        return {f.key: f.type for f in load_channel_class(kind).config_schema()}
    except Exception:                                                 # noqa: BLE001
        return {}


def split_config(kind: str, config: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    types = _types(kind)
    settings, secrets = {}, {}
    for k, v in (config or {}).items():
        t = types.get(k) or ("secret" if any(h in k.lower() for h in _SECRET_HINTS) else "text")
        if t == "secret":
            secrets[k] = v
        else:
            settings[k] = v
    return settings, secrets


def masked_config(app: Any, ch: dict[str, Any]) -> dict[str, Any]:
    cfg = dict(ch.get("config") or {})
    for k, v in (app.config.secret(f"channels.{ch['id']}", {}) or {}).items():
        cfg[k] = mask_secret(v)
    return cfg


def to_dto(app: Any, ch: dict[str, Any]) -> dict[str, Any]:
    info = kind_info(ch["kind"])
    return channel_dto(ch, masked_config(app, ch), available=info["available"], label=info["label"])


def build_channel(app: Any, ch: dict[str, Any]) -> Channel:
    cls = load_channel_class(ch["kind"])
    ctx = ChannelContext(channel_id=ch["id"], name=ch["name"], settings=dict(ch.get("config") or {}),
                         secrets=dict(app.config.secret(f"channels.{ch['id']}", {}) or {}),
                         data_dir=app.paths.data, tz=app.tz, logger=logging.getLogger(f"bureau.channel.{ch['kind']}"))
    ctx.app_config = app.config                                       # type: ignore[attr-defined]
    ctx.app = app                                                     # type: ignore[attr-defined]
    return cls(ctx)


async def send_via(app: Any, ch: dict[str, Any], payload: ReportPayload, *, test: bool = False,
                   timeout: float | None = None) -> DeliveryResult:
    """投递到单个通道，不抛异常。"""
    if not test and payload is not None and is_confidential_report(payload) and ch.get("kind") != "local_archive":
        return DeliveryResult(ok=False, channel_id=ch["id"], kind=ch["kind"], detail=CONFIDENTIAL_BLOCK_MSG)
    try:
        channel = build_channel(app, ch)
    except ChannelUnavailable as exc:
        return DeliveryResult(ok=False, channel_id=ch["id"], kind=ch["kind"], detail=f"通道未实现：{exc}")
    except Exception as exc:                                          # noqa: BLE001
        return DeliveryResult(ok=False, channel_id=ch["id"], kind=ch["kind"], detail=f"通道加载失败：{exc}")
    effective_timeout = compute_channel_timeout(channel, payload, timeout=timeout)
    try:
        errors = channel.validate()
        if errors:
            return channel.result(False, "配置不完整：" + "；".join(errors))
        coro = channel.test() if test else channel.send(payload)
        return await asyncio.wait_for(coro, effective_timeout)
    except asyncio.TimeoutError:
        return channel.result(False, f"投递超时（{effective_timeout:.0f} 秒）", retryable=True)
    except Exception as exc:                                          # noqa: BLE001
        log.warning("通道 %s 投递异常：%s", ch["id"], exc)
        return channel.result(False, f"投递出错：{exc}")
    finally:
        try:
            await channel.aclose()
        except Exception:                                             # noqa: BLE001
            pass


def create_channel_record(app: Any, kind: str, name: str, enabled: bool, config: dict[str, Any]) -> dict[str, Any]:
    if kind not in CHANNEL_REGISTRY:
        raise ValueError(f"未知的通道类型：{kind}")
    cid = f"ch_{_secrets.token_hex(4)}"
    settings, secrets = split_config(kind, config)
    ch = app.store.create_channel(cid, kind, name or kind_info(kind)["label"], enabled, settings)
    secrets = {k: v for k, v in secrets.items() if not is_unchanged_secret(v)}
    if secrets:
        app.config.update_secrets({"channels": {cid: secrets}})
    return ch


def update_channel_record(app: Any, ch: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    cfg = None
    if isinstance(body.get("config"), dict):
        settings, secrets = split_config(ch["kind"], body["config"])
        cfg = {**(ch.get("config") or {}), **settings}
        secrets = {k: v for k, v in secrets.items() if not is_unchanged_secret(v)}
        if secrets:
            app.config.update_secrets({"channels": {ch["id"]: secrets}})
    out = app.store.update_channel(ch["id"], name=body.get("name"), enabled=body.get("enabled"), config=cfg)
    return out or ch


def delete_channel_record(app: Any, cid: str) -> bool:
    ok = app.store.delete_channel(cid)
    app.config.delete_secret(f"channels.{cid}")
    return ok
