@echo off
title Tela Archive
cd /d "%USERPROFILE%\tela-studio"
if not exist ".venv\Scripts\python.exe" (
  echo Could not find the studio at %CD%
  pause
  exit /b 1
)

curl.exe -fsS -o NUL --max-time 2 http://127.0.0.1:8781/api/status >nul 2>&1
if not errorlevel 1 (
  start "" http://127.0.0.1:8781
  exit /b 0
)

start "" cmd /c "ping -n 3 127.0.0.1 >nul & start http://127.0.0.1:8781"
".venv\Scripts\python.exe" "%CD%\archive.py"
echo.
echo Tela Archive stopped.
pause
