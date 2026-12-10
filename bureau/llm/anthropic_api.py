"""anthropic 提供方：Anthropic Messages API（base_url 可改；支持本机回环识别与多模态识图）。"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from bureau.core.security import is_loopback
from bureau.llm.base import LLMError, LLMProvider, LLMResult, encode_image_base64, estimate_cost
from bureau.llm.openai_compat import MODEL_REQUIRED_MSG, _http_error


class AnthropicProvider(LLMProvider):
    name = "anthropic"
    label = "Anthropic Messages API"

    def __init__(self, *args: Any, transport: httpx.AsyncBaseTransport | None = None, **kw: Any) -> None:
        super().__init__(*args, **kw)
        self.transport = transport

    @property
    def base_url(self) -> str:
        raw = str(self.cfg.get("base_url") or "https://api.anthropic.com").strip().rstrip("/")
        if raw.lower().endswith("/v1"):
            raw = raw[:-3].rstrip("/")
        return raw

    @property
    def model(self) -> str:
        return str(self.cfg.get("model") or "").strip()

    @property
    def api_key(self) -> str:
        return str(self.secrets.get("api_key") or "").strip()

    @property
    def is_cloud(self) -> bool:
        """当 base_url 为本机回环地址时识别为本地，而非强制视作云端。"""
        host = urlparse(self.base_url).hostname
        return not is_loopback(host)

    @property
    def supports_vision(self) -> bool:
        return True

    def ready(self) -> tuple[bool, str]:
        if not self.base_url:
            return False, "没有填写接口地址"
        if not self.model:
            return False, MODEL_REQUIRED_MSG
        if self.is_cloud and not self.api_key:
            return False, "没有填写 API Key"
        return True, f"Anthropic · {self.model}"

    def _headers(self) -> dict[str, str]:
        headers = {"anthropic-version": "2023-06-01", "content-type": "application/json"}
        if self.api_key:
            headers["x-api-key"] = self.api_key
        return headers

    async def complete_json(self, system: str, user: str, schema: dict[str, Any] | None = None, *,
                            max_tokens: int = 4096, temperature: float = 0.2, task: str | None = None,
                            context: dict[str, Any] | None = None) -> LLMResult:
        ok, why = self.ready()
        if not ok:
            raise LLMError(why, hint="在「智能体」页面填写 Anthropic 接口地址、模型名与 API Key")
        body = {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        headers = self._headers()
        t0 = time.perf_counter()
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(float(self.cfg.get("timeout_sec") or 120), connect=10),
            transport=self.transport,
            trust_env=self.is_cloud,
        ) as client:
            try:
                resp = await client.post(f"{self.base_url}/v1/messages", json=body, headers=headers)
            except httpx.TimeoutException as exc:
                raise LLMError("Anthropic 接口超时", retryable=True) from exc
            except httpx.HTTPError as exc:
                raise LLMError(f"无法连接 Anthropic 接口：{exc.__class__.__name__}") from exc
        if resp.status_code >= 400:
            raise _http_error(resp, api_key=self.api_key, model=self.model, base_url=self.base_url)
        try:
            data = resp.json()
            text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        except (ValueError, TypeError) as exc:
            raise LLMError("Anthropic 接口返回格式不正确") from exc
        usage = data.get("usage") or {}
        tin, tout = int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)
        return LLMResult(
            text=text,
            usage={"input_tokens": tin, "output_tokens": tout},
            cost=estimate_cost(tin, tout, self.cfg.get("price_in_per_m", 0), self.cfg.get("price_out_per_m", 0)),
            provider=self.name,
            model=str(data.get("model") or self.model),
            latency=time.perf_counter() - t0,
        )

    async def complete_vision(self, image_path: Path, prompt: str, *, max_tokens: int = 4096) -> LLMResult:
        """按 Anthropic Messages API 标准发送 base64 image content block 识图。"""
        ok, why = self.ready()
        if not ok:
            raise LLMError(why, hint="在「智能体」页面填写完整的 Anthropic 视觉模型配置")
        mime, b64 = await asyncio.to_thread(encode_image_base64, Path(image_path))
        body = {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": 0,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": mime,
                                "data": b64,
                            },
                        },
                        {"type": "text", "text": prompt},
                    ],
                }
            ],
        }
        headers = self._headers()
        t0 = time.perf_counter()
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(float(self.cfg.get("timeout_sec") or 90), connect=10),
            transport=self.transport,
            trust_env=self.is_cloud,
        ) as client:
            try:
                resp = await client.post(f"{self.base_url}/v1/messages", json=body, headers=headers)
            except httpx.TimeoutException as exc:
                raise LLMError("Anthropic 视觉接口超时", retryable=True) from exc
            except httpx.HTTPError as exc:
                raise LLMError(f"无法连接 Anthropic 视觉接口：{exc.__class__.__name__}") from exc
        if resp.status_code >= 400:
            raise _http_error(resp, api_key=self.api_key, model=self.model, base_url=self.base_url)
        try:
            data = resp.json()
            text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text").strip()
        except (ValueError, TypeError) as exc:
            raise LLMError("Anthropic 视觉接口返回格式不正确") from exc
        usage = data.get("usage") or {}
        tin, tout = int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)
        return LLMResult(
            text=text,
            usage={"input_tokens": tin, "output_tokens": tout},
            cost=estimate_cost(tin, tout, self.cfg.get("price_in_per_m", 0), self.cfg.get("price_out_per_m", 0)),
            provider=self.name,
            model=str(data.get("model") or self.model),
            latency=time.perf_counter() - t0,
        )
