"""Проверяем реальные снимки SQLite без Windows и без Telegram."""
import sqlite3
from pathlib import Path

import pytest

from scripts import windows_backup as backup


def create_db(path: Path, value: str) -> None:
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE sample (text TEXT)')
        db.execute('INSERT INTO sample VALUES (?)', (value,))


def read_value(path: Path) -> str:
    with sqlite3.connect(path) as db:
        return db.execute('SELECT text FROM sample').fetchone()[0]


def test_backup_is_consistent_with_uncheckpointed_wal_and_restores(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, 'BACKUPS', tmp_path / 'backups')
    path = tmp_path / 'live.db'
    with sqlite3.connect(path) as live:
        live.execute('PRAGMA journal_mode=WAL')
        live.execute('PRAGMA wal_autocheckpoint=0')
        live.execute('CREATE TABLE sample (text TEXT)')
        live.execute("INSERT INTO sample VALUES ('данные из WAL')")
        live.commit()
        copy = backup.snapshot(path)
        live.execute("UPDATE sample SET text='новые данные'")
        live.commit()
    assert read_value(copy) == 'данные из WAL'
    before = backup.snapshot(path)
    backup.restore(path, copy)
    assert read_value(path) == 'данные из WAL'
    assert read_value(before) == 'новые данные'


def test_invalid_backup_does_not_modify_current_db(tmp_path):
    db, invalid = tmp_path / 'live.db', tmp_path / 'broken.db'
    create_db(db, 'safe')
    invalid.write_text('not sqlite')
    with pytest.raises(sqlite3.DatabaseError):
        backup.restore(db, invalid)
    assert read_value(db) == 'safe'


def test_database_url_respects_env_and_rejects_other_backends(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, 'ROOT', tmp_path)
    (tmp_path / '.env').write_text('DATABASE_URL=sqlite+aiosqlite:///./data/custom.db\n')
    monkeypatch.delenv('DATABASE_URL', raising=False)
    assert backup.database_path() == (tmp_path / 'data/custom.db').resolve()
    monkeypatch.setenv('DATABASE_URL', 'postgresql://localhost/nexus')
    with pytest.raises(ValueError, match='SQLite'):
        backup.database_path()


def test_user_can_cancel_restore_and_keep_automatic_backup(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, 'ROOT', tmp_path)
    monkeypatch.setattr(backup, 'BACKUPS', tmp_path / 'backups')
    monkeypatch.delenv('DATABASE_URL', raising=False)
    (tmp_path / 'data').mkdir()
    db = tmp_path / 'data/nexus.db'
    create_db(db, 'current')
    answers = iter(['д', '1', 'нет'])
    monkeypatch.setattr('builtins.input', lambda _: next(answers))
    assert backup.main() == 0
    assert read_value(db) == 'current'
    assert len(list((tmp_path / 'backups').glob('*.db'))) == 1


def test_confirm_restore_preserves_pre_restore_data(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, 'ROOT', tmp_path)
    monkeypatch.setattr(backup, 'BACKUPS', tmp_path / 'backups')
    monkeypatch.delenv('DATABASE_URL', raising=False)
    (tmp_path / 'data').mkdir()
    db = tmp_path / 'data/nexus.db'
    create_db(db, 'старое')
    old = backup.snapshot(db)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE sample SET text='текущее'")
    # Файловая система может давать снимкам одинаковое время изменения.
    def answer(prompt):
        if prompt.startswith('Создать резервную копию'):
            return 'н'
        if prompt.startswith('Разрешить создание защитной копии'):
            return 'д'
        if prompt == 'Ваш выбор: ':
            copies = sorted(backup.BACKUPS.glob('*.db'), key=lambda p: p.stat().st_mtime, reverse=True)
            return str(copies.index(old) + 1)
        return 'ВОССТАНОВИТЬ'
    monkeypatch.setattr('builtins.input', answer)
    assert backup.main() == 0
    assert read_value(db) == 'старое'
    assert read_value(old) == 'старое'
    assert any(read_value(item) == 'текущее' for item in backup.BACKUPS.glob('*.db'))


def test_manual_backup_from_startup_menu(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, 'ROOT', tmp_path)
    monkeypatch.setattr(backup, 'BACKUPS', tmp_path / 'backups')
    monkeypatch.delenv('DATABASE_URL', raising=False)
    (tmp_path / 'data').mkdir()
    create_db(tmp_path / 'data/nexus.db', 'data')
    responses = iter(['н', 'с', ''])
    monkeypatch.setattr('builtins.input', lambda _: next(responses))
    assert backup.main() == 0
    manual = list(backup.BACKUPS.glob('nexus_manual_*.db'))
    assert len(manual) == 1 and read_value(manual[0]) == 'data'
    assert len(list(backup.BACKUPS.glob('nexus_auto_*.db'))) == 0


def test_manual_backup_from_separate_launcher(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, 'ROOT', tmp_path)
    monkeypatch.setattr(backup, 'BACKUPS', tmp_path / 'backups')
    monkeypatch.delenv('DATABASE_URL', raising=False)
    (tmp_path / 'data').mkdir()
    create_db(tmp_path / 'data/nexus.db', 'data')
    assert backup.create_manual() == 0
    assert read_value(next(backup.BACKUPS.glob('nexus_manual_*.db'))) == 'data'


def test_manual_backup_without_database_fails_without_creating_file(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, 'ROOT', tmp_path)
    monkeypatch.setattr(backup, 'BACKUPS', tmp_path / 'backups')
    monkeypatch.delenv('DATABASE_URL', raising=False)
    with pytest.raises(FileNotFoundError):
        backup.create_manual()
    assert not backup.BACKUPS.exists()


@pytest.mark.parametrize('answer', ['', 'н', 'нет', 'n', 'no'])
def test_declining_startup_backup_creates_nothing(tmp_path, monkeypatch, answer):
    monkeypatch.setattr(backup, 'ROOT', tmp_path)
    monkeypatch.setattr(backup, 'BACKUPS', tmp_path / 'backups')
    monkeypatch.delenv('DATABASE_URL', raising=False)
    (tmp_path / 'data').mkdir()
    create_db(tmp_path / 'data/nexus.db', 'safe')
    responses = iter([answer, ''])
    monkeypatch.setattr('builtins.input', lambda _: next(responses))
    assert backup.main() == 0
    assert not backup.BACKUPS.exists()


def test_restore_cancelled_when_safety_backup_is_declined(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, 'ROOT', tmp_path)
    monkeypatch.setattr(backup, 'BACKUPS', tmp_path / 'backups')
    monkeypatch.delenv('DATABASE_URL', raising=False)
    (tmp_path / 'data').mkdir()
    db = tmp_path / 'data/nexus.db'
    create_db(db, 'old')
    old = backup.snapshot(db)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE sample SET text='current'")
    answers = iter(['н', '1', 'ВОССТАНОВИТЬ', 'н'])
    monkeypatch.setattr('builtins.input', lambda _: next(answers))
    assert backup.main() == 0
    assert read_value(db) == 'current'
    assert list(backup.BACKUPS.glob('*.db')) == [old]


def test_invalid_answer_reprompts_before_backup(tmp_path, monkeypatch):
    answers = iter(['?', 'д'])
    monkeypatch.setattr('builtins.input', lambda _: next(answers))
    assert backup.ask_permission('Создать?')
