# FilmsIn production setup

## 1. Create the Supabase schema
Open Supabase Dashboard -> SQL Editor -> New query. Paste and run the complete contents of `supabase_schema.sql`.
The application uses a server-side PostgreSQL connection; do not put the database connection string in `web/config.js` or browser code.

## 2. Export the existing SQLite database
Before changing the Render database setting, use the bot's `/backup` command and download the SQLite file. Place it in the repository working copy as `data/kino.db` (or set `DB_PATH` to its actual path).
Keep an untouched copy of this backup.

## 3. Migrate the existing data (Windows PowerShell)
From the repository root:

```powershell
py -m pip install -r requirements.txt
$env:DATABASE_URL = "YOUR_SUPABASE_SESSION_POOLER_CONNECTION_STRING"
$env:DB_PATH = "data/kino.db"
py migrate_sqlite_to_supabase.py
```

Use the Session Pooler connection string from Supabase -> Connect. Keep it private. The migration script is repeatable: users, movies, channels, saved movies and watch history are upserted; it does not delete the SQLite source.

## 4. Configure Render
In Render -> kino-bot -> Environment, add/update:

- `DATABASE_URL`: same Supabase Session Pooler connection string
- `APP_SESSION_SECRET`: a newly generated random secret (at least 32 characters)
- `FRONTEND_ORIGINS`: `https://filmsin.vercel.app` (add the production custom domain too if it is actually connected)
- `TMDB_API_KEY`: the shorter TMDB API Key (v3 auth)

Do not share these values in chat or commit them to GitHub. The service automatically creates the schema on startup if it does not exist.

## 5. Telegram website sign-in
The website uses Telegram Login Widget, not an SMS/phone-number OTP form. The user first registers in the bot by selecting a language and sharing their own contact. On the website they then press the Telegram login widget and approve the Telegram identity prompt. This is the secure link between the existing bot profile and the browser session.

In @BotFather, configure the Login Widget domain to match the exact hostname currently serving the site (currently `filmsin.vercel.app`). If the website is later served from a custom domain, register that hostname too if Telegram allows it for the bot.

## 6. Video playback status
The website player currently supports a public direct MP4 URL saved as `video_url`. Telegram `file_id` values are not public video URLs and cannot be played directly in the browser. Cloudflare Stream is the next integration phase: it needs a Cloudflare account ID and Stream API token, then each existing Telegram-stored movie must be uploaded/migrated to Stream and its Stream UID saved against the movie. Cloudflare credentials have not been wired into this branch yet, so old Telegram-only movies will still be delivered by the bot until that phase is implemented.

## 7. Deployment gate
Do not merge/deploy to production until the SQLite backup has been migrated and `DATABASE_URL` is set in Render. Once those two steps are complete, merge PR #2 to `main`; Vercel and Render can then deploy from their connected main branch. Verify `https://kino-bot-htor.onrender.com/api/health` returns `{"status":"ok","service":"filmsin-catalog-api"}`.
