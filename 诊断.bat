@echo off
chcp 65001 >nul
setlocal
for %%I in ("%~dp0.") do set "HERE=%%~fI"
cd /d "%HERE%"
set "PYTHONPATH=%HERE%\vendor;%PYTHONPATH%"
set "PYTHONIOENCODING=utf-8"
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

call :run > "%LOG%" 2>&1 < nul

echo 诊断完成，下面是完整结果（已存到 %LOG%）：
echo ==========================================================
type "%LOG%"
echo ==========================================================
echo 把这段文字（或 logs\diagnose.log）发给我即可。
pause
exit /b 0

:run
echo == 诊断开始 %DATE% %TIME% ==
echo 目录: %HERE%
echo 解释器: %PY%
echo.

echo ---- 1/9 Python 能跑
%PY% -c "print('ok')"
echo ---- rc=%errorlevel%
echo.

echo ---- 2/9 tkinter 能用
%PY% -c "import tkinter; tkinter.Tk().destroy(); print('tk ok')"
echo ---- rc=%errorlevel%
echo.

echo ---- 3/9 requests
%PY% -c "import requests; print('requests', requests.__version__)"
echo ---- rc=%errorlevel%
echo.

echo ---- 4/9 Pillow
%PY% -c "import PIL, PIL.Image; print('Pillow', PIL.__version__)"
echo ---- rc=%errorlevel%
echo.

echo ---- 5/9 PyMuPDF
%PY% -c "import fitz; print('PyMuPDF ok')"
echo ---- rc=%errorlevel%
echo.

echo ---- 6/9 tqdm + websocket
%PY% -c "import tqdm, websocket; print('tqdm/websocket ok')"
echo ---- rc=%errorlevel%
echo.

echo ---- 7/9 zx 包
%PY% -c "import zx; print('zx', zx.__version__)"
echo ---- rc=%errorlevel%
echo.

echo ---- 8/9 主程序 --version
%PY% "%HERE%\zhixue_downloader.py" --version
echo ---- rc=%errorlevel%
echo.

echo ---- 9/9 主程序 --doctor
%PY% "%HERE%\zhixue_downloader.py" --doctor
echo ---- rc=%errorlevel%
echo.
echo == 诊断结束 ==
exit /b 0
