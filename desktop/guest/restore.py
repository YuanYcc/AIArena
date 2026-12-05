"""Validate a trusted archive in a side database before switching."""
import fcntl
import io
from pathlib import Path
import secrets
import shutil
import sys
import tempfile

from psycopg import sql

from arena import db
from .supervisor import STATE, pg, start_database


def check_database(name):
    result = pg("psql", "-AtX", "-d", name, "-v", "ON_ERROR_STOP=1",
                "-c", "SELECT name FROM schema_migration ORDER BY name", user="arena", capture_output=True)
    imported = set(result.stdout.decode().splitlines())
    built_in = {path.name for path in Path(db.__file__).resolve().parents[1].joinpath("sql").glob("*.sql")}
    if not any(x.startswith("001_") for x in imported) or not imported.issubset(built_in):
        raise ValueError("The backup's schema is not supported by this version")
    pg("psql", "-X", "-d", name, "-v", "ON_ERROR_STOP=1", "-c", """
       SELECT 1 FROM model LIMIT 1;
       SELECT 1 FROM event LIMIT 1;
       SELECT 1 FROM result LIMIT 1;
       UPDATE live_control SET stopped=true;
       DELETE FROM admin_session;
       UPDATE job SET state='queued',owner=NULL,lease_until=NULL,progress=NULL WHERE state='leased';
       UPDATE worker SET enabled=false;
    """, stdout=sys.stderr)


def swap_database(new_name, prior):
    command = sql.SQL("BEGIN; ALTER DATABASE arena RENAME TO {}; ALTER DATABASE {} RENAME TO arena; COMMIT")
    pg("psql", "-X", "-d", "postgres", "-v", "ON_ERROR_STOP=1",
       "-c", command.format(sql.Identifier(prior), sql.Identifier(new_name)).as_string(), stdout=sys.stderr)


def run():
    stream: io.BufferedReader = sys.stdin.buffer
    if stream.peek(5)[:5] != b"PGDMP":
        raise ValueError("Not a PostgreSQL custom-format database dump")
    with (STATE / "desktop.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        start_database()
        try:
            nonce = secrets.token_hex(8)
            target, prior = "arena_restore_" + nonce, "arena_prior_" + nonce
            pg("createdb", "--owner=arena", target)
            swapped = False
            try:
                with tempfile.TemporaryFile() as local:
                    shutil.copyfileobj(stream, local)
                    local.seek(0)
                    pg("pg_restore", "--no-owner", "--no-privileges", "--exit-on-error",
                       "--dbname=" + target, user="arena", stdin=local)
                check_database(target)
                swap_database(target, prior)
                swapped = True
                print("Prior database retained:", prior)
            finally:
                if not swapped:
                    pg("dropdb", "--if-exists", target, check=False)
        finally:
            pg("pg_ctlcluster", "17", "main", "stop", "--mode", "fast", user="root", check=False)


if __name__ == "__main__":
    # Connect over the root-managed Unix socket as OS user postgres for maintenance.
    run()
