@echo off
setlocal
cd /d "%~dp0"
set "PYTHONPATH=%~dp0vendor;%PYTHONPATH%"
set "PY="
where py >nul 2>&1 && set "PY=py -3"
if not defined PY (
  where python >nul 2>&1 && set "PY=python"
)
if not defined PY (
  echo.
  echo [!] Python not found. Install Python 3.10+ first: https://www.python.org/downloads/windows/
  echo     Tick "Add python.exe to PATH" during setup, then double-click this file again.
  echo.
  pause
  exit /b 1
)
if "%~1"=="" (
  %PY% zhixue_downloader.py --help
) else (
  %PY% zhixue_downloader.py %*
)
pause
