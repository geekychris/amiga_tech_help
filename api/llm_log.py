"""Detailed per-LLM-call telemetry.

A dedicated table, separate from the general audit_log, because LLM
calls deserve their own indexable history: who, what, what was the full
prompt, which corpus sections were fed in, what came back, how big and
how slow. Admin can browse it and rerun the same query to debug.
"""
from __future__ import annotations
import json
import time
from typing import Optional

from .db import connect_auth as connect
from .logging_config import get_logger

log = get_logger("api.llm_log")


def ensure_schema() -> None:
    conn = connect()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS llm_log (
        id                    INTEGER PRIMARY KEY,
        ts                    INTEGER NOT NULL,
        user_id               INTEGER,
        username              TEXT,
        ip                    TEXT,
        page                  TEXT,           -- Referer header
        endpoint              TEXT NOT NULL,  -- 'advise' | future ones
        chat_model            TEXT,
        embed_model           TEXT,
        scope_model           TEXT,           -- inferred Amiga model (A4000, …)
        query                 TEXT NOT NULL,
        system_prompt         TEXT,
        user_prompt           TEXT,
        retrieved_section_ids TEXT,           -- JSON array of section ids
        prompt_chars          INTEGER,
        response_chars        INTEGER,
        prompt_tokens         INTEGER,
        response_tokens       INTEGER,
        retrieve_ms           INTEGER,        -- corpus retrieval phase
        llm_ms                INTEGER,        -- network + inference
        total_ms              INTEGER,        -- end-to-end
        response_summary      TEXT,           -- LLM `summary` field
        response_full         TEXT,           -- full raw model output
        error                 TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_llm_log_ts   ON llm_log(ts DESC);
    CREATE INDEX IF NOT EXISTS idx_llm_log_user ON llm_log(user_id, ts DESC);
    """)
    conn.commit()


def record(*,
           user_id:               Optional[int],
           username:              Optional[str],
           ip:                    Optional[str],
           page:                  Optional[str],
           endpoint:              str,
           chat_model:            str,
           embed_model:           str,
           scope_model:           Optional[str],
           query:                 str,
           system_prompt:         str,
           user_prompt:           str,
           retrieved_section_ids: list[int],
           prompt_chars:          int,
           response_chars:        int,
           prompt_tokens:         Optional[int],
           response_tokens:       Optional[int],
           retrieve_ms:           int,
           llm_ms:                int,
           total_ms:              int,
           response_summary:      str,
           response_full:         str,
           error:                 Optional[str]) -> Optional[int]:
    """Insert one llm_log row. Returns the new row id, or None on failure.

    Callers can echo the id back to the frontend so user feedback rows
    (advise_feedback) can reference the originating LLM call.
    """
    try:
        conn = connect()
        cur = conn.execute(
            "INSERT INTO llm_log "
            "(ts, user_id, username, ip, page, endpoint, chat_model, "
            " embed_model, scope_model, query, system_prompt, user_prompt, "
            " retrieved_section_ids, prompt_chars, response_chars, "
            " prompt_tokens, response_tokens, retrieve_ms, llm_ms, total_ms, "
            " response_summary, response_full, error) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (int(time.time()), user_id, username, ip, page, endpoint,
             chat_model, embed_model, scope_model, query,
             system_prompt, user_prompt,
             json.dumps(retrieved_section_ids),
             prompt_chars, response_chars, prompt_tokens, response_tokens,
             retrieve_ms, llm_ms, total_ms,
             response_summary, response_full, error)
        )
        conn.commit()
        return cur.lastrowid
    except Exception as e:
        log.warning("llm_log.record failed: %s", e)
        return None


def list_log(limit: int = 100, offset: int = 0,
             user_id: Optional[int] = None) -> list[dict]:
    where = ""
    params: list = []
    if user_id is not None:
        where = " WHERE user_id = ?"; params.append(user_id)
    params.extend([limit, offset])
    # Return the lightweight columns by default — the full prompt/response
    # is fetched per row via get_one() when the admin clicks "expand".
    rows = connect().execute(
        f"SELECT id, ts, user_id, username, ip, page, endpoint, "
        f"       chat_model, scope_model, query, prompt_chars, "
        f"       response_chars, prompt_tokens, response_tokens, "
        f"       retrieve_ms, llm_ms, total_ms, response_summary, error "
        f"FROM llm_log{where} ORDER BY id DESC LIMIT ? OFFSET ?",
        params
    )
    return [dict(r) for r in rows]


def get_one(log_id: int) -> Optional[dict]:
    row = connect().execute(
        "SELECT * FROM llm_log WHERE id = ?", (log_id,)
    ).fetchone()
    if not row:
        return None
    d = dict(row)
    if d.get("retrieved_section_ids"):
        try: d["retrieved_section_ids"] = json.loads(d["retrieved_section_ids"])
        except Exception: pass
    return d


def stats(since_hours: int = 24) -> dict:
    cutoff = int(time.time()) - since_hours * 3600
    conn = connect()
    by_model = [dict(r) for r in conn.execute(
        "SELECT chat_model, COUNT(*) AS n, "
        "       SUM(prompt_tokens) AS prompt_tok, "
        "       SUM(response_tokens) AS resp_tok, "
        "       SUM(total_ms) AS total_ms_sum, "
        "       AVG(total_ms) AS avg_ms "
        "FROM llm_log WHERE ts >= ? GROUP BY chat_model ORDER BY n DESC",
        (cutoff,)
    )]
    by_user = [dict(r) for r in conn.execute(
        "SELECT username, COUNT(*) AS n FROM llm_log "
        "WHERE ts >= ? GROUP BY username ORDER BY n DESC",
        (cutoff,)
    )]
    errors = conn.execute(
        "SELECT COUNT(*) FROM llm_log WHERE ts >= ? AND error IS NOT NULL",
        (cutoff,)
    ).fetchone()[0]
    return {"since_hours": since_hours, "by_model": by_model,
            "by_user": by_user, "errors": errors}
