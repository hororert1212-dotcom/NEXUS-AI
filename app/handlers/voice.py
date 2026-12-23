"""Локальное распознавание голосовых в личном чате."""
from __future__ import annotations

import asyncio

from aiogram import F, Router
from aiogram.filters.state import StateFilter
from aiogram.types import Message

from app.config import Settings
from app.database.models import User
from app.services import limits, local_speech
from app.services.interface_language import language
from app.services.message_cleanup import preserve_ai_response
from app.utils.text import split_message

router = Router(name='voice')

TEXT = {
    'ru': {
        'unavailable': '🎙 Локальное распознавание голоса пока не настроено владельцем. NC не списаны.',
        'size': '🚫 Голосовое должно быть не больше 10 МБ и 2 минут.',
        'limit': '⚡ Лимит сообщений на 5 часов исчерпан или недоступен на вашем тарифе.',
        'busy': '⏳ Распознавание сейчас занято. Попробуйте позже; лимит возвращён.',
        'error': '❌ Не удалось распознать голосовое. Попробуйте снова; лимит возвращён.',
        'working': '🎙 Распознаю голосовое локально…',
        'result': '🎙 Распознанный текст (возможны ошибки):\n\n',
    },
    'en': {
        'unavailable': '🎙 Local speech recognition has not been configured by the owner. No NC were charged.',
        'size': '🚫 Voice messages must be at most 10 MB and 2 minutes.',
        'limit': '⚡ Your five-hour message limit is exhausted or unavailable on your plan.',
        'busy': '⏳ Speech recognition is busy. Try again later; your limit was restored.',
        'error': '❌ Could not transcribe the message. Try again; your limit was restored.',
        'working': '🎙 Transcribing your voice message locally…',
        'result': '🎙 Transcription (may contain errors):\n\n',
    },
    'kk': {
        'unavailable': '🎙 Жергілікті сөйлеуді тануды иесі әлі баптамаған. NC алынбады.',
        'size': '🚫 Дауыс хабарламасы 10 МБ және 2 минуттан аспауы тиіс.',
        'limit': '⚡ Бес сағаттық хабарлама лимиті таусылды немесе тарифте қолжетімсіз.',
        'busy': '⏳ Сөйлеуді тану бос емес. Кейін қайталаңыз; лимит қайтарылды.',
        'error': '❌ Дауысты тану мүмкін болмады. Қайта көріңіз; лимит қайтарылды.',
        'working': '🎙 Дауыстық хабарлама жергілікті танылуда…',
        'result': '🎙 Танылған мәтін (қателер болуы мүмкін):\n\n',
    },
}


@router.message(StateFilter(None), F.voice)
async def on_voice(message: Message, session, user: User, settings: Settings) -> None:
    if message.chat.type != 'private':
        return
    lang = await language(session, user.telegram_id)
    text = TEXT[lang]
    voice = message.voice
    if not local_speech.configured(settings):
        await message.answer(text['unavailable'])
        return
    if (voice.file_size and voice.file_size > local_speech.MAX_BYTES) or voice.duration > local_speech.MAX_SECONDS:
        await message.answer(text['size'])
        return
    plan = limits.effective_plan(user, settings).value
    quota = limits.limit_value_for(await limits.get_plan_limit(session, plan), 'messages')
    try:
        await limits.reserve(session, user.telegram_id, plan, 'messages')
        await session.commit()
    except limits.LimitExceeded:
        await message.answer(text['limit'])
        return
    success = False
    progress = None
    try:
        progress = await message.answer(text['working'])
        transcript = await local_speech.transcribe(message.bot, voice.file_id, settings)
        with preserve_ai_response():
            for part in split_message(text['result'] + transcript):
                await message.answer(part, parse_mode=None)
        success = True
    except local_speech.SpeechBusy:
        await message.answer(text['busy'])
    except (local_speech.SpeechError, asyncio.TimeoutError, OSError):
        await message.answer(text['error'])
    except asyncio.CancelledError:
        raise
    except Exception:
        # Не логируем содержимое голосового, пути Telegram или распознанный текст.
        await message.answer(text['error'])
    finally:
        if progress is not None:
            try:
                await progress.delete()
            except Exception:
                pass  # Telegram может запретить удаление; автоочистка остаётся активной.
        if not success and quota != -1:
            await limits.refund(session, user.telegram_id, 'messages')
            await session.commit()
