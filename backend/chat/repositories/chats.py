import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from .accounts import effective_limits
from .database import connection
from ..core.model_registry import canonical_model_id

SEOUL = timezone(timedelta(hours=9))


def list_chats(account_id):
    with connection() as db:
        return [{**row, "model_id": canonical_model_id(row["model_id"])} for row in db.execute("""
            SELECT c.id, c.title, c.updated, s.model_id FROM chats c
            LEFT JOIN chat_model_selection s ON s.chat_id = c.id
            WHERE c.account_id = %s ORDER BY c.updated DESC, c.id DESC
        """, (account_id,))]


def load_chat(account_id, chat_id, *, context_limit=None):
    with connection() as db:
        chat = db.execute("""SELECT c.id, c.title, s.model_id FROM chats c
            LEFT JOIN chat_model_selection s ON s.chat_id = c.id WHERE c.account_id = %s AND c.id = %s""", (account_id, chat_id)).fetchone()
        if chat is None:
            return None
        if context_limit is not None:
            messages = reversed(db.execute(
                "SELECT role, content FROM messages WHERE chat_id = %s ORDER BY id DESC LIMIT %s",
                (chat_id, context_limit),
            ).fetchall())
        else:
            messages = db.execute("""
                SELECT m.role, m.content, t.message_id IS NOT NULL AS truncated
                FROM messages m LEFT JOIN truncated_replies t ON t.message_id = m.id
                WHERE m.chat_id = %s ORDER BY m.id
            """, (chat_id,))
        history = []
        for row in messages:
            if row.pop("truncated", False):
                row["truncated"] = True
            history.append(row)
        return {**dict(chat), "model_id": canonical_model_id(chat["model_id"]), "messages": history}


def save_model_selection(db, chat_id, model_id):
    db.execute("""INSERT INTO chat_model_selection (chat_id, model_id) VALUES (%s, %s)
                  ON DUPLICATE KEY UPDATE model_id = VALUES(model_id)""", (chat_id, model_id))


def select_model(account_id, chat_id, model_id):
    with connection() as db:
        if not db.execute("SELECT id FROM chats WHERE id = %s AND account_id = %s FOR UPDATE", (chat_id, account_id)).fetchone():
            return False
        save_model_selection(db, chat_id, canonical_model_id(model_id))
        return True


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


def used_today(account_id, day=None):
    with connection() as db:
        row = db.execute("SELECT requests FROM daily_usage WHERE account_id = %s AND day = %s", (account_id, day or today())).fetchone()
        return row["requests"] if row else 0


def accepted_request(account_id, request_id):
    with connection() as db:
        return db.execute("""
            SELECT chat_id, fingerprint FROM chat_requests WHERE account_id = %s AND request_id = %s
        """, (account_id, request_id)).fetchone()


def charge_daily(db, account, daily_limit):
    day = today()
    db.execute("""
        INSERT INTO daily_usage (account_id, day, requests) VALUES (%s, %s, 0)
        ON DUPLICATE KEY UPDATE requests = requests
    """, (account["id"], day))
    usage = db.execute("""
        SELECT requests FROM daily_usage WHERE account_id = %s AND day = %s FOR UPDATE
    """, (account["id"], day)).fetchone()
    if usage["requests"] >= daily_limit:
        return False
    db.execute("""
        UPDATE daily_usage SET requests = requests + 1 WHERE account_id = %s AND day = %s
    """, (account["id"], day))
    return True


def begin_chat(account, chat_id, content, request_id=None, fingerprint=None, *, charge=True, regenerate=False, model_id=None):
    with connection() as db:
        account = db.execute("""
            SELECT id, role, daily_request_limit, output_token_limit FROM accounts
            WHERE id = %s AND enabled = 1 FOR UPDATE
        """, (account["id"],)).fetchone()
        if account is None:
            return None, "로그인 세션이 만료됐어요. 다시 로그인해 주세요.", None, False
        if request_id:
            existing = db.execute("""
                SELECT chat_id, fingerprint FROM chat_requests WHERE account_id = %s AND request_id = %s
            """, (account["id"], request_id)).fetchone()
            if existing:
                error = None if existing["fingerprint"] == fingerprint else "요청 식별자가 이미 사용됐어요."
                return existing["chat_id"], error, None, True
        if chat_id and not db.execute(
            "SELECT 1 FROM chats WHERE id = %s AND account_id = %s FOR UPDATE", (chat_id, account["id"])
        ).fetchone():
            return None, "대화를 찾을 수 없어요.", None, False
        if regenerate:
            latest = db.execute("""
                SELECT content FROM messages WHERE chat_id = %s AND role = 'user' ORDER BY id DESC LIMIT 1
            """, (chat_id,)).fetchone()
            if not latest or latest["content"] != content:
                return None, "다시 생성할 질문을 찾을 수 없어요.", None, False
        daily_limit, max_tokens = effective_limits(account)
        if charge and daily_limit is not None and not charge_daily(db, account, daily_limit):
            return None, "오늘의 채팅 한도를 모두 사용했어요.", None, False
        now = time.time_ns()
        if chat_id is None:
            chat_id = uuid4().hex
            title = " ".join(content.split())[:56]
            db.execute("INSERT INTO chats (id, account_id, title, updated) VALUES (%s, %s, %s, %s)",
                       (chat_id, account["id"], title, now))
        else:
            db.execute("UPDATE chats SET updated = %s WHERE id = %s", (now, chat_id))
        if model_id:
            save_model_selection(db, chat_id, canonical_model_id(model_id))
        if not regenerate:
            db.execute("INSERT INTO messages(chat_id, role, content) VALUES (%s, 'user', %s)", (chat_id, content))
        if request_id:
            db.execute("""
                INSERT INTO chat_requests (account_id, request_id, chat_id, fingerprint) VALUES (%s, %s, %s, %s)
            """, (account["id"], request_id, chat_id, fingerprint))
        return chat_id, None, max_tokens, False


def save_reply(chat_id, content, replace=False, *, truncated=False):
    if content:
        with connection() as db:
            message_id = None
            if replace:
                if not db.execute("SELECT id FROM chats WHERE id = %s FOR UPDATE", (chat_id,)).fetchone():
                    return
                latest = db.execute("""
                    SELECT id, role FROM messages WHERE chat_id = %s ORDER BY id DESC LIMIT 1 FOR UPDATE
                """, (chat_id,)).fetchone()
                if latest and latest["role"] == "assistant":
                    db.execute("UPDATE messages SET content = %s WHERE id = %s", (content, latest["id"]))
                    message_id = latest["id"]
            if message_id is None:
                inserted = db.execute("""
                    INSERT INTO messages(chat_id, role, content)
                    SELECT id, 'assistant', %s FROM chats WHERE id = %s
                """, (content, chat_id))
                if not inserted.rowcount:
                    return
                message_id = inserted.lastrowid
            if truncated:
                db.execute("""
                    INSERT INTO truncated_replies(message_id) VALUES (%s)
                    ON DUPLICATE KEY UPDATE message_id = message_id
                """, (message_id,))
            elif replace:
                db.execute("DELETE FROM truncated_replies WHERE message_id = %s", (message_id,))
