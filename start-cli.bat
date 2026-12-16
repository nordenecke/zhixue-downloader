@echo off
setlocal
for %%I in ("%~dp0.") do set "HERE=%%~fI"
cd /d "%HERE%"
set "PYTHONPATH=%HERE%\vendor;%PYTHONPATH%"

rem choose a Python that can actually import bundled requests + Pillow
set "PY="
set "PY_REQ="
call :probe_py "py -3.13"
call :probe_py "py -3.12"
call :probe_py "py -3"
call :probe_py "python"
if not defined PY set "PY=%PY_REQ%"
if not defined PY (
  where py >nul 2>&1 && set "PY=py -3"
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
rem Pillow must match the Python ABI, otherwise image watermark/crop cleanup is skipped
%PY% -c "from PIL import Image" >nul 2>&1
if not "%errorlevel%"=="0" (
  echo.
  echo [!] This Python cannot load bundled Pillow (image cleanup will be skipped).
  echo     Install a matching Python or run install-deps.bat to reinstall deps.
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
exit /b 0

:probe_py
if defined PY goto :eof
if defined PY_REQ goto :eof
%~1 -c "import requests" >nul 2>&1
if errorlevel 1 goto :eof
set "PY_REQ=%~1"
%~1 -c "from PIL import Image" >nul 2>&1
if errorlevel 1 goto :eof
set "PY=%~1"
goto :eof
