@echo off
rem Opens Shared Canvas full screen, with no browser bars. F11 leaves full screen, Alt+F4 closes the window.
if not defined CW_PORT set "CW_PORT=8000"
set "EDGE=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
if not exist "%EDGE%" set "EDGE=%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
if not exist "%EDGE%" (
  start "" http://localhost:%CW_PORT%
  exit /b
)
rem Its own profile, so it always opens as the app even when Edge is already running.
start "" "%EDGE%" --app=http://localhost:%CW_PORT% --start-fullscreen --user-data-dir="%LOCALAPPDATA%\SharedCanvas\window" --no-first-run --no-default-browser-check
