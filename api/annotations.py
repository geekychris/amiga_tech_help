"""Annotations — user-attached notes on (board, refdes) tuples.

Stored in the same `processed/knowledge.sqlite` as the corpus, but in a
separate `annotations` table created with `CREATE TABLE IF NOT EXISTS`,
so `python -m api.db` (which DROPs+rebuilds the corpus tables on every
run) does NOT wipe them. Each note carries an `author_name` (whatever the
user wrote in the form — no auth), a `client_token` we use to recognise
ownership for soft delete/edit in the UI, and timestamps.

Schema is idempotent: importing this module is enough to make sure the
table exists.
"""
from __future__ import annotations
import time
import uuid
from typing import Optional

from .db import connect_auth as connect


def ensure_schema() -> None:
    """Create the annotations table if it doesn't exist. Idempotent."""
    conn = connect()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS annotations (
        id            INTEGER PRIMARY KEY,
        board         TEXT NOT NULL,           -- board dir id (e.g. 'a4k', 'amiga2000-rev6.2')
        refdes        TEXT NOT NULL,           -- chip/component refdes ('U400')
        body          TEXT NOT NULL,
        author_name   TEXT,                    -- free-text, no auth
        client_token  TEXT,                    -- opaque; lets browser claim ownership
        created_at    INTEGER NOT NULL,        -- unix epoch seconds
        updated_at    INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_annotations_board_refdes
        ON annotations(board, refdes);
    """)
    conn.commit()


def list_for(board: Optional[str] = None, refdes: Optional[str] = None) -> list[dict]:
    """List annotations, optionally filtered by board and/or refdes."""
    conn = connect()
    where: list[str] = []
    params: list[object] = []
    if board:
        where.append("board = ?"); params.append(board)
    if refdes:
        where.append("refdes = ?"); params.append(refdes.upper())
    sql = (
        "SELECT id, board, refdes, body, author_name, client_token, "
        "       created_at, updated_at FROM annotations"
    )
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created_at DESC LIMIT 500"
    return [dict(r) for r in conn.execute(sql, params)]


def counts_by_refdes(board: str) -> dict[str, int]:
    """Return {refdes: n} for every refdes that has at least one annotation
    on the given board. Used by the UI to badge clickable pills."""
    conn = connect()
    out: dict[str, int] = {}
    for r in conn.execute(
        "SELECT refdes, COUNT(*) AS n FROM annotations "
        "WHERE board = ? GROUP BY refdes", (board,)
    ):
        out[r["refdes"]] = r["n"]
    return out


def list_for_refdes_any_board(refdes: str, limit: int = 20) -> list[dict]:
    """Cross-board lookup: every note ever written about this refdes.

    Used by the jump-menu so the same refdes on the A4000 main board and
    on a peripheral both surface their notes when clicked.
    """
    conn = connect()
    rows = conn.execute(
        "SELECT id, board, refdes, body, author_name, created_at, updated_at "
        "FROM annotations WHERE refdes = ? "
        "ORDER BY created_at DESC LIMIT ?",
        (refdes.upper(), limit),
    )
    return [dict(r) for r in rows]


def create(board: str, refdes: str, body: str,
           author_name: Optional[str] = None,
           client_token: Optional[str] = None) -> dict:
    if not body.strip():
        raise ValueError("body required")
    if not board or not refdes:
        raise ValueError("board and refdes required")
    if client_token is None:
        client_token = uuid.uuid4().hex
    now = int(time.time())
    conn = connect()
    cur = conn.execute(
        "INSERT INTO annotations(board, refdes, body, author_name, "
        "                        client_token, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (board, refdes.upper(), body.strip(), (author_name or "").strip() or None,
         client_token, now, now),
    )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM annotations WHERE id = ?", (cur.lastrowid,)
    ).fetchone()
    return dict(row)


def update(annotation_id: int, body: str, client_token: str) -> dict:
    if not body.strip():
        raise ValueError("body required")
    conn = connect()
    row = conn.execute(
        "SELECT client_token FROM annotations WHERE id = ?", (annotation_id,)
    ).fetchone()
    if row is None:
        raise LookupError("not found")
    if row["client_token"] != client_token:
        # Refuse — only the original author's browser (via stored token) can edit.
        raise PermissionError("client_token mismatch")
    now = int(time.time())
    conn.execute(
        "UPDATE annotations SET body = ?, updated_at = ? WHERE id = ?",
        (body.strip(), now, annotation_id),
    )
    conn.commit()
    out = conn.execute(
        "SELECT * FROM annotations WHERE id = ?", (annotation_id,)
    ).fetchone()
    return dict(out)


def delete(annotation_id: int, client_token: str) -> None:
    conn = connect()
    row = conn.execute(
        "SELECT client_token FROM annotations WHERE id = ?", (annotation_id,)
    ).fetchone()
    if row is None:
        raise LookupError("not found")
    if row["client_token"] != client_token:
        raise PermissionError("client_token mismatch")
    conn.execute("DELETE FROM annotations WHERE id = ?", (annotation_id,))
    conn.commit()
