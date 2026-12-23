"""Разделы генераций (фото, видео, музыка, звуки, 3D, голос).

Генерация изображений подключена как бета; остальные разделы показывают честный статус.
Голосовые могут обрабатываться локальным STT при настройке владельцем.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.keyboards.user import planned_feature_kb, voice_feature_kb

router = Router(name="media")

FEATURES: dict[str, tuple[str, str]] = {
    "m:gen_photo": (
        "🎨 Генерация изображений",
        "Генерация фото (FLUX, Stable Diffusion, GPT Image, Imagen) "
        "будет подключена на этапе 2 проекта.",
    ),
    "m:video": (
        "🎬 Генерация видео",
        "Генерация видео (Wan, LTX-Video, Kling, Runway, Veo) "
        "будет подключена на этапе 2 проекта.",
    ),
    "m:music": (
        "🎵 Генерация музыки",
        "Генерация музыки (MusicGen, ACE-Step, Stable Audio) "
        "будет подключена на этапе 2 проекта.",
    ),
    "m:sounds": (
        "🔊 Генерация звуков",
        "Генерация звуков и эффектов (AudioGen, Stable Audio) "
        "будет подключена на этапе 2 проекта.",
    ),
    "m:s3d": (
        "🧊 Генерация 3D-моделей",
        "Генерация 3D (TripoSR, Hunyuan3D, Meshy, Tripo AI) "
        "будет подключена на этапе 2 проекта.",
    ),
    "m:voice": (
        "🎙 Голос: озвучка и распознавание",
        "Озвучка текста (TTS) и распознавание голоса (STT) "
        "будут подключены на этапе 2 проекта.",
    ),
}


def _make_handler(key: str):
    title, description = FEATURES[key]
    titles = {
        'en': {'m:gen_photo': '🎨 Image generation', 'm:video': '🎬 Video generation',
               'm:music': '🎵 Music generation', 'm:sounds': '🔊 Sound generation',
               'm:s3d': '🧊 3D generation', 'm:voice': '🎙 Voice: speech and recognition'},
        'kk': {'m:gen_photo': '🎨 Сурет генерациясы', 'm:video': '🎬 Бейне генерациясы',
               'm:music': '🎵 Музыка генерациясы', 'm:sounds': '🔊 Дыбыс генерациясы',
               'm:s3d': '🧊 3D генерациясы', 'm:voice': '🎙 Дауыс: дыбыстау және тану'},
    }

    async def handler(callback: CallbackQuery, session, user, settings=None, state: FSMContext = None) -> None:
        from app.services.interface_language import language
        lang = await language(session, user.telegram_id)
        if lang == 'ru':
            text = (f"🟠 <b>{title}</b>\n\n{description}\n\n"
                    "Этот раздел пока не реализован, результаты не имитируются."
                    " Актуальный статус: ROADMAP.md / PROGRESS.md.")
        else:
            body = {'en': 'This feature is planned for stage 2 and is not implemented yet. Results are not simulated.',
                    'kk': 'Бұл функция 2-кезеңге жоспарланған және әлі іске асырылмаған. Нәтижелер имитацияланбайды.'}[lang]
            text = f"🟠 <b>{titles[lang][key]}</b>\n\n{body}"
        if key == 'm:voice' and settings is not None:
            from app.services.local_speech import configured
            if configured(settings):
                text = {
                    'ru': '🎙 <b>Распознавание голоса</b>\n\nОтправьте голосовое в личный чат: бот вернёт локально распознанный текст. До 2 минут и 10 МБ. Списывается один запрос лимита сообщений, NC не списываются. Текст автоматически не отправляется в AI-чат; возможны ошибки. Озвучка пока не подключена.',
                    'en': '🎙 <b>Speech recognition</b>\n\nSend a voice message privately to receive a local transcription. Up to 2 minutes and 10 MB. Uses one message-limit request, no NC. Text is not sent to AI chat automatically; errors are possible. Speech generation is not connected yet.',
                    'kk': '🎙 <b>Сөйлеуді тану</b>\n\nЖеке чатқа дауыс хабарламасын жіберіңіз: мәтін жергілікті танылады. 2 минутқа және 10 МБ-қа дейін. Бір хабарлама лимиті жұмсалады, NC алынбайды. Мәтін ЖИ чатына автоматты жіберілмейді; қателер болуы мүмкін. Дыбыстау әлі қосылмаған.',
                }[lang]
            else:
                text = {
                    'ru': '🎙 <b>Распознавание голоса</b>\n\nЛокальное распознавание можно подключить на компьютере владельца через whisper.cpp и FFmpeg, но сейчас оно не настроено. Озвучка пока не подключена. NC не списываются.',
                    'en': '🎙 <b>Speech recognition</b>\n\nLocal transcription can be configured on the owner’s computer using whisper.cpp and FFmpeg, but it is not configured now. Speech generation is not connected yet. No NC are charged.',
                    'kk': '🎙 <b>Сөйлеуді тану</b>\n\nЖергілікті тануды иесінің компьютерінде whisper.cpp және FFmpeg арқылы баптауға болады, бірақ қазір бапталмаған. Дыбыстау әлі қосылмаған. NC алынбайды.',
                }[lang]
        markup = voice_feature_kb(lang) if key == 'm:voice' else planned_feature_kb(lang)
        if key == 'm:gen_photo':
            from app.core.permissions import is_owner
            from app.handlers.image_generation import ImageInputStates
            if state is not None and await state.get_state() == ImageInputStates.prompt.state:
                await state.clear()
            owner_private = settings is not None and callback.message.chat.type == 'private' and is_owner(user, settings)
            if owner_private:
                text = {
                    'ru': '🎨 <b>Изображения · бета</b>\n\nДоступны Z-Image (рекомендуется и выбрана по умолчанию) и Seedream 4. Создайте изображение через Polza: проверьте резерв и подтвердите один платный запрос. Готовое изображение придёт в чат. Результаты и резервы доступны в заданиях.\n\nНеоднозначные расходы требуют сверки; повторная генерация автоматически не запускается.',
                    'en': '🎨 <b>Images · beta</b>\n\nCreate an image with Polza: choose a model, review the reserve, and confirm one paid request. Check results and reserves in jobs. Uncertain charges require review; generation is never retried automatically.',
                    'kk': '🎨 <b>Суреттер · бета</b>\n\nPolza арқылы сурет жасаңыз: модельді таңдап, резервті тексеріп, бір ақылы сұрауды растаңыз. Нәтижелер мен резервтер тапсырмаларда. Белгісіз шығындар тексеріледі; автоматты қайталау жоқ.',
                }[lang]
                b = InlineKeyboardBuilder()
                labels = {'ru': ('➕ Создать изображение', '📋 Задания изображений', '⬅️ Генерации'),
                          'en': ('➕ Create image', '📋 Image jobs', '⬅️ Generation'),
                          'kk': ('➕ Сурет жасау', '📋 Сурет тапсырмалары', '⬅️ Жасау')}[lang]
                for button_title, action in zip(labels, ('ig:new', 'ig:jobs', 'm:generate')):
                    b.button(text=button_title, callback_data=action)
                b.adjust(1)
                markup = b.as_markup()
            else:
                text = {'ru': '🎨 <b>Изображения</b>\n\nГенерация пока доступна только владельцу в личном чате (бета).',
                        'en': '🎨 <b>Images</b>\n\nImage generation is currently an owner-only private beta.',
                        'kk': '🎨 <b>Суреттер</b>\n\nСурет жасау әзірге тек иесіне жеке чатта қолжетімді (бета).'}[lang]
                b = InlineKeyboardBuilder()
                b.button(text={'ru': '⬅️ Генерации', 'en': '⬅️ Generation', 'kk': '⬅️ Жасау'}[lang], callback_data='m:generate')
                markup = b.as_markup()
        elif key != 'm:voice':
            b = InlineKeyboardBuilder()
            b.button(text={'ru': '⬅️ Генерации', 'en': '⬅️ Generation', 'kk': '⬅️ Жасау'}[lang], callback_data='m:generate')
            markup = b.as_markup()
        try:
            await callback.message.edit_text(text, reply_markup=markup, parse_mode='HTML')
        except TelegramBadRequest as exc:
            if 'not modified' not in str(exc).lower():
                await callback.message.answer(text, reply_markup=markup, parse_mode='HTML')
        await callback.answer()

    return handler


for _key in FEATURES:
    router.callback_query.register(_make_handler(_key), F.data == _key)


@router.callback_query(F.data == 'voice:check')
async def check_voice_models(callback: CallbackQuery, session, user, settings) -> None:
    """Сверка метаданных каталога, без отправки аудио и платных вызовов."""
    from html import escape
    from app.services.audio_model_check import check
    from app.services.interface_language import language
    lang = await language(session, user.telegram_id)
    await callback.answer()
    result = await check(session, user, settings)
    messages = {
        'ru': ('🎙 <b>Аудиовход моделей из вашего меню</b>',
               'Нет доступных для вашего тарифа моделей Polza в реестре.',
               'Не удалось проверить каталог Polza. Попробуйте позже.',
               'В проверенных моделях каталог не указал аудиовход.',
               'Провайдер заявляет аудиовход у следующих моделей:',
               'Это данные каталога, не проверка реальным запросом. Наличие аудиотарифа не означает, что итоговая стоимость проверена. Передача голосовых этим моделям ещё не подключена: нужен безопасный учёт расходов. Аудио и платные запросы не отправлялись.'),
        'en': ('🎙 <b>Audio input of models in your menu</b>',
               'No Polza models in the registry are available to your plan.',
               'Could not check the Polza catalog. Try again later.',
               'The catalog does not list audio input for the checked models.',
               'The provider advertises audio input for these models:',
               'This is catalog metadata, not a live model test. A listed audio rate does not confirm the final charge. Sending voice messages to these models is not connected yet: safe accounting is required. No audio or paid requests were sent.'),
        'kk': ('🎙 <b>Мәзірдегі модельдердің аудиокірісі</b>',
               'Тарифіңізге қолжетімді Polza модельдері тізілімде жоқ.',
               'Polza каталогын тексеру мүмкін болмады. Кейін қайталаңыз.',
               'Тексерілген модельдерде каталог аудиокірісті көрсетпейді.',
               'Провайдер мына модельдерде аудиокіріс бар деп көрсетеді:',
               'Бұл тек каталог деректері, нақты сұраумен тексерілмеген. Аудио тарифінің болуы соңғы құн расталды дегенді білдірмейді. Дауыс хабарламаларын бұл модельдерге жіберу әлі қосылмаған: шығындарды қауіпсіз есептеу қажет. Аудио және ақылы сұраулар жіберілмеді.'),
    }
    title, no_models, unavailable, empty, found, notice = messages[lang]
    if result.reason == 'no_models':
        body = no_models
    elif result.reason:
        body = unavailable
    elif result.names:
        price_labels = {'ru': 'есть аудиотариф в каталоге', 'en': 'audio rate listed', 'kk': 'каталогта аудио тарифі бар'}
        items = [f"• {escape(name[:120])}" + (f" — {price_labels[lang]}" if name in result.priced_names else '') for name in result.names[:15]]
        if len(result.names) > 15:
            items.append(f'… +{len(result.names) - 15}')
        body = found + '\n' + '\n'.join(items)
    else:
        body = empty
    text = f'{title}\n\n{body}\n\n{notice}'
    try:
        await callback.message.edit_text(text, reply_markup=voice_feature_kb(lang), parse_mode='HTML')
    except TelegramBadRequest as exc:
        if 'not modified' not in str(exc).lower():
            await callback.message.answer(text, reply_markup=voice_feature_kb(lang), parse_mode='HTML')
