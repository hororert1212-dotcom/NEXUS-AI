"""Статические переводы начала пользовательского обращения в поддержку."""

CATEGORIES = {
    'en': {'payment': '💳 Payment problem', 'subscription': '💎 Subscription problem', 'ai_error': '🤖 AI error', 'generation_error': '🎨 Generation error', 'app_error': '🐞 App error', 'proposal': '💡 Suggestion', 'block_appeal': '🛡 Block appeal', 'other': '❓ Other'},
    'kk': {'payment': '💳 Төлем мәселесі', 'subscription': '💎 Жазылым мәселесі', 'ai_error': '🤖 ЖИ қатесі', 'generation_error': '🎨 Генерация қатесі', 'app_error': '🐞 Қолданба қатесі', 'proposal': '💡 Ұсыныс', 'block_appeal': '🛡 Бұғаттауға шағым', 'other': '❓ Басқа'},
}

TEXTS = {
    'ru': {
        'menu': '🛟 <b>Техническая поддержка</b>\n\nМы поможем с оплатой, подпиской, ошибками нейросетей и приложением.\n\nКаждому обращению присваивается уникальный номер.',
        'create': '📝 <b>Создание обращения</b>\n\nШаг 1/3 — выберите категорию:',
        'describe': 'Шаг 2/3 — опишите проблему подробно (текстом):\n\nЧто произошло? Что вы ожидали? Как повторить?',
        'attach': 'Шаг 3/3 — прикрепите вложения (фото, видео, документы, голосовые) или нажмите «✅ Готово» без вложений.',
        'done': '✅ Готово, создать обращение', 'cancel': '❌ Отмена',
        'menu_buttons': ('📝 Создать обращение', '📂 Мои обращения', '❓ Частые вопросы', '📖 Инструкция', '⬅️ Назад'),
    },
    'en': {
        'menu': '🛟 <b>Support</b>\n\nWe can help with payments, subscriptions, AI errors and the application.\n\nEach request receives a unique number.',
        'create': '📝 <b>Create a request</b>\n\nStep 1/3 — choose a category:',
        'describe': 'Step 2/3 — describe the issue in detail:\n\nWhat happened? What did you expect? How can it be reproduced?',
        'attach': 'Step 3/3 — attach photos, videos, documents or voice messages, or press “✅ Done” without attachments.',
        'done': '✅ Done, create request', 'cancel': '❌ Cancel',
        'menu_buttons': ('📝 Create a request', '📂 My requests', '❓ FAQ', '📖 Guide', '⬅️ Back'),
    },
    'kk': {
        'menu': '🛟 <b>Қолдау қызметі</b>\n\nТөлем, жазылым, ЖИ және қолданба мәселелері бойынша көмектесеміз.\n\nӘр өтінішке бірегей нөмір беріледі.',
        'create': '📝 <b>Өтініш жасау</b>\n\n1/3 қадам — санатты таңдаңыз:',
        'describe': '2/3 қадам — мәселені толық сипаттаңыз:\n\nНе болды? Не күттіңіз? Қалай қайталауға болады?',
        'attach': '3/3 қадам — фото, бейне, құжат немесе дауыстық хабарлама тіркеңіз, не тіркемесіз «✅ Дайын» түймесін басыңыз.',
        'done': '✅ Дайын, өтініш жасау', 'cancel': '❌ Бас тарту',
        'menu_buttons': ('📝 Өтініш жасау', '📂 Менің өтініштерім', '❓ Жиі сұрақтар', '📖 Нұсқаулық', '⬅️ Артқа'),
    },
}


def categories(lang: str) -> dict[str, str]:
    if lang in CATEGORIES:
        return CATEGORIES[lang]
    from app.services.support import CATEGORY_LABELS
    return CATEGORY_LABELS


def text(lang: str, key: str):
    return TEXTS.get(lang, TEXTS['ru'])[key]

TEXTS['ru'].update({
    'attached': '📎 Добавлено: {kind} ({count} вл.). Ещё или «Готово»:',
    'kinds': {'photo': 'Фото', 'document': 'Документ', 'video': 'Видео', 'voice': 'Голосовое'},
    'confirm': '📋 <b>Проверьте обращение</b>\n\nКатегория: {category}\nОписание: {description}\nВложений: {count}\n\nСоздать обращение?',
    'confirm_button': '✅ Создать',
    'created': '✅ Обращение создано: <b>№{number}</b>\nКатегория: {category}\n\nСотрудник поддержки ответит в этом чате. Статус можно посмотреть командой /start → 🛟 Поддержка.',
})
TEXTS['en'].update({
    'attached': '📎 {kind} added ({count} attachments). Add another or press “Done”:',
    'kinds': {'photo': 'Photo', 'document': 'Document', 'video': 'Video', 'voice': 'Voice message'},
    'confirm': '📋 <b>Review your request</b>\n\nCategory: {category}\nDescription: {description}\nAttachments: {count}\n\nCreate the request?',
    'confirm_button': '✅ Create',
    'created': '✅ Request created: <b>#{number}</b>\nCategory: {category}\n\nA support agent will reply in this chat. To check its status, use /start → 🛟 Support.',
})
TEXTS['kk'].update({
    'attached': '📎 {kind} қосылды (тіркеме: {count}). Тағы қосыңыз немесе «Дайын» басыңыз:',
    'kinds': {'photo': 'Фото', 'document': 'Құжат', 'video': 'Бейне', 'voice': 'Дауыстық хабарлама'},
    'confirm': '📋 <b>Өтінішті тексеріңіз</b>\n\nСанат: {category}\nСипаттама: {description}\nТіркемелер: {count}\n\nӨтініш жасалсын ба?',
    'confirm_button': '✅ Жасау',
    'created': '✅ Өтініш жасалды: <b>№{number}</b>\nСанат: {category}\n\nҚолдау қызметі осы чатта жауап береді. Күйін /start → 🛟 Қолдау арқылы қараңыз.',
})

STATUSES = {
    'en': {'new': '🆕 New', 'accepted': '✅ Accepted', 'in_progress': '🔧 In progress', 'waiting_user': '⏳ Waiting for user', 'transferred': '🔄 Transferred', 'resolved': '☑️ Resolved', 'rejected': '❌ Rejected', 'closed': '📌 Closed'},
    'kk': {'new': '🆕 Жаңа', 'accepted': '✅ Қабылданды', 'in_progress': '🔧 Қаралуда', 'waiting_user': '⏳ Жауап күтілуде', 'transferred': '🔄 Берілді', 'resolved': '☑️ Шешілді', 'rejected': '❌ Қабылданбады', 'closed': '📌 Жабылды'},
}

TEXTS['ru'].update({'list': '📂 <b>Мои обращения</b>', 'list_empty': '\n\nОбращений пока нет.', 'new': '➕ Новое', 'back': '⬅️ Назад', 'reply': '✉️ Ответить', 'close': '✅ Закрыть', 'reopen': '🔄 Открыть заново', 'to_list': '⬅️ К обращениям', 'not_found': 'Обращение не найдено', 'ticket': 'Обращение', 'status': 'Статус', 'category': 'Категория', 'created_label': 'Создано', 'you': 'Вы', 'support': '🛟 Поддержка', 'rating': 'Ваша оценка', 'reply_prompt': '✉️ Ваш ответ в обращение №{number}:', 'reply_sent': '✅ Ответ отправлен в обращение №{number}.'})
TEXTS['en'].update({'list': '📂 <b>My requests</b>', 'list_empty': '\n\nNo requests yet.', 'new': '➕ New', 'back': '⬅️ Back', 'reply': '✉️ Reply', 'close': '✅ Close', 'reopen': '🔄 Reopen', 'to_list': '⬅️ Back to requests', 'not_found': 'Request not found', 'ticket': 'Request', 'status': 'Status', 'category': 'Category', 'created_label': 'Created', 'you': 'You', 'support': '🛟 Support', 'rating': 'Your rating', 'reply_prompt': '✉️ Your reply to request #{number}:', 'reply_sent': '✅ Reply sent to request #{number}.'})
TEXTS['kk'].update({'list': '📂 <b>Менің өтініштерім</b>', 'list_empty': '\n\nӘзірге өтініштер жоқ.', 'new': '➕ Жаңа', 'back': '⬅️ Артқа', 'reply': '✉️ Жауап беру', 'close': '✅ Жабу', 'reopen': '🔄 Қайта ашу', 'to_list': '⬅️ Өтініштерге оралу', 'not_found': 'Өтініш табылмады', 'ticket': 'Өтініш', 'status': 'Күйі', 'category': 'Санат', 'created_label': 'Жасалған', 'you': 'Сіз', 'support': '🛟 Қолдау', 'rating': 'Сіздің бағаңыз', 'reply_prompt': '✉️ №{number} өтінішіне жауабыңыз:', 'reply_sent': '✅ Жауап №{number} өтінішіне жіберілді.'})


def statuses(lang: str) -> dict[str, str]:
    if lang in STATUSES:
        return STATUSES[lang]
    from app.services.support import STATUS_LABELS
    return STATUS_LABELS

TEXTS['ru'].update({'closed': 'Обращение закрыто', 'closed_rate': '✅ Обращение №{number} закрыто.\nОцените качество помощи от 1 до 5:', 'reopened': 'Обращение открыто заново', 'reopen_expired': 'Повторное открытие возможно только в течение 24 часов', 'rated': 'Спасибо за оценку: {rating}/5', 'rating_saved': '⭐ Спасибо! Оценка {rating}/5 сохранена.', 'rating_unavailable': 'Оценка доступна только для закрытых обращений', 'home': '🏠 Меню'})
TEXTS['en'].update({'closed': 'Request closed', 'closed_rate': '✅ Request #{number} is closed.\nRate the support from 1 to 5:', 'reopened': 'Request reopened', 'reopen_expired': 'Reopening is available only within 24 hours', 'rated': 'Thank you for rating: {rating}/5', 'rating_saved': '⭐ Thank you! Your {rating}/5 rating has been saved.', 'rating_unavailable': 'Rating is available only for closed requests', 'home': '🏠 Menu'})
TEXTS['kk'].update({'closed': 'Өтініш жабылды', 'closed_rate': '✅ №{number} өтініші жабылды.\nКөмек сапасын 1-ден 5-ке дейін бағалаңыз:', 'reopened': 'Өтініш қайта ашылды', 'reopen_expired': 'Қайта ашу тек 24 сағат ішінде қолжетімді', 'rated': 'Бағаңызға рақмет: {rating}/5', 'rating_saved': '⭐ Рақмет! {rating}/5 бағаңыз сақталды.', 'rating_unavailable': 'Баға тек жабылған өтініштер үшін қолжетімді', 'home': '🏠 Мәзір'})
