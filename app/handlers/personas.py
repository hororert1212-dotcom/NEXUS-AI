"""Развлекательные характеры в личном меню."""
from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.services import personas

router = Router(name='personas')
router.callback_query.filter(F.message.chat.type == 'private')


async def _show(callback, session, user):
    from app.services.interface_language import language
    lang = await language(session, user.telegram_id)
    current = await personas.get(session, 'private', user.telegram_id)
    b = InlineKeyboardBuilder()
    for key, (label, _) in personas.PERSONAS.items():
        b.button(text=('✅ ' if key == current else '') + personas.label(key, lang), callback_data='p:set:' + key)
    b.button(text={'ru': '💬 Открыть чат', 'en': '💬 Open chat', 'kk': '💬 Чатты ашу'}[lang], callback_data='m:chat')
    b.button(text={'ru': '🏠 Главное меню', 'en': '🏠 Main menu', 'kk': '🏠 Басты мәзір'}[lang], callback_data='m:menu')
    b.adjust(1)
    text = ('🎭 <b>Персонажи</b>\n\n'
            f'Выбран: <b>{personas.label(current, lang)}</b>. Выберите характер, затем откройте чат или просто напишите сообщение.\n\n'
            'Это развлекательный стиль ответов выбранной вами модели, не отдельная модель; '
            'результат зависит от модели. Обычные лимиты и списание NC сохраняются. '
            'Переключение бесплатно и не отправляет запрос ИИ. Настройка действует только в личном чате; '
            'для группы администратор выбирает характер в /group_settings или /characters.\n\n'
            '«Дерзкий» может использовать ненормативную лексику. Прежняя история остаётся в диалоге: при желании начните новый чат.')
    if lang == 'en':
        text = (f'🎭 <b>Characters</b>\n\nSelected: <b>{personas.label(current, lang)}</b>. Choose a character, then open the chat or send a message.\n\n'
                'This is a playful style for your selected model, not a separate model. Results depend on the model; normal NC charges and limits apply. '
                'Changing character is free and makes no AI request. This setting applies only to private chat; a group administrator chooses separately in /group_settings or /characters. '
                'Cheeky may use strong language. The existing chat history remains; start a new chat if desired.')
    elif lang == 'kk':
        text = (f'🎭 <b>Кейіпкерлер</b>\n\nТаңдалды: <b>{personas.label(current, lang)}</b>. Кейіпкерді таңдап, чатты ашыңыз немесе хабарлама жіберіңіз.\n\n'
                'Бұл бөлек модель емес, таңдалған модельдің ойын-сауық стилі. Нәтиже модельге байланысты; әдеттегі NC төлемі мен лимиттер сақталады. '
                'Кейіпкерді ауыстыру тегін және ЖИ сұрауын жібермейді. Бұл баптау тек жеке чатқа қатысты; топ әкімшісі /group_settings немесе /characters арқылы бөлек таңдайды. '
                'Өжет кейіпкер балағат сөздер қолдануы мүмкін. Бұрынғы чат тарихы сақталады; қажет болса жаңа чат ашыңыз.')
    try:
        await callback.message.edit_text(text, reply_markup=b.as_markup(), parse_mode='HTML')
    except TelegramBadRequest as exc:
        if 'not modified' not in str(exc).lower():
            await callback.message.answer(text, reply_markup=b.as_markup(), parse_mode='HTML')


async def _clear_image_input(state):
    if state is not None:
        from app.handlers.image_generation import ImageInputStates
        if await state.get_state() == ImageInputStates.prompt.state:
            await state.clear()


@router.callback_query(F.data == 'p:home')
async def home(callback: CallbackQuery, session, user, state=None):
    await _clear_image_input(state)
    await callback.answer()
    await _show(callback, session, user)


@router.callback_query(F.data.startswith('p:set:'))
async def select(callback: CallbackQuery, session, user, state=None):
    choice = callback.data.rsplit(':', 1)[-1]
    if choice not in personas.PERSONAS:
        await callback.answer('Неизвестный персонаж.', show_alert=True)
        return
    await _clear_image_input(state)
    await personas.choose(session, 'private', user.telegram_id, choice, user.telegram_id)
    await session.commit()
    await callback.answer('Персонаж сохранён')
    await _show(callback, session, user)
