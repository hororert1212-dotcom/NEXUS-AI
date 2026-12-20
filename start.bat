@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
title NEXUS AI

echo === NEXUS AI: запуск ===
if not exist ".venv-win\Scripts\python.exe" goto setup
".venv-win\Scripts\python.exe" -c "import aiogram, sqlalchemy, aiosqlite, pydantic_settings, httpx" >nul 2>&1
if errorlevel 1 goto setup
goto config

:setup
call "%~dp0setup-windows.bat"
if errorlevel 1 goto failure

:config
if not exist ".env" goto missing_env
".venv-win\Scripts\python.exe" -c "from dotenv import dotenv_values; c=dotenv_values('.env'); t=(c.get('BOT_TOKEN') or '').strip(); o=(c.get('OWNER_ID') or '').strip(); import sys; sys.exit(0 if ':' in t and 'PUT_YOUR' not in t and o.isdigit() and int(o)>0 else 1)"
if errorlevel 1 goto configure

echo Бот запускается. Для остановки нажмите Ctrl+C.
echo Не запускайте одновременно второго экземпляра с тем же токеном.
".venv-win\Scripts\python.exe" main.py
set "BOT_EXIT=%ERRORLEVEL%"
echo.
echo Бот остановлен. Сообщения об ошибках, если они есть, показаны выше.
pause
exit /b %BOT_EXIT%

:missing_env
echo ОШИБКА: нет файла .env. Запустите setup-windows.bat.
goto failure

:configure
echo Заполните BOT_TOKEN и OWNER_ID в файле .env в папке проекта.
echo Не отправляйте этот файл и токены другим людям.
echo Затем снова запустите start.bat.
goto failure

:failure
echo.
pause
exit /b 1
