"""Per-check feedback on Ask AI suggestions.

advise() emits a list of `checks`. The UI lets the user vote on each:
  - 👍 helpful
  - 👎 not helpful
  - ✅ this fixed it    (strongest signal)

Rows reference llm_log(id) so an admin can drill from feedback into the
full prompt + response that produced the check.

Anonymous voting is allowed (we still want signal from logged-out
users); we record the IP for spam analysis.

A (llm_log_id, check_idx, user_or_ip) is unique — voting twice updates
rather than inserts.
"""
from __future__ import annotations
import time
from typing import Optional

from .db import connect_auth as connect
from .logging_config import get_logger

log = get_logger("api.feedback")

VALID_VOTES = ("up", "down", "fixed")


def ensure_schema() -> None:
    conn = connect()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS advise_feedback (
        id          INTEGER PRIMARY KEY,
        ts          INTEGER NOT NULL,
        llm_log_id  INTEGER NOT NULL,
        check_idx   INTEGER NOT NULL,
        vote        TEXT    NOT NULL,        -- 'up' | 'down' | 'fixed'
        comment     TEXT,
        user_id     INTEGER,
        username    TEXT,
        ip          TEXT,
        -- Voter identity for the upsert: user_id when present, else ip.
        -- Stored separately so the unique index is well-defined.
        voter_key   TEXT    NOT NULL
    );
    CREATE UNIQUE INDEX IF NOT EXISTS idx_feedback_unique
        ON advise_feedback(llm_log_id, check_idx, voter_key);
    CREATE INDEX IF NOT EXISTS idx_feedback_ts   ON advise_feedback(ts DESC);
    CREATE INDEX IF NOT EXISTS idx_feedback_log  ON advise_feedback(llm_log_id);
    CREATE INDEX IF NOT EXISTS idx_feedback_user ON advise_feedback(user_id, ts DESC);
    """)
    conn.commit()


def voter_key(user_id: Optional[int], ip: Optional[str]) -> str:
    """The unique key for one voter on one check. Authenticated users key
    on user_id; anonymous users key on ip."""
    if user_id is not None:
        return f"u:{user_id}"
    return f"ip:{ip or 'unknown'}"


def record(*,
           llm_log_id: int,
           check_idx:  int,
           vote:       str,
           comment:    Optional[str],
           user_id:    Optional[int],
           username:   Optional[str],
           ip:         Optional[str]) -> dict:
    """Insert or update a feedback row. Returns the saved row as a dict."""
    if vote not in VALID_VOTES:
        raise ValueError(f"vote must be one of {VALID_VOTES}, got {vote!r}")

    vk = voter_key(user_id, ip)
    ts = int(time.time())
    conn = connect()
    # Upsert via INSERT ... ON CONFLICT — supported since SQLite 3.24.
    conn.execute(
        """
        INSERT INTO advise_feedback
          (ts, llm_log_id, check_idx, vote, comment, user_id, username, ip, voter_key)
        VALUES (?,?,?,?,?,?,?,?,?)
        ON CONFLICT(llm_log_id, check_idx, voter_key)
        DO UPDATE SET ts=excluded.ts, vote=excluded.vote, comment=excluded.comment
        """,
        (ts, llm_log_id, check_idx, vote, comment, user_id, username, ip, vk),
    )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM advise_feedback WHERE llm_log_id=? AND check_idx=? AND voter_key=?",
        (llm_log_id, check_idx, vk),
    ).fetchone()
    return dict(row) if row else {}


def list_recent(limit: int = 100,
                llm_log_id: Optional[int] = None) -> list[dict]:
    where = ""
    params: list = []
    if llm_log_id is not None:
        where = " WHERE llm_log_id = ?"
        params.append(llm_log_id)
    params.append(limit)
    rows = connect().execute(
        f"SELECT id, ts, llm_log_id, check_idx, vote, comment, "
        f"       user_id, username, ip "
        f"FROM advise_feedback{where} ORDER BY id DESC LIMIT ?",
        params,
    )
    return [dict(r) for r in rows]


def stats(since_hours: int = 168) -> dict:
    """Aggregate feedback over the last N hours."""
    cutoff = int(time.time()) - since_hours * 3600
    conn = connect()
    by_vote = {dict(r)["vote"]: dict(r)["n"] for r in conn.execute(
        "SELECT vote, COUNT(*) AS n FROM advise_feedback "
        "WHERE ts >= ? GROUP BY vote", (cutoff,))}
    top_checks = [dict(r) for r in conn.execute(
        """
        SELECT llm_log_id, check_idx,
               SUM(CASE WHEN vote='up'    THEN 1 ELSE 0 END) AS up,
               SUM(CASE WHEN vote='down'  THEN 1 ELSE 0 END) AS down,
               SUM(CASE WHEN vote='fixed' THEN 1 ELSE 0 END) AS fixed
        FROM advise_feedback WHERE ts >= ?
        GROUP BY llm_log_id, check_idx
        ORDER BY fixed DESC, up DESC LIMIT 25
        """, (cutoff,))]
    return {
        "since_hours": since_hours,
        "by_vote":     by_vote,
        "top_checks":  top_checks,
    }
