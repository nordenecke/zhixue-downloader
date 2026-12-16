@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul
for %%I in ("%~dp0.") do set "HERE=%%~fI"
cd /d "%HERE%"
set "PYTHONPATH=%HERE%\vendor;%PYTHONPATH%"

if not exist "%HERE%\logs" mkdir "%HERE%\logs"
set "LOG=%HERE%\logs\launch-%RANDOM%.log"

set "MISSING="
for %%F in ("zhixue_downloader.py" "zx\gui.py" "zx\report.py" "vendor\requests\__init__.py" "start-cli.bat") do (
  if not exist "%HERE%\%%~F" set "MISSING=!MISSING! %%~F"
)
if defined MISSING (
  echo.
  echo [ERROR] Archive is missing required files/folders:
  echo      %MISSING%
  echo.
  echo     Current folder: %HERE%
  echo     Usually the archive was not fully extracted. Extract all files with 7-Zip or
  echo     re-extract the zip into a folder without Chinese characters and try again.
  echo.
  dir /b "%HERE%" 2>nul
  echo.
  pause
  exit /b 1
)

rem Pick a Python that can import both bundled requests and bundled Pillow.
rem Prefer the newest installed interpreter; keep the first requests-capable one as fallback.
set "PY="
set "PY_REQ="
call :probe_py "py -3.14"
call :probe_py "py -3.13"
call :probe_py "py -3.12"
call :probe_py "py -3.11"
call :probe_py "py -3.10"
call :probe_py "py -3"
call :probe_py "python"
call :probe_py "python3"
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

%PY% -c "from PIL import Image" >nul 2>&1
if errorlevel 1 call :warn_pillow

rem self-heal: charset_normalizer's compiled ext can crash the interpreter (0xC0000005)
%PY% -c "import requests" >nul 2>&1
if "!errorlevel!"=="0" goto zx_deps_ok
if exist "%HERE%\vendor\charset_normalizer" (
  echo [!] requests import failed, removing charset_normalizer compiled extension and retrying...
  del /q "%HERE%\vendor\charset_normalizer\*.pyd" 2>nul
  %PY% -c "import requests" >nul 2>&1
)
if "!errorlevel!"=="0" goto zx_deps_ok
echo.
echo [!] requests still fails. Python version is probably incompatible with bundled deps.
echo     Install a matching Python or run install-deps.bat to reinstall dependencies.
echo.
:zx_deps_ok

echo [1/2] Environment check... (folder %HERE%)
%PY% "%HERE%\zhixue_downloader.py" --doctor
if not "%errorlevel%"=="0" (
  echo.
  echo [!] Environment check failed. Fix the problem above, then double-click this file again.
  echo     Log: %LOG%
  pause
  exit /b 1
)

echo.
echo [2/2] Starting GUI... (logs: logs\gui.log and %LOG%)
%PY% "%HERE%\zhixue_downloader.py" --gui 1>"%LOG%" 2>&1
set "RC=%errorlevel%"
if not "%RC%"=="0" (
  echo.
  if "%RC%"=="-1073741819" (
    echo [!] Python crashed with 0xC0000005 access violation before writing logs.
    echo     Test whether this Python itself is broken:
    echo        %PY% -c "print('ok')"
    echo        %PY% -c "import tkinter; tkinter.Tk().destroy(); print('tk ok')"
    echo     If the first fails: Python install is broken; install python.org 3.12/3.13/3.14 again.
    echo     If only the second fails: Tk or display issue; try another Python version.
    echo.
  )
  echo [!] Program exited with code %RC%. Last 40 log lines:
  echo ------------------------------------------------
  powershell -NoProfile -Command "Get-Content -Path '%LOG%' -Tail 40" 2>nul
  echo ------------------------------------------------
  pause
  exit /b %RC%
)
for %%A in ("%LOG%") do set "SIZE=%%~zA"
if "%SIZE%"=="0" (
  echo.
  echo [!] Program exited quickly without any output.
  echo     Check %HERE%\logs\gui.log or %LOG%.
  pause
)
endlocal
goto :eof

:probe_py
if defined PY goto :eof
%~1 -c "import requests" >nul 2>&1
if errorlevel 1 goto :eof
if not defined PY_REQ set "PY_REQ=%~1"
%~1 -c "from PIL import Image" >nul 2>&1
if errorlevel 1 goto :eof
set "PY=%~1"
goto :eof

:warn_pillow
echo.
echo [!] This Python cannot load bundled Pillow; image watermark/crop cleanup will be skipped.
echo     Install a matching Python or run install-deps.bat to reinstall dependencies.
echo.
goto :eof
