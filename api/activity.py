"""Activity digest — SQL aggregations over audit_log + llm_log + feedback.

Backs /api/admin/activity. The admin uses this to answer:
  - what are people searching for?
  - which LLM calls failed?
  - which boards / refdes are seeing the most clicks?
  - who's the most active user?

All counts are over the last `since_hours` window.
"""
from __future__ import annotations
import json
import re
import time

from .db import connect_auth as connect, DB_PATH as _KNOWLEDGE_DB_PATH
from .logging_config import get_logger

log = get_logger("api.activity")


# Paths whose query-string carries a free-text search:
#   /api/search?q=...
#   /api/filter?q=...
#   /api/semantic?q=...
_QUERY_PATHS = (
    "/api/search", "/api/filter", "/api/semantic", "/api/advise",
)

# /api/refdes/U175 → captures U175.
_REFDES_PATH_RE = re.compile(r"^/api/refdes/([A-Z][A-Z0-9_+/-]*\d{1,4})")
# /api/board-positions/<dir>, /api/board-sheets/<dir>, etc.
_BOARD_PATH_RE  = re.compile(r"^/api/board-(?:positions|sheets|source|svg)/([^/?]+)")


def _parse_q_from_querystring(qs: str) -> str | None:
    """Pull the value of `q=` out of a query string."""
    if not qs:
        return None
    for pair in qs.split("&"):
        if pair.startswith("q="):
            from urllib.parse import unquote_plus
            return unquote_plus(pair[2:])
    return None


def digest(since_hours: int = 168) -> dict:
    """Aggregate audit_log + llm_log + feedback into a one-shot summary.

    `since_hours` is the lookback window (default 1 week).
    """
    cutoff = int(time.time()) - since_hours * 3600
    conn = connect()

    # ---- raw counters --------------------------------------------------
    summary = {
        "requests":      conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE ts >= ?", (cutoff,)
        ).fetchone()[0],
        "unique_users":  conn.execute(
            "SELECT COUNT(DISTINCT user_id) FROM audit_log "
            "WHERE ts >= ? AND user_id IS NOT NULL", (cutoff,)
        ).fetchone()[0],
        "advise_calls":  conn.execute(
            "SELECT COUNT(*) FROM llm_log WHERE ts >= ? AND endpoint='advise'",
            (cutoff,)
        ).fetchone()[0],
        "advise_errors": conn.execute(
            "SELECT COUNT(*) FROM llm_log WHERE ts >= ? "
            "AND endpoint='advise' AND error IS NOT NULL",
            (cutoff,)
        ).fetchone()[0],
    }

    # ---- top queries: from audit_log query strings of search/filter/etc.
    query_counts: dict[str, int] = {}
    for row in conn.execute(
        "SELECT path, query FROM audit_log WHERE ts >= ?", (cutoff,)
    ):
        if not any(row["path"].startswith(p) for p in _QUERY_PATHS):
            continue
        q = _parse_q_from_querystring(row["query"] or "")
        if not q:
            continue
        q = q.strip()
        if len(q) < 2:
            continue
        query_counts[q] = query_counts.get(q, 0) + 1
    top_queries = [
        {"query": q, "n": n}
        for q, n in sorted(query_counts.items(),
                            key=lambda kv: -kv[1])[:20]
    ]

    # ---- top users -----------------------------------------------------
    top_users = [dict(r) for r in conn.execute(
        "SELECT username, COUNT(*) AS requests, "
        "       SUM(CASE WHEN path='/api/advise' THEN 1 ELSE 0 END) AS advise_calls "
        "FROM audit_log WHERE ts >= ? AND username IS NOT NULL "
        "GROUP BY username ORDER BY requests DESC LIMIT 15",
        (cutoff,)
    )]

    # ---- top refdes clicked: paths like /api/refdes/<value> ------------
    refdes_counts: dict[str, int] = {}
    for row in conn.execute(
        "SELECT path FROM audit_log WHERE ts >= ? AND path LIKE '/api/refdes/%'",
        (cutoff,)
    ):
        m = _REFDES_PATH_RE.match(row["path"])
        if not m:
            continue
        rd = m.group(1).upper()
        refdes_counts[rd] = refdes_counts.get(rd, 0) + 1
    top_refdes = [
        {"refdes": rd, "n": n}
        for rd, n in sorted(refdes_counts.items(),
                             key=lambda kv: -kv[1])[:20]
    ]

    # ---- top sections cited: llm_log.retrieved_section_ids -------------
    section_counts: dict[int, int] = {}
    for row in conn.execute(
        "SELECT retrieved_section_ids FROM llm_log "
        "WHERE ts >= ? AND retrieved_section_ids IS NOT NULL", (cutoff,)
    ):
        try:
            ids = json.loads(row["retrieved_section_ids"])
        except Exception:
            continue
        if not isinstance(ids, list):
            continue
        for sid in ids:
            try:
                section_counts[int(sid)] = section_counts.get(int(sid), 0) + 1
            except (TypeError, ValueError):
                pass
    top_sections: list[dict] = []
    if section_counts:
        sorted_ids = sorted(section_counts.items(), key=lambda kv: -kv[1])[:15]
        # sections live in knowledge.sqlite; auth-side llm_log is on a
        # different DB, so we open the corpus DB directly for this lookup.
        import sqlite3 as _sq3
        knowledge = _sq3.connect(_KNOWLEDGE_DB_PATH)
        knowledge.row_factory = _sq3.Row
        try:
            ph = ",".join("?" * len(sorted_ids))
            rows = knowledge.execute(
                f"SELECT id, title, heading, source_url FROM sections "
                f"WHERE id IN ({ph})",
                [sid for sid, _ in sorted_ids],
            )
            by_id = {r["id"]: dict(r) for r in rows}
        finally:
            knowledge.close()
        for sid, n in sorted_ids:
            meta = by_id.get(sid, {})
            top_sections.append({
                "section_id":      sid,
                "n":               n,
                "title":           meta.get("title"),
                "heading":         meta.get("heading"),
                "source_url":      meta.get("source_url"),
            })

    # ---- top models scoped --------------------------------------------
    top_models = [dict(r) for r in conn.execute(
        "SELECT scope_model, COUNT(*) AS n FROM llm_log "
        "WHERE ts >= ? AND scope_model IS NOT NULL "
        "GROUP BY scope_model ORDER BY n DESC LIMIT 10",
        (cutoff,)
    )]

    # ---- top boards opened (audit_log /api/board-*/{dir}) -------------
    board_counts: dict[str, int] = {}
    for row in conn.execute(
        "SELECT path FROM audit_log WHERE ts >= ? "
        "AND path LIKE '/api/board-%'", (cutoff,)
    ):
        m = _BOARD_PATH_RE.match(row["path"])
        if not m:
            continue
        bd = m.group(1)
        board_counts[bd] = board_counts.get(bd, 0) + 1
    top_boards = [
        {"board": bd, "n": n}
        for bd, n in sorted(board_counts.items(),
                             key=lambda kv: -kv[1])[:15]
    ]

    return {
        "since_hours":    since_hours,
        "summary":        summary,
        "top_queries":    top_queries,
        "top_users":      top_users,
        "top_refdes":     top_refdes,
        "top_sections":   top_sections,
        "top_models":     top_models,
        "top_boards":     top_boards,
    }
