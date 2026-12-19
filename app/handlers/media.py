"""Разделы генераций (фото, видео, музыка, звуки, 3D, голос).

В прототипе этапа 1 эти интеграции ещё не подключены — разделы честно
сообщают о статусе «в разработке» и не имитируют результаты.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery

from app.keyboards.user import planned_feature_kb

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

    async def handler(callback: CallbackQuery) -> None:
        await callback.answer("Раздел в разработке", show_alert=True)
        await callback.message.answer(
            f"🟠 <b>{title}</b>\n\n{description}\n\n"
            "Этот раздел честно помечен как нереализованный — "
            "результаты не имитируются. Актуальный статус: ROADMAP.md / "
            "PROGRESS.md.",
            reply_markup=planned_feature_kb(),
        )

    return handler


for _key in FEATURES:
    router.callback_query.register(_make_handler(_key), F.data == _key)
