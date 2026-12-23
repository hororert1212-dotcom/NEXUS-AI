@echo off
:restart
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\windows-launch.ps1"
if %errorlevel%==75 goto restart
exit /b %errorlevel%
