"""openai_compat 提供方：任意 OpenAI 兼容的 /chat/completions 接口（严格锁模，绝不自动换模或盲选模型）。"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from bureau.core.security import is_loopback
from bureau.llm.base import LLMError, LLMProvider, LLMResult, encode_image_base64, estimate_cost

PRESETS: dict[str, dict[str, str]] = {
    # 置顶：本机 Magpie 网关与禾杨算力（Copyright (c) 2026 绍兴市柯桥区禾杨智绘软件开发工作室 & Merziller）
    # 所有预设不硬编码默认付费模型名，避免留空误触发计费或隐式换模；请通过「拉取模型列表」手工挑选或直接填写具体模型名
    "magpie": {
        "label": "Magpie（本机网关 · http://127.0.0.1:3425/v1）",
        "base_url": "http://127.0.0.1:3425/v1",
        "model": "",
    },
    "heyang": {
        "label": "禾杨算力（https://api.heyangai.com/v1）",
        "base_url": "https://api.heyangai.com/v1",
        "model": "",
    },
    # 官方文档（api-docs.deepseek.com）：OpenAI 格式的 base_url 不带 /v1
    "deepseek": {
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com",
        "model": "",
    },
    "dashscope": {
        "label": "通义千问（DashScope 兼容模式）",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "",
    },
    "moonshot": {
        "label": "Kimi（月之暗面）",
        "base_url": "https://api.moonshot.cn/v1",
        "model": "",
    },
    "zhipu": {
        "label": "智谱 GLM",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "",
    },
    "siliconflow": {
        "label": "硅基流动",
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "",
    },
    "openrouter": {
        "label": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "",
    },
    "ollama": {
        "label": "本地 Ollama",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "",
    },
    "custom": {
        "label": "自定义",
        "base_url": "",
        "model": "",
    },
}

MODEL_REQUIRED_MSG = "请先在智能体页面选择或填写具体模型名"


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
    """实时拉取 OpenAI 兼容接口的 /models 清单（仅用于界面供用户手工挑选，绝不自动盲选）。"""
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
        raise _http_error(last_resp, api_key=clean_key, base_url=resolved_base)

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
        return str(self.cfg.get("preset") or "magpie").strip()

    @property
    def preset(self) -> dict[str, str]:
        return PRESETS.get(self.preset_name, PRESETS["custom"])

    @property
    def base_url(self) -> str:
        return str(self.cfg.get("base_url") or self.preset["base_url"]).strip().rstrip("/")

    @property
    def model(self) -> str:
        """严格锁模：仅认用户显式填写的模型名，绝不回退默认付费模型名或自动盲选。"""
        return str(self.cfg.get("model") or "").strip()

    @property
    def api_key(self) -> str:
        return str(self.secrets.get("api_key") or "").strip()

    @property
    def is_cloud(self) -> bool:
        host = urlparse(self.base_url).hostname
        return not is_loopback(host)

    @property
    def supports_vision(self) -> bool:
        return True

    @property
    def is_deepseek(self) -> bool:
        """DeepSeek 官方接口（预设或手填地址）。只有它认识 thinking 参数。"""
        host = (urlparse(self.base_url).hostname or "").lower()
        return host == "api.deepseek.com" or host.endswith(".deepseek.com")

    def ready(self) -> tuple[bool, str]:
        if not self.base_url:
            return False, "没有填写接口地址"
        if not self.model:
            return False, MODEL_REQUIRED_MSG
        if self.is_cloud and not self.api_key:
            return False, "没有填写 API Key"
        return True, f"{self.preset['label']} · {self.model}"

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    async def complete_json(self, system: str, user: str, schema: dict[str, Any] | None = None, *,
                            max_tokens: int = 4096, temperature: float = 0.2, task: str | None = None,
                            context: dict[str, Any] | None = None) -> LLMResult:
        ok, why = self.ready()
        if not ok:
            raise LLMError(why, hint="请在「智能体」页面填写接口地址、具体模型名与 API Key（本机网关可不填密钥）")
        active_model = self.model
        headers = self._headers()
        timeout = httpx.Timeout(float(self.cfg.get("timeout_sec") or 120), connect=10)
        body: dict[str, Any] = {
            "model": active_model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if self.cfg.get("json_mode", True):
            body["response_format"] = {"type": "json_object"}
        if self.is_deepseek:
            # DeepSeek 默认开启思考模式：推理内容计入 max_tokens，会把 JSON 截断，temperature 也不生效
            body["thinking"] = {"type": "enabled" if str(self.cfg.get("thinking") or "disabled") == "enabled"
                                else "disabled"}
        t0 = time.perf_counter()
        # 本机回环网关（如 Magpie :3425 / Ollama）强制 trust_env=False，避免系统代理劫持回环请求
        async with httpx.AsyncClient(timeout=timeout, transport=self.transport, trust_env=self.is_cloud) as client:
            try:
                resp = await client.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
                # 严格锁模：404 绝不查 /models 换模重试！仅在 400 明确拒绝 response_format / thinking 参数时对同一模型去掉该参数重试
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
            raise _http_error(resp, api_key=self.api_key, model=active_model, base_url=self.base_url)
        try:
            data = resp.json()
            text = _extract_message_text(data["choices"][0]["message"].get("content"))
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise LLMError("模型接口返回格式不正确") from exc
        usage = data.get("usage") or {}
        tin, tout = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
        cost = estimate_cost(tin, tout, self.cfg.get("price_in_per_m", 0), self.cfg.get("price_out_per_m", 0))
        return LLMResult(
            text=text,
            usage={"input_tokens": tin, "output_tokens": tout},
            cost=cost,
            provider=self.name,
            model=str(data.get("model") or active_model),
            latency=latency,
        )

    async def complete_vision(self, image_path: Path, prompt: str, *, max_tokens: int = 4096) -> LLMResult:
        """按当前所选 OpenAI 兼容网关的 base_url + model + api_key 发送标准 multimodal image_url 请求。"""
        ok, why = self.ready()
        if not ok:
            raise LLMError(why, hint="请在「智能体」页面填写完整的视觉模型接口地址与模型名")
        mime, b64 = await asyncio.to_thread(encode_image_base64, Path(image_path))
        active_model = self.model
        body: dict[str, Any] = {
            "model": active_model,
            "temperature": 0,
            "max_tokens": max_tokens,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                    ],
                }
            ],
        }
        if self.is_deepseek:
            body["thinking"] = {"type": "disabled"}
        headers = self._headers()
        timeout = httpx.Timeout(float(self.cfg.get("timeout_sec") or 90), connect=10)
        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=timeout, transport=self.transport, trust_env=self.is_cloud) as client:
            try:
                resp = await client.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
                if resp.status_code == 400 and "thinking" in body and "thinking" in resp.text:
                    body.pop("thinking", None)
                    resp = await client.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
            except httpx.TimeoutException as exc:
                raise LLMError("视觉模型接口超时", retryable=True) from exc
            except httpx.HTTPError as exc:
                raise LLMError(f"无法连接视觉模型接口：{exc.__class__.__name__}", hint=f"检查地址 {self.base_url}") from exc
        latency = time.perf_counter() - t0
        if resp.status_code >= 400:
            raise _http_error(resp, api_key=self.api_key, model=active_model, base_url=self.base_url)
        try:
            data = resp.json()
            text = _extract_message_text(data["choices"][0]["message"].get("content")).strip()
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise LLMError("视觉模型接口返回格式不正确") from exc
        usage = data.get("usage") or {}
        tin, tout = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
        cost = estimate_cost(tin, tout, self.cfg.get("price_in_per_m", 0), self.cfg.get("price_out_per_m", 0))
        return LLMResult(
            text=text,
            usage={"input_tokens": tin, "output_tokens": tout},
            cost=cost,
            provider=self.name,
            model=str(data.get("model") or active_model),
            latency=latency,
        )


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


def _http_error(
    resp: httpx.Response,
    *,
    api_key: str = "",
    model: str = "",
    base_url: str = "",
) -> LLMError:
    code = resp.status_code
    detail = _extract_upstream_detail(resp, api_key=api_key)
    tail = f"：{detail}" if detail else ""
    if code in (401, 403):
        return LLMError(f"API Key 无效或没有权限（HTTP {code}）{tail}", hint="检查 API Key 是否填写正确、是否已开通该模型")
    if code == 402:
        return LLMError(f"账户余额不足（HTTP 402）{tail}", hint="到服务商控制台充值")
    if code == 404:
        ctx_parts: list[str] = []
        if model:
            ctx_parts.append(f"模型：{model}")
        if base_url:
            ctx_parts.append(f"网关：{base_url}")
        ctx_str = f"（{'，'.join(ctx_parts)}）" if ctx_parts else ""
        return LLMError(
            f"接口地址或所选模型不存在（HTTP 404）{ctx_str}{tail}",
            hint="严格锁模模式不会自动切换其他模型；请核对接口地址并重新选择或填写可用模型名",
        )
    if code == 429:
        return LLMError(f"请求过于频繁或额度用完（HTTP 429）{tail}", hint="稍后再试，或调低并发", retryable=True)
    return LLMError(f"模型接口出错（HTTP {code}）{tail}", retryable=code >= 500)
