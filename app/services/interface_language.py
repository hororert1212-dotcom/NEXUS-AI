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


PURCHASE_TEXT = {
    'promo_prompt': ('🎟 Введите промокод (буквы, цифры, дефис):', '🎟 Enter the promo code (letters, digits, hyphen):', '🎟 Промокодты енгізіңіз (әріптер, сандар, дефис):'),
    'promo_format': ('❌ Некорректный формат промокода.', '❌ Invalid promo code format.', '❌ Промокод пішімі қате.'),
    'promo_invalid': ('❌ Промокод недействителен или уже использован.', '❌ The promo code is invalid or has already been used.', '❌ Промокод жарамсыз немесе бұрын қолданылған.'),
    'promo_old': ('❌ Ранее вы уже активировали промокод этого тарифа; его код не сохранился в старой истории.', '❌ You previously redeemed a promo code for this plan; its code was not retained in the old history.', '❌ Бұл тарифке промокод бұрын іске қосылған; ескі тарихта оның коды сақталмаған.'),
    'promo_used': ('❌ Вы уже активировали этот промокод.', '❌ You have already redeemed this promo code.', '❌ Сіз бұл промокодты бұрын іске қосқансыз.'),
    'trial_used': ('❌ Пробная подписка уже использована.', '❌ The trial subscription has already been used.', '❌ Сынақ жазылымы бұрын пайдаланылған.'),
    'promo_success': ('✅ Промокод активирован: {plan} на {hours} ч!\n🪙 Начислено {total} NC (тариф: {base} NC, промокод дополнительно: {extra} NC).', '✅ Promo code redeemed: {plan} for {hours} hours!\n🪙 Credited {total} NC (plan: {base} NC, additional promo credit: {extra} NC).', '✅ Промокод іске қосылды: {plan}, {hours} сағатқа!\n🪙 {total} NC есептелді (тариф: {base} NC, промокод бойынша қосымша: {extra} NC).'),
    'pay_off': ('Платежи отключены', 'Payments are disabled', 'Төлемдер өшірілген'),
    'pay_off_message': ('Платежи отключены.', 'Payments are disabled.', 'Төлемдер өшірілген.'),
    'unknown_plan': ('Неизвестный тариф', 'Unknown plan', 'Белгісіз тариф'),
    'trial_disabled': ('TRIAL-акция отключена', 'The TRIAL offer is disabled', 'TRIAL ұсынысы өшірілген'),
    'trial_already': ('TRIAL уже использован', 'TRIAL has already been used', 'TRIAL бұрын пайдаланылған'),
    'invoice_error': ('Не удалось создать счёт', 'Could not create the invoice', 'Төлем шотын жасау мүмкін болмады'),
    'topup': ('🪙 Пополнение баланса NC через Telegram Stars.\nПримеры: 1 ⭐ → {one} NC; 10 ⭐ → {ten} NC; 100 ⭐ → {hundred} NC.\nВведите целую сумму от 1 до 10000 ⭐. Отмена: /cancel', '🪙 Add NC using Telegram Stars.\nExamples: 1 ⭐ → {one} NC; 10 ⭐ → {ten} NC; 100 ⭐ → {hundred} NC.\nEnter a whole amount from 1 to 10000 ⭐. Cancel: /cancel', '🪙 Telegram Stars арқылы NC балансын толтыру.\nМысалдар: 1 ⭐ → {one} NC; 10 ⭐ → {ten} NC; 100 ⭐ → {hundred} NC.\n1 мен 10000 ⭐ аралығындағы бүтін соманы енгізіңіз. Бас тарту: /cancel'),
    'topup_invalid': ('Введите целую сумму от 1 до 10000 ⭐.', 'Enter a whole amount from 1 to 10000 ⭐.', '1 мен 10000 ⭐ аралығындағы бүтін соманы енгізіңіз.'),
}


def purchase_text(lang: str, key: str, **kwargs) -> str:
    index = {'ru': 0, 'en': 1, 'kk': 2}.get(lang, 0)
    return PURCHASE_TEXT[key][index].format(**kwargs)
