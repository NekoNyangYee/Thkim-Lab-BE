import time

from .accounts import effective_limits
from .chats import today
from .database import connection


def list_accounts(query, limit, offset):
    usage_date = today()
    with connection() as db:
        total = db.execute(
            "SELECT COUNT(*) AS total FROM accounts WHERE instr(username, %s) > 0", (query,)
        ).fetchone()["total"]
        rows = db.execute("""
            SELECT a.id, a.username, a.role, a.enabled, a.daily_request_limit, a.output_token_limit,
                   a.created_at, a.last_login_at, COALESCE(u.requests, 0) AS used,
                   (SELECT COUNT(*) FROM chats WHERE account_id = a.id) AS saved_chats,
                   (SELECT COUNT(*) FROM sessions WHERE account_id = a.id AND expires > %s) AS active_sessions
            FROM accounts a LEFT JOIN daily_usage u ON u.account_id = a.id AND u.day = %s
            WHERE instr(a.username, %s) > 0
            ORDER BY a.username LIMIT %s OFFSET %s
        """, (int(time.time()), usage_date, query, 2**64 - 1 if limit is None else limit, offset))
        items = []
        for row in rows:
            daily_limit, max_output_tokens = effective_limits(row)
            items.append({
                **dict(row),
                "enabled": bool(row["enabled"]),
                "daily_limit": daily_limit,
                "max_output_tokens": max_output_tokens,
                "used": row["used"] if daily_limit is not None else None,
            })
    return items, total, usage_date


def require_managed_user(db, account_id):
    row = db.execute(
        "SELECT role, enabled, daily_request_limit, output_token_limit FROM accounts WHERE id = %s FOR UPDATE",
        (account_id,),
    ).fetchone()
    if row is None:
        raise LookupError
    if row["role"] != "user":
        raise PermissionError
    return row


def update_account(account_id, changes):
    with connection() as db:
        current = require_managed_user(db, account_id)
        enabled = changes.get("enabled", current["enabled"])
        db.execute("""
            UPDATE accounts SET enabled = %s, daily_request_limit = %s, output_token_limit = %s WHERE id = %s
        """, (
            enabled,
            changes.get("daily_request_limit", current["daily_request_limit"]),
            changes.get("output_token_limit", current["output_token_limit"]),
            account_id,
        ))
        if not enabled:
            db.execute("DELETE FROM sessions WHERE account_id = %s", (account_id,))


def revoke_sessions(account_id):
    with connection() as db:
        require_managed_user(db, account_id)
        return db.execute("DELETE FROM sessions WHERE account_id = %s", (account_id,)).rowcount
