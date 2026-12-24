@echo off
rem Открыть Instagram в браузере и дождаться ручного входа.
chcp 65001 >nul
cd /d "%~dp0.."
set /p LOGIN=Логин аккаунта (для имени файла): 
".venv\Scripts\python.exe" "tools\open_instagram.py" --login %LOGIN% %*
echo.
pause
