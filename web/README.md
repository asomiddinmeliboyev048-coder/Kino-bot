# FilmsIn.uz frontend

Bu katalog frontend bot repozitoriysidagi `web/` papkasida turadi.

## Lokal ishga tushirish

1. Bot API serverini ishga tushiring.
2. `config.js` ichidagi `apiBase` qiymatiga bot API manzilini yozing. Lokal bot uchun odatda `http://localhost:10000`.
3. `index.html` faylini VS Code Live Server orqali oching (odatda `http://127.0.0.1:5500`).
4. Render'dagi bot servisiga ulanganingizda `apiBase` ni Render servis URL'iga almashtiring va `FRONTEND_ORIGINS` ichiga frontend domenini qo'shing.

Misol:

```js
window.FILMSIN_CONFIG = {
  apiBase: "https://YOUR-RENDER-SERVICE.onrender.com",
  botUsername: "YOUR_BOT_USERNAME"
};
```

`apiBase` oxirida slash qo'ymang.

## Hozir ishlaydigan imkoniyatlar

- API'dan kino katalogini olish
- Kino nomi bo'yicha qidirish
- 3 xonali kod bilan kino tafsilotini ochish
- API'dan janrlar ro'yxatini olish va filtrlash
- Kino tafsilotlari oynasi
- Saqlangan kinolarni brauzer `localStorage`'ida saqlash
- Telegram bot deep-linki orqali tanlangan kinoni olish
- Mobil pastki navigatsiya va desktop yon panel

## Muhim

Bu bosqichda sayt videoni bevosita brauzerga oqimli uzatmaydi. "Telegram orqali ko'rish" tugmasi botga kino kodi bilan o'tkazadi. Katta videolar uchun alohida media streaming/storage yechimi keyingi bosqichda tanlanadi.

Admin API kaliti frontend `config.js` fayliga yozilmaydi. U faqat server tomonda `ADMIN_API_KEY` sifatida saqlanadi.
