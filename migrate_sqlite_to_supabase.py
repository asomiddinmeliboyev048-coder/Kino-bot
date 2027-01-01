"""One-time, repeatable SQLite -> Supabase PostgreSQL data migration.

Run after creating tables with supabase_schema.sql:
  DATABASE_URL='postgresql://...' python migrate_sqlite_to_supabase.py
Optional: DB_PATH=data/kino.db
"""
import asyncio
import os
import sqlite3
from pathlib import Path

import asyncpg

TABLES = {
    "users": ["id","name","joined","active","language","phone","username","first_name","last_name","photo_file_id","photo_url","registered"],
    "movies": ["code","file_id","kind","title","norm","views","description","genre","year","duration","poster_url","is_featured","video_url"],
    "channels": ["chat_id","title","url"],
    "saved_movies": ["user_id","movie_code","created_at"],
    "watch_history": ["id","user_id","movie_code","watched_at"],
}

async def main():
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        raise SystemExit("DATABASE_URL is required")
    source = Path(os.getenv("DB_PATH", "data/kino.db"))
    if not source.exists():
        raise SystemExit(f"SQLite database not found: {source}")
    sqlite = sqlite3.connect(source)
    sqlite.row_factory = sqlite3.Row
    pg = await asyncpg.connect(url, ssl="require")
    try:
        for table, columns in TABLES.items():
            exists = sqlite.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
            if not exists:
                print(f"{table}: skipped (not present in source)")
                continue
            present = {row["name"] for row in sqlite.execute(f"PRAGMA table_info({table})")}
            selected = [column for column in columns if column in present]
            rows = sqlite.execute(f"SELECT {', '.join(selected)} FROM {table}").fetchall()
            if not rows:
                print(f"{table}: 0 rows")
                continue
            placeholders = ", ".join(f"${i}" for i in range(1, len(selected)+1))
            keys = "id" if table == "users" else ("code" if table == "movies" else ("chat_id" if table == "channels" else None))
            conflict = f" ON CONFLICT ({keys}) DO UPDATE SET " + ", ".join(f"{c}=EXCLUDED.{c}" for c in selected if c != keys) if keys else " ON CONFLICT DO NOTHING"
            query = f"INSERT INTO public.{table} ({', '.join(selected)}) VALUES ({placeholders}){conflict}"
            await pg.executemany(query, [tuple(row[c] for c in selected) for row in rows])
            print(f"{table}: migrated {len(rows)} rows")
        await pg.execute("select setval(pg_get_serial_sequence('public.watch_history','id'), coalesce((select max(id) from public.watch_history), 1), true)")
    finally:
        await pg.close()
        sqlite.close()

if __name__ == "__main__":
    asyncio.run(main())
