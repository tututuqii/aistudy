@echo off
chcp 65001 >nul
rem ============================================================
rem  AI Study Companion - run backend test suite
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

echo [INFO] Running pytest in %CD% ...
echo.

"%VENV_PY%" -m pytest -v
set "RC=%ERRORLEVEL%"

echo.
if "%RC%"=="0" (
  echo [OK] All tests passed.
) else (
  echo [FAIL] pytest exited with code %RC%.
)
echo.
pause
exit /b %RC%
