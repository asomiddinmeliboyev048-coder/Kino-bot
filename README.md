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
- `STORAGE_CHANNEL_ID` — bot xabar yubora oladigan yopiq saqlash kanalining yoki superguruhining ID raqami (masalan: `-1001234567890`)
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

## FilmsIn.uz katalog API

Bot servisi endi FilmsIn.uz frontendiga katalog ma'lumotlarini JSON ko'rinishida bera oladi. Mavjud Telegram bot buyruqlari saqlangan; kino jadvaliga qo'shimcha metadata ustunlari xavfsiz tarzda avtomatik qo'shiladi.

### Ochiq API endpointlari

- `GET /api/health` — API holati.
- `GET /api/movies` — kino katalogi. Query parametrlari: `search`, `genre`, `featured=true`, `limit` (1–100), `offset`.
- `GET /api/movies/123` — bitta kino tafsilotlari.
- `GET /api/genres` — janrlar va kino soni.

API javobida Telegram `file_id` yoki bot tokeni berilmaydi. Har bir kino uchun `telegram_url` deep-link qaytariladi; u foydalanuvchini botga kerakli kino kodi bilan olib boradi.

### Admin metadata API

`PATCH /api/admin/movies/123` — kino tavsifi, janri, yili, davomiyligi, poster URL'i va featured holatini yangilaydi.

Header:
`Authorization: Bearer <ADMIN_API_KEY>`

JSON misoli:
```json
{
  "description": "Film haqida qisqacha ma'lumot",
  "genre": "Fantastika",
  "year": 2026,
  "duration": "2 soat 10 daqiqa",
  "poster_url": "https://example.com/poster.jpg",
  "is_featured": true
}
```

Render Environment Variables:
- `ADMIN_API_KEY` — uzun, tasodifiy maxfiy kalit.
- `FRONTEND_ORIGINS` — vergul bilan ajratilgan ruxsat etilgan frontend originlari. Masalan: `https://filmsin.uz,https://www.filmsin.uz`.

Lokal frontend uchun `http://localhost:5500` ham qo'shilgan.

### Muhim: video playback

Hozirgi bosqich katalogni saytga ulaydi va videoni Telegram bot orqali olish deep-linkini beradi. Telegram'dagi katta kino fayllarini brauzerda bevosita oqimli ko'rsatish alohida media-delivery yechimini talab qiladi; bot tokeni yoki `file_id` frontendga chiqarilmaydi. Telegram Bot API orqali oddiy fayl yuklab olish hajmi cheklovlari bor, shuning uchun bu endpointni hozircha video stream deb hisoblamang.

### Saqlash joyi

Mavjud bot konfiguratsiyasidagi `STORAGE_CHANNEL_ID` hozir yopiq Telegram kanalini kutadi. Saqlash guruhi ishlatilsa, uning chat ID'si va botning guruhdagi ruxsatlari alohida tekshirilishi kerak. Bu API qo'shilishi saqlash manzilini o'zgartirmaydi.


### Admin orqali kino ma'lumotlarini to'ldirish

Video, kod va nomdan keyin bot ketma-ket janr, tavsif, yil, davomiylik va poster URL so'raydi. Ixtiyoriy maydonni o'tkazib yuborish uchun `/skip` yuboring. Bu ma'lumotlar FilmsIn.uz katalog API'siga ham uzatiladi.
