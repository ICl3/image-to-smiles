@echo off
setlocal
title Image-to-SMILES App
chcp 65001 >nul
cd /d "%~dp0.."

echo ============================================================
echo   Image-to-SMILES App - Desktop Launcher
echo ============================================================
echo.

if exist "venv\Scripts\python.exe" goto :venv_ok
echo [ERROR] No virtual environment found.
echo   Please run the launcher bat at the package root, or scripts\setup.bat first.
echo.
pause
exit /b 1

:venv_ok
echo [..] Checking environment (dependencies + model files) ...
venv\Scripts\python.exe scripts\check_env.py --quick
if not errorlevel 1 goto :check_ok
echo.
echo [ERROR] Environment check failed - see the messages above.
echo   Usually just running scripts\setup.bat again will fix it.
echo.
pause
exit /b 1

:check_ok
echo.
echo ============================================================
echo   Starting the desktop app...
echo   A native window will open automatically once the server is ready.
echo   If no native window is available, the browser UI is used instead.
echo   Tip: pass --browser to force the browser UI.
echo   Keep this black window open; closing it stops the app.
echo   The recognition engines warm up in the background right
echo   after startup (usually under 1 minute).
echo ============================================================
venv\Scripts\python.exe scripts\desktop.py %*
echo.
echo ============================================================
echo   The app has stopped. You can close this window now.
echo ============================================================
pause
