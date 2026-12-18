"""Tests for cross-board per-refdes notes + advise() prompt integration."""
from __future__ import annotations
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "knowledge.sqlite"

    from api import advise as advise_mod, annotations as anno_mod, server as srv

    def fake_connect():
        c = sqlite3.connect(db_path)
        c.row_factory = sqlite3.Row
        return c

    monkeypatch.setattr(srv, "connect", fake_connect)
    monkeypatch.setattr(anno_mod, "connect", fake_connect)
    # advise() imported its own `connect`; point it at the temp DB too.
    monkeypatch.setattr(advise_mod, "connect", fake_connect)
    anno_mod.ensure_schema()

    # Ground-truth table advise() reads (same DDL as api/db.py).
    with fake_connect() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS schematic_refdes (
            model TEXT NOT NULL, refdes TEXT NOT NULL, pdf_file TEXT NOT NULL,
            PRIMARY KEY (model, refdes, pdf_file))""")
        c.execute("INSERT OR IGNORE INTO schematic_refdes VALUES "
                  "('A4000', 'U175', 'a4000.pdf')")

    # Seed three notes — two on U175 across boards, one on R10.
    anno_mod.create(board="a4k",         refdes="U175",
                    body="leaky cap C901 next to it cooks U175",
                    author_name="chris")
    anno_mod.create(board="reamiga-3000", refdes="U175",
                    body="U175 is the same on the 3000 — same fix",
                    author_name="stefan")
    anno_mod.create(board="a4k",         refdes="R10",
                    body="R10 is the watchdog reset", author_name="someone")

    monkeypatch.setattr(srv, "_get_current_user",
                        lambda req: {"id": 1, "username": "tester",
                                     "is_admin": True, "is_active": True})
    return TestClient(srv.app), srv, anno_mod


def test_cross_board_returns_all_notes_for_refdes(client):
    tc, _, _ = client
    r = tc.get("/api/refdes/U175/notes")
    assert r.status_code == 200
    d = r.json()
    assert d["refdes"] == "U175"
    assert d["count"] == 2
    boards = {n["board"] for n in d["notes"]}
    assert boards == {"a4k", "reamiga-3000"}


def test_endpoint_is_case_insensitive(client):
    tc, _, _ = client
    a = tc.get("/api/refdes/U175/notes").json()
    b = tc.get("/api/refdes/u175/notes").json()
    assert a["count"] == b["count"] == 2


def test_endpoint_returns_empty_for_unknown_refdes(client):
    tc, _, _ = client
    r = tc.get("/api/refdes/ZZZ99/notes")
    assert r.status_code == 200
    d = r.json()
    assert d["count"] == 0
    assert d["notes"] == []


def test_limit_param_caps(client):
    tc, _, _ = client
    r = tc.get("/api/refdes/U175/notes?limit=1").json()
    assert len(r["notes"]) == 1


def test_advise_prompt_includes_community_notes(client, monkeypatch):
    """When the symptom mentions a refdes that has notes, advise()
    appends a 'Community wisdom' block to the user prompt."""
    from api import advise as advise_mod
    captured = {}

    def fake_chat_json(system, user, **kw):
        captured["user"] = user
        return {
            "json": {
                "model": "A4000", "summary": "stub", "reasoning": "stub",
                "checks": [], "jump_targets": [], "sources": []
            },
            "raw_content": "{}", "model": "stub", "url": "stub",
            "duration_ms": 0, "prompt_chars": len(user), "response_chars": 2,
            "prompt_tokens": 0, "response_tokens": 0,
            "load_ms": 0, "eval_ms": 0, "prompt_eval_ms": 0,
        }

    monkeypatch.setattr(advise_mod, "chat_json", fake_chat_json)
    monkeypatch.setattr(advise_mod, "embed",
                        lambda *a, **kw: [0.0] * 768)
    # Short-circuit retrieval so the test doesn't touch the corpus.
    monkeypatch.setattr(advise_mod, "hybrid_retrieve",
                        lambda *a, **kw: [])
    # The community-notes helper needs the patched DB; the fixture already
    # set anno_mod.connect, but advise._community_notes_for re-imports
    # api.annotations — by the time advise() runs, the patch is in place.

    advise_mod.advise("U175 might be dead on my A4000")
    assert "user" in captured
    assert "Community wisdom" in captured["user"]
    assert "U175" in captured["user"]


def test_advise_omits_block_when_no_notes(client, monkeypatch):
    from api import advise as advise_mod, annotations as anno_mod
    captured = {}

    def fake_chat_json(system, user, **kw):
        captured["user"] = user
        return {
            "json": {
                "model": "A4000", "summary": "stub", "reasoning": "stub",
                "checks": [], "jump_targets": [], "sources": []
            },
            "raw_content": "{}", "model": "stub", "url": "stub",
            "duration_ms": 0, "prompt_chars": len(user), "response_chars": 2,
            "prompt_tokens": 0, "response_tokens": 0,
            "load_ms": 0, "eval_ms": 0, "prompt_eval_ms": 0,
        }
    monkeypatch.setattr(advise_mod, "chat_json", fake_chat_json)
    monkeypatch.setattr(advise_mod, "embed", lambda *a, **kw: [0.0]*768)
    monkeypatch.setattr(advise_mod, "hybrid_retrieve", lambda *a, **kw: [])

    advise_mod.advise("X999 might be dead on my A4000")
    # X999 isn't a valid refdes (doesn't match the regex) and has no notes;
    # the prompt should not contain the "Community wisdom" header.
    assert "Community wisdom" not in captured["user"]
