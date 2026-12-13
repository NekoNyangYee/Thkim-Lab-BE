import hashlib
import hmac
import re
import secrets
import time

from ..settings import DAILY_REQUESTS, SESSION_SECONDS, USER_MAX_TOKENS
from .database import connection

DUMMY_SALT = secrets.token_bytes(16)
USERNAME_PATTERN = r"^[a-z0-9][a-z0-9._-]{1,39}$"


def password_digest(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=1, maxmem=64 * 1024 * 1024).hex()


def encode_password(password):
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}:{password_digest(password, salt)}"


def issue_account(username, role):
    if not re.fullmatch(USERNAME_PATTERN, username):
        raise ValueError("Username must contain 2–40 lowercase letters, digits, dots, underscores or hyphens.")
    password = secrets.token_urlsafe(20)
    encoded = encode_password(password)
    with connection() as db:
        db.execute(
            "INSERT INTO accounts(username, password_hash, role, created_at) VALUES (%s, %s, %s, %s)",
            (username, encoded, role, int(time.time())),
        )
    return password


def provision_accounts(entries):
    prepared = [(username, role, encode_password(password)) for role, username, password in entries]
    with connection() as db:
        for username, role, encoded in prepared:
            existing = db.execute(
                "SELECT id FROM accounts WHERE username = %s FOR UPDATE", (username,)
            ).fetchone()
            if existing:
                db.execute(
                    "UPDATE accounts SET role = %s, password_hash = %s, enabled = 1 WHERE id = %s",
                    (role, encoded, existing["id"]),
                )
                db.execute("DELETE FROM sessions WHERE account_id = %s", (existing["id"],))
            else:
                db.execute(
                    "INSERT INTO accounts(username, password_hash, role, created_at) VALUES (%s, %s, %s, %s)",
                    (username, encoded, role, int(time.time())),
                )


def login(username, password):
    with connection() as db:
        account = db.execute("SELECT * FROM accounts WHERE username = %s", (username,)).fetchone()
        salt, expected = account["password_hash"].split(":") if account else (DUMMY_SALT.hex(), "0" * 128)
        valid = hmac.compare_digest(password_digest(password, bytes.fromhex(salt)), expected)
        if not (account and valid):
            return None
        db.begin()
        current = db.execute(
            "SELECT 1 FROM accounts WHERE id = %s AND password_hash = %s AND enabled = 1 FOR UPDATE",
            (account["id"], account["password_hash"]),
        ).fetchone()
        if not current:
            return None
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        db.execute("DELETE FROM sessions WHERE account_id = %s AND expires <= %s", (account["id"], now))
        db.execute("INSERT INTO sessions VALUES (%s, %s, %s)", (session_digest(token), account["id"], now + SESSION_SECONDS))
        db.execute("UPDATE accounts SET last_login_at = %s WHERE id = %s", (now, account["id"]))
        return token


def session_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def session_account(token):
    if not token or len(token) > 100:
        return None
    with connection() as db:
        return db.execute("""
            SELECT a.id, a.username, a.role, a.daily_request_limit, a.output_token_limit
            FROM sessions s JOIN accounts a ON s.account_id = a.id
            WHERE s.digest = %s AND s.expires > %s AND a.enabled = 1
        """, (session_digest(token), int(time.time()))).fetchone()


def logout(token):
    if token:
        with connection() as db:
            db.execute("DELETE FROM sessions WHERE digest = %s", (session_digest(token),))


def effective_limits(account):
    if account["role"] == "admin":
        return None, None
    return (
        account["daily_request_limit"] or DAILY_REQUESTS,
        account["output_token_limit"] or USER_MAX_TOKENS,
    )
