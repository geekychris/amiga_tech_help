"""One-shot migration: move aux tables from knowledge.sqlite to auth.sqlite.

Before: users/audit_log/llm_log/annotations/feature_flags/advise_feedback
        all lived in processed/knowledge.sqlite.
After:  same tables live in processed/auth.sqlite, isolated from any
        corpus-rebuild script.

The migration is safe + idempotent:
  - takes a snapshot of both DBs into processed/backups/pre-split/
  - ATTACHes the source DB and COPIES rows into the new DB
  - DROPs the old tables from knowledge.sqlite (only after the copy
    finished cleanly)

Re-running on an already-split DB is a no-op. Tables missing from
knowledge.sqlite (because a previous rebuild wiped them) are simply
skipped, and the existing auth.sqlite is left alone.

Run from the container or local dev:

    python3 -m api.db_split
"""
from __future__ import annotations
import sqlite3
import sys
from pathlib import Path

from .db import DB_PATH, AUTH_DB_PATH, connect_auth
from . import db_backup


# Tables that move. Order matters when there are FK references, but in
# this DB the aux tables don't reference each other.
AUX_TABLES = (
    "users",
    "audit_log",
    "feature_flags",
    "llm_log",
    "annotations",
    "advise_feedback",
)


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    r = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,)).fetchone()
    return r is not None


def _row_count(conn: sqlite3.Connection, name: str) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]


def _copy_table(src: sqlite3.Connection, dst: sqlite3.Connection,
                name: str) -> int:
    """Copy schema (CREATE TABLE) + every row from src to dst. Returns
    rows-copied. Assumes the destination table doesn't already exist."""
    schema = src.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
        (name,)).fetchone()[0]
    dst.execute(schema)
    # Indexes too.
    for r in src.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? "
        "AND sql IS NOT NULL", (name,)
    ):
        try:
            dst.execute(r[0])
        except sqlite3.OperationalError:
            # Index already there from a prior partial run.
            pass

    cols = [c[1] for c in src.execute(f"PRAGMA table_info({name})")]
    if not cols:
        return 0
    col_list = ", ".join(cols)
    placeholders = ", ".join("?" * len(cols))
    n = 0
    for r in src.execute(f"SELECT {col_list} FROM {name}"):
        dst.execute(
            f"INSERT INTO {name} ({col_list}) VALUES ({placeholders})", r)
        n += 1
    return n


def split() -> dict[str, int]:
    """Perform the migration. Returns {table: rows_moved}."""
    if not DB_PATH.exists():
        print(f"  no source DB at {DB_PATH} — nothing to migrate")
        return {}

    # Belt-and-suspenders before any modification.
    db_backup.snapshot(stamp="pre-split")

    src = sqlite3.connect(DB_PATH)
    src.row_factory = sqlite3.Row
    dst = connect_auth()

    moved: dict[str, int] = {}
    try:
        for name in AUX_TABLES:
            if not _table_exists(src, name):
                print(f"  skip {name}: not in source DB")
                continue
            if _table_exists(dst, name):
                # If the auth DB has the table already, only copy rows the
                # source has that aren't already in the destination by id.
                # Simpler policy: don't double-up. Skip if destination
                # already has rows.
                if _row_count(dst, name) > 0:
                    print(f"  skip {name}: {_row_count(dst, name)} rows already in auth.sqlite")
                    continue
                # Empty existing destination → drop and recreate from src.
                dst.execute(f"DROP TABLE IF EXISTS {name}")
            n = _copy_table(src, dst, name)
            dst.commit()
            print(f"  moved {name}: {n} rows")
            moved[name] = n
            # Only drop from source after the destination copy is committed.
            src.execute(f"DROP TABLE IF EXISTS {name}")
            src.commit()
        # Also drop any aux-table indexes left behind on the source.
        for r in src.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name=''"
        ):
            src.execute(f"DROP INDEX IF EXISTS {r[0]}")
        src.commit()
    finally:
        src.close()
        dst.close()
    return moved


def main(argv: list[str]) -> int:
    print(f"source: {DB_PATH}")
    print(f"dest:   {AUTH_DB_PATH}")
    print()
    moved = split()
    print()
    if not moved:
        print("nothing to do — already split or no aux tables present")
    else:
        total = sum(moved.values())
        print(f"moved {total} row(s) across {len(moved)} table(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
