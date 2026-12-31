@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" (
  echo Создаю виртуальное окружение и устанавливаю зависимости...
  python -m venv .venv
  .venv\Scripts\python.exe -m pip install -r requirements.txt
)
.venv\Scripts\python.exe bot.py
echo.
echo Бот остановлен. Код выхода: %errorlevel%
pause
