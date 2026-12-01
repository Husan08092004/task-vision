@echo off
chcp 65001 >nul
rem Kompyuter yoqilganda Task Vision serveri o'zi ishga tushadigan qiladi
set "LNK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\TaskVision.lnk"
powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK); $s.TargetPath='%~dp0sayt.bat'; $s.WorkingDirectory='%~dp0'; $s.WindowStyle=7; $s.Save()"
if exist "%LNK%" (
  echo Tayyor: kompyuter yoqilganda Task Vision avtomatik ishga tushadi.
  echo O'chirish uchun avtostart_ochirish.bat faylini ishga tushiring.
) else (
  echo Xato: yorliq yaratilmadi.
)
pause
