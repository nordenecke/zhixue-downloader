@echo off
chcp 65001 >nul
setlocal
for %%I in ("%~dp0.") do set "HERE=%%~fI"
cd /d "%HERE%"
set "PYTHONPATH=%HERE%\vendor;%PYTHONPATH%"
if not exist "%HERE%\logs" mkdir "%HERE%\logs"
set "LOG=%HERE%\logs\diagnose.log"

set "PY="
where py >nul 2>&1 && set "PY=py -3"
if not defined PY (
  where python >nul 2>&1 && set "PY=python"
)
if not defined PY (
  echo [!] 没找到 Python
  pause
  exit /b 1
)

echo == 诊断开始 == > "%LOG%"
echo 目录: %HERE% >> "%LOG%"
echo 解释器: %PY% >> "%LOG%"

echo.
echo ---- 1 Python 能跑
%PY% -c "print('ok')" 2>&1
echo ---- rc=%errorlevel%
echo ---- 1 rc=%errorlevel% >> "%LOG%"

echo.
echo ---- 2 tkinter 能用
%PY% -c "import tkinter; tkinter.Tk().destroy(); print('tk ok')" 2>&1
echo ---- rc=%errorlevel%
echo ---- 2 rc=%errorlevel% >> "%LOG%"

echo.
echo ---- 3 requests
%PY% -c "import requests; print(requests.__version__)" 2>&1
echo ---- rc=%errorlevel%

echo.
echo ---- 4 Pillow
%PY% -c "import PIL, PIL.Image; print(PIL.__version__)" 2>&1
echo ---- rc=%errorlevel%

echo.
echo ---- 5 PyMuPDF
%PY% -c "import fitz; print('fitz ok')" 2>&1
echo ---- rc=%errorlevel%

echo.
echo ---- 6 tqdm / websocket
%PY% -c "import tqdm, websocket; print('ok')" 2>&1
echo ---- rc=%errorlevel%

echo.
echo ---- 7 zx 包
%PY% -c "import zx; print(zx.__version__)" 2>&1
echo ---- rc=%errorlevel%

echo.
echo ---- 8 主程序 --version
%PY% "%HERE%\zhixue_downloader.py" --version 2>&1
echo ---- rc=%errorlevel%

echo.
echo ---- 9 主程序 --doctor
%PY% "%HERE%\zhixue_downloader.py" --doctor 2>&1
echo ---- rc=%errorlevel%

echo.
echo == 诊断结束，日志：%LOG% ==
pause
