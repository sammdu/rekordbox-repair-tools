from __future__ import annotations

from contextlib import closing, contextmanager
from hashlib import sha256
from itertools import islice
from pathlib import Path

from pyrekordbox.utils import deobfuscate as decode_key
from sqlcipher3 import dbapi2 as sqlite3


BUNDLED_KEY_DATA = bytes.fromhex(
    "dc5c179c2bb1523cb46ce896ebf63bc30365654e9314ffe7d0f014e458bc06ffb"
    "12c61ae63d43c02e510fa99a6ea07e9500b5c549c08daa4feb426ff12dc3aace"
    "44d06ef3e891d09fc79"
)
KEY_MASK = sha256(b"rekordbox-repair").digest()
DEFAULT_KEY = decode_key(
    bytes(value ^ KEY_MASK[index % len(KEY_MASK)] for index, value in enumerate(BUNDLED_KEY_DATA))
)
READ_ERRORS = (sqlite3.Error, UnicodeError)
SCHEMA_QUERY = "SELECT type,name,tbl_name,rootpage,sql FROM sqlite_schema ORDER BY type DESC,name"


def quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def connect(path: Path, key: str, readonly: bool = True):
    target = path.resolve().as_uri() + "?mode=ro&immutable=1" if readonly else str(path)
    db = sqlite3.connect(target, uri=readonly)
    try:
        db.execute("PRAGMA key='" + key.replace("'", "''") + "'")
    except sqlite3.Error:
        db.close()
        raise
    return db


class ReadSession:
    """Reuse a read-only connection until a query fails."""

    def __init__(self, path: Path, key: str):
        self.path = path
        self.key = key
        self.connection = None

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()

    def close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    @contextmanager
    def query(self, sql: str, parameters=()):
        try:
            if self.connection is None:
                self.connection = connect(self.path, self.key)
            with closing(self.connection.execute(sql, parameters)) as cursor:
                yield cursor
        except READ_ERRORS:
            self.close()
            raise

    def fetch(self, sql: str, parameters=()):
        with self.query(sql, parameters) as cursor:
            return cursor.fetchall()

    def check(self, sql: str, parameters=()):
        try:
            return {"ok": True, "rows": [list(row) for row in self.fetch(sql, parameters)]}
        except READ_ERRORS as error:
            return {"ok": False, "error": f"{type(error).__name__}: {error}"}


def writable_columns(execute, table: str) -> list[str]:
    return [row[1] for row in execute(f"PRAGMA table_info({quote(table)})")]


def insert_rows(db, table: str, names: list[str], rows, batch_size: int = 500) -> int:
    sql = (
        f"INSERT INTO {quote(table)} ({','.join(quote(name) for name in names)}) "
        f"VALUES ({','.join('?' for _ in names)})"
    )
    count = 0
    remaining = iter(rows)
    while batch := [tuple(row) for row in islice(remaining, batch_size)]:
        db.executemany(sql, batch)
        count += len(batch)
    return count
