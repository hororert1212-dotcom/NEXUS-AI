@echo off
cd /d "%~dp0"
set "PYTHONUTF8=1"
if not exist ".venv-win\Scripts\python.exe" (
    echo Python environment not found. Run start.bat once first.
    pause
    exit /b 1
)
".venv-win\Scripts\python.exe" "scripts\windows_backup.py" --create
set "result=%errorlevel%"
pause
exit /b %result%
