"""Платежи Telegram Stars (валюта XTR).

Реальные платежи по умолчанию отключены (PAYMENTS_ENABLED=false).
Все события обрабатываются идемпотентно: повторное событие
SuccessfulPayment не активирует подписку дважды.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Optional

from sqlalchemy import select

from app.config import Settings, get_settings
from app.database.models import (
    Payment,
    PaymentStatus,
    Plan,
    SubSource,
    Subscription,
    User,
)
from app.services import subscriptions as subs_service

if TYPE_CHECKING:  # pragma: no cover
    from aiogram.types import LabeledPrice, SuccessfulPayment
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

VALID_PLANS = {Plan.TRIAL.value, Plan.PREMIUM.value, Plan.PRO.value}


class PaymentError(Exception):
    """Ошибка валидации платежа (сообщение показывается пользователю)."""


@dataclass
class PaymentOutcome:
    status: str  # activated | duplicate | needs_refund | pending | rejected
    plan: str
    message: str
    payment: Optional[Payment] = None


def build_invoice(
    plan: str, user_id: int, settings: Optional[Settings] = None
) -> dict:
    """Параметры инвойса Telegram Stars."""
    settings = settings or get_settings()
    titles = {
        Plan.TRIAL.value: "NEXUS AI — TRIAL на 7 дней",
        Plan.PREMIUM.value: "NEXUS AI — PREMIUM на 30 дней",
        Plan.PRO.value: "NEXUS AI — PRO на 30 дней",
    }
    descriptions = {
        Plan.TRIAL.value: (
            f"7 дней, {settings.trial_credits} AI-кредитов. "
            "Однократная покупка."
        ),
        Plan.PREMIUM.value: f"30 дней, {settings.premium_credits} AI-кредитов.",
        Plan.PRO.value: f"30 дней, {settings.pro_credits} AI-кредитов.",
    }
    amount = settings.price_stars_for(plan)
    from aiogram.types import LabeledPrice

    return {
        "title": titles.get(plan, "NEXUS AI"),
        "description": descriptions.get(plan, ""),
        "payload": f"sub:{plan}:{user_id}",
        "currency": "XTR",
        "prices": [LabeledPrice(label=plan.upper(), amount=amount)],
    }


# Курс задаётся владельцем приложения: NC — внутренние кредиты, не токены API.
NC_PER_STAR = 1000
MAX_CREDIT_STARS = 10000


def build_credit_invoice(user_id: int, stars: int, rate: int = NC_PER_STAR) -> dict:
    from aiogram.types import LabeledPrice
    if not 1 <= stars <= MAX_CREDIT_STARS or not 1 <= rate <= 1_000_000:
        raise PaymentError("Сумма должна быть от 1 до 10000 Stars")
    return {
        "title": "Пополнение AI-кредитов NEXUS",
        "description": f"{stars * rate} NC для AI-запросов",
        "payload": f"nc:{user_id}:{stars}:{rate}",
        "currency": "XTR",
        "prices": [LabeledPrice(label="AI-кредиты NC", amount=stars)],
    }


def parse_credit_payload(payload: str) -> tuple[int, int, int]:
    parts = (payload or "").split(":")
    try:
        if len(parts) != 4 or parts[0] != "nc":
            raise ValueError
        user_id, stars, rate = int(parts[1]), int(parts[2]), int(parts[3])
        if user_id <= 0 or not 1 <= stars <= MAX_CREDIT_STARS or not 1 <= rate <= 1_000_000:
            raise ValueError
        return user_id, stars, rate
    except ValueError as exc:
        raise PaymentError("Некорректные данные пополнения") from exc


def parse_payload(payload: str) -> tuple[str, int]:
    """Разбирает payload вида sub:{plan}:{user_id}."""
    parts = (payload or "").split(":")
    if len(parts) != 3 or parts[0] != "sub":
        raise PaymentError("Некорректные данные платежа")
    plan = parts[1].lower()
    if plan not in VALID_PLANS:
        raise PaymentError("Неизвестный тариф")
    try:
        user_id = int(parts[2])
    except ValueError as exc:
        raise PaymentError("Некорректные данные платежа") from exc
    return plan, user_id


async def validate_precheckout(
    session: "AsyncSession",
    user: User,
    pre_checkout_query,  # aiogram PreCheckoutQuery
    settings: Optional[Settings] = None,
) -> None:
    """Проверка PreCheckoutQuery: сумма, валюта, назначение, владелец счёта."""
    settings = settings or get_settings()

    from app.services import settings_service

    if not await settings_service.payments_enabled(session):
        raise PaymentError("Платежи временно отключены")

    if pre_checkout_query.invoice_payload.startswith("nc:"):
        owner_id, stars, rate = parse_credit_payload(pre_checkout_query.invoice_payload)
        current = int(await settings_service.get_str(session, "nc_per_star", str(NC_PER_STAR)))
        if rate != current:
            raise PaymentError("Курс изменился; создайте новый счёт")
        if owner_id != user.telegram_id or pre_checkout_query.total_amount != stars:
            raise PaymentError("Данные счёта не совпадают")
        if (pre_checkout_query.currency or "").upper() != "XTR":
            raise PaymentError("Неверная валюта")
        return

    plan, owner_id = parse_payload(pre_checkout_query.invoice_payload)
    if owner_id != user.telegram_id:
        raise PaymentError("Счёт принадлежит другому пользователю")

    total = pre_checkout_query.total_amount
    expected = settings.price_stars_for(plan)
    if total != expected:
        raise PaymentError(f"Неверная сумма: ожидалось {expected} Stars")

    if (pre_checkout_query.currency or "").upper() != "XTR":
        raise PaymentError("Неверная валюта")

    # Правила покупки TRIAL проверяются также для ранее выставленных счетов.
    if plan == Plan.TRIAL.value and not await settings_service.trial_promo_enabled(session):
        raise PaymentError("TRIAL-акция отключена")
    if plan == Plan.TRIAL.value and not subs_service.trial_eligible(user, settings):
        raise PaymentError("Пробная подписка уже использована")


async def process_successful_payment(
    session: "AsyncSession",
    user: User,
    payment: "SuccessfulPayment",
    settings: Optional[Settings] = None,
) -> PaymentOutcome:
    """Обработка успешного платежа (идемпотентно по charge_id)."""
    from app.database.repositories import payments as payments_repo

    settings = settings or get_settings()
    charge_id = payment.telegram_payment_charge_id

    if (payment.invoice_payload or "").startswith("nc:"):
        return await process_credit_payment(session, user, payment)

    try:
        plan, owner_id = parse_payload(payment.invoice_payload)
    except PaymentError as exc:
        return PaymentOutcome("rejected", "", str(exc))

    if owner_id != user.telegram_id:
        logger.warning("Платёж %s: payload не совпадает с пользователем", charge_id)
        return PaymentOutcome(
            "rejected", plan, "Ошибка данных платежа — обратитесь в поддержку"
        )

    payment_row, created = await payments_repo.create_payment(
        session,
        user_id=user.telegram_id,
        charge_id=charge_id,
        payload=payment.invoice_payload,
        amount_stars=payment.total_amount,
        plan=plan,
        status=PaymentStatus.PENDING.value,
    )
    if not created and (payment_row.user_id != user.telegram_id or
                        payment_row.invoice_payload != payment.invoice_payload or
                        payment_row.amount_stars != payment.total_amount):
        return PaymentOutcome("rejected", plan, "Данные платежа не совпадают — обратитесь в поддержку")
    if not created and payment_row.status == PaymentStatus.FAILED.value:
        return PaymentOutcome("needs_refund", plan, "Платёж требует возврата", payment_row)
    if (payment.currency or "").upper() != "XTR" or payment.total_amount <= 0:
        payment_row.status = PaymentStatus.FAILED.value
        payment_row.note = "Неверная валюта или сумма; требуется проверка и возврат"
        await session.commit()
        return PaymentOutcome("needs_refund", plan, "Неверная валюта или сумма", payment_row)
    if not created and payment_row.status == PaymentStatus.COMPLETED.value:
        await session.commit()
        return PaymentOutcome(
            "duplicate", plan, "Этот платёж уже обработан", payment_row
        )

    # Повторная доставка события при уже активированной подписке
    existing_sub = (
        await session.execute(
            select(Subscription).where(Subscription.payment_charge_id == charge_id)
        )
    ).scalar_one_or_none()
    if existing_sub is not None:
        payment_row.status = PaymentStatus.COMPLETED.value
        await session.commit()
        return PaymentOutcome(
            "duplicate", plan, "Подписка уже активирована", payment_row
        )

    # Проверка правил (например, повтор TRIAL)
    try:
        # Ошибка активации не должна оставить частично выданные кредиты.
        async with session.begin_nested():
            sub = await subs_service.activate(
                session,
                user.telegram_id,
                plan,
                subs_service.plan_duration(settings, plan),
                SubSource.PURCHASE.value,
                charge_id=charge_id,
                amount_stars=payment.total_amount,
            )
    except subs_service.TrialAlreadyUsed:
        payment_row.status = PaymentStatus.FAILED.value
        payment_row.note = "TRIAL уже использован"
        await session.commit()
        return PaymentOutcome(
            "needs_refund", plan,
            "Пробная подписка уже была активирована — требуется возврат",
            payment_row,
        )
    except subs_service.DuplicateSubscription:
        payment_row.status = PaymentStatus.COMPLETED.value
        await session.commit()
        return PaymentOutcome("duplicate", plan, "Уже активировано", payment_row)
    except Exception:  # noqa: BLE001 - сохраняем платёж для обработки
        logger.exception("Ошибка активации подписки, платёж сохранён: %s", charge_id)
        payment_row.status = PaymentStatus.PENDING_ACTIVATION.value
        payment_row.note = "Ошибка активации — требуется обработка владельцем"
        await session.commit()
        return PaymentOutcome(
            "pending", plan,
            "Оплата получена, активация задержалась. Мы уже уведомили владельца.",
            payment_row,
        )

    payment_row.status = PaymentStatus.COMPLETED.value
    await session.commit()
    return PaymentOutcome(
        "activated",
        plan,
        f"Подписка {plan.upper()} активирована до {sub.expires_at:%d.%m.%Y %H:%M} UTC",
        payment_row,
    )


async def process_credit_payment(session: "AsyncSession", user: User, payment) -> PaymentOutcome:
    """Пополнение NC — начисление и статус платежа в одной транзакции."""
    from decimal import Decimal
    from app.database.repositories import payments as repo
    from app.services import credits as credit_service
    try:
        owner_id, stars, rate = parse_credit_payload(payment.invoice_payload)
    except PaymentError as exc:
        return PaymentOutcome("rejected", "credits", str(exc))
    if owner_id != user.telegram_id or payment.total_amount != stars or (payment.currency or "").upper() != "XTR":
        return PaymentOutcome("rejected", "credits", "Данные пополнения не совпадают — обратитесь в /paysupport")
    row, created = await repo.create_payment(session, user.telegram_id, payment.telegram_payment_charge_id,
                                              payment.invoice_payload, stars, "credits")
    if not created:
        if row.user_id != user.telegram_id or row.invoice_payload != payment.invoice_payload:
            return PaymentOutcome("rejected", "credits", "Данные платежа не совпадают")
        # Повтор не начисляет баланс второй раз; ожидающие платежи — для ручной проверки.
        return PaymentOutcome("duplicate" if row.status == PaymentStatus.COMPLETED.value else "pending",
                              "credits", "Пополнение уже обрабатывается", row)
    try:
        async with session.begin_nested():
            await credit_service.accrue(session, user.telegram_id, Decimal(stars * rate),
                                         reason=f"Пополнение за {stars} Stars")
            row.status = PaymentStatus.COMPLETED.value
        await session.commit()
    except Exception:
        logger.exception("Ошибка пополнения NC")
        row.status = PaymentStatus.PENDING_ACTIVATION.value
        row.note = "Не удалось начислить NC — требуется ручная проверка"
        await session.commit()
        return PaymentOutcome("pending", "credits", "Пополнение задержалось; обратитесь в /paysupport", row)
    return PaymentOutcome("activated", "credits", f"Начислено {stars * rate} NC", row)
