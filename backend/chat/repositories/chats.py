import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from ..settings import DAILY_REQUESTS
from .database import connection

SEOUL = timezone(timedelta(hours=9))


def list_chats(account_id):
    with connection() as db:
        return [dict(row) for row in db.execute(
            "SELECT id, title, updated FROM chats WHERE account_id = ? ORDER BY updated DESC, rowid DESC", (account_id,)
        )]


def load_chat(account_id, chat_id):
    with connection() as db:
        chat = db.execute("SELECT id, title FROM chats WHERE account_id = ? AND id = ?", (account_id, chat_id)).fetchone()
        if chat is None:
            return None
        messages = db.execute(
            "SELECT role, content FROM messages WHERE chat_id = ? ORDER BY id", (chat_id,)
        )
        return {**dict(chat), "messages": [dict(row) for row in messages]}


def delete_chat(account_id, chat_id):
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        owned = db.execute(
            "SELECT 1 FROM chats WHERE account_id = ? AND id = ?", (account_id, chat_id)
        ).fetchone()
        if not owned:
            return False
        db.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
        db.execute("DELETE FROM chats WHERE account_id = ? AND id = ?", (account_id, chat_id))
        return True


def today():
    return datetime.now(SEOUL).date().isoformat()


def used_today(account_id):
    with connection() as db:
        row = db.execute("SELECT requests FROM daily_usage WHERE account_id = ? AND day = ?", (account_id, today())).fetchone()
        return row["requests"] if row else 0


def begin_chat(account, chat_id, content):
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if chat_id and not db.execute(
            "SELECT 1 FROM chats WHERE id = ? AND account_id = ?", (chat_id, account["id"])
        ).fetchone():
            return None, "대화를 찾을 수 없어요."
        if account["role"] == "user":
            result = db.execute("""
                INSERT INTO daily_usage (account_id, day, requests) VALUES (?, ?, 1)
                ON CONFLICT(account_id, day) DO UPDATE SET requests = requests + 1
                WHERE requests < ?
            """, (account["id"], today(), DAILY_REQUESTS))
            if result.rowcount == 0:
                return None, "오늘의 채팅 한도를 모두 사용했어요."
        now = time.time_ns()
        if chat_id is None:
            chat_id = uuid4().hex
            title = " ".join(content.split())[:56]
            db.execute("INSERT INTO chats VALUES (?, ?, ?, ?)", (chat_id, account["id"], title, now))
        else:
            db.execute("UPDATE chats SET updated = ? WHERE id = ?", (now, chat_id))
        db.execute("INSERT INTO messages(chat_id, role, content) VALUES (?, 'user', ?)", (chat_id, content))
        return chat_id, None


def save_reply(chat_id, content):
    if content:
        with connection() as db:
            db.execute("""
                INSERT INTO messages(chat_id, role, content)
                SELECT id, 'assistant', ? FROM chats WHERE id = ?
            """, (content, chat_id))
