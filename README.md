# Kino Bot

Aiogram 3 asosidagi Telegram kino katalog boti. Render Web Service va UptimeRobot uchun moslangan.

## Imkoniyatlar

- 3 xonali kod yoki kino nomi bo'yicha qidirish
- Eng ko'p ko'rilgan Top 10
- Majburiy kanal obunasini tekshirish
- Admin orqali video/fayl qo'shish va o'chirish
- Statistika va ommaviy xabar yuborish
- SQLite ma'lumotlar bazasi
- `/health` va `/` health endpointlari
- Render `PORT` muhit o'zgaruvchisiga moslashish

## Render sozlamalari

Repository'ni Render'ga ulang. `render.yaml` Blueprint sifatida ishlatilishi mumkin.

Environment variables:
- `BOT_TOKEN` — @BotFather bergan token
- `ADMIN_IDS` — admin Telegram ID'lari, vergul bilan ajratiladi (masalan: `123456789,987654321`)
- `STORAGE_CHANNEL_ID` — bot admin qilingan yopiq saqlash kanalining ID raqami (masalan: `-1001234567890`)
- `DB_PATH` — SQLite fayli manzili (default: `data/kino.db`)

Start command: `python bot.py`

Health check path: `/health`

Kinolar admin tomonidan yuborilganda bot ularni avtomatik ravishda `STORAGE_CHANNEL_ID` ko'rsatilgan yopiq kanalga nusxalaydi. Bot shu kanalda admin bo'lishi shart.

## SQLite ma'lumotlarini saqlash

Render Free Web Service fayl tizimi vaqtinchalik: restart yoki redeploy vaqtida lokal SQLite fayli yo'qolishi mumkin. Doimiy ma'lumotlar uchun:
1. Render'da pullik Web Service tanlang.
2. Persistent Disk qo'shing, mount path: `/var/data`.
3. `DB_PATH=/var/data/kino.db` qilib belgilang.

`render.yaml` hozir sinov uchun Free rejimida. UptimeRobot HTTP so'rovlari Free servisni 15 daqiqalik idle muddatidan oldin faol ushlab turishi mumkin, ammo bu kafolatlangan production uptime emas va lokal SQLite faylini doimiy saqlamaydi.

## UptimeRobot

1. Render deploy tugagach, servisning `https://<service-name>.onrender.com` manzilini oling.
2. UptimeRobot'da HTTP(s) monitor yarating.
3. URL sifatida `https://<service-name>.onrender.com/health` kiriting.
4. Monitoring intervalini 5 daqiqaga qo'ying.

Health endpoint JSON qaytaradi. UptimeRobot faqat web endpointni tekshiradi; Telegram polling jarayoni shu servis ichida ishlaydi.

## Lokal ishga tushirish

```bash
python -m venv .venv
# Windows:
.venv\\Scripts\\activate
# Linux/macOS:
source .venv/bin/activate

pip install -r requirements.txt
```

`.env` fayl yarating:

```env
BOT_TOKEN=telegram_bot_token
ADMIN_IDS=123456789
DB_PATH=data/kino.db
PORT=10000
```

Keyin:

```bash
python bot.py
```

## Admin buyruqlari

- `/addchannel @kanal` — ochiq kanalni ulash
- `/addchannel -1001234567890 https://t.me/+invite` — yopiq kanalni ulash
- `/backup` — bazani yuklab olish
- `/cancel` — joriy amalni bekor qilish
