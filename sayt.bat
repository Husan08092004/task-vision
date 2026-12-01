@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Task Vision server
echo ==========================================
echo   TASK VISION - server va sayt
echo ==========================================
echo.
echo Brauzerda ochiladi: http://localhost:8000
echo Saytni yopish uchun shu oynani yoping.
echo.
start "" http://localhost:8000
python server.py
pause
