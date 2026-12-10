@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion

rem ============================================================
rem  智学网 App 日志抓取（adb logcat，不走代理、不装证书）
rem  用法：先开手机 USB 调试并插上数据线，然后双击本文件
rem ============================================================

set "PKG=com.iflytek.elpmobile.smartlearning"
set "ADB=%~dp0..\tools\platform-tools\adb.exe"
if not exist "%ADB%" set "ADB=adb"

echo.
echo ============================================================
echo   智学网 App 日志抓取（adb logcat）
echo ============================================================
echo.

"%ADB%" version >nul 2>&1
if errorlevel 1 (
    echo [x] 找不到 adb。请确认 tools\platform-tools\adb.exe 存在，或把 adb 加进 PATH。
    pause
    exit /b 1
)

echo [1/3] 检查设备...
"%ADB%" devices
echo.
echo     上面列表里要有一行 “xxxx  device” 才算连上。
echo     如果显示 “unauthorized”：看手机屏幕，点「允许 USB 调试」。
echo     如果列表为空：换数据线/换 USB 口，或在手机通知栏把 USB 用途改成「传输文件」。
echo.
pause

for /f "skip=1 tokens=1,2" %%a in ('"%ADB%" devices') do (
    if "%%b"=="device" set "SERIAL=%%a"
)
if not defined SERIAL (
    echo [x] 没有检测到已授权的设备，退出。
    pause
    exit /b 1
)
echo [2/3] 设备：!SERIAL!

echo.
echo [3/3] 开始抓日志（不要关这个窗口）
echo.
echo     现在去手机上操作：
echo       1. 打开智学网 App（先确认能正常登录，不要开 Wi-Fi 代理）
echo       2. 进「试卷库」，年级/学科/年份/地区 各点一次
echo       3. 往下翻两页，点开一份试卷
echo       4. 回到这个窗口按 Ctrl+C 结束
echo.

set "TS=%DATE:~0,4%%DATE:~5,2%%DATE:~8,2%-%TIME:~0,2%%TIME:~3,2%%TIME:~6,2%"
set "TS=%TS: =0%"
set "OUT=%~dp0logcat_%TS%.txt"

rem 同时抓：App 自身的 Network/LoginType 日志 + 所有带 http 的行
"%ADB%" -s !SERIAL! logcat -v time > "%OUT%"

echo.
echo 已保存：%OUT%
echo 下一步：把该文件发给助手，或运行
echo     python probe\log_extract.py "%OUT%"
echo 提取其中所有接口地址。
pause
