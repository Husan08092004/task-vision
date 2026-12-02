# Task Vision

Kompyuter yoki telefon kamerasi orqali odamlarni sanash va do'kon tahlili.

Barcha tahlil shu kompyuterning o'zida bajariladi. Video hech qayerga yuborilmaydi.

## Uch qism

### 1. Veb-panel (`telefon/` va `server.py`)
Brauzerda ishlaydigan boshqaruv paneli:

- **Odamlarni aniqlash:** tana yoki yuz bo'yicha sanash, jins va yosh, yuz tanish, kayfiyat.
- **Kirdi / chiqdi:** chiziqdan o'tganlarni sanash.
- **Xavfli zona:** zonaga kirilganda signal.
- **Do'kon tahlili:** zonalar, issiqlik xaritasi, navbat, mijoz yo'li.
- **Tarix:** kunlar bo'yicha natijalar va prognoz.
- **Xodimlar davomati.**
- **Savdo va konversiya:** qo'lda kiritish, CSV/Excel yoki kassa API orqali.
- **Filiallar:** do'konlarni solishtirish.
- **Hisobotlar:** Excel, PDF va Claude orqali AI tahlil.
- **Telegram xabarnomalari.**
- **Server imkoniyatlari:** login va rollar, zaxira nusxa.
- **Interfeys:** 3 til (o'zbek, rus, ingliz), tun rejimi.

Ishga tushirish:

```
pip install -r requirements.txt
python server.py
```

Keyin brauzerda http://localhost:8000 ni oching. Birinchi kirishda administrator yaratiladi.
Windows'da buning o'rniga `sayt.bat` faylini ikki marta bosish yetarli.

### 2. Kamera agenti (`agent.py`): ko'p kamera va boshqa joylar
Kameralar turgan har bir joydagi kompyuterda ishlaydi:

- ko'p IP (RTSP) va USB kameralarni bir vaqtda tahlil qiladi;
- odamlar soni, kirdi/chiqdi, zonalar, xavfli zona va transportni hisoblaydi;
- natijani markaziy serverga yuboradi.

Kameralar saytdagi **Kameralar** sahifasida qo'shiladi va sozlanadi.

```
python agent.py --server http://SERVER_IP:8000 --key tva_XXXX
```

To'liq yo'riqnoma: [ULANISH.md](ULANISH.md)

### 3. Python dasturi (`vision.py`)
OpenCV oynasida ishlaydigan dastur. U YOLO modeli bilan odamlarni aniqlaydi va quyidagilarni qiladi:

- odam sanash;
- kirdi/chiqdi;
- xavfli zona;
- yuz tanish va jinsni aniqlash;
- natijalarni Excelga yozish.

```
python vision.py --mode 2
```

Windows'da buning o'rniga `ishga_tushirish.bat` faylidagi menyudan foydalansa ham bo'ladi.

## Modellar
- **Veb-panel** brauzerda ishlaydigan modellardan foydalanadi: [face-api](https://github.com/vladmandic/face-api) (MIT) va COCO-SSD (Apache 2.0). Ular `telefon/model/` papkasida turadi. Fayl kengaytmasi `.wasm`, lekin ichida modelning og'irliklari saqlanadi.
- **Python dasturi** uchun YOLOv8, OpenCV YuNet/SFace va jins modeli birinchi ishga tushishda avtomatik yuklab olinadi.

## Maxfiylik
Yuz tanish va jinsni aniqlash shaxsiy ma'lumotlarni qayta ishlash hisoblanadi:

- kamera o'rnatilgan joyda "Videokuzatuv olib borilmoqda" e'loni bo'lishi kerak;
- yuz bazasiga faqat roziligini olgan odamlarni kiriting.

Yuz rasmlari, kamera rasmlari, hisobotlar va ma'lumotlar bazasi bu repozitoriyga kiritilmaydi (`.gitignore`).
