# FilmsIn — Supabase PostgreSQL setup

1. Create a Supabase project.
2. Open **SQL Editor** and run \`supabase/schema.sql\`.
3. In Supabase → **Connect**, copy the PostgreSQL connection string for the **Session Pooler**. Prefer the pooler for Render if the direct host is not reachable over IPv4.
4. In Render → kino-bot → Environment, add:
   - \`DATABASE_URL\`: the full PostgreSQL connection string.
   - \`FRONTEND_ORIGINS\`: \`https://fillmsin.vercel.app,http://localhost:5500,http://127.0.0.1:5500\`
5. If the old SQLite database contains movies, download its backup and run:
   \`DATABASE_URL="your-connection-string" python migrate_sqlite_to_postgres.py path/to/kino.db\`
6. Deploy the Render service after DATABASE_URL is configured.

Keep the database password private; never paste it into chat or commit it to GitHub.
Telegram media remains in your Telegram storage channel. Supabase stores movie metadata and Telegram file IDs, not video files.
