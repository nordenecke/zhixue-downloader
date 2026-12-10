@echo off
chcp 65001 >nul
cd /d D:\workspace\zhixue-downloader
set TMP=D:\workspace\zhixue-downloader\out\.tmp
set TEMP=%TMP%
mode con: cols=110 lines=28
echo ^> python zhixue_downloader.py status
python zhixue_downloader.py status
echo.
echo ^> python zhixue_downloader.py papers --grade 高三 --limit 3
python zhixue_downloader.py papers --grade 高三 --limit 3
echo.
echo [提示] 更多子命令：exams / papers / errors / export-exam / export-papers / export-errors / library
