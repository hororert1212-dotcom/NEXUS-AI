"""Частичная локализация пользовательских экранов; остальные разделы пока на русском."""
from app.services.settings_service import get_raw

LANGUAGES = {'ru': 'Русский', 'en': 'English', 'kk': 'Қазақша'}
MENU = {
    'ru': ['💬 Чат', '🎨 Генерации', '📷 Анализ фото', '📄 Документы', '📁 История', '👤 Профиль и подписка', '🪙 Купить NC', '🎟 Ввести промокод', '🛟 Поддержка', '⚙️ Настройки', '👑 Панель управления'],
    'en': ['💬 Chat', '🎨 Generate', '📷 Photo analysis', '📄 Documents', '📁 History', '👤 Profile and subscription', '🪙 Buy NC', '🎟 Enter promo code', '🛟 Support', '⚙️ Settings', '👑 Admin panel'],
    'kk': ['💬 Чат', '🎨 Жасау', '📷 Фото талдау', '📄 Құжаттар', '📁 Тарих', '👤 Профиль және жазылым', '🪙 NC сатып алу', '🎟 Промокод енгізу', '🛟 Қолдау', '⚙️ Баптаулар', '👑 Басқару панелі'],
}


async def language(session, user_id: int) -> str:
    value = await get_raw(session, f'interface_language:{user_id}')
    return value if value in LANGUAGES else 'ru'
