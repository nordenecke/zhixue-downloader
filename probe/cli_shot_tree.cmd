@echo off
chcp 65001 >nul
cd /d D:\workspace\zhixue-downloader
mode con: cols=100 lines=24
echo ^> tree /a out\i1md4
%SystemRoot%\System32\tree.com /a out\i1md4
