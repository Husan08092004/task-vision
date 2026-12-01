@echo off
chcp 65001 >nul
cd /d "%~dp0"

:menu
cls
echo ==========================================
echo             TASK VISION
echo ==========================================
echo.
echo  Qaysi kamera?
echo    1 - Kompyuter kamerasi
echo    2 - Telefon kamerasi (IP Webcam / DroidCam)
echo    9 - Kutubxonalarni o'rnatish (birinchi marta)
echo    0 - Chiqish
echo.
set /p CAM="Tanlang: "

if "%CAM%"=="0" exit /b
if "%CAM%"=="9" (
    pip install -r requirements.txt
    pause
    goto menu
)
if "%CAM%"=="1" set SRC=0
if "%CAM%"=="2" (
    echo.
    echo Telefondagi ilovada ko'rsatilgan manzilni yozing.
    echo Masalan: http://192.168.1.5:8080/video
    set /p SRC="Manzil: "
)
if not defined SRC goto menu

echo.
echo  Qaysi rejimda boshlaymiz? (keyin 1-5 tugmalari bilan almashtirsa bo'ladi)
echo    1 - Barcha obyektlar
echo    2 - Odam sanash (erkak / ayol)
echo    3 - Eshikdan kirdi / chiqdi
echo    4 - Xavfli zona
echo    5 - Yuz tanish (kim ekanini aniqlash)
echo.
set /p MODE="Tanlang [2]: "
if not defined MODE set MODE=2

python vision.py --source "%SRC%" --mode %MODE%

echo.
echo Excel hisobotlar "reports" papkasida.
start "" "%~dp0reports"
pause
set SRC=
set MODE=
goto menu
