@echo off
setlocal
cd /d "%~dp0.."
if not exist "venv\Scripts\pythonw.exe" goto :missing
start "" "venv\Scripts\pythonw.exe" "scripts\desktop.py"
exit /b 0

:missing
if exist "venv\Scripts\python.exe" goto :console
echo [ERROR] The application environment was not found.
echo Run the launcher bat at the package root, or scripts\setup.bat first.
echo.
pause
exit /b 1

:console
start "" "venv\Scripts\python.exe" "scripts\desktop.py"
exit /b 0
