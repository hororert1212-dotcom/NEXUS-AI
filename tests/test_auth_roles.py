"""Тесты регистрации, ролей и прав доступа (п. 1–3 чек-листа)."""

from __future__ import annotations

import pytest

from app.core.permissions import (
    Permission,
    PermissionDenied,
    Role,
    effective_role,
    has_permission,
    is_admin,
    is_owner,
    require,
)


async def test_register_new_user(session, tg_user_factory):
    """1. Регистрация нового пользователя."""
    from app.database.repositories import users as users_repo

    tg = tg_user_factory(user_id=555, username="newbie")
    user, created = await users_repo.get_or_create_user(session, tg)
    assert created is True
    assert user.telegram_id == 555
    assert user.plan == "free"
    assert user.role == "user"
    assert user.trial_used is False

    # Повторное обращение — не создаёт нового
    user2, created2 = await users_repo.get_or_create_user(session, tg)
    assert created2 is False
    assert user2.telegram_id == 555


async def test_owner_detection(session, user_factory, settings):
    """2. Определение владельца через OWNER_ID."""
    owner = await user_factory(user_id=settings.owner_id, role="user")
    plain = await user_factory(user_id=777, role="user")

    assert effective_role(owner, settings) is Role.OWNER
    assert is_owner(owner, settings) is True
    assert effective_role(plain, settings) is Role.USER
    assert is_owner(plain, settings) is False


async def test_admin_vs_user_permissions(session, user_factory, settings):
    """3. Отказ обычному пользователю в доступе к админке."""
    plain = await user_factory(user_id=777, role="user")
    admin = await user_factory(user_id=778, role="admin")
    support = await user_factory(user_id=779, role="support")

    # Обычный пользователь: ни одного административного права
    with pytest.raises(PermissionDenied):
        require(plain, settings, Permission.VIEW_ADMIN)
    with pytest.raises(PermissionDenied):
        require(plain, settings, Permission.MANAGE_USERS)
    with pytest.raises(PermissionDenied):
        require(plain, settings, Permission.HANDLE_TICKETS)
    assert has_permission(plain, settings, Permission.VIEW_ADMIN) is False

    # Администратор: админка есть, реестра ключей нет
    assert has_permission(admin, settings, Permission.VIEW_ADMIN) is True
    assert has_permission(admin, settings, Permission.MANAGE_KEYS) is False
    with pytest.raises(PermissionDenied):
        require(admin, settings, Permission.MANAGE_KEYS)

    # Сотрудник поддержки: только тикеты
    assert has_permission(support, settings, Permission.HANDLE_TICKETS) is True
    assert has_permission(support, settings, Permission.VIEW_FINANCE) is False
    with pytest.raises(PermissionDenied):
        require(support, settings, Permission.VIEW_FINANCE)

    # Владелец: всё
    owner = await user_factory(user_id=settings.owner_id, role="user")
    for perm in Permission:
        assert has_permission(owner, settings, perm) is True, perm


async def test_admin_sees_only_tickets(session, user_factory, settings):
    """Сотрудник поддержки не видит API-ключи, финансы и диалоги."""
    support = await user_factory(user_id=780, role="support")
    with pytest.raises(PermissionDenied):
        require(support, settings, Permission.MANAGE_KEYS)
    with pytest.raises(PermissionDenied):
        require(support, settings, Permission.VIEW_FINANCE)
    with pytest.raises(PermissionDenied):
        require(support, settings, Permission.MANAGE_USERS)


async def test_get_or_create_user_recovers_from_race(
    session, monkeypatch, tg_user_factory
):
    """Гонка регистрации: параллельный update уже вставил строку.

    Рестарт бота → aiogram обрабатывает накопленные апдейты одновременно:
    два потока видят «пользователя нет» и об начинают вставку. Второй
    получает IntegrityError (UNIQUE users.telegram_id) — функция должна
    вернуть существующего пользователя, а не уронить обработчик.
    """
    from app.database.repositories import users as users_repo

    tg_user = tg_user_factory(user_id=777001)

    # «Другой поток» уже создал пользователя и закоммитил
    created_user, was_created = await users_repo.get_or_create_user(
        session, tg_user
    )
    await session.commit()
    assert was_created is True
    # убираем из identity map — чтобы конфликт дал настоящий
    # INSERT-UNIQUE из БД, а не предупреждение SQLAlchemy
    session.expunge(created_user)

    # Имитируем устаревшее чтение: первый get() не видит строку
    real_get = session.get
    calls = {"n": 0}

    async def stale_get(entity, ident, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return None  # «проглядели» — вставка уже закоммичена
        return await real_get(entity, ident, *args, **kwargs)

    monkeypatch.setattr(session, "get", stale_get)

    user, was_created = await users_repo.get_or_create_user(session, tg_user)
    assert was_created is False
    assert user.telegram_id == 777001
    assert user.first_name == created_user.first_name
