"""Хендлеры бота (роутеры)."""

from aiogram import Router


def setup_routers() -> Router:
    """Собирает все роутеры приложения в один."""
    from app.handlers import (
        chat,
        documents,
        groups,
        group_duel,
        group_preferences,
        image_generation,
        media,
        payments,
        personas,
        profile,
        settings as user_settings,
        start,
        subscriptions,
        support,
        vision,
        voice,
    )
    from app.admin import (
        audit,
        broadcast,
        dashboard,
        finance,
        limits,
        monitoring,
        providers,
        quick_checks,
        promos,
        requests as admin_requests,
        settings as admin_settings,
        security,
        support as admin_support,
        subscriptions as admin_subs,
        users,
    )

    root = Router(name="root")
    # Порядок важен: специфичные роутеры раньше общих
    root.include_router(group_duel.router)   # диалог моделей до группового обработчика
    root.include_router(groups.router)        # изоляция групп до личных хендлеров
    root.include_router(payments.router)      # платежи, pre_checkout
    root.include_router(start.router)         # /start, меню
    root.include_router(image_generation.router)  # ручная бета генерации изображений
    root.include_router(personas.router)       # персонажи до общего чат-обработчика
    root.include_router(chat.router)          # AI-чат
    root.include_router(vision.router)        # фото
    root.include_router(documents.router)     # документы
    root.include_router(voice.router)         # голосовые вне сценариев поддержки
    root.include_router(media.router)         # генерации (в разработке)
    root.include_router(subscriptions.router) # подписки
    root.include_router(support.router)       # поддержка (пользователь)
    root.include_router(profile.router)       # профиль, лимиты
    root.include_router(group_preferences.router) # личные параметры групп
    root.include_router(user_settings.router) # настройки пользователя
    # Администрирование
    root.include_router(dashboard.router)
    root.include_router(quick_checks.router)
    root.include_router(monitoring.router)
    root.include_router(users.router)
    root.include_router(admin_subs.router)
    root.include_router(finance.router)
    root.include_router(admin_support.router)
    root.include_router(providers.router)
    root.include_router(limits.router)
    root.include_router(broadcast.router)
    root.include_router(audit.router)
    root.include_router(security.router)
    root.include_router(promos.router)
    root.include_router(admin_settings.router)
    root.include_router(admin_requests.router)
    return root
