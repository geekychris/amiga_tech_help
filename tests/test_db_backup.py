"""Tests for the snapshot/restore tool."""
from __future__ import annotations
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _seed_db(path: Path, marker: str) -> None:
    """Write a single-row marker DB at path."""
    conn = sqlite3.connect(path)
    conn.executescript("CREATE TABLE t(k TEXT)")
    conn.execute("INSERT INTO t VALUES (?)", (marker,))
    conn.commit()
    conn.close()


def _read_marker(path: Path) -> str:
    return sqlite3.connect(path).execute("SELECT k FROM t").fetchone()[0]


@pytest.fixture
def db_backup_isolated(tmp_path, monkeypatch):
    """Run db_backup against a temp processed/ + backups/ tree."""
    from api import db_backup as mod
    processed = tmp_path / "processed"
    processed.mkdir()
    monkeypatch.setattr(mod, "PROCESSED",    processed)
    monkeypatch.setattr(mod, "BACKUP_ROOT",  processed / "backups")
    # default retention is 5; let tests override
    monkeypatch.setattr(mod, "RETAIN",       5)
    return mod, processed


def test_snapshot_copies_every_sqlite_file(db_backup_isolated):
    mod, processed = db_backup_isolated
    _seed_db(processed / "knowledge.sqlite", "alpha")
    _seed_db(processed / "auth.sqlite",       "beta")
    # Non-sqlite file in processed/ — should be ignored.
    (processed / "stray.json").write_text("{}")

    dest = mod.snapshot(stamp="t1")
    assert (dest / "knowledge.sqlite").exists()
    assert (dest / "auth.sqlite").exists()
    assert not (dest / "stray.json").exists()
    # Content preserved.
    assert _read_marker(dest / "knowledge.sqlite") == "alpha"
    assert _read_marker(dest / "auth.sqlite")       == "beta"


def test_snapshot_safe_during_open_write_transaction(db_backup_isolated):
    """SQLite .backup() should be consistent even while another conn
    holds a write transaction. Simulates the embed-running-while-rebuild
    scenario."""
    mod, processed = db_backup_isolated
    db = processed / "knowledge.sqlite"
    _seed_db(db, "committed")
    # Hold an uncommitted INSERT in another connection.
    held = sqlite3.connect(db)
    held.execute("BEGIN")
    held.execute("INSERT INTO t VALUES ('uncommitted')")
    try:
        dest = mod.snapshot(stamp="t2")
        snap = _read_marker(dest / "knowledge.sqlite")
        # The snapshot should NOT see the uncommitted row.
        assert snap == "committed"
    finally:
        held.rollback()
        held.close()


def test_restore_overwrites_current_db_and_preserves_old(db_backup_isolated):
    mod, processed = db_backup_isolated
    _seed_db(processed / "knowledge.sqlite", "v1")
    mod.snapshot(stamp="goodv1")
    # Mutate the DB.
    conn = sqlite3.connect(processed / "knowledge.sqlite")
    conn.execute("UPDATE t SET k = 'v2'")
    conn.commit(); conn.close()
    assert _read_marker(processed / "knowledge.sqlite") == "v2"
    # Restore.
    mod.restore("goodv1")
    assert _read_marker(processed / "knowledge.sqlite") == "v1"
    # The pre-restore copy of the v2 DB is preserved alongside.
    assert (processed / "knowledge.sqlite.pre-restore").exists()
    assert _read_marker(processed / "knowledge.sqlite.pre-restore") == "v2"


def test_prune_keeps_latest_n(db_backup_isolated, monkeypatch):
    mod, processed = db_backup_isolated
    monkeypatch.setattr(mod, "RETAIN", 2)
    _seed_db(processed / "knowledge.sqlite", "x")
    for stamp in ["20260101T000000", "20260102T000000",
                  "20260103T000000", "20260104T000000"]:
        mod.snapshot(stamp=stamp)
    snaps = mod.list_snapshots()
    assert len(snaps) == 2
    assert [s.name for s in snaps] == ["20260103T000000", "20260104T000000"]


def test_restore_unknown_stamp_raises(db_backup_isolated):
    mod, _ = db_backup_isolated
    with pytest.raises(SystemExit):
        mod.restore("does-not-exist")


def test_snapshot_empty_processed_is_noop(db_backup_isolated):
    mod, processed = db_backup_isolated
    dest = mod.snapshot(stamp="empty")
    assert dest.is_dir()
    # No DB files to back up.
    assert not list(dest.iterdir())


def test_api_db_build_takes_pre_rebuild_snapshot(tmp_path, monkeypatch):
    """End-to-end: calling api.db.build() against a pre-existing DB
    should produce a pre-rebuild snapshot before the rebuild runs."""
    from api import db, db_backup
    processed = tmp_path / "processed"
    processed.mkdir()
    fake_db = processed / "knowledge.sqlite"
    fake_db.touch()
    # Patch all the relevant constants to point at our temp tree.
    monkeypatch.setattr(db_backup, "PROCESSED", processed)
    monkeypatch.setattr(db_backup, "BACKUP_ROOT", processed / "backups")
    monkeypatch.setattr(db, "DB_PATH", fake_db)

    # Inject an empty seed DB so the rebuild has something to drop.
    sqlite3.connect(fake_db).close()
    # Call build with no JSONL paths (sources empty is fine for this test).
    db.build({}, db_path=fake_db)
    snaps = db_backup.list_snapshots()
    assert len(snaps) >= 1
    assert any(s.name == "pre-rebuild" for s in snaps)
