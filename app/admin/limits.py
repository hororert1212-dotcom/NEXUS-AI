"""🎛 Лимиты по тарифам: просмотр и редактирование."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.config import Settings
from app.core.permissions import Permission
from app.database.models import Plan, PlanLimit, User
from app.keyboards.admin import back_to_dashboard, limit_values_kb, limits_kb
from app.admin.common import admin_edit, ensure_admin, log_action
from app.services.limits import CATEGORY_LABELS, HOURLY_CATEGORIES
from app.states import AdminStates

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

router = Router(name="admin_limits")

HELP = (
    "Значения:\n"
    "• N > 0 — квота за период\n"
    "• 0 — доступ запрещён для тарифа\n"
    "• -1 — без ограничений (∞)\n\n"
    "Пятичасовые: сообщения, фото, документы, генерация фото.\n"
    "Суточные (00:00 UTC): видео, музыка, звуки, 3D."
)


def _value_label(value: int) -> str:
    if value == -1:
        return "∞ (без лимита)"
    if value == 0:
        return "🚫 запрещено"
    return str(value)


async def _plan_view(
    callback: CallbackQuery, session: "AsyncSession", plan: str
) -> None:
    row = await session.get(PlanLimit, plan)
    if row is None:
        row = PlanLimit(plan=plan, messages=20, photo=2, docs=1, image_gen=1,
                        video=0, music=1, sounds=2, model3d=0)
        session.add(row)
        await session.flush()
    lines = [f"🎛 <b>Лимиты тарифа {plan.upper()}</b>\n"]
    for cat, label in CATEGORY_LABELS.items():
        value = int(getattr(row, cat, 0))
        period = "5 ч" if cat in HOURLY_CATEGORIES else "сутки"
        lines.append(f"• {label}: <b>{_value_label(value)}</b> <i>({period})</i>")
    lines.append(f"\n{HELP}")
    lines.append(f"\nОбновлено: {row.updated_at:%d.%m %H:%M} UTC")
    await admin_edit(
        callback, "\n".join(lines), limit_values_kb(plan)
    )


@router.callback_query(F.data.startswith("a:limits"))
async def cb_limits(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    if await ensure_admin(callback, user, settings, Permission.MANAGE_LIMITS) is None:
        return
    parts = callback.data.split(":")
    if len(parts) == 2:
        await admin_edit(
            callback,
            "🎛 <b>Лимиты по тарифам</b>\n\nВыберите тариф для редактирования.",
            limits_kb(),
        )
        return
    plan = parts[2]
    if plan not in {p.value for p in Plan}:
        await callback.answer("Неизвестный тариф", show_alert=True)
        return
    if len(parts) == 3:
        await _plan_view(callback, session, plan)
        return

    # a:limits:<plan>:<category> — ввод нового значения (FSM)
    category = parts[3]
    if category not in CATEGORY_LABELS:
        await callback.answer("Неизвестная категория", show_alert=True)
        return
    row = await session.get(PlanLimit, plan)
    current = int(getattr(row, category, 0)) if row else 0
    await state.set_state(AdminStates.limit_value)
    await state.update_data(l_plan=plan, l_cat=category)
    await callback.answer()
    await callback.message.answer(
        f"🎛 {CATEGORY_LABELS[category]} · тариф {plan.upper()}\n"
        f"Текущее значение: {_value_label(current)}\n\n"
        f"{HELP}\n\nОтправьте новое значение (целое число):"
    )


@router.message(AdminStates.limit_value, F.text)
async def on_limit_value(
    message: Message,
    state: FSMContext,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    if await ensure_admin(
        _Cb(message), user, settings, Permission.MANAGE_LIMITS
    ) is None:
        await state.clear()
        return
    data = await state.get_data()
    await state.clear()
    plan, category = data.get("l_plan"), data.get("l_cat")
    if not plan or not category:
        await message.answer("Состояние утеряно — откройте заново.")
        return
    try:
        value = int((message.text or "").strip())
    except ValueError:
        await message.answer("Введите целое число: N, 0 или -1.")
        return
    if value < -1 or value > 1_000_000:
        await message.answer("Допустимый диапазон: от -1 до 1 000 000.")
        return
    row = await session.get(PlanLimit, plan)
    if row is None:
        row = PlanLimit(plan=plan, messages=0, photo=0, docs=0, image_gen=0,
                        video=0, music=0, sounds=0, model3d=0)
        session.add(row)
    setattr(row, category, value)
    row.updated_at = datetime.utcnow()
    await log_action(
        session, user, settings, "limit_change", "plan_limit",
        f"{plan}:{category}", str(value),
    )
    await session.commit()
    await message.answer(
        f"✅ {CATEGORY_LABELS[category]} · {plan.upper()} = {_value_label(value)}"
    )


class _Cb:
    """Заглушка CallbackQuery для проверки прав из Message-хендлера."""

    def __init__(self, message: Message):
        self.message = message
        self.from_user = message.from_user

    async def answer(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return None
