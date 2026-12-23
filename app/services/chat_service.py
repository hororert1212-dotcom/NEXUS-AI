"""Оркестрация AI-запросов: лимиты -> кредиты -> провайдер -> история.

Порядок операций:
1) атомарный резерв лимита, 2) резерв кредитов, 3) запрос к провайдеру,
4) фактическое списание / возврат резервов при ошибке.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Callable, Optional

from app.ai import capabilities, history, pricing, registry, router
from app.ai.providers.base import (
    ChatMessage,
    ContentPart,
    ProviderError,
    ProviderErrorKind,
)
from app.config import Settings
from app.database.models import AIModel, Dialog, User
from app.services import budgets, credits as credits_service
from app.services import limits as limits_service
from app.services import usage as usage_service

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

MAX_USER_TEXT = 8000  # символов, передаваемых провайдеру


async def _cancellable_provider_call(call, cancel_event: Optional[asyncio.Event], total_timeout: Optional[float]):
    """Отменяем только сетевой вызов, чтобы обычная ветка вернула резервы."""
    if cancel_event is None and total_timeout is None:
        return await call
    if cancel_event is not None and cancel_event.is_set():
        call.close()
        raise ProviderError(ProviderErrorKind.CANCELLED, "stopped by user")
    request = asyncio.ensure_future(call)
    stopper = asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None
    try:
        tasks = {request} | ({stopper} if stopper else set())
        done, _ = await asyncio.wait(tasks, timeout=total_timeout, return_when=asyncio.FIRST_COMPLETED)
        # Если результат и нажатие пришли одновременно, учитываем готовый ответ.
        if request in done:
            return await request
        if stopper is not None and stopper in done:
            raise ProviderError(ProviderErrorKind.CANCELLED, "stopped by user")
        raise ProviderError(ProviderErrorKind.TIMEOUT, "total request deadline exceeded")
    finally:
        for task in (request, stopper):
            if task is not None and not task.done():
                task.cancel()
        for task in (request, stopper):
            if task is not None:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task


@dataclass
class ChatOutcome:
    ok: bool
    text: str = ""
    model: Optional[AIModel] = None
    dialog_id: Optional[int] = None
    error_kind: Optional[str] = None       # для статистики
    user_error: Optional[str] = None       # сообщение пользователю
    credits_spent: Decimal = Decimal("0")
    latency_ms: Optional[float] = None
    tokens_in: int = 0
    tokens_out: int = 0
    warnings: list[str] = field(default_factory=list)
    first_part_delivered: bool = False  # первая часть уже показана в сообщении прогресса


def _format_retry(retry_at: Optional[datetime]) -> str:
    if retry_at is None:
        return ""
    delta = retry_at - datetime.utcnow()
    if delta.total_seconds() <= 0:
        return "скоро"
    minutes = int(delta.total_seconds() // 60)
    if minutes < 60:
        return f"через {minutes} мин"
    hours, m = divmod(minutes, 60)
    return f"через {hours} ч {m} мин"


async def _fail_limit(
    session: "AsyncSession",
    exc: limits_service.LimitExceeded,
) -> ChatOutcome:
    label = limits_service.CATEGORY_LABELS.get(exc.category, exc.category)
    if exc.denied:
        msg = (
            f"🚫 Категория «{label}» недоступна на вашем тарифе.\n"
            "Посмотрите раздел «💎 Подписки»."
        )
    else:
        when = _format_retry(exc.retry_at)
        limit_txt = "∞" if exc.limit < 0 else str(exc.limit)
        msg = f"⚡ Лимит «{label}» исчерпан ({limit_txt} за период)."
        if when:
            msg += f"\nВосстановление: {when}."
        msg += "\nЛимиты не накапливаются и сбрасываются автоматически."
    return ChatOutcome(ok=False, error_kind="limit_exceeded", user_error=msg)


async def handle_text(
    session: "AsyncSession",
    user: User,
    settings: Settings,
    text: str,
    *,
    kind: str = "chat",
    category: str = "messages",
    preferred_slug: Optional[str] = None,
    max_tokens: Optional[int] = None,
    max_user_text: int = MAX_USER_TEXT,
    on_reserved: Optional[Callable[[str, Decimal], None]] = None,
    on_delta: Optional[Callable[[str], None]] = None,
    on_estimate: Optional[Callable[[int, int, Decimal], None]] = None,
    dialog_override: Optional[Dialog] = None,
    payer_id: Optional[int] = None,
    stateless_messages: Optional[list[ChatMessage]] = None,
    require_preferred: bool = False,
    system_hint: Optional[str] = None,
    persona_key: Optional[str] = None,
    cancel_event: Optional[asyncio.Event] = None,
    total_timeout: Optional[float] = None,
) -> ChatOutcome:
    """Полный цикл текстового AI-запроса."""
    text = (text or "").strip()
    if not text:
        return ChatOutcome(ok=False, user_error="Пустое сообщение.")

    if dialog_override is not None and dialog_override.user_id != user.telegram_id:
        return ChatOutcome(ok=False, user_error="Диалог недоступен.")
    payer_id = payer_id if payer_id is not None else user.telegram_id
    plan = limits_service.effective_plan(user, settings).value
    task = capabilities.detect_task(text)
    if kind == "model_check" and require_preferred and preferred_slug:
        # Только диагностика может повторно проверить ранее недоступную модель.
        model, provider = await registry.get_model(session, preferred_slug)
        from app.ai.pricing import is_polza
        if not (model and provider and model.enabled and provider.enabled
                and is_polza(provider) and registry.is_configured(provider, settings)):
            return ChatOutcome(ok=False, error_kind="no_model", user_error="Модель недоступна.")
        try:
            registry.ensure_access(model, plan)
        except registry.ModelAccessError:
            return ChatOutcome(ok=False, error_kind="no_model", user_error="Модель недоступна на тарифе.")
        reason = "diagnostic"
    else:
        model, provider, reason = await router.pick_model(
            session, plan, settings, task=task, preferred_slug=preferred_slug
        )
    if model is None or provider is None:
        return ChatOutcome(ok=False, error_kind="no_model", user_error=reason)
    if require_preferred and preferred_slug and model.slug != preferred_slug:
        return ChatOutcome(ok=False, error_kind="no_model", user_error="Выбранная модель недоступна для вашего тарифа или провайдера.")
    try:
        nc_rate = await pricing.model_credit_rate(session, model)
    except pricing.PricingConfigurationError:
        return ChatOutcome(ok=False, error_kind="pricing_unconfigured", user_error="⚠️ Цена модели Polza не настроена. Обратитесь к владельцу бота.")

    if isinstance(nc_rate, pricing.PolzaRate):
        # Перед каждым запросом проверяем текущий тариф и дополнительные сборы.
        from app.ai.polza_catalog import CatalogError, fetch_catalog, parse_model
        try:
            from urllib.parse import urlsplit
            url = urlsplit(provider.base_url)
            if url.scheme != "https" or url.hostname != "polza.ai" or url.port not in (None, 443) or url.username or url.password:
                raise CatalogError("Небезопасный адрес провайдера")
            catalog = await fetch_catalog(registry.resolve_key(provider, settings) or "")
            nc_rate = parse_model(catalog.get(model.slug)).rate
        except (CatalogError, ValueError):
            return ChatOutcome(ok=False, error_kind="pricing_unconfigured", user_error="⚠️ Не удалось подтвердить текущую текстовую цену Polza или обнаружены дополнительные сборы. Запрос не отправлен.")

    # Резерв пятичасового лимита (атомарно)
    try:
        await limits_service.reserve(session, user.telegram_id, plan, category)
    except limits_service.LimitExceeded as exc:
        await session.commit()  # сохраняем созданный период, если он был
        return await _fail_limit(session, exc)
    await session.commit()  # фиксируем резерв до сетевого вызова

    # Резерв AI-кредитов (по оценке стоимости)
    dialog = None
    if stateless_messages is None:
        dialog = dialog_override or await history.get_or_create_active(session, user)
        # Личная настройка не затрагивает изолированные групповые диалоги.
        use_history = True
        if kind == "chat" and dialog_override is None:
            from app.services import personal_memory
            use_history = await personal_memory.enabled(session, user.telegram_id)
        if use_history:
            messages = await history.build_messages(
                session, dialog, text[:max_user_text], settings.ai_max_history
            )
            if kind == 'group_chat':
                messages = history.trim_group_context(messages)
        else:
            messages = [ChatMessage(role="system", content=history.SYSTEM_PROMPT),
                        ChatMessage(role="user", content=text[:max_user_text])]
    else:
        messages = list(stateless_messages)
    if kind == "chat" and dialog_override is None:
        from app.services import personas
        persona_key = await personas.get(session, 'private', user.telegram_id)
        persona_hint = personas.instruction(persona_key)
        if persona_hint:
            system_hint = (system_hint + " " if system_hint else "") + persona_hint
    if persona_key == 'bold' and messages and messages[0].role == 'system' and messages[0].content == history.SYSTEM_PROMPT:
        messages[0] = ChatMessage(role='system', content=history.BOLD_SYSTEM_PROMPT)
    if system_hint:
        messages.insert(1 if messages and messages[0].role == "system" else 0,
                        ChatMessage(role="system", content=system_hint[:1000]))
    est_in = sum(
        pricing.estimate_tokens(m.content if isinstance(m.content, str) else "")
        for m in messages
    )
    if isinstance(nc_rate, pricing.PolzaRate):
        # Запас на сериализацию сообщений и многобайтовый текст; это всё равно оценка.
        est_in = sum(len(m.content.encode("utf-8")) + 16 for m in messages if isinstance(m.content, str)) + 16
    est_out = max_tokens or settings.ai_default_max_tokens
    if isinstance(nc_rate, pricing.PolzaRate) and model.max_output:
        est_out = min(est_out, model.max_output)
    # Резервируем максимум выходных токенов, а не половину.
    _, est_credits = pricing.charge_for_model(model, est_in, est_out, 0, nc_rate, settings)
    reserved_credits = Decimal("0")
    if est_credits > 0:
        try:
            reserved_credits = await credits_service.reserve(
                session, payer_id, est_credits, reason=f"запрос {model.slug}, автор {user.telegram_id}"
            )
        except credits_service.InsufficientCredits:
            await limits_service.refund(session, user.telegram_id, category)
            await session.commit()
            return ChatOutcome(
                ok=False,
                error_kind="insufficient_credits",
                user_error=(
                    "🪙 Недостаточно AI-кредитов для этой модели.\n"
                    + (f"Баланс: {user.credits} NC. Пополните подпиской или отдельно."
                       if payer_id == user.telegram_id else "У плательщика недостаточно NC.")
                ),
            )
        await session.commit()

    # Бюджет сервиса (для платных операций)
    try:
        await budgets.ensure_can_spend(session, plan, settings)
    except budgets.BudgetExceeded as exc:
        if reserved_credits > 0:
            await credits_service.refund(
                session, payer_id, reserved_credits, "бюджет сервиса"
            )
        await limits_service.refund(session, user.telegram_id, category)
        await session.commit()
        return ChatOutcome(
            ok=False,
            error_kind="budget_exceeded",
            user_error=(
                "🛑 Сервис приостановил платные генерации: "
                f"достигнут {exc.period} бюджет."
            ),
        )

    # Квоты считают попытки вызова провайдера, включая ошибки API.
    from app.services import request_quotas
    try:
        await request_quotas.reserve(session, provider.id, user.telegram_id, owner=(plan == "owner"))
        await session.commit()
    except request_quotas.QuotaExceeded:
        await limits_service.refund(session, user.telegram_id, category)
        if reserved_credits > 0:
            await credits_service.refund(session, payer_id, reserved_credits, "лимит запросов")
        await session.commit()
        return ChatOutcome(ok=False, error_kind="request_quota", user_error="⚡ Лимит запросов исчерпан на 5 часов.")

    if on_reserved is not None:
        on_reserved(model.display_name, reserved_credits)

    output_chars = 0
    def report_estimate() -> None:
        if on_estimate is not None:
            output_tokens = max(1, output_chars // 3) if output_chars else 0
            _, estimate = pricing.charge_for_model(model, est_in, output_tokens, 0, nc_rate, settings)
            try:
                on_estimate(est_in, output_tokens, estimate)
            except Exception:
                logger.debug("Не удалось обновить оценку стоимости", exc_info=True)

    def report_delta(chunk: str) -> None:
        nonlocal output_chars
        output_chars += len(chunk)
        if on_delta is not None:
            on_delta(chunk)
        report_estimate()

    report_estimate()

    # Запрос к провайдеру
    import time

    start = time.perf_counter()
    adapter = registry.get_adapter(provider, settings)
    try:
        chat_method = adapter.chat
        stream_args = {}
        if provider.name == "ollama" and on_delta is not None and callable(getattr(adapter, "chat_stream", None)):
            chat_method = adapter.chat_stream
            stream_args["on_delta"] = report_delta
        result = await _cancellable_provider_call(
            chat_method(model.slug, messages,
                        max_tokens=est_out,
                        timeout=float(model.timeout_s or settings.request_timeout_s), **stream_args),
            cancel_event, total_timeout,
        )
    except ProviderError as exc:
        latency = (time.perf_counter() - start) * 1000
        # Возврат резервов: результат не предоставлен
        await limits_service.refund(session, user.telegram_id, category)
        if reserved_credits > 0:
            await credits_service.refund(
                session, payer_id, reserved_credits, "ошибка провайдера"
            )
        await usage_service.record_error(
            session,
            user=user,
            model=model,
            kind=kind,
            latency_ms=latency,
            error_kind=exc.kind.value,
            plan_at=plan,
        )
        await session.commit()
        logger.warning("Ошибка провайдера %s/%s: %s", provider.name, model.slug, exc.kind)
        return ChatOutcome(
            ok=False,
            error_kind=exc.kind.value,
            user_error=exc.user_message,
            model=model,
        )

    # Фактическое списание по тарифам модели
    # Если API не сообщил usage, используем оценку по тексту; для фото
    # приблизительная стоимость картинки учитывается отдельно.
    estimated_usage = result.usage.tokens_in <= 0 or (result.usage.tokens_out <= 0 and bool(result.text))
    if result.usage.tokens_in <= 0:
        result.usage.tokens_in = est_in
    if result.usage.tokens_out <= 0 and result.text:
        result.usage.tokens_out = (len(result.text.encode("utf-8")) + 16
                                   if isinstance(nc_rate, pricing.PolzaRate)
                                   else pricing.estimate_tokens(result.text))
    actual_usd, actual_credits = pricing.charge_for_model(
        model, result.usage.tokens_in, result.usage.tokens_out,
        result.usage.reasoning_tokens, nc_rate, settings,
    )
    spent = Decimal("0")
    if reserved_credits > 0:
        spent = await credits_service.settle(
            session,
            payer_id,
            reserved_credits,
            actual_credits,
            reason=f"фактическое списание {model.slug}",
        )
    await session.commit()

    answer = (result.text or "").strip()
    if not answer:
        # Пустой ответ — возвращаем лимит, это не результат
        await limits_service.refund(session, user.telegram_id, category)
        if spent > 0:
            await credits_service.refund(
                session, payer_id, spent, "пустой ответ модели"
            )
        await usage_service.record_error(
            session,
            user=user,
            model=model,
            kind=kind,
            latency_ms=result.latency_ms,
            error_kind="empty_response",
            plan_at=plan,
        )
        await session.commit()
        return ChatOutcome(
            ok=False,
            error_kind="empty_response",
            user_error="Модель вернула пустой ответ. Попробуйте ещё раз.",
            model=model,
        )

    # Сохраняем историю и статистику
    if dialog is not None:
        await history.append_exchange(
            session,
            dialog,
            text[:max_user_text],
            answer,
            model_slug=model.slug,
            tokens_in=result.usage.tokens_in,
            tokens_out=result.usage.tokens_out,
            credits_spent=spent,
        )
    await usage_service.record_success(
        session,
        user=user,
        model=model,
        kind=kind,
        latency_ms=result.latency_ms,
        tokens_in=result.usage.tokens_in,
        tokens_out=result.usage.tokens_out,
        cost_usd=actual_usd,
        credits=spent,
        plan_at=plan,
    )
    await session.commit()

    return ChatOutcome(
        ok=True,
        text=answer,
        model=model,
        dialog_id=dialog.id if dialog else None,
        credits_spent=spent,
        latency_ms=result.latency_ms,
        tokens_in=result.usage.tokens_in,
        tokens_out=result.usage.tokens_out,
        warnings=["Расход рассчитан приблизительно"] if estimated_usage else [],
    )


async def handle_vision(
    session: "AsyncSession",
    user: User,
    settings: Settings,
    image_b64: str,
    mime: str,
    prompt: str,
    *,
    category: str = "photo",
    max_tokens: Optional[int] = None,
    on_reserved: Optional[Callable[[str, Decimal], None]] = None,
) -> ChatOutcome:
    """Анализ изображения мультимодальной моделью."""
    prompt = (prompt or "").strip() or "Опиши изображение подробно."
    plan = limits_service.effective_plan(user, settings).value

    model, provider, reason = await router.pick_model(
        session, plan, settings, vision=True, task="vision"
    )
    if model is None or provider is None:
        return ChatOutcome(ok=False, error_kind="no_model", user_error=reason)
    # Фото тарифицируются отдельно и не входят в подтверждённую текстовую экономику Polza.
    if pricing.is_polza(provider):
        return ChatOutcome(ok=False, error_kind="pricing_unconfigured", user_error="⚠️ Анализ фото через Polza пока не подключён: цена изображений не настроена.")

    try:
        await limits_service.reserve(session, user.telegram_id, plan, category)
    except limits_service.LimitExceeded as exc:
        await session.commit()
        return await _fail_limit(session, exc)
    await session.commit()

    dialog = await history.get_or_create_active(session, user)
    history_text = await history.vision_user_text(prompt)
    messages: list[ChatMessage] = [
        ChatMessage(role="system", content=history.SYSTEM_PROMPT),
        ChatMessage(
            role="user",
            content=[
                ContentPart(type="text", text=prompt),
                ContentPart(type="image", data=image_b64, mime=mime),
            ],
        ),
    ]

    est_in = pricing.estimate_tokens(prompt) + 1200  # изображение ~ токены
    est_out = max_tokens or settings.ai_default_max_tokens
    nc_rate = await pricing.model_credit_rate(session, model)
    _, est_credits = pricing.charge_for_model(model, est_in, est_out, 0, nc_rate, settings)
    reserved_credits = Decimal("0")
    if est_credits > 0:
        try:
            reserved_credits = await credits_service.reserve(
                session, user.telegram_id, est_credits, reason=f"анализ фото {model.slug}"
            )
        except credits_service.InsufficientCredits:
            await limits_service.refund(session, user.telegram_id, category)
            await session.commit()
            return ChatOutcome(
                ok=False,
                error_kind="insufficient_credits",
                user_error="🪙 Недостаточно AI-кредитов для анализа фото.",
            )
        await session.commit()

    from app.services import request_quotas
    try:
        await request_quotas.reserve(session, provider.id, user.telegram_id, owner=(plan == "owner"))
        await session.commit()
    except request_quotas.QuotaExceeded:
        await limits_service.refund(session, user.telegram_id, category)
        if reserved_credits > 0:
            await credits_service.refund(session, user.telegram_id, reserved_credits, "лимит запросов")
        await session.commit()
        return ChatOutcome(ok=False, error_kind="request_quota", user_error="⚡ Лимит запросов исчерпан на 5 часов.")

    if on_reserved is not None:
        on_reserved(model.display_name, reserved_credits)

    import time

    start = time.perf_counter()
    adapter = registry.get_adapter(provider, settings)
    try:
        result = await adapter.chat(
            model.slug,
            messages,
            max_tokens=max_tokens or settings.ai_default_max_tokens,
            timeout=float(model.timeout_s or settings.request_timeout_s),
        )
    except ProviderError as exc:
        latency = (time.perf_counter() - start) * 1000
        await limits_service.refund(session, user.telegram_id, category)
        if reserved_credits > 0:
            await credits_service.refund(
                session, user.telegram_id, reserved_credits, "ошибка провайдера"
            )
        await usage_service.record_error(
            session, user=user, model=model, kind="vision",
            latency_ms=latency, error_kind=exc.kind.value, plan_at=plan,
        )
        await session.commit()
        return ChatOutcome(
            ok=False, error_kind=exc.kind.value, user_error=exc.user_message, model=model
        )

    estimated_usage = result.usage.tokens_in <= 0 or (result.usage.tokens_out <= 0 and bool(result.text))
    if result.usage.tokens_in <= 0:
        result.usage.tokens_in = est_in
    if result.usage.tokens_out <= 0 and result.text:
        result.usage.tokens_out = pricing.estimate_tokens(result.text)
    actual_usd, actual_credits = pricing.charge_for_model(
        model, result.usage.tokens_in, result.usage.tokens_out,
        result.usage.reasoning_tokens, nc_rate, settings,
    )
    spent = Decimal("0")
    if reserved_credits > 0:
        spent = await credits_service.settle(
            session, user.telegram_id, reserved_credits, actual_credits,
            reason=f"фактическое списание {model.slug}",
        )
    await session.commit()

    answer = (result.text or "").strip()
    if not answer:
        await limits_service.refund(session, user.telegram_id, category)
        if spent > 0:
            await credits_service.refund(
                session, user.telegram_id, spent, "пустой ответ модели"
            )
        await session.commit()
        return ChatOutcome(
            ok=False, error_kind="empty_response",
            user_error="Модель вернула пустой ответ. Попробуйте ещё раз.",
            model=model,
        )

    await history.append_exchange(
        session, dialog, history_text, answer, model_slug=model.slug,
        tokens_in=result.usage.tokens_in, tokens_out=result.usage.tokens_out,
        credits_spent=spent,
    )
    await usage_service.record_success(
        session, user=user, model=model, kind="vision",
        latency_ms=result.latency_ms,
        tokens_in=result.usage.tokens_in, tokens_out=result.usage.tokens_out,
        cost_usd=actual_usd, credits=spent, plan_at=plan,
    )
    await session.commit()
    return ChatOutcome(
        ok=True, text=answer, model=model, dialog_id=dialog.id,
        credits_spent=spent, latency_ms=result.latency_ms,
        tokens_in=result.usage.tokens_in, tokens_out=result.usage.tokens_out,
        warnings=["Расход рассчитан приблизительно"] if estimated_usage else [],
    )
