@echo off
chcp 65001 >nul
rem ============================================================
rem  AI Study Companion - start frontend static server
rem ============================================================
setlocal
cd /d "%~dp0"

set "VENV_PY=%~dp0.venv\Scripts\python.exe"

if not exist "%VENV_PY%" (
  echo [ERROR] Virtual environment not found:
  echo         %VENV_PY%
  echo.
  echo         Run setup-env.bat first.
  echo.
  pause
  exit /b 1
)

cd /d "%~dp0frontend"

echo ============================================================
echo  Frontend : http://127.0.0.1:5500
echo  Optional : start-backend.bat already serves the page at
echo             http://127.0.0.1:8000/  (same-origin, no CORS)
echo  Press Ctrl+C to stop.
echo ============================================================
echo.

"%VENV_PY%" -m http.server 5500 --bind 127.0.0.1
if errorlevel 1 (
  echo.
  echo [ERROR] Frontend server exited with an error.
  echo         Port 5500 may already be in use.
  pause
)
