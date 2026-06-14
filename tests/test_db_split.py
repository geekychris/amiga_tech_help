"""Tests for the one-shot knowledge → auth DB split migration."""
from __future__ import annotations
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture
def staged(tmp_path, monkeypatch):
    """A processed/ tree with a 'pre-split' knowledge.sqlite that has the
    aux tables in it. Patches db_split's PATH constants so the migration
    works on the temp tree."""
    processed = tmp_path / "processed"
    processed.mkdir()
    knowledge = processed / "knowledge.sqlite"
    auth      = processed / "auth.sqlite"

    # Seed knowledge.sqlite with aux tables + a corpus table so we can
    # verify the corpus table is NOT moved.
    c = sqlite3.connect(knowledge)
    c.executescript("""
        CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT,
                            password_hash TEXT);
        CREATE TABLE audit_log (id INTEGER PRIMARY KEY, ts INTEGER, path TEXT);
        CREATE TABLE feature_flags (name TEXT PRIMARY KEY, enabled INTEGER);
        CREATE TABLE llm_log (id INTEGER PRIMARY KEY, ts INTEGER, query TEXT);
        CREATE TABLE annotations (id INTEGER PRIMARY KEY, refdes TEXT, body TEXT);
        CREATE TABLE advise_feedback (id INTEGER PRIMARY KEY, vote TEXT);
        CREATE TABLE sections (id INTEGER PRIMARY KEY, text TEXT);
        CREATE INDEX idx_audit_ts ON audit_log(ts);
    """)
    c.execute("INSERT INTO users (username, password_hash) VALUES (?,?)",
              ("admin", "hash"))
    c.execute("INSERT INTO audit_log (ts, path) VALUES (?,?)", (1, "/x"))
    c.execute("INSERT INTO feature_flags (name, enabled) VALUES (?, ?)",
              ("feature.x", 1))
    c.execute("INSERT INTO sections (text) VALUES ('keep me — corpus row')")
    c.commit()
    c.close()

    from api import db, db_split, db_backup
    monkeypatch.setattr(db,        "DB_PATH",      knowledge)
    monkeypatch.setattr(db,        "AUTH_DB_PATH", auth)
    monkeypatch.setattr(db_split,  "DB_PATH",      knowledge)
    monkeypatch.setattr(db_split,  "AUTH_DB_PATH", auth)
    monkeypatch.setattr(db_split,  "connect_auth", lambda: (
        lambda c: (setattr(c, "row_factory", sqlite3.Row), c)[1]
    )(sqlite3.connect(auth)))
    monkeypatch.setattr(db_backup, "PROCESSED",    processed)
    monkeypatch.setattr(db_backup, "BACKUP_ROOT",  processed / "backups")
    return knowledge, auth, db_split


def test_moves_aux_tables(staged):
    knowledge, auth, db_split = staged
    moved = db_split.split()
    assert moved["users"] == 1
    assert moved["audit_log"] == 1
    assert moved["feature_flags"] == 1
    # auth.sqlite now has the data
    a = sqlite3.connect(auth)
    assert a.execute("SELECT username FROM users").fetchone()[0] == "admin"
    assert a.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 1


def test_drops_aux_from_knowledge(staged):
    knowledge, auth, db_split = staged
    db_split.split()
    k = sqlite3.connect(knowledge)
    # Aux tables are gone from knowledge.sqlite
    tbls = {r[0] for r in k.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "users" not in tbls
    assert "audit_log" not in tbls
    assert "feature_flags" not in tbls
    # …but the corpus 'sections' table is untouched
    assert "sections" in tbls
    assert k.execute("SELECT COUNT(*) FROM sections").fetchone()[0] == 1


def test_idempotent(staged):
    knowledge, auth, db_split = staged
    a = db_split.split()
    b = db_split.split()
    assert sum(a.values()) > 0
    assert sum(b.values()) == 0      # nothing new to move


def test_indexes_carried_over(staged):
    knowledge, auth, db_split = staged
    db_split.split()
    a = sqlite3.connect(auth)
    ixs = {r[0] for r in a.execute(
        "SELECT name FROM sqlite_master WHERE type='index'")}
    assert "idx_audit_ts" in ixs


def test_takes_pre_split_snapshot(staged):
    knowledge, auth, db_split = staged
    from api import db_backup
    db_split.split()
    assert "pre-split" in [s.name for s in db_backup.list_snapshots()]


def test_no_source_db_is_noop(tmp_path, monkeypatch):
    """If knowledge.sqlite doesn't exist at all, split() returns empty
    dict and doesn't fail."""
    processed = tmp_path / "processed"
    processed.mkdir()
    from api import db, db_split, db_backup
    monkeypatch.setattr(db,        "DB_PATH",      processed / "knowledge.sqlite")
    monkeypatch.setattr(db,        "AUTH_DB_PATH", processed / "auth.sqlite")
    monkeypatch.setattr(db_split,  "DB_PATH",      processed / "knowledge.sqlite")
    monkeypatch.setattr(db_backup, "PROCESSED",    processed)
    monkeypatch.setattr(db_backup, "BACKUP_ROOT",  processed / "backups")
    assert db_split.split() == {}


def test_skips_destination_with_existing_rows(staged):
    """If auth.sqlite already has rows for a table, don't double-up."""
    knowledge, auth, db_split = staged
    # Pre-seed auth.sqlite with a `users` table that has 5 rows.
    a = sqlite3.connect(auth)
    a.executescript("""CREATE TABLE users (id INTEGER PRIMARY KEY,
                       username TEXT, password_hash TEXT);""")
    for i in range(5):
        a.execute("INSERT INTO users (username, password_hash) VALUES (?,?)",
                  (f"u{i}", "x"))
    a.commit(); a.close()
    moved = db_split.split()
    # users was skipped, audit_log + feature_flags were moved
    assert "users" not in moved
    assert moved.get("audit_log") == 1
    a = sqlite3.connect(auth)
    assert a.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 5
