import sqlite3
from contextlib import contextmanager

from ..settings import DB


@contextmanager
def connection():
    db = sqlite3.connect(DB, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    try:
        with db:
            yield db
    finally:
        db.close()


def init_db():
    DB.parent.mkdir(parents=True, exist_ok=True)
    with connection() as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('admin', 'user'))
            );
            CREATE TABLE IF NOT EXISTS sessions (
                digest TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id),
                expires INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chats (
                id TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id),
                title TEXT NOT NULL, updated INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS chats_owner ON chats(account_id, updated DESC);
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY, chat_id TEXT NOT NULL REFERENCES chats(id),
                role TEXT NOT NULL, content TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS messages_chat ON messages(chat_id, id);
            CREATE TABLE IF NOT EXISTS daily_usage (
                account_id INTEGER REFERENCES accounts(id), day TEXT, requests INTEGER NOT NULL,
                PRIMARY KEY(account_id, day)
            );
        """)
