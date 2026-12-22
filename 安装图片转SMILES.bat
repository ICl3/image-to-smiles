@echo off
setlocal
cd /d "%~dp0"
if not exist "scripts\setup_gui.py" goto :missing_scripts
where pyw >nul 2>nul
if not errorlevel 1 goto :use_pyw
where pythonw >nul 2>nul
if not errorlevel 1 goto :use_pythonw
where python >nul 2>nul
if not errorlevel 1 goto :use_python
goto :no_python

:missing_scripts
echo [ERROR] scripts\setup_gui.py was not found.
echo Run this file from the application folder.
pause
exit /b 1

:no_python
echo [ERROR] Python 3.10-3.13 was not found.
echo Install 64-bit Python from https://www.python.org/downloads/
echo and enable the option "Add python.exe to PATH".
pause
exit /b 1

:use_pyw
py -3.12 --version >nul 2>nul
if not errorlevel 1 goto :pyw312
py -3.13 --version >nul 2>nul
if not errorlevel 1 goto :pyw313
py -3.11 --version >nul 2>nul
if not errorlevel 1 goto :pyw311
py -3.10 --version >nul 2>nul
if not errorlevel 1 goto :pyw310
start "" pyw "scripts\setup_gui.py"
exit /b 0

:pyw312
start "" pyw -3.12 "scripts\setup_gui.py"
exit /b 0

:pyw313
start "" pyw -3.13 "scripts\setup_gui.py"
exit /b 0

:pyw311
start "" pyw -3.11 "scripts\setup_gui.py"
exit /b 0

:pyw310
start "" pyw -3.10 "scripts\setup_gui.py"
exit /b 0

:use_pythonw
start "" pythonw "scripts\setup_gui.py"
exit /b 0

:use_python
start "" python "scripts\setup_gui.py"
exit /b 0
