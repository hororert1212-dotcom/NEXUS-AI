"""Разделы генераций (фото, видео, музыка, звуки, 3D, голос).

В прототипе этапа 1 эти интеграции ещё не подключены — разделы честно
сообщают о статусе «в разработке» и не имитируют результаты.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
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
    titles = {
        'en': {'m:gen_photo': '🎨 Image generation', 'm:video': '🎬 Video generation',
               'm:music': '🎵 Music generation', 'm:sounds': '🔊 Sound generation',
               'm:s3d': '🧊 3D generation', 'm:voice': '🎙 Voice: speech and recognition'},
        'kk': {'m:gen_photo': '🎨 Сурет генерациясы', 'm:video': '🎬 Бейне генерациясы',
               'm:music': '🎵 Музыка генерациясы', 'm:sounds': '🔊 Дыбыс генерациясы',
               'm:s3d': '🧊 3D генерациясы', 'm:voice': '🎙 Дауыс: дыбыстау және тану'},
    }

    async def handler(callback: CallbackQuery, session, user) -> None:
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
        try:
            await callback.message.edit_text(text, reply_markup=planned_feature_kb(lang), parse_mode='HTML')
        except TelegramBadRequest as exc:
            if 'not modified' not in str(exc).lower():
                await callback.message.answer(text, reply_markup=planned_feature_kb(lang), parse_mode='HTML')
        await callback.answer()

    return handler


for _key in FEATURES:
    router.callback_query.register(_make_handler(_key), F.data == _key)
