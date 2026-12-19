"""Подписки: тарифы, покупка за Telegram Stars, промокоды."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.config import Settings
from app.database.models import User
from app.keyboards.user import plans_kb, subscriptions_kb
from app.services import settings_service
from app.services import subscriptions as subs_service
from app.states import PromoStates
from app.utils.formatting import format_credits, plan_label

if TYPE_CHECKING:  # noqa: ANN001
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)
router = Router(name="subscriptions")

PLANS_INFO = {
    "free": {
        "title": "🆓 FREE",
        "price": "0 ⭐",
        "lines": [
            "Бессрочный",
            "Бесплатные нейросети",
            "Базовые лимиты",
            "0 премиальных AI-кредитов",
        ],
    },
    "trial": {
        "title": "🎁 TRIAL",
        "price": "9 ⭐ (однократно)",
        "lines": [
            "7 дней (168 часов)",
            "5000 AI-кредитов",
            "Повышенные лимиты",
            "Только для новых пользователей",
            "Без автопродления",
        ],
    },
    "premium": {
        "title": "💎 PREMIUM",
        "price": "99 ⭐ / 30 дней",
        "lines": [
            "60000 AI-кредитов",
            "Расширенные лимиты",
            "Доступ к платным моделям",
            "Высокий приоритет",
        ],
    },
    "pro": {
        "title": "👑 PRO",
        "price": "249 ⭐ / 30 дней",
        "lines": [
            "160000 AI-кредитов",
            "Максимальные лимиты",
            "Расширенный набор моделей",
            "Максимальный приоритет",
        ],
    },
}


async def _edit(callback: CallbackQuery, text: str, markup=None) -> None:
    try:
        await callback.message.edit_text(text, reply_markup=markup)
        await callback.answer()
    except TelegramBadRequest as exc:
        if "not modified" not in str(exc):
            await callback.message.answer(text, reply_markup=markup)
        await callback.answer()


async def show_subscriptions(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    from app.services.limits import effective_plan

    plan = effective_plan(user, settings)
    promo = await settings_service.trial_promo_enabled(session)
    trial_ok = promo and subs_service.trial_eligible(user, settings)
    payments_on = await settings_service.payments_enabled(session)

    time_left = subs_service.format_time_left(user.plan_expires_at)
    text = (
        "💎 <b>Подписки NEXUS AI</b>\n\n"
        f"Текущий тариф: <b>{plan_label(plan)}</b>\n"
        f"Действует до: {user.plan_expires_at.strftime('%d.%m.%Y %H:%M') if user.plan_expires_at else '—'} UTC"
        f" ({time_left})\n"
        f"AI-кредиты: {format_credits(user.credits)} NC\n"
        f"TRIAL: {'использован' if user.trial_used else 'доступен'}\n\n"
        "<b>Тарифы:</b>\n"
    )
    for key in ("free", "trial", "premium", "pro"):
        info = PLANS_INFO[key]
        text += f"\n{info['title']} — {info['price']}\n"
        for line in info["lines"]:
            text += f"  • {line}\n"
    if not payments_on:
        text += "\n⚠️ <i>Платежи временно отключены владельцем для тестирования.</i>"
    await _edit(
        callback, text, subscriptions_kb(trial_ok, payments_on, promo_active=promo)
    )


@router.callback_query(F.data == "m:subs")
async def cb_subs(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    await show_subscriptions(callback, session, user, settings)


@router.callback_query(F.data == "m:trial")
async def cb_trial(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    await show_subscriptions(callback, session, user, settings)


@router.callback_query(F.data == "s:plans")
async def cb_plans(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    payments_on = await settings_service.payments_enabled(session)
    text = (
        "📋 <b>Сравнение тарифов</b>\n\n"
        f"🆓 FREE — 0 ⭐: базовые лимиты, бесплатные модели\n"
        f"🎁 TRIAL — {settings.trial_price_stars} ⭐ / 7 дней: "
        f"{settings.trial_credits} NC, акция однократная\n"
        f"💎 PREMIUM — {settings.premium_price_stars} ⭐ / 30 дней: "
        f"{settings.premium_credits} NC\n"
        f"👑 PRO — {settings.pro_price_stars} ⭐ / 30 дней: "
        f"{settings.pro_credits} NC\n\n"
        "Оплата — официальной валютой Telegram Stars (XTR)."
    )
    await _edit(callback, text, plans_kb(payments_on))


@router.callback_query(F.data.startswith("s:buy:"))
async def cb_buy(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    plan = callback.data.split(":")[2]
    if plan not in {"trial", "premium", "pro"}:
        await callback.answer("Неизвестный тариф", show_alert=True)
        return

    payments_on = await settings_service.payments_enabled(session)
    if not payments_on:
        await callback.answer("Платежи отключены", show_alert=True)
        await callback.message.answer(
            "💳 Покупка временно недоступна: платежи отключены владельцем "
            "до завершения тестирования.\n"
            "Подписку может выдать администратор."
        )
        return

    if plan == "trial" and not subs_service.trial_eligible(user, settings):
        await callback.answer("TRIAL уже использован", show_alert=True)
        return

    from app.services.payments import build_invoice

    invoice = build_invoice(plan, user.telegram_id, settings)
    try:
        await callback.message.answer_invoice(**invoice)
        await callback.answer()
    except TelegramBadRequest as exc:
        logger.warning("Ошибка отправки инвойса: %s", exc)
        await callback.answer("Не удалось создать счёт", show_alert=True)


# ------------------------------------------------------------ промокоды


@router.callback_query(F.data == "s:promo")
async def cb_promo_start(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(PromoStates.waiting_code)
    await callback.answer()
    await callback.message.answer(
        "🎟 Введите промокод (буквы, цифры, дефис):"
    )


@router.message(PromoStates.waiting_code, F.text)
async def on_promo_code(
    message: Message,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    await state.clear()
    from datetime import datetime, timedelta
    from decimal import Decimal

    from app.database.models import PromoCode, TxKind
    from sqlalchemy import select, update

    from app.utils.validation import valid_promo

    try:
        code = valid_promo(message.text or "")
    except ValueError:
        await message.answer("❌ Некорректный формат промокода.")
        return

    promo = (
        await session.execute(select(PromoCode).where(PromoCode.code == code))
    ).scalar_one_or_none()
    now = datetime.utcnow()
    if (
        promo is None
        or not promo.enabled
        or promo.used_count >= promo.max_uses
        or (promo.expires_at and promo.expires_at <= now)
    ):
        await message.answer("❌ Промокод недействителен или уже использован.")
        return

    # Проверка: не активировал ли пользователь уже этот код (через подписку promo)
    from app.database.models import Subscription, SubSource

    already = (
        await session.execute(
            select(Subscription.id)
            .where(
                Subscription.user_id == user.telegram_id,
                Subscription.source == SubSource.PROMO.value,
                Subscription.plan == promo.plan,
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if already is not None:
        await message.answer("❌ Вы уже активировали промокод этого тарифа.")
        return

    result = await session.execute(
        update(PromoCode)
        .where(
            PromoCode.id == promo.id,
            PromoCode.used_count < PromoCode.max_uses,
            PromoCode.enabled.is_(True),
        )
        .values(used_count=PromoCode.used_count + 1)
    )
    if not result.rowcount:
        await message.answer("❌ Промокод уже использован.")
        return

    await subs_service.activate(
        session,
        user.telegram_id,
        promo.plan,
        timedelta(hours=promo.duration_hours),
        SubSource.PROMO.value,
        now=now,
    )
    if promo.credits > 0:
        user.credits = Decimal(user.credits) + Decimal(promo.credits)
        from app.database.models import CreditTransaction

        session.add(
            CreditTransaction(
                user_id=user.telegram_id,
                delta=Decimal(promo.credits),
                balance_after=Decimal(user.credits),
                kind=TxKind.ACCRUAL.value,
                reason=f"Промокод {code}",
                created_at=now,
            )
        )
    await session.commit()
    await message.answer(
        f"✅ Промокод активирован: {plan_label(promo.plan)} на "
        f"{promo.duration_hours} ч!"
        + (f"\n🪙 Начислено {promo.credits} NC." if promo.credits else "")
    )
