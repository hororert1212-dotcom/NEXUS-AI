"""Личный кабинет: профиль, статистика, покупки, лимиты, удаление данных."""

from __future__ import annotations

import logging
from html import escape
from datetime import datetime
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, Message

from app.config import Settings
from app.core.permissions import Permission, require
from app.database.models import User
from app.keyboards.user import delete_data_kb, notify_kb, profile_kb
from app.services import limits as limits_service
from app.utils.formatting import format_credits, format_datetime, plan_label

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)
router = Router(name="profile")


async def _edit(callback: CallbackQuery, text: str, markup=None, *, html: bool = True) -> None:
    mode = "HTML" if html else None
    try:
        await callback.message.edit_text(text, reply_markup=markup, parse_mode=mode)
        await callback.answer()
    except TelegramBadRequest as exc:
        if "not modified" not in str(exc):
            await callback.message.answer(text, reply_markup=markup, parse_mode=mode)
        await callback.answer()


async def show_profile(
    callback: CallbackQuery, session: "AsyncSession", user: User, settings: Settings
) -> None:
    from app.database.repositories import payments as payments_repo
    from app.services import subscriptions as subs_service

    plan = limits_service.effective_plan(user, settings)
    sub = await payments_repo.get_active_subscription(session, user.telegram_id)
    time_left = subs_service.format_time_left(user.plan_expires_at)
    balance = user.credits
    from app.services.display_currency import format_balance
    balance_display = await format_balance(session, user.telegram_id, balance)

    text = (
        "👤 <b>Профиль</b>\n\n"
        f"{escape(user.first_name or '—')}"
        f"{' (@' + escape(user.username) + ')' if user.username else ''}\n"
        f"🆔 <code>{user.telegram_id}</code> · с {format_datetime(user.created_at)} UTC\n\n"
        f"💎 <b>Тариф</b> · {escape(plan_label(plan))}\n"
        f"⏳ Окончание · {format_datetime(user.plan_expires_at)} UTC ({time_left})\n"
        f"🪙 <b>Баланс</b> · {balance_display}\n\n"
        f"⚡ Запросы · {user.requests_total}\n"
        f"🔤 Токены · {user.tokens_in_total} вход / {user.tokens_out_total} выход\n"
        f"🎨 Изображения · {user.images_total}  |  🎬 Видео · {user.videos_total}  |  🎵 Аудио · {user.audio_total}\n"
        f"🚫 Блокировка · "
        + (f"до {format_datetime(user.blocked_until)} UTC"
           if user.blocked_until and user.blocked_until > datetime.utcnow() else "нет")
        + f"\n⚠️ Предупреждения · {user.warnings}\n"
        + f"🎁 TRIAL · {'использован' if user.trial_used else 'доступен'}"
    )
    from app.services.interface_language import language
    lang = await language(session, user.telegram_id)
    if lang in {'en', 'kk'}:
        words = {
            'en': ('Profile', 'since', 'Plan', 'Expires', 'Balance', 'Requests', 'Tokens', 'in', 'out', 'Images', 'Video', 'Audio', 'Blocked', 'until', 'no', 'Warnings', 'used', 'available', 'Active subscription'),
            'kk': ('Профиль', 'бастап', 'Жазылым', 'Аяқталуы', 'Баланс', 'Сұраулар', 'Токендер', 'кіріс', 'шығыс', 'Суреттер', 'Бейне', 'Аудио', 'Бұғаттау', 'дейін', 'жоқ', 'Ескертулер', 'пайдаланылған', 'қолжетімді', 'Белсенді жазылым'),
        }[lang]
        title, since, tariff, expires, balance_title, requests, tokens, tin, tout, images, video, audio, blocked, until, no, warnings, used, available, active = words
        block_text = (f"{until} {format_datetime(user.blocked_until)} UTC" if user.blocked_until and user.blocked_until > datetime.utcnow() else no)
        text = (f"👤 <b>{title}</b>\n\n{escape(user.first_name or '—')}"
                f"{' (@' + escape(user.username) + ')' if user.username else ''}\n"
                f"🆔 <code>{user.telegram_id}</code> · {since} {format_datetime(user.created_at)} UTC\n\n"
                f"💎 <b>{tariff}</b> · {escape(plan.value.upper())}\n"
                f"⏳ {expires} · {format_datetime(user.plan_expires_at)} UTC\n"
                f"🪙 <b>{balance_title}</b> · {balance_display}\n\n"
                f"⚡ {requests} · {user.requests_total}\n"
                f"🔤 {tokens} · {user.tokens_in_total} {tin} / {user.tokens_out_total} {tout}\n"
                f"🎨 {images} · {user.images_total} | 🎬 {video} · {user.videos_total} | 🎵 {audio} · {user.audio_total}\n"
                f"🚫 {blocked} · {block_text}\n⚠️ {warnings} · {user.warnings}\n"
                f"🎁 TRIAL · {used if user.trial_used else available}")
        if sub is not None:
            text += f"\n\n{active}: {escape(sub.plan.upper())} · {format_datetime(sub.expires_at)} UTC"
    elif sub is not None:
        text += f"\n\nАктивная подписка: {escape(plan_label(sub.plan))} до {format_datetime(sub.expires_at)} UTC"
    await _edit(callback, text, profile_kb(lang), html=True)


@router.callback_query(F.data == "m:profile")
async def cb_profile(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    await show_profile(callback, session, user, settings)


@router.callback_query(F.data == "p:stats")
async def cb_stats(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    from app.database.repositories import stats as stats_repo

    summary = await stats_repo.requests_summary(session)
    text = (
        "📊 <b>Моя статистика</b>\n\n"
        f"⚡ Всего запросов: {user.requests_total}\n"
        f"🔤 Токены вход/выход: {user.tokens_in_total} / {user.tokens_out_total}\n"
        f"🎨 Фото: {user.images_total} | 🎬 Видео: {user.videos_total}"
        f" | 🎵 Аудио: {user.audio_total}\n"
        "\n<b>По всем пользователям</b>\n"
        f"🪙 Учтено в статистике: {format_credits(summary['credits'])} NC\n"
        f"💵 Расходы API в USD: ${summary['cost_usd']:.4f} (Polza не включена)"
    )
    await _edit(callback, text, profile_kb())


@router.callback_query(F.data == "p:purchases")
async def cb_purchases(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
) -> None:
    from app.database.repositories import payments as payments_repo

    payments = await payments_repo.list_user_payments(session, user.telegram_id, limit=10)
    if not payments:
        text = "🧾 <b>История покупок</b>\n\nПокупок пока нет."
    else:
        lines = ["🧾 <b>История покупок</b>\n"]
        for p in payments:
            lines.append(
                f"• {p.created_at:%d.%m.%Y %H:%M} — {escape(p.plan.upper())} — "
                f"{p.amount_stars} ⭐ — {escape(p.status)}"
            )
        text = "\n".join(lines)
    await _edit(callback, text, profile_kb())


@router.callback_query(F.data == "p:notify")
async def cb_notify(callback: CallbackQuery, user: User) -> None:
    await _edit(
        callback,
        "🔔 <b>Уведомления</b>\n\nВыберите, какие уведомления получать.",
        notify_kb(user.notify_limits),
    )


@router.callback_query(F.data == "p:notify_toggle")
async def cb_notify_toggle(
    callback: CallbackQuery, session: "AsyncSession", user: User
) -> None:
    user.notify_limits = not user.notify_limits
    await session.flush()
    await _edit(
        callback,
        "🔔 <b>Уведомления</b>\n\nВыберите, какие уведомления получать.",
        notify_kb(user.notify_limits),
    )


@router.callback_query(F.data == "p:mute")
async def cb_mute(
    callback: CallbackQuery, session: "AsyncSession", user: User
) -> None:
    user.mute_broadcast = not user.mute_broadcast
    await session.flush()
    await callback.answer(
        "Рассылка выключена" if user.mute_broadcast else "Рассылка включена",
        show_alert=True,
    )


@router.callback_query(F.data.in_({"p:deldata", "p:deldata_do"}))
async def cb_delete_data(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
) -> None:
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    if callback.data == "p:deldata":
        text = (
            "🗑 <b>Удаление данных</b>\n\n"
            "Будет удалена вся история ваших диалогов с нейросетями. Общие диалоги с вашим участием завершатся.\n"
            "Это действие нельзя отменить.\n\n"
            "Продолжить?"
        )
        await _edit(callback, text, delete_data_kb(1))
        return

    from app.database.repositories import dialogs as dialogs_repo

    from app.handlers.groups import _group_lock

    lock = _group_lock(0, user.telegram_id)
    if lock.locked():
        await callback.answer("Сначала дождитесь завершения групповых запросов.", show_alert=True)
        return
    async with lock:
        from app.services import group_shared
        if group_shared.has_inflight_for_user(user.telegram_id):
            await callback.answer("Дождитесь завершения общего запроса обоих участников.", show_alert=True)
            return
        group_shared.end_for_user(user.telegram_id)
        removed = await dialogs_repo.delete_user_dialogs(session, user.telegram_id)
        await session.commit()
    await _edit(
        callback,
        f"✅ Удалено диалогов: {removed}.\nИстория вашей переписки с ИИ стёрта.",
        delete_data_kb(2),
    )


# ---------------------------------------------------------------- лимиты


async def show_limits(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    from app.keyboards.user import limits_kb

    plan = limits_service.effective_plan(user, settings)
    states = await limits_service.state(session, user.telegram_id, plan.value)

    hourly = [s for s in states if s.category in limits_service.HOURLY_CATEGORIES]
    daily = [s for s in states if s.category in limits_service.DAILY_CATEGORIES]

    def line(s) -> str:
        if s.limit == -1:
            usage = "∞"
        elif s.limit == 0:
            usage = "🚫 отключено"
        else:
            bar = _bar(s.used, s.limit)
            reset = s.period_end.strftime("%H:%M") if s.period_end else "—"
            usage = f"{s.used}/{s.limit} {bar} → {reset} UTC"
        return f"• {escape(s.label)}: {usage}"

    text = (
        f"⚡ <b>Лимиты · {plan_label(plan)}</b>\n\n"
        "<b>Пятичасовой период</b>\n"
        + "\n".join(line(s) for s in hourly)
        + "\n\n<b>Суточные (00:00 UTC)</b>\n"
        + "\n".join(line(s) for s in daily)
        + "\n\nНеиспользованные лимиты не накапливаются."
    )
    period_end = hourly[0].period_end if hourly else None
    if period_end:
        from datetime import datetime

        delta = period_end - datetime.utcnow()
        if delta.total_seconds() > 0:
            minutes = int(delta.total_seconds() // 60)
            hours, m = divmod(minutes, 60)
            text += f"\nТекущий период завершится через {hours} ч {m} мин."
    await _edit(callback, text, limits_kb(), html=True)


def _bar(used: int, limit: int, width: int = 8) -> str:
    if limit <= 0:
        return ""
    pct = min(1.0, used / limit)
    filled = round(pct * width)
    return f"[{'█' * filled}{'░' * (width - filled)}]"
