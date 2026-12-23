"""Локальная транскрипция через FFmpeg и whisper.cpp; без облачных API."""
from __future__ import annotations

import asyncio
import io
import shutil
import tempfile
from pathlib import Path

from app.config import Settings

MAX_BYTES = 10 * 1024 * 1024
MAX_SECONDS = 120
MAX_TEXT_BYTES = 100_000
TIMEOUT_SECONDS = 180
_lock = asyncio.Lock()


class SpeechError(Exception):
    pass


class SpeechUnavailable(SpeechError):
    pass


class SpeechBusy(SpeechError):
    pass


class VoiceTooLarge(SpeechError):
    pass


class LimitedBuffer(io.BytesIO):
    def write(self, data: bytes) -> int:
        if self.tell() + len(data) > MAX_BYTES:
            raise VoiceTooLarge('Голосовое слишком большое.')
        return super().write(data)


def configured(settings: Settings) -> bool:
    return bool(settings.stt_enabled and settings.stt_whisper_model
                and Path(settings.stt_whisper_model).is_file()
                and shutil.which(settings.stt_whisper_cli)
                and shutil.which(settings.stt_ffmpeg))


async def _run(*args: str) -> None:
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError as exc:
        raise SpeechUnavailable('Не удалось запустить локальный инструмент.') from exc
    try:
        code = await asyncio.wait_for(proc.wait(), timeout=TIMEOUT_SECONDS)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
        raise
    if code:
        raise SpeechError('Ошибка локальной обработки аудио.')


async def transcribe(bot, file_id: str, settings: Settings) -> str:
    """Один запрос на машину; аудио и текст удаляются после обработки."""
    if not configured(settings):
        raise SpeechUnavailable('Локальное распознавание пока не настроено.')
    if _lock.locked():
        raise SpeechBusy('Распознавание занято, попробуйте позже.')
    async with _lock:
        file = await bot.get_file(file_id)
        if file.file_size and file.file_size > MAX_BYTES:
            raise VoiceTooLarge('Голосовое слишком большое.')
        audio = LimitedBuffer()
        await bot.download_file(file.file_path, destination=audio)
        if not audio.getbuffer().nbytes:
            raise SpeechError('Пустое голосовое сообщение.')
        with tempfile.TemporaryDirectory(prefix='nexus_voice_') as folder:
            root = Path(folder)
            voice, wav, out = root / 'voice.ogg', root / 'voice.wav', root / 'result'
            voice.write_bytes(audio.getvalue())
            audio.close()
            await _run(settings.stt_ffmpeg, '-nostdin', '-loglevel', 'error', '-y',
                       '-protocol_whitelist', 'file,pipe', '-f', 'ogg', '-i', str(voice),
                       '-t', str(MAX_SECONDS), '-ar', '16000', '-ac', '1',
                       '-c:a', 'pcm_s16le', str(wav))
            await _run(settings.stt_whisper_cli, '-m', settings.stt_whisper_model,
                       '-f', str(wav), '-l', 'auto', '-otxt', '-of', str(out), '-np')
            result = out.with_suffix('.txt')
            if not result.is_file() or result.stat().st_size > MAX_TEXT_BYTES:
                raise SpeechError('Не удалось получить текст распознавания.')
            text = result.read_text(encoding='utf-8-sig').strip()
            if not text:
                raise SpeechError('Речь не распознана.')
            return text
