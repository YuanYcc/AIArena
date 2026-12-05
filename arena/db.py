"""数据库、事务序号和内容寻址存储。"""
import hashlib
import json
import os
import uuid
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

pool = None


def database_url():
    return os.environ["ARENA_DATABASE_URL"]


def open_pool():
    global pool
    pool = ConnectionPool(database_url(), min_size=1, max_size=12, open=True, kwargs={"row_factory": dict_row})
    pool.wait(timeout=12)


def connect():
    return pool.connection()


def migrate(conn):
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(402022)")
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migration (name text PRIMARY KEY)")
        applied = {r["name"] for r in conn.execute("SELECT name FROM schema_migration")}
        for path in sorted(Path(__file__).resolve().parents[1].joinpath("sql").glob("*.sql")):
            if path.name not in applied:
                conn.execute(path.read_text())
                conn.execute("INSERT INTO schema_migration VALUES (%s)", (path.name,))


def json_default(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(type(value).__name__)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False, default=json_default).encode()


def jsonb(value):
    return Jsonb(value, dumps=lambda item: canonical(item).decode())


def uid():
    return uuid.uuid4().hex


def sha(data):
    return hashlib.sha256(data).hexdigest()


def store_blob(conn, data):
    digest = sha(data)
    conn.execute("INSERT INTO blob(hash,body) VALUES (%s,%s) ON CONFLICT DO NOTHING", (digest, data))
    return digest


def revision(conn, *, write=False):
    clause = " FOR UPDATE" if write else ""
    return conn.execute("SELECT value FROM revision_clock WHERE singleton" + clause).fetchone()["value"]


def bump(conn):
    conn.execute("UPDATE revision_clock SET value=value+1 WHERE singleton")


def audit(conn, actor, action, reason, before, after):
    return conn.execute(
        """INSERT INTO audit(actor,operation,reason,before,after) VALUES (%s,%s,%s,%s,%s) RETURNING id""",
        (actor, action, reason, jsonb(before), jsonb(after)),
    ).fetchone()["id"]
