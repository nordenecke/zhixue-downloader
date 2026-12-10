@echo off
cd /d "%~dp0.."
python probe\capture_launcher.py %*
pause
