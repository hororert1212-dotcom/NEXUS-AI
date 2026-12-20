"""Провайдер OpenAI-совместимого API (OpenAI, DeepSeek, Gemini, Groq,
OpenRouter, Mistral, Ollama и другие совместимые серверы).

Реализация по официальной спецификации Chat Completions API:
POST {base_url}/chat/completions, Authorization: Bearer <key>.
"""

from __future__ import annotations

import json
import time
from typing import Callable, Optional

import httpx

from app.ai.providers.base import (
    BaseProvider,
    ChatMessage,
    ChatResult,
    ContentPart,
    HealthResult,
    ProviderError,
    ProviderErrorKind,
    Usage,
)

from app.core.logging import redact


def _classify_status(status_code: int, body: str) -> ProviderErrorKind:
    lowered = (body or "").lower()
    if status_code in (401, 403):
        return ProviderErrorKind.AUTH
    if status_code == 429:
        if any(m in lowered for m in ("quota", "billing", "insufficient", "credit")):
            return ProviderErrorKind.QUOTA
        return ProviderErrorKind.RATE_LIMIT
    if status_code in (400, 404, 413, 422):
        return ProviderErrorKind.BAD_REQUEST
    if status_code >= 500:
        return ProviderErrorKind.UNAVAILABLE
    return ProviderErrorKind.UNKNOWN


def _to_payload(messages: list[ChatMessage]) -> list[dict]:
    """Преобразует универсальные сообщения в формат Chat Completions."""
    payload: list[dict] = []
    for msg in messages:
        if isinstance(msg.content, str):
            payload.append({"role": msg.role, "content": msg.content})
            continue
        parts: list[dict] = []
        for part in msg.content:
            if part.type == "text":
                parts.append({"type": "text", "text": part.text or ""})
            elif part.type == "image":
                url = f"data:{part.mime or 'image/jpeg'};base64,{part.data}"
                parts.append({"type": "image_url", "image_url": {"url": url}})
        payload.append({"role": msg.role, "content": parts})
    return payload


class OpenAICompatibleProvider(BaseProvider):
    kind = "openai_compatible"

    def __init__(
        self,
        base_url: str,
        api_key: Optional[str],
        timeout: float = 60.0,
        extra_headers: Optional[dict] = None,
    ):
        super().__init__(base_url, api_key, timeout)
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if extra_headers:
            headers.update(extra_headers)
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
        body = {
            "model": model,
            "messages": _to_payload(messages),
            "max_tokens": max_tokens,
            "stream": False,
        }
        start = time.perf_counter()
        try:
            response = await self._client.post(
                "/chat/completions",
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
                _classify_status(response.status_code, detail),
                detail,
                status_code=response.status_code,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(
                ProviderErrorKind.UNKNOWN, "invalid JSON response"
            ) from exc

        choices = data.get("choices") or []
        if not choices:
            raise ProviderError(ProviderErrorKind.UNKNOWN, "empty choices")
        message = choices[0].get("message") or {}
        text = message.get("content") or ""
        if isinstance(text, list):  # редкий вариант: список частей
            text = "".join(
                p.get("text", "") for p in text if isinstance(p, dict)
            )

        usage_raw = data.get("usage") or {}
        reasoning = 0
        details = usage_raw.get("completion_tokens_details") or {}
        if isinstance(details, dict):
            reasoning = int(details.get("reasoning_tokens") or 0)

        return ChatResult(
            text=text,
            usage=Usage(
                tokens_in=int(usage_raw.get("prompt_tokens") or 0),
                tokens_out=int(usage_raw.get("completion_tokens") or 0),
                reasoning_tokens=reasoning,
            ),
            model_raw=str(data.get("model") or model),
            latency_ms=latency,
            finish_reason=choices[0].get("finish_reason"),
        )

    async def chat_stream(
        self, model: str, messages: list[ChatMessage], *,
        on_delta: Callable[[str], None], max_tokens: int = 2048,
        timeout: Optional[float] = None,
    ) -> ChatResult:
        """Поток OpenAI-compatible SSE; частичный ответ не считается успехом."""
        body = {"model": model, "messages": _to_payload(messages),
                "max_tokens": max_tokens, "stream": True,
                "stream_options": {"include_usage": True}}
        started = time.perf_counter()
        parts: list[str] = []
        usage = Usage()
        finished = False
        finish_reason = None
        model_raw = model
        try:
            async with self._client.stream("POST", "/chat/completions", json=body,
                                           timeout=timeout or self.timeout) as response:
                if response.status_code >= 400:
                    content = await response.aread()
                    detail = redact(content.decode("utf-8", errors="replace"))[:400]
                    raise ProviderError(_classify_status(response.status_code, detail), detail,
                                        status_code=response.status_code)
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data_line = line[5:].strip()
                    if data_line == "[DONE]":
                        finished = True
                        break
                    if not data_line:
                        continue
                    try:
                        data = json.loads(data_line)
                        if not isinstance(data, dict):
                            raise ValueError("invalid event")
                        if data.get("error"):
                            raise ProviderError(ProviderErrorKind.UNKNOWN, "stream error")
                        model_raw = str(data.get("model") or model_raw)
                        raw = data.get("usage") or {}
                        if raw:
                            usage = Usage(tokens_in=int(raw.get("prompt_tokens") or 0),
                                          tokens_out=int(raw.get("completion_tokens") or 0))
                        for choice in data.get("choices") or []:
                            delta = (choice.get("delta") or {}).get("content") or ""
                            if isinstance(delta, str) and delta:
                                parts.append(delta)
                                try:
                                    on_delta(delta)
                                except Exception:
                                    pass  # отображение не влияет на расчёт запроса
                            if choice.get("finish_reason"):
                                finish_reason = str(choice["finish_reason"])
                    except (ValueError, TypeError, AttributeError) as exc:
                        raise ProviderError(ProviderErrorKind.UNKNOWN, "invalid stream event") from exc
        except httpx.TimeoutException as exc:
            raise ProviderError(ProviderErrorKind.TIMEOUT, "request timed out") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, redact(str(exc))) from exc
        if not finished:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, "stream interrupted")
        return ChatResult(text="".join(parts), usage=usage, model_raw=model_raw,
                          latency_ms=(time.perf_counter() - started) * 1000,
                          finish_reason=finish_reason)

    async def list_models(self) -> list[str]:
        try:
            response = await self._client.get("/models", timeout=15.0)
        except httpx.TimeoutException as exc:
            raise ProviderError(ProviderErrorKind.TIMEOUT, "models timeout") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                ProviderErrorKind.UNAVAILABLE, redact(str(exc))
            ) from exc
        if response.status_code >= 400:
            detail = redact(response.text)[:300]
            raise ProviderError(
                _classify_status(response.status_code, detail),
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
        if not self.api_key and "localhost" not in self.base_url and "127.0.0.1" not in self.base_url:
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
