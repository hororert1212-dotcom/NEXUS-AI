#!/usr/bin/env python3
"""NEXUS AI — точка входа. Запуск: python main.py"""

import os
import signal

# Windows: управляющий процесс отправляет Ctrl+Break только группе бота.
# Преобразуем его в SIGINT, чтобы asyncio корректно завершил polling.
if os.name == 'nt' and os.environ.get('NEXUS_CONSOLE_CONTROL') == '1':
    signal.signal(signal.SIGBREAK, lambda _signum, _frame: signal.raise_signal(signal.SIGINT))

from app.main import main

if __name__ == "__main__":
    main()
