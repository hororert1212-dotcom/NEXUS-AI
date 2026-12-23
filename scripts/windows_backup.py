"""Согласованный снимок SQLite и выбор восстановления перед запуском Windows."""
from __future__ import annotations

import os
import sqlite3
import sys
import uuid
from datetime import datetime
from contextlib import closing
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parent.parent
BACKUPS = ROOT / 'backups'
DEFAULT_URL = 'sqlite+aiosqlite:///./data/nexus.db'


def database_path() -> Path:
    config = dotenv_values(ROOT / '.env')
    value = os.environ.get('DATABASE_URL') or config.get('DATABASE_URL') or DEFAULT_URL
    try:
        url = make_url(value)
    except Exception:
        raise ValueError('Некорректный DATABASE_URL. Проверьте настройки локально.') from None
    if url.get_backend_name() != 'sqlite' or not url.database or url.database == ':memory:':
        raise ValueError('Автоматические копии поддерживают только файловую SQLite. Для другой базы настройте отдельное резервирование.')
    path = Path(url.database)
    return (ROOT / path).resolve() if not path.is_absolute() else path.resolve()


def checked_source(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise FileNotFoundError(f'Файл базы не найден: {path}')
    conn = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=10)
    try:
        if conn.execute('PRAGMA quick_check').fetchone() != ('ok',):
            raise ValueError('Проверка целостности SQLite не пройдена.')
    except Exception:
        conn.close()
        raise
    return conn


def snapshot(db: Path, label: str = 'auto') -> Path:
    BACKUPS.mkdir(parents=True, exist_ok=True)
    name = f'nexus_{label}_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:8]}.db'
    dest = BACKUPS / name
    temporary = BACKUPS / (name + '.tmp')
    try:
        with closing(checked_source(db)) as source, closing(sqlite3.connect(temporary)) as target:
            source.backup(target, pages=256, sleep=0.05)
        os.replace(temporary, dest)
    finally:
        temporary.unlink(missing_ok=True)
    return dest


def restore(db: Path, backup: Path) -> None:
    if db.resolve() == backup.resolve():
        raise ValueError('Нельзя восстановить базу саму в себя.')
    # SQLite выполняет восстановление транзакционно; копия исходной базы уже создана.
    with closing(checked_source(backup)) as source:
        db.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(db, timeout=10)) as target:
            source.backup(target, pages=256, sleep=0.05)


def ask_permission(question: str) -> bool:
    while True:
        answer = input(question + ' [д/Н]: ').strip().lower()
        if answer in ('д', 'да', 'y', 'yes'):
            return True
        if answer in ('', 'н', 'нет', 'n', 'no'):
            return False
        print('Введите Д (да) или Н (нет).')


def main() -> int:
    db = database_path()
    print('База данных:', db)
    if db.is_file():
        if ask_permission('Создать резервную копию перед запуском?'):
            saved = snapshot(db)
            print('✅ Резервная копия:', saved)
        else:
            print('ℹ️ Копия перед запуском не создаётся.')
    else:
        print('ℹ️ База ещё не создана. Копию можно создать после первого запуска.')
    print('⚠ Копии содержат личные данные. Не публикуйте их; .env в них не входит.')
    copies = sorted(BACKUPS.glob('*.db'), key=lambda p: p.stat().st_mtime, reverse=True) if BACKUPS.exists() else []
    while True:
        print('\nEnter — запуск; С — создать копию вручную; номер — восстановить копию:')
        for number, item in enumerate(copies, 1):
            print(f'{number}. {item.name} ({item.stat().st_size} байт)')
        choice = input('Ваш выбор: ').strip()
        if not choice:
            return 0
        if choice.lower() in ('с', 'c'):
            if not db.is_file():
                print('ℹ️ База ещё не создана. Запустите бота хотя бы один раз.')
                continue
            print('✅ Копия по вашему запросу:', snapshot(db, 'manual'))
            copies = sorted(BACKUPS.glob('*.db'), key=lambda p: p.stat().st_mtime, reverse=True)
            continue
        if not choice.isdigit() or not 1 <= int(choice) <= len(copies):
            print('Неверный выбор. Введите С, номер копии или нажмите Enter.')
            continue
        selected = copies[int(choice) - 1]
        break
    print(f'⚠ Будет заменена текущая база данными из {selected.name}. Версия кода не меняется.')
    print('Остановите все другие копии бота и программы, работающие с этой базой!')
    if input('Введите ВОССТАНОВИТЬ для подтверждения: ').strip() != 'ВОССТАНОВИТЬ':
        print('Восстановление отменено; запуск с текущей базой.')
        return 0
    if db.is_file():
        print('Перед восстановлением необходимо сохранить защитную копию текущей базы.')
        if not ask_permission('Разрешить создание защитной копии?'):
            print('Восстановление отменено; текущая база не изменена.')
            return 0
        saved = snapshot(db, 'before_restore')
        print('✅ Защитная копия:', saved)
    restore(db, selected)
    print('✅ База восстановлена.')
    return 0


def create_manual() -> int:
    db = database_path()
    if not db.is_file():
        raise FileNotFoundError('База ещё не создана. Сначала запустите бота хотя бы один раз.')
    print('✅ Копия по вашему запросу:', snapshot(db, 'manual'))
    print('⚠ База содержит личные данные. Не публикуйте копию; .env в неё не входит.')
    return 0


if __name__ == '__main__':
    try:
        if len(sys.argv) == 2 and sys.argv[1] == '--create':
            sys.exit(create_manual())
        if len(sys.argv) != 1:
            raise ValueError('Неизвестный аргумент запуска.')
        sys.exit(main())
    except Exception as exc:
        print(f'❌ Ошибка резервного копирования или восстановления: {exc}', file=sys.stderr)
        print('Запуск остановлен, проверьте резервные копии и повторите попытку.', file=sys.stderr)
        sys.exit(1)
