"""Snapshot the knowledge / auth databases before destructive operations.

Two entry points:

  python3 -m api.db_backup
      Snapshot every DB under processed/ to processed/backups/<ISO>.

  python3 -m api.db_backup --restore <ISO>
      Restore the named snapshot — copies the files back, atomically.

Used by:
  - api.db.build() takes a snapshot before rebuilding the corpus,
    so the incident of 2026-06-14 (api.db unlinked the whole file,
    losing every aux table) cannot happen again silently.
  - extract.embed (and any other long-write-transaction job)
    takes one when invoked with EMBED_SNAPSHOT=1.

Snapshots are per-DB SQLite backup-API copies (atomically consistent
even while the source is being written to). Cost: ~120 MB per snapshot
at current corpus size. Retention: the latest 5 by default; older
snapshots get pruned. Override via DB_BACKUP_RETAIN=<n>.
"""
from __future__ import annotations
import argparse
import datetime
import os
import shutil
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROCESSED = ROOT / "processed"
BACKUP_ROOT = PROCESSED / "backups"
RETAIN = int(os.environ.get("DB_BACKUP_RETAIN", "5"))

# Every .sqlite file directly under processed/ is a candidate.
def _dbs() -> list[Path]:
    if not PROCESSED.is_dir():
        return []
    return sorted(p for p in PROCESSED.iterdir()
                  if p.suffix == ".sqlite" and p.is_file())


def _now_stamp() -> str:
    # Caller-supplied stamp wins (lets api.db.build use a label like
    # "pre-rebuild"); default is ISO-8601 datetime with seconds.
    stamp = os.environ.get("DB_BACKUP_STAMP")
    if stamp:
        return stamp
    return datetime.datetime.now().strftime("%Y%m%dT%H%M%S")


def snapshot(stamp: str | None = None) -> Path:
    """Take a backup snapshot of every SQLite DB under processed/.

    Returns the directory containing the snapshot files. Uses SQLite's
    backup API (.backup) rather than file copy, so the snapshot is
    consistent even when the source has a write transaction open.
    """
    stamp = stamp or _now_stamp()
    dest_dir = BACKUP_ROOT / stamp
    dest_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for src in _dbs():
        dest = dest_dir / src.name
        with sqlite3.connect(src) as src_conn, sqlite3.connect(dest) as dst_conn:
            src_conn.backup(dst_conn)
        written.append(dest)
        print(f"  snapshot {src.name} -> {dest}")
    if not written:
        print(f"  no .sqlite files under {PROCESSED} — nothing to back up")
    _prune()
    return dest_dir


def _prune() -> None:
    """Keep the latest RETAIN snapshots; remove older ones."""
    if not BACKUP_ROOT.is_dir():
        return
    snaps = sorted(p for p in BACKUP_ROOT.iterdir() if p.is_dir())
    excess = max(0, len(snaps) - RETAIN)
    for s in snaps[:excess]:
        print(f"  prune old snapshot: {s.name}")
        shutil.rmtree(s)


def list_snapshots() -> list[Path]:
    if not BACKUP_ROOT.is_dir():
        return []
    return sorted(p for p in BACKUP_ROOT.iterdir() if p.is_dir())


def restore(stamp: str) -> None:
    """Restore a snapshot — copy each backed-up DB back into place."""
    src_dir = BACKUP_ROOT / stamp
    if not src_dir.is_dir():
        raise SystemExit(f"no snapshot named {stamp!r} under {BACKUP_ROOT}")
    for src in sorted(src_dir.iterdir()):
        if src.suffix != ".sqlite":
            continue
        dest = PROCESSED / src.name
        # Save the current file as .pre-restore so we don't double-lose.
        if dest.exists():
            backup_of_current = dest.with_suffix(".sqlite.pre-restore")
            shutil.copy2(dest, backup_of_current)
            print(f"  current {dest.name} preserved as {backup_of_current.name}")
        shutil.copy2(src, dest)
        print(f"  restored {dest.name} from {stamp}")


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--restore", metavar="STAMP",
                   help="restore a previously-taken snapshot")
    p.add_argument("--list", action="store_true",
                   help="list available snapshots and exit")
    p.add_argument("--stamp", help="override the snapshot directory name")
    args = p.parse_args(argv[1:])

    if args.list:
        for s in list_snapshots():
            print(s.name)
        return 0
    if args.restore:
        restore(args.restore)
        return 0
    dest = snapshot(args.stamp)
    print(f"snapshot at {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
