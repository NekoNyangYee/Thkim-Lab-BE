import hashlib
import hmac
import re
import secrets
import time

from ..settings import SESSION_SECONDS
from .database import connection

DUMMY_SALT = secrets.token_bytes(16)


def password_digest(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=1, maxmem=64 * 1024 * 1024).hex()


def issue_account(username, role):
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,39}", username):
        raise ValueError("Username must contain 2–40 lowercase letters, digits, dots, underscores or hyphens.")
    password = secrets.token_urlsafe(20)
    salt = secrets.token_bytes(16)
    encoded = f"{salt.hex()}:{password_digest(password, salt)}"
    with connection() as db:
        db.execute("INSERT INTO accounts(username, password_hash, role) VALUES (?, ?, ?)", (username, encoded, role))
    return password


def login(username, password):
    with connection() as db:
        account = db.execute("SELECT * FROM accounts WHERE username = ?", (username,)).fetchone()
        salt, expected = account["password_hash"].split(":") if account else (DUMMY_SALT.hex(), "0" * 128)
        valid = hmac.compare_digest(password_digest(password, bytes.fromhex(salt)), expected)
        if not (account and valid):
            return None
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        db.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
        db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (session_digest(token), account["id"], now + SESSION_SECONDS))
        return token


def session_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def session_account(token):
    if not token or len(token) > 100:
        return None
    with connection() as db:
        return db.execute("""
            SELECT a.id, a.username, a.role FROM sessions s JOIN accounts a ON s.account_id = a.id
            WHERE s.digest = ? AND s.expires > ?
        """, (session_digest(token), int(time.time()))).fetchone()


def logout(token):
    if token:
        with connection() as db:
            db.execute("DELETE FROM sessions WHERE digest = ?", (session_digest(token),))
