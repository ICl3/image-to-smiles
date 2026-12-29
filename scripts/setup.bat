@echo off
setlocal
title Image-to-SMILES App Setup
chcp 65001 >nul
cd /d "%~dp0.."
set "MOS_READY=0"
if /i "%~1"=="--allow-new" set "IOSM_SETUP_ALLOW_NEW=1"
if /i "%~2"=="--allow-new" set "IOSM_SETUP_ALLOW_NEW=1"
set "PAUSE_CMD=call :pause_maybe"
if /i "%~1"=="--no-pause" set "PAUSE_CMD=call :pause_maybe --no-pause"
if /i "%~2"=="--no-pause" set "PAUSE_CMD=call :pause_maybe --no-pause"

echo ============================================================
echo   Image-to-SMILES App - One-click Setup
echo   1) find Python  2) create venv  3) install dependencies
echo   4) download DECIMER weights  5) install MolScribe
echo   6) verify
echo ============================================================
echo.
echo   NOTE: TensorFlow is large (~500 MB download, ~2 GB on disk).
echo   The whole setup may take 10-30 minutes depending on network.
echo.

REM ============================================================
REM 1. Find a usable Python 3.10 - 3.13.
REM    TensorFlow (required by the DECIMER engine) has no Windows
REM    wheel for Python 3.14, so 3.14 is rejected with guidance.
REM ============================================================
set "PYTHON="
py -3.12 --version >nul 2>nul
if not errorlevel 1 set "PYTHON=py -3.12"
if defined PYTHON goto :python_found
py -3.13 --version >nul 2>nul
if not errorlevel 1 set "PYTHON=py -3.13"
if defined PYTHON goto :python_found
py -3.11 --version >nul 2>nul
if not errorlevel 1 set "PYTHON=py -3.11"
if defined PYTHON goto :python_found
py -3.10 --version >nul 2>nul
if not errorlevel 1 set "PYTHON=py -3.10"
if defined PYTHON goto :python_found

REM ---- Python 3.14 (or nothing usable) detected: dedicated guidance ----
echo.
echo [ERROR] No suitable Python found (3.10 - 3.13).
echo   Reason: the recognition engine needs TensorFlow, and TensorFlow
echo   has no Windows installer for Python 3.14 yet.
echo   Please install Python 3.12 (64-bit):
echo     1. Open:  https://www.python.org/downloads/release/python-31210/
echo     2. Download "Windows installer (64-bit)"
echo     3. IMPORTANT: on the first install screen, tick "Add python.exe to PATH"
echo     4. After install finishes, run scripts\setup.bat again.
echo        (You do NOT need to uninstall Python 3.14 - they coexist.)
echo.
set /p OPENPAGE=Open the download page now? [Y/N]:
if /i "%OPENPAGE%"=="Y" start "" https://www.python.org/downloads/release/python-31210/
echo.
%PAUSE_CMD%
exit /b 1

:python_found
echo [OK] Found Python: %PYTHON%

REM ---- version + architecture gate (must be 64-bit Python 3.10 - 3.13) ----
%PYTHON% -c "import sys,struct; sys.exit(0 if (3,10)<=sys.version_info[:2]<(3,14) and struct.calcsize('P')==8 else 1)" >nul 2>nul
if not errorlevel 1 goto :python_ok
echo.
echo [ERROR] Python version/architecture not supported.
echo   This app needs 64-bit Python 3.10 - 3.13.
%PYTHON% --version
%PYTHON% -c "import struct; print(str(struct.calcsize('P')*8) + ' bit')"
echo.
%PAUSE_CMD%
exit /b 1

:python_ok
echo [OK] Python version/architecture OK (64-bit 3.10 - 3.13).
echo.

REM ---- guard: do not build a second full install next to an existing one ----
if defined IOSM_SETUP_ALLOW_NEW goto :guard_ok
if not exist "scripts\setup_guard.py" goto :guard_ok
%PYTHON% scripts\setup_guard.py
if "%ERRORLEVEL%"=="3" goto :guard_blocked
:guard_ok

REM ============================================================
REM 2. Create venv, or reuse an existing one that really works.
REM    A venv copied from another computer is broken - rebuild it.
REM ============================================================
if exist "venv\Scripts\python.exe" goto :venv_exists

echo [..] Creating virtual environment "venv" ...
%PYTHON% -m venv venv
if not errorlevel 1 goto :venv_created_ok
echo [ERROR] Failed to create venv. Delete the "venv" folder and retry.
%PAUSE_CMD%
exit /b 1

:venv_exists
venv\Scripts\python.exe --version >nul 2>nul
if not errorlevel 1 goto :venv_ready
echo.
echo [WARN] The existing "venv" is broken - probably copied from another computer.
echo   Rebuilding it now...
rmdir /s /q venv
if not errorlevel 1 goto :venv_rebuild_ok
REM antivirus may briefly lock a freshly-scanned file - retry once after a pause
echo   (retrying - a program may be briefly locking the folder)
ping -n 3 127.0.0.1 >nul
rmdir /s /q venv
if not errorlevel 1 goto :venv_rebuild_ok
echo.
echo [ERROR] Could not delete the "venv" folder.
echo   A program may be using it. Close all other windows, delete the
echo   "venv" folder manually, then rerun scripts\setup.bat.
%PAUSE_CMD%
exit /b 1

:venv_rebuild_ok
echo [OK] Broken venv removed.
echo [..] Creating virtual environment "venv" ...
%PYTHON% -m venv venv
if not errorlevel 1 goto :venv_created_ok
echo [ERROR] Failed to create venv. Delete the "venv" folder and retry.
%PAUSE_CMD%
exit /b 1

:venv_ready
echo [OK] venv already exists and works - reusing it.

:venv_created_ok
set "PIP=venv\Scripts\python.exe -m pip"
%PIP% --version >nul 2>nul
if not errorlevel 1 goto :pip_ok
echo [ERROR] venv\Scripts\python.exe is broken. Delete "venv" and rerun scripts\setup.bat.
%PAUSE_CMD%
exit /b 1

REM ============================================================
REM 3. Install dependencies (official PyPI, fall back to Tsinghua mirror).
REM    --prefer-binary needs pip 23.1+, so upgrade pip first.
REM ============================================================
:pip_ok
echo [..] Upgrading pip ...
%PIP% install --upgrade pip >nul 2>nul
if errorlevel 1 goto :pip_upgrade_failed
echo [OK] pip upgraded.
set "PIP_FLAGS=--timeout 60 --retries 5 --prefer-binary"
goto :install_start

:pip_upgrade_failed
echo [WARN] pip upgrade failed - network issue? Continuing with current pip...
set "PIP_FLAGS=--timeout 60 --retries 5"

:install_start
echo [..] Installing dependencies (TensorFlow is big, be patient) ...
%PIP% install -r requirements.txt %PIP_FLAGS%
if not errorlevel 1 goto :install_done
echo.
echo [..] Official PyPI failed. Retrying with Tsinghua mirror ...
%PIP% install -r requirements.txt %PIP_FLAGS% -i https://pypi.tuna.tsinghua.edu.cn/simple
if not errorlevel 1 goto :install_done
echo.
echo [ERROR] Dependency install failed. Check your network and retry:
echo     venv\Scripts\python.exe -m pip install -r requirements.txt
%PAUSE_CMD%
exit /b 1

REM ============================================================
REM 4. Download the recognition model weights from Zenodo
REM    (with progress display; done here so the app never
REM    has to download silently on first use).
REM ============================================================
:install_done
echo.
echo [..] Downloading recognition model weights (~1 GB, with resume) ...
venv\Scripts\python.exe scripts\download_models.py
if not errorlevel 1 goto :models_ok
echo.
echo [WARN] Model weight pre-download failed (network?).
echo   The app will try to download them on first use instead.
echo   You can retry later with:  venv\Scripts\python.exe scripts\download_models.py
goto :verify

:models_ok
echo [OK] DECIMER model weights are in place.

REM ============================================================
REM 5. Install the second recognition engine MolScribe.
REM    An existing compatible PyTorch / MolScribe environment is reused.
REM    Failure here is not fatal: the app still works with DECIMER only.
REM ============================================================
if /i "%IOSM_SETUP_MOLSCRIBE%"=="0" goto :verify
echo.
echo [..] Setting up the MolScribe second engine ...
venv\Scripts\python.exe scripts\install_molscribe.py
if errorlevel 1 goto :mos_install_failed
echo.
echo [..] Downloading the MolScribe model weight (~1.08 GB, with resume) ...
venv\Scripts\python.exe scripts\download_molscribe.py
if errorlevel 1 goto :mos_weight_failed
set "MOS_READY=1"
echo [OK] MolScribe second engine is ready.
goto :verify

:mos_install_failed
echo [WARN] MolScribe environment setup failed.
echo   The app still works with DECIMER only. Retry later with:
echo   venv\Scripts\python.exe scripts\install_molscribe.py
goto :verify

:mos_weight_failed
echo [WARN] MolScribe model weight download failed. Retry later with:
echo   venv\Scripts\python.exe scripts\download_molscribe.py
goto :verify

REM ============================================================
REM 6. Verify the installation actually works (real engine load).
REM ============================================================
:verify
echo.
echo [..] Verifying installation - loading the recognition engine,
echo      about 1-2 minutes on first run (not frozen) ...
venv\Scripts\python.exe scripts\check_env.py --full
if not errorlevel 1 goto :verify_ok
echo.
echo [ERROR] Verification failed - see the messages above.
echo   Check your network, then rerun scripts\setup.bat.
%PAUSE_CMD%
exit /b 1

:verify_ok
echo.
echo ============================================================
echo   Setup finished!  (environment verified OK)
if "%MOS_READY%"=="1" echo   Recognition engines: DECIMER + MolScribe
if not "%MOS_READY%"=="1" echo   Recognition engines: DECIMER only
echo   Launch from the desktop shortcut (recommended) or the one launcher bat.
echo   Tip: run scripts\make_shortcut.py to add a desktop shortcut.
echo ============================================================
echo.
%PAUSE_CMD%
goto :eof

:guard_blocked
echo.
echo [ERROR] Another Image-to-SMILES installation was found on this PC.
echo   Setup stopped to avoid creating a second venv + model copy and
echo   overwriting the desktop shortcut of the existing install.
echo.
echo   Close this window, then double-click the single launcher bat at the
echo   package root (the only .bat file in that folder) and choose:
echo     - "Open installed version", or
echo     - "Upgrade installed version".
echo.
echo   For a deliberate second independent copy, run:
echo       scripts\setup.bat --allow-new
echo.
%PAUSE_CMD%
exit /b 3

:pause_maybe
if /i "%~1"=="--no-pause" exit /b 0
pause
exit /b 0
