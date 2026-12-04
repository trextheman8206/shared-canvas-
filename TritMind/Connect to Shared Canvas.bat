@echo off
rem Connects TritMind to Shared Canvas: asks for the App server key, tests it, and copies the connector to paste.
setlocal
cd /d "%~dp0"
title Connect TritMind to Shared Canvas
if not exist ".venv\Scripts\python.exe" (
  echo Setting up TritMind's Python environment ^(first time only^)...
  where py >nul 2>&1 && (py -3 -m venv --system-site-packages .venv) || (python -m venv --system-site-packages .venv)
  ".venv\Scripts\python.exe" -m pip install --quiet pillow youtube-transcript-api yt-dlp || echo Some video features may stay off until these install.
)
".venv\Scripts\python.exe" shared_canvas_mcp.py --setup
echo.
pause
