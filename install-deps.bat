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
set "PY="
where py >nul 2>&1 && set "PY=py -3"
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
