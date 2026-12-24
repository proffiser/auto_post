@echo off
rem Вход в Instagram в видимом браузере — смотреть, где ломается.
chcp 65001 >nul
cd /d "%~dp0.."
set /p LOGIN=Логин Instagram: 
".venv\Scripts\python.exe" "tools\watch_login.py" --login %LOGIN% %*
echo.
pause
