"""Нативный провайдер Anthropic Claude (Messages API).

POST {base_url}/v1/messages
Заголовки: x-api-key, anthropic-version: 2023-06-01
"""

from __future__ import annotations

import time
from typing import Optional

import httpx

from app.ai.providers.base import (
    BaseProvider,
    ChatMessage,
    ChatResult,
    HealthResult,
    ProviderError,
    ProviderErrorKind,
    Usage,
)
from app.core.logging import redact

ANTHROPIC_VERSION = "2023-06-01"


def _classify(status_code: int, body: str) -> ProviderErrorKind:
    lowered = (body or "").lower()
    if status_code in (401, 403):
        return ProviderErrorKind.AUTH
    if status_code == 429:
        if any(m in lowered for m in ("quota", "billing", "credit")):
            return ProviderErrorKind.QUOTA
        return ProviderErrorKind.RATE_LIMIT
    if status_code in (400, 404, 413, 422):
        return ProviderErrorKind.BAD_REQUEST
    if status_code >= 500:
        return ProviderErrorKind.UNAVAILABLE
    return ProviderErrorKind.UNKNOWN


def _to_payload(messages: list[ChatMessage]) -> tuple[Optional[str], list[dict]]:
    """Системный промпт выделяется отдельно (требование API Anthropic)."""
    system_parts: list[str] = []
    converted: list[dict] = []
    for msg in messages:
        if msg.role == "system":
            if isinstance(msg.content, str):
                system_parts.append(msg.content)
            continue
        if isinstance(msg.content, str):
            converted.append({"role": msg.role, "content": msg.content})
            continue
        blocks: list[dict] = []
        for part in msg.content:
            if part.type == "text":
                blocks.append({"type": "text", "text": part.text or ""})
            elif part.type == "image":
                blocks.append(
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": part.mime or "image/jpeg",
                            "data": part.data or "",
                        },
                    }
                )
        converted.append({"role": msg.role, "content": blocks})
    system = "\n\n".join(system_parts) if system_parts else None
    return system, converted


class AnthropicProvider(BaseProvider):
    kind = "anthropic"

    def __init__(self, base_url: str, api_key: Optional[str], timeout: float = 60.0):
        super().__init__(base_url, api_key, timeout)
        headers = {
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        }
        if api_key:
            headers["x-api-key"] = api_key
        self._client = httpx.AsyncClient(
            base_url=self.base_url, headers=headers, timeout=timeout
        )

    async def chat(
        self,
        model: str,
        messages: list[ChatMessage],
        *,
        max_tokens: int = 2048,
        timeout: Optional[float] = None,
    ) -> ChatResult:
        system, payload_messages = _to_payload(messages)
        body: dict = {
            "model": model,
            "messages": payload_messages,
            "max_tokens": max(1, max_tokens),
        }
        if system:
            body["system"] = system

        start = time.perf_counter()
        try:
            response = await self._client.post(
                "/v1/messages",
                json=body,
                timeout=timeout or self.timeout,
            )
        except httpx.TimeoutException as exc:
            raise ProviderError(ProviderErrorKind.TIMEOUT, "request timed out") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                ProviderErrorKind.UNAVAILABLE, redact(str(exc))
            ) from exc

        latency = (time.perf_counter() - start) * 1000
        if response.status_code >= 400:
            detail = redact(response.text)[:400]
            raise ProviderError(
                _classify(response.status_code, detail),
                detail,
                status_code=response.status_code,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(
                ProviderErrorKind.UNKNOWN, "invalid JSON response"
            ) from exc

        blocks = data.get("content") or []
        text = "".join(
            b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"
        )
        usage_raw = data.get("usage") or {}
        return ChatResult(
            text=text,
            usage=Usage(
                tokens_in=int(usage_raw.get("input_tokens") or 0),
                tokens_out=int(usage_raw.get("output_tokens") or 0),
            ),
            model_raw=str(data.get("model") or model),
            latency_ms=latency,
            finish_reason=data.get("stop_reason"),
        )

    async def list_models(self) -> list[str]:
        try:
            response = await self._client.get("/v1/models", timeout=15.0)
        except httpx.TimeoutException as exc:
            raise ProviderError(ProviderErrorKind.TIMEOUT, "models timeout") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                ProviderErrorKind.UNAVAILABLE, redact(str(exc))
            ) from exc
        if response.status_code >= 400:
            detail = redact(response.text)[:300]
            raise ProviderError(
                _classify(response.status_code, detail),
                detail,
                status_code=response.status_code,
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(ProviderErrorKind.UNKNOWN, "invalid JSON") from exc
        items = data.get("data") or []
        return [str(item.get("id")) for item in items if item.get("id")]

    async def healthcheck(self) -> HealthResult:
        if not self.api_key:
            return HealthResult(ok=False, error="api_key: ключ не задан")
        return await super().healthcheck()

    async def aclose(self) -> None:
        await self._client.aclose()

    def close(self) -> None:
        try:
            import asyncio

            loop = asyncio.get_running_loop()
            loop.create_task(self._client.aclose())
        except RuntimeError:
            pass
