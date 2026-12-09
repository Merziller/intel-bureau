"""openai_compat 提供方：任意 OpenAI 兼容的 /chat/completions 接口，带国内常用预设。"""

from __future__ import annotations

import fnmatch
import time
from typing import Any
from urllib.parse import urlparse

import httpx

from bureau.core.security import is_loopback
from bureau.llm.base import LLMError, LLMProvider, LLMResult, estimate_cost

PRESETS: dict[str, dict[str, str]] = {
    # 置顶：本机 Magpie 号池与禾杨算力（Copyright (c) 2026 绍兴市柯桥区禾杨智绘软件开发工作室 & Merziller）
    "magpie": {"label": "Magpie（本机号池 · http://127.0.0.1:3425/v1）", "base_url": "http://127.0.0.1:3425/v1",
               "model": "gpt-5.4"},
    "heyang": {"label": "禾杨算力（https://api.heyangai.com/v1）", "base_url": "https://api.heyangai.com/v1",
               "model": "deepseek-chat"},
    # 官方文档（api-docs.deepseek.com，2026-10-30 核对）：OpenAI 格式的 base_url 不带 /v1，模型名 deepseek-flash / deepseek-v4-pro
    "deepseek": {"label": "DeepSeek", "base_url": "https://api.deepseek.com", "model": "deepseek-flash"},
    "dashscope": {"label": "通义千问（DashScope 兼容模式）", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                  "model": "qwen-plus"},
    "moonshot": {"label": "Kimi（月之暗面）", "base_url": "https://api.moonshot.cn/v1", "model": "moonshot-v1-32k"},
    "zhipu": {"label": "智谱 GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-4-flash"},
    "siliconflow": {"label": "硅基流动", "base_url": "https://api.siliconflow.cn/v1", "model": "Qwen/Qwen2.5-72B-Instruct"},
    "openrouter": {"label": "OpenRouter", "base_url": "https://openrouter.ai/api/v1", "model": "deepseek/deepseek-chat"},
    "ollama": {"label": "本地 Ollama", "base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5:7b"},
    "custom": {"label": "自定义", "base_url": "", "model": ""},
}


_NON_TEXT_MODEL_HINTS: tuple[str, ...] = (
    "image", "flux", "dall", "sdxl", "sd3", "jimeng", "seedream", "kolors",
    "wanx", "cogview", "ideogram", "recraft", "imagen", "banana", "paint",
    "sora", "video", "kling", "seedance", "hailuo", "tts", "whisper", "audio",
    "embed", "rerank",
)
_FAST_TEXT_HINTS: tuple[str, ...] = ("flash", "mini", "lite", "chat", "sonnet", "haiku", "turbo")


def _model_matches_free_allowlist(
    model_id: str,
    allowlist: list[str],
    *,
    preset: str = "",
    base_url: str = "",
) -> bool:
    mid = str(model_id or "").strip()
    if not mid or not allowlist:
        return False
    p = str(preset or "").strip().lower()
    parsed = urlparse(str(base_url or "").strip())
    is_ollama = p == "ollama" or parsed.port == 11434
    cands = [mid, f"{p}/{mid}" if p else "", f"openai_compat/{mid}"]
    if is_ollama:
        cands.extend(["ollama", f"ollama/{mid}"])
    for cand in cands:
        cl = cand.strip().lower()
        if not cl:
            continue
        for pat in allowlist:
            pl = str(pat or "").strip().lower()
            if pl and fnmatch.fnmatchcase(cl, pl):
                return True
    return False


def pick_local_text_model(
    models: list[str],
    *,
    preferred: str = "",
    strict_free_allowlist: list[str] | None = None,
    preset: str = "",
    base_url: str = "",
) -> str:
    """从本机回环网关（如 Magpie :3425）实测 /models 列表中优选可用文本模型。

    当传入 ``strict_free_allowlist`` 时（auto_batch + free_only 硬锁），严格只允许选出命中白名单的模型，
    绝不盲选或回退到非白名单付费模型（无合规候选则返回空字符串）。
    """
    clean = [str(m).strip() for m in (models or []) if str(m).strip()]
    if strict_free_allowlist is not None:
        allow = [str(x).strip() for x in strict_free_allowlist if str(x or "").strip()]
        clean = [m for m in clean if _model_matches_free_allowlist(m, allow, preset=preset, base_url=base_url)]
        if not clean:
            return ""
    if not clean:
        return preferred
    pref = (preferred or "").strip()
    if pref and pref in clean:
        return pref
    text_models = [m for m in clean if not any(h in m.lower() for h in _NON_TEXT_MODEL_HINTS)]
    pool = text_models or clean
    gptfree = [m for m in pool if m.lower().startswith("gptfree-pool/")]
    if gptfree:
        for m in gptfree:
            low = m.lower()
            if any(h in low for h in ("gpt-6-mini", "gpt-5-6-mini", "gpt-6-luna", "gpt-6", "auto")):
                return m
        return gptfree[0]
    for m in pool:
        low = m.lower()
        if any(h in low for h in _FAST_TEXT_HINTS) and "pro" not in low and "opus" not in low:
            return m
    return pool[0]


def _extract_message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                txt = item.get("text") or item.get("content")
                if isinstance(txt, str):
                    parts.append(txt)
        return "".join(parts)
    return ""


async def _fetch_local_models(client: httpx.AsyncClient, base_url: str, headers: dict[str, str]) -> list[str]:
    try:
        resp = await client.get(f"{base_url}/models", headers=headers, timeout=3.0)
        if resp.status_code >= 400:
            return []
        data = resp.json()
    except (httpx.HTTPError, ValueError):
        return []
    return [m["id"] for m in parse_models_payload(data)]


def parse_models_payload(data: Any) -> list[dict[str, str]]:
    """解析 OpenAI 兼容 /models 响应（兼容 {data:[...]} / {models:[...]} / 顶层数组 / 字符串数组）。"""
    if isinstance(data, dict):
        raw_list = data.get("data")
        if not isinstance(raw_list, list):
            raw_list = data.get("models")
    elif isinstance(data, list):
        raw_list = data
    else:
        raw_list = None
    if not isinstance(raw_list, list):
        return []
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw_list:
        if isinstance(item, dict):
            mid = str(item.get("id") or item.get("model") or item.get("name") or "").strip()
            if not mid or mid in seen:
                continue
            seen.add(mid)
            disp = str(item.get("display_name") or item.get("magpie_label") or item.get("label") or "").strip()
            owned = str(item.get("owned_by") or item.get("provider") or "").strip()
            out.append({
                "id": mid,
                "label": disp if disp and disp != mid else mid,
                "owned_by": owned,
            })
        elif isinstance(item, str) and item.strip():
            mid = item.strip()
            if mid not in seen:
                seen.add(mid)
                out.append({"id": mid, "label": mid, "owned_by": ""})
    return out


def _candidate_model_endpoints(base_url: str) -> list[str]:
    clean = base_url.rstrip("/")
    endpoints = [f"{clean}/models"]
    path = (urlparse(clean).path or "").rstrip("/").lower()
    if not any(path.endswith(seg) for seg in ("/v1", "/v2", "/v3", "/v4", "/models")):
        endpoints.append(f"{clean}/v1/models")
    return endpoints


async def fetch_openai_models(
    base_url: str,
    *,
    api_key: str = "",
    preset: str = "",
    timeout_sec: float = 10.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """实时拉取 OpenAI 兼容接口的 /models 清单（10 秒超时，回环地址绕过系统代理）。"""
    resolved_base = str(base_url or "").strip()
    if not resolved_base and preset:
        resolved_base = str((PRESETS.get(preset) or {}).get("base_url") or "").strip()
    resolved_base = resolved_base.rstrip("/")
    if not resolved_base:
        raise LLMError("未提供接口地址（base_url）", hint="请先选择预设或填写以 http:// / https:// 开头的接口地址")
    parsed_url = urlparse(resolved_base)
    if parsed_url.scheme not in ("http", "https") or not parsed_url.hostname:
        raise LLMError(f"接口地址格式不正确：{resolved_base}", hint="请填写完整的 http:// 或 https:// 地址")

    is_cloud = not is_loopback(parsed_url.hostname)
    headers = {"Accept": "application/json"}
    clean_key = str(api_key or "").strip()
    if clean_key:
        headers["Authorization"] = f"Bearer {clean_key}"

    timeout = httpx.Timeout(float(timeout_sec or 10.0), connect=min(5.0, float(timeout_sec or 10.0)))
    endpoints = _candidate_model_endpoints(resolved_base)
    last_resp: httpx.Response | None = None
    used_endpoint = endpoints[0]

    async with httpx.AsyncClient(timeout=timeout, transport=transport, trust_env=is_cloud) as client:
        for idx, ep in enumerate(endpoints):
            used_endpoint = ep
            try:
                resp = await client.get(ep, headers=headers)
            except httpx.TimeoutException as exc:
                raise LLMError(
                    f"拉取模型列表超时（{timeout_sec:.0f} 秒）",
                    hint="请检查网络、代理设置，或确认目标网关已启动；也可直接手动输入模型名",
                    retryable=True,
                ) from exc
            except httpx.HTTPError as exc:
                raise LLMError(
                    f"无法连接接口地址（{exc.__class__.__name__}）",
                    hint=f"请检查 {resolved_base} 是否可达或本机服务是否已启动",
                ) from exc
            last_resp = resp
            if resp.status_code == 404 and idx + 1 < len(endpoints):
                continue
            break

    assert last_resp is not None
    if last_resp.status_code >= 400:
        if last_resp.status_code == 404:
            detail = _extract_upstream_detail(last_resp, api_key=clean_key)
            tail = f"：{detail}" if detail else ""
            raise LLMError(
                f"该接口未开放模型列表端点（HTTP 404）{tail}",
                hint="部分极简中转站关闭了 /models，可直接在「模型」输入框手动填写模型名称",
            )
        raise _http_error(last_resp, api_key=clean_key)

    try:
        payload = last_resp.json()
    except ValueError as exc:
        raise LLMError(
            "接口返回的不是有效 JSON",
            hint="请确认接口地址是否指向 OpenAI 兼容 API（通常以 /v1 结尾）",
        ) from exc

    models = parse_models_payload(payload)
    if not models:
        raise LLMError(
            "接口返回成功，但模型列表为空",
            hint="请检查该 API Key 是否有可用模型权限，或直接手动输入模型名称",
        )
    return {
        "ok": True,
        "base_url": resolved_base,
        "endpoint": used_endpoint,
        "count": len(models),
        "models": models,
        "ids": [m["id"] for m in models],
    }


class OpenAICompatProvider(LLMProvider):
    name = "openai_compat"
    label = "OpenAI 兼容接口"

    def __init__(self, *args: Any, transport: httpx.AsyncBaseTransport | None = None, **kw: Any) -> None:
        super().__init__(*args, **kw)
        self.transport = transport

    @property
    def preset_name(self) -> str:
        return str(self.cfg.get("preset") or "magpie")

    @property
    def preset(self) -> dict[str, str]:
        return PRESETS.get(self.preset_name, PRESETS["custom"])

    @property
    def base_url(self) -> str:
        return str(self.cfg.get("base_url") or self.preset["base_url"]).rstrip("/")

    @property
    def model(self) -> str:
        return str(self.cfg.get("model") or self.preset["model"])

    @property
    def api_key(self) -> str:
        return str(self.secrets.get("api_key") or "")

    @property
    def is_cloud(self) -> bool:
        host = urlparse(self.base_url).hostname
        return not is_loopback(host)

    @property
    def is_deepseek(self) -> bool:
        """DeepSeek 官方接口（预设或手填地址）。只有它认识 thinking 参数。"""
        host = (urlparse(self.base_url).hostname or "").lower()
        return host == "api.deepseek.com" or host.endswith(".deepseek.com")

    def ready(self) -> tuple[bool, str]:
        if not self.base_url:
            return False, "没有填写接口地址"
        if not self.model:
            return False, "没有填写模型名"
        if self.is_cloud and not self.api_key:
            return False, "没有填写 API Key"
        return True, f"{self.preset['label']} · {self.model}"

    async def complete_json(self, system: str, user: str, schema: dict[str, Any] | None = None, *,
                            max_tokens: int = 4096, temperature: float = 0.2, task: str | None = None,
                            context: dict[str, Any] | None = None) -> LLMResult:
        ok, why = self.ready()
        if not ok:
            raise LLMError(why, hint="在「智能体」页面填写接口地址、模型和 API Key")
        explicit_model = str(self.cfg.get("model") or "").strip()
        active_model = self.model
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        timeout = httpx.Timeout(float(self.cfg.get("timeout_sec") or 120), connect=10)
        t0 = time.perf_counter()
        # 本机回环网关（如 Magpie :3425 / Ollama）强制 trust_env=False，避免系统代理劫持回环请求
        raw_strict = self.cfg.get("strict_free_allowlist")
        strict_allowlist = [str(x).strip() for x in raw_strict if str(x or "").strip()] if isinstance(raw_strict, (list, tuple)) else None
        async with httpx.AsyncClient(timeout=timeout, transport=self.transport, trust_env=self.is_cloud) as client:
            discovered_models: list[str] | None = None
            if not self.is_cloud and self.preset_name == "magpie" and not explicit_model:
                discovered_models = await _fetch_local_models(client, self.base_url, headers)
                if discovered_models:
                    picked = pick_local_text_model(
                        discovered_models,
                        preferred=active_model,
                        strict_free_allowlist=strict_allowlist,
                        preset=self.preset_name,
                        base_url=self.base_url,
                    )
                    if strict_allowlist is not None and not picked:
                        raise LLMError(
                            "本地网关未发现命中免费白名单的可用模型，已拦截非白名单模型回退",
                            hint="请检查本机免费号池状态或确认 llm.free_model_allowlist 配置",
                            retryable=False,
                        )
                    if picked:
                        active_model = picked
            if strict_allowlist is not None and not _model_matches_free_allowlist(
                active_model, strict_allowlist, preset=self.preset_name, base_url=self.base_url
            ):
                raise LLMError(
                    f"零付费硬锁已拦截非白名单模型调用：{active_model}",
                    hint="后台自动批跑仅允许命中 llm.free_model_allowlist 的免费模型",
                    retryable=False,
                )
            body: dict[str, Any] = {"model": active_model, "temperature": temperature, "max_tokens": max_tokens,
                                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
            if self.cfg.get("json_mode", True):
                body["response_format"] = {"type": "json_object"}
            if self.is_deepseek:
                # DeepSeek 默认开启思考模式：推理内容计入 max_tokens，会把 JSON 截断，temperature 也不生效
                body["thinking"] = {"type": "enabled" if str(self.cfg.get("thinking") or "disabled") == "enabled"
                                    else "disabled"}
            try:
                resp = await client.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
                if (resp.status_code == 404 and not self.is_cloud
                        and ("knows no model" in resp.text.lower() or "model" in resp.text.lower())):
                    if discovered_models is None:
                        discovered_models = await _fetch_local_models(client, self.base_url, headers)
                    fallback_model = pick_local_text_model(
                        discovered_models or [],
                        preferred="",
                        strict_free_allowlist=strict_allowlist,
                        preset=self.preset_name,
                        base_url=self.base_url,
                    )
                    if strict_allowlist is not None and (not fallback_model or fallback_model == body["model"]):
                        raise LLMError(
                            f"免费白名单模型 {body['model']} 不可用（HTTP 404），且本地网关无其他免费白名单模型，已拦截付费模型回退",
                            hint="零付费守护已阻止 404 自动切向付费模型，系统将安全保留基础元数据",
                            retryable=False,
                        )
                    if fallback_model and fallback_model != body["model"]:
                        active_model = fallback_model
                        body["model"] = active_model
                        resp = await client.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
                if resp.status_code == 400 and any(k in body and k in resp.text for k in ("response_format", "thinking")):
                    for k in ("response_format", "thinking"):
                        if k in resp.text:
                            body.pop(k, None)
                    resp = await client.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
            except httpx.TimeoutException as exc:
                raise LLMError("模型接口超时", retryable=True) from exc
            except httpx.HTTPError as exc:
                raise LLMError(f"无法连接模型接口：{exc.__class__.__name__}", hint=f"检查地址 {self.base_url}") from exc
        latency = time.perf_counter() - t0
        if resp.status_code >= 400:
            raise _http_error(resp, api_key=self.api_key)
        try:
            data = resp.json()
            text = _extract_message_text(data["choices"][0]["message"].get("content"))
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise LLMError("模型接口返回格式不正确") from exc
        usage = data.get("usage") or {}
        tin, tout = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
        cost = estimate_cost(tin, tout, self.cfg.get("price_in_per_m", 0), self.cfg.get("price_out_per_m", 0))
        return LLMResult(text=text, usage={"input_tokens": tin, "output_tokens": tout}, cost=cost,
                         provider=self.name, model=str(data.get("model") or active_model), latency=latency)


def _extract_upstream_detail(resp: httpx.Response, *, api_key: str = "") -> str:
    try:
        data = resp.json()
    except ValueError:
        text = resp.text or ""
    else:
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, dict):
            text = str(err.get("message") or err.get("code") or "")
        elif isinstance(err, str):
            text = err
        elif isinstance(data, dict):
            text = str(data.get("message") or data.get("detail") or "")
        else:
            text = ""
    text = " ".join(text.split())
    if api_key:
        text = text.replace(api_key, "***")
    return text[:240]


def _http_error(resp: httpx.Response, *, api_key: str = "") -> LLMError:
    code = resp.status_code
    detail = _extract_upstream_detail(resp, api_key=api_key)
    tail = f"：{detail}" if detail else ""
    if code in (401, 403):
        return LLMError(f"API Key 无效或没有权限（HTTP {code}）{tail}", hint="检查 API Key 是否填写正确、是否已开通该模型")
    if code == 402:
        return LLMError(f"账户余额不足（HTTP 402）{tail}", hint="到服务商控制台充值")
    if code == 404:
        return LLMError(f"接口地址或模型不存在（HTTP 404）{tail}", hint="检查 base_url 和模型名")
    if code == 429:
        return LLMError(f"请求过于频繁或额度用完（HTTP 429）{tail}", hint="稍后再试，或调低并发", retryable=True)
    return LLMError(f"模型接口出错（HTTP {code}）{tail}", retryable=code >= 500)
