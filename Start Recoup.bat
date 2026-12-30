@echo off
cd /d "%~dp0"
title Recoup (close this window to stop it)
".venv\Scripts\python.exe" -c "import nodejs_wheel" 2>nul || (
  echo Setting up the new version. This happens once and takes a minute or two.
  ".venv\Scripts\python.exe" -m pip install -q -e . || (pause & exit /b 1)
)
echo Starting Recoup. Its window opens in a few seconds. Keep this one open too.
".venv\Scripts\python.exe" -m recoup serve --window
pause
