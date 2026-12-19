"""Загрузка и извлечение текста из файлов пользователя.

Поддерживаемые форматы: PDF, TXT, DOCX, CSV, XLSX, JSON, исходный код.
Временные файлы удаляются после обработки. Загруженный пользователем
код НЕ выполняется; инструкции из документов не являются командами
приложения.
"""

from __future__ import annotations

import json
import os
import uuid
from typing import TYPE_CHECKING, Optional, Tuple

from app.config import Settings, get_settings

if TYPE_CHECKING:  # pragma: no cover
    from aiogram import Bot

TEXT_EXTENSIONS = {
    ".txt", ".md", ".log", ".csv", ".json", ".xml", ".html", ".htm",
    ".py", ".js", ".ts", ".java", ".c", ".cpp", ".h", ".go", ".rs",
    ".php", ".rb", ".sh", ".sql", ".yml", ".yaml", ".ini", ".cfg",
    ".toml", ".css", ".r", ".kt", ".swift",
}

DOC_EXTENSIONS = {".pdf", ".docx", ".xlsx"}

MIME_BY_EXT = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


class FileTooLarge(Exception):
    pass


class UnsupportedFormat(Exception):
    pass


def guess_mime(filename: str) -> str:
    ext = os.path.splitext(filename or "")[1].lower()
    return MIME_BY_EXT.get(ext, "application/octet-stream")


async def download_to_temp(
    bot: "Bot", file_id: str, filename: str, settings: Optional[Settings] = None
) -> str:
    """Скачивает файл во временную папку; возвращает путь."""
    settings = settings or get_settings()
    os.makedirs(settings.temp_dir, exist_ok=True)
    file = await bot.get_file(file_id)
    safe_name = os.path.basename(filename or "file")[:80]
    path = os.path.join(settings.temp_dir, f"{uuid.uuid4().hex}_{safe_name}")
    await bot.download_file(file.file_path, destination=path)

    size = os.path.getsize(path)
    if size > settings.max_doc_mb * 1024 * 1024:
        os.remove(path)
        raise FileTooLarge(
            f"Файл слишком большой (максимум {settings.max_doc_mb} МБ)"
        )
    return path


async def image_to_base64(
    bot: "Bot", file_id: str, settings: Optional[Settings] = None
) -> Tuple[str, str]:
    """Скачивает изображение и возвращает (base64, mime)."""
    import base64

    settings = settings or get_settings()
    file = await bot.get_file(file_id)
    path = os.path.join(settings.temp_dir, f"{uuid.uuid4().hex}.img")
    os.makedirs(settings.temp_dir, exist_ok=True)
    await bot.download_file(file.file_path, destination=path)
    try:
        size = os.path.getsize(path)
        if size > settings.max_photo_mb * 1024 * 1024:
            raise FileTooLarge(
                f"Фото слишком большое (максимум {settings.max_photo_mb} МБ)"
            )
        with open(path, "rb") as fh:
            data = base64.b64encode(fh.read()).decode("ascii")
        mime = guess_mime(file.file_path or "photo.jpg")
        if mime == "application/octet-stream":
            mime = "image/jpeg"
        return data, mime
    finally:
        if os.path.exists(path):
            os.remove(path)


def extract_text(path: str, filename: str = "") -> str:
    """Извлекает текст из файла по расширению.

    Raises UnsupportedFormat, ValueError при ошибке формата.
    """
    name = (filename or path).lower()
    ext = os.path.splitext(name)[1]

    if ext in TEXT_EXTENSIONS or ext == "":
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()

    if ext == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise UnsupportedFormat("Модуль pypdf не установлен") from exc
        reader = PdfReader(path)
        parts = []
        for page in reader.pages:
            parts.append(page.extract_text() or "")
        return "\n".join(parts)

    if ext == ".docx":
        try:
            import docx  # python-docx
        except ImportError as exc:
            raise UnsupportedFormat("Модуль python-docx не установлен") from exc
        document = docx.Document(path)
        return "\n".join(p.text for p in document.paragraphs)

    if ext == ".xlsx":
        try:
            import openpyxl
        except ImportError as exc:
            raise UnsupportedFormat("Модуль openpyxl не установлен") from exc
        workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
        lines = []
        for sheet in workbook.worksheets:
            lines.append(f"=== Лист: {sheet.title} ===")
            for row in sheet.iter_rows(values_only=True):
                cells = ["" if c is None else str(c) for c in row]
                if any(cells):
                    lines.append("\t".join(cells))
        return "\n".join(lines)

    raise UnsupportedFormat(
        f"Формат {ext or 'без расширения'} не поддерживается. "
        "Доступны: PDF, TXT, DOCX, CSV, XLSX, JSON, исходный код."
    )


def validate_extracted(text: str, settings: Optional[Settings] = None) -> str:
    """Ограничивает объём извлечённого текста."""
    settings = settings or get_settings()
    text = text or ""
    if len(text) > settings.max_doc_chars:
        return text[: settings.max_doc_chars] + "\n\n[…текст обрезан по лимиту…]"
    return text


def cleanup(*paths: Optional[str]) -> None:
    """Удаляет временные файлы (вызывать в finally)."""
    for path in paths:
        if path and os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass


def load_json_safe(text: str) -> Optional[str]:
    """Проверка, что текст — валидный JSON (для отображения)."""
    try:
        json.loads(text)
        return text
    except (ValueError, TypeError):
        return None
