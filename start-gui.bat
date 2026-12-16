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
  echo [错误] 解压不完整，缺少这些文件/目录：
  echo      %MISSING%
  echo.
  echo     当前目录：%HERE%
  echo     压缩包里本来都有，缺了通常是解压被中断（安全软件拦截/解压工具报错）。
  echo     请退出安全软件或换 7-Zip，重新把整个 zip 完整解压到一个空文件夹。
  echo.
  dir /b "%HERE%" 2>nul
  echo.
  pause
  exit /b 1
)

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
  echo [!] 没找到 Python。先装 Python 3.10+：https://www.python.org/downloads/windows/
  echo     安装时勾选 "Add python.exe to PATH"，然后重新双击本文件。
  echo.
  pause
  exit /b 1
)

rem Pillow must match the Python ABI, otherwise image watermark/crop cleanup is skipped
%PY% -c "from PIL import Image" >nul 2>&1
if not "%errorlevel%"=="0" (
  echo.
  echo [!] 当前 Python 无法加载 vendor 中的 Pillow（图片去水印裁剪会失效）。
  echo     请安装与 vendor 依赖匹配的 Python，或运行 install-deps.bat 重装依赖。
  echo.
)

rem self-heal: charset_normalizer's compiled ext can crash the interpreter (0xC0000005)
%PY% -c "import requests" >nul 2>&1
if not "!errorlevel!"=="0" (
  if exist "%HERE%\vendor\charset_normalizer" (
    echo [!] requests 导入失败，尝试删除 charset_normalizer 的编译扩展并重试...
    del /q "%HERE%\vendor\charset_normalizer\*.pyd" 2>nul
    %PY% -c "import requests" >nul 2>&1
  )
)
if not "!errorlevel!"=="0" (
  echo.
  echo [!] requests 仍然导入失败：多半是 Python 版本与依赖不匹配。
  echo     建议装 Python 3.12 或 3.13，或先运行 install-deps.bat 重装依赖。
  echo.
)

echo [1/2] 环境自检...（目录 %HERE%）
%PY% "%HERE%\zhixue_downloader.py" --doctor
if not "%errorlevel%"=="0" (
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
  if "%RC%"=="-1073741819" (
    echo [!] Python 解释器直接崩溃（0xC0000005 访问违例），连日志都没写出来。
    echo     先分开验证是不是 Python 本身的问题：
    echo        %PY% -c "print('ok')"
    echo        %PY% -c "import tkinter; tkinter.Tk().destroy(); print('tk ok')"
    echo     两条都崩 = 这个 Python 装坏了 / 被安全软件拦，重装 python.org 3.12 或 3.13 再试；
    echo     只有第二条崩 = Tk 组件有问题，同样建议换 3.12/3.13。
    echo.
  )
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
goto :eof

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
