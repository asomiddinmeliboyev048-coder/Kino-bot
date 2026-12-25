"""Kino bot: aiogram 3 + Supabase PostgreSQL, Render web health endpoint."""
import asyncio
import contextlib
import html
import logging
import os
import io
import json
import zipfile

import asyncpg
from aiohttp import web
from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
    KeyboardButton, Message, ReplyKeyboardMarkup, BufferedInputFile,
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

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
PORT = int(os.getenv("PORT", "10000"))

TOP = "🔥 Top 10"
ADD = "➕ Kino qo'shish"
DELETE = "🗑 Kino o'chirish"
STATS = "📊 Statistika"
BROADCAST = "📢 Xabar yuborish"
CHANNELS = "📡 Kanallar"
CANCEL = "❌ Bekor qilish"


class Database:
    """PostgreSQL adapter; existing bot SQL keeps its ? placeholders."""
    def __init__(self):
        self.pool = None

    async def open(self):
        if not DATABASE_URL:
            raise RuntimeError("DATABASE_URL is required. Add the Supabase PostgreSQL connection string in Render.")
        self.pool = await asyncpg.create_pool(
            dsn=DATABASE_URL, min_size=1, max_size=5, command_timeout=60, ssl="require"
        )
        await self.pool.execute("""
            CREATE TABLE IF NOT EXISTS users(
                id BIGINT PRIMARY KEY, name TEXT,
                joined TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                active SMALLINT NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS movies(
                code INTEGER PRIMARY KEY, file_id TEXT NOT NULL, kind TEXT NOT NULL,
                title TEXT NOT NULL, norm TEXT NOT NULL, views INTEGER NOT NULL DEFAULT 0,
                description TEXT NOT NULL DEFAULT '', genre TEXT NOT NULL DEFAULT 'Boshqa',
                year INTEGER, duration TEXT NOT NULL DEFAULT '',
                poster_url TEXT NOT NULL DEFAULT '', is_featured SMALLINT NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS channels(
                chat_id BIGINT PRIMARY KEY, title TEXT, url TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_movies_norm ON movies(norm);
            CREATE INDEX IF NOT EXISTS idx_movies_views ON movies(views DESC);
            CREATE INDEX IF NOT EXISTS idx_users_active ON users(active);
            CREATE INDEX IF NOT EXISTS idx_movies_genre ON movies(genre);
            ALTER TABLE users ENABLE ROW LEVEL SECURITY;
            ALTER TABLE movies ENABLE ROW LEVEL SECURITY;
            ALTER TABLE channels ENABLE ROW LEVEL SECURITY;
            REVOKE ALL ON TABLE users, movies, channels FROM anon, authenticated;
        """)
        logging.info("Supabase PostgreSQL connection established")

    @staticmethod
    def _prepare(sql: str, args):
        sql = sql.replace("instr(norm, ?)", "strpos(norm, ?)")
        sql = sql.replace("INSERT OR REPLACE INTO channels", "INSERT INTO channels")
        if "INSERT INTO channels" in sql and "ON CONFLICT" not in sql:
            sql = sql.rstrip().rstrip(";") + (
                " ON CONFLICT(chat_id) DO UPDATE SET title=EXCLUDED.title, url=EXCLUDED.url"
            )
        parts = sql.split("?")
        prepared = parts[0]
        for index, part in enumerate(parts[1:], start=1):
            prepared += "$" + str(index) + part
        return prepared, args

    async def run(self, sql: str, *args) -> int:
        prepared, values = self._prepare(sql, args)
        result = await self.pool.execute(prepared, *values)
        if result.startswith(("UPDATE ", "INSERT ", "DELETE ")):
            try:
                return int(result.rsplit(" ", 1)[-1])
            except ValueError:
                return 0
        return 0

    async def all(self, sql: str, *args):
        prepared, values = self._prepare(sql, args)
        return await self.pool.fetch(prepared, *values)

    async def one(self, sql: str, *args):
        prepared, values = self._prepare(sql, args)
        return await self.pool.fetchrow(prepared, *values)

    async def export_backup(self) -> bytes:
        payload = {}
        async with self.pool.acquire() as connection:
            for table in ("users", "movies", "channels"):
                rows = await connection.fetch(f"SELECT * FROM {table} ORDER BY 1")
                payload[table] = [dict(row) for row in rows]
        raw = json.dumps(payload, ensure_ascii=False, default=str, indent=2).encode("utf-8")
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
            zipped.writestr("filmsin-backup.json", raw)
        return archive.getvalue()

    async def close(self):
        if self.pool:
            await self.pool.close()
            self.pool = None


db = Database()


def normalize(value: str) -> str:
    table = str.maketrans({"ʻ": "'", "ʼ": "'", "’": "'", "‘": "'"})
    return value.casefold().translate(table)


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
        "WHERE (joined AT TIME ZONE 'Asia/Tashkent')::date = "
        "(NOW() AT TIME ZONE 'Asia/Tashkent')::date"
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
        "INSERT OR REPLACE INTO channels(chat_id, title, url) VALUES(?, ?, ?)",
        chat.id, chat.title, url,
    )
    await message.answer(f"✅ Qo'shildi: {html.escape(chat.title or 'Kanal')}")


@admin.message(Command("backup"))
async def backup_database(message: Message):
    archive = await db.export_backup()
    await message.answer_document(
        BufferedInputFile(archive, filename="filmsin-backup.zip"),
        caption="Supabase bazasining JSON zaxira nusxasi.",
    )


@admin.message(Command("admin"))
async def admin_help(message: Message):
    await message.answer(
        "🛠 <b>Admin buyruqlari</b>\n"
        "/addchannel @kanal — kanal ulash\n"
        "/backup — Supabase bazasini zaxiralash\n"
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
    await message.answer("🖼 Poster rasmining to'g'ridan-to'g'ri URL manzilini yuboring. O'tkazish: /skip")


@admin.message(AddMovie.duration, F.text)
async def receive_movie_duration(message: Message, state: FSMContext):
    await state.update_data(duration=message.text.strip()[:40])
    await state.set_state(AddMovie.poster)
    await message.answer("🖼 Poster rasmining to'g'ridan-to'g'ri URL manzilini yuboring. O'tkazish: /skip")


async def finish_movie_creation(message: Message, state: FSMContext, bot: Bot, poster_url: str = ""):
    data = await state.get_data()
    await db.run(
        "INSERT INTO movies(code, file_id, kind, title, norm, description, genre, year, duration, poster_url) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        data["code"], data["file_id"], data["kind"], data["title"], normalize(data["title"]),
        data.get("description", ""), data.get("genre", "Boshqa"), data.get("year"),
        data.get("duration", ""), poster_url,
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


@admin.message(AddMovie.poster, F.text)
async def receive_movie_poster(message: Message, state: FSMContext, bot: Bot):
    url = message.text.strip()
    if not url.startswith(("https://", "http://")):
        await message.answer("Poster uchun to'liq http:// yoki https:// URL yuboring yoki /skip yozing.")
        return
    await finish_movie_creation(message, state, bot, url[:1000])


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


@public.message(CommandStart())
async def start_command(
    message: Message,
    command: CommandObject,
    bot: Bot,
    state: FSMContext,
):
    await state.clear()
    argument = command.args or ""
    code = int(argument) if is_movie_code(argument) else 0

    if not await subscription_gate(bot, message.from_user.id, code):
        return
    if code:
        await send_movie(bot, message.chat.id, code)
    else:
        await message.answer(
            "👋 Salom! Kino <b>kodini</b> yoki <b>nomini</b> yuboring.",
            reply_markup=menu(message.from_user.id),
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
    await db.open()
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
