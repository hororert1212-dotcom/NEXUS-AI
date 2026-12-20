"""Редактируем групповое меню, не плодя сообщения; при ошибке создаём новое."""
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError


async def show_menu(message, text: str, *, reply_markup=None, edit: bool = False, target_id: int | None = None):
    try:
        if target_id is not None and getattr(message, "bot", None):
            return await message.bot.edit_message_text(chat_id=message.chat.id, message_id=target_id,
                                                       text=text, reply_markup=reply_markup, parse_mode=None)
        if edit and callable(getattr(message, "edit_text", None)):
            return await message.edit_text(text, reply_markup=reply_markup, parse_mode=None)
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return None
    except TelegramForbiddenError:
        pass
    return await message.answer(text, reply_markup=reply_markup, parse_mode=None)
