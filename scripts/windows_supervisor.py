"""Управление процессом бота в том же окне консоли без повторного запуска лаунчера."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path
from threading import Thread

ROOT = Path(__file__).resolve().parent.parent
STOP_TIMEOUT = 30


class BotSupervisor:
    def __init__(self, command: list[str], cwd: Path = ROOT):
        self.command = command
        self.cwd = cwd
        self.process: subprocess.Popen | None = None

    def start(self) -> bool:
        if self.process is not None and self.process.poll() is None:
            print('⚠ Бот уже работает.', flush=True)
            return False
        options = {'cwd': self.cwd, 'stdin': subprocess.DEVNULL,
                   'env': {**os.environ, 'NEXUS_CONSOLE_CONTROL': '1'}}
        if os.name == 'nt':
            # Ctrl+Break направляется только дочерней группе, не оболочке PowerShell.
            options['creationflags'] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            options['start_new_session'] = True
        self.process = subprocess.Popen(self.command, **options)
        process = self.process
        print(f'✅ Бот запущен (процесс {process.pid}).', flush=True)
        Thread(target=self._report_exit, args=(process,), daemon=True).start()
        return True

    @staticmethod
    def _report_exit(process: subprocess.Popen) -> None:
        code = process.wait()
        print(f'\nℹ️ Процесс бота {process.pid} завершён (код {code}).', flush=True)

    def stop(self) -> bool:
        process = self.process
        if process is None or process.poll() is not None:
            return True
        print('⏳ Останавливаю бота; ожидаю завершения процесса...', flush=True)
        try:
            process.send_signal(signal.CTRL_BREAK_EVENT if os.name == 'nt' else signal.SIGINT)
        except ProcessLookupError:
            return True
        except OSError as exc:
            if process.poll() is not None:
                return True
            print(f'❌ Не удалось отправить сигнал остановки: {exc}', flush=True)
            return False
        try:
            process.wait(timeout=STOP_TIMEOUT)
        except subprocess.TimeoutExpired:
            print('⚠ Бот ещё не остановился. Новая копия не запущена; дождитесь остановки и повторите команду.', flush=True)
            return False
        return True

    def restart(self) -> bool:
        return self.start() if self.stop() else False


def main() -> int:
    supervisor = BotSupervisor([sys.executable, str(ROOT / 'main.py')])
    supervisor.start()
    print('Команды: Р — перезапустить, С — остановить, В — выйти. После команды нажмите Enter.', flush=True)
    while True:
        try:
            command = input('Команда: ').strip().lower()
        except KeyboardInterrupt:
            print('\nИспользуйте Р для перезапуска или В для выхода.', flush=True)
            continue
        except EOFError:
            if supervisor.stop():
                return 0
            print('❌ Консоль недоступна, а бот ещё работает. Остановите его вручную.', flush=True)
            return 1
        if command in ('р', 'r'):
            supervisor.restart()
        elif command in ('с', 's'):
            if supervisor.stop():
                print('Введите Р для запуска или В для выхода.', flush=True)
        elif command in ('в', 'v', 'q'):
            if supervisor.stop():
                return 0
        elif command:
            print('Введите Р — перезапуск, С — остановка, В — выход.', flush=True)


if __name__ == '__main__':
    sys.exit(main())
