"""Документы и временные файлы: локальные тесты без Telegram и AI."""
import asyncio
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from docx import Document
from openpyxl import Workbook

from app.handlers import documents
from app.utils import files


def test_docx_extracts_paragraphs_and_tables_in_order(tmp_path):
    path = tmp_path / 'sample.docx'
    doc = Document()
    doc.add_paragraph('До таблицы')
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = 'имя', 'значение'
    doc.add_paragraph('После таблицы')
    doc.save(path)
    text = files.extract_text(str(path), 'sample.docx')
    assert text.index('До таблицы') < text.index('имя\tзначение') < text.index('После таблицы')


def test_xlsx_stops_at_text_limit_and_closes_workbook(tmp_path):
    path = tmp_path / 'table.xlsx'
    book = Workbook()
    sheet = book.active
    for i in range(50):
        sheet.append([f'строка {i}', 'длинное значение'])
    book.save(path)
    result = files.extract_text(str(path), path.name, max_chars=100)
    assert result.startswith('=== Лист:') and 'текст обрезан' in result
    assert len(result) < 200
    path.unlink()


def test_compressed_office_bomb_and_invalid_archive_are_rejected(tmp_path, monkeypatch):
    path = tmp_path / 'bomb.docx'
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('large.xml', 'A' * 10000)
    monkeypatch.setattr(files, 'MAX_ARCHIVE_BYTES', 500)
    with pytest.raises(files.FileTooLarge):
        files.extract_text(str(path), path.name)
    path.write_bytes(b'bad')
    with pytest.raises(files.UnsupportedFormat):
        files.extract_text(str(path), path.name)


def test_text_read_is_bounded_and_marked_by_validation(tmp_path):
    path = tmp_path / 'large.txt'
    path.write_text('x' * 1000, encoding='utf-8')
    raw = files.extract_text(str(path), path.name, max_chars=20)
    assert len(raw) == 21
    assert 'текст обрезан' in files.validate_extracted(raw, SimpleNamespace(max_doc_chars=20))


async def test_partial_download_is_cleaned_on_error_and_cancellation(tmp_path):
    for error in (RuntimeError('network'), asyncio.CancelledError()):
        async def download(_file, destination):
            destination.write(b'partial')
            raise error
        bot = SimpleNamespace(get_file=AsyncMock(return_value=SimpleNamespace(file_path='x.jpg')), download_file=download)
        settings = SimpleNamespace(temp_dir=str(tmp_path), max_doc_mb=1, max_photo_mb=1)
        with pytest.raises(type(error)):
            await files.download_to_temp(bot, 'id', 'x.txt', settings)
        assert list(tmp_path.iterdir()) == []
        with pytest.raises(type(error)):
            await files.image_to_base64(bot, 'id', settings)
        assert list(tmp_path.iterdir()) == []


async def test_pending_documents_are_isolated_by_chat_and_user():
    documents._pending.clear()
    documents._store(1, 100, {'text': 'private', 'name': 'a'})
    documents._store(1, -100, {'text': 'group', 'name': 'b'})
    assert documents._get(1, 100)['text'] == 'private'
    assert documents._get(1, -100)['text'] == 'group'
    assert documents._get(2, -100) is None
    documents._pending.clear()


async def test_document_preview_escapes_html(session, user_factory, settings, tmp_path, monkeypatch):
    user = await user_factory(user_id=12345)
    path = tmp_path / 'x.txt'
    path.write_text('<b>injected</b>', encoding='utf-8')
    monkeypatch.setattr(files, 'download_to_temp', AsyncMock(return_value=str(path)))
    msg = SimpleNamespace(document=SimpleNamespace(file_size=10, file_id='id', file_name='<bad>.txt'),
                          chat=SimpleNamespace(id=12345), bot=None, caption=None, answer=AsyncMock())
    await documents.on_document(msg, session, user, settings)
    text = msg.answer.await_args.args[0]
    assert '&lt;bad&gt;.txt' in text and '&lt;b&gt;injected&lt;/b&gt;' in text
    assert not path.exists()
    documents._pending.clear()


async def test_download_size_is_enforced_during_stream(tmp_path):
    async def download(_file, destination):
        destination.write(b'a' * (1024 * 1024))
        destination.write(b'exceeds')
    bot = SimpleNamespace(get_file=AsyncMock(return_value=SimpleNamespace(file_path='x')), download_file=download)
    settings = SimpleNamespace(temp_dir=str(tmp_path), max_doc_mb=1, max_photo_mb=1)
    with pytest.raises(files.FileTooLarge):
        await files.download_to_temp(bot, 'id', 'file.txt', settings)
    assert not list(tmp_path.iterdir())
    with pytest.raises(files.FileTooLarge):
        await files.image_to_base64(bot, 'id', settings)
    assert not list(tmp_path.iterdir())


async def test_long_question_and_truncation_marker_are_sent_to_model(session, user_factory, settings, monkeypatch):
    user = await user_factory(user_id=12346)
    documents._store(user.telegram_id, 12346, {'name': 'документ.txt', 'text': 'x' * settings.max_doc_chars + files.TRUNCATED})
    captured = {}
    async def progress(target, call, **kwargs):
        return await call(None)
    async def handle(session, user, settings, context, **kwargs):
        captured['context'] = context
        captured['max_user_text'] = kwargs['max_user_text']
        return SimpleNamespace(ok=False, user_error='нет запроса')
    monkeypatch.setattr(documents, 'run_with_progress', progress)
    monkeypatch.setattr(documents.chat_service, 'handle_text', handle)
    target = SimpleNamespace(chat=SimpleNamespace(id=12346, typing=AsyncMock()), answer=AsyncMock())
    question = 'вопрос-' * 200
    await documents._run_doc_action(target, session, user, settings, question)
    assert captured['context'].endswith(question)
    assert files.TRUNCATED in captured['context']
    assert captured['max_user_text'] == len(captured['context'])
    documents._pending.clear()


async def test_replaced_pending_document_is_not_removed_by_old_timer(monkeypatch):
    callbacks = []
    class Loop:
        def call_later(self, delay, callback):
            callbacks.append(callback)
    monkeypatch.setattr(documents.asyncio, 'get_running_loop', lambda: Loop())
    documents._pending.clear()
    documents._store(1, 1, {'name': 'old', 'text': 'a'})
    documents._store(1, 1, {'name': 'new', 'text': 'b'})
    callbacks[0]()
    assert documents._get(1, 1)['name'] == 'new'
    callbacks[1]()
    assert documents._get(1, 1) is None


async def test_different_chat_cannot_use_pending_document():
    documents._pending.clear()
    documents._store(123, 123, {'name': 'private', 'text': 'secret'})
    callback = SimpleNamespace(data='doc:summary', message=SimpleNamespace(chat=SimpleNamespace(id=-100)), answer=AsyncMock())
    await documents.cb_doc_action(callback, None, SimpleNamespace(telegram_id=123), None)
    callback.answer.assert_awaited_once()
    assert callback.answer.await_args.kwargs['show_alert'] is True
    documents._pending.clear()
