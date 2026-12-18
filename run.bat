@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Spodo - Spotify Playlist Downloader

echo ============================================
echo   Spodo - Spotify Playlist Downloader
echo ============================================
echo.

:: Parse CLI arguments (--update forces dependency & yt-dlp upgrade)
set "FORCE_UPDATE=0"
set "APP_ARGS="
:parse_args
if "%~1"=="" goto :args_done
if /i "%~1"=="--update" (
    set "FORCE_UPDATE=1"
) else (
    set "APP_ARGS=%APP_ARGS% %1"
)
shift
goto :parse_args
:args_done

:: Discover Python (prefer py launcher, verify python is not the Microsoft Store stub)
set "PY_CMD="
set "PY_ARGS="

py -3 -c "import sys; raise SystemExit(0)" >nul 2>&1
if not errorlevel 1 (
    set "PY_CMD=py"
    set "PY_ARGS=-3"
) else (
    python -c "import sys; raise SystemExit(0)" >nul 2>&1
    if not errorlevel 1 (
        set "PY_CMD=python"
        set "PY_ARGS="
    )
)

if not defined PY_CMD (
    echo [ERROR] Python 3.10+ not found.
    echo         Please install Python 3.10 or higher from https://www.python.org/downloads/
    pause
    exit /b 1
)

:: Verify Python >= 3.10
"%PY_CMD%" %PY_ARGS% -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python 3.10 or higher is required.
    "%PY_CMD%" %PY_ARGS% --version
    echo         Please install Python 3.10+ from https://www.python.org/downloads/
    pause
    exit /b 1
)

:: Create virtual environment if missing or incomplete
set "VENV_PY=%~dp0venv\Scripts\python.exe"
set "STAMP_FILE=%~dp0venv\.requirements.stamp"

if not exist "venv\Scripts\python.exe" (
    echo [*] Creating virtual environment...
    "%PY_CMD%" %PY_ARGS% -m venv "%~dp0venv"
    if errorlevel 1 (
        echo [ERROR] Could not create virtual environment.
        pause
        exit /b 1
    )
)

:: Stamp-based dependency installation & optional --update upgrade
if "%FORCE_UPDATE%"=="1" goto :do_update

set "NEED_INSTALL=0"
if not exist "%STAMP_FILE%" (
    set "NEED_INSTALL=1"
) else (
    fc /b "requirements.txt" "%STAMP_FILE%" >nul 2>&1
    if errorlevel 1 set "NEED_INSTALL=1"
)

if "%NEED_INSTALL%"=="1" (
    echo [*] Installing dependencies...
    "%VENV_PY%" -m pip install -r "requirements.txt" --quiet --disable-pip-version-check
    if errorlevel 1 (
        echo [ERROR] Failed to install dependencies. Check your internet connection and try again.
        pause
        exit /b 1
    )
    copy /y "requirements.txt" "%STAMP_FILE%" >nul
)
goto :deps_done

:do_update
echo [*] Upgrading dependencies ^(including yt-dlp^)...
"%VENV_PY%" -m pip install --upgrade -r "requirements.txt" --disable-pip-version-check
if errorlevel 1 (
    if exist "%STAMP_FILE%" (
        echo [WARN] Could not upgrade dependencies ^(offline?^). Continuing with installed packages...
    ) else (
        echo [ERROR] Failed to install dependencies.
        pause
        exit /b 1
    )
) else (
    copy /y "requirements.txt" "%STAMP_FILE%" >nul
)

:deps_done

:: Copy .env.example to .env if .env does not exist
if not exist ".env" (
    if exist ".env.example" (
        copy ".env.example" ".env" >nul
        if not errorlevel 1 (
            echo [*] Copied .env.example to .env.
        )
    )
)

echo [*] Starting Spodo...
echo.
"%VENV_PY%" "%~dp0main.py"%APP_ARGS%
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] Spodo stopped unexpectedly ^(exit code %EXIT_CODE%^).
    pause
    exit /b %EXIT_CODE%
)

endlocal
