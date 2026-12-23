"""🎁 Акции и промокоды (администрирование).

Мёртвые кнопки «a:promo» / «a:promo_add» были без обработчиков —
модуль доводит систему промокодов до рабочего состояния:
список, создание (FSM), карточка, включение/выключение, удаление.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message, InlineKeyboardButton, InlineKeyboardMarkup

from app.config import Settings
from app.core.permissions import Permission, has_permission
from app.database.models import PromoCode, User
from app.admin.common import admin_edit, ensure_admin, log_action
from app.keyboards.admin import promo_card_kb, promo_kb
from app.states import AdminStates
from app.utils.validation import valid_promo

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

router = Router(name="admin_promos")

_PROMO_PLANS = {"trial", "premium", "pro"}


async def _list_items(session: "AsyncSession") -> list[tuple[int, str, str, bool]]:
    from sqlalchemy import select

    rows = list(
        (
            await session.execute(
                select(PromoCode).order_by(PromoCode.created_at.desc())
            )
        ).scalars()
    )
    return [(p.id, p.code, p.plan, p.enabled) for p in rows]


async def _show_list(
    callback: CallbackQuery, session: "AsyncSession", page: int = 0
) -> None:
    items = await _list_items(session)
    active = sum(1 for *_x, enabled in items if enabled)
    pages = max(1, (len(items) + 7) // 8)
    page = min(max(page, 0), pages - 1)
    text = (
        "🎁 <b>Акции и промокоды</b>\n\n"
        f"Всего: {len(items)} · активных: {active} · страница {page + 1}/{pages}\n\n"
        "Код выдаётся пользователям для активации в разделе подписок.\n"
        "Создание: код → тариф → срок → кредиты → лимит использований."
    )
    await admin_edit(callback, text, promo_kb(items[page * 8:page * 8 + 8], page, pages))


# --------------------------------------------------------------- список


@router.callback_query(F.data == "a:promo")
async def cb_promo_list(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    if await ensure_admin(callback, user, settings, Permission.MANAGE_SUBS) is None:
        return
    await _show_list(callback, session)


@router.callback_query(F.data.startswith("a:promopage:"))
async def cb_promo_page(callback: CallbackQuery, session: "AsyncSession", user: User, settings: Settings) -> None:
    if await ensure_admin(callback, user, settings, Permission.MANAGE_SUBS) is None:
        return
    try:
        page = int(callback.data.split(":")[-1])
    except ValueError:
        page = 0
    await _show_list(callback, session, page)


# --------------------------------------------------------------- создание


@router.callback_query(F.data == "a:promo_add")
async def cb_promo_add(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    if await ensure_admin(callback, user, settings, Permission.MANAGE_SUBS) is None:
        return
    await state.set_state(AdminStates.promo_code)
    await callback.answer()
    await callback.message.answer(
        "🎁 <b>Новый промокод</b>\n\n"
        "Шаг 1/5 — код (буквы, цифры, дефис, 3–32 символа). Отмена: /cancel"
    )


@router.message(AdminStates.promo_code, F.text)
async def on_promo_code(message: Message, state: FSMContext) -> None:
    try:
        code = valid_promo(message.text or "")
    except ValueError as exc:
        await message.answer(f"❌ {exc}")
        return
    await state.update_data(code=code)
    await state.set_state(AdminStates.promo_plan)
    await message.answer(
        "Шаг 2/5 — тариф. Пришлите одно из слов:\n"
        "<code>trial</code> · <code>premium</code> · <code>pro</code>"
    )


@router.message(AdminStates.promo_plan, F.text)
async def on_promo_plan(message: Message, state: FSMContext) -> None:
    plan = (message.text or "").strip().lower()
    if plan not in _PROMO_PLANS:
        await message.answer("❌ Нужно: trial, premium или pro.")
        return
    await state.update_data(plan=plan)
    await state.set_state(AdminStates.promo_duration)
    await message.answer(
        "Шаг 3/5 — срок действия в часах\n"
        "(например: 24, 168 = 7 дней, 720 = 30 дней):"
    )


@router.message(AdminStates.promo_duration, F.text)
async def on_promo_duration(message: Message, state: FSMContext) -> None:
    try:
        hours = int((message.text or "").strip())
    except ValueError:
        await message.answer("❌ Введите целое число часов.")
        return
    if not 1 <= hours <= 87600:
        await message.answer("❌ Срок от 1 до 87600 часов.")
        return
    await state.update_data(duration_hours=hours)
    await state.set_state(AdminStates.promo_credits)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=label, callback_data=f'a:promocurrency:{code}') for code, label in row]
        for row in [[('RUB', '₽ Рубли'), ('USD', '$ Доллары')], [('KZT', '₸ Тенге'), ('STAR', '⭐ Stars')], [('NC', 'NC')]]
    ])
    await message.answer(
        "Шаг 4/5 — выберите валюту, затем введите сумму. Или пришлите число и валюту, например <code>100 RUB</code>. Без выбора и указания валюты сумма принимается в NC.",
        reply_markup=keyboard,
    )


@router.callback_query(F.data.startswith('a:promocurrency:'))
async def promo_currency(callback: CallbackQuery, user: User, settings: Settings, state: FSMContext) -> None:
    if await ensure_admin(callback, user, settings, Permission.MANAGE_SUBS) is None:
        return
    code = callback.data.rsplit(':', 1)[-1]
    if code not in {'RUB', 'USD', 'KZT', 'STAR', 'NC'} or await state.get_state() != AdminStates.promo_credits.state:
        await callback.answer('Форма устарела', show_alert=True)
        return
    await state.update_data(promo_currency_input=code)
    await callback.answer()
    await callback.message.edit_text(f'Шаг 4/5 — введите сумму в {code}. Ноль — без кредитов. Отмена: /cancel')


@router.message(AdminStates.promo_credits, F.text)
async def on_promo_credits(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip().upper().replace(',', '.')
    parts = text.split()
    if len(parts) not in {1, 2} or len(parts[0]) > 20:
        await message.answer("❌ Укажите сумму и валюту, например 100 RUB или 3000 NC.")
        return
    data = await state.get_data()
    currency = parts[1] if len(parts) == 2 else data.get('promo_currency_input', 'NC')
    aliases = {'⭐': 'STAR', 'STARS': 'STAR', '₽': 'RUB', '$': 'USD', '₸': 'KZT'}
    currency = aliases.get(currency, currency)
    try:
        amount = Decimal(parts[0])
        from app.services.display_currency import to_nc
        preview = await to_nc(amount, currency)
    except (InvalidOperation, ValueError):
        await message.answer("❌ Сумма или валюта недоступна; проверьте ввод и курс ЦБ. Попробуйте снова.")
        return
    await state.update_data(promo_amount=str(amount), promo_currency=currency)
    await state.set_state(AdminStates.promo_uses)
    await message.answer(
        f"Предварительно: {preview} NC. Итог будет зафиксирован при создании.\n"
        "Шаг 5/5 — максимум использований\n"
        "(<code>1</code> = один раз, <code>100</code> = для 100 человек):"
    )


@router.message(AdminStates.promo_uses, F.text)
async def on_promo_uses(
    message: Message,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    try:
        uses = int((message.text or "").strip())
    except ValueError:
        await message.answer("❌ Введите целое число от 1.")
        return
    if not 1 <= uses <= 1_000_000:
        await message.answer("❌ От 1 до 1 000 000.")
        return

    data = await state.get_data()
    code = data.get("code")
    if not has_permission(user, settings, Permission.MANAGE_SUBS):
        await state.clear()
        await message.answer("⛔ Нет прав для этого действия")
        return
    if not code:  # защита от сбитого состояния
        await state.clear()
        await message.answer("❌ Состояние сброшено, начните заново.")
        return

    from sqlalchemy import select

    existing = (
        await session.execute(select(PromoCode).where(PromoCode.code == code))
    ).scalar_one_or_none()
    if existing is not None:
        await state.clear()
        await message.answer(f"❌ Промокод <b>{code}</b> уже существует.")
        return

    if "promo_amount" in data:
        try:
            from app.services.display_currency import to_nc
            data["credits"] = await to_nc(Decimal(data["promo_amount"]), data["promo_currency"])
        except (InvalidOperation, ValueError, KeyError):
            await message.answer("❌ Не удалось рассчитать NC по актуальному курсу. Повторите ввод числа использований позже или отмените создание.")
            return
    promo = PromoCode(
        code=code,
        plan=data["plan"],
        duration_hours=data["duration_hours"],
        credits=data["credits"],
        max_uses=uses,
        used_count=0,
        expires_at=None,
        enabled=True,
        created_by=user.telegram_id,
        created_at=datetime.utcnow(),
    )
    session.add(promo)
    from sqlalchemy.exc import IntegrityError
    try:
        await log_action(
            session, user, settings, "promo_create", "promo", code,
            f"plan={data['plan']} hours={data['duration_hours']} "
            f"credits={data['credits']} uses={uses}",
        )
        await session.commit()
    except IntegrityError:
        await session.rollback()
        await state.clear()
        await message.answer("❌ Промокод с таким кодом уже существует.")
        return
    await state.clear()

    await message.answer(
        f"✅ Промокод <b>{code}</b> создан:\n"
        f"Тариф: {data['plan'].upper()} · {data['duration_hours']} ч · "
        f"дополнительно: {data['credits']} NC · лимит: {uses}\n"
        "При активации также начисляются обычные NC выбранного тарифа."
    )
    items = await _list_items(session)
    await message.answer(
        "🎁 <b>Акции и промокоды</b> (обновлено):",
        reply_markup=promo_kb(items[:8], 0, max(1, (len(items) + 7) // 8)),
    )


# --------------------------------------------------------------- карточка


async def _show_card(
    callback: CallbackQuery, session: "AsyncSession", promo: PromoCode
) -> None:
    status = "✅ активен" if promo.enabled else "⏸ отключён"
    text = (
        f"🎁 <b>Промокод {promo.code}</b>\n\n"
        f"Статус: {status}\n"
        f"Тариф: {promo.plan.upper()}\n"
        f"Срок: {promo.duration_hours} ч\n"
        f"Кредиты: {promo.credits} NC\n"
        f"Использовано: {promo.used_count}/{promo.max_uses}\n"
        f"Создан: {promo.created_at:%d.%m.%Y %H:%M}"
    )
    await admin_edit(
        callback, text, promo_card_kb(promo.id, promo.enabled)
    )


@router.callback_query(F.data.startswith("a:promo:"))
async def cb_promo_card(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    if await ensure_admin(callback, user, settings, Permission.MANAGE_SUBS) is None:
        return
    parts = callback.data.split(":")
    try:
        promo_id = int(parts[2])
    except (IndexError, ValueError):
        await _show_list(callback, session)
        return
    action = parts[3] if len(parts) > 3 else None

    promo = await session.get(PromoCode, promo_id)
    if promo is None:
        await _show_list(callback, session)
        return

    if action == "toggle":
        promo.enabled = not promo.enabled
        await log_action(
            session, user, settings, "promo_toggle", "promo", promo.code,
            f"enabled={promo.enabled}",
        )
        await session.commit()
        await _show_card(callback, session, promo)
        return

    if action == "del":
        from aiogram.utils.keyboard import InlineKeyboardBuilder

        b = InlineKeyboardBuilder()
        b.button(text="⚠️ Да, удалить", callback_data=f"a:promo:{promo.id}:del_yes")
        b.button(text="Отмена", callback_data=f"a:promo")
        b.adjust(1, 1)
        await callback.answer()
        await callback.message.edit_text(
            f"🗑 Удалить промокод <b>{promo.code}</b> безвозвратно?",
            reply_markup=b.as_markup(),
        )
        return

    if action == "del_yes":
        code = promo.code
        await session.delete(promo)
        await log_action(
            session, user, settings, "promo_delete", "promo", code
        )
        await session.commit()
        await _show_list(callback, session)
        return

    await _show_card(callback, session, promo)
