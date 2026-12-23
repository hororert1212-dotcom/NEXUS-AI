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
from app.services.interface_language import language, purchase_text
from app.services import subscriptions as subs_service
from app.states import PromoStates
from app.utils.formatting import format_credits, plan_label

if TYPE_CHECKING:  # noqa: ANN001
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)
router = Router(name="subscriptions")

def plans_info(settings: Settings, lang: str = 'ru') -> dict:
    """Показываем именно действующие параметры, используемые при покупке."""
    if lang in {'en', 'kk'}:
        words = {
            'en': ('Unlimited duration', 'Basic limits', 'FREE models; requests use NC', 'New balance: 0 NC', 'once', 'hours', 'NC credits', 'Increased limits', 'New users only', 'No automatic renewal', 'days', 'Extended limits', 'Access to paid models', 'Maximum limits', 'Expanded model selection'),
            'kk': ('Мерзімі шектеусіз', 'Негізгі лимиттер', 'FREE модельдері; сұрауларға NC жұмсалады', 'Жаңа баланс: 0 NC', 'бір рет', 'сағат', 'NC кредит', 'Жоғары лимиттер', 'Тек жаңа пайдаланушыларға', 'Автоматты жаңарту жоқ', 'күн', 'Кеңейтілген лимиттер', 'Ақылы модельдерге қолжетімділік', 'Ең жоғары лимиттер', 'Кеңейтілген модельдер таңдауы'),
        }[lang]
        indefinite, basic, free_models, zero, once, hours, credits, increased, new_users, no_renewal, days, extended, paid, maximum, expanded = words
        return {
            'free': {'title': '🆓 FREE', 'price': '0 ⭐', 'lines': [indefinite, basic, free_models, zero]},
            'trial': {'title': '🎁 TRIAL', 'price': f"{settings.price_stars_for('trial')} ⭐ ({once})", 'lines': [f"{settings.trial_duration_hours} {hours}", f"{settings.trial_credits} {credits}", increased, new_users, no_renewal]},
            'premium': {'title': '💎 PREMIUM', 'price': f"{settings.price_stars_for('premium')} ⭐ / {settings.premium_duration_days} {days}", 'lines': [f"{settings.premium_credits} {credits}", extended, paid]},
            'pro': {'title': '👑 PRO', 'price': f"{settings.price_stars_for('pro')} ⭐ / {settings.pro_duration_days} {days}", 'lines': [f"{settings.pro_credits} {credits}", maximum, expanded]},
        }
    return {
        "free": {"title": "🆓 FREE", "price": "0 ⭐", "lines": [
            "Бессрочный", "Базовые лимиты", "Доступ к моделям FREE; запросы расходуют NC",
            "Новый баланс: 0 NC"]},
        "trial": {"title": "🎁 TRIAL", "price": f"{settings.price_stars_for('trial')} ⭐ (однократно)", "lines": [
            f"{settings.trial_duration_hours} часов", f"{settings.trial_credits} AI-кредитов",
            "Повышенные лимиты", "Только для новых пользователей", "Без автопродления"]},
        "premium": {"title": "💎 PREMIUM", "price": f"{settings.price_stars_for('premium')} ⭐ / {settings.premium_duration_days} дней", "lines": [
            f"{settings.premium_credits} AI-кредитов", "Расширенные лимиты", "Доступ к платным моделям"]},
        "pro": {"title": "👑 PRO", "price": f"{settings.price_stars_for('pro')} ⭐ / {settings.pro_duration_days} дней", "lines": [
            f"{settings.pro_credits} AI-кредитов", "Максимальные лимиты", "Расширенный набор моделей"]},
    }


async def _edit(callback: CallbackQuery, text: str, markup=None) -> None:
    try:
        await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
        await callback.answer()
    except TelegramBadRequest as exc:
        if "not modified" not in str(exc):
            await callback.message.answer(text, reply_markup=markup, parse_mode="HTML")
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
    from app.services.interface_language import language
    lang = await language(session, user.telegram_id)
    from app.services.display_currency import format_balance
    balance_display = await format_balance(session, user.telegram_id, user.credits)
    text = (
        "💎 <b>Подписки и NC</b>\n\n"
        f"Текущий тариф: <b>{plan_label(plan)}</b>\n"
        f"Действует до: {user.plan_expires_at.strftime('%d.%m.%Y %H:%M') if user.plan_expires_at else '—'} UTC"
        f" ({time_left})\n"
        f"Баланс: {balance_display}\n"
        f"TRIAL: {'использован' if user.trial_used else 'доступен'}\n\n"
        "<b>Тарифы:</b>\n"
    )
    if lang in {'en', 'kk'}:
        words = {
            'en': ('Subscriptions and NC', 'Current plan', 'Valid until', 'Balance', 'used', 'available', 'Plans'),
            'kk': ('Жазылымдар және NC', 'Ағымдағы тариф', 'Жарамдылық мерзімі', 'Баланс', 'пайдаланылған', 'қолжетімді', 'Тарифтер'),
        }[lang]
        title, current, until, balance, used, available, plans = words
        date_text = user.plan_expires_at.strftime('%d.%m.%Y %H:%M') if user.plan_expires_at else '—'
        text = (f"💎 <b>{title}</b>\n\n{current}: <b>{plan.value.upper()}</b>\n"
                f"{until}: {date_text} UTC\n{balance}: {balance_display}\n"
                f"TRIAL: {used if user.trial_used else available}\n\n<b>{plans}:</b>\n")
    info_by_plan = plans_info(settings, lang)
    for key in ("free", "trial", "premium", "pro"):
        info = info_by_plan[key]
        text += f"\n{info['title']} — {info['price']}\n"
        for line in info["lines"]:
            text += f"  • {line}\n"
    if not payments_on:
        text += {'ru': "\n⚠️ <i>Платежи временно отключены владельцем для тестирования.</i>",
                 'en': "\n⚠️ <i>Payments are temporarily disabled by the owner.</i>",
                 'kk': "\n⚠️ <i>Төлемдерді иесі уақытша өшірді.</i>"}[lang]
    await _edit(
        callback, text, subscriptions_kb(trial_ok, payments_on, promo_active=True, lang=lang)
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
    from app.services.interface_language import language
    lang = await language(session, user.telegram_id)
    titles = {'ru': '📋 <b>Сравнение тарифов</b>', 'en': '📋 <b>Compare plans</b>', 'kk': '📋 <b>Тарифтерді салыстыру</b>'}
    payment_note = {'ru': 'Оплата — официальной валютой Telegram Stars (XTR).',
                    'en': 'Payment uses the official Telegram Stars currency (XTR).',
                    'kk': 'Төлем Telegram Stars (XTR) ресми валютасымен жүргізіледі.'}
    text = titles[lang] + '\n'
    for info in plans_info(settings, lang).values():
        text += f"\n{info['title']} — {info['price']}\n" + ''.join(f"  • {line}\n" for line in info['lines'])
    text += '\n' + payment_note[lang]
    await _edit(callback, text, plans_kb(payments_on, lang))



@router.callback_query(F.data.startswith("s:buy:"))
async def cb_buy(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    lang = await language(session, user.telegram_id)
    plan = callback.data.split(":")[2]
    if plan not in {"trial", "premium", "pro"}:
        await callback.answer(purchase_text(lang, "unknown_plan"), show_alert=True)
        return

    payments_on = await settings_service.payments_enabled(session)
    if not payments_on:
        await callback.answer(purchase_text(lang, "pay_off"), show_alert=True)
        return

    if plan == "trial" and not await settings_service.trial_promo_enabled(session):
        await callback.answer(purchase_text(lang, "trial_disabled"), show_alert=True)
        return

    if plan == "trial" and not subs_service.trial_eligible(user, settings):
        await callback.answer(purchase_text(lang, "trial_already"), show_alert=True)
        return

    from app.services.payments import build_invoice

    invoice = build_invoice(plan, user.telegram_id, settings)
    if lang in {'en', 'kk'}:
        credits = subs_service.plan_credits(settings, plan)
        hours = int(subs_service.plan_duration(settings, plan).total_seconds() // 3600)
        invoice['title'] = f'NEXUS AI — {plan.upper()}'
        if lang == 'en':
            invoice['description'] = f'{hours} hours, {credits} NC credits.' + (' One-time purchase.' if plan == 'trial' else '')
        else:
            invoice['description'] = f'{hours} сағат, {credits} NC кредит.' + (' Бір рет сатып алынады.' if plan == 'trial' else '')
    try:
        await callback.message.answer_invoice(**invoice)
        await callback.answer()
    except TelegramBadRequest as exc:
        logger.warning("Ошибка отправки инвойса: %s", exc)
        await callback.answer(purchase_text(lang, "invoice_error"), show_alert=True)


# ------------------------------------------------------------ промокоды


@router.callback_query(F.data == "s:promo")
async def cb_promo_start(callback: CallbackQuery, state: FSMContext, session: "AsyncSession", user: User) -> None:
    lang = await language(session, user.telegram_id)
    await state.set_state(PromoStates.waiting_code)
    await callback.answer()
    await callback.message.answer(purchase_text(lang, 'promo_prompt'))


@router.message(PromoStates.waiting_code, F.text)
async def on_promo_code(
    message: Message,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    lang = await language(session, user.telegram_id)
    await state.clear()
    from datetime import datetime, timedelta
    from decimal import Decimal

    from app.database.models import PromoCode, TxKind
    from sqlalchemy import select, update

    from app.utils.validation import valid_promo

    try:
        code = valid_promo(message.text or "")
    except ValueError:
        await message.answer(purchase_text(lang, 'promo_format'))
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
        await message.answer(purchase_text(lang, 'promo_invalid'))
        return

    from app.database.models import PromoRedemption, Subscription, SubSource
    from sqlalchemy import or_
    from sqlalchemy.exc import IntegrityError

    # Старые записи не хранили код: не допускаем повторной выдачи того же
    # тарифа, если нельзя доказать, какой именно код был использован.
    old = await session.execute(
        select(Subscription.id).where(
            Subscription.user_id == user.telegram_id,
            Subscription.source == SubSource.PROMO.value,
            Subscription.plan == promo.plan,
            ~Subscription.id.in_(select(PromoRedemption.subscription_id).where(
                PromoRedemption.subscription_id.is_not(None)
            )),
        ).limit(1)
    )
    if old.scalar_one_or_none() is not None:
        await message.answer(purchase_text(lang, 'promo_old'))
        return
    redemption = PromoRedemption(user_id=user.telegram_id, code=code, created_at=now)
    session.add(redemption)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        await message.answer(purchase_text(lang, 'promo_used'))
        return

    result = await session.execute(
        update(PromoCode)
        .where(
            PromoCode.id == promo.id,
            PromoCode.used_count < PromoCode.max_uses,
            PromoCode.enabled.is_(True),
            or_(PromoCode.expires_at.is_(None), PromoCode.expires_at > now),
        )
        .values(used_count=PromoCode.used_count + 1)
    )
    if not result.rowcount:
        await session.rollback()
        await message.answer(purchase_text(lang, 'promo_invalid'))
        return

    try:
        sub = await subs_service.activate(
            session, user.telegram_id, promo.plan,
            timedelta(hours=promo.duration_hours), SubSource.PROMO.value, now=now,
        )
    except subs_service.TrialAlreadyUsed:
        await session.rollback()
        await message.answer(purchase_text(lang, 'trial_used'))
        return
    redemption.subscription_id = sub.id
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
    base = subs_service.plan_credits(settings, promo.plan)
    await message.answer(purchase_text(lang, 'promo_success', plan=plan_label(promo.plan) if lang == 'ru' else promo.plan.upper(),
                                       hours=promo.duration_hours, total=base + promo.credits,
                                       base=base, extra=promo.credits))


@router.callback_query(F.data == "s:buy_credits")
async def cb_buy_credits(callback: CallbackQuery, session: "AsyncSession", state: FSMContext, user: User | None = None) -> None:
    from app.states import CreditPurchaseStates
    lang = await language(session, user.telegram_id) if user is not None else 'ru'
    if not await settings_service.payments_enabled(session):
        await callback.answer(purchase_text(lang, 'pay_off'), show_alert=True)
        return
    from app.services.payments import NC_PER_STAR
    rate = NC_PER_STAR
    await state.set_state(CreditPurchaseStates.amount)
    await callback.answer()
    await callback.message.answer(purchase_text(lang, 'topup', one=rate, ten=10 * rate, hundred=100 * rate))


from app.states import CreditPurchaseStates


@router.message(CreditPurchaseStates.amount, F.text)
async def on_credit_amount(message: Message, session: "AsyncSession", user: User, state: FSMContext) -> None:
    from app.services.payments import build_credit_invoice, PaymentError
    lang = await language(session, user.telegram_id)
    if not await settings_service.payments_enabled(session):
        await state.clear()
        await message.answer(purchase_text(lang, 'pay_off_message'))
        return
    try:
        stars = int((message.text or "").strip())
        invoice = build_credit_invoice(user.telegram_id, stars)
        if lang in {'en', 'kk'}:
            from app.services.payments import NC_PER_STAR
            if lang == 'en':
                invoice['title'] = 'NEXUS AI — NC top-up'
                invoice['description'] = f'{stars * NC_PER_STAR} NC for AI requests'
            else:
                invoice['title'] = 'NEXUS AI — NC толтыру'
                invoice['description'] = f'ЖИ сұрауларына {stars * NC_PER_STAR} NC'
    except (ValueError, PaymentError):
        await message.answer(purchase_text(lang, 'topup_invalid'))
        return
    await state.clear()
    await message.answer_invoice(**invoice)
