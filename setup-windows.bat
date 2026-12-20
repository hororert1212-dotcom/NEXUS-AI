@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"

echo === NEXUS AI: подготовка Windows ===
if exist ".venv-win\Scripts\python.exe" goto install

set "PY_CMD="
py -3.12 -c "import sys; assert sys.version_info[:2] == (3, 12)" >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3.12"
if defined PY_CMD goto create
py -3.11 -c "import sys; assert sys.version_info[:2] == (3, 11)" >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3.11"
if defined PY_CMD goto create
python -c "import sys; assert sys.version_info[:2] in [(3, 11), (3, 12)]" >nul 2>&1
if not errorlevel 1 set "PY_CMD=python"
if not defined PY_CMD goto python_missing

:create
echo Создаю отдельное окружение .venv-win...
%PY_CMD% -m venv .venv-win
if errorlevel 1 goto failure

:install
echo Устанавливаю зависимости. Нужен интернет...
".venv-win\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failure

if exist ".env" goto ready
if not exist ".env.example" goto missing_template
copy /y ".env.example" ".env" >nul
if errorlevel 1 goto failure
echo Создан файл .env. Заполните BOT_TOKEN и OWNER_ID перед запуском.

:ready
if not exist "data" mkdir "data"
echo Готово. Для запуска откройте start.bat.
exit /b 0

:python_missing
echo ОШИБКА: нужен Python 3.11 или 3.12. Установите его с python.org и повторите.
exit /b 1

:missing_template
echo ОШИБКА: файл .env.example отсутствует. Проверьте папку проекта.
exit /b 1

:failure
echo ОШИБКА: подготовка не завершена. Проверьте сообщения выше.
exit /b 1
