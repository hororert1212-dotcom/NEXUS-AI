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
import zipfile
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


class _BoundedWriter:
    """Останавливает загрузку до переполнения временного каталога."""
    def __init__(self, stream, limit: int, message: str):
        self.stream = stream
        self.limit = limit
        self.message = message
        self.written = 0

    def write(self, data):
        if self.written + len(data) > self.limit:
            raise FileTooLarge(self.message)
        count = self.stream.write(data)
        self.written += count
        return count

    def flush(self):
        return self.stream.flush()

    def seek(self, *args):
        return self.stream.seek(*args)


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
    try:
        with open(path, "wb") as stream:
            destination = _BoundedWriter(stream, settings.max_doc_mb * 1024 * 1024,
                                         f"Файл слишком большой (максимум {settings.max_doc_mb} МБ)")
            await bot.download_file(file.file_path, destination=destination)
        return path
    except BaseException:
        cleanup(path)
        raise


async def image_to_base64(
    bot: "Bot", file_id: str, settings: Optional[Settings] = None
) -> Tuple[str, str]:
    """Скачивает изображение и возвращает (base64, mime)."""
    import base64

    settings = settings or get_settings()
    file = await bot.get_file(file_id)
    path = os.path.join(settings.temp_dir, f"{uuid.uuid4().hex}.img")
    os.makedirs(settings.temp_dir, exist_ok=True)
    try:
        with open(path, "wb") as stream:
            destination = _BoundedWriter(stream, settings.max_photo_mb * 1024 * 1024,
                                         f"Фото слишком большое (максимум {settings.max_photo_mb} МБ)")
            await bot.download_file(file.file_path, destination=destination)
        with open(path, "rb") as fh:
            data = base64.b64encode(fh.read()).decode("ascii")
        mime = guess_mime(file.file_path or "photo.jpg")
        if mime == "application/octet-stream":
            mime = "image/jpeg"
        return data, mime
    finally:
        if os.path.exists(path):
            os.remove(path)


# Ограничения на распакованные офисные документы и обработку больших таблиц.
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_ARCHIVE_FILES = 2000
MAX_PDF_PAGES = 200
MAX_SHEET_ROWS = 20000
MAX_SHEET_COLUMNS = 256
TRUNCATED = "\n\n[…текст обрезан по лимиту…]"


def _check_office_archive(path: str) -> None:
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ARCHIVE_FILES or sum(item.file_size for item in entries) > MAX_ARCHIVE_BYTES:
                raise FileTooLarge("Офисный файл слишком велик после распаковки")
            if any(item.flag_bits & 1 for item in entries):
                raise UnsupportedFormat("Зашифрованный офисный файл не поддерживается")
    except zipfile.BadZipFile:
        raise UnsupportedFormat("Повреждённый офисный файл") from None


def extract_text(path: str, filename: str = "", max_chars: int = 40000) -> str:
    """Извлекает ограниченный текст без выполнения пользовательского кода."""
    name = (filename or path).lower()
    ext = os.path.splitext(name)[1]
    max_chars = max(1, max_chars)
    if ext in TEXT_EXTENSIONS or ext == "":
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read(max_chars + 1)

    parts: list[str] = []
    count = 0
    truncated = False

    def append(value: str) -> bool:
        nonlocal count, truncated
        value = value or ""
        remaining = max_chars - count
        if len(value) > remaining:
            parts.append(value[:max(0, remaining)])
            truncated = True
            return False
        parts.append(value)
        count += len(value) + 1
        return count <= max_chars

    if ext == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise UnsupportedFormat("Модуль pypdf не установлен") from exc
        reader = PdfReader(path)
        if reader.is_encrypted:
            raise UnsupportedFormat("Зашифрованный PDF не поддерживается")
        for index, page in enumerate(reader.pages):
            if index >= MAX_PDF_PAGES:
                truncated = True
                break
            if not append(page.extract_text() or ""):
                truncated = True
                break
    elif ext == ".docx":
        _check_office_archive(path)
        try:
            import docx
        except ImportError as exc:
            raise UnsupportedFormat("Модуль python-docx не установлен") from exc
        document = docx.Document(path)
        # Сохраняем порядок абзацев и таблиц документа.
        for block in document.iter_inner_content():
            if hasattr(block, "text"):
                values = [block.text]
            else:
                values = ("\t".join(cell.text for cell in row.cells[:MAX_SHEET_COLUMNS])
                          for row in block.rows[:MAX_SHEET_ROWS])
            if any(not append(value) for value in values):
                truncated = True
                break
    elif ext == ".xlsx":
        _check_office_archive(path)
        try:
            import openpyxl
        except ImportError as exc:
            raise UnsupportedFormat("Модуль openpyxl не установлен") from exc
        workbook = openpyxl.load_workbook(path, read_only=True, data_only=True, keep_links=False)
        try:
            for sheet in workbook.worksheets:
                if not append(f"=== Лист: {sheet.title} ==="):
                    truncated = True
                    break
                for row in sheet.iter_rows(max_row=MAX_SHEET_ROWS, max_col=min(sheet.max_column or 1, MAX_SHEET_COLUMNS), values_only=True):
                    cells = ["" if c is None else str(c) for c in row]
                    if any(cells) and not append("\t".join(cells)):
                        truncated = True
                        break
                if sheet.max_row and sheet.max_row > MAX_SHEET_ROWS or sheet.max_column and sheet.max_column > MAX_SHEET_COLUMNS:
                    truncated = True
                if truncated:
                    break
        finally:
            workbook.close()
    else:
        raise UnsupportedFormat(
            f"Формат {ext or 'без расширения'} не поддерживается. "
            "Доступны: PDF, TXT, DOCX, CSV, XLSX, JSON, исходный код."
        )
    return "\n".join(parts) + (TRUNCATED if truncated else "")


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
