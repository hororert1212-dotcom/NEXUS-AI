"""Статические проверки Windows-лаунчера; cmd/PowerShell здесь не запускаются."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_launcher_is_a_single_powershell_command():
    text = (ROOT / "start.bat").read_text(encoding="utf-8")
    assert len(text.splitlines()) == 1
    assert "windows-launch.ps1" in text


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
