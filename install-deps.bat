@echo off
setlocal
for %%I in ("%~dp0.") do set "HERE=%%~fI"
cd /d "%HERE%"
if not exist "%HERE%\zhixue_downloader.py" (
  echo [!] 这个目录里没有 zhixue_downloader.py，当前：%HERE%
  echo     请把整个 zip 解压到一个文件夹后再运行。
  dir /b "%HERE%" 2>nul
  pause
  exit /b 1
)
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
  echo [!] Python not found: https://www.python.org/downloads/windows/
  pause
  exit /b 1
)
echo Installing dependencies into vendor\ ...
echo.
%PY% -q -m pip install --no-deps --upgrade --disable-pip-version-check --target "%HERE%\vendor" -r "%HERE%\requirements.txt" -r "%HERE%\requirements-pdf.txt"
if errorlevel 1 goto fail
echo.
rem charset_normalizer's compiled extension (cp3xx .pyd) crashes on some Python builds (e.g. 3.14)
rem delete it so the package falls back to its pure-Python implementation
if exist "%HERE%\vendor\charset_normalizer" del /q "%HERE%\vendor\charset_normalizer\*.pyd" 2>nul

echo Verifying dependencies ...
%PY% -c "import requests, PIL.Image, tqdm, websocket; print('deps ok')"
if not "%errorlevel%"=="0" (
  echo [x] Dependency check FAILED. Copy the error above to the author.
  echo     Workaround: install Python 3.12 or 3.13, then run this file again.
  pause
  exit /b 1
)

echo OK - dependencies installed into vendor\
echo Now double-click start-gui.bat
pause
exit /b 0

:fail
echo.
echo [!] Install failed. If it is a network problem, try:
echo     %PY% -q -m pip install --no-deps --upgrade --target "%~dp0vendor" -r requirements.txt -r requirements-pdf.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
pause
exit /b 1
