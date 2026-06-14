"""Tests for the recent-activity admin digest."""
from __future__ import annotations
import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture
def seeded(tmp_path, monkeypatch):
    db_path = tmp_path / "knowledge.sqlite"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE audit_log (
          id INTEGER PRIMARY KEY, ts INTEGER, user_id INTEGER, username TEXT,
          ip TEXT, method TEXT, path TEXT, status INTEGER, ms INTEGER,
          query TEXT
        );
        CREATE TABLE llm_log (
          id INTEGER PRIMARY KEY, ts INTEGER, user_id INTEGER, username TEXT,
          ip TEXT, page TEXT, endpoint TEXT, chat_model TEXT, embed_model TEXT,
          scope_model TEXT, query TEXT, system_prompt TEXT, user_prompt TEXT,
          retrieved_section_ids TEXT, prompt_chars INTEGER, response_chars INTEGER,
          prompt_tokens INTEGER, response_tokens INTEGER, retrieve_ms INTEGER,
          llm_ms INTEGER, total_ms INTEGER, response_summary TEXT,
          response_full TEXT, error TEXT
        );
        CREATE TABLE sections (
          id INTEGER PRIMARY KEY, source_id INTEGER, source_url TEXT,
          post_id INTEGER, page_type TEXT, title TEXT, heading TEXT,
          section_idx INTEGER, text TEXT, char_count INTEGER
        );
    """)
    now = int(time.time())
    # Audit rows: 2 searches for "yellow screen", 1 search for "audio",
    # 3 refdes clicks on U175, 1 on R10, 4 board opens of "a4k",
    # one /api/advise, one anon hit.
    rows = [
        # (ts, user_id, username, ip, method, path, status, ms, query)
        (now-60,  1, "chris", "1.1.1.1", "GET", "/api/search",     200, 5,  "q=yellow+screen"),
        (now-50,  1, "chris", "1.1.1.1", "GET", "/api/search",     200, 5,  "q=yellow+screen"),
        (now-40,  2, "bob",   "2.2.2.2", "GET", "/api/filter",     200, 6,  "q=audio"),
        (now-30,  1, "chris", "1.1.1.1", "GET", "/api/refdes/U175", 200, 3, ""),
        (now-29,  1, "chris", "1.1.1.1", "GET", "/api/refdes/U175", 200, 3, ""),
        (now-28,  2, "bob",   "2.2.2.2", "GET", "/api/refdes/U175", 200, 3, ""),
        (now-27,  2, "bob",   "2.2.2.2", "GET", "/api/refdes/R10",  200, 3, ""),
        (now-20,  1, "chris", "1.1.1.1", "GET", "/api/board-positions/a4k", 200, 2, ""),
        (now-19,  1, "chris", "1.1.1.1", "GET", "/api/board-positions/a4k", 200, 2, ""),
        (now-18,  2, "bob",   "2.2.2.2", "GET", "/api/board-positions/a4k", 200, 2, ""),
        (now-17,  2, "bob",   "2.2.2.2", "GET", "/api/board-sheets/a4k",    200, 2, ""),
        (now-10,  1, "chris", "1.1.1.1", "POST","/api/advise",      200, 100,""),
        (now-5,  None, None,  "3.3.3.3", "GET", "/api/search",     200, 5,  "q=yellow+screen"),
    ]
    conn.executemany(
        "INSERT INTO audit_log "
        "(ts, user_id, username, ip, method, path, status, ms, query) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        rows,
    )
    # LLM rows: 2 successful advise() calls on A4000, 1 errored call.
    conn.executemany(
        "INSERT INTO llm_log (ts, endpoint, chat_model, scope_model, query, "
        "retrieved_section_ids, error) VALUES (?,?,?,?,?,?,?)",
        [
            (now-10, "advise", "nemotron", "A4000", "U175 dead",
             json.dumps([1, 2, 3]), None),
            (now-9,  "advise", "nemotron", "A4000", "yellow screen",
             json.dumps([1, 4]),    None),
            (now-8,  "advise", "nemotron", "A1200", "no audio",
             json.dumps([5]),       "Ollama unreachable"),
        ],
    )
    conn.executemany(
        "INSERT INTO sections VALUES (?,?,?,?,?,?,?,?,?,?)",
        [
            (1, 1, "https://x.x/?p=1", 100, "post", "A4000 yellow screen",
             "PSU rails", 0, "body 1", 100),
            (2, 1, "https://x.x/?p=2", 101, "post", "A4000 IDE buffer",
             "U175 detail", 0, "body 2", 100),
            (3, 1, "https://x.x/?p=3", 102, "post", "A4000 chip RAM",
             "U141 detail", 0, "body 3", 100),
            (4, 1, "https://x.x/?p=4", 103, "post", "A4000 boot",
             "boot path", 0, "body 4", 100),
            (5, 1, "https://x.x/?p=5", 104, "post", "A1200 audio",
             "Paula detail", 0, "body 5", 100),
        ],
    )
    conn.commit()
    conn.close()

    from api import activity as act_mod
    monkeypatch.setattr(act_mod, "connect", lambda: (
        lambda c: (setattr(c, "row_factory", sqlite3.Row), c)[1]
    )(sqlite3.connect(db_path)))
    # With the auth-DB split, activity.digest() also opens the corpus DB
    # for the top_sections lookup. Patch the path so it reads the same
    # fixture DB.
    monkeypatch.setattr(act_mod, "_KNOWLEDGE_DB_PATH", db_path)
    return db_path, act_mod


def test_summary_counts(seeded):
    _, act_mod = seeded
    d = act_mod.digest(since_hours=24)
    s = d["summary"]
    assert s["requests"] == 13
    assert s["unique_users"] == 2          # chris + bob; anon doesn't count
    assert s["advise_calls"] == 3
    assert s["advise_errors"] == 1


def test_top_queries_counts(seeded):
    _, act_mod = seeded
    d = act_mod.digest(since_hours=24)
    queries = {q["query"]: q["n"] for q in d["top_queries"]}
    assert queries["yellow screen"] == 3   # 2 chris + 1 anon
    assert queries["audio"] == 1


def test_top_refdes_extracted_from_path(seeded):
    _, act_mod = seeded
    d = act_mod.digest(since_hours=24)
    refdes = {r["refdes"]: r["n"] for r in d["top_refdes"]}
    assert refdes["U175"] == 3
    assert refdes["R10"] == 1


def test_top_boards_extracted_from_path(seeded):
    _, act_mod = seeded
    d = act_mod.digest(since_hours=24)
    boards = {b["board"]: b["n"] for b in d["top_boards"]}
    assert boards["a4k"] == 4


def test_top_sections_includes_metadata(seeded):
    _, act_mod = seeded
    d = act_mod.digest(since_hours=24)
    by_id = {s["section_id"]: s for s in d["top_sections"]}
    # Section 1 appears in 2 llm_log rows, so should rank highest with n=2.
    assert by_id[1]["n"] == 2
    assert by_id[1]["title"] == "A4000 yellow screen"
    # Section 2 appears once (in the first call alongside section 1).
    assert by_id[2]["n"] == 1


def test_top_users(seeded):
    _, act_mod = seeded
    d = act_mod.digest(since_hours=24)
    by_name = {u["username"]: u for u in d["top_users"]}
    assert by_name["chris"]["requests"] >= 6
    assert by_name["chris"]["advise_calls"] == 1


def test_top_models(seeded):
    _, act_mod = seeded
    d = act_mod.digest(since_hours=24)
    by_m = {m["scope_model"]: m["n"] for m in d["top_models"]}
    assert by_m["A4000"] == 2
    assert by_m["A1200"] == 1


def test_empty_window_returns_zeros(seeded):
    _, act_mod = seeded
    d = act_mod.digest(since_hours=0)        # cutoff in the future-ish
    # since_hours=0 → cutoff = now → only rows with ts >= now
    # (none of our seeded rows have ts == now exactly).
    assert d["summary"]["requests"] == 0
    assert d["top_queries"] == []
    assert d["top_refdes"] == []
