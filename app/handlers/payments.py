"""Платежи Telegram Stars: PreCheckoutQuery и SuccessfulPayment."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message, PreCheckoutQuery

from app.config import Settings
from app.database.models import User
from app.services import notifications
from app.services import payments as payments_service

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)
router = Router(name="payments")


@router.pre_checkout_query()
async def on_pre_checkout(
    pre_checkout_query: PreCheckoutQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    """Проверка перед списанием: сумма, валюта, назначение, владелец."""
    try:
        await payments_service.validate_precheckout(
            session, user, pre_checkout_query, settings
        )
    except payments_service.PaymentError as exc:
        logger.warning("PreCheckout отклонён: %s", exc)
        await pre_checkout_query.answer(ok=False, error_message=str(exc)[:200])
        return
    except Exception:  # noqa: BLE001
        logger.exception("Ошибка проверки платежа")
        await pre_checkout_query.answer(
            ok=False, error_message="Внутренняя ошибка проверки платежа"
        )
        return
    await pre_checkout_query.answer(ok=True)


@router.message(F.successful_payment)
async def on_successful_payment(
    message: Message,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    """Обработка успешного платежа (идемпотентно)."""
    payment = message.successful_payment
    outcome = await payments_service.process_successful_payment(
        session, user, payment, settings
    )

    texts = {
        "activated": f"✅ {outcome.message}",
        "duplicate": "ℹ️ Этот платёж уже был обработан.",
        "pending": f"⏳ {outcome.message}",
        "needs_refund": (
            "⚠️ Оплата получена, но активация невозможна. "
            "Требуется возврат — сообщите владельцу через /paysupport."
        ),
        "rejected": f"❌ {outcome.message}",
    }
    await message.answer(texts.get(outcome.status, outcome.message))

    # Уведомление владельцу о платеже / проблеме
    if outcome.status in {"activated", "pending", "needs_refund"}:
        plan = outcome.plan.upper()
        alert = (
            f"💰 Платёж: {plan} от {user.first_name or user.telegram_id} "
            f"(ID {user.telegram_id}) — {payment.total_amount} ⭐\n"
            f"Статус: {outcome.status}"
        )
        await notifications.notify_owner(
            message.bot,
            alert,
            session=session,
            key=f"payment:{payment.telegram_payment_charge_id}",
            window=None,  # платёж уведомляем всегда один раз по charge_id
        )


@router.message(Command("paysupport"))
async def cmd_pay_support(
    message: Message,
    session: "AsyncSession",
    user: User,
) -> None:
    """Проблема с оплатой — быстрое создание обращения."""
    from app.services import support as support_service

    ticket = await support_service.create_ticket(
        session,
        user,
        category="payment",
        description=(
            "Проблема с оплатой (команда /paysupport).\n"
            "Опишите ситуацию: что покупали, когда, что пошло не так."
        ),
    )
    await message.answer(
        f"🎫 Обращение №{ticket.number} создано (категория: оплата).\n"
        "Опишите проблему — сотрудник ответит в этом чате."
    )

    # Уведомление владельцу
    await notifications.notify_owner(
        message.bot,
        f"🎫 Новое обращение №{ticket.number} — проблема с оплатой "
        f"от {user.first_name or user.telegram_id} (ID {user.telegram_id})",
        session=session,
        key=f"ticket_new:{ticket.number}",
        window=None,
    )
