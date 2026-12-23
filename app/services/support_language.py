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
