"""Kino bot: aiogram 3 + SQLite, Render web health endpoint."""
import asyncio
import contextlib
import html
import hashlib
import secrets
import re
import logging
import os
import time
from pathlib import Path

import aiosqlite
from aiohttp import web
from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup,
    KeyboardButton, Message, ReplyKeyboardMarkup,
)
from dotenv import load_dotenv
from filmsin_api import cors_middleware, setup_api_routes

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is required")

try:
    ADMINS = {
        int(value.strip())
        for value in os.getenv("ADMIN_IDS", "").split(",")
        if value.strip()
    }
except ValueError as exc:
    raise RuntimeError("ADMIN_IDS must be comma-separated Telegram numeric IDs") from exc

try:
    STORAGE_CHANNEL_ID = int(os.getenv("STORAGE_CHANNEL_ID", "0"))
except ValueError as exc:
    raise RuntimeError("STORAGE_CHANNEL_ID must be a Telegram channel ID") from exc
if not STORAGE_CHANNEL_ID:
    raise RuntimeError("STORAGE_CHANNEL_ID is required: set the private storage channel or supergroup chat ID")

DB_PATH = os.getenv("DB_PATH", "data/kino.db")
Path(DB_PATH).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
PORT = int(os.getenv("PORT", "10000"))
FRONTEND_URL = os.getenv("FRONTEND_URL", "https://filmsin.vercel.app").strip().rstrip("/")

TOP = "🔥 Top 10"
ADD = "➕ Kino qo'shish"
DELETE = "🗑 Kino o'chirish"
STATS = "📊 Statistika"
BROADCAST = "📢 Xabar yuborish"
CHANNELS = "📡 Kanallar"
CANCEL = "❌ Bekor qilish"


class Database:
    """SQLite locally; Supabase PostgreSQL when DATABASE_URL is configured."""
    def __init__(self):
        self.conn = None
        self.backend = "sqlite"

    @staticmethod
    def _pg_sql(sql: str) -> str:
        import re
        index = 0
        def replace(_match):
            nonlocal index
            index += 1
            return "$" + str(index)
        sql = sql.replace("date(joined, '+5 hours') = date('now', '+5 hours')", "(joined::timestamptz AT TIME ZONE 'Asia/Tashkent')::date = (now() AT TIME ZONE 'Asia/Tashkent')::date")
        return re.sub(r"\\?", replace, sql)

    async def open(self, path: str):
        database_url = os.getenv("DATABASE_URL", "").strip()
        if database_url:
            import asyncpg
            self.conn = await asyncpg.connect(database_url, ssl="require", command_timeout=30)
            self.backend = "postgres"
            schema_path = Path(__file__).with_name("supabase_schema.sql")
            await self.conn.execute(schema_path.read_text(encoding="utf-8"))
            logging.info("Connected to Supabase PostgreSQL")
            return

        self.backend = "sqlite"
        self.conn = await aiosqlite.connect(path)
        self.conn.row_factory = aiosqlite.Row
        await self.conn.execute("PRAGMA journal_mode=WAL")
        await self.conn.execute("PRAGMA busy_timeout=5000")
        await self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS users(
                id INTEGER PRIMARY KEY, name TEXT, joined TEXT DEFAULT CURRENT_TIMESTAMP,
                active INTEGER DEFAULT 1, language TEXT NOT NULL DEFAULT '',
                phone TEXT NOT NULL DEFAULT '', username TEXT NOT NULL DEFAULT '',
                first_name TEXT NOT NULL DEFAULT '', last_name TEXT NOT NULL DEFAULT '',
                photo_file_id TEXT NOT NULL DEFAULT '', photo_url TEXT NOT NULL DEFAULT '',
                registered INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS movies(
                code INTEGER PRIMARY KEY, file_id TEXT NOT NULL, kind TEXT NOT NULL,
                title TEXT NOT NULL, norm TEXT NOT NULL, views INTEGER DEFAULT 0,
                description TEXT NOT NULL DEFAULT '', genre TEXT NOT NULL DEFAULT 'Boshqa',
                year INTEGER, duration TEXT NOT NULL DEFAULT '', poster_url TEXT NOT NULL DEFAULT '',
                poster_file_id TEXT NOT NULL DEFAULT '', is_featured INTEGER NOT NULL DEFAULT 0, video_url TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS channels(chat_id INTEGER PRIMARY KEY, title TEXT, url TEXT);
            CREATE TABLE IF NOT EXISTS web_login_tokens(
                token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL,
                expires_at REAL NOT NULL, consumed_at TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS web_phone_challenges(
                token_hash TEXT PRIMARY KEY, user_id INTEGER,
                phone_digits TEXT, expires_at REAL NOT NULL,
                verified_at TEXT, consumed_at TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS saved_movies(
                user_id INTEGER NOT NULL, movie_code INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(user_id, movie_code),
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY(movie_code) REFERENCES movies(code) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS watch_history(
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
                movie_code INTEGER NOT NULL, watched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY(movie_code) REFERENCES movies(code) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_movies_norm ON movies(norm);
            CREATE INDEX IF NOT EXISTS idx_movies_views ON movies(views DESC);
            CREATE INDEX IF NOT EXISTS idx_users_active ON users(active);
            CREATE INDEX IF NOT EXISTS idx_movies_genre ON movies(genre);
        """)
        challenge_columns = await (await self.conn.execute("PRAGMA table_info(web_phone_challenges)")).fetchall()
        challenge_user = next((row for row in challenge_columns if row["name"] == "user_id"), None)
        if challenge_user and challenge_user["notnull"]:
            await self.conn.executescript("""
                ALTER TABLE web_phone_challenges RENAME TO web_phone_challenges_old;
                CREATE TABLE web_phone_challenges(
                    token_hash TEXT PRIMARY KEY, user_id INTEGER,
                    phone_digits TEXT NOT NULL, expires_at REAL NOT NULL,
                    verified_at TEXT, consumed_at TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                INSERT INTO web_phone_challenges(token_hash,user_id,phone_digits,expires_at,verified_at,consumed_at,created_at)
                SELECT token_hash,user_id,phone_digits,expires_at,verified_at,consumed_at,created_at
                FROM web_phone_challenges_old;
                DROP TABLE web_phone_challenges_old;
            """)
        challenge_phone = next((row for row in challenge_columns if row["name"] == "phone_digits"), None)
        if challenge_phone and challenge_phone["notnull"]:
            await self.conn.executescript("""
                ALTER TABLE web_phone_challenges RENAME TO web_phone_challenges_old;
                CREATE TABLE web_phone_challenges(
                    token_hash TEXT PRIMARY KEY, user_id INTEGER,
                    phone_digits TEXT, expires_at REAL NOT NULL,
                    verified_at TEXT, consumed_at TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                INSERT INTO web_phone_challenges(token_hash,user_id,phone_digits,expires_at,verified_at,consumed_at,created_at)
                SELECT token_hash,user_id,phone_digits,expires_at,verified_at,consumed_at,created_at
                FROM web_phone_challenges_old;
                DROP TABLE web_phone_challenges_old;
            """)
        user_columns = {row["name"] for row in await (await self.conn.execute("PRAGMA table_info(users)")).fetchall()}
        user_migrations = {
            "language": "ALTER TABLE users ADD COLUMN language TEXT NOT NULL DEFAULT ''",
            "phone": "ALTER TABLE users ADD COLUMN phone TEXT NOT NULL DEFAULT ''",
            "username": "ALTER TABLE users ADD COLUMN username TEXT NOT NULL DEFAULT ''",
            "first_name": "ALTER TABLE users ADD COLUMN first_name TEXT NOT NULL DEFAULT ''",
            "last_name": "ALTER TABLE users ADD COLUMN last_name TEXT NOT NULL DEFAULT ''",
            "photo_file_id": "ALTER TABLE users ADD COLUMN photo_file_id TEXT NOT NULL DEFAULT ''",
            "photo_url": "ALTER TABLE users ADD COLUMN photo_url TEXT NOT NULL DEFAULT ''",
            "registered": "ALTER TABLE users ADD COLUMN registered INTEGER NOT NULL DEFAULT 0",
        }
        for column, statement in user_migrations.items():
            if column not in user_columns:
                await self.conn.execute(statement)
        movie_columns = {row["name"] for row in await (await self.conn.execute("PRAGMA table_info(movies)")).fetchall()}
        movie_migrations = {
            "description": "ALTER TABLE movies ADD COLUMN description TEXT NOT NULL DEFAULT ''",
            "genre": "ALTER TABLE movies ADD COLUMN genre TEXT NOT NULL DEFAULT 'Boshqa'",
            "year": "ALTER TABLE movies ADD COLUMN year INTEGER",
            "duration": "ALTER TABLE movies ADD COLUMN duration TEXT NOT NULL DEFAULT ''",
            "poster_url": "ALTER TABLE movies ADD COLUMN poster_url TEXT NOT NULL DEFAULT ''",
            "poster_file_id": "ALTER TABLE movies ADD COLUMN poster_file_id TEXT NOT NULL DEFAULT ''",
            "is_featured": "ALTER TABLE movies ADD COLUMN is_featured INTEGER NOT NULL DEFAULT 0",
            "video_url": "ALTER TABLE movies ADD COLUMN video_url TEXT NOT NULL DEFAULT ''",
        }
        for column, statement in movie_migrations.items():
            if column not in movie_columns:
                await self.conn.execute(statement)
        await self.conn.commit()

    async def run(self, sql: str, *args) -> int:
        if self.backend == "postgres":
            status = await self.conn.execute(self._pg_sql(sql), *args)
            try:
                return int(status.rsplit(" ", 1)[-1])
            except (ValueError, IndexError):
                return 0
        cursor = await self.conn.execute(sql, args)
        await self.conn.commit()
        return cursor.rowcount

    async def all(self, sql: str, *args):
        if self.backend == "postgres":
            return await self.conn.fetch(self._pg_sql(sql), *args)
        cursor = await self.conn.execute(sql, args)
        return await cursor.fetchall()

    async def one(self, sql: str, *args):
        if self.backend == "postgres":
            return await self.conn.fetchrow(self._pg_sql(sql), *args)
        rows = await self.all(sql, *args)
        return rows[0] if rows else None

    async def close(self):
        if self.conn:
            await self.conn.close()
            self.conn = None

db = Database()


async def user_language(user_id: int) -> str:
    row = await db.one("SELECT language FROM users WHERE id=?", user_id)
    value = row["language"] if row else "uz"
    return value if value in {"uz", "ru", "en"} else "uz"


def translated(language: str, uz: str, ru: str, en: str) -> str:
    return {"uz": uz, "ru": ru, "en": en}.get(language, uz)


def normalize(value: str) -> str:
    table = str.maketrans({"ʻ": "'", "ʼ": "'", "’": "'", "‘": "'"})
    return value.casefold().translate(table)


def phone_digits(value: str) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    return "998" + digits if len(digits) == 9 else digits


def is_movie_code(value: str) -> bool:
    return value.isascii() and value.isdigit() and len(value) == 3 and int(value) >= 100


def menu(user_id: int) -> ReplyKeyboardMarkup:
    rows = [[TOP]]
    if user_id in ADMINS:
        rows += [[ADD, DELETE], [STATS, BROADCAST], [CHANNELS, CANCEL]]
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=item) for item in row] for row in rows],
        resize_keyboard=True,
    )


def movie_keyboard(rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"{title[:48]} ({code})", callback_data=f"get:{code}")]
        for code, title in rows
    ])


async def missing_channels(bot: Bot, user_id: int):
    missing = []
    for chat_id, title, url in await db.all("SELECT chat_id, title, url FROM channels"):
        try:
            member = await bot.get_chat_member(chat_id, user_id)
            if member.status in ("left", "kicked") or (
                member.status == "restricted" and not member.is_member
            ):
                missing.append((title, url))
        except TelegramAPIError:
            logging.exception("Kanal obunasini tekshirib bo'lmadi: %s", chat_id)
    return missing


async def ask_to_subscribe(bot: Bot, user_id: int, missing, code: int = 0):
    buttons = [
        [InlineKeyboardButton(text=f"➕ {title}", url=url)]
        for title, url in missing
    ]
    buttons.append([
        InlineKeyboardButton(text="✅ Tekshirish", callback_data=f"check:{code}")
    ])
    await bot.send_message(
        user_id,
        "Botdan foydalanish uchun quyidagi kanallarga obuna bo'ling:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


async def subscription_gate(bot: Bot, user_id: int, code: int = 0) -> bool:
    missing = await missing_channels(bot, user_id)
    if missing:
        await ask_to_subscribe(bot, user_id, missing, code)
        return False
    return True


async def send_movie(bot: Bot, chat_id: int, code: int):
    row = await db.one("SELECT file_id, kind, title, views FROM movies WHERE code=?", code)
    if not row:
        await bot.send_message(chat_id, "❌ Bu kod bilan kino topilmadi.")
        return

    file_id, kind, title, views = row
    caption = (
        f"🎬 <b>{html.escape(title)}</b>\n"
        f"🔢 Kod: <code>{code}</code>\n"
        f"👁 Ko'rildi: {views + 1}"
    )
    sender = bot.send_video if kind == "video" else bot.send_document
    await sender(chat_id, file_id, caption=caption)
    await db.run("UPDATE movies SET views=views+1 WHERE code=?", code)


class UserMiddleware(BaseMiddleware):
    """Foydalanuvchilarni bazaga yozadi va oddiy floodni cheklaydi."""

    def __init__(self):
        self.last_message = {}

    async def __call__(self, handler, event: Message, data):
        if event.chat.type != "private":
            return await handler(event, data)

        user = event.from_user
        now = time.monotonic()
        if user.id not in ADMINS and now - self.last_message.get(user.id, 0) < 0.7:
            return

        self.last_message[user.id] = now
        await db.run(
            "INSERT INTO users(id, name) VALUES(?, ?) "
            "ON CONFLICT(id) DO UPDATE SET name=excluded.name, active=1",
            user.id,
            user.full_name,
        )
        return await handler(event, data)


class AddMovie(StatesGroup):
    video = State()
    code = State()
    title = State()
    genre = State()
    description = State()
    year = State()
    duration = State()
    poster = State()
    stream = State()


class Registration(StatesGroup):
    language = State()
    phone = State()


class DeleteMovie(StatesGroup):
    code = State()


class Broadcast(StatesGroup):
    message = State()


admin = Router()
admin.message.filter(F.chat.type == "private", F.from_user.id.in_(ADMINS))
admin.callback_query.filter(F.from_user.id.in_(ADMINS))


@admin.message(Command("cancel"))
@admin.message(F.text == CANCEL)
async def cancel_action(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Bekor qilindi.", reply_markup=menu(message.from_user.id))


@admin.message(F.text == ADD)
async def add_movie_start(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(AddMovie.video)
    await message.answer("🎞 Kinoni video yoki fayl ko'rinishida yuboring.")


@admin.message(F.text == DELETE)
async def delete_movie_start(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(DeleteMovie.code)
    await message.answer("O'chiriladigan kinoning 3 xonali kodini yuboring.")


@admin.message(F.text == STATS)
async def show_stats(message: Message, state: FSMContext):
    await state.clear()
    users, active = await db.one("SELECT COUNT(*), COALESCE(SUM(active), 0) FROM users")
    movies, views = await db.one("SELECT COUNT(*), COALESCE(SUM(views), 0) FROM movies")
    today = (await db.one(
        "SELECT COUNT(*) FROM users "
        "WHERE date(joined, '+5 hours') = date('now', '+5 hours')"
    ))[0]
    await message.answer(
        f"👥 Foydalanuvchilar: {users} (faol: {active})\n"
        f"🆕 Bugun: {today}\n🎬 Kinolar: {movies}\n👁 Ko'rishlar: {views}"
    )


@admin.message(F.text == BROADCAST)
async def broadcast_start(message: Message, state: FSMContext):
    await state.set_state(Broadcast.message)
    await message.answer("Hammaga yuboriladigan xabarni jo'nating.\nBekor qilish: /cancel")


@admin.message(F.text == CHANNELS)
async def show_channels(message: Message, state: FSMContext):
    await state.clear()
    rows = await db.all("SELECT chat_id, title FROM channels")
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"🗑 {title}", callback_data=f"delch:{chat_id}")]
        for chat_id, title in rows
    ])
    await message.answer(
        "Qo'shish: <code>/addchannel @kanal</code>\n"
        "Yopiq kanal: <code>/addchannel -100ID havola</code>\n\n"
        f"Ulangan kanallar: {len(rows)}",
        reply_markup=keyboard,
    )


@admin.message(Command("addchannel"))
async def add_channel(message: Message, command: CommandObject, bot: Bot):
    args = (command.args or "").split()
    if not args:
        await message.answer("Format: /addchannel @kanal")
        return

    try:
        chat = await bot.get_chat(args[0])
        bot_member = await bot.get_chat_member(chat.id, bot.id)
    except TelegramAPIError:
        await message.answer("❌ Kanal topilmadi. Botni kanalga admin qiling.")
        return

    url = args[1] if len(args) > 1 else (
        f"https://t.me/{chat.username}" if chat.username else chat.invite_link
    )
    if bot_member.status != "administrator" or not url:
        await message.answer("❌ Bot kanalda admin emas yoki kanal havolasi ko'rsatilmagan.")
        return

    await db.run(
        "INSERT INTO channels(chat_id, title, url) VALUES(?, ?, ?) ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title, url=excluded.url",
        chat.id, chat.title, url,
    )
    await message.answer(f"✅ Qo'shildi: {html.escape(chat.title or 'Kanal')}")


@admin.message(Command("backup"))
async def backup_database(message: Message):
    await message.answer_document(FSInputFile(DB_PATH))


@admin.message(Command("admin"))
async def admin_help(message: Message):
    await message.answer(
        "🛠 <b>Admin buyruqlari</b>\n"
        "/addchannel @kanal — kanal ulash\n"
        "/backup — SQLite bazasini olish\n"
        "/cancel — joriy amalni bekor qilish"
    )


@admin.callback_query(F.data.startswith("delch:"))
async def delete_channel(callback: CallbackQuery):
    chat_id = int(callback.data.split(":", 1)[1])
    await db.run("DELETE FROM channels WHERE chat_id=?", chat_id)
    await callback.answer("Kanal o'chirildi ✅", show_alert=True)


@admin.message(AddMovie.video, F.video | F.document)
async def receive_movie_file(message: Message, state: FSMContext, bot: Bot):
    media = message.video or message.document
    kind = "video" if message.video else "document"

    # Har bir media avval bot boshqaradigan yopiq saqlash kanaliga nusxalanadi.
    try:
        await bot.copy_message(
            chat_id=STORAGE_CHANNEL_ID,
            from_chat_id=message.chat.id,
            message_id=message.message_id,
        )
    except TelegramAPIError:
        logging.exception("Kinoni yopiq saqlash kanaliga nusxalab bo'lmadi")
        await message.answer(
            "❌ Saqlash chatiga yuborib bo'lmadi. "
            "Bot kanalga admin qilinganini va STORAGE_CHANNEL_ID to'g'riligini tekshiring."
        )
        return

    next_code = (await db.one("SELECT COALESCE(MAX(code), 99) + 1 FROM movies"))[0]
    await state.update_data(file_id=media.file_id, kind=kind)
    await state.set_state(AddMovie.code)
    await message.answer(
        f"☁️ Yopiq saqlash chatiga nusxalandi.\n"
        f"🔢 Kino kodini yuboring. Tavsiya: <code>{next_code}</code>"
    )


@admin.message(AddMovie.video)
async def receive_wrong_movie_file(message: Message):
    await message.answer("Video yoki fayl yuboring. Bekor qilish: /cancel")


@admin.message(AddMovie.code, F.text)
async def receive_movie_code(message: Message, state: FSMContext):
    if not is_movie_code(message.text):
        await message.answer("Kod 100–999 oralig'idagi 3 xonali raqam bo'lishi kerak.")
        return
    if await db.one("SELECT 1 FROM movies WHERE code=?", int(message.text)):
        await message.answer("⚠️ Bu kod band, boshqa kod yuboring.")
        return

    await state.update_data(code=int(message.text))
    await state.set_state(AddMovie.title)
    await message.answer("📝 Kino nomini yozing.")


@admin.message(AddMovie.title, F.text)
async def receive_movie_title(message: Message, state: FSMContext):
    title = message.text.strip()[:200]
    if not title:
        await message.answer("Kino nomi bo'sh bo'lmasligi kerak.")
        return
    await state.update_data(title=title)
    await state.set_state(AddMovie.genre)
    await message.answer("🎭 Kino janrini yozing (masalan: Jangari, Drama, Fantastika). O'tkazish: /skip")


@admin.message(AddMovie.genre, Command("skip"))
async def skip_movie_genre(message: Message, state: FSMContext):
    await state.update_data(genre="Boshqa")
    await state.set_state(AddMovie.description)
    await message.answer("📝 Kino haqida qisqacha tavsif yozing. O'tkazish: /skip")


@admin.message(AddMovie.genre, F.text)
async def receive_movie_genre(message: Message, state: FSMContext):
    await state.update_data(genre=message.text.strip()[:60] or "Boshqa")
    await state.set_state(AddMovie.description)
    await message.answer("📝 Kino haqida qisqacha tavsif yozing. O'tkazish: /skip")


@admin.message(AddMovie.description, Command("skip"))
async def skip_movie_description(message: Message, state: FSMContext):
    await state.update_data(description="")
    await state.set_state(AddMovie.year)
    await message.answer("📅 Film chiqqan yilini yozing (masalan: 2024). O'tkazish: /skip")


@admin.message(AddMovie.description, F.text)
async def receive_movie_description(message: Message, state: FSMContext):
    await state.update_data(description=message.text.strip()[:1500])
    await state.set_state(AddMovie.year)
    await message.answer("📅 Film chiqqan yilini yozing (masalan: 2024). O'tkazish: /skip")


@admin.message(AddMovie.year, Command("skip"))
async def skip_movie_year(message: Message, state: FSMContext):
    await state.update_data(year=None)
    await state.set_state(AddMovie.duration)
    await message.answer("⏱ Davomiyligini yozing (masalan: 2 soat 15 daqiqa). O'tkazish: /skip")


@admin.message(AddMovie.year, F.text)
async def receive_movie_year(message: Message, state: FSMContext):
    raw = message.text.strip()
    if not raw.isdigit() or not 1888 <= int(raw) <= 2200:
        await message.answer("Yilni 1888–2200 oralig'ida raqam bilan kiriting yoki /skip yozing.")
        return
    await state.update_data(year=int(raw))
    await state.set_state(AddMovie.duration)
    await message.answer("⏱ Davomiyligini yozing (masalan: 2 soat 15 daqiqa). O'tkazish: /skip")


@admin.message(AddMovie.duration, Command("skip"))
async def skip_movie_duration(message: Message, state: FSMContext):
    await state.update_data(duration="")
    await state.set_state(AddMovie.poster)
    await message.answer("🖼 Kino posterini rasm sifatida yuboring yoki rasm URL manzilini kiriting. O'tkazish: /skip")


@admin.message(AddMovie.duration, F.text)
async def receive_movie_duration(message: Message, state: FSMContext):
    await state.update_data(duration=message.text.strip()[:40])
    await state.set_state(AddMovie.poster)
    await message.answer("🖼 Kino posterini rasm sifatida yuboring yoki rasm URL manzilini kiriting. O'tkazish: /skip")


async def finish_movie_creation(message: Message, state: FSMContext, bot: Bot, poster_url: str = "", poster_file_id: str = ""):
    data = await state.get_data()
    await db.run(
        "INSERT INTO movies(code, file_id, kind, title, norm, description, genre, year, duration, poster_url, poster_file_id) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        data["code"], data["file_id"], data["kind"], data["title"], normalize(data["title"]),
        data.get("description", ""), data.get("genre", "Boshqa"), data.get("year"),
        data.get("duration", ""), poster_url, poster_file_id,
    )
    await state.clear()
    username = (await bot.me()).username
    await message.answer(
        f"✅ <b>Kino katalogga qo'shildi!</b>\n"
        f"🎬 {html.escape(data['title'])}\n"
        f"🔢 Kod: <code>{data['code']}</code>\n"
        f"🎭 Janr: {html.escape(data.get('genre', 'Boshqa'))}\n"
        f"Havola: https://t.me/{username}?start={data['code']}"
    )


@admin.message(AddMovie.poster, Command("skip"))
async def skip_movie_poster(message: Message, state: FSMContext, bot: Bot):
    await finish_movie_creation(message, state, bot)


@admin.message(AddMovie.poster, F.photo)
async def receive_movie_poster_photo(message: Message, state: FSMContext, bot: Bot):
    photo = message.photo[-1]
    await finish_movie_creation(message, state, bot, poster_file_id=photo.file_id)


@admin.message(AddMovie.poster, F.text)
async def receive_movie_poster(message: Message, state: FSMContext, bot: Bot):
    url = message.text.strip()
    if not url.startswith(("https://", "http://")):
        await message.answer("Poster uchun rasm yuboring yoki to'g'ridan-to'g'ri https:// URL kiriting. /skip — o'tkazish.")
        return
    await finish_movie_creation(message, state, bot, poster_url=url[:1000])


@admin.message(DeleteMovie.code, F.text)
async def delete_movie_finish(message: Message, state: FSMContext):
    if not is_movie_code(message.text):
        await message.answer("Kino kodi 3 xonali raqam bo'lishi kerak.")
        return

    deleted = await db.run("DELETE FROM movies WHERE code=?", int(message.text))
    await state.clear()
    await message.answer("✅ O'chirildi." if deleted else "❌ Bunday kod yo'q.")


@admin.message(Broadcast.message, lambda m: not (m.text or "").startswith("/"))
async def broadcast_finish(message: Message, state: FSMContext):
    await state.clear()
    users = await db.all("SELECT id FROM users WHERE active=1")
    status = await message.answer(f"⏳ {len(users)} kishiga yuborilmoqda...")
    sent = failed = 0

    for (user_id,) in users:
        try:
            try:
                await message.copy_to(user_id)
            except TelegramRetryAfter as exc:
                await asyncio.sleep(exc.retry_after)
                await message.copy_to(user_id)
            sent += 1
        except TelegramForbiddenError:
            await db.run("UPDATE users SET active=0 WHERE id=?", user_id)
            failed += 1
        except TelegramAPIError:
            failed += 1
        await asyncio.sleep(0.05)

    await status.edit_text(f"✅ Yuborildi: {sent}\n❌ Yetmadi: {failed}")


public = Router()
public.message.filter(F.chat.type == "private")


@public.message(Command("help"))
async def help_command(message: Message):
    await message.answer(
        "🎬 <b>Kino botdan foydalanish</b>\n\n"
        "• Kino kodini yuboring (3 xonali raqam).\n"
        "• Yoki kino nomidan bir qismini yozib qidiring.\n"
        "• 🔥 Top 10 tugmasi orqali mashhur kinolarni ko'ring.\n"
        "• /start — asosiy menyu"
    )


@public.callback_query(F.data.startswith("lang:"))
async def choose_language(callback: CallbackQuery, state: FSMContext):
    language = callback.data.split(":", 1)[1]
    if language not in {"uz", "ru", "en"}:
        await callback.answer("Invalid language", show_alert=True)
        return
    user = callback.from_user
    await db.run(
        "INSERT INTO users(id, name, language, username, first_name, last_name, active, registered) "
        "VALUES(?, ?, ?, ?, ?, ?, 1, 0) ON CONFLICT(id) DO UPDATE SET "
        "language=excluded.language, username=excluded.username, first_name=excluded.first_name, "
        "last_name=excluded.last_name, name=excluded.name, active=1",
        user.id, user.full_name, language, user.username or "", user.first_name or "", user.last_name or "",
    )
    await state.set_state(Registration.phone)
    labels = {"uz": "📱 Telefon raqamimni yuborish", "ru": "📱 Отправить номер телефона", "en": "📱 Share my phone number"}
    prompts = {"uz": "Davom etish uchun telefon raqamingizni tugma orqali yuboring.", "ru": "Отправьте номер телефона с помощью кнопки ниже.", "en": "Please share your phone number using the button below."}
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer(
        prompts[language],
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text=labels[language], request_contact=True)]],
            resize_keyboard=True, one_time_keyboard=True,
        ),
    )
    await callback.answer()


@public.message(Registration.phone, F.contact)
async def complete_registration(message: Message, state: FSMContext, bot: Bot):
    contact = message.contact
    if not contact or contact.user_id != message.from_user.id:
        language = await user_language(message.from_user.id)
        await message.answer(translated(language, "Iltimos, faqat o'zingizning Telegram kontaktingizni yuboring.", "Отправьте только свой контакт Telegram.", "Please share only your own Telegram contact."))
        return
    registration_data = await state.get_data()
    challenge_hash = registration_data.get("web_phone_challenge_hash")
    if challenge_hash:
        challenge = await db.one(
            "SELECT user_id, phone_digits, expires_at, verified_at FROM web_phone_challenges WHERE token_hash=?",
            challenge_hash,
        )
        if (not challenge or challenge["verified_at"] or float(challenge["expires_at"]) <= time.time()
                or (challenge["user_id"] is not None and int(challenge["user_id"]) != message.from_user.id)
                or (challenge["phone_digits"] and phone_digits(contact.phone_number) != challenge["phone_digits"])):
            await message.answer("❌ Telefon raqami mos kelmadi. Saytdagi raqam bilan aynan shu Telegram akkauntining kontaktini yuboring.")
            return
        user = message.from_user
        existing = await db.one("SELECT language FROM users WHERE id=?", user.id)
        language = (existing["language"] if existing else "") or "uz"
        photos = await bot.get_user_profile_photos(user.id, limit=1)
        photo_file_id = photos.photos[0][-1].file_id if photos.total_count and photos.photos else ""
        await db.run(
            "INSERT INTO users(id, name, language, phone, username, first_name, last_name, photo_file_id, registered, active) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, 1, 1) ON CONFLICT(id) DO UPDATE SET "
            "name=excluded.name, phone=excluded.phone, username=excluded.username, "
            "first_name=excluded.first_name, last_name=excluded.last_name, "
            "photo_file_id=excluded.photo_file_id, registered=1, active=1",
            user.id, user.full_name, language, contact.phone_number, user.username or "",
            user.first_name or "", user.last_name or "", photo_file_id,
        )
        await db.run(
            "UPDATE web_phone_challenges SET user_id=?, phone_digits=?, verified_at=CURRENT_TIMESTAMP "
            "WHERE token_hash=? AND verified_at IS NULL AND expires_at>?",
            user.id, phone_digits(contact.phone_number), challenge_hash, time.time(),
        )
        await state.clear()
        await message.answer("✅ Ro'yxatdan o'tdingiz! Telegram profilingiz FilmsIn saytida saqlandi va tasdiqlandi.", reply_markup=menu(user.id))
        return
    user = message.from_user
    row = await db.one("SELECT language FROM users WHERE id=?", user.id)
    language = (row["language"] if row else "") or "uz"
    photos = await bot.get_user_profile_photos(user.id, limit=1)
    photo_file_id = ""
    if photos.total_count and photos.photos:
        photo_file_id = photos.photos[0][-1].file_id
    await db.run(
        "UPDATE users SET name=?, username=?, first_name=?, last_name=?, phone=?, photo_file_id=?, registered=1, active=1 WHERE id=?",
        user.full_name, user.username or "", user.first_name or "", user.last_name or "",
        contact.phone_number, photo_file_id, user.id,
    )
    registration_data = await state.get_data()
    pending_code = int(registration_data.get("pending_code") or 0)
    await state.clear()
    raw_login_token = secrets.token_urlsafe(32)
    await db.run(
        "INSERT INTO web_login_tokens(token_hash, user_id, expires_at) VALUES(?, ?, ?)",
        hashlib.sha256(raw_login_token.encode()).hexdigest(), user.id, time.time() + 600,
    )
    site_keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text=translated(language, "🌐 Saytda profilimni ochish", "🌐 Открыть мой профиль на сайте", "🌐 Open my website profile"),
            url=f"{FRONTEND_URL}/?login_token={raw_login_token}",
        )
    ]])
    messages = {
        "uz": "✅ Ro'yxatdan o'tdingiz! Telegram profilingiz tasdiqlandi. Saytda ham shu profilni ochish uchun quyidagi tugmani bosing (havola 10 daqiqa amal qiladi).",
        "ru": "✅ Регистрация завершена! Нажмите кнопку ниже, чтобы открыть этот профиль на сайте (ссылка действует 10 минут).",
        "en": "✅ Registration complete! Tap below to open this profile on the website (link expires in 10 minutes).",
    }
    await message.answer(messages.get(language, messages["uz"]), reply_markup=menu(user.id))
    await message.answer(
        translated(language, "Saytdagi profilingiz:", "Ваш профиль на сайте:", "Your website profile:"),
        reply_markup=site_keyboard,
    )
    if pending_code and await subscription_gate(bot, user.id, pending_code):
        await send_movie(bot, user.id, pending_code)


@public.message(Registration.phone)
async def require_contact(message: Message):
    language = await user_language(message.from_user.id)
    await message.answer(translated(language, "Iltimos, telefon raqamingizni pastdagi Telegram tugmasi orqali yuboring.", "Отправьте свой номер телефона кнопкой Telegram ниже.", "Please share your phone number using the Telegram button below."))


@public.message(CommandStart())
async def start_command(
    message: Message,
    command: CommandObject,
    bot: Bot,
    state: FSMContext,
):
    await state.clear()
    argument = command.args or ""
    if argument.startswith("profile_"):
        raw_challenge = argument[len("profile_"):]
        challenge_hash = hashlib.sha256(raw_challenge.encode()).hexdigest()
        challenge = await db.one(
            "SELECT user_id, expires_at, verified_at FROM web_phone_challenges WHERE token_hash=?",
            challenge_hash,
        )
        if not challenge or challenge["verified_at"] or float(challenge["expires_at"]) <= time.time():
            await message.answer("❌ Havola eskirgan. Saytdagi Profil bo'limidan qayta urinib ko'ring.")
            return
        user = message.from_user
        await db.run(
            "INSERT INTO users(id, name, language, username, first_name, last_name, active, registered) "
            "VALUES(?, ?, 'uz', ?, ?, ?, 1, 0) ON CONFLICT(id) DO UPDATE SET "
            "name=excluded.name, username=excluded.username, first_name=excluded.first_name, "
            "last_name=excluded.last_name, active=1",
            user.id, user.full_name, user.username or "", user.first_name or "", user.last_name or "",
        )
        bound = await db.run(
            "UPDATE web_phone_challenges SET user_id=? WHERE token_hash=? AND (user_id IS NULL OR user_id=?) "
            "AND verified_at IS NULL AND expires_at>?",
            user.id, challenge_hash, user.id, time.time(),
        )
        if bound != 1:
            await message.answer("❌ Bu havola boshqa Telegram akkauntiga bog'langan yoki muddati tugagan.")
            return
        await state.set_state(Registration.phone)
        await state.update_data(web_phone_challenge_hash=challenge_hash)
        await message.answer(
            "📱 FilmsIn profilingizni saqlash uchun quyidagi tugma orqali Telegram kontaktingizni ulashing.",
            reply_markup=ReplyKeyboardMarkup(
                keyboard=[[KeyboardButton(text="📱 Kontaktni ulashish", request_contact=True)]],
                resize_keyboard=True, one_time_keyboard=True,
            ),
        )
        return

    if argument.startswith("verify_"):
        raw_challenge = argument[len("verify_"):]
        challenge_hash = hashlib.sha256(raw_challenge.encode()).hexdigest()
        challenge = await db.one(
            "SELECT user_id, expires_at, verified_at FROM web_phone_challenges WHERE token_hash=?",
            challenge_hash,
        )
        if not challenge or challenge["verified_at"] or float(challenge["expires_at"]) <= time.time():
            await message.answer("❌ Tasdiqlash havolasi eskirgan. FilmsIn saytida qaytadan urinib ko'ring.")
            return
        user = message.from_user
        await db.run(
            "INSERT INTO users(id, name, language, username, first_name, last_name, active, registered) "
            "VALUES(?, ?, 'uz', ?, ?, ?, 1, 0) ON CONFLICT(id) DO UPDATE SET "
            "name=excluded.name, username=excluded.username, first_name=excluded.first_name, "
            "last_name=excluded.last_name, active=1",
            user.id, user.full_name, user.username or "", user.first_name or "", user.last_name or "",
        )
        bound = await db.run(
            "UPDATE web_phone_challenges SET user_id=? WHERE token_hash=? AND (user_id IS NULL OR user_id=?) "
            "AND verified_at IS NULL AND expires_at>?",
            user.id, challenge_hash, user.id, time.time(),
        )
        if bound != 1:
            await message.answer("❌ Bu tasdiqlash havolasi boshqa Telegram akkauntiga bog'langan yoki muddati tugagan.")
            return
        await state.set_state(Registration.phone)
        await state.update_data(web_phone_challenge_hash=challenge_hash)
        await message.answer(
            "🔐 Saytdagi profilingizni tasdiqlash uchun shu Telegram akkauntining telefon kontaktini yuboring.",
            reply_markup=ReplyKeyboardMarkup(
                keyboard=[[KeyboardButton(text="📱 Telefon raqamimni tasdiqlash", request_contact=True)]],
                resize_keyboard=True, one_time_keyboard=True,
            ),
        )
        return
    code = int(argument) if is_movie_code(argument) else 0
    user = message.from_user
    await db.run(
        "INSERT INTO users(id, name, language, username, first_name, last_name, active, registered) "
        "VALUES(?, ?, 'uz', ?, ?, ?, 1, 0) ON CONFLICT(id) DO UPDATE SET "
        "name=excluded.name, username=excluded.username, first_name=excluded.first_name, "
        "last_name=excluded.last_name, active=1",
        user.id, user.full_name, user.username or "", user.first_name or "", user.last_name or "",
    )
    existing = await db.one("SELECT registered, language FROM users WHERE id=?", user.id)

    if not await subscription_gate(bot, message.from_user.id, code):
        return
    if code:
        await send_movie(bot, message.chat.id, code)
    else:
        await message.answer(
            translated(await user_language(message.from_user.id), "👋 Salom! Kino <b>kodini</b> yoki <b>nomini</b> yuboring.", "👋 Привет! Отправьте <b>код</b> или <b>название</b> фильма.", "👋 Hello! Send a movie <b>code</b> or <b>title</b>."),
            reply_markup=menu(message.from_user.id),
        )


@public.message(Command("site"))
async def site_profile_link(message: Message):
    row = await db.one("SELECT registered, language FROM users WHERE id=?", message.from_user.id)
    if not row or not row["registered"]:
        await message.answer("Avval /start orqali ro'yxatdan o'ting.")
        return
    language = row["language"] or "uz"
    raw_token = secrets.token_urlsafe(32)
    await db.run(
        "INSERT INTO web_login_tokens(token_hash, user_id, expires_at) VALUES(?, ?, ?)",
        hashlib.sha256(raw_token.encode()).hexdigest(), message.from_user.id, time.time() + 600,
    )
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text=translated(language, "🌐 Saytda profilimni ochish", "🌐 Открыть профиль на сайте", "🌐 Open website profile"),
            url=f"{FRONTEND_URL}/?login_token={raw_token}",
        )
    ]])
    await message.answer(
        translated(language, "Sayt profilingizga xavfsiz kirish havolasi (10 daqiqa amal qiladi):", "Безопасная ссылка для входа в профиль на сайте (действует 10 минут):", "Your secure website profile login link (valid for 10 minutes):"),
        reply_markup=keyboard,
    )


@public.message(F.text == TOP)
async def top_movies(message: Message, bot: Bot):
    if not await subscription_gate(bot, message.from_user.id):
        return
    rows = await db.all("SELECT code, title FROM movies ORDER BY views DESC LIMIT 10")
    await message.answer(
        "🔥 Eng ko'p ko'rilganlar:" if rows else "Hozircha kino yo'q.",
        reply_markup=movie_keyboard(rows),
    )


@public.message(F.text)
async def search_movie(message: Message, bot: Bot):
    query = message.text.strip()
    if not await subscription_gate(
        bot, message.from_user.id,
        int(query) if is_movie_code(query) else 0,
    ):
        return

    if is_movie_code(query):
        await send_movie(bot, message.chat.id, int(query))
        return
    if len(query) < 2:
        await message.answer("Kamida 2 ta harf yozing.")
        return

    rows = await db.all(
        "SELECT code, title FROM movies WHERE instr(norm, ?) > 0 "
        "ORDER BY views DESC LIMIT 10",
        normalize(query),
    )
    await message.answer(
        "🔎 Topildi:" if rows else "❌ Hech narsa topilmadi.",
        reply_markup=movie_keyboard(rows),
    )


@public.callback_query(F.data.startswith(("get:", "check:")))
async def select_movie(callback: CallbackQuery, bot: Bot):
    action, raw_code = callback.data.split(":", 1)
    code = int(raw_code)
    user_id = callback.from_user.id
    missing = await missing_channels(bot, user_id)

    if missing:
        if action == "check":
            await callback.answer("❗️ Hali hamma kanalga obuna bo'lmadingiz", show_alert=True)
        else:
            await callback.answer()
            await ask_to_subscribe(bot, user_id, missing, code)
        return

    await callback.answer()
    if action == "check" and isinstance(callback.message, Message):
        with contextlib.suppress(TelegramAPIError):
            await callback.message.delete()

    if code:
        await send_movie(bot, user_id, code)
    else:
        await bot.send_message(
            user_id,
            "✅ Rahmat! Kino kodini yoki nomini yuboring.",
            reply_markup=menu(user_id),
        )


async def health(request: web.Request) -> web.Response:
    """HTTP health endpoint for Render and UptimeRobot."""
    try:
        await db.one("SELECT 1")
        return web.json_response({
            "status": "ok",
            "service": "kino-bot",
            "telegram_polling": "active",
            "database": "connected",
        })
    except Exception:
        logging.exception("Health check failed")
        return web.json_response({"status": "error"}, status=503)


async def start_health_server(bot: Bot) -> web.AppRunner:
    app = web.Application(middlewares=[cors_middleware])
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    setup_api_routes(app, db, bot)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=PORT)
    await site.start()
    logging.info("HTTP health server listening on port %s", PORT)
    return runner


async def main():
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    await db.open(DB_PATH)
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    dispatcher = Dispatcher()
    dispatcher.message.outer_middleware(UserMiddleware())
    dispatcher.include_routers(admin, public)

    runner = None
    try:
        await bot.delete_webhook(drop_pending_updates=False)
        runner = await start_health_server(bot)
        logging.info("Kino bot polling started")
        await dispatcher.start_polling(
            bot,
            allowed_updates=dispatcher.resolve_used_update_types(),
        )
    finally:
        if runner:
            await runner.cleanup()
        with contextlib.suppress(Exception):
            await bot.session.close()
        await db.close()
        logging.info("Kino bot stopped")


if __name__ == "__main__":
    asyncio.run(main())
