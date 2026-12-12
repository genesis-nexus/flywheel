"""PostgreSQL-backed orchestration image. Use with Python 3.12+ and psycopg 3."""
import argparse
from contextlib import contextmanager, closing
import hashlib
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

import psycopg

TABLE = "flywheel_orchestration_v1"
LIMIT = 64 * 1024 * 1024


def connection():
    return psycopg.connect(os.environ["FLYWHEEL_ORCHESTRATION_DSN"], connect_timeout=5,
                           options="-c lock_timeout=12000 -c idle_in_transaction_session_timeout=45000")


def space():
    name = os.environ["FLYWHEEL_ORCHESTRATION_SPACE"]
    if not name or len(name) > 128:
        raise ValueError("Invalid orchestration space")
    return name


def snapshot(path):
    if path.stat().st_size > LIMIT:
        raise ValueError("Orchestration image exceeds the pilot limit")
    return path.read_bytes()


def verify(path):
    with closing(sqlite3.connect(path)) as db:
        if db.execute("pragma integrity_check").fetchone() != ("ok",):
            raise ValueError("Database integrity check failed")
        tables = [r[0] for r in db.execute("select name from sqlite_schema where type='table' order by name")]
        return {t: db.execute('select count(*) from "' + t.replace('"','""') + '"').fetchone()[0] for t in tables}


@contextmanager
def transaction():
    with connection() as pg, tempfile.TemporaryDirectory(prefix="flywheel-tx-") as tmp:
        row = pg.execute(f"SELECT image FROM {TABLE} WHERE space=%s FOR UPDATE", (space(),)).fetchone()
        if row is None:
            raise ValueError("Initialize the orchestration space before starting replicas")
        path = Path(tmp) / "state.sqlite"
        original = bytes(row[0])
        path.write_bytes(original)
        yield path
        if Path(str(path) + "-wal").exists():
            raise ValueError("Close all SQLite writers before commit")
        changed = snapshot(path)
        if changed != original:
            pg.execute(f"UPDATE {TABLE} SET image=%s,revision=revision+1 WHERE space=%s", (changed, space()))


def initialize(source):
    with tempfile.TemporaryDirectory() as tmp, connection() as pg:
        path = Path(tmp) / "seed.sqlite"
        with closing(sqlite3.connect(path)) as dst:
            if source:
                with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as src:
                    src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
            if source is None:
                dst.execute("PRAGMA user_version=0")
        counts = verify(path)
        data = snapshot(path)
        pg.execute(f"CREATE TABLE IF NOT EXISTS {TABLE} (space text PRIMARY KEY, revision bigint NOT NULL, image bytea NOT NULL)")
        pg.execute(f"INSERT INTO {TABLE} VALUES (%s,0,%s)", (space(), data))
        return counts, hashlib.sha256(data).hexdigest()


def export(destination):
    with connection() as pg:
        revision, image = pg.execute(f"SELECT revision,image FROM {TABLE} WHERE space=%s", (space(),)).fetchone()
    # Exclusive creation preserves previous backups.
    with os.fdopen(os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(image)
        out.flush()
        os.fsync(out.fileno())
    return revision, hashlib.sha256(image).hexdigest(), verify(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("bridge")
    commands.add_parser("initialize").add_argument("--source", type=Path)
    commands.add_parser("export").add_argument("destination", type=Path)
    args = parser.parse_args()
    if args.command == "bridge":
        with transaction() as path:
            print(path, flush=True)
            if sys.stdin.readline() != "commit\n":
                raise ValueError("Transaction rolled back")
        print("committed", flush=True)
    elif args.command == "initialize":
        print(initialize(args.source))
    else:
        print(export(args.destination))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit("Orchestration transaction failed (" + type(error).__name__ + ")")
