"""Public catalog API for FilmsIn.uz.

The API deliberately never returns Telegram file_id values or the bot token.
Movie playback is initiated through the bot's deep link until a separate,
size-aware streaming service is configured.
"""
import base64
import hashlib
import hmac
import json
import logging
import time
import os
import re
import secrets

from aiohttp import web


PUBLIC_FIELDS = {
    "title", "description", "genre", "year", "duration", "poster_url", "video_url",
    "is_featured",
}
CODE_RE = re.compile(r"^[1-9][0-9]{2}$")

def _phone_digits(value: str) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    return "998" + digits if len(digits) == 9 else digits


def _normalize(value: str) -> str:
    table = str.maketrans({"ʻ": "'", "ʼ": "'", "’": "'", "‘": "'"})
    return value.casefold().translate(table)



def _allowed_origins() -> set[str]:
    raw = os.getenv(
        "FRONTEND_ORIGINS",
        "http://localhost:3000,http://127.0.0.1:3000,http://localhost:5500,http://127.0.0.1:5500",
    )
    return {item.strip().rstrip("/") for item in raw.split(",") if item.strip()}


@web.middleware
async def cors_middleware(request: web.Request, handler):
    origin = request.headers.get("Origin", "").rstrip("/")
    allowed = _allowed_origins()

    if request.method == "OPTIONS":
        response = web.Response(status=204)
    else:
        response = await handler(request)

    if origin and (origin in allowed or "*" in allowed):
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, PATCH, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
        response.headers["Access-Control-Max-Age"] = "600"
    return response


def _movie_json(row, bot_username: str) -> dict:
    code = int(row["code"])
    return {
        "code": f"{code:03d}",
        "title": row["title"],
        "kind": row["kind"],
        "views": int(row["views"] or 0),
        "description": row["description"] or "",
        "genre": row["genre"] or "Boshqa",
        "year": row["year"],
        "duration": row["duration"] or "",
        "poster_url": row["poster_url"] or "",
        "video_url": row["video_url"] or "",
        "is_featured": bool(row["is_featured"]),
        "telegram_url": f"https://t.me/{bot_username}?start={code}" if bot_username else "",
    }


async def _bot_username(request: web.Request) -> str:
    cached = request.app.get("bot_username")
    if cached:
        return cached
    try:
        me = await request.app["bot"].get_me()
        request.app["bot_username"] = me.username or ""
        return request.app["bot_username"]
    except Exception:
        logging.exception("Could not resolve Telegram bot username")
        return ""


def _poster_endpoint_url(request: web.Request, code: str) -> str:
    scheme = request.headers.get("X-Forwarded-Proto", request.scheme).split(",")[0].strip()
    return f"{scheme}://{request.host}/api/movies/{code}/poster-image"


async def _auto_poster(request: web.Request, row, force: bool = False) -> str:
    """Find a conservative exact-title poster match from TMDB and cache it in the database."""
    existing = str(row["poster_url"] or "").strip()
    if existing and not force:
        return existing
    api_key = os.getenv("TMDB_API_KEY", "").strip()
    if not api_key:
        return ""
    cache = request.app.setdefault("poster_cache", {})
    code = int(row["code"])
    if force:
        cache.pop(code, None)
    if code in cache:
        return cache[code]
    import aiohttp
    title = str(row["title"] or "").strip()
    params = {"api_key": api_key, "query": title, "include_adult": "false", "language": "en-US"}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session:
            async with session.get("https://api.themoviedb.org/3/search/movie", params=params) as response:
                if response.status != 200:
                    cache[code] = ""
                    return ""
                data = await response.json()
        def clean(value):
            return re.sub(r"[^a-z0-9]+", "", _normalize(str(value or "")))
        wanted = clean(title)
        year = str(row["year"] or "")
        candidates = data.get("results", [])
        match = next((item for item in candidates if wanted and wanted in {clean(item.get("title")), clean(item.get("original_title"))}
                      and (not year or not item.get("release_date") or str(item["release_date"])[:4] == year)
                      and item.get("poster_path")), None)
        poster = "https://image.tmdb.org/t/p/w780" + match["poster_path"] if match else ""
        cache[code] = poster
        if poster:
            if force:
                await request.app["database"].run("UPDATE movies SET poster_url=? WHERE code=?", poster, code)
            else:
                await request.app["database"].run("UPDATE movies SET poster_url=? WHERE code=? AND COALESCE(poster_url, '')=''", poster, code)
        return poster
    except Exception:
        logging.exception("Automatic poster lookup failed for movie %s", code)
        cache[code] = ""
        return ""


async def list_movies(request: web.Request) -> web.Response:
    db = request.app["database"]
    search = request.query.get("search", "").strip()[:100]
    genre = request.query.get("genre", "").strip()[:60]
    featured = request.query.get("featured", "").lower() in {"1", "true", "yes"}

    try:
        limit = min(max(int(request.query.get("limit", "30")), 1), 100)
        offset = max(int(request.query.get("offset", "0")), 0)
    except ValueError:
        raise web.HTTPBadRequest(text="limit va offset butun son bo'lishi kerak")

    clauses = []
    params = []
    if search:
        clauses.append("(instr(norm, ?) > 0 OR CAST(code AS TEXT) = ?)")
        params.extend([_normalize(search), search])
    if genre and genre.lower() != "barchasi":
        clauses.append("lower(genre) = lower(?)")
        params.append(genre)
    if featured:
        clauses.append("is_featured = 1")

    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    total_row = await db.one("SELECT COUNT(*) AS total FROM movies" + where, *params)
    rows = await db.all(
        "SELECT code, title, kind, views, description, genre, year, duration, "
        "poster_url, poster_file_id, is_featured, video_url FROM movies" + where +
        " ORDER BY is_featured DESC, views DESC, code DESC LIMIT ? OFFSET ?",
        *params, limit, offset,
    )
    username = await _bot_username(request)
    items = []
    for row in rows:
        item = _movie_json(row, username)
        if row["poster_file_id"]:
            item["poster_url"] = _poster_endpoint_url(request, item["code"])
        elif not item["poster_url"]:
            item["poster_url"] = await _auto_poster(request, row)
        items.append(item)
    return web.json_response({
        "items": items,
        "pagination": {
            "total": int(total_row["total"]),
            "limit": limit,
            "offset": offset,
            "has_more": offset + len(rows) < int(total_row["total"]),
        },
    })


async def refresh_movie_poster(request: web.Request) -> web.Response:
    raw_code = request.match_info["code"]
    if not CODE_RE.fullmatch(raw_code):
        raise web.HTTPBadRequest(text="Kino kodi 3 xonali bo'lishi kerak")
    row = await request.app["database"].one(
        "SELECT code, title, year, poster_url FROM movies WHERE code=?", int(raw_code),
    )
    if not row:
        raise web.HTTPNotFound(text="Kino topilmadi")
    poster = await _auto_poster(request, row, force=True)
    if not poster:
        raise web.HTTPNotFound(text="TMDB'dan mos poster topilmadi")
    raise web.HTTPFound(location=poster)


async def get_movie(request: web.Request) -> web.Response:
    raw_code = request.match_info["code"]
    if not CODE_RE.fullmatch(raw_code):
        raise web.HTTPBadRequest(text="Kino kodi 3 xonali bo'lishi kerak")

    row = await request.app["database"].one(
        "SELECT code, title, kind, views, description, genre, year, duration, "
        "poster_url, poster_file_id, is_featured, video_url FROM movies WHERE code=?",
        int(raw_code),
    )
    if not row:
        raise web.HTTPNotFound(text="Kino topilmadi")

    username = await _bot_username(request)
    movie = _movie_json(row, username)
    if row["poster_file_id"]:
        movie["poster_url"] = _poster_endpoint_url(request, movie["code"])
    elif not movie["poster_url"]:
        movie["poster_url"] = await _auto_poster(request, row)
    return web.json_response({"movie": movie})


def _profile_avatar_url(request: web.Request, user_id: int) -> str:
    scheme = request.headers.get("X-Forwarded-Proto", request.scheme).split(",")[0].strip()
    return f"{scheme}://{request.host}/api/users/{user_id}/avatar"


async def profile_avatar_image(request: web.Request) -> web.Response:
    try:
        user_id = int(request.match_info["user_id"])
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(text="Profil ID noto'g'ri")
    row = await request.app["database"].one(
        "SELECT photo_file_id FROM users WHERE id=? AND registered=1", user_id,
    )
    if not row or not row["photo_file_id"]:
        raise web.HTTPNotFound(text="Profil rasmi topilmadi")
    try:
        bot = request.app["bot"]
        file = await bot.get_file(row["photo_file_id"])
        image_data = await bot.download_file(file.file_path)
        body = image_data.getvalue() if hasattr(image_data, "getvalue") else image_data.read()
        return web.Response(body=body, content_type="image/jpeg", headers={
            "Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff",
        })
    except Exception:
        logging.exception("Could not load Telegram profile photo for user %s", user_id)
        raise web.HTTPBadGateway(text="Telegram profil rasmini yuklab bo'lmadi")


async def movie_poster_image(request: web.Request) -> web.Response:
    raw_code = request.match_info["code"]
    if not CODE_RE.fullmatch(raw_code):
        raise web.HTTPBadRequest(text="Kino kodi 3 xonali bo'lishi kerak")
    row = await request.app["database"].one(
        "SELECT poster_file_id FROM movies WHERE code=?", int(raw_code),
    )
    if not row or not row["poster_file_id"]:
        raise web.HTTPNotFound(text="Kino rasmi topilmadi")
    try:
        bot = request.app["bot"]
        telegram_file = await bot.get_file(row["poster_file_id"])
        image_data = await bot.download_file(telegram_file.file_path)
        body = image_data.getvalue() if hasattr(image_data, "getvalue") else image_data.read()
        return web.Response(
            body=body,
            content_type="image/jpeg",
            headers={"Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff"},
        )
    except Exception:
        logging.exception("Could not load Telegram poster for movie %s", raw_code)
        raise web.HTTPBadGateway(text="Telegram posterini yuklab bo'lmadi")


async def latest_movie(request: web.Request) -> web.Response:
    row = await request.app["database"].one(
        "SELECT code, title, kind, views, description, genre, year, duration, "
        "poster_url, poster_file_id, is_featured, video_url FROM movies ORDER BY code DESC LIMIT 1"
    )
    if not row:
        return web.json_response({"movie": None})
    username = await _bot_username(request)
    movie = _movie_json(row, username)
    if row["poster_file_id"]:
        movie["poster_url"] = f"{request.scheme}://{request.host}/api/movies/{movie['code']}/poster-image"
    elif not movie["poster_url"]:
        movie["poster_url"] = await _auto_poster(request, row)
    return web.json_response({"movie": movie})


async def list_genres(request: web.Request) -> web.Response:
    rows = await request.app["database"].all(
        "SELECT COALESCE(NULLIF(genre, ''), 'Boshqa') AS genre, COUNT(*) AS count "
        "FROM movies GROUP BY genre ORDER BY count DESC, genre ASC"
    )
    return web.json_response({
        "items": [{"name": row["genre"], "count": int(row["count"])} for row in rows]
    })


def _session_secret() -> bytes:
    configured = os.getenv("APP_SESSION_SECRET", "").strip()
    token = configured or os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise web.HTTPServiceUnavailable(text="Session secret sozlanmagan")
    return hashlib.sha256(token.encode()).digest()


def _make_session(user_id: int) -> str:
    payload = json.dumps({"uid": user_id, "exp": int(time.time()) + 7 * 86400}, separators=(",", ":")).encode()
    body = base64.urlsafe_b64encode(payload).decode().rstrip("=")
    signature = hmac.new(_session_secret(), body.encode(), hashlib.sha256).hexdigest()
    return body + "." + signature


def _session_user_id(request: web.Request) -> int:
    token = request.headers.get("Authorization", "")
    if not token.startswith("Bearer "):
        raise web.HTTPUnauthorized(text="Avval Telegram orqali kiring")
    try:
        body, signature = token[7:].split(".", 1)
        expected = hmac.new(_session_secret(), body.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError("signature")
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if int(payload["exp"]) < time.time():
            raise ValueError("expired")
        return int(payload["uid"])
    except Exception:
        raise web.HTTPUnauthorized(text="Sessiya yaroqsiz yoki muddati tugagan. Qayta kiring.")


async def current_user(request: web.Request) -> web.Response:
    user_id = _session_user_id(request)
    row = await request.app["database"].one(
        "SELECT id, name, username, first_name, last_name, phone, language, photo_file_id, photo_url, registered "
        "FROM users WHERE id=? AND registered=1", user_id,
    )
    if not row:
        raise web.HTTPUnauthorized(text="Foydalanuvchi topilmadi")
    profile = dict(row)
    profile["avatar_url"] = _profile_avatar_url(request, user_id) if profile.get("photo_file_id") else ""
    profile.pop("photo_file_id", None)
    return web.json_response({"user": profile})

async def start_phone_verification(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
        phone = _phone_digits(payload.get("phone", "") if isinstance(payload, dict) else "")
    except Exception:
        raise web.HTTPBadRequest(text="Telefon raqamini kiriting")
    if phone and not 9 <= len(phone) <= 15:
        raise web.HTTPBadRequest(text="Telefon raqami noto'g'ri formatda")
    db = request.app["database"]
    # A website visitor may be new: the Telegram account is bound only after
    # the bot receives the matching self-contact from that account.
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    await db.run(
        "INSERT INTO web_phone_challenges(token_hash, user_id, phone_digits, expires_at) VALUES(?, NULL, ?, ?)",
        token_hash, phone or None, time.time() + 300,
    )
    username = await _bot_username(request)
    if not username:
        raise web.HTTPServiceUnavailable(text="Telegram bot manzili topilmadi")
    return web.json_response({
        "status": "pending", "token": raw_token,
        "bot_url": f"https://t.me/{username}?start=profile_{raw_token}", "expires_in": 300,
    })


async def phone_verification_status(request: web.Request) -> web.Response:
    raw_token = request.query.get("token", "").strip()
    if not raw_token or len(raw_token) > 200:
        raise web.HTTPBadRequest(text="Tasdiqlash tokeni noto'g'ri")
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    db = request.app["database"]
    row = await db.one(
        "SELECT user_id, expires_at, verified_at, consumed_at FROM web_phone_challenges WHERE token_hash=?",
        token_hash,
    )
    if not row or row["consumed_at"] or float(row["expires_at"]) <= time.time():
        raise web.HTTPGone(text="Tasdiqlash muddati tugadi. Qaytadan urinib ko'ring.")
    if not row["verified_at"]:
        return web.json_response({"status": "pending"})
    changed = await db.run(
        "UPDATE web_phone_challenges SET consumed_at=CURRENT_TIMESTAMP "
        "WHERE token_hash=? AND consumed_at IS NULL AND verified_at IS NOT NULL AND expires_at>?",
        token_hash, time.time(),
    )
    if changed != 1:
        raise web.HTTPGone(text="Tasdiqlash havolasi ishlatilgan yoki muddati tugagan")
    user_id = int(row["user_id"])
    profile = await db.one(
        "SELECT id, name, username, first_name, last_name, phone, language, photo_file_id, photo_url, registered "
        "FROM users WHERE id=? AND registered=1", user_id,
    )
    if not profile:
        raise web.HTTPUnauthorized(text="Telegram profilingiz topilmadi")
    user_data = dict(profile)
    user_data["avatar_url"] = _profile_avatar_url(request, user_id) if user_data.get("photo_file_id") else ""
    user_data.pop("photo_file_id", None)
    return web.json_response({"status": "verified", "user": user_data, "session_token": _make_session(user_id)})


async def update_profile_language(request: web.Request) -> web.Response:
    user_id = _session_user_id(request)
    try:
        payload = await request.json()
        language = payload.get("language", "") if isinstance(payload, dict) else ""
    except Exception:
        raise web.HTTPBadRequest(text="JSON yuborilishi kerak")
    if language not in {"uz", "ru", "en"}:
        raise web.HTTPBadRequest(text="Til noto'g'ri")
    await request.app["database"].run("UPDATE users SET language=? WHERE id=?", language, user_id)
    return web.json_response({"status": "ok", "language": language})


async def saved_movies(request: web.Request) -> web.Response:
    user_id = _session_user_id(request)
    db = request.app["database"]
    if request.method == "GET":
        rows = await db.all("SELECT movie_code FROM saved_movies WHERE user_id=? ORDER BY created_at DESC", user_id)
        return web.json_response({"items": [f"{int(row['movie_code']):03d}" for row in rows]})
    try:
        payload = await request.json()
        codes = payload.get("codes", []) if isinstance(payload, dict) else []
        if not isinstance(codes, list) or len(codes) > 500:
            raise ValueError()
        normalized = sorted({int(str(code)) for code in codes if re.fullmatch(r"\d{3}", str(code))})
    except Exception:
        raise web.HTTPBadRequest(text="Saqlangan kino kodlari noto'g'ri")
    await db.run("DELETE FROM saved_movies WHERE user_id=?", user_id)
    for code in normalized:
        await db.run("INSERT INTO saved_movies(user_id, movie_code) SELECT ?, code FROM movies WHERE code=? ON CONFLICT(user_id, movie_code) DO NOTHING", user_id, code)
    return web.json_response({"status": "ok", "count": len(normalized)})


async def watch_history(request: web.Request) -> web.Response:
    user_id = _session_user_id(request)
    db = request.app["database"]
    if request.method == "GET":
        rows = await db.all(
            "SELECT h.movie_code, h.watched_at, m.title, m.poster_url FROM watch_history h "
            "JOIN movies m ON m.code=h.movie_code WHERE h.user_id=? ORDER BY h.watched_at DESC LIMIT 100", user_id,
        )
        return web.json_response({"items": [dict(row) for row in rows]})
    try:
        payload = await request.json()
        code = int(payload.get("code"))
    except Exception:
        raise web.HTTPBadRequest(text="Kino kodi noto'g'ri")
    if not await db.one("SELECT code FROM movies WHERE code=?", code):
        raise web.HTTPNotFound(text="Kino topilmadi")
    await db.run(
        "INSERT INTO watch_history(user_id, movie_code, watched_at) VALUES(?, ?, CURRENT_TIMESTAMP)", user_id, code,
    )
    return web.json_response({"status": "ok"})


def _authorized(request: web.Request) -> bool:
    expected = os.getenv("ADMIN_API_KEY", "").strip()
    supplied = request.headers.get("Authorization", "")
    if not expected:
        return False
    return hmac.compare_digest(supplied, f"Bearer {expected}")


async def update_movie_metadata(request: web.Request) -> web.Response:
    if not _authorized(request):
        raise web.HTTPUnauthorized(text="Admin API kaliti noto'g'ri yoki sozlanmagan")

    raw_code = request.match_info["code"]
    if not CODE_RE.fullmatch(raw_code):
        raise web.HTTPBadRequest(text="Kino kodi noto'g'ri")

    try:
        payload = await request.json()
    except Exception:
        raise web.HTTPBadRequest(text="JSON yuborilishi kerak")

    if not isinstance(payload, dict):
        raise web.HTTPBadRequest(text="JSON obyekt bo'lishi kerak")

    updates = {key: value for key, value in payload.items() if key in PUBLIC_FIELDS}
    if not updates:
        raise web.HTTPBadRequest(text="Yangilash uchun ruxsat etilgan maydon topilmadi")

    for key in ("title", "description", "genre", "duration", "poster_url", "video_url"):
        if key in updates and not isinstance(updates[key], str):
            raise web.HTTPBadRequest(text=f"{key} matn bo'lishi kerak")

    if "title" in updates:
        updates["title"] = updates["title"].strip()[:200]
        if not updates["title"]:
            raise web.HTTPBadRequest(text="Kino nomi bo'sh bo'lmasligi kerak")
    if "description" in updates:
        updates["description"] = updates["description"].strip()[:3000]
    if "genre" in updates:
        updates["genre"] = updates["genre"].strip()[:60] or "Boshqa"
    if "duration" in updates:
        updates["duration"] = updates["duration"].strip()[:40]
    if "poster_url" in updates:
        updates["poster_url"] = updates["poster_url"].strip()[:1000]
        if updates["poster_url"] and not updates["poster_url"].startswith(("https://", "http://")):
            raise web.HTTPBadRequest(text="poster_url http:// yoki https:// bilan boshlanishi kerak")
    if "video_url" in updates:
        updates["video_url"] = updates["video_url"].strip()[:2000]
        if updates["video_url"] and not updates["video_url"].startswith(("https://", "http://")):
            raise web.HTTPBadRequest(text="video_url http:// yoki https:// bilan boshlanishi kerak")
    if "year" in updates:
        value = updates["year"]
        if value in ("", None):
            updates["year"] = None
        elif not isinstance(value, int) or value < 1888 or value > 2200:
            raise web.HTTPBadRequest(text="Yil 1888–2200 oralig'ida bo'lishi kerak")
    if "is_featured" in updates:
        if not isinstance(updates["is_featured"], bool):
            raise web.HTTPBadRequest(text="is_featured true yoki false bo'lishi kerak")
        updates["is_featured"] = int(updates["is_featured"])

    db = request.app["database"]
    existing = await db.one("SELECT code FROM movies WHERE code=?", int(raw_code))
    if not existing:
        raise web.HTTPNotFound(text="Kino topilmadi")

    columns = list(updates)
    assignments = ", ".join(f"{column}=?" for column in columns)
    values = [updates[column] for column in columns]
    await db.run(
        f"UPDATE movies SET {assignments} WHERE code=?",
        *values, int(raw_code),
    )
    return web.json_response({"status": "ok", "code": raw_code, "updated": columns})


def setup_api_routes(app: web.Application, database, bot) -> None:
    app["database"] = database
    app["bot"] = bot
    app.router.add_get("/api/health", api_health)
    app.router.add_post("/api/auth/telegram", telegram_auth)
    app.router.add_post("/api/auth/bot-link", bot_link_auth)
    app.router.add_post("/api/auth/phone-start", start_phone_verification)
    app.router.add_get("/api/auth/phone-status", phone_verification_status)
    app.router.add_get("/api/me", current_user)
    app.router.add_patch("/api/me/language", update_profile_language)
    app.router.add_route("*", "/api/me/saved", saved_movies)
    app.router.add_route("*", "/api/me/history", watch_history)
    app.router.add_get("/api/movies", list_movies)
    app.router.add_get("/api/users/{user_id}/avatar", profile_avatar_image)
    app.router.add_get("/api/movies/latest", latest_movie)
    app.router.add_get("/api/movies/{code}/poster-image", movie_poster_image)
    app.router.add_get("/api/movies/{code}", get_movie)
    app.router.add_get("/api/movies/{code}/poster", refresh_movie_poster)
    app.router.add_get("/api/genres", list_genres)
    app.router.add_patch("/api/admin/movies/{code}", update_movie_metadata)

async def telegram_auth(request: web.Request) -> web.Response:
    """Verify Telegram Login Widget payload before returning the linked profile."""
    try:
        payload = await request.json()
    except Exception:
        raise web.HTTPBadRequest(text="JSON yuborilishi kerak")
    if not isinstance(payload, dict) or not payload.get("hash") or not payload.get("id"):
        raise web.HTTPBadRequest(text="Telegram autentifikatsiya ma'lumoti yetarli emas")
    supplied_hash = str(payload.get("hash", ""))
    check = "\n".join(f"{key}={payload[key]}" for key in sorted(payload) if key != "hash")
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise web.HTTPServiceUnavailable(text="Telegram autentifikatsiyasi sozlanmagan")
    secret = hashlib.sha256(token.encode()).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(supplied_hash, expected):
        raise web.HTTPUnauthorized(text="Telegram imzosi noto'g'ri")
    try:
        auth_date = int(payload.get("auth_date", 0))
        user_id = int(payload["id"])
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(text="Telegram ma'lumoti noto'g'ri")
    if auth_date > time.time() + 60 or time.time() - auth_date > 86400:
        raise web.HTTPUnauthorized(text="Telegram login muddati tugagan. Qayta urinib ko'ring.")
    row = await request.app["database"].one(
        "SELECT id, name, username, first_name, last_name, phone, language, photo_file_id, photo_url, registered "
        "FROM users WHERE id=?", user_id,
    )
    if not row or not row["registered"]:
        raise web.HTTPForbidden(text="Avval Telegram botida telefon raqamingizni yuborib ro'yxatdan o'ting")
    profile = dict(row)
    avatar_url = str(payload.get("photo_url", ""))[:1000]
    if avatar_url:
        await request.app["database"].run("UPDATE users SET photo_url=? WHERE id=?", avatar_url, user_id)
        profile["photo_url"] = avatar_url
    profile["avatar_url"] = profile.get("photo_url", "")
    return web.json_response({"user": profile, "session_token": _make_session(user_id)})


async def bot_link_auth(request: web.Request) -> web.Response:
    """Consume a short-lived, one-time login link created after bot contact verification."""
    try:
        payload = await request.json()
    except Exception:
        raise web.HTTPBadRequest(text="JSON yuborilishi kerak")
    raw_token = str(payload.get("token", "") if isinstance(payload, dict) else "").strip()
    if not raw_token or len(raw_token) > 200:
        raise web.HTTPBadRequest(text="Kirish havolasi noto'g'ri")
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    db = request.app["database"]
    row = await db.one(
        "SELECT user_id, expires_at FROM web_login_tokens WHERE token_hash=? AND consumed_at IS NULL",
        token_hash,
    )
    if not row or float(row["expires_at"]) <= time.time():
        raise web.HTTPUnauthorized(text="Kirish havolasi eskirgan yoki ishlatilgan. Botdan yangi havola oling.")
    changed = await db.run(
        "UPDATE web_login_tokens SET consumed_at=CURRENT_TIMESTAMP "
        "WHERE token_hash=? AND consumed_at IS NULL AND expires_at>?",
        token_hash, time.time(),
    )
    if changed != 1:
        raise web.HTTPUnauthorized(text="Kirish havolasi allaqachon ishlatilgan. Botdan yangi havola oling.")
    user_id = int(row["user_id"])
    profile_row = await db.one(
        "SELECT id, name, username, first_name, last_name, phone, language, photo_file_id, photo_url, registered "
        "FROM users WHERE id=? AND registered=1", user_id,
    )
    if not profile_row:
        raise web.HTTPForbidden(text="Telegram profilingiz ro'yxatdan o'tmagan")
    profile = dict(profile_row)
    profile["avatar_url"] = profile.get("photo_url", "")
    return web.json_response({"user": profile, "session_token": _make_session(user_id)})


async def api_health(request: web.Request) -> web.Response:
    await request.app["database"].one("SELECT 1")
    return web.json_response({"status": "ok", "service": "filmsin-catalog-api"})
