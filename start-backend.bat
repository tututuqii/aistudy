@echo off
chcp 65001 >nul
rem ============================================================
rem  AI Study Companion - start backend (FastAPI / uvicorn)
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

cd /d "%~dp0backend"
if not exist ".env" (
  echo [INFO] backend\.env not found, creating it from ..\.env.example
  copy /y "..\.env.example" ".env" >nul
)

echo ============================================================
echo  Frontend : http://127.0.0.1:8000/     (open this in browser)
echo  Backend  : http://127.0.0.1:8000
echo  Health   : http://127.0.0.1:8000/api/health
echo  API docs : http://127.0.0.1:8000/docs
echo  Press Ctrl+C to stop.
echo ============================================================
echo.

"%VENV_PY%" -m app.main
if errorlevel 1 (
  echo.
  echo [ERROR] Backend exited with an error. See the messages above.
  pause
)
