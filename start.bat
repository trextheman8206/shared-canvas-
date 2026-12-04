@echo off
rem Shared Canvas launcher: double-click to run the app on this PC, then use it in your browser.
rem First run sets everything up (Python packages, and the web UI if it isn't built yet).
setlocal
cd /d "%~dp0"
title Shared Canvas
set "PY=backend\.venv\Scripts\python.exe"
if not defined CW_PORT set "CW_PORT=8000"

rem -- Python environment ------------------------------------------------------------------
if exist "%PY%" (
  "%PY%" -c "import fastapi, uvicorn" >nul 2>&1 || (
    echo The Python environment is from another folder or incomplete - rebuilding it...
    rmdir /s /q backend\.venv
  )
)
if not exist "%PY%" (
  echo Setting up Python packages ^(first run only, takes a few minutes^)...
  where py >nul 2>&1 && (py -3 -m venv backend\.venv) || (python -m venv backend\.venv)
  if not exist "%PY%" (
    echo.
    echo Could not create the Python environment. Install Python 3.11+ from https://www.python.org
    echo and tick "Add python.exe to PATH" in the installer, then run start.bat again.
    pause
    exit /b 1
  )
  "%PY%" -m pip install --upgrade pip >nul
  "%PY%" -m pip install -r backend\requirements.txt || (
    echo Installing packages failed - see the messages above.
    pause
    exit /b 1
  )
)

rem One check covers all the optional packages, so a normal start isn't slowed by starting Python repeatedly.
"%PY%" -c "import psutil, pynvml, pyperclip, sounddevice, webview, yt_dlp, playwright" >nul 2>&1 && goto packages_ready
"%PY%" -m pip install "pywebview>=5" "yt-dlp>=2024.1" "playwright>=1.40" || echo Some features may stay off until these install.

rem The phone overview's meters and unicode typing. The server still runs if these fail to install.
"%PY%" -c "import psutil, pynvml, pyperclip" >nul 2>&1 || (
  echo Installing system monitor support...
  "%PY%" -m pip install "psutil>=6" "nvidia-ml-py>=12" "pyperclip>=1.8" || echo The overview meters may stay unavailable until these install.
)

rem The laptop's microphone for the hologram. Without it you can still type to the hologram.
"%PY%" -c "import sounddevice" >nul 2>&1 || (
  echo Installing microphone support...
  "%PY%" -m pip install "sounddevice>=0.4" || echo Tapping the hologram to talk stays off until this installs.
)

:packages_ready
rem -- Web UI ------------------------------------------------------------------------------
if not exist "frontend\dist\index.html" (
  where npm >nul 2>&1 || (
    echo The web UI isn't built and Node.js isn't installed. Install Node.js LTS from
    echo https://nodejs.org, then run start.bat again.
    pause
    exit /b 1
  )
  echo Building the web UI ^(first run only^)...
  pushd frontend
  call npm install || (popd & pause & exit /b 1)
  call npm run build || (popd & pause & exit /b 1)
  popd
)

rem -- Run -----------------------------------------------------------------------------------
echo.
echo Shared Canvas is starting at http://localhost:%CW_PORT%
echo The control and mobile companion server will start with Shared Canvas.
echo Keep this window open while you use the app. Close it, or press Ctrl+C, to stop both servers.
echo.
if not defined CW_NO_BROWSER start "" /b cmd /c "timeout /t 3 >nul & call "%~dp0open_window.bat""
"%PY%" run_servers.py
if errorlevel 1 (
  echo.
  echo Startup failed. See the error above. A configuration error or an occupied port may be the cause.
  if not defined CW_NO_BROWSER pause
)
