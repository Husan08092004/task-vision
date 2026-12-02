@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Task Vision kamera agenti
echo ==========================================
echo   TASK VISION - kamera agenti
echo ==========================================
echo.
if exist agent_sozlama.txt (
  for /f "usebackq tokens=1,2 delims==" %%a in ("agent_sozlama.txt") do set "%%a=%%b"
)
if not defined SERVER (
  echo Server manzilini kiriting. Masalan: http://192.168.1.10:8000
  set /p SERVER="Server: "
  echo Saytdagi "Kameralar" sahifasida berilgan agent kalitini kiriting.
  set /p KEY="Kalit: "
)
if not defined SERVER goto :eof
(echo SERVER=%SERVER%& echo KEY=%KEY%)> agent_sozlama.txt
echo.
echo Server: %SERVER%
echo Sozlamani o'zgartirish uchun agent_sozlama.txt faylini o'chiring.
echo.
:loop
python agent.py --server %SERVER% --key %KEY%
echo.
echo Agent to'xtadi. 15 soniyadan keyin qayta ishga tushadi (yopish uchun oynani yoping)...
timeout /t 15 >nul
goto loop
