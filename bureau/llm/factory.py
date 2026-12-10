"""统一唯一严格锁模解析器：所选即所用（Strict User-Selected Model）。

核心宪法：
- 彻底废除免费白名单强控与付费 403 拦截：选免费跑免费、选付费跑付费、选离线跑离线；
- 彻底废除 ``llm.provider: auto`` 跨通道静默偷跳：旧配置残留 ``auto`` 时安全退回 ``offline`` 并给出明确升级提示；
- 所有云端通道（含本机 ``codex_cli`` / ``claude_code`` / ``agy_cli`` 与非回环 API）统一受 ``privacy.cloud_llm_consent`` 约束；
- 主流程、资源金库、``/api/llm/test``、图片视觉理解与联网研究统一共用本模块，消灭多套解析逻辑打架。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bureau.contracts import ConfigField
from bureau.core.taxonomy import Taxonomy, load_taxonomy
from bureau.llm.agy_cli import AgyCliProvider
from bureau.llm.anthropic_api import AnthropicProvider
from bureau.llm.base import LLMProvider
from bureau.llm.claude_code import ClaudeCodeProvider
from bureau.llm.codex_cli import CodexCliProvider
from bureau.llm.offline import OfflineProvider
from bureau.llm.openai_compat import PRESETS, OpenAICompatProvider

PROVIDERS: dict[str, type[LLMProvider]] = {
    "openai_compat": OpenAICompatProvider,
    "anthropic": AnthropicProvider,
    "codex_cli": CodexCliProvider,
    "claude_code": ClaudeCodeProvider,
    "agy_cli": AgyCliProvider,
    "offline": OfflineProvider,
}
PROVIDER_LABELS: dict[str, str] = {k: v.label for k, v in PROVIDERS.items()}
CLI_PROVIDERS = frozenset({"claude_code", "codex_cli", "agy_cli"})
OVERRIDE_PROVIDERS = frozenset({"openai_compat", "anthropic", "codex_cli", "claude_code", "agy_cli"})

CONSENT_HINT = "群聊内容只会在你同意后发给云端模型；在「智能体」页面打开「允许使用云端模型」"
LEGACY_AUTO_HINT = "旧版自动选择已升级为严格锁模，请前往智能体页明确选定一个模型提供方"


@dataclass
class Resolved:
    provider: LLMProvider
    requested: str
    reason: str
    blocked_by_consent: bool = False
    ready: bool = True
    legacy_auto: bool = False
    configured_provider: str = ""
    configured_model: str = ""
    is_cloud: bool = False
    estimated_cost_note: str = ""

    @property
    def provider_name(self) -> str:
        return self.provider.name

    @property
    def model(self) -> str:
        return self.provider.model

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider.name,
            "model": self.provider.model,
            "requested": self.requested,
            "reason": self.reason,
            "ready": self.ready,
            "blocked_by_consent": self.blocked_by_consent,
            "legacy_auto": self.legacy_auto,
            "is_cloud": self.is_cloud,
            "estimated_cost_note": self.estimated_cost_note,
        }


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
        return cfg.get(dotted, default)
    if isinstance(cfg, dict):
        val = _dict_get_path(cfg, dotted, None)
        if val is not None:
            return val
        if dotted.startswith("llm."):
            sub = _dict_get_path(cfg, dotted[4:], None)
            if sub is not None:
                return sub
    return default


def _cfg_secret(cfg: Any, dotted: str, default: Any = None, *, extra_secrets: dict[str, Any] | None = None) -> Any:
    if isinstance(extra_secrets, dict):
        val = _dict_get_path(extra_secrets, dotted, None)
        if val is not None:
            return val
    if cfg is None:
        return default
    if hasattr(cfg, "config") and hasattr(cfg.config, "secret"):
        return cfg.config.secret(dotted, default)
    if hasattr(cfg, "secret") and callable(cfg.secret):
        return cfg.secret(dotted, default)
    if isinstance(cfg, dict):
        sec_tree = cfg.get("secrets")
        if isinstance(sec_tree, dict):
            val = _dict_get_path(sec_tree, dotted, None)
            if val is not None:
                return val
        val = _dict_get_path(cfg, dotted, None)
        if val is not None:
            return val
        if dotted.startswith("llm."):
            sub = _dict_get_path(cfg, dotted[4:], None)
            if sub is not None:
                return sub
    return default


def _normalize_provider_name(name: str | None) -> str:
    raw = str(name or "").strip().lower()
    if raw == "openai_compatible":
        return "openai_compat"
    return raw


def format_cost_note(provider: LLMProvider) -> str:
    """实事求是描述所选模型的渠道与费用说明，绝不谎报免费白名单。"""
    if provider.name == "offline":
        return "离线规则引擎（¥0，不调用大模型）"
    mod = provider.model or "default"
    pin = float(provider.cfg.get("price_in_per_m") or 0.0)
    pout = float(provider.cfg.get("price_out_per_m") or 0.0)
    if pin > 0 or pout > 0:
        return f"当前模型（{provider.name}/{mod} · 估算费率：输入 ¥{pin:g}/百万 token，输出 ¥{pout:g}/百万 token）"
    if provider.name in CLI_PROVIDERS:
        return f"当前模型（{provider.label} · {mod}，按本机 CLI 账号额度执行）"
    if not provider.is_cloud:
        return f"当前模型（本机网关 {provider.name}/{mod}，费用以本机网关上游路由为准）"
    return f"当前模型（{provider.name}/{mod} · 实际费用以服务商账单为准）"


def _build_offline(cfg: Any) -> OfflineProvider:
    fx = float(_cfg_get(cfg, "llm.fx_usd_cny", 7.2) or 7.2)
    tax_path = getattr(getattr(cfg, "paths", None), "taxonomy", None)
    tax = load_taxonomy(tax_path) if tax_path else Taxonomy()
    pcfg = dict(_cfg_get(cfg, "llm.offline", {}) or {})
    return OfflineProvider(pcfg, {}, fx_usd_cny=fx, taxonomy=tax)


def _resolve_tmp_dir(cfg: Any, explicit: Any = None) -> Path | None:
    """解析 tmp_dir：显式参数优先，其次 AppContext.paths.tmp，其次字典配置中的 _tmp_dir。"""
    cand = explicit
    if cand is None:
        cand = getattr(getattr(cfg, "paths", None), "tmp", None)
    if cand is None and isinstance(cfg, dict):
        cand = cfg.get("_tmp_dir")
    if cand is None or cand == "":
        return None
    return Path(cand)


def build_provider(
    cfg: Any,
    name: str,
    *,
    override_config: dict[str, Any] | None = None,
    secrets: dict[str, Any] | None = None,
    transport: Any = None,
    tmp_dir: Any = None,
    **kw: Any,
) -> LLMProvider:
    """按配置构造单个指定提供方；当传入 ``override_config`` 时严格隔离密钥，绝不偷借主模型密钥。"""
    norm = _normalize_provider_name(name)
    if norm not in PROVIDERS:
        raise ValueError(f"未知的模型提供方：{name}")
    if norm == "offline":
        return _build_offline(cfg)

    cls = PROVIDERS[norm]
    fx = float(_cfg_get(cfg, "llm.fx_usd_cny", 7.2) or 7.2)
    resolved_tmp = _resolve_tmp_dir(cfg, tmp_dir)

    if override_config is not None:
        ov = dict(override_config)
        pcfg: dict[str, Any] = {}
        psec: dict[str, Any] = {}
        if norm == "openai_compat":
            pcfg["preset"] = str(ov.get("preset") or "magpie").strip()
            pcfg["base_url"] = str(ov.get("base_url") or "").strip()
            pcfg["model"] = str(ov.get("model") or "").strip()
            if "json_mode" in ov:
                pcfg["json_mode"] = bool(ov["json_mode"])
            if "thinking" in ov:
                pcfg["thinking"] = ov["thinking"]
            if "timeout_sec" in ov:
                pcfg["timeout_sec"] = ov["timeout_sec"]
        elif norm == "anthropic":
            pcfg["base_url"] = str(ov.get("base_url") or "https://api.anthropic.com").strip()
            pcfg["model"] = str(ov.get("model") or "").strip()
            if "timeout_sec" in ov:
                pcfg["timeout_sec"] = ov["timeout_sec"]
        elif norm in CLI_PROVIDERS:
            cmd = str(ov.get("cli_command") or ov.get("command") or "").strip()
            if cmd:
                pcfg["command"] = cmd
            pcfg["model"] = str(ov.get("model") or "").strip()
            if norm == "agy_cli" and ov.get("sandbox_dir"):
                pcfg["sandbox_dir"] = str(ov["sandbox_dir"]).strip()
            if "timeout_sec" in ov:
                pcfg["timeout_sec"] = ov["timeout_sec"]
        ov_key = str(ov.get("api_key") or "").strip()
        if ov_key:
            psec["api_key"] = ov_key
    else:
        pcfg = dict(_cfg_get(cfg, f"llm.{norm}", {}) or {})
        psec = dict(_cfg_secret(cfg, f"llm.{norm}", {}, extra_secrets=secrets) or {})

    extra_kw = dict(kw)
    if transport is not None and norm in ("openai_compat", "anthropic"):
        extra_kw.setdefault("transport", transport)
    return cls(pcfg, psec, fx_usd_cny=fx, tmp_dir=resolved_tmp, **extra_kw)


def resolve_provider(
    cfg: Any,
    override: str | dict[str, Any] | None = None,
    *,
    secrets: dict[str, Any] | None = None,
    transport: Any = None,
    tmp_dir: Any = None,
) -> Resolved:
    """全站唯一严格锁模解析入口。

    - 显式选定什么提供方就严格校验并仅使用该提供方，绝不跨通道偷跳或自动换模；
    - 老配置残留 ``provider == "auto"`` 时，安全退回 ``offline`` 并返回清晰升级指引；
    - 所有云端通道（非回环 API 及 ``codex_cli`` / ``claude_code`` / ``agy_cli``）统一受 ``privacy.cloud_llm_consent`` 约束。
    """
    override_cfg: dict[str, Any] | None = None
    if isinstance(override, dict):
        override_cfg = dict(override)
        requested = _normalize_provider_name(override_cfg.get("provider"))
    elif isinstance(override, str) and override.strip():
        requested = _normalize_provider_name(override)
    else:
        raw_prov = _cfg_get(cfg, "llm.provider", None)
        requested = _normalize_provider_name(raw_prov if raw_prov is not None else "offline")

    offline = _build_offline(cfg)
    if not requested:
        return Resolved(
            provider=offline,
            requested="",
            reason="未选择模型提供方，已使用离线规则提取",
            ready=False,
            configured_provider="",
            configured_model="",
            is_cloud=False,
            estimated_cost_note=format_cost_note(offline),
        )

    if requested == "auto":
        return Resolved(
            provider=offline,
            requested="auto",
            reason=LEGACY_AUTO_HINT,
            blocked_by_consent=False,
            ready=False,
            legacy_auto=True,
            configured_provider="auto",
            configured_model="",
            is_cloud=False,
            estimated_cost_note=format_cost_note(offline),
        )

    if requested not in PROVIDERS:
        return Resolved(
            provider=offline,
            requested=requested,
            reason=f"未知的模型提供方：{requested}，已改用离线规则提取",
            blocked_by_consent=False,
            ready=False,
            configured_provider=requested,
            configured_model="",
            is_cloud=False,
            estimated_cost_note=format_cost_note(offline),
        )

    if requested == "offline":
        return Resolved(
            provider=offline,
            requested="offline",
            reason="离线规则提取（不调用模型）",
            blocked_by_consent=False,
            ready=True,
            configured_provider="offline",
            configured_model=offline.model,
            is_cloud=False,
            estimated_cost_note=format_cost_note(offline),
        )

    p = build_provider(
        cfg,
        requested,
        override_config=override_cfg,
        secrets=secrets,
        transport=transport,
        tmp_dir=tmp_dir,
    )
    consent = bool(_cfg_get(cfg, "privacy.cloud_llm_consent", False))
    if p.is_cloud and not consent:
        return Resolved(
            provider=offline,
            requested=requested,
            reason=f"未同意使用云端模型（{p.label}需要开启云端同意），已改用离线规则提取",
            blocked_by_consent=True,
            ready=False,
            configured_provider=requested,
            configured_model=p.model,
            is_cloud=True,
            estimated_cost_note=format_cost_note(offline),
        )

    ok, why = p.ready()
    if not ok:
        return Resolved(
            provider=offline,
            requested=requested,
            reason=f"{p.label}不可用（{why}），已改用离线规则提取",
            blocked_by_consent=False,
            ready=False,
            configured_provider=requested,
            configured_model=p.model,
            is_cloud=p.is_cloud,
            estimated_cost_note=format_cost_note(offline),
        )

    return Resolved(
        provider=p,
        requested=requested,
        reason=why,
        blocked_by_consent=False,
        ready=True,
        configured_provider=requested,
        configured_model=p.model,
        is_cloud=p.is_cloud,
        estimated_cost_note=format_cost_note(p),
    )


def resolve_vision_provider(
    cfg: Any,
    *,
    secrets: dict[str, Any] | None = None,
    transport: Any = None,
    tmp_dir: Any = None,
) -> Resolved:
    """解析图片视觉理解模型：默认跟随顶部唯一主模型/CLI，或使用 media.vision_llm 独立覆盖。"""
    mode = str(_cfg_get(cfg, "media.vision_mode", "follow_llm") or "follow_llm").strip().lower()
    if mode != "custom":
        return resolve_provider(cfg, secrets=secrets, transport=transport, tmp_dir=tmp_dir)

    raw_ov = _cfg_get(cfg, "media.vision_llm", {}) or {}
    ov = dict(raw_ov) if isinstance(raw_ov, dict) else {}
    # 独立密钥仅从 secrets.media.vision_api_key 读取（或单测直接传在 ov["api_key"]），绝不偷借主 LLM 或 DeepSeek 密钥
    vis_key = str(_cfg_secret(cfg, "media.vision_api_key", "", extra_secrets=secrets) or "").strip()
    if vis_key:
        ov["api_key"] = vis_key
    elif "api_key" in ov and not str(ov.get("api_key") or "").strip():
        ov.pop("api_key", None)
    return resolve_provider(cfg, override=ov, secrets=secrets, transport=transport, tmp_dir=tmp_dir)


def resolve_research_provider(
    cfg: Any,
    *,
    secrets: dict[str, Any] | None = None,
    transport: Any = None,
    tmp_dir: Any = None,
) -> Resolved:
    """解析联网研究大模型（检索词生成与结果要点提炼）：默认跟随主模型/CLI，或使用 research.llm_override 独立覆盖。"""
    enabled = bool(_cfg_get(cfg, "research.llm_override_enabled", False))
    if not enabled:
        return resolve_provider(cfg, secrets=secrets, transport=transport, tmp_dir=tmp_dir)

    raw_ov = _cfg_get(cfg, "research.llm_override", {}) or {}
    ov = dict(raw_ov) if isinstance(raw_ov, dict) else {}
    # 独立密钥仅从 secrets.research.override_api_key 读取（绝不偷借主 LLM 或 deepseek_api_key）
    ov_key = str(_cfg_secret(cfg, "research.override_api_key", "", extra_secrets=secrets) or "").strip()
    if ov_key:
        ov["api_key"] = ov_key
    elif "api_key" in ov and not str(ov.get("api_key") or "").strip():
        ov.pop("api_key", None)
    return resolve_provider(cfg, override=ov, secrets=secrets, transport=transport, tmp_dir=tmp_dir)


def llm_status(app: Any) -> dict[str, Any]:
    r = resolve_provider(app)
    p = r.provider
    return {
        "provider": p.name,
        "model": p.model or None,
        "ready": r.ready,
        "cloud_consent": bool(_cfg_get(app, "privacy.cloud_llm_consent", False)),
        "requested": r.requested,
        "reason": r.reason,
        "offline_mode": p.name == "offline",
        "blocked_by_consent": r.blocked_by_consent,
        "legacy_auto": r.legacy_auto,
    }


def provider_schemas() -> list[dict[str, Any]]:
    preset_opts = [{"value": k, "label": v["label"]} for k, v in PRESETS.items()]

    def f(**kw: Any) -> dict[str, Any]:
        return ConfigField(**kw).model_dump(exclude_none=True)

    return [
        {"key": "openai_compat", "label": OpenAICompatProvider.label, "config_schema": [
            f(key="preset", label="预设", type="select", options=preset_opts, default="magpie"),
            f(key="base_url", label="接口地址", type="url", placeholder="留空用预设地址（切换预设自动重置）"),
            f(key="model", label="模型", required=True,
              placeholder="必填：点击下方「拉取模型列表」选择，或直接填写具体模型名",
              help="严格锁模：系统 100% 只调用此处填写的模型，绝不私自换模或盲选"),
            f(key="api_key", label="API Key", type="secret", help="本机 Magpie / Ollama 免鉴权时可留空"),
            f(key="json_mode", label="JSON 模式", type="bool", default=True),
            f(key="thinking", label="思考模式（仅 DeepSeek）", type="select", default="disabled",
              options=[{"value": "disabled", "label": "关闭（推荐：结构化提取更快、更省，输出不会被推理挤掉）"},
                       {"value": "enabled", "label": "开启（模型默认，推理内容会占用输出上限）"}],
              help="DeepSeek 默认开启思考模式，推理内容计入 max_tokens，容易把 JSON 截断"),
            f(key="timeout_sec", label="超时（秒）", type="number", default=120),
            f(key="price_in_per_m", label="输入单价（元/百万 token）", type="number", default=0),
            f(key="price_out_per_m", label="输出单价（元/百万 token）", type="number", default=0)]},
        {"key": "anthropic", "label": AnthropicProvider.label, "config_schema": [
            f(key="base_url", label="接口地址", type="url", default="https://api.anthropic.com"),
            f(key="model", label="模型", required=True, placeholder="必填：填写具体 Anthropic 模型名"),
            f(key="api_key", label="API Key", type="secret", help="云端接口必填；本机回环代理可留空"),
            f(key="timeout_sec", label="超时（秒）", type="number", default=120),
            f(key="price_in_per_m", label="输入单价（元/百万 token）", type="number", default=0),
            f(key="price_out_per_m", label="输出单价（元/百万 token）", type="number", default=0)]},
        {"key": "codex_cli", "label": CodexCliProvider.label, "config_schema": [
            f(key="command", label="codex 命令", default="codex", help="保留默认名称可自动探测系统 PATH（含注册表最新 PATH）与独立安装目录，或点下方「自动探测」填入"),
            f(key="model", label="模型", placeholder="留空用 CLI 默认模型"),
            f(key="timeout_sec", label="超时（秒）", type="number", default=180),
            f(key="concurrency", label="并发上限", type="number", default=2)]},
        {"key": "claude_code", "label": ClaudeCodeProvider.label, "config_schema": [
            f(key="command", label="claude 命令", default="claude", help="保留默认名称可自动探测系统 PATH（含注册表最新 PATH）与 npm 等目录，或点下方「自动探测」填入"),
            f(key="model", label="模型", placeholder="留空用 CLI 默认模型"),
            f(key="timeout_sec", label="超时（秒）", type="number", default=180),
            f(key="concurrency", label="并发上限", type="number", default=2),
            f(key="use_json_schema", label="使用 --json-schema 约束输出", type="bool", default=True)]},
        {"key": "agy_cli", "label": AgyCliProvider.label, "config_schema": [
            f(key="command", label="agy 命令", default="agy", help="保留默认名称可自动探测系统 PATH（含注册表最新 PATH）与常见安装目录，或点下方「自动探测」填入"),
            f(key="model", label="模型", placeholder="留空用 CLI 默认模型"),
            f(key="sandbox_dir", label="独立沙盒配置目录", placeholder="留空自动隔离在 data/tmp/agy_cli_sandbox",
              help="强制使用独立沙盒目录，严禁指向全局 ~/.gemini/"),
            f(key="timeout_sec", label="超时（秒）", type="number", default=180),
            f(key="concurrency", label="并发上限", type="number", default=2)]},
        {"key": "offline", "label": OfflineProvider.label, "config_schema": []},
    ]
