"""按设置选择提供方。auto：已配置密钥的 API → claude_code（可用时）→ offline。

未经用户同意（privacy.cloud_llm_consent=false）不会选择云端提供方，自动退回 offline（本地 Ollama 不受限）。
"""

from __future__ import annotations

from dataclasses import dataclass
import fnmatch
import socket
from typing import Any
from urllib.parse import urlparse

from bureau.contracts import ConfigField
from bureau.core.security import is_loopback
from bureau.core.taxonomy import Taxonomy, load_taxonomy
from bureau.llm.agy_cli import AgyCliProvider
from bureau.llm.anthropic_api import AnthropicProvider
from bureau.llm.base import LLMError, LLMProvider
from bureau.llm.claude_code import ClaudeCodeProvider
from bureau.llm.codex_cli import CodexCliProvider
from bureau.llm.offline import OfflineProvider
from bureau.llm.openai_compat import PRESETS, OpenAICompatProvider

PROVIDERS: dict[str, type[LLMProvider]] = {
    "claude_code": ClaudeCodeProvider,
    "codex_cli": CodexCliProvider,
    "agy_cli": AgyCliProvider,
    "openai_compat": OpenAICompatProvider,
    "anthropic": AnthropicProvider,
    "offline": OfflineProvider,
}
PROVIDER_LABELS = {"auto": "自动选择", **{k: v.label for k, v in PROVIDERS.items()}}
CONSENT_HINT = "群聊内容只会在你同意后发给云端模型；在「智能体」页面打开「允许使用云端模型」"
DEFAULT_AUTO_BATCH_POLICY = "free_only"
DEFAULT_FREE_MODEL_ALLOWLIST: tuple[str, ...] = (
    "offline",
    "ollama/*",
    "gptfree-pool/*",
    "free/*",
    "codex_cli",
    "codex_cli/*",
)
CLI_PROVIDERS = frozenset({"claude_code", "codex_cli", "agy_cli"})
_CLOUD_PRESET_ALIASES = frozenset(k for k in PRESETS if k not in ("magpie", "ollama", "custom"))
_DIRECT_PAID_PROVIDERS = frozenset({
    "openai",
    "anthropic",
    "deepseek",
    "gemini",
    "google",
    *_CLOUD_PRESET_ALIASES,
})


class PaidModelBlockedError(LLMError):
    """后台自动批量任务在 free_only 零付费硬闸下拦截非免费白名单模型（HTTP 403 语义）。"""

    status_code: int = 403
    code: str = "paid_model_blocked"

    def __init__(
        self,
        message: str,
        *,
        provider: str = "",
        model: str = "",
        hint: str | None = None,
    ) -> None:
        super().__init__(
            message,
            hint=hint or "后台自动批量任务已锁 free_only：仅允许显式免费白名单模型（offline / ollama/* / 本地 magpie 免费池 / codex_cli），或由用户手动触发单条分析",
            retryable=False,
        )
        self.provider = provider
        self.model = model


@dataclass
class Resolved:
    provider: LLMProvider
    requested: str
    reason: str
    blocked_by_consent: bool = False


@dataclass
class ModeResolved:
    """双态费用硬闸解析结果（支持 user_explicit 与 auto_batch 两种调用模式）。"""

    provider: LLMProvider
    provider_name: str
    model: str
    mode: str
    policy: str
    is_free: bool
    is_cloud: bool
    estimated_cost_note: str
    reason: str
    blocked_by_consent: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "model": self.model,
            "mode": self.mode,
            "policy": self.policy,
            "is_free": self.is_free,
            "is_cloud": self.is_cloud,
            "estimated_cost_note": self.estimated_cost_note,
            "reason": self.reason,
            "blocked_by_consent": self.blocked_by_consent,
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
        # 兼容直接传入 llm 子字典的情况
        if dotted.startswith("llm."):
            sub = _dict_get_path(cfg, dotted[4:], None)
            if sub is not None:
                return sub
    return default


def _cfg_secret(cfg: Any, dotted: str, default: Any = None) -> Any:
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


def _get_free_allowlist(cfg: Any) -> list[str]:
    raw = _cfg_get(cfg, "llm.free_model_allowlist", None)
    if isinstance(raw, (list, tuple)):
        cleaned = [str(x).strip() for x in raw if str(x or "").strip()]
        if cleaned:
            return cleaned
    return list(DEFAULT_FREE_MODEL_ALLOWLIST)


def _matches_allowlist(candidates: list[str], allowlist: list[str]) -> bool:
    for cand in candidates:
        c = (cand or "").strip().lower()
        if not c:
            continue
        for pat in allowlist:
            p = (pat or "").strip().lower()
            if p and fnmatch.fnmatchcase(c, p):
                return True
    return False


def _is_loopback_url(url: str) -> bool:
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        parsed = urlparse(raw)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    return is_loopback(parsed.hostname)


def _cli_within_daily_quota(cfg: Any, provider: str) -> bool:
    limit_raw = _cfg_get(cfg, f"llm.{provider}.free_daily_limit", None)
    if limit_raw is None:
        limit_raw = _cfg_get(cfg, "llm.free_cli_daily_limit", None)
    used_raw = _cfg_get(cfg, f"llm.{provider}.free_daily_used", None)
    if used_raw is None:
        used_raw = _cfg_get(cfg, "llm.free_cli_daily_used", 0)
    if limit_raw is None:
        return True
    try:
        limit = int(limit_raw)
        used = int(used_raw or 0)
    except (TypeError, ValueError):
        return False
    return limit > 0 and used < limit


def is_free_allowlisted(cfg: Any, provider: str, model: str | None = None) -> bool:
    """严格判定 (provider, model) 是否命中显式免费白名单。

    铁律：绝对不读取也不信任 price_in_per_m / price_out_per_m == 0！
    仅放行：
    - offline（命中白名单）
    - 本地回环 ollama（命中 ollama/* 或显式模型白名单）
    - 本地回环 magpie / 本地 openai_compat 网关且具体模型名命中 free_model_allowlist
    - 被用户显式加入白名单且在日限额内的免费 CLI
    其余一切云端 OpenAI/Anthropic/DeepSeek 等无论单价是否为 0，一律返回 False。
    """
    prov = str(provider or "").strip().lower()
    mod = str(model or "").strip()
    if not prov:
        return False
    allowlist = _get_free_allowlist(cfg)

    if prov == "offline":
        return _matches_allowlist(["offline", "offline/rules-v1"], allowlist)

    # 直连云端付费商（openai / anthropic / deepseek / gemini / google / 其余云端预设）一律硬拒，绝不放行
    if prov in _DIRECT_PAID_PROVIDERS:
        return False

    if prov == "ollama":
        oc = dict(_cfg_get(cfg, "llm.openai_compat", {}) or {})
        preset = str(oc.get("preset") or "").strip().lower()
        base_url = str(oc.get("base_url") or "").strip()
        if preset == "ollama" and base_url and not _is_loopback_url(base_url):
            return False
        eff_mod = mod or str(oc.get("model") or PRESETS["ollama"]["model"]).strip()
        cands = ["ollama", f"ollama/{eff_mod or 'default'}"]
        if eff_mod:
            cands.append(eff_mod)
        return _matches_allowlist(cands, allowlist)

    if prov == "magpie":
        oc = dict(_cfg_get(cfg, "llm.openai_compat", {}) or {})
        base_url = str(oc.get("base_url") or PRESETS["magpie"]["base_url"]).strip()
        if not _is_loopback_url(base_url):
            return False
        if not mod:
            return False
        return _matches_allowlist([mod, f"magpie/{mod}"], allowlist)

    if prov in ("openai_compat", "openai_compatible"):
        oc = dict(_cfg_get(cfg, "llm.openai_compat", {}) or {})
        preset = str(oc.get("preset") or "magpie").strip().lower()
        if preset in _DIRECT_PAID_PROVIDERS:
            return False
        preset_cfg = PRESETS.get(preset, PRESETS["custom"])
        base_url = str(oc.get("base_url") or preset_cfg.get("base_url") or "").strip()
        # 非回环云端接口（含 DeepSeek / OpenAI / Gemini / Anthropic 中转 / OpenRouter 等）无论价格是否为 0 一律阻断
        if not _is_loopback_url(base_url):
            return False
        eff_mod = mod or str(oc.get("model") or preset_cfg.get("model") or "").strip()
        parsed_port = urlparse(base_url).port
        if preset == "ollama" or parsed_port == 11434:
            cands = ["ollama", f"ollama/{eff_mod or 'default'}"]
            if eff_mod:
                cands.append(eff_mod)
            return _matches_allowlist(cands, allowlist)
        if not eff_mod:
            return False
        return _matches_allowlist([eff_mod, f"{preset}/{eff_mod}", f"openai_compat/{eff_mod}"], allowlist)

    if prov in CLI_PROVIDERS:
        if not _cli_within_daily_quota(cfg, prov):
            return False
        cands = [prov, f"{prov}/{mod or 'default'}", f"free_cli/{prov}"]
        if mod:
            cands.append(mod)
        return _matches_allowlist(cands, allowlist)

    return False


def _normalize_explicit_provider(explicit_provider: str | None) -> tuple[str | None, str | None]:
    """将别名（ollama/magpie/deepseek 等）规范化为 (provider_name, preset_override)。"""
    raw = str(explicit_provider or "").strip().lower()
    if not raw:
        return None, None
    if raw == "auto" or raw in PROVIDERS:
        return raw, None
    if raw in PRESETS:
        return "openai_compat", raw
    if raw == "openai":
        return "openai_compat", "custom"
    if raw == "openai_compatible":
        return "openai_compat", None
    return raw, None


def _build_provider_from_cfg(
    cfg: Any,
    name: str,
    *,
    preset_override: str | None = None,
    model_override: str | None = None,
    strict_free_allowlist: list[str] | None = None,
) -> LLMProvider:
    if name not in PROVIDERS:
        raise ValueError(f"未知的模型提供方：{name}")
    cls = PROVIDERS[name]
    pcfg = dict(_cfg_get(cfg, f"llm.{name}", {}) or {})
    psec = dict(_cfg_secret(cfg, f"llm.{name}", {}) or {})
    if name == "openai_compat":
        if preset_override:
            pcfg["preset"] = preset_override
            if preset_override in PRESETS and not pcfg.get("base_url"):
                pcfg["base_url"] = PRESETS[preset_override]["base_url"]
            elif preset_override == "custom" and not pcfg.get("base_url"):
                pcfg["base_url"] = "https://api.openai.com/v1"
        if model_override:
            pcfg["model"] = model_override
        if strict_free_allowlist is not None:
            pcfg["strict_free_allowlist"] = list(strict_free_allowlist)
    elif model_override:
        pcfg["model"] = model_override
    fx = float(_cfg_get(cfg, "llm.fx_usd_cny", 7.2) or 7.2)
    if name == "offline":
        tax_path = getattr(getattr(cfg, "paths", None), "taxonomy", None)
        tax = load_taxonomy(tax_path) if tax_path else Taxonomy()
        return OfflineProvider(pcfg, psec, fx_usd_cny=fx, taxonomy=tax)
    tmp_dir = getattr(getattr(cfg, "paths", None), "tmp", None)
    return cls(pcfg, psec, fx_usd_cny=fx, tmp_dir=tmp_dir)


def _format_cost_note(
    provider_name: str,
    model: str,
    pcfg: dict[str, Any],
    *,
    is_free: bool,
    is_cloud: bool,
    mode: str,
    policy: str,
) -> str:
    if provider_name == "offline":
        return "离线规则引擎（¥0，不调用大模型）"
    if is_free:
        return f"免费白名单模型（{provider_name}/{model or 'default'} · 预计 ¥0）"
    pin = float(pcfg.get("price_in_per_m") or 0.0)
    pout = float(pcfg.get("price_out_per_m") or 0.0)
    prefix = "手动点选模型" if mode == "user_explicit" else f"批量预算放行（{policy}）"
    if pin > 0 or pout > 0:
        return f"{prefix}（{provider_name}/{model or 'default'} · 估算费率：输入 ¥{pin:g}/百万 token，输出 ¥{pout:g}/百万 token）"
    if is_cloud:
        return f"{prefix}（{provider_name}/{model or 'default'} · 未配置单价，实际费用以服务商账单为准，非免费）"
    return f"{prefix}（{provider_name}/{model or 'default'} · 非免费白名单模型，请核对上游计费方式）"


def resolve_llm_for_mode(
    cfg: Any,
    *,
    mode: str = "user_explicit",
    explicit_provider: str | None = None,
    explicit_model: str | None = None,
    probe_local: bool | None = None,
) -> ModeResolved:
    """双态费用硬闸模型解析：

    - ``mode="auto_batch"``（默认 ``llm.auto_batch_policy="free_only"``）：
      绝对不信任 ``price_in_per_m == 0``！仅允许命中 ``free_model_allowlist`` 的本地免费引擎或免费 CLI；
      若目标为任何云端 OpenAI/Anthropic/DeepSeek 或非白名单模型，直接抛 ``PaidModelBlockedError``（HTTP 403 语义）。
    - ``mode="user_explicit"``：
      允许用户手动点选任意模型，并返回清晰的 ``estimated_cost_note`` 费率提示。
    """
    m = str(mode or "").strip().lower()
    if m not in ("user_explicit", "auto_batch"):
        raise ValueError(f"mode 必须是 'user_explicit' 或 'auto_batch'，收到：{mode!r}")

    policy = str(_cfg_get(cfg, "llm.auto_batch_policy", DEFAULT_AUTO_BATCH_POLICY) or DEFAULT_AUTO_BATCH_POLICY).strip().lower()
    if policy not in ("free_only", "budget_capped"):
        policy = DEFAULT_AUTO_BATCH_POLICY

    exp_prov, exp_preset = _normalize_explicit_provider(explicit_provider)
    exp_mod = str(explicit_model or "").strip() or None
    cfg_prov = str(_cfg_get(cfg, "llm.provider", "auto") or "auto").strip().lower()
    requested = exp_prov or cfg_prov
    should_probe = (hasattr(cfg, "config") and hasattr(cfg, "paths")) if probe_local is None else bool(probe_local)

    # 校验 cfg 视图（当显式覆写 preset 时用于白名单判定）
    def _effective_cfg_for_check(preset_ov: str | None) -> Any:
        if not preset_ov:
            return cfg
        oc = dict(_cfg_get(cfg, "llm.openai_compat", {}) or {})
        oc["preset"] = preset_ov
        if preset_ov in PRESETS:
            oc["base_url"] = PRESETS[preset_ov]["base_url"]
            if not oc.get("model"):
                oc["model"] = PRESETS[preset_ov]["model"]
        elif preset_ov == "custom" and not oc.get("base_url"):
            oc["base_url"] = "https://api.openai.com/v1"
        return {
            "llm": {
                "auto_batch_policy": policy,
                "free_model_allowlist": _get_free_allowlist(cfg),
                "openai_compat": oc,
            }
        }

    # ---------------- 1. auto_batch + free_only 零付费硬闸 ----------------
    if m == "auto_batch" and policy == "free_only":
        strict_allowlist = _get_free_allowlist(cfg)
        if requested != "auto":
            if requested not in PROVIDERS:
                raise PaidModelBlockedError(
                    f"后台批量任务拒绝未知/非白名单提供方：{requested}",
                    provider=requested,
                    model=exp_mod or "",
                )
            check_cfg = _effective_cfg_for_check(exp_preset)
            prov_obj = _build_provider_from_cfg(
                cfg,
                requested,
                preset_override=exp_preset,
                model_override=exp_mod,
                strict_free_allowlist=strict_allowlist,
            )
            eff_model = exp_mod or prov_obj.model
            if not is_free_allowlisted(check_cfg, requested, eff_model):
                raise PaidModelBlockedError(
                    f"后台自动批量任务已锁 free_only 零付费硬闸，已拦截付费/非白名单模型：{requested}/{eff_model or '(未指定)'}（绝不以 price_in_per_m=0 视为免费）",
                    provider=requested,
                    model=eff_model,
                )
            note = _format_cost_note(requested, eff_model, prov_obj.cfg, is_free=True, is_cloud=prov_obj.is_cloud, mode=m, policy=policy)
            return ModeResolved(
                provider=prov_obj,
                provider_name=requested,
                model=eff_model,
                mode=m,
                policy=policy,
                is_free=True,
                is_cloud=prov_obj.is_cloud,
                estimated_cost_note=note,
                reason="命中显式免费白名单，零付费硬闸放行",
            )

        # requested == "auto"
        oc = dict(_cfg_get(cfg, "llm.openai_compat", {}) or {})
        oc_preset = str(oc.get("preset") or "magpie").strip().lower()
        oc_prov = _build_provider_from_cfg(
            cfg,
            "openai_compat",
            model_override=exp_mod,
            strict_free_allowlist=strict_allowlist,
        )
        oc_model = exp_mod or oc_prov.model

        # 若显式指定了 model，但无法命中本地免费白名单，立即拦截
        if exp_mod:
            if not oc_prov.is_cloud and is_free_allowlisted(cfg, "openai_compat", exp_mod):
                note = _format_cost_note("openai_compat", exp_mod, oc_prov.cfg, is_free=True, is_cloud=False, mode=m, policy=policy)
                return ModeResolved(
                    provider=oc_prov,
                    provider_name="openai_compat",
                    model=exp_mod,
                    mode=m,
                    policy=policy,
                    is_free=True,
                    is_cloud=False,
                    estimated_cost_note=note,
                    reason="命中本地免费白名单模型",
                )
            raise PaidModelBlockedError(
                f"后台自动批量任务已锁 free_only 零付费硬闸，已拦截非免费白名单模型：{exp_mod}",
                provider="openai_compat",
                model=exp_mod,
            )

        # 检查本地免费 openai_compat（ollama / 本地 magpie 白名单模型）
        if not oc_prov.is_cloud and is_free_allowlisted(cfg, "openai_compat", oc_model):
            alive = (not should_probe) or _local_endpoint_alive(getattr(oc_prov, "base_url", ""))
            ok, why = oc_prov.ready()
            if alive and ok:
                note = _format_cost_note("openai_compat", oc_model, oc_prov.cfg, is_free=True, is_cloud=False, mode=m, policy=policy)
                return ModeResolved(
                    provider=oc_prov,
                    provider_name="openai_compat",
                    model=oc_model,
                    mode=m,
                    policy=policy,
                    is_free=True,
                    is_cloud=False,
                    estimated_cost_note=note,
                    reason=f"命中免费白名单（{why}）",
                )

        # 检查被列入免费白名单且在日限额内的本机免费 CLI（优先 codex_cli；仅真实运行环境或显式配置了对应 CLI 块时自动探测）
        for cli_name in ("codex_cli", "agy_cli", "claude_code"):
            has_cli_cfg = isinstance(_cfg_get(cfg, f"llm.{cli_name}", None), dict)
            if not should_probe and not has_cli_cfg:
                continue
            cli_p = _build_provider_from_cfg(cfg, cli_name)
            if is_free_allowlisted(cfg, cli_name, cli_p.model) and cli_p.ready()[0]:
                note = _format_cost_note(cli_name, cli_p.model, cli_p.cfg, is_free=True, is_cloud=cli_p.is_cloud, mode=m, policy=policy)
                return ModeResolved(
                    provider=cli_p,
                    provider_name=cli_name,
                    model=cli_p.model,
                    mode=m,
                    policy=policy,
                    is_free=True,
                    is_cloud=cli_p.is_cloud,
                    estimated_cost_note=note,
                    reason="命中免费 CLI 白名单且在日限额内",
                )

        # 检测是否存在已配置但被零付费硬闸阻断的付费/云端引擎（哪怕 price_in_per_m == 0）
        oc_has_cloud_cfg = oc_prov.is_cloud and bool(oc_prov.secrets.get("api_key") or oc_preset in _CLOUD_PRESET_ALIASES)
        oc_explicit_paid_local = (not oc_prov.is_cloud) and bool(str(oc.get("model") or "").strip()) and not is_free_allowlisted(cfg, "openai_compat", oc_model)
        anth_prov = _build_provider_from_cfg(cfg, "anthropic")
        anth_has_cfg = bool(anth_prov.secrets.get("api_key"))
        if oc_has_cloud_cfg:
            raise PaidModelBlockedError(
                f"后台自动批量任务已锁 free_only 零付费硬闸，已拦截云端接口 {oc_preset}/{oc_model or '(未指定)'}（绝不以 price_in_per_m=0 视为免费）",
                provider="openai_compat",
                model=oc_model,
            )
        if oc_explicit_paid_local:
            raise PaidModelBlockedError(
                f"后台自动批量任务已锁 free_only 零付费硬闸，已拦截本地网关非白名单模型 {oc_preset}/{oc_model}（绝不以 price_in_per_m=0 视为免费）",
                provider="openai_compat",
                model=oc_model,
            )
        if anth_has_cfg:
            raise PaidModelBlockedError(
                f"后台自动批量任务已锁 free_only 零付费硬闸，已拦截云端 Anthropic/{anth_prov.model or '(未指定)'}（绝不以 price_in_per_m=0 视为免费）",
                provider="anthropic",
                model=anth_prov.model,
            )

        # 纯净无云端配置时，只要 offline 在白名单内则安全回退 offline
        if is_free_allowlisted(cfg, "offline", "rules-v1"):
            off = _build_provider_from_cfg(cfg, "offline")
            return ModeResolved(
                provider=off,
                provider_name="offline",
                model=off.model,
                mode=m,
                policy=policy,
                is_free=True,
                is_cloud=False,
                estimated_cost_note="离线规则引擎（¥0，不调用大模型）",
                reason="无可用在线免费白名单模型，安全回退离线规则引擎",
            )
        raise PaidModelBlockedError(
            "后台自动批量任务无可用免费白名单模型，且 offline 未在白名单内",
            provider="auto",
            model="",
        )

    # ---------------- 2. user_explicit 或 auto_batch + budget_capped ----------------
    consent = bool(_cfg_get(cfg, "privacy.cloud_llm_consent", False))
    if requested != "auto":
        if requested not in PROVIDERS:
            raise ValueError(f"未知的模型提供方：{requested}")
        check_cfg = _effective_cfg_for_check(exp_preset)
        prov_obj = _build_provider_from_cfg(cfg, requested, preset_override=exp_preset, model_override=exp_mod)
        eff_model = exp_mod or prov_obj.model
        free_flag = is_free_allowlisted(check_cfg, requested, eff_model)
        if m == "auto_batch" and prov_obj.is_cloud and not consent:
            off = _build_provider_from_cfg(cfg, "offline")
            return ModeResolved(
                provider=off,
                provider_name="offline",
                model=off.model,
                mode=m,
                policy=policy,
                is_free=True,
                is_cloud=False,
                estimated_cost_note="离线规则引擎（¥0，未授权云端模型）",
                reason="未同意使用云端模型，已改用离线规则提取",
                blocked_by_consent=True,
            )
        note = _format_cost_note(requested, eff_model, prov_obj.cfg, is_free=free_flag, is_cloud=prov_obj.is_cloud, mode=m, policy=policy)
        reason = "用户显式点选模型放行" if m == "user_explicit" else "预算策略 budget_capped 放行"
        return ModeResolved(
            provider=prov_obj,
            provider_name=requested,
            model=eff_model,
            mode=m,
            policy=policy,
            is_free=free_flag,
            is_cloud=prov_obj.is_cloud,
            estimated_cost_note=note,
            reason=reason,
        )

    # requested == "auto"（user_explicit 或 budget_capped）
    for cand_name in ("openai_compat", "anthropic"):
        cand = _build_provider_from_cfg(cfg, cand_name, model_override=exp_mod)
        is_local_compat = cand_name == "openai_compat" and not cand.is_cloud
        preset_name = str(_cfg_get(cfg, "llm.openai_compat.preset", "magpie") or "magpie")
        has_key = bool(cand.secrets.get("api_key")) or (is_local_compat and preset_name in ("ollama", "magpie"))
        if not has_key:
            continue
        if is_local_compat and should_probe and not _local_endpoint_alive(getattr(cand, "base_url", "")):
            continue
        if m == "auto_batch" and cand.is_cloud and not consent:
            continue
        ok, why = cand.ready()
        if ok:
            eff_model = exp_mod or cand.model
            free_flag = is_free_allowlisted(cfg, cand_name, eff_model)
            note = _format_cost_note(cand_name, eff_model, cand.cfg, is_free=free_flag, is_cloud=cand.is_cloud, mode=m, policy=policy)
            return ModeResolved(
                provider=cand,
                provider_name=cand_name,
                model=eff_model,
                mode=m,
                policy=policy,
                is_free=free_flag,
                is_cloud=cand.is_cloud,
                estimated_cost_note=note,
                reason=why,
            )

    off = _build_provider_from_cfg(cfg, "offline")
    return ModeResolved(
        provider=off,
        provider_name="offline",
        model=off.model,
        mode=m,
        policy=policy,
        is_free=True,
        is_cloud=False,
        estimated_cost_note="离线规则引擎（¥0，不调用大模型）",
        reason="当前无可用在线模型，使用离线规则引擎",
    )


def _local_endpoint_alive(base_url: str, *, timeout: float = 0.15) -> bool:
    """对本机号池/本地模型（如 Magpie :3425、Ollama :11434）做轻量 TCP 端口探活，避免 auto 盲选未启动端口。"""
    parsed = urlparse(str(base_url or "").strip())
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def build_provider(app: Any, name: str, **kw: Any) -> LLMProvider:
    cls = PROVIDERS[name]
    cfg = dict(app.config.get(f"llm.{name}", {}) or {})
    secrets = dict(app.config.secret(f"llm.{name}", {}) or {})
    fx = float(app.config.get("llm.fx_usd_cny", 7.2) or 7.2)
    if name == "offline":
        return OfflineProvider(cfg, secrets, fx_usd_cny=fx, taxonomy=load_taxonomy(app.paths.taxonomy))
    return cls(cfg, secrets, fx_usd_cny=fx, tmp_dir=app.paths.tmp, **kw)


def resolve_provider(app: Any, override: str | None = None) -> Resolved:
    requested = override or str(app.config.get("llm.provider") or "auto")
    consent = bool(app.config.get("privacy.cloud_llm_consent", False))
    if requested != "auto" and requested in PROVIDERS:
        p = build_provider(app, requested)
        if p.is_cloud and not consent:
            return Resolved(build_provider(app, "offline"), requested, "未同意使用云端模型，已改用离线规则提取",
                            blocked_by_consent=True)
        ok, why = p.ready()
        if not ok:
            return Resolved(build_provider(app, "offline"), requested, f"{p.label}不可用（{why}），已改用离线规则提取")
        return Resolved(p, requested, why)
    blocked = False
    for name in ("openai_compat", "anthropic"):
        p = build_provider(app, name)
        preset_name = str(app.config.get("llm.openai_compat.preset") or "magpie")
        is_local_compat = name == "openai_compat" and not p.is_cloud
        has_key = bool(p.secrets.get("api_key")) or (is_local_compat and preset_name in ("ollama", "magpie"))
        if not has_key:
            continue
        if is_local_compat and not _local_endpoint_alive(getattr(p, "base_url", "")):
            continue
        if p.is_cloud and not consent:
            blocked = True
            continue
        ok, why = p.ready()
        if ok:
            return Resolved(p, "auto", why)
    for cli_name in ("claude_code", "codex_cli", "agy_cli"):
        cli_p = build_provider(app, cli_name)
        if cli_p.ready()[0]:
            if consent:
                return Resolved(cli_p, "auto", cli_p.ready()[1])
            blocked = True
    reason = "未同意使用云端模型，使用离线规则提取" if blocked else "没有可用的模型，使用离线规则提取"
    return Resolved(build_provider(app, "offline"), "auto", reason, blocked_by_consent=blocked)


def llm_status(app: Any) -> dict[str, Any]:
    r = resolve_provider(app)
    p = r.provider
    return {"provider": p.name, "model": p.model or None, "ready": True, "cloud_consent":
            bool(app.config.get("privacy.cloud_llm_consent", False)), "requested": r.requested, "reason": r.reason,
            "offline_mode": p.name == "offline", "blocked_by_consent": r.blocked_by_consent}


def provider_schemas() -> list[dict[str, Any]]:
    preset_opts = [{"value": k, "label": v["label"]} for k, v in PRESETS.items()]

    def f(**kw: Any) -> dict[str, Any]:
        return ConfigField(**kw).model_dump(exclude_none=True)

    return [
        {"key": "auto", "label": PROVIDER_LABELS["auto"], "config_schema": []},
        {"key": "claude_code", "label": ClaudeCodeProvider.label, "config_schema": [
            f(key="command", label="claude 命令", default="claude", help="保留默认名称可自动探测系统 PATH（含注册表最新 PATH）与 npm 等目录，或点下方「自动探测」填入"),
            f(key="model", label="模型", placeholder="留空用 CLI 默认模型"),
            f(key="timeout_sec", label="超时（秒）", type="number", default=180),
            f(key="concurrency", label="并发上限", type="number", default=2),
            f(key="use_json_schema", label="使用 --json-schema 约束输出", type="bool", default=True)]},
        {"key": "codex_cli", "label": CodexCliProvider.label, "config_schema": [
            f(key="command", label="codex 命令", default="codex", help="保留默认名称可自动探测系统 PATH（含注册表最新 PATH）与独立安装目录，或点下方「自动探测」填入"),
            f(key="model", label="模型", placeholder="留空用 CLI 默认模型"),
            f(key="timeout_sec", label="超时（秒）", type="number", default=180),
            f(key="concurrency", label="并发上限", type="number", default=2)]},
        {"key": "agy_cli", "label": AgyCliProvider.label, "config_schema": [
            f(key="command", label="agy 命令", default="agy", help="保留默认名称可自动探测系统 PATH（含注册表最新 PATH）与常见安装目录，或点下方「自动探测」填入"),
            f(key="model", label="模型", placeholder="留空用 CLI 默认模型"),
            f(key="sandbox_dir", label="独立沙盒配置目录", placeholder="留空自动隔离在 data/tmp/agy_cli_sandbox",
              help="强制使用独立沙盒目录，严禁指向全局 ~/.gemini/"),
            f(key="timeout_sec", label="超时（秒）", type="number", default=180),
            f(key="concurrency", label="并发上限", type="number", default=2)]},
        {"key": "openai_compat", "label": OpenAICompatProvider.label, "config_schema": [
            f(key="preset", label="预设", type="select", options=preset_opts, default="magpie"),
            f(key="base_url", label="接口地址", type="url", placeholder="留空用预设地址"),
            f(key="model", label="模型", placeholder="留空用预设模型"),
            f(key="api_key", label="API Key", type="secret", help="本机 Magpie / Ollama 可不填"),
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
            f(key="model", label="模型", required=True),
            f(key="api_key", label="API Key", type="secret", required=True),
            f(key="timeout_sec", label="超时（秒）", type="number", default=120),
            f(key="price_in_per_m", label="输入单价（元/百万 token）", type="number", default=0),
            f(key="price_out_per_m", label="输出单价（元/百万 token）", type="number", default=0)]},
        {"key": "offline", "label": OfflineProvider.label, "config_schema": []},
    ]
