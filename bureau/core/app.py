"""应用上下文：把配置、数据库、事件总线、流水线和调度器组装在一起。API 与命令行共用。"""

from __future__ import annotations

import logging
import secrets as _secrets
from datetime import datetime
from typing import Any

from bureau import __version__
from bureau.core.bus import EventBus
from bureau.core.config import ConfigManager
from bureau.core.db import Database
from bureau.core.logging import setup_logging
from bureau.core.nlp import NLP_INSTANCE
from bureau.core.paths import Paths, resolve_paths
from bureau.core.store import Store
from bureau.core.timeutil import now, parse_iso

log = logging.getLogger("bureau.app")

LOCAL_ARCHIVE_ID = "ch_local_archive"
MORNING_SCHEDULE_ID = "sch_morning"


class AppContext:
    version = __version__

    def __init__(self, paths: Paths | None = None, *, port: int | None = None, console_log: bool = False) -> None:
        self.paths = (paths or resolve_paths()).ensure()
        self.config = ConfigManager(self.paths)
        self.tz: str = self.config.get("app.timezone", "Asia/Shanghai") or "Asia/Shanghai"
        setup_logging(self.paths.logs, tz=self.tz, secret_provider=self.config.secret_values, console=console_log)
        NLP_INSTANCE.configure(self.paths.userdict, self.paths.stopwords, self.paths.jieba_cache)
        self.db = Database(self.paths.db, backup_dir=self.paths.backups)
        self.store = Store(self.db, self.tz)
        self.bus = EventBus(tz=self.tz)
        self.port = int(port or self.config.get("app.port", 8765))
        self.health_cache: dict[str, dict[str, Any]] = {}
        self.scheduler: Any = None
        self._runner: Any = None
        self.overview_cache: dict[str, Any] = {}
        from bureau.core.presence import Presence
        self.presence = Presence()
        self.sync_netsafe_config()
        bootstrap_defaults(self)

    @property
    def runner(self) -> Any:
        if self._runner is None:
            from bureau.pipeline.runner import PipelineRunner
            self._runner = PipelineRunner(self)
        return self._runner

    def now(self) -> datetime:
        return now(self.tz)

    def mode(self) -> str:
        """有演示群、且没有真实白名单群时为 demo。"""
        demo_n = int(self.db.scalar("SELECT COUNT(*) FROM groups WHERE is_demo=1", (), 0))
        live_n = int(self.db.scalar("SELECT COUNT(*) FROM groups WHERE is_demo=0 AND whitelisted=1", (), 0))
        return "demo" if demo_n and not live_n else "live"

    def demo_anchor(self) -> datetime | None:
        return parse_iso(self.store.kv_get("demo.anchor"), self.tz)

    def dashboard_url(self) -> str:
        return str(self.config.get("app.dashboard_url") or f"http://127.0.0.1:{self.port}").rstrip("/")

    def sync_netsafe_config(self) -> None:
        """将 research 网络防护配置（TUN Fake-IP DoH 验真、6 域白名单代理）同步至 netsafe。"""
        from bureau.integrations.netsafe import DEFAULT_DOH_ENDPOINTS, configure_netsafe

        allow_tun = bool(self.config.get("research.allow_tun_fake_ip", False))
        doh = self.config.get("research.doh_endpoints", list(DEFAULT_DOH_ENDPOINTS))
        proxy_url = str(
            self.config.secret("research.proxy_url") or self.config.get("research.proxy_url") or ""
        ).strip()
        configure_netsafe(
            allow_tun_fake_ip=allow_tun,
            proxy_url=proxy_url,
            doh_endpoints=doh if isinstance(doh, list) else DEFAULT_DOH_ENDPOINTS,
        )

    def delivery_config(self) -> dict[str, Any]:
        """读取手机端推送配置（含默认值兜底）。"""
        raw = self.config.get("delivery", {}) or {}
        if not isinstance(raw, dict):
            raw = {}
        mh = raw.get("mobile_html") if isinstance(raw.get("mobile_html"), dict) else {}
        return {
            "hide_loopback_links": bool(raw.get("hide_loopback_links", True)),
            "feishu_doc_fallback": str(raw.get("feishu_doc_fallback") or "single"),
            "mobile_html": {
                "enabled": bool(mh.get("enabled", True)),
                "max_size_kb": int(mh.get("max_size_kb", 1536) or 1536),
            },
            "qq_style": str(raw.get("qq_style") or "image_brief"),
            "embed_top_netdisk": int(raw.get("embed_top_netdisk", 10) if raw.get("embed_top_netdisk") is not None else 10),
        }

    def remote_config(self) -> dict[str, Any]:
        """读取远程访问配置（不含密钥明文）。"""
        raw = self.config.get("remote", {}) or {}
        if not isinstance(raw, dict):
            raw = {}
        mode = str(raw.get("mode") or "local_only").strip().lower()
        if mode not in ("local_only", "lan", "tailnet", "public_tunnel"):
            mode = "local_only"
        raw_ttl = raw.get("share_link_ttl_hours", 72)
        try:
            ttl = int(72 if raw_ttl is None else raw_ttl)
        except (TypeError, ValueError):
            ttl = 72
        return {
            "mode": mode,
            "public_base_url": str(raw.get("public_base_url") or "").strip(),
            "share_link_ttl_hours": max(0, ttl),
            "allow_confidential_remote": bool(raw.get("allow_confidential_remote", False)),
        }

    def remote_mode(self) -> str:
        return str(self.remote_config()["mode"])

    def has_remote_password(self) -> bool:
        stored = str(self.config.secret("remote.access_password_hash") or "").strip()
        return stored.startswith("pbkdf2_sha256$") and stored.count("$") == 3

    def ensure_share_signing_key(self) -> str:
        """懒生成并持久化只读报告短链 HMAC 签名密钥（存入 secrets.yaml）。"""
        existing = str(self.config.secret("remote.share_signing_key") or "").strip()
        if existing:
            return existing
        key = _secrets.token_urlsafe(32)
        self.config.update_secrets({"remote": {"share_signing_key": key}})
        return key

    def ensure_confidential_key(self) -> str:
        """懒生成并持久化涉密接口独立高熵密钥 X-Confidential-Key（永不下发 /api/session）。"""
        existing = str(self.config.secret("remote.confidential_key") or "").strip()
        if existing:
            return existing
        key = _secrets.token_urlsafe(32)
        self.config.update_secrets({"remote": {"confidential_key": key}})
        return key

    def resolve_public_url(
        self,
        raw_url: str | None = None,
        *,
        report_id: str | None = None,
        confidential: bool = False,
    ) -> str | None:
        from bureau.core.public_url import resolve_public_url as _resolve_public_url

        return _resolve_public_url(self, raw_url, report_id=report_id, confidential=confidential)

    def close(self) -> None:
        self.db.close()


def bootstrap_defaults(app: AppContext) -> None:
    """新库首次启动：创建「本地归档」通道和默认定时任务「晨报」（每天 08:00）。只做一次。"""
    if app.store.kv_get("bootstrap.v1"):
        return
    channels = app.store.list_channels()
    archive = next((c for c in channels if c["kind"] == "local_archive"), None)
    if archive is None:
        archive = app.store.create_channel(LOCAL_ARCHIVE_ID, "local_archive", "本地归档", True, {})
    if not app.store.list_schedules():
        app.store.create_schedule(MORNING_SCHEDULE_ID, {
            "name": "晨报", "enabled": True, "cron": "0 8 * * *", "timezone": app.tz,
            "window_mode": "since_last", "window_hours": 24, "platforms": ["wechat", "qq", "feishu"],
            "group_keys": [], "channel_ids": [archive["id"]], "top_n": 5, "dry_run": False,
        })
    app.store.kv_set("bootstrap.v1", app.store.now_iso())
    log.info("已创建默认通道「本地归档」和定时任务「晨报」")
