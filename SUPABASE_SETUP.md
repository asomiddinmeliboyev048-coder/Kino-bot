# FilmsIn: Supabase va production sozlash

## 1. Supabase SQL kodini qayerdan olasiz?
Repository ichidagi `supabase_schema.sql` faylini oching:
https://github.com/asomiddinmeliboyev048-coder/Kino-bot/blob/feat/filmsin-monochrome-profiles/supabase_schema.sql

Supabase Dashboard -> loyihangiz -> SQL Editor -> New query:
1. Fayl ichidagi barcha SQL kodini nusxalang.
2. SQL Editor oynasiga joylang.
3. RUN tugmasini bosing.
Bu jadvallarni yaratadi: users, movies, channels, saved_movies, watch_history.

## 2. Hozirgi holatda eski SQLite migratsiyasi kerakmi?
Agar eski bazada saqlab qolish kerak bo'lgan faqat ikkita kino bo'lgan va ularni qayta bot orqali qo'shishingiz mumkin bo'lsa, SQLite backup importini o'tkazib yuborishingiz mumkin. SQL sxemani yaratgandan keyin Render'ni Supabase'ga ulaysiz, so'ng kinolarni bot admin paneli orqali qayta qo'shasiz.
Agar eski foydalanuvchilar/kinolar tarixini saqlash kerak bo'lsa, avval `/backup` bilan SQLite nusxasini oling va `migrate_sqlite_to_supabase.py` skriptidan foydalaning. Bu ixtiyoriy.

## 3. Render uchun DATABASE_URL qayerdan olinadi?
Supabase Dashboard -> Connect -> Session pooler -> URI.
Session pooler porti odatda 5432 bo'ladi. Supabase ko'rsatgan host va username'ni o'zgartirmang; `[YOUR-PASSWORD]` o'rniga database password'ni kiriting. Render'dagi doimiy backend uchun Session pooler IPv4 muhitida mos keladi. To'g'ridan-to'g'ri connection IPv6 talab qilishi mumkin.
Rasmiy qo'llanma: https://supabase.com/docs/guides/database/connecting-to-postgres

Render -> kino-bot -> Environment bo'limida:
- `DATABASE_URL` = Supabase Session pooler URI (API key emas, PostgreSQL connection string)
- `APP_SESSION_SECRET` = tasodifiy 48+ belgili maxfiy qiymat
- `FRONTEND_ORIGINS` = `https://filmsin.vercel.app`
- `TMDB_API_KEY` = TMDB saytidagi qisqaroq API Key (v3 auth), posterlarni avtomatik topish uchun

Windows PowerShell'da kuchli session secret yaratish:
```powershell
py -c "import secrets; print(secrets.token_urlsafe(48))"
```
Chiqqan qiymatni Render'ga joylang. Hech qachon GitHub'ga yozmang yoki chatga yubormang.

Supabase `anon/publishable key` yoki `service_role/secret key` bu backend ulanish uchun kerak emas. `DATABASE_URL` Render'da qoladi, brauzerga berilmaydi.

## 4. Telegram sayt login
Botda tilni tanlab, o'z telefon raqamingizni Contact tugmasi bilan yuborish — FilmsIn bot profilini ro'yxatdan o'tkazadi.
Saytda esa Telegram Login Widget orqali aynan shu Telegram akkaunt bilan avtorizatsiyadan o'tish kerak. Widget oynasida telefon raqam so'rashi mumkin; kod bot chatiga emas, Telegram'ning o'z login jarayoniga yuboriladi. Muvaffaqiyatli login bo'lgach widget saytga tasdiqlangan Telegram profil ma'lumotlarini qaytaradi.
@BotFather'da `/setdomain` orqali aynan `filmsin.vercel.app` domeni ulangan bo'lishi kerak. Saytning boshqa domeni bo'lsa, o'sha hostname'ni ham sozlang.
Rasmiy qo'llanma: https://core.telegram.org/widgets/login/

## 5. Posterlar
Agar filmda `poster_url` kiritilmagan bo'lsa, backend TMDB API orqali nomi va mavjud bo'lsa yiliga qarab poster izlaydi. Buning uchun Render'da `TMDB_API_KEY` bo'lishi kerak. Mos poster topilmasa, sayt neytral FilmsIn poster placeholder ko'rsatadi. Admin orqali poster URL'ni qo'lda ham kiritish mumkin.

## 6. Saytda videoni ijro etish
Sayt hozircha faqat to'g'ridan-to'g'ri ochiladigan MP4 `video_url` ni playerda ijro eta oladi. Telegram `file_id` brauzer uchun video URL emas. Cloudflare Stream integratsiyasi alohida bosqich: eski Telegram videolarini Stream'ga yuklab, har bir Stream UID'ni Supabase'da saqlash kerak bo'ladi. Bu branchda Stream API hali ulanmagan.

## 7. Deploy tartibi
1. SQL sxemani RUN qiling.
2. Render'da yuqoridagi environment qiymatlarini kiriting.
3. Render restart/redeploy bo'lgach `https://kino-bot-htor.onrender.com/api/health` tekshiring; javobda `status: ok` chiqishi kerak.
4. Keyin PR #3 ni tekshirib merge qilish va production deployni bajarish mumkin.
