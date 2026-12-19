"""Роли и права доступа.

Владелец определяется через OWNER_ID в окружении и всегда имеет OWNER-роль.
Проверка прав выполняется на серверной стороне при каждом действии —
скрытия кнопок недостаточно.
"""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:  # pragma: no cover - только для типов
    from app.config import Settings
    from app.database.models import User


class Role(str, Enum):
    OWNER = "owner"
    ADMIN = "admin"
    SUPPORT = "support"
    MODERATOR = "moderator"
    USER = "user"


class Permission(str, Enum):
    VIEW_ADMIN = "view_admin"            # доступ к панели управления
    MONITORING = "monitoring"            # мониторинг системы
    MANAGE_USERS = "manage_users"        # управление пользователями
    MANAGE_SUBS = "manage_subs"          # управление подписками
    VIEW_FINANCE = "view_finance"        # финансовая аналитика
    MANAGE_KEYS = "manage_keys"          # реестр API-ключей (только OWNER)
    MANAGE_LIMITS = "manage_limits"      # лимиты и тарифы
    MANAGE_SETTINGS = "manage_settings"  # настройки системы
    HANDLE_TICKETS = "handle_tickets"    # обработка обращений
    BROADCAST = "broadcast"              # рассылки
    VIEW_LOGS = "view_logs"              # журнал действий


# Матрица прав по ролям
_ROLE_PERMISSIONS: dict[Role, set[Permission]] = {
    Role.OWNER: set(Permission),  # все права
    Role.ADMIN: {
        Permission.VIEW_ADMIN,
        Permission.MONITORING,
        Permission.MANAGE_USERS,
        Permission.MANAGE_SUBS,
        Permission.VIEW_FINANCE,
        Permission.MANAGE_LIMITS,
        Permission.MANAGE_SETTINGS,
        Permission.HANDLE_TICKETS,
        Permission.BROADCAST,
        Permission.VIEW_LOGS,
    },
    Role.SUPPORT: {Permission.HANDLE_TICKETS},
    Role.MODERATOR: {Permission.HANDLE_TICKETS},
    Role.USER: set(),
}

STAFF_ROLES = {Role.OWNER, Role.ADMIN, Role.SUPPORT, Role.MODERATOR}


class PermissionDenied(Exception):
    """Исключение: у пользователя нет необходимых прав."""

    def __init__(self, permission: Permission | str):
        self.permission = permission
        super().__init__(f"Недостаточно прав: {permission}")


def effective_role(user: Optional["User"], settings: "Settings") -> Role:
    """Фактическая роль с учётом OWNER_ID из окружения."""
    if user is None:
        return Role.USER
    if settings.owner_id and user.telegram_id == settings.owner_id:
        return Role.OWNER
    try:
        return Role(user.role)
    except ValueError:
        return Role.USER


def is_owner(user: Optional["User"], settings: "Settings") -> bool:
    return effective_role(user, settings) is Role.OWNER


def is_admin(user: Optional["User"], settings: "Settings") -> bool:
    return effective_role(user, settings) in {Role.OWNER, Role.ADMIN}


def is_staff(user: Optional["User"], settings: "Settings") -> bool:
    return effective_role(user, settings) in STAFF_ROLES


def has_permission(
    user: Optional["User"], settings: "Settings", permission: Permission
) -> bool:
    role = effective_role(user, settings)
    return permission in _ROLE_PERMISSIONS.get(role, set())


def require(
    user: Optional["User"], settings: "Settings", permission: Permission
) -> Role:
    """Проверяет право; бросает PermissionDenied при отказе.

    Возвращает фактическую роль (для журнала действий).
    """
    role = effective_role(user, settings)
    if permission not in _ROLE_PERMISSIONS.get(role, set()):
        raise PermissionDenied(permission)
    return role
