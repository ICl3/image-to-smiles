@echo off
setlocal
title Upgrade Image-to-SMILES
cd /d "%~dp0"

rem One-click in-place update: locate the old installation, back up its
rem program/data files, copy the new program files over it, reuse venv,
rem add new dependencies, refresh the shortcut and launch the new version.
rem The updater itself only uses the Python standard library, so any
rem Python 3.9+ can launch it; setup.bat still needs Python 3.12 to build
rem a brand-new venv.

where pyw >nul 2>nul
if errorlevel 1 goto try_pythonw
pyw -3.12 -c "import sys" >nul 2>nul
if not errorlevel 1 (
    start "" pyw -3.12 "%~dp0scripts\upgrade_app.py"
    exit /b 0
)

:try_pythonw
where pythonw >nul 2>nul
if errorlevel 1 goto try_py
pythonw -c "import sys" >nul 2>nul
if not errorlevel 1 (
    start "" pythonw "%~dp0scripts\upgrade_app.py"
    exit /b 0
)

:try_py
where py >nul 2>nul
if errorlevel 1 goto try_python
py -3.12 -c "import sys" >nul 2>nul
if not errorlevel 1 (
    py -3.12 "%~dp0scripts\upgrade_app.py"
    exit /b %errorlevel%
)
py -3 -c "import sys" >nul 2>nul
if not errorlevel 1 (
    py -3 "%~dp0scripts\upgrade_app.py"
    exit /b %errorlevel%
)

:try_python
where python >nul 2>nul
if errorlevel 1 goto no_python
python "%~dp0scripts\upgrade_app.py"
exit /b %errorlevel%

:no_python
echo.
echo [ERROR] Python was not found.
echo   Install Python 3.12 from https://www.python.org/downloads/
echo   (tick "Add python.exe to PATH" and "py launcher"), then run this file again.
echo.
pause
exit /b 1
