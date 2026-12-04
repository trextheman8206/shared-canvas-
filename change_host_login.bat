@echo off
rem Change the host's username or password. Works whether or not the server is running.
setlocal
cd /d "%~dp0"
title Change host sign-in
"backend\.venv\Scripts\python.exe" control_mesh\set_host_password.py
echo.
pause
