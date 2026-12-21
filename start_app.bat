@echo off
setlocal
title Image-to-SMILES App
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================================
echo   Image-to-SMILES App - Web App Launcher
echo ============================================================
echo.

if exist "venv\Scripts\python.exe" goto :venv_ok
echo [ERROR] No virtual environment found.
echo   Please run setup.bat first to create venv and install dependencies.
echo.
pause
exit /b 1

:venv_ok
echo [..] Checking environment (dependencies + model files) ...
venv\Scripts\python.exe scripts\check_env.py --quick
if not errorlevel 1 goto :check_ok
echo.
echo [ERROR] Environment check failed - see the messages above.
echo   Usually just running setup.bat again will fix it.
echo.
pause
exit /b 1

:check_ok
echo.
echo ============================================================
echo   Starting the web app...
echo   A browser tab will open automatically once the server is ready.
echo   Keep this black window open; closing it stops the server.
echo   The recognition engine warms up in the background right
echo   after startup (usually under 1 minute).
echo ============================================================
venv\Scripts\python.exe scripts\app.py
echo.
echo ============================================================
echo   The server has stopped. You can close this window now.
echo ============================================================
pause
