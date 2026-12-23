"""Статические проверки Windows-лаунчера; cmd/PowerShell здесь не запускаются."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_launcher_reloads_script_on_full_restart():
    text = (ROOT / "start.bat").read_text(encoding="utf-8")
    assert "windows-launch.ps1" in text
    assert ":restart" in text
    assert "if %errorlevel%==75 goto restart" in text
    assert "exit /b %errorlevel%" in text


def test_updater_avoids_destructive_git_commands():
    script = (ROOT / "scripts/windows-launch.ps1").read_text(encoding="utf-8-sig")
    assert "git merge --ff-only --no-overwrite-ignore FETCH_HEAD" in script
    assert "git status --porcelain --untracked-files=normal" in script
    assert "git reset --hard" not in script
    assert "git clean" not in script
    assert "git stash" not in script


def test_dependencies_reinstalled_only_when_requirements_change():
    script = (ROOT / "scripts/windows-launch.ps1").read_text(encoding="utf-8-sig")
    assert "Get-FileHash" in script
    assert "requirements.sha256" in script
    assert "$hash -ne $stored" in script


def test_update_does_not_copy_over_config_or_database():
    script = (ROOT / "scripts/windows-launch.ps1").read_text(encoding="utf-8-sig")
    assert "Copy-Item" not in script
    assert "git merge --ff-only --no-overwrite-ignore" in script


def test_desktop_shortcut_preserves_existing_files_and_uses_project_path():
    launcher = (ROOT / 'create-desktop-shortcut.bat').read_text(encoding='utf-8')
    script = (ROOT / 'scripts/create-desktop-shortcut.ps1').read_text(encoding='utf-8-sig')
    assert 'create-desktop-shortcut.ps1' in launcher
    assert "GetFolderPath('DesktopDirectory')" in script
    assert "$shortcut.TargetPath = $target" in script
    assert "$shortcut.WorkingDirectory = $root" in script
    assert 'while (Test-Path -LiteralPath $path)' in script
    assert 'Remove-Item' not in script and 'Move-Item' not in script


def test_startup_backup_and_optional_update_are_before_bot():
    script = (ROOT / 'scripts/windows-launch.ps1').read_text(encoding='utf-8-sig')
    assert script.index("'scripts\\windows_backup.py'") < script.index('    Update-Repository\n')
    assert script.index('    Update-Repository\n') < script.index("(Join-Path $root 'scripts\\windows_supervisor.py')")
    assert script.index('git fetch --quiet') < script.index('$updateChoice = Read-Host') < script.index('git merge --ff-only')
    assert "'н', 'нет', 'n', 'no'" in script
    assert "if ($LASTEXITCODE -ne 0) { throw 'Резервное копирование" in script


def test_manual_backup_launcher_uses_project_environment():
    text = (ROOT / 'create-backup.bat').read_text(encoding='utf-8')
    assert 'cd /d "%~dp0"' in text
    assert 'scripts\\windows_backup.py" --create' in text
    assert '.venv-win\\Scripts\\python.exe' in text
    assert 'pause' in text


def test_restart_returns_to_batch_before_normal_exit():
    script = (ROOT / 'scripts/windows-launch.ps1').read_text(encoding='utf-8-sig')
    assert 'if ($botExit -eq 75)' in script
    assert 'exit 75' in script
    assert script.index('if ($botExit -eq 75)') < script.index('if ($botExit -ne 0) { Pause-Window }')
