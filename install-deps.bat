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
echo Installing dependencies into vendor\ (first run takes 1-2 minutes)...
%PY% -m pip install -r requirements.txt -r requirements-pdf.txt --target "%~dp0vendor" --upgrade --disable-pip-version-check
if errorlevel 1 (
  echo.
  echo [!] Install failed. Try a mirror:
  echo     %PY% -m pip install -r requirements.txt -r requirements-pdf.txt --target "%~dp0vendor" -i https://pypi.tuna.tsinghua.edu.cn/simple
  pause
  exit /b 1
)
echo.
echo Done. Now double-click start-gui.bat
pause
