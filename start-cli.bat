@echo off
setlocal
for %%I in ("%~dp0.") do set "HERE=%%~fI"
cd /d "%HERE%"
set "PYTHONPATH=%HERE%\vendor;%PYTHONPATH%"

rem prefer 3.13/3.12 (binary wheels are stable there); fall back to whatever py -3 gives
set "PY="
where py >nul 2>&1 && (
  py -3.13 -c "import sys" >nul 2>&1
  if not errorlevel 1 set "PY=py -3.13"
  if not defined PY (
    py -3.12 -c "import sys" >nul 2>&1
    if not errorlevel 1 set "PY=py -3.12"
  )
  if not defined PY set "PY=py -3"
)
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
rem very new Python (>=3.14) may not have ready binary wheels yet: warn, do not block
%PY% -c "import sys;v=sys.version_info;sys.exit(1 if (v[0]==3 and v[1]>=14) else 0)" >nul 2>&1
if not "%errorlevel%"=="0" (
  echo.
  echo [!] Detected Python 3.14+. Some binary deps have no wheel yet.
  echo     If requests / PyMuPDF fail later, install Python 3.12 or 3.13.
  echo.
)
rem self-heal: charset_normalizer's compiled ext can crash the interpreter (0xC0000005)
%PY% -c "import requests" >nul 2>&1
if "%errorlevel%"=="0" goto zx_deps_ok
if exist "%HERE%\vendor\charset_normalizer" (
  echo [!] requests failed to import; removing charset_normalizer compiled extension and retrying...
  del /q "%HERE%\vendor\charset_normalizer\*.pyd" 2>nul
  %PY% -c "import requests" >nul 2>&1
)
if "%errorlevel%"=="0" goto zx_deps_ok
echo.
echo [!] requests still fails: Python version likely incompatible with bundled deps.
echo     Install Python 3.12 or 3.13, or run install-deps.bat to reinstall deps.
echo.
:zx_deps_ok

if "%~1"=="" (
  %PY% "%HERE%\zhixue_downloader.py" --help
) else (
  %PY% "%HERE%\zhixue_downloader.py" %*
)
pause
