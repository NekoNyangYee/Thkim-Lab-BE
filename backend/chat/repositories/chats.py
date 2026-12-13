import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from .accounts import effective_limits
from .database import connection

SEOUL = timezone(timedelta(hours=9))


def list_chats(account_id):
    with connection() as db:
        return [dict(row) for row in db.execute(
            "SELECT id, title, updated FROM chats WHERE account_id = %s ORDER BY updated DESC, id DESC", (account_id,)
        )]


def load_chat(account_id, chat_id):
    with connection() as db:
        chat = db.execute("SELECT id, title FROM chats WHERE account_id = %s AND id = %s", (account_id, chat_id)).fetchone()
        if chat is None:
            return None
        messages = db.execute(
            "SELECT role, content FROM messages WHERE chat_id = %s ORDER BY id", (chat_id,)
        )
        return {**dict(chat), "messages": [dict(row) for row in messages]}


def delete_chat(account_id, chat_id):
    with connection() as db:
        owned = db.execute(
            "SELECT 1 FROM chats WHERE account_id = %s AND id = %s FOR UPDATE", (account_id, chat_id)
        ).fetchone()
        if not owned:
            return False
        db.execute("DELETE FROM messages WHERE chat_id = %s", (chat_id,))
        db.execute("DELETE FROM chats WHERE account_id = %s AND id = %s", (account_id, chat_id))
        return True


def today():
    return datetime.now(SEOUL).date().isoformat()


def used_today(account_id):
    with connection() as db:
        row = db.execute("SELECT requests FROM daily_usage WHERE account_id = %s AND day = %s", (account_id, today())).fetchone()
        return row["requests"] if row else 0


def begin_chat(account, chat_id, content):
    with connection() as db:
        account = db.execute("""
            SELECT id, role, daily_request_limit, output_token_limit FROM accounts
            WHERE id = %s AND enabled = 1 FOR UPDATE
        """, (account["id"],)).fetchone()
        if account is None:
            return None, "로그인 세션이 만료됐어요. 다시 로그인해 주세요.", None
        if chat_id and not db.execute(
            "SELECT 1 FROM chats WHERE id = %s AND account_id = %s FOR UPDATE", (chat_id, account["id"])
        ).fetchone():
            return None, "대화를 찾을 수 없어요.", None
        daily_limit, max_tokens = effective_limits(account)
        if daily_limit is not None:
            day = today()
            db.execute("""
                INSERT INTO daily_usage (account_id, day, requests) VALUES (%s, %s, 0)
                ON DUPLICATE KEY UPDATE requests = requests
            """, (account["id"], day))
            usage = db.execute("""
                SELECT requests FROM daily_usage WHERE account_id = %s AND day = %s FOR UPDATE
            """, (account["id"], day)).fetchone()
            if usage["requests"] >= daily_limit:
                return None, "오늘의 채팅 한도를 모두 사용했어요.", None
            db.execute("""
                UPDATE daily_usage SET requests = requests + 1 WHERE account_id = %s AND day = %s
            """, (account["id"], day))
        now = time.time_ns()
        if chat_id is None:
            chat_id = uuid4().hex
            title = " ".join(content.split())[:56]
            db.execute("INSERT INTO chats (id, account_id, title, updated) VALUES (%s, %s, %s, %s)",
                       (chat_id, account["id"], title, now))
        else:
            db.execute("UPDATE chats SET updated = %s WHERE id = %s", (now, chat_id))
        db.execute("INSERT INTO messages(chat_id, role, content) VALUES (%s, 'user', %s)", (chat_id, content))
        return chat_id, None, max_tokens


def save_reply(chat_id, content):
    if content:
        with connection() as db:
            db.execute("""
                INSERT INTO messages(chat_id, role, content)
                SELECT id, 'assistant', %s FROM chats WHERE id = %s
            """, (content, chat_id))
