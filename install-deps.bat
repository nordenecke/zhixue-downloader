@echo off
setlocal
cd /d "%~dp0"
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
%PY% -q -m pip install --no-deps --upgrade --disable-pip-version-check --target "%~dp0vendor" -r requirements.txt -r requirements-pdf.txt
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
