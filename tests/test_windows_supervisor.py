"""Управление дочерним процессом; проверки Windows-сигнала — статические."""
from pathlib import Path
from unittest.mock import Mock
import signal
import subprocess
import sys
import time

from scripts.windows_supervisor import BotSupervisor


def test_restart_waits_for_stop_and_prevents_duplicate_if_stop_fails(monkeypatch):
    supervisor = BotSupervisor(['ignored'])
    old = Mock(pid=10)
    old.poll.return_value = None
    old.wait.side_effect = subprocess.TimeoutExpired('bot', 30)
    supervisor.process = old
    popen = Mock()
    monkeypatch.setattr(subprocess, 'Popen', popen)
    from scripts.windows_supervisor import perform_action
    assert perform_action(supervisor, 'restart') is None
    old.send_signal.assert_called_once()
    popen.assert_not_called()
    assert supervisor.process is old


def test_start_refuses_to_run_second_process(monkeypatch):
    supervisor = BotSupervisor(['ignored'])
    supervisor.process = Mock()
    supervisor.process.poll.return_value = None
    popen = Mock()
    monkeypatch.setattr(subprocess, 'Popen', popen)
    assert not supervisor.start()
    popen.assert_not_called()


def test_stopped_bot_can_be_started_again(tmp_path):
    # Настоящий процесс в отдельной группе на POSIX: обработчик завершает его по SIGINT.
    script = tmp_path / 'child.py'
    ready = tmp_path / 'ready'
    script.write_text('import signal, time, pathlib\n'
                      'signal.signal(signal.SIGINT, lambda a,b: exit(0))\n'
                      f'pathlib.Path({str(ready)!r}).touch()\n'
                      'while True: time.sleep(.05)\n')
    supervisor = BotSupervisor([sys.executable, str(script)])
    try:
        assert supervisor.start()
        first = supervisor.process
        deadline = time.monotonic() + 5
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        assert ready.exists()
        from scripts.windows_supervisor import perform_action, RESTART_EXIT_CODE
        assert perform_action(supervisor, 'restart') == RESTART_EXIT_CODE
        assert first.poll() is not None
        # Супервизор не запускает новую копию: управление получает лаунчер.
        assert supervisor.process is first
    finally:
        if supervisor.process and supervisor.process.poll() is None:
            supervisor.process.terminate()
            supervisor.process.wait(timeout=5)


def test_windows_uses_separate_group_and_ctrl_break_handler():
    root = Path(__file__).resolve().parents[1]
    supervisor = (root / 'scripts/windows_supervisor.py').read_text(encoding='utf-8')
    main = (root / 'main.py').read_text(encoding='utf-8')
    assert 'subprocess.CREATE_NEW_PROCESS_GROUP' in supervisor
    assert 'signal.CTRL_BREAK_EVENT' in supervisor
    assert 'signal.signal(signal.SIGBREAK' in main
    assert 'signal.raise_signal(signal.SIGINT)' in main


def test_control_shortcuts_use_virtual_keys_independent_of_keyboard_language():
    from scripts.windows_supervisor import action_for_key
    ctrl = 0x0008
    assert action_for_key(True, 0x43, ctrl) == 'stop'
    assert action_for_key(True, 0x50, ctrl) == 'restart'
    assert action_for_key(True, 0x42, ctrl) == 'exit'
    assert action_for_key(False, 0x43, ctrl) is None
    assert action_for_key(True, 0x43, 0) is None
    assert action_for_key(True, 0x42, ctrl | 0x0001) is None  # AltGr не команда


def test_shortcut_commands_stop_restart_and_safe_exit():
    from scripts.windows_supervisor import perform_action, RESTART_EXIT_CODE
    supervisor = Mock()
    supervisor.stop.return_value = True
    assert perform_action(supervisor, 'stop') is None
    supervisor.stop.assert_called_once()
    assert perform_action(supervisor, 'restart') == RESTART_EXIT_CODE
    supervisor.start.assert_not_called()
    supervisor.stop.return_value = False
    assert perform_action(supervisor, 'restart') is None
    assert perform_action(supervisor, 'exit') is None
    supervisor.stop.return_value = True
    assert perform_action(supervisor, 'exit') == 0


def test_windows_console_control_temporarily_disables_processed_ctrl_c():
    root = Path(__file__).resolve().parents[1]
    text = (root / 'scripts/windows_supervisor.py').read_text(encoding='utf-8')
    assert 'ReadConsoleInputW' in text
    assert 'mode.value & ~0x0001' in text
    assert 'kernel.SetConsoleMode(handle, mode.value)' in text
