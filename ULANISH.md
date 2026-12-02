# Ko'p kamera va boshqa joylarni ulash

Bu yo'riqnoma Task Vision'ni bir nechta joyga o'rnatadigan administrator uchun.
Unda serverni o'rnatish, har bir joyda agentni ishga tushirish va kameralarni qo'shish tushuntirilgan.

## Tuzilish

```
  1-joy (masalan, Chilonzor)          2-joy (masalan, Yunusobod)
  IP kameralar ─► agent.py            IP kameralar ─► agent.py
                    │                                    │
                    └──── internet: faqat raqamlar ──────┘
                                     ▼
                  server.py (markaziy server: baza va sayt)
                                     ▼
                  brauzer yoki telefon, istalgan joydan
```

- **Server** (`server.py`): ma'lumotlar bazasi va sayt. Bitta bo'ladi.
- **Agent** (`agent.py`): kameralar turgan har bir joydagi kompyuter. U o'sha joydagi kameralarni mahalliy tarmoq orqali o'qiydi va serverga faqat raqamlarni yuboradi. Bundan tashqari, har 30 soniyada bitta kichik kadr yuboradi. Video internet orqali yuborilmaydi.

## 1. Serverni o'rnatish

Server Windows yoki Linux kompyuterda ishlaydi. Faqat Python kerak.

```
git clone https://github.com/Husan08092004/task-vision.git
cd task-vision
pip install -r requirements.txt
python server.py --port 8000
```

Brauzerda `http://SERVER_IP:8000` ni oching va administratorni yarating.

Boshqa shahardagi agentlar ulana olishi uchun server internetdan ochiq bo'lishi kerak. Buning ikki yo'li bor:

- **Bulut server (VPS):** serverga domen ulang va https qo'ying (nginx + Let's Encrypt). Agentlarga `https://sizning-domen.uz` manzilini berasiz.
- **Ofisdagi kompyuter:** `cloudflared tunnel --url http://localhost:8000` buyrug'i https manzil beradi.

Hech qachon kameralarning o'zini routerda port ochib internetga chiqarmang.

## 2. Har bir joyda agentni ishga tushirish

1. Saytda **Kameralar → Agentlar → Yangi agent** ga o'ting, nom bering (masalan, "Chilonzor kompyuteri") va **Agent yaratish** ni bosing.
2. Chiqqan **kalitni** nusxalab oling. U faqat bir marta ko'rsatiladi.
3. Kameralar turgan joydagi kompyuterda:
   ```
   git clone https://github.com/Husan08092004/task-vision.git
   cd task-vision
   pip install -r requirements.txt
   python agent.py --server https://SERVER_MANZIL --key tva_XXXXXXXX
   ```
   Windows'da buning o'rniga `agent.bat` ni ochib, so'ralganda server manzili va kalitni kiritsangiz bo'ladi. Bu manzil va kalit `agent_sozlama.txt` faylida saqlanadi. Agent to'xtab qolsa, `agent.bat` uni o'zi qayta ishga tushiradi.
4. Kompyuter yoqilganda agent o'zi ishga tushishi uchun `agent.bat` ning yorlig'ini Startup papkasiga qo'ying (`Win+R` → `shell:startup`).

Agent kompyuterida NVIDIA videokarta bo'lsa, ishga tushirishda `--device 0` qo'shing.

## 3. Kameralarni qo'shish

Saytda **Kameralar → Kamera qo'shish** ni bosing va quyidagilarni to'ldiring:

- **Nomi va joyi:** masalan, "Kirish eshigi", "Chilonzor".
- **Manzili:** RTSP manzil yoki USB kamera raqami (`0`, `1`).
- **Agent:** shu kamera turgan joydagi agent.
- **Kadr/soniya:** odam sanash uchun 2–5 yetarli.

Saqlagach, agent bir daqiqa ichida yangi kamerani o'zi oladi. Kamera kadri paydo bo'lgandan keyin **Sozlash** tugmasi orqali kadr ustida quyidagilarni belgilaysiz:

- **zonalar:** to'rtburchak torting va zonaga nom bering. "Xavfli" belgisi qo'yilgan zonaga kirilganda signal chalinadi;
- **kirdi/chiqdi chizig'i:** "Chiziq qo'yish" rejimida kadr ustiga bosing.

### RTSP manzil namunalari

Tahlil uchun kamera **kichik oqimini** (substream) ishlatish yetarli. U tezroq ishlaydi va tarmoqni kam yuklaydi.

| Brend | Manzil |
|---|---|
| Hikvision | `rtsp://LOGIN:PAROL@IP:554/Streams/Channels/102` (`101` = asosiy oqim, `102` = kichik oqim; 2-kanal uchun `202`) |
| Dahua | `rtsp://LOGIN:PAROL@IP:554/cam/realmonitor?channel=1&subtype=1` |
| Boshqa brendlar | Kamera qo'llanmasida yoki registrator (NVR) sozlamalarida "RTSP" bo'limiga qarang |

Manzilni avval VLC dasturida tekshirib ko'ring: **Media → Tarmoq oqimini ochish**.

## 4. Qancha kamera tortadi (taxminan)

| Agent kompyuteri | Kadr/soniya = 3 bo'lganda |
|---|---|
| Oddiy ofis kompyuteri (Core i5, videokartasiz) | 4–8 kamera |
| Kuchli protsessor (Core i7/i9, Ryzen 7) | 10–16 kamera |
| NVIDIA videokarta (masalan, RTX 3060) | 30+ kamera |

Kamera ko'p bo'lsa, bir nechta agent kompyuterni ishlating. Ularning hammasi bitta serverga yozadi.
"Agentlar" jadvalidagi **Tezlik** ustuni haqiqiy ko'rsatkichni beradi. U kameralar soni × kadr/soniyaga yaqin bo'lsa, kompyuter yetarli.

## 5. Muammolar

| Belgi | Nima qilish kerak |
|---|---|
| Kamera "Uzilgan", izohda "ulanib bo'lmadi" | Manzil, login va parolni VLC'da tekshiring. Agent kompyuteri kamera bilan bitta tarmoqda bo'lishi kerak |
| Agent "Oflayn" | Agent oynasi ochiqmi va internet bormi, tekshiring. Server manzili to'g'ri bo'lishi kerak |
| Server agent kalitini qabul qilmadi (401) | Agent saytdan o'chirilgan yoki kalit noto'g'ri. Yangi agent yarating |
| Tezlik juda past | Kadr/soniyani kamaytiring yoki kameralarni ikkinchi agentga bo'ling |

Kamera yoki agent uzilganda Telegram xabari kelishi uchun **Sozlamalar → Server sozlamalari → Server Telegram** bo'limiga bot tokeni va chat ID ni kiriting.
