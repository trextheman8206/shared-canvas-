@echo off
rem Starts the TritMind service by hand (normally the TritMind connector starts it with Shared Canvas).
setlocal
cd /d "%~dp0"
title TritMind
if not exist ".venv\Scripts\python.exe" (
  echo Run "Connect to Shared Canvas.bat" first - it sets TritMind up.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -c "import sys; sys.path.insert(0, '.'); from tritmind.mcp_server import load_settings; from tritmind.service import ensure_running; info = ensure_running(load_settings()['data_dir']); print('TritMind is running at ' + info['url'] if info else 'TritMind did not start - see data\\tritmind-service.log')"
timeout /t 5 >nul
