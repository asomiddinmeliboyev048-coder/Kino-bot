-- FilmsIn Supabase PostgreSQL schema
CREATE TABLE IF NOT EXISTS users (
  id BIGINT PRIMARY KEY, name TEXT, joined TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  active SMALLINT NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS movies (
  code INTEGER PRIMARY KEY CHECK (code BETWEEN 100 AND 999),
  file_id TEXT NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('video', 'document')),
  title TEXT NOT NULL, norm TEXT NOT NULL, views INTEGER NOT NULL DEFAULT 0,
  description TEXT NOT NULL DEFAULT '', genre TEXT NOT NULL DEFAULT 'Boshqa',
  year INTEGER, duration TEXT NOT NULL DEFAULT '', poster_url TEXT NOT NULL DEFAULT '',
  is_featured SMALLINT NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS channels (chat_id BIGINT PRIMARY KEY, title TEXT, url TEXT);
CREATE INDEX IF NOT EXISTS idx_movies_norm ON movies(norm);
CREATE INDEX IF NOT EXISTS idx_movies_views ON movies(views DESC);
CREATE INDEX IF NOT EXISTS idx_movies_genre ON movies(genre);
CREATE INDEX IF NOT EXISTS idx_users_active ON users(active);

-- Only the backend database connection may read/write these private tables.
ALTER TABLE users ENABLE ROW LEVEL SECURITY;
ALTER TABLE movies ENABLE ROW LEVEL SECURITY;
ALTER TABLE channels ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE users, movies, channels FROM anon, authenticated;
