@echo off
REM Bolt - works on any Windows PC after setup
REM Double-click or: Bolt.cmd
REM First run auto-runs setup.ps1 if .venv is missing.

cd /d "%~dp0"

if not exist "%~dp0.venv\Scripts\python.exe" (
  echo First run: setting up Bolt on this PC...
  echo.
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"
  if errorlevel 1 (
    echo.
    echo Setup failed. Install Python 3.10+ from python.org and re-run Bolt.cmd
    pause
    exit /b 1
  )
  echo.
)

if /I "%~1"=="doctor" (
  "%~dp0.venv\Scripts\python.exe" -m bolt doctor
  exit /b %ERRORLEVEL%
)

if /I "%~1"=="setup" (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"
  exit /b %ERRORLEVEL%
)

set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
"%~dp0.venv\Scripts\python.exe" -u -m bolt %*
