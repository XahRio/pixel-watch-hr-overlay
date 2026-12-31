@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Heart rate - Pixel Watch
if not exist ".venv\Scripts\python.exe" (
  echo Missing .venv - see README (Installation)
  pause
  exit /b 1
)
echo Starting relay client...
start "" /min ".venv\Scripts\python.exe" "%~dp0pc\relay_client.py" --port 8787
timeout /t 3 >nul
echo Starting overlay...
start "" ".venv\Scripts\pythonw.exe" "%~dp0pc\overlay.py"
exit
