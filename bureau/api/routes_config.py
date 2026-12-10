"""设置、模型测试、提示词、演示数据。"""

from __future__ import annotations

import asyncio
import time
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request

from bureau.api.deps import get_ctx, json_body
from bureau.api.errors import ApiError
from bureau.api.middleware import MIN_PASSWORD_LENGTH, has_proxy_headers, hash_password, is_loopback_peer
from bureau.core.app import AppContext
from bureau.core.constants import RISK_POLICIES
from bureau.core.public_url import detect_lan_ip, detect_tailnet_ip, is_loopback_url
from bureau.core.security import MASK, is_unchanged_secret, mask_secret, token_ok
from bureau.integrations.netsafe import _valid_doh_endpoint
from bureau.llm.base import LLMError, parse_json_text
from bureau.llm.cli_detect import detect_all_clis
from bureau.llm.factory import (
    LEGACY_AUTO_HINT,
    OVERRIDE_PROVIDERS,
    PROVIDERS,
    llm_status,
    provider_schemas,
    resolve_provider,
)
from bureau.llm.openai_compat import PRESETS, fetch_openai_models
from bureau.llm.prompts import PROMPT_NAMES, load_prompt, save_prompt, validate_prompt

router = APIRouter(prefix="/api")
SECTIONS = (
    "app", "llm", "pipeline", "interests", "privacy", "research",
    "media", "delivery", "remote", "link_enrich", "connectors",
)
SECRET_KEYS = {"openai_compat": ("api_key",), "anthropic": ("api_key",)}
# v2：联网研究及扩展连接器的密钥（绝不落明文到 settings.yaml）
RESEARCH_SECRET_KEYS = ("deepseek_api_key", "github_token", "pan_access_token")
CONNECTOR_SECRET_KEYS = {"pan_workbench": ("pan_access_token",)}
REMOTE_SECRET_KEYS = ("access_password_hash", "share_signing_key", "confidential_key")
# 出现在 settings.yaml 里就算泄露的键名（真正的密钥只能走上面的 SECRET_KEYS 进 secrets.yaml）
SECRET_LIKE = {
    "api_key", "apikey", "key", "secret", "secret_key", "token", "access_token", "password", "passwd",
    "auth_code", "authorization",
    "pan_access_token", "access_password", "access_password_hash", "share_signing_key", "confidential_key",
}
_VALID_PROXY_SCHEMES = frozenset({"http", "https", "socks5", "socks5h"})
_REMOTE_MODES = ("local_only", "lan", "tailnet", "public_tunnel")
_OVERRIDE_LLM_DEFAULTS: dict[str, str] = {
    "provider": "openai_compat",
    "preset": "magpie",
    "base_url": "",
    "model": "",
    "cli_command": "",
}
_OVERRIDE_LLM_STR_KEYS = ("provider", "preset", "base_url", "model", "cli_command")


def _url_has_credentials(value: Any) -> bool:
    if not isinstance(value, str) or "://" not in value:
        return False
    try:
        parts = urlsplit(value.strip())
    except ValueError:
        return False
    return bool(parts.username or parts.password or "@" in (parts.netloc or ""))


def _find_secret_like(tree: Any, path: str = "") -> str | None:
    """在补丁里找疑似密钥的键或含账号密码的 URL（值非空且不是掩码），返回其路径。"""
    if not isinstance(tree, dict):
        return None
    for k, v in tree.items():
        p = f"{path}.{k}" if path else str(k)
        if str(k).lower() in SECRET_LIKE and v not in (None, "") and not is_unchanged_secret(v):
            return p
        if isinstance(v, str) and v.strip() and not is_unchanged_secret(v) and _url_has_credentials(v):
            return p
        found = _find_secret_like(v, p)
        if found:
            return found
    return None


def settings_view(ctx: AppContext) -> dict[str, Any]:
    s = ctx.config.settings
    out: dict[str, Any] = {k: s.get(k, {}) for k in SECTIONS}
    llm = out["llm"] = dict(out.get("llm") or {})
    # 旧版废弃的强制免费白名单字段向后兼容优雅忽略，不再暴露强控策略
    llm.pop("auto_batch_policy", None)
    llm.pop("free_model_allowlist", None)
    for prov, keys in SECRET_KEYS.items():
        sec = ctx.config.secret(f"llm.{prov}", {}) or {}
        block = dict(llm.get(prov) or {})
        for k in keys:
            block[k] = mask_secret(sec.get(k))
        llm[prov] = block
    research = out["research"] = dict(out.get("research") or {})
    rsec = ctx.config.secret("research", {}) or {}
    for k in RESEARCH_SECRET_KEYS:
        research[k] = mask_secret(rsec.get(k))
    if rsec.get("proxy_url"):
        research["proxy_url"] = mask_secret(rsec.get("proxy_url"))
    research["llm_override_enabled"] = bool(research.get("llm_override_enabled", False))
    raw_rov = research.get("llm_override")
    rov = dict(_OVERRIDE_LLM_DEFAULTS)
    if isinstance(raw_rov, dict):
        for k in _OVERRIDE_LLM_STR_KEYS:
            if k in raw_rov and raw_rov[k] is not None:
                rov[k] = str(raw_rov[k])
    rov["api_key"] = mask_secret(rsec.get("override_api_key"))
    research["llm_override"] = rov

    media = out["media"] = dict(out.get("media") or {})
    msec = ctx.config.secret("media", {}) or {}
    vmode = str(media.get("vision_mode") or "follow_llm").strip().lower()
    media["vision_mode"] = vmode if vmode in ("follow_llm", "custom") else "follow_llm"
    raw_vl = media.get("vision_llm")
    vl = dict(_OVERRIDE_LLM_DEFAULTS)
    if isinstance(raw_vl, dict):
        for k in _OVERRIDE_LLM_STR_KEYS:
            if k in raw_vl and raw_vl[k] is not None:
                vl[k] = str(raw_vl[k])
    vl["api_key"] = mask_secret(msec.get("vision_api_key"))
    media["vision_llm"] = vl

    out["delivery"] = ctx.delivery_config()
    rem = ctx.remote_config()
    rem_sec = ctx.config.secret("remote", {}) or {}
    has_pw = ctx.has_remote_password()
    rem["has_password"] = has_pw
    rem["access_password"] = MASK if has_pw else ""
    rem["share_signing_key"] = mask_secret(rem_sec.get("share_signing_key"))
    rem["confidential_key"] = mask_secret(rem_sec.get("confidential_key"))
    out["remote"] = rem
    le_cfg = dict(out.get("link_enrich") or {})
    le_cfg.setdefault("max_ai_items_per_day", 25)
    le_cfg.setdefault("max_tokens_per_day", 60000)
    out["link_enrich"] = le_cfg
    connectors = dict(out.get("connectors") or {})
    pw_cfg = dict(connectors.get("pan_workbench") or {}) if isinstance(connectors.get("pan_workbench"), dict) else {}
    pw_cfg.setdefault("enabled", False)
    pw_cfg.setdefault("base_url", "http://127.0.0.1:43120")
    pw_sec = ctx.config.secret("connectors.pan_workbench", {}) or {}
    eff_pan_tok = pw_sec.get("pan_access_token") or rsec.get("pan_access_token")
    pw_cfg["pan_access_token"] = mask_secret(eff_pan_tok)
    connectors["pan_workbench"] = pw_cfg
    out["connectors"] = connectors
    out["llm_providers"] = provider_schemas()
    out["openai_compat_presets"] = {k: {"label": v["label"], "base_url": v["base_url"]} for k, v in PRESETS.items()}
    out["llm_status"] = llm_status(ctx)
    return out


def _is_non_local_admin_request(request: Request, ctx: AppContext) -> bool:
    """判断设置变更请求是否来自远程/反代/非回环或仅凭远程口令 Cookie 登录（无本机 X-Bureau-Token）。"""
    client_host = request.client.host if request.client else None
    if has_proxy_headers(request.headers) or not is_loopback_peer(client_host):
        return True
    host_hdr = (request.headers.get("host") or "").strip()
    if host_hdr and not is_loopback_url(f"http://{host_hdr}"):
        return True
    provided_tok = (request.headers.get("x-bureau-token") or "").strip()
    accepted = ctx.config.accepted_tokens() if hasattr(ctx.config, "accepted_tokens") else [ctx.config.token]
    if not provided_tok or not any(token_ok(provided_tok, exp) for exp in accepted):
        return True
    return False


def apply_settings(ctx: AppContext, patch: dict[str, Any], *, remote_request: bool = False) -> None:
    unknown = [k for k in patch if k not in SECTIONS]
    if unknown:
        raise ApiError(400, "unknown_section", f"不能修改：{'、'.join(unknown)}", f"可修改的部分：{'、'.join(SECTIONS)}")
    for k, v in patch.items():
        if not isinstance(v, dict):
            raise ApiError(400, "invalid_settings", f"{k} 必须是对象")
    llm = patch.get("llm") or {}
    # 旧版废弃的强制免费白名单字段向后兼容优雅忽略不报错
    llm.pop("auto_batch_policy", None)
    llm.pop("free_model_allowlist", None)
    if "provider" in llm:
        if llm["provider"] == "auto":
            raise ApiError(400, "legacy_auto_removed", LEGACY_AUTO_HINT,
                           f"请从以下显式提供方中选择：{' / '.join(PROVIDERS)}")
        if llm["provider"] not in PROVIDERS:
            raise ApiError(400, "invalid_provider", f"未知的模型提供方：{llm['provider']}")
    # llm 下的对象只能是提供方的配置块（llm.<提供方>），防止写到 llm.providers.* 这类不会生效的位置
    bad_blocks = [k for k, v in llm.items() if isinstance(v, dict) and k not in PROVIDERS]
    if bad_blocks:
        raise ApiError(400, "invalid_settings", f"llm 下不认识的配置块：{'、'.join(bad_blocks)}",
                       f"提供方配置请写在 llm.<提供方> 下，可用：{'、'.join(PROVIDERS)}")
    if "max_cost_cny" in llm:
        v = llm["max_cost_cny"]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
            raise ApiError(400, "invalid_budget", "max_cost_cny 必须是不小于 0 的数字（0 表示不限）")
    secrets_patch: dict[str, Any] = {}
    deletes: list[str] = []
    for prov, keys in SECRET_KEYS.items():
        block = llm.get(prov)
        if not isinstance(block, dict):
            continue
        if block.pop("clear_api_key", False) is True:
            block.pop("api_key", None)
            deletes.append(f"llm.{prov}.api_key")
        for k in keys:
            if k in block:
                v = block.pop(k)
                if v is None:
                    deletes.append(f"llm.{prov}.{k}")
                elif not is_unchanged_secret(v):
                    secrets_patch.setdefault(prov, {})[k] = str(v).strip()
    research = patch.get("research") or {}
    research_secrets: dict[str, Any] = {}
    clear_gh_token = research.pop("clear_github_token", False) is True
    clear_ds_key = research.pop("clear_deepseek_api_key", False) is True
    clear_res_pan_tok = research.pop("clear_pan_access_token", False) is True
    clear_ov_key = research.pop("clear_override_api_key", False) is True
    if clear_gh_token:
        research.pop("github_token", None)
        deletes.append("research.github_token")
    if clear_ds_key:
        research.pop("deepseek_api_key", None)
        deletes.append("research.deepseek_api_key")
    if clear_res_pan_tok:
        research.pop("pan_access_token", None)
        deletes.append("research.pan_access_token")
        deletes.append("connectors.pan_workbench.pan_access_token")
    if clear_ov_key:
        deletes.append("research.override_api_key")
    if "llm_override" in research:
        rov = research["llm_override"]
        if not isinstance(rov, dict):
            raise ApiError(400, "invalid_settings", "research.llm_override 必须是对象")
        clear_rov_inner = rov.pop("clear_api_key", False) is True
        if clear_ov_key or clear_rov_inner:
            rov.pop("api_key", None)
            if "research.override_api_key" not in deletes:
                deletes.append("research.override_api_key")
        elif "api_key" in rov:
            ov_k = rov.pop("api_key")
            if ov_k is None:
                deletes.append("research.override_api_key")
            elif not is_unchanged_secret(ov_k):
                research_secrets["override_api_key"] = str(ov_k).strip()
    for k in RESEARCH_SECRET_KEYS:
        if k in research:
            v = research.pop(k)
            if v is None:
                deletes.append(f"research.{k}")
            elif not is_unchanged_secret(v):
                research_secrets[k] = str(v).strip()

    media = patch.get("media") or {}
    media_secrets: dict[str, Any] = {}
    clear_vis_key = media.pop("clear_vision_api_key", False) is True
    if clear_vis_key:
        deletes.append("media.vision_api_key")
    if "vision_llm" in media:
        vllm = media["vision_llm"]
        if not isinstance(vllm, dict):
            raise ApiError(400, "invalid_settings", "media.vision_llm 必须是对象")
        clear_vl_inner = vllm.pop("clear_api_key", False) is True
        if clear_vis_key or clear_vl_inner:
            vllm.pop("api_key", None)
            if "media.vision_api_key" not in deletes:
                deletes.append("media.vision_api_key")
        elif "api_key" in vllm:
            vl_k = vllm.pop("api_key")
            if vl_k is None:
                deletes.append("media.vision_api_key")
            elif not is_unchanged_secret(vl_k):
                media_secrets["vision_api_key"] = str(vl_k).strip()
    if "proxy_url" in research:
        raw_proxy = research["proxy_url"]
        if raw_proxy is None or (isinstance(raw_proxy, str) and not raw_proxy.strip()):
            research["proxy_url"] = ""
            deletes.append("research.proxy_url")
        elif is_unchanged_secret(raw_proxy):
            research.pop("proxy_url", None)
        else:
            if not isinstance(raw_proxy, str):
                raise ApiError(400, "invalid_settings", "research.proxy_url 必须是字符串")
            p_str = raw_proxy.strip()
            try:
                p_parts = urlsplit(p_str)
            except ValueError:
                raise ApiError(400, "invalid_settings", "research.proxy_url 格式不正确") from None
            if (p_parts.scheme or "").lower() not in _VALID_PROXY_SCHEMES or not p_parts.hostname:
                raise ApiError(400, "invalid_settings", "research.proxy_url 必须使用 http / https / socks5 / socks5h 协议")
            if _url_has_credentials(p_str):
                # 含账密代理地址仅落 secrets.yaml，绝不落明文到 settings.yaml
                research_secrets["proxy_url"] = p_str
                research["proxy_url"] = ""
            else:
                deletes.append("research.proxy_url")
                research["proxy_url"] = p_str

    connectors = patch.get("connectors") or {}
    connector_secrets: dict[str, Any] = {}
    for cname, ckeys in CONNECTOR_SECRET_KEYS.items():
        cblock = connectors.get(cname)
        if not isinstance(cblock, dict):
            continue
        if cblock.pop("clear_pan_access_token", False) is True:
            cblock.pop("pan_access_token", None)
            deletes.append(f"connectors.{cname}.pan_access_token")
            if cname == "pan_workbench":
                deletes.append("research.pan_access_token")
        for k in ckeys:
            if k in cblock:
                v = cblock.pop(k)
                if v is None:
                    deletes.append(f"connectors.{cname}.{k}")
                    if cname == "pan_workbench" and k == "pan_access_token":
                        deletes.append("research.pan_access_token")
                elif not is_unchanged_secret(v):
                    connector_secrets.setdefault(cname, {})[k] = str(v).strip()

    remote = patch.get("remote") or {}
    remote_secrets: dict[str, Any] = {}
    remote.pop("has_password", None)  # 只读展示字段，回传时忽略
    if remote_request:
        if remote.get("allow_confidential_remote") is True:
            raise ApiError(
                403,
                "REMOTE_CONFIDENTIAL_FORBIDDEN",
                "禁止通过远程连接开启涉密内参远程访问开关",
                "涉密开关仅限在本机直连工作台或 config/settings.yaml 中修改",
            )
        if "confidential_key" in remote and not is_unchanged_secret(remote["confidential_key"]):
            raise ApiError(
                403,
                "REMOTE_CONFIDENTIAL_FORBIDDEN",
                "禁止通过远程连接修改或清空独立涉密密钥",
                "涉密密钥仅限本机维护，严禁通过远程会话覆写",
            )
        if ("access_password" in remote and remote["access_password"] is None) or (
            "access_password_hash" in remote and remote["access_password_hash"] is None
        ):
            raise ApiError(
                403,
                "REMOTE_SECURITY_DOWNGRADE_FORBIDDEN",
                "禁止通过远程连接清除工作台访问口令",
                "如需清除访问口令，请回到本机直连操作",
            )
        if "mode" in remote and str(remote["mode"]).strip().lower() == "local_only" and ctx.remote_mode() != "local_only":
            if not ctx.has_remote_password():
                raise ApiError(
                    403,
                    "REMOTE_SECURITY_DOWNGRADE_FORBIDDEN",
                    "禁止通过远程连接降级为免密模式",
                    "请在本机直连工作台操作",
                )
    if "access_password" in remote:
        pw_val = remote.pop("access_password")
        if pw_val is None:
            deletes.append("remote.access_password_hash")
        elif not is_unchanged_secret(pw_val):
            if not isinstance(pw_val, str) or len(pw_val) < MIN_PASSWORD_LENGTH or not pw_val.strip():
                raise ApiError(
                    400,
                    "weak_password",
                    f"远程访问口令长度不得少于 {MIN_PASSWORD_LENGTH} 位",
                    "请设置至少 10 位包含字母与数字的强口令",
                )
            remote_secrets["access_password_hash"] = hash_password(pw_val)
    for k in REMOTE_SECRET_KEYS:
        if k in remote:
            v = remote.pop(k)
            if v is None:
                deletes.append(f"remote.{k}")
            elif not is_unchanged_secret(v):
                sval = str(v).strip()
                if k == "access_password_hash":
                    if not (sval.startswith("pbkdf2_sha256$") and sval.count("$") == 3):
                        raise ApiError(
                            400,
                            "invalid_password_hash",
                            "access_password_hash 格式不合法",
                            "请通过 remote.access_password 字段提交口令",
                        )
                elif k in ("confidential_key", "share_signing_key") and len(sval) < 16:
                    raise ApiError(
                        400,
                        "weak_secret_key",
                        f"remote.{k} 长度不得少于 16 位",
                        "请留空由系统自动生成高熵随机密钥，或提供至少 16 位的高熵密钥",
                    )
                remote_secrets[k] = sval

    _validate_v2(patch)
    leaked = _find_secret_like(patch)
    if leaked:
        raise ApiError(400, "secret_in_settings", f"「{leaked}」看起来是密钥或含凭据地址，不能写进 settings.yaml",
                       "密钥请在对应的配置表单里填写，工作台会把它单独存进 secrets.yaml")
    priv = patch.get("privacy") or {}
    if "retention_days" in priv and (not isinstance(priv["retention_days"], int) or priv["retention_days"] < 1):
        raise ApiError(400, "invalid_retention", "retention_days 必须是正整数")

    eff_remote_mode = str(remote.get("mode") if "mode" in remote else ctx.remote_mode()).strip().lower()
    eff_pub_base = str(remote.get("public_base_url") if "public_base_url" in remote else ctx.config.get("remote.public_base_url", "") or "").strip()
    if eff_remote_mode != "local_only" and eff_pub_base and is_loopback_url(eff_pub_base):
        raise ApiError(
            400,
            "invalid_settings",
            "远程访问地址不能填写 127.0.0.1 或 localhost 本机回环地址",
            "请填写局域网 IP、Tailscale 地址或公网域名地址",
        )
    will_have_password = (
        "access_password_hash" in remote_secrets
        or (ctx.has_remote_password() and "remote.access_password_hash" not in deletes)
    )
    if eff_remote_mode != "local_only" and not will_have_password:
        raise ApiError(
            400,
            "remote_password_required",
            "开启远程访问前必须设置至少 10 位的访问口令",
            "请先填写 ≥10 位访问口令（remote.access_password）后再切换远程模式",
        )

    app_p = patch.get("app") or {}
    if "host" in app_p and app_p["host"] not in ("127.0.0.1", "localhost"):
        if eff_remote_mode == "local_only" or not will_have_password:
            raise ApiError(400, "invalid_host", "服务只允许监听本机（127.0.0.1）",
                           "如需监听非回环地址，请先开启远程模式并设置 ≥10 位访问口令")
    if "fx_level" in app_p and app_p["fx_level"] not in ("high", "medium", "low", "off"):
        raise ApiError(400, "invalid_fx", "fx_level 只能是 high / medium / low / off")
    # 全部校验通过后再落盘，避免校验失败时密钥已经写进去
    for path in deletes:
        ctx.config.delete_secret(path)
    if secrets_patch:
        ctx.config.update_secrets({"llm": secrets_patch})
    if research_secrets:
        ctx.config.update_secrets({"research": research_secrets})
    if media_secrets:
        ctx.config.update_secrets({"media": media_secrets})
    if connector_secrets:
        ctx.config.update_secrets({"connectors": connector_secrets})
    if remote_secrets:
        ctx.config.update_secrets({"remote": remote_secrets})
    ctx.config.update_settings({k: v for k, v in patch.items() if v})
    if eff_remote_mode != "local_only":
        ctx.ensure_share_signing_key()
        ctx.ensure_confidential_key()
    ctx.sync_netsafe_config()


def _validate_override_llm(label: str, block: Any) -> None:
    if not isinstance(block, dict):
        raise ApiError(400, "invalid_settings", f"{label} 必须是对象")
    unknown_keys = [k for k in block if k not in _OVERRIDE_LLM_STR_KEYS]
    if unknown_keys:
        raise ApiError(400, "invalid_settings", f"{label} 包含未知字段：{'、'.join(unknown_keys)}")
    for k in _OVERRIDE_LLM_STR_KEYS:
        if k in block and block[k] is not None and not isinstance(block[k], str):
            raise ApiError(400, "invalid_settings", f"{label}.{k} 必须是字符串")
    prov = str(block.get("provider") or "").strip().lower()
    if prov and prov not in OVERRIDE_PROVIDERS:
        raise ApiError(
            400,
            "invalid_settings",
            f"{label}.provider 只能是 {' / '.join(sorted(OVERRIDE_PROVIDERS))}",
        )


def _num(sec: str, key: str, v: Any, lo: float, hi: float, *, integer: bool = True) -> None:
    ok = not isinstance(v, bool) and isinstance(v, (int, float)) and (not integer or float(v).is_integer())
    if not ok or not lo <= float(v) <= hi:
        raise ApiError(400, "invalid_settings", f"{sec}.{key} 必须是 {lo:g}~{hi:g} 之间的{'整数' if integer else '数字'}")


def _validate_v2(patch: dict[str, Any]) -> None:
    """v2 新增设置项的取值范围（含解除篇数死锁、预算护栏、联网搜索 follow_llm 解绑）。"""
    pipe = patch.get("pipeline") or {}
    if "risk_policy" in pipe and pipe["risk_policy"] not in RISK_POLICIES:
        raise ApiError(400, "invalid_risk_policy", f"risk_policy 只能是 {' / '.join(RISK_POLICIES)}",
                       "label：只标注不扣分（推荐）；flag：标注并降权；drop：剔除")
    for key, lo, hi, integer in (
        ("max_features", 0, 200, True),
        ("max_tokens_per_run", 0, 50_000_000, True),
        ("max_duration_sec", 0, 86400, True),
        ("risk_penalty", 0, 5, False),
        ("top_n", 1, 20, True),
        ("group_digest_min_msgs", 0, 100000, True),
        ("group_digest_max", 1, 50, True),
    ):
        if key in pipe:
            _num("pipeline", key, pipe[key], lo, hi, integer=integer)
    llm = patch.get("llm") or {}
    for key, lo, hi, integer in (("max_tokens_per_run", 0, 50_000_000, True), ("max_duration_sec", 0, 86400, True)):
        if key in llm:
            _num("llm", key, llm[key], lo, hi, integer=integer)
    research = patch.get("research") or {}
    if "provider" in research and research["provider"] not in ("follow_llm", "magpie", "deepseek", "none"):
        raise ApiError(400, "invalid_settings", "research.provider 只能是 follow_llm / magpie / deepseek / none")
    if "llm_override_enabled" in research and not isinstance(research["llm_override_enabled"], bool):
        raise ApiError(400, "invalid_settings", "research.llm_override_enabled 必须是 true / false")
    if "llm_override" in research:
        _validate_override_llm("research.llm_override", research["llm_override"])
    for key, lo, hi in (("max_searches", 0, 500), ("max_fetches", 0, 500), ("per_article_queries", 1, 3)):
        if key in research:
            _num("research", key, research[key], lo, hi)
    if "allow_tun_fake_ip" in research and not isinstance(research["allow_tun_fake_ip"], bool):
        raise ApiError(400, "invalid_settings", "research.allow_tun_fake_ip 必须是 true / false")
    if "doh_endpoints" in research:
        eps = research["doh_endpoints"]
        if not isinstance(eps, list) or not all(isinstance(x, str) and _valid_doh_endpoint(x) for x in eps):
            raise ApiError(400, "invalid_settings", "research.doh_endpoints 必须是公网 IP 字面量 https:// DoH 地址列表")
    media = patch.get("media") or {}
    if "ocr" in media and media["ocr"] not in ("windows", "llm", "off"):
        raise ApiError(400, "invalid_settings", "media.ocr 只能是 windows / llm / off")
    if "vision_mode" in media and media["vision_mode"] not in ("follow_llm", "custom"):
        raise ApiError(400, "invalid_settings", "media.vision_mode 只能是 follow_llm / custom")
    if "vision_llm" in media:
        _validate_override_llm("media.vision_llm", media["vision_llm"])
    for key, lo, hi, integer in (("max_images", 0, 500, True), ("max_files", 0, 200, True), ("max_file_mb", 0.1, 200, False)):
        if key in media:
            _num("media", key, media[key], lo, hi, integer=integer)
    for sec in ("research", "media"):
        for key in ("enabled", "github_enrich", "x_enrich"):
            v = (patch.get(sec) or {}).get(key)
            if v is not None and not isinstance(v, bool):
                raise ApiError(400, "invalid_settings", f"{sec}.{key} 必须是 true / false")
    delivery = patch.get("delivery") or {}
    if "hide_loopback_links" in delivery and not isinstance(delivery["hide_loopback_links"], bool):
        raise ApiError(400, "invalid_settings", "delivery.hide_loopback_links 必须是 true / false")
    if "feishu_doc_fallback" in delivery and delivery["feishu_doc_fallback"] not in ("single", "none"):
        raise ApiError(400, "invalid_settings", "delivery.feishu_doc_fallback 只能是 single / none")
    if "qq_style" in delivery and delivery["qq_style"] not in ("image_brief", "html_file", "compact_text"):
        raise ApiError(400, "invalid_settings", "delivery.qq_style 只能是 image_brief / html_file / compact_text")
    if "embed_top_netdisk" in delivery:
        _num("delivery", "embed_top_netdisk", delivery["embed_top_netdisk"], 0, 30)
    if "mobile_html" in delivery:
        mh = delivery["mobile_html"]
        if not isinstance(mh, dict):
            raise ApiError(400, "invalid_settings", "delivery.mobile_html 必须是对象")
        if "enabled" in mh and not isinstance(mh["enabled"], bool):
            raise ApiError(400, "invalid_settings", "delivery.mobile_html.enabled 必须是 true / false")
        if "max_size_kb" in mh:
            _num("delivery.mobile_html", "max_size_kb", mh["max_size_kb"], 128, 10240)

    remote = patch.get("remote") or {}
    if "mode" in remote and remote["mode"] not in _REMOTE_MODES:
        raise ApiError(400, "invalid_settings", f"remote.mode 只能是 {' / '.join(_REMOTE_MODES)}")
    if "public_base_url" in remote:
        pub = remote["public_base_url"]
        if not isinstance(pub, str):
            raise ApiError(400, "invalid_settings", "remote.public_base_url 必须是字符串")
        pub_s = pub.strip()
        if pub_s:
            try:
                p_parts = urlsplit(pub_s)
            except ValueError:
                raise ApiError(400, "invalid_settings", "remote.public_base_url 格式不正确") from None
            if (p_parts.scheme or "").lower() not in ("http", "https") or not p_parts.hostname:
                raise ApiError(400, "invalid_settings", "remote.public_base_url 必须是合法的 http:// 或 https:// 地址")
            remote["public_base_url"] = pub_s.rstrip("/")
        else:
            remote["public_base_url"] = ""
    if "share_link_ttl_hours" in remote:
        _num("remote", "share_link_ttl_hours", remote["share_link_ttl_hours"], 0, 720)
    if "allow_confidential_remote" in remote and not isinstance(remote["allow_confidential_remote"], bool):
        raise ApiError(400, "invalid_settings", "remote.allow_confidential_remote 必须是 true / false")
    le = patch.get("link_enrich") or {}
    for key, lo, hi, integer in (
        ("max_ai_items_per_day", 0, 5000, True),
        ("max_tokens_per_day", 0, 50_000_000, True),
        ("wechat_daily_limit", 0, 500, True),
        ("wechat_max_per_day", 0, 500, True),
        ("wechat_recent_days", 1, 90, True),
        ("wechat_jitter_min_sec", 0, 120, False),
        ("wechat_jitter_max_sec", 0, 300, False),
        ("wechat_cooldown_hours", 1, 168, True),
        ("github_hourly_limit_no_pat", 1, 5000, True),
        ("github_rpm_no_token", 1, 5000, True),
        ("github_rpm_with_token", 1, 15000, True),
        ("max_hop_depth", 0, 1, True),
        ("ai_batch_size", 1, 20, True),
        ("auto_l1_batch_limit", 0, 50, True),
    ):
        if key in le:
            _num("link_enrich", key, le[key], lo, hi, integer=integer)
    for bkey in (
        "enabled", "github_releases_enabled", "github_readme_scan",
        "wechat_enabled", "x_enabled", "sites_enabled", "auto_l1_on_ingest",
    ):
        if bkey in le and not isinstance(le[bkey], bool):
            raise ApiError(400, "invalid_settings", f"link_enrich.{bkey} 必须是 true / false")
    conns = patch.get("connectors") or {}
    if "pan_workbench" in conns:
        pw = conns["pan_workbench"]
        if not isinstance(pw, dict):
            raise ApiError(400, "invalid_settings", "connectors.pan_workbench 必须是对象")
        if "enabled" in pw and not isinstance(pw["enabled"], bool):
            raise ApiError(400, "invalid_settings", "connectors.pan_workbench.enabled 必须是 true / false")
        if "inspect_tree" in pw and not isinstance(pw["inspect_tree"], bool):
            raise ApiError(400, "invalid_settings", "connectors.pan_workbench.inspect_tree 必须是 true / false")
        if "timeout_sec" in pw:
            _num("connectors.pan_workbench", "timeout_sec", pw["timeout_sec"], 1, 120, integer=False)
        if "default_target_providers" in pw:
            dtp = pw["default_target_providers"]
            if not isinstance(dtp, list) or not all(isinstance(x, str) and x.strip() for x in dtp):
                raise ApiError(400, "invalid_settings", "connectors.pan_workbench.default_target_providers 必须是字符串列表")
        if "base_url" in pw:
            burl = pw["base_url"]
            if not isinstance(burl, str):
                raise ApiError(400, "invalid_settings", "connectors.pan_workbench.base_url 必须是字符串")
            bstr = burl.strip()
            if bstr:
                from bureau.connectors.pan_workbench import ConnectorError, validate_connector_base_url

                try:
                    pw["base_url"] = validate_connector_base_url(bstr)
                except ConnectorError as exc:
                    raise ApiError(400, exc.code, exc.message, exc.hint) from None
            else:
                pw["base_url"] = "http://127.0.0.1:43120"


@router.get("/settings")
def get_settings(ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return settings_view(ctx)


@router.put("/settings")
@router.patch("/settings")
async def put_settings(request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    apply_settings(ctx, await json_body(request), remote_request=_is_non_local_admin_request(request, ctx))
    ctx.overview_cache.clear()
    ctx.bus.publish("overview.dirty", {})
    return settings_view(ctx)


@router.get("/config/remote/detect-network")
def detect_remote_network(ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    """探测本机物理局域网 IP 与 Tailscale 地址，供前端远程配置一键填充。"""
    lan_ip = detect_lan_ip()
    tailnet_ip = detect_tailnet_ip()
    port = ctx.port
    return {
        "ok": True,
        "lan_ip": lan_ip,
        "tailnet_ip": tailnet_ip,
        "port": port,
        "lan_url": f"http://{lan_ip}:{port}" if lan_ip else None,
        "tailnet_url": f"http://{tailnet_ip}:{port}" if tailnet_ip else None,
    }


@router.get("/config/llm/detect-cli")
def detect_llm_cli(provider: str | None = None, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    """自动探测本机 Codex / Antigravity (agy) / Claude Code CLI 可执行文件路径。"""
    detected = detect_all_clis(ctx.config.settings)
    if provider:
        if provider not in detected:
            raise ApiError(400, "invalid_provider", f"不支持自动探测的 CLI 提供方：{provider}",
                           f"可选：{' / '.join(detected)}")
        return {"ok": True, "provider": provider, **detected[provider]}
    return {"ok": True, "clis": detected}


def _origin_key(url: str) -> tuple[str, str, int | None] | None:
    """提取 URL 的归一化源标识 (scheme, host, port)，用于严格判断密钥复用是否仍在同一网关。"""
    s = str(url or "").strip()
    if not s:
        return None
    try:
        parts = urlsplit(s)
    except ValueError:
        return None
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").lower()
    if not scheme or not host:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    if port is None:
        port = 443 if scheme == "https" else (80 if scheme == "http" else None)
    return (scheme, host, port)


@router.post("/config/llm/models")
async def fetch_llm_models(request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    """向 OpenAI 兼容接口（或指定 base_url）实时拉取可用模型清单；按 secret_scope + 同源校验隔离复用已保存密钥。"""
    body = await json_body(request)
    provider = str(body.get("provider") or "openai_compat").strip().lower()
    if provider not in ("openai_compat", "anthropic"):
        raise ApiError(400, "invalid_provider", f"当前提供方 {provider} 不支持拉取模型列表", "仅 OpenAI 兼容接口支持 /models 拉取")

    scope = str(body.get("secret_scope") or "llm").strip().lower()
    if scope not in ("llm", "media_vision", "research_override"):
        raise ApiError(400, "invalid_settings", "secret_scope 只能是 llm / media_vision / research_override")

    if scope == "media_vision":
        saved_cfg = dict(ctx.config.get("media.vision_llm", {}) or {})
        saved_secret = str(ctx.config.secret("media.vision_api_key") or "").strip()
    elif scope == "research_override":
        saved_cfg = dict(ctx.config.get("research.llm_override", {}) or {})
        saved_secret = str(ctx.config.secret("research.override_api_key") or "").strip()
    else:
        saved_cfg = dict(ctx.config.get(f"llm.{provider}", {}) or {})
        saved_secret = str(ctx.config.secret(f"llm.{provider}.api_key") or "").strip()

    saved_provider = provider if scope == "llm" else str(saved_cfg.get("provider") or "openai_compat").strip().lower()
    saved_preset = str(saved_cfg.get("preset") or ("magpie" if provider == "openai_compat" else "")).strip()
    saved_effective_url = str(saved_cfg.get("base_url") or "").strip()
    if not saved_effective_url:
        if saved_provider == "openai_compat":
            saved_effective_url = str((PRESETS.get(saved_preset) or {}).get("base_url") or "").strip()
        elif saved_provider == "anthropic":
            saved_effective_url = "https://api.anthropic.com"

    preset = str(body.get("preset") or saved_preset).strip()
    raw_base_url = str(body.get("base_url") or "").strip()
    if not raw_base_url:
        preset_url = str((PRESETS.get(preset) or {}).get("base_url") or "").strip() if provider == "openai_compat" else ""
        if preset_url:
            raw_base_url = preset_url
        elif provider == "anthropic":
            raw_base_url = str(saved_cfg.get("base_url") or "https://api.anthropic.com").strip()
        elif preset == saved_preset:
            raw_base_url = str(saved_cfg.get("base_url") or "").strip()

    clear_flag = bool(body.get("clear_api_key"))
    req_origin = _origin_key(raw_base_url)
    saved_origin = _origin_key(saved_effective_url)
    same_origin = (saved_provider == provider) and req_origin is not None and req_origin == saved_origin

    raw_key = body.get("api_key")
    if raw_key is None or is_unchanged_secret(raw_key):
        # 严格同源防泄露：仅当未标记待清除且目标网关 (scheme, host, port) 与已存生效地址一致时才复用已存密钥
        resolved_key = saved_secret if (not clear_flag and same_origin) else ""
    else:
        resolved_key = str(raw_key).strip()

    try:
        res = await fetch_openai_models(raw_base_url, api_key=resolved_key, preset=preset, timeout_sec=10.0)
        return res
    except LLMError as exc:
        return {
            "ok": False,
            "base_url": raw_base_url,
            "endpoint": "",
            "count": 0,
            "models": [],
            "ids": [],
            "detail": str(exc),
            "hint": exc.hint or "",
        }


@router.post("/llm/test")
async def llm_test(request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    """用当前设置做一次最小调用（与主解析器 resolve_provider 100% 一致，严格锁模且遵守云端同意）。"""
    body = await json_body(request)
    raw_override = body.get("provider")
    req_name = str(raw_override).strip().lower() if raw_override is not None and str(raw_override).strip() else None
    if req_name is not None and req_name != "auto" and req_name not in PROVIDERS and req_name != "openai_compatible":
        raise ApiError(400, "invalid_provider", f"未知的模型提供方：{raw_override}")

    resolved = resolve_provider(ctx, override=req_name)
    if resolved.legacy_auto:
        return {
            "ok": False,
            "provider": "auto",
            "model": "",
            "latency_ms": 0,
            "detail": LEGACY_AUTO_HINT,
        }
    if resolved.blocked_by_consent:
        return {
            "ok": False,
            "provider": resolved.requested,
            "model": resolved.configured_model,
            "latency_ms": 0,
            "detail": resolved.reason,
        }
    if not resolved.ready:
        return {
            "ok": False,
            "provider": resolved.requested,
            "model": resolved.configured_model,
            "latency_ms": 0,
            "detail": resolved.reason,
        }

    p = resolved.provider
    t0 = time.perf_counter()
    try:
        res = await asyncio.wait_for(p.complete_json(
            "你是连通性测试助手。只输出 JSON。", '请原样输出 {"ok": true}', {"type": "object", "properties": {
                "ok": {"type": "boolean"}}, "required": ["ok"]}, max_tokens=50, temperature=0, task="ping"), 200)
        parsed = res.parsed if res.parsed is not None else parse_json_text(res.text)
        good = isinstance(parsed, dict) and parsed.get("ok") is True
        detail = "调用成功" if good else f"调用成功，但输出不符合预期：{str(res.text)[:80]}"
        return {
            "ok": good,
            "provider": p.name,
            "model": res.model or p.model,
            "latency_ms": int((time.perf_counter() - t0) * 1000),
            "detail": detail,
        }
    except (LLMError, ValueError, asyncio.TimeoutError) as exc:
        hint = getattr(exc, "hint", None)
        return {
            "ok": False,
            "provider": p.name,
            "model": p.model,
            "latency_ms": int((time.perf_counter() - t0) * 1000),
            "detail": f"{exc or '调用超时'}" + (f"（{hint}）" if hint else ""),
        }


@router.get("/prompts")
def get_prompts(ctx: AppContext = Depends(get_ctx)) -> list[dict[str, str]]:
    return [{"name": n, "content": load_prompt(ctx.paths.prompts, n)} for n in PROMPT_NAMES]


@router.put("/prompts/{name}")
async def put_prompt(name: str, request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, str]:
    if name not in PROMPT_NAMES:
        raise ApiError(404, "prompt_not_found", f"没有这个提示词：{name}", f"可选 {' / '.join(PROMPT_NAMES)}")
    body = await json_body(request)
    content = body.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ApiError(400, "empty_prompt", "提示词不能为空")
    errors = validate_prompt(name, content)
    if errors:
        raise ApiError(400, "invalid_prompt", "；".join(errors), "保留模板里的占位符和 <!-- system --> / <!-- user --> 分段")
    save_prompt(ctx.paths.prompts, name, content)
    return {"name": name, "content": load_prompt(ctx.paths.prompts, name)}


@router.post("/demo/seed")
async def demo_seed(request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, int]:
    from bureau.demo import seed_demo

    if ctx.runner.busy:
        raise ApiError(409, "run_in_progress", "有运行正在进行，请稍后再写入演示数据")
    body = await json_body(request)
    res = await asyncio.to_thread(seed_demo, ctx, reset=bool(body.get("reset", False)))
    ctx.bus.publish("overview.dirty", {})
    return {"groups": res["groups"], "messages": res["messages"]}


@router.post("/demo/clear")
async def demo_clear(ctx: AppContext = Depends(get_ctx)) -> dict[str, bool]:
    from bureau.demo import clear_demo

    if ctx.runner.busy:
        raise ApiError(409, "run_in_progress", "有运行正在进行，请稍后再清除演示数据")
    await asyncio.to_thread(clear_demo, ctx)
    ctx.bus.publish("overview.dirty", {})
    return {"ok": True}
