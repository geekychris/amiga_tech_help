"""Optional sqlite-vec-backed ANN over section embeddings.

If sqlite-vec is importable + loadable, build a virtual table
`section_vec(section_id, embedding)` from `section_embeddings(vec)` and
use it for nearest-neighbour search via `vec_distance_cosine`. If the
extension isn't available, the API falls back to the existing
Python-loop cosine scan — the behaviour is bit-for-bit equivalent on
the same data.

Module-level state:
    is_available()   — bool, computed once
    has_index()      — available AND section_vec exists
    build_index()    — populate section_vec from section_embeddings
    knn(qvec, k)     — return [(section_id, similarity), ...] sorted desc
                       (similarity = 1 - cosine_distance, so 1.0 = perfect)
"""
from __future__ import annotations
import struct
from typing import Optional

from .db import connect
from .llm import EMBED_DIM
from .logging_config import get_logger

log = get_logger("api.vec")


# Cached so we only attempt the load once per process.
_AVAILABLE: Optional[bool] = None


def _try_load() -> bool:
    """Attempt to load sqlite-vec into a fresh connection. Returns True iff
    both the Python package and the SQLite extension load successfully."""
    try:
        import sqlite_vec
    except ImportError:
        log.info("sqlite_vec not installed — falling back to Python cosine loop")
        return False
    try:
        conn = connect()
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        # Sanity: the vec_version() function should be callable now.
        conn.execute("SELECT vec_version()").fetchone()
        conn.enable_load_extension(False)
        conn.close()
        return True
    except Exception as e:
        log.info("sqlite_vec load failed: %s — falling back to Python loop", e)
        return False


def is_available() -> bool:
    global _AVAILABLE
    if _AVAILABLE is None:
        _AVAILABLE = _try_load()
    return _AVAILABLE


def has_index() -> bool:
    """True iff sqlite-vec is loadable AND `section_vec` has been built.

    Checked per call (cheap) so a `python -m api.vec` run on a live server
    switches /api/semantic to the fast path without a restart, and a DB
    that never had the index built falls back instead of 500ing.
    """
    if not is_available():
        return False
    conn = connect()
    try:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'section_vec'"
        ).fetchone() is not None
    finally:
        conn.close()


def _vec_conn():
    """Return a connection with the sqlite-vec extension already loaded.

    Caller is responsible for closing.
    """
    import sqlite_vec
    conn = connect()
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    return conn


def build_index() -> int:
    """Re-create the `section_vec` virtual table from `section_embeddings`.

    Returns the row count after the build. Safe to re-run — drops + rebuilds.
    """
    if not is_available():
        log.warning("sqlite_vec not available; build_index is a no-op")
        return 0
    conn = _vec_conn()
    try:
        conn.execute("DROP TABLE IF EXISTS section_vec")
        conn.execute(
            f"CREATE VIRTUAL TABLE section_vec USING vec0("
            f"section_id INTEGER PRIMARY KEY, embedding FLOAT[{EMBED_DIM}])"
        )
        # sqlite-vec expects binary blobs in its native packing — the
        # existing section_embeddings.vec rows are already 768 little-endian
        # floats, which matches what vec0 wants.
        n = 0
        for row in conn.execute(
                "SELECT section_id, vec FROM section_embeddings"):
            conn.execute(
                "INSERT INTO section_vec(section_id, embedding) VALUES (?, ?)",
                (row[0], row[1]),
            )
            n += 1
        conn.commit()
        log.info("sqlite_vec index rebuilt with %d rows", n)
        return n
    finally:
        conn.close()


def knn(qvec: list[float], k: int) -> list[tuple[int, float]]:
    """Return [(section_id, similarity)] for the top-k nearest neighbours.

    `similarity` = 1 - cosine_distance, in [-1, 1]. Higher = more similar.
    """
    if not is_available():
        raise RuntimeError("sqlite_vec is not loaded; check is_available() first")
    blob = struct.pack(f"{EMBED_DIM}f", *qvec)
    conn = _vec_conn()
    try:
        # vec_distance_cosine returns a distance in [0, 2]; subtract from 1
        # for a similarity score consistent with the Python loop.
        rows = conn.execute(
            "SELECT section_id, vec_distance_cosine(embedding, ?) AS dist "
            "FROM section_vec ORDER BY dist LIMIT ?",
            (blob, k),
        ).fetchall()
        return [(int(r[0]), 1.0 - float(r[1])) for r in rows]
    finally:
        conn.close()


if __name__ == "__main__":
    # CLI: `python -m api.vec` — build (or rebuild) the index.
    if is_available():
        print(f"sqlite_vec available — building section_vec")
        n = build_index()
        print(f"built section_vec with {n} rows")
    else:
        print("sqlite_vec NOT available; nothing to do")
