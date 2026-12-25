"""One-time SQLite to Supabase PostgreSQL migration for FilmsIn."""
import asyncio
import os
import sqlite3
import sys
from pathlib import Path
import asyncpg


def read_rows(connection, table):
    connection.row_factory = sqlite3.Row
    return [dict(row) for row in connection.execute(f"SELECT * FROM {table}")]


async def main():
    sqlite_path = sys.argv[1] if len(sys.argv) > 1 else os.getenv("SQLITE_PATH", "data/kino.db")
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        raise SystemExit("DATABASE_URL environment variable is required.")
    if not Path(sqlite_path).is_file():
        raise SystemExit(f"SQLite backup file not found: {sqlite_path}")

    sqlite_db = sqlite3.connect(sqlite_path)
    postgres = await asyncpg.connect(database_url, ssl="require")
    try:
        schema = Path(__file__).parent / "supabase" / "schema.sql"
        await postgres.execute(schema.read_text(encoding="utf-8"))
        users = read_rows(sqlite_db, "users")
        movies = read_rows(sqlite_db, "movies")
        channels = read_rows(sqlite_db, "channels")
        async with postgres.transaction():
            for row in users:
                await postgres.execute(
                    """INSERT INTO users(id, name, joined, active)
                       VALUES($1, $2, COALESCE($3::timestamptz, NOW()), $4)
                       ON CONFLICT(id) DO UPDATE SET name=EXCLUDED.name,
                         joined=EXCLUDED.joined, active=EXCLUDED.active""",
                    row["id"], row.get("name"), row.get("joined"), row.get("active", 1)
                )
            for row in movies:
                await postgres.execute(
                    """INSERT INTO movies(code,file_id,kind,title,norm,views,description,genre,
                         year,duration,poster_url,is_featured)
                       VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)
                       ON CONFLICT(code) DO UPDATE SET file_id=EXCLUDED.file_id,
                         kind=EXCLUDED.kind, title=EXCLUDED.title, norm=EXCLUDED.norm,
                         views=EXCLUDED.views, description=EXCLUDED.description,
                         genre=EXCLUDED.genre, year=EXCLUDED.year, duration=EXCLUDED.duration,
                         poster_url=EXCLUDED.poster_url, is_featured=EXCLUDED.is_featured""",
                    row["code"], row["file_id"], row["kind"], row["title"], row["norm"],
                    row.get("views",0), row.get("description",""), row.get("genre","Boshqa"),
                    row.get("year"), row.get("duration",""), row.get("poster_url",""),
                    row.get("is_featured",0)
                )
            for row in channels:
                await postgres.execute(
                    """INSERT INTO channels(chat_id,title,url) VALUES($1,$2,$3)
                       ON CONFLICT(chat_id) DO UPDATE SET title=EXCLUDED.title,url=EXCLUDED.url""",
                    row["chat_id"], row.get("title"), row.get("url")
                )
        print(f"Migration completed: {len(users)} users, {len(movies)} movies, {len(channels)} channels.")
    finally:
        sqlite_db.close()
        await postgres.close()


if __name__ == "__main__":
    asyncio.run(main())
