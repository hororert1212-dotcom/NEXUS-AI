"""Тесты локального STT: фиктивные инструменты и Telegram, реальных API-вызовов нет."""
import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.database.models import LimitPeriod, PlanLimit
from app.handlers.voice import on_voice
from app.services import local_speech


def message(size=20, duration=10):
    return SimpleNamespace(chat=SimpleNamespace(type='private'),
                           voice=SimpleNamespace(file_id='voice', file_size=size, duration=duration),
                           answer=AsyncMock(), bot=object())


async def test_transcription_reserves_messages_but_not_credits(session, user_factory, settings, monkeypatch):
    user = await user_factory(user_id=67851, credits='12')
    monkeypatch.setattr(local_speech, 'configured', lambda _: True)
    monkeypatch.setattr(local_speech, 'transcribe', AsyncMock(return_value='Распознанный текст <не HTML>'))
    msg = message()
    await on_voice(msg, session, user, settings)
    assert 'Распознанный текст <не HTML>' in msg.answer.await_args.args[0]
    assert msg.answer.await_args.kwargs['parse_mode'] is None
    period = (await session.execute(select(LimitPeriod).where(LimitPeriod.user_id == user.telegram_id))).scalar_one()
    assert period.messages_used == 1 and user.credits == 12


async def test_failure_refunds_limit_and_does_not_charge(session, user_factory, settings, monkeypatch):
    user = await user_factory(user_id=67852, credits='12')
    monkeypatch.setattr(local_speech, 'configured', lambda _: True)
    monkeypatch.setattr(local_speech, 'transcribe', AsyncMock(side_effect=local_speech.SpeechError()))
    msg = message()
    await on_voice(msg, session, user, settings)
    period = (await session.execute(select(LimitPeriod).where(LimitPeriod.user_id == user.telegram_id))).scalar_one()
    assert period.messages_used == 0 and user.credits == 12
    assert 'лимит возвращён' in msg.answer.await_args.args[0]


async def test_unlimited_plan_does_not_refund_some_other_consumption(session, user_factory, settings, monkeypatch):
    user = await user_factory(user_id=67853, credits='12')
    plan = await session.get(PlanLimit, 'free')
    plan.messages = -1
    session.add(LimitPeriod(user_id=user.telegram_id, period_start=datetime.utcnow(),
                            period_end=datetime.utcnow() + timedelta(hours=5),
                            messages_used=3, photo_used=0, docs_used=0, image_gen_used=0))
    await session.commit()
    monkeypatch.setattr(local_speech, 'configured', lambda _: True)
    monkeypatch.setattr(local_speech, 'transcribe', AsyncMock(side_effect=local_speech.SpeechError()))
    await on_voice(message(), session, user, settings)
    period = (await session.execute(select(LimitPeriod).where(LimitPeriod.user_id == user.telegram_id))).scalar_one()
    assert period.messages_used == 3


async def test_unavailable_and_oversize_do_not_reserve(session, user_factory, settings, monkeypatch):
    user = await user_factory(user_id=67854)
    monkeypatch.setattr(local_speech, 'configured', lambda _: False)
    msg = message()
    await on_voice(msg, session, user, settings)
    assert 'не настроено' in msg.answer.await_args.args[0]
    monkeypatch.setattr(local_speech, 'configured', lambda _: True)
    msg = message(duration=121)
    await on_voice(msg, session, user, settings)
    assert '2 минут' in msg.answer.await_args.args[0]
    assert (await session.execute(select(LimitPeriod).where(LimitPeriod.user_id == user.telegram_id))).scalar_one_or_none() is None


async def test_whisper_command_flow_and_cleanup(tmp_path, settings, monkeypatch):
    model = tmp_path / 'model.bin'
    model.write_bytes(b'fake model')
    settings.stt_enabled = True
    settings.stt_whisper_model = str(model)
    settings.stt_ffmpeg = 'ffmpeg'
    settings.stt_whisper_cli = 'whisper-cli'
    monkeypatch.setattr(local_speech.shutil, 'which', lambda name: name)
    commands = []
    paths = []
    async def run(*args):
        commands.append(args)
        if args[0] == 'ffmpeg':
            paths.append(Path(args[-1]).parent)
            Path(args[-1]).write_bytes(b'fake wav')
        else:
            Path(args[args.index('-of') + 1] + '.txt').write_text('Привет', encoding='utf-8')
    monkeypatch.setattr(local_speech, '_run', run)
    bot = SimpleNamespace(get_file=AsyncMock(return_value=SimpleNamespace(file_path='voice.ogg', file_size=4)),
                          download_file=AsyncMock(side_effect=lambda path, destination: destination.write(b'ogg!')))
    assert await local_speech.transcribe(bot, 'file', settings) == 'Привет'
    assert commands[0][commands[0].index('-ar') + 1] == '16000'
    assert commands[1][commands[1].index('-l') + 1] == 'auto'
    assert not paths[0].exists()


def test_limited_buffer_rejects_overflow(monkeypatch):
    monkeypatch.setattr(local_speech, 'MAX_BYTES', 4)
    buf = local_speech.LimitedBuffer()
    buf.write(b'1234')
    with pytest.raises(local_speech.VoiceTooLarge):
        buf.write(b'5')


async def test_runner_terminates_slow_child(monkeypatch):
    import sys
    monkeypatch.setattr(local_speech, 'TIMEOUT_SECONDS', 0.05)
    with pytest.raises(asyncio.TimeoutError):
        await local_speech._run(sys.executable, '-c', 'import time; time.sleep(60)')


async def test_cancellation_refunds_quota(session, user_factory, settings, monkeypatch):
    user = await user_factory(user_id=67855, credits='9')
    monkeypatch.setattr(local_speech, 'configured', lambda _: True)
    monkeypatch.setattr(local_speech, 'transcribe', AsyncMock(side_effect=asyncio.CancelledError()))
    with pytest.raises(asyncio.CancelledError):
        await on_voice(message(), session, user, settings)
    period = (await session.execute(select(LimitPeriod).where(LimitPeriod.user_id == user.telegram_id))).scalar_one()
    assert period.messages_used == 0 and user.credits == 9


async def test_voice_menu_explains_whether_local_model_is_ready(session, user_factory, settings, monkeypatch):
    from app.handlers.media import _make_handler
    user = await user_factory(user_id=67856)
    cb = SimpleNamespace(message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock()), answer=AsyncMock())
    monkeypatch.setattr(local_speech, 'configured', lambda _: False)
    await _make_handler('m:voice')(cb, session, user, settings)
    assert 'сейчас оно не настроено' in cb.message.edit_text.await_args.args[0]
    monkeypatch.setattr(local_speech, 'configured', lambda _: True)
    await _make_handler('m:voice')(cb, session, user, settings)
    assert 'NC не списываются' in cb.message.edit_text.await_args.args[0]


async def test_concurrent_recognition_rejected_and_temporary_files_cleaned(tmp_path, settings, monkeypatch):
    model = tmp_path / 'model.bin'
    model.write_bytes(b'model')
    settings.stt_enabled = True
    settings.stt_whisper_model = str(model)
    monkeypatch.setattr(local_speech.shutil, 'which', lambda name: name)
    started = asyncio.Event()
    release = asyncio.Event()
    folders = []
    async def run(*args):
        if not started.is_set():
            folders.append(Path(args[-1]).parent)
            started.set()
            await release.wait()
            Path(args[-1]).write_bytes(b'wav')
        else:
            Path(args[args.index('-of') + 1] + '.txt').write_text('текст', encoding='utf-8')
    monkeypatch.setattr(local_speech, '_run', run)
    bot = SimpleNamespace(get_file=AsyncMock(return_value=SimpleNamespace(file_path='voice.ogg', file_size=1)),
                          download_file=AsyncMock(side_effect=lambda path, destination: destination.write(b'x')))
    task = asyncio.create_task(local_speech.transcribe(bot, 'one', settings))
    await started.wait()
    try:
        with pytest.raises(local_speech.SpeechBusy):
            await local_speech.transcribe(bot, 'two', settings)
    finally:
        release.set()
    assert await task == 'текст'
    assert not folders[0].exists()
