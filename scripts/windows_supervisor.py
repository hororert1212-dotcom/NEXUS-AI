"""Управление процессом бота в том же окне консоли без повторного запуска лаунчера."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path
from threading import Thread
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parent.parent
STOP_TIMEOUT = 30
RESTART_EXIT_CODE = 75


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

def action_for_key(key_down: bool, virtual_key: int, modifiers: int) -> str | None:
    """Физические клавиши C/P/B с Ctrl; не зависит от языка раскладки."""
    ctrl = 0x0004 | 0x0008  # RIGHT_CTRL_PRESSED, LEFT_CTRL_PRESSED
    alt = 0x0001 | 0x0002   # RIGHT_ALT_PRESSED, LEFT_ALT_PRESSED (включая AltGr)
    if not key_down or not modifiers & ctrl or modifiers & alt:
        return None
    return {0x43: 'stop', 0x50: 'restart', 0x42: 'exit'}.get(virtual_key)


def perform_action(supervisor: BotSupervisor, action: str) -> int | None:
    """При перезапуске возвращает код лаунчеру только после остановки бота."""
    if action == 'restart':
        if supervisor.stop():
            print('🔄 Полный перезапуск: проверка резервной копии и обновлений...', flush=True)
            return RESTART_EXIT_CODE
    elif action == 'stop':
        if supervisor.stop():
            print('Бот остановлен.', flush=True)
    elif action == 'exit' and supervisor.stop():
        return 0
    return None


@contextmanager
def windows_console_reader():
    """Читает события клавиатуры Windows, не отправляя Ctrl+C оболочке.

    Режим ввода общий для окна консоли, поэтому исходное значение всегда
    восстанавливается при штатном выходе и исключениях.
    """
    import ctypes
    from ctypes import wintypes

    class Character(ctypes.Union):
        _fields_ = [('unicode', wintypes.WCHAR), ('ascii', ctypes.c_char)]

    class KeyEvent(ctypes.Structure):
        _fields_ = [('down', wintypes.BOOL), ('repeat', wintypes.WORD),
                    ('virtual_key', wintypes.WORD), ('scan', wintypes.WORD),
                    ('char', Character), ('modifiers', wintypes.DWORD)]

    class EventUnion(ctypes.Union):
        _fields_ = [('key', KeyEvent), ('padding', ctypes.c_byte * 16)]

    class InputRecord(ctypes.Structure):
        _fields_ = [('type', wintypes.WORD), ('event', EventUnion)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel.GetStdHandle.restype = wintypes.HANDLE
    kernel.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetConsoleMode.restype = wintypes.BOOL
    kernel.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.SetConsoleMode.restype = wintypes.BOOL
    kernel.ReadConsoleInputW.argtypes = [wintypes.HANDLE, ctypes.POINTER(InputRecord),
                                        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    kernel.ReadConsoleInputW.restype = wintypes.BOOL
    handle = kernel.GetStdHandle(wintypes.DWORD(-10).value)  # STD_INPUT_HANDLE
    mode = wintypes.DWORD()
    if not kernel.GetConsoleMode(handle, ctypes.byref(mode)):
        raise ctypes.WinError(ctypes.get_last_error())
    # ENABLE_PROCESSED_INPUT=1: без отключения Ctrl+C получат и Python, и PowerShell.
    if not kernel.SetConsoleMode(handle, mode.value & ~0x0001):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        def read_action() -> str | None:
            record, count = InputRecord(), wintypes.DWORD()
            if not kernel.ReadConsoleInputW(handle, ctypes.byref(record), 1, ctypes.byref(count)):
                raise ctypes.WinError(ctypes.get_last_error())
            if not count.value or record.type != 0x0001:  # KEY_EVENT
                return None
            key = record.event.key
            return action_for_key(bool(key.down), key.virtual_key, key.modifiers)
        yield read_action
    finally:
        if not kernel.SetConsoleMode(handle, mode.value):
            print('⚠ Не удалось восстановить режим консоли. Закройте и откройте окно заново.', flush=True)


def fallback_loop(supervisor: BotSupervisor) -> int:
    """Запасной ввод, если запущены не в настоящей консоли Windows."""
    print('Комбинации Ctrl недоступны в этом терминале. Команды: Р — перезапустить, С — остановить, В — выйти; затем Enter.', flush=True)
    while True:
        try:
            command = input('Команда: ').strip().lower()
        except KeyboardInterrupt:
            print('\nДля выхода введите В и нажмите Enter.', flush=True)
            continue
        except EOFError:
            if supervisor.stop():
                return 0
            print('❌ Консоль недоступна, а бот ещё работает. Остановите его вручную.', flush=True)
            return 1
        action = {'р': 'restart', 'r': 'restart', 'с': 'stop', 's': 'stop',
                  'в': 'exit', 'v': 'exit', 'q': 'exit'}.get(command)
        if action:
            result = perform_action(supervisor, action)
            if result is not None:
                return result
        if command and not action:
            print('Введите Р — перезапуск, С — остановка, В — выход.', flush=True)


def main() -> int:
    supervisor = BotSupervisor([sys.executable, str(ROOT / 'main.py')])
    if os.name != 'nt':
        supervisor.start()
        return fallback_loop(supervisor)
    try:
        with windows_console_reader() as read_action:
            supervisor.start()
            print('Ctrl+C — остановить, Ctrl+P — перезапустить, Ctrl+B — остановить и выйти. Enter не нужен.', flush=True)
            while True:
                action = read_action()
                if action:
                    result = perform_action(supervisor, action)
                    if result is not None:
                        return result
    except OSError as exc:
        print(f'⚠ Не удалось использовать сочетания клавиш: {exc}', flush=True)
        if supervisor.process is None:
            supervisor.start()
        return fallback_loop(supervisor)


if __name__ == '__main__':
    sys.exit(main())
