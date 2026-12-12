@echo off
chcp 65001 >nul
setlocal
for %%I in ("%~dp0.") do set "HERE=%%~fI"
cd /d "%HERE%"
set "PYTHONPATH=%HERE%\vendor;%PYTHONPATH%"
if not exist "%HERE%\logs" mkdir "%HERE%\logs"
set "LOG=%HERE%\logs\launch-%RANDOM%.log"

if not exist "%HERE%\zhixue_downloader.py" (
  echo.
  echo [!] 这个目录里没有 zhixue_downloader.py：
  echo     当前目录：%HERE%
  echo     常见原因：只解压了一层 / 只拷了 start-gui.bat / 压缩包没解压直接双击。
  echo     把整个 zip 解压到一个文件夹，确认里面有：
  echo       zhixue_downloader.py   zx\   vendor\   start-gui.bat
  echo.
  dir /b "%HERE%" 2>nul
  echo.
  pause
  exit /b 1
)

set "PY="
where py >nul 2>&1 && set "PY=py -3"
if not defined PY (
  where python >nul 2>&1 && set "PY=python"
)
if not defined PY (
  echo.
  echo [!] 没找到 Python。先装 Python 3.10+：https://www.python.org/downloads/windows/
  echo     安装时勾选 "Add python.exe to PATH"，然后重新双击本文件。
  echo.
  pause
  exit /b 1
)

echo [1/2] 环境自检...（目录 %HERE%）
%PY% "%HERE%\zhixue_downloader.py" --doctor
if errorlevel 1 (
  echo.
  echo [!] 自检没通过，按上面提示处理后再双击本文件。
  echo     日志：%LOG%
  pause
  exit /b 1
)

echo.
echo [2/2] 启动界面...（如果窗口没出现，把 logs\gui.log 与 %LOG% 发给我）
%PY% "%HERE%\zhixue_downloader.py" --gui 1>"%LOG%" 2>&1
set "RC=%errorlevel%"
if not "%RC%"=="0" (
  echo.
  echo [!] 界面异常退出（代码 %RC%），最后 40 行日志：
  echo ------------------------------------------------
  powershell -NoProfile -Command "Get-Content -Path '%LOG%' -Tail 40" 2>nul
  echo ------------------------------------------------
  pause
  exit /b %RC%
)
for %%A in ("%LOG%") do set "SIZE=%%~zA"
if "%SIZE%"=="0" (
  echo.
  echo [!] 命令已返回但窗口没出现（这次没有任何输出）。
  echo     请把 %HERE%\logs\gui.log 与 %LOG% 发给我。
  pause
)
endlocal
