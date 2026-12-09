"""可选外部生态连接器集合（开源默认全部关闭，由用户按需显式配置启用）。"""

from __future__ import annotations

from bureau.connectors.pan_workbench import (
    CORE_PROVIDERS,
    DEFAULT_BASE_URL,
    EXTENDED_PROVIDERS,
    ConnectorDisabledError,
    ConnectorError,
    ConnectorUnavailableError,
    build_github_bundle_manifest,
    check_and_relay,
    check_health,
    import_sources,
    resolve_connector_config,
)

__all__ = [
    "CORE_PROVIDERS",
    "DEFAULT_BASE_URL",
    "EXTENDED_PROVIDERS",
    "ConnectorDisabledError",
    "ConnectorError",
    "ConnectorUnavailableError",
    "build_github_bundle_manifest",
    "check_and_relay",
    "check_health",
    "import_sources",
    "resolve_connector_config",
]
