@echo off
cd /d "%~dp0"
title Recoup (close this window to stop it)
echo Starting Recoup. Your browser will open in a few seconds.
start "" /b cmd /c "timeout /t 5 /nobreak >nul & start http://127.0.0.1:8000"
".venv\Scripts\python.exe" -m recoup
pause
