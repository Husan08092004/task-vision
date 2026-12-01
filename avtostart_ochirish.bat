@echo off
chcp 65001 >nul
set "LNK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\TaskVision.lnk"
if exist "%LNK%" (
  del "%LNK%"
  echo Avtomatik ishga tushish o'chirildi.
) else (
  echo Avtomatik ishga tushish yoqilmagan edi.
)
pause
