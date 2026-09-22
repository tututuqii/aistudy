@echo off
chcp 65001 >nul
rem ============================================================
rem  AI Study Companion - create/repair venv, install dependencies
rem  NOTE: ASCII only. Chinese text inside .bat files can be
rem        garbled by the console code page. Keep this file CRLF.
rem ============================================================
setlocal enabledelayedexpansion
cd /d "%~dp0"

set "VENV_DIR=%~dp0.venv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"
set "VENV_SP=%VENV_DIR%\Lib\site-packages"
set "REQ=%~dp0backend\requirements.txt"

rem ---------- 1. make sure we have a usable virtual environment ----------
set "NEED_VENV=1"
if exist "%VENV_PY%" if exist "%VENV_SP%" set "NEED_VENV=0"

if "%NEED_VENV%"=="1" (
  if exist "%VENV_DIR%" (
    echo [WARN] Existing .venv is missing or incomplete. Rebuilding it...
  ) else (
    echo [INFO] Virtual environment not found. Creating one...
  )

  set "BOOTSTRAP="
  if defined AISTUDY_PYTHON set "BOOTSTRAP=%AISTUDY_PYTHON%"
  if not defined BOOTSTRAP for /f "delims=" %%i in ('where py 2^>nul') do if not defined BOOTSTRAP set "BOOTSTRAP=%%i"
  if not defined BOOTSTRAP for /f "delims=" %%i in ('where python 2^>nul') do if not defined BOOTSTRAP set "BOOTSTRAP=%%i"
  if not defined BOOTSTRAP if exist "%USERPROFILE%\.workbuddy\binaries\python\versions\3.13.12\python.exe" set "BOOTSTRAP=%USERPROFILE%\.workbuddy\binaries\python\versions\3.13.12\python.exe"

  if not defined BOOTSTRAP (
    echo.
    echo [ERROR] No Python interpreter found on this machine.
    echo.
    echo   Install Python 3.11+ from https://www.python.org/downloads/
    echo   and TICK "Add python.exe to PATH" during setup.
    echo.
    echo   Or point this script at an existing interpreter:
    echo     set AISTUDY_PYTHON=C:\path\to\python.exe
    echo     setup-env.bat
    echo.
    pause
    exit /b 1
  )

  echo [INFO] Using interpreter: %BOOTSTRAP%
  "%BOOTSTRAP%" -m venv --clear "%VENV_DIR%"
  if errorlevel 1 (
    echo [ERROR] Failed to create the virtual environment.
    pause
    exit /b 1
  )
)

rem ---------- 2. install dependencies -----------------------------------
echo [INFO] Installing dependencies from backend\requirements.txt ...
echo [INFO] This may take a few minutes on a slow network.
"%VENV_PY%" -m pip install --disable-pip-version-check --timeout 60 --retries 10 -r "%REQ%"
if errorlevel 1 (
  echo.
  echo [ERROR] Dependency installation failed.
  echo         Check your network / proxy, then run setup-env.bat again.
  pause
  exit /b 1
)

rem ---------- 3. create backend\.env if absent --------------------------
if not exist "%~dp0backend\.env" (
  echo [INFO] Creating backend\.env from .env.example
  copy /y "%~dp0.env.example" "%~dp0backend\.env" >nul
)

echo.
echo [OK] Environment is ready.
echo      Start backend : start-backend.bat  -^> http://127.0.0.1:8000
echo      Start frontend: start-frontend.bat -^> http://127.0.0.1:5500
echo      Run tests     : run-tests.bat
echo.
pause
