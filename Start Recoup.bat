@echo off
cd /d "%~dp0"
title Recoup (close this window to stop it)
".venv\Scripts\python.exe" -c "import nodejs_wheel" 2>nul || (
  echo Setting up the new version. This happens once and takes a minute or two.
  ".venv\Scripts\python.exe" -m pip install -q -e . || (pause & exit /b 1)
)
echo Starting Recoup. Your browser will open in a few seconds.
start "" /b cmd /c "ping -n 9 127.0.0.1 >nul & start http://127.0.0.1:8000"
".venv\Scripts\python.exe" -m recoup
pause
