import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from .repositories.database import connection, init_db


TABLES = (
    ("accounts", ("id", "username", "password_hash", "role", "enabled", "daily_request_limit",
                  "output_token_limit", "created_at", "last_login_at")),
    ("chats", ("id", "account_id", "title", "updated")),
    ("messages", ("id", "chat_id", "role", "content")),
    ("daily_usage", ("account_id", "day", "requests")),
)


def migrate(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as source:
        if source.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise SystemExit("SQLite integrity check failed.")
        source.execute("BEGIN")
        counts = {}
        with connection() as destination:
            if destination.execute("SELECT 1 FROM accounts LIMIT 1").fetchone():
                raise SystemExit("Import requires an empty MySQL database.")
            for table, columns in TABLES:
                existing = {row[1] for row in source.execute(f"PRAGMA table_info({table})")}
                projection = [name if name in existing else "1" if name == "enabled" else "NULL" for name in columns]
                rows = source.execute(f"SELECT {', '.join(projection)} FROM {table}")
                sql = f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join(['%s'] * len(columns))})"
                counts[table] = 0
                while batch := rows.fetchmany(500):
                    counts[table] += destination.executemany(sql, batch)
        return counts


def main():
    parser = argparse.ArgumentParser(description="Import a SQLite snapshot into an empty MySQL database.")
    parser.add_argument("snapshot", type=Path)
    args = parser.parse_args()
    init_db()
    for table, count in migrate(args.snapshot).items():
        print(f"{table}: {count}")


if __name__ == "__main__":
    main()
