@echo off
chcp 65001 >nul
cd /d D:\workspace\zhixue-downloader
set TMP=D:\workspace\zhixue-downloader\out\.tmp
set TEMP=%TMP%
mode con: cols=118 lines=30
echo ^> python zhixue_downloader.py papers --subject 数学 --limit 4 --json ^| ...
echo.
python zhixue_downloader.py papers --subject 数学 --limit 4 --json > out\demo_papers.json 2>nul
powershell -NoProfile -Command "$j = Get-Content out\demo_papers.json -Raw | ConvertFrom-Json; $j | Select-Object paperName,subjectName,userScore,standardScore | Format-Table -AutoSize"
echo ^# 上一步 = PowerShell 过滤 JSON 后再交给导出子命令
echo.
echo ^> zhixue-cli.exe papers --subject 数学 --limit 4 --json ^| zhixue-cli.exe export-papers --ids-from - --formats md --root out\demo
echo ^(管道用法示意，实际会下载图片与 md^)
