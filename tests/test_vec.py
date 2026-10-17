"""Tests for the optional sqlite-vec ANN path on /api/semantic.

Two real behaviours to lock down:
  - When sqlite-vec is NOT importable, the helper short-circuits and the
    endpoint should pick the Python-loop branch (engine=='python-loop').
  - When the helper says it's available, knn() returns rows sorted by
    similarity descending (we mock the helper to keep the test hermetic).
"""
from __future__ import annotations
import sqlite3
import struct
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

EMBED_DIM = 768


def _pack(vec):
    return struct.pack(f"{EMBED_DIM}f", *vec)


@pytest.fixture
def seeded_db(tmp_path):
    db_path = tmp_path / "knowledge.sqlite"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE sources (id INTEGER PRIMARY KEY, name TEXT, base_url TEXT);
        CREATE TABLE sections (
          id INTEGER PRIMARY KEY, source_id INTEGER, source_url TEXT,
          post_id INTEGER, page_type TEXT, title TEXT, heading TEXT,
          section_idx INTEGER, text TEXT, char_count INTEGER
        );
        CREATE TABLE section_refdes (
          section_id INTEGER, refdes TEXT, cnt INTEGER,
          PRIMARY KEY (section_id, refdes)
        );
        CREATE TABLE section_chips (
          section_id INTEGER, chip TEXT, cnt INTEGER,
          PRIMARY KEY (section_id, chip)
        );
        CREATE TABLE section_models (
          section_id INTEGER, model TEXT,
          PRIMARY KEY (section_id, model)
        );
        CREATE TABLE section_embeddings (
          section_id INTEGER PRIMARY KEY,
          model TEXT NOT NULL,
          vec BLOB NOT NULL
        );
    """)
    conn.execute("INSERT INTO sources VALUES (1, 'hertell', 'https://wordpress.hertell.nu')")
    # 3 sections, each with a synthetic unit-length embedding.
    seeds = [
        (1, "A4000 yellow screen",  [1.0] + [0.0]*(EMBED_DIM-1)),
        (2, "A1200 audio fix",      [0.0, 1.0] + [0.0]*(EMBED_DIM-2)),
        (3, "A500 boot loop",       [0.0, 0.0, 1.0] + [0.0]*(EMBED_DIM-3)),
    ]
    for (sid, title, vec) in seeds:
        text = f"section {sid} body"
        conn.execute(
            "INSERT INTO sections VALUES (?,?,?,?,?,?,?,?,?,?)",
            (sid, 1, f"https://wordpress.hertell.nu/?p={sid}",
             100+sid, "post", title, f"sec-{sid}", 0, text, len(text)),
        )
        conn.execute(
            "INSERT INTO section_embeddings VALUES (?,?,?)",
            (sid, "nomic-embed-text", _pack(vec)),
        )
        conn.execute(
            "INSERT INTO section_models VALUES (?, ?)", (sid, "A4000"))
    conn.commit()
    conn.close()
    return db_path


@pytest.fixture
def client(seeded_db, monkeypatch):
    from api import server as srv, vec as vec_mod

    def fake_connect():
        c = sqlite3.connect(seeded_db)
        c.row_factory = sqlite3.Row
        return c

    monkeypatch.setattr(srv, "connect", fake_connect)
    monkeypatch.setattr(vec_mod, "connect", fake_connect)
    # llm.embed → return a vector with the highest similarity to seed #1.
    # Cosine with seed #1 = 1, with #2 = 0.5, with #3 = 0.5 — so #1 wins.
    fake_qvec = [0.7] + [0.5] + [0.5] + [0.0] * (EMBED_DIM - 3)
    from api import llm as llm_mod
    monkeypatch.setattr(llm_mod, "embed", lambda *a, **kw: fake_qvec)
    # Also patch the rebound name inside server.py's import.
    monkeypatch.setattr(srv, "_get_current_user",
                        lambda req: {"id": 1, "username": "test",
                                     "is_admin": True, "is_active": True})
    return TestClient(srv.app), srv, vec_mod


def test_python_loop_path_returns_top_k_sorted(client, monkeypatch):
    tc, srv, vec_mod = client
    monkeypatch.setattr(vec_mod, "is_available", lambda: False)
    r = tc.get("/api/semantic?q=yellow screen on a4000&limit=3")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["engine"] == "python-loop"
    sims = [x["similarity"] for x in d["results"]]
    assert sims == sorted(sims, reverse=True)
    # Section 1 ("A4000 yellow screen") wins because the fake query
    # vector has its highest component aligned with seed 1's e1 basis.
    assert d["results"][0]["title"] == "A4000 yellow screen"


def test_missing_vec_table_falls_back_to_python_loop(client, monkeypatch):
    # sqlite-vec loads but `python -m api.vec` was never run: the endpoint
    # must use the Python loop, not 500 on "no such table: section_vec".
    tc, srv, vec_mod = client
    monkeypatch.setattr(vec_mod, "is_available", lambda: True)
    assert vec_mod.has_index() is False
    r = tc.get("/api/semantic?q=yellow screen&limit=3")
    assert r.status_code == 200, r.text
    assert r.json()["engine"] == "python-loop"


def test_vec_path_used_when_available(client, monkeypatch):
    tc, srv, vec_mod = client
    monkeypatch.setattr(vec_mod, "has_index", lambda: True)
    # Mock knn to return ids in custom order to verify the endpoint
    # respects the ANN's ranking.
    monkeypatch.setattr(vec_mod, "knn",
                        lambda qvec, k: [(2, 0.99), (3, 0.5), (1, 0.4)])
    r = tc.get("/api/semantic?q=anything&limit=3")
    assert r.status_code == 200
    d = r.json()
    assert d["engine"] == "sqlite-vec"
    assert [x["id"] for x in d["results"]] == [2, 3, 1]
    assert d["results"][0]["similarity"] == 0.99


def test_vec_path_post_filters_by_model(client, monkeypatch):
    tc, srv, vec_mod = client
    monkeypatch.setattr(vec_mod, "has_index", lambda: True)
    # All 3 sections are tagged with A4000 in the fixture; the model filter
    # therefore lets all 3 through.
    monkeypatch.setattr(vec_mod, "knn",
                        lambda qvec, k: [(1, 0.9), (2, 0.8), (3, 0.7)])
    r = tc.get("/api/semantic?q=anything&model=A4000&limit=3").json()
    assert r["count"] == 3


def test_scope_empty_short_circuits(client, monkeypatch):
    tc, srv, vec_mod = client
    monkeypatch.setattr(vec_mod, "has_index", lambda: True)
    r = tc.get("/api/semantic?q=anything&model=BOGUS").json()
    assert r["count"] == 0
    assert r["results"] == []
    assert r["engine"] == "scope-empty"


def test_is_available_caches(monkeypatch):
    from api import vec as vec_mod
    vec_mod._AVAILABLE = None
    calls = {"n": 0}

    def fake_try_load():
        calls["n"] += 1
        return False

    monkeypatch.setattr(vec_mod, "_try_load", fake_try_load)
    assert vec_mod.is_available() is False
    assert vec_mod.is_available() is False
    assert calls["n"] == 1   # only called once, cached after first
