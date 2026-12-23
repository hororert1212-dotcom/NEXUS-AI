"""История метаданных запросов и настройка пятичасовых квот."""
from html import escape
from aiogram import F, Router
from aiogram.types import CallbackQuery, Message
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import select
from app.admin.common import admin_edit, ensure_admin, log_action
from app.core.permissions import Permission, has_permission
from app.database.models import Provider, RequestStat, User
from app.services.settings_service import set_value, get_raw
from app.states import AdminStates

router = Router(name="admin_requests")


@router.callback_query(F.data.startswith("a:reqhistory:"))
async def history(callback: CallbackQuery, session, user, settings):
    if await ensure_admin(callback, user, settings, Permission.VIEW_LOGS) is None:
        return
    try:
        page = max(0, int(callback.data.split(":")[-1]))
    except ValueError:
        page = 0
    rows = (await session.execute(select(RequestStat).order_by(RequestStat.id.desc()).offset(page * 10).limit(11))).scalars().all()
    lines = ["📋 <b>История запросов</b>", "Без текстов сообщений. Время UTC.\n"]
    for r in rows[:10]:
        lines.append(f"{r.created_at:%d.%m %H:%M} · ID {r.user_id or '—'} · {escape(r.model_slug or '—')}\n"
                     f"{escape(r.status)} · токены {r.tokens_in}/{r.tokens_out}")
    if not rows:
        lines.append("Записей нет.")
    kb = InlineKeyboardBuilder()
    if page:
        kb.button(text="⬅️", callback_data=f"a:reqhistory:{page - 1}")
    if len(rows) > 10:
        kb.button(text="➡️", callback_data=f"a:reqhistory:{page + 1}")
    kb.button(text="⬅️ Статистика", callback_data="a:stats")
    kb.adjust(2, 1)
    await admin_edit(callback, "\n".join(lines), kb.as_markup())


@router.callback_query(F.data == "a:reqquota")
async def quotas(callback: CallbackQuery, session, user, settings, state: FSMContext):
    if await ensure_admin(callback, user, settings, Permission.MANAGE_LIMITS) is None:
        return
    providers = (await session.execute(select(Provider).order_by(Provider.id))).scalars().all()
    from app.services.polza_only import POLICY_KEY
    if await get_raw(session, POLICY_KEY):
        providers = [provider for provider in providers if provider.name == 'polza']
    lines = ["⚡ <b>Лимиты запросов за 5 часов</b>",
             "Считаются попытки к API, включая ошибки. Лимиты тарифов действуют дополнительно.",
             "Владелец не ограничивается персональной квотой, но ограничивается общей квотой API.\n"]
    for p in providers:
        limit = await get_raw(session, f"request_limit:api:{p.id}")
        lines.append(f"API {p.id} · {escape(p.name)}: {escape(limit or '∞')}")
    lines += ["\nОтправьте: <code>api ID N</code> или <code>user ID N</code>",
              "N: -1 — без лимита, 0 — запрет, положительное — квота. Отмена: /cancel"]
    await state.set_state(AdminStates.request_quota)
    await admin_edit(callback, "\n".join(lines))


@router.message(AdminStates.request_quota, F.text)
async def set_quota(message: Message, session, user, settings, state: FSMContext):
    if not has_permission(user, settings, Permission.MANAGE_LIMITS):
        await state.clear()
        await message.answer("⛔ Нет прав")
        return
    try:
        kind, identifier, value = (message.text or "").strip().lower().split()
        ident, limit = int(identifier), int(value)
        if kind not in {"api", "user"} or ident <= 0 or not -1 <= limit <= 1_000_000:
            raise ValueError
    except ValueError:
        await message.answer("Формат: api ID N или user ID N; N от -1 до 1000000.")
        return
    model = Provider if kind == "api" else User
    target = await session.get(model, ident)
    if target is None:
        await message.answer("API или пользователь с таким ID не найден.")
        return
    from app.services.polza_only import POLICY_KEY
    if kind == "api" and target.name != 'polza' and await get_raw(session, POLICY_KEY):
        await message.answer("Старое подключение скрыто; доступна только Polza.")
        return
    key = f"request_limit:{kind}:{ident}"
    await set_value(session, key, limit, updated_by=user.telegram_id)
    await log_action(session, user, settings, "request_quota_change", kind, str(ident), str(limit))
    await session.commit()
    await state.clear()
    await message.answer(f"✅ Лимит {kind} {ident}: {limit} запросов за 5 часов (-1 = ∞).")
