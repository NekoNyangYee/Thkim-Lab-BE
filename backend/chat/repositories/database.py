from contextlib import contextmanager
from pathlib import Path

import pymysql
from pymysql.cursors import DictCursor

from ..settings import MYSQL_DATABASE, MYSQL_HOST, MYSQL_PASSWORD, MYSQL_PORT, MYSQL_USER

INIT_SQL = Path(__file__).resolve().parents[1] / "init.sql"


class Database(pymysql.Connection):
    def execute(self, sql, parameters=None):
        cursor = self.cursor()
        cursor.execute(sql, parameters)
        return cursor

    def executemany(self, sql, parameters):
        with self.cursor() as cursor:
            return cursor.executemany(sql, parameters)


@contextmanager
def connection():
    db = Database(
        host=MYSQL_HOST, port=MYSQL_PORT, database=MYSQL_DATABASE, user=MYSQL_USER,
        password=MYSQL_PASSWORD, charset="utf8mb4", cursorclass=DictCursor,
        connect_timeout=5, read_timeout=10, write_timeout=10, autocommit=False,
    )
    try:
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def init_db():
    with connection() as db:
        for statement in INIT_SQL.read_text(encoding="utf-8").split(";"):
            if statement.strip():
                db.execute(statement)
