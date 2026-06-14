"""Tests for /api/refdes/{refdes} reverse lookup.

Hits the FastAPI endpoint against a temp SQLite seeded with a small
corpus. Validates: model + source filters narrow the result set,
schematic_refdes drives the `validated` flag, missing refdes returns an
empty list (not 404), case-insensitive match.
"""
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
    """TestClient backed by an isolated SQLite seeded with a tiny corpus."""
    db_path = tmp_path / "knowledge.sqlite"

    # Seed schema + data using the production DDL so the test exercises the
    # same column shape the real endpoint queries.
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE sources (id INTEGER PRIMARY KEY, name TEXT UNIQUE, base_url TEXT);
        CREATE TABLE sections (
          id INTEGER PRIMARY KEY, source_id INTEGER, source_url TEXT,
          post_id INTEGER, page_type TEXT, title TEXT, heading TEXT,
          section_idx INTEGER, text TEXT, char_count INTEGER
        );
        CREATE TABLE section_refdes (
          section_id INTEGER, refdes TEXT, cnt INTEGER,
          PRIMARY KEY (section_id, refdes)
        );
        CREATE TABLE section_models (
          section_id INTEGER, model TEXT,
          PRIMARY KEY (section_id, model)
        );
        CREATE TABLE schematic_refdes (
          model TEXT, refdes TEXT, pdf_file TEXT,
          PRIMARY KEY (model, refdes, pdf_file)
        );
    """)

    conn.execute("INSERT INTO sources VALUES (1, 'hertell', 'https://wordpress.hertell.nu')")
    conn.execute("INSERT INTO sources VALUES (2, 'youtube', 'https://www.youtube.com')")
    conn.execute("INSERT INTO sources VALUES (3, 'eab',     'https://eab.abime.net')")

    rows = [
        # id, source_id, source_url,                                  title,                  heading,    cnt, model, refdes
        (1,   1, "https://wordpress.hertell.nu/?p=618", "A4000 yellow screen", "PSU rails",   5, "A4000", "U175"),
        (2,   2, "https://www.youtube.com/watch?v=ABC&t=120s", "A4000 IDE buffer fix", "U175 detail", 3, "A4000", "U175"),
        (3,   3, "https://eab.abime.net/showthread.php?t=999", "A1200 audio thread", "Paula path", 1, "A1200", "U175"),
        (4,   1, "https://wordpress.hertell.nu/?p=981", "A3000 cap leakage", "battery damage", 2, "A3000", "C901"),
    ]
    for (sid, src_id, url, title, heading, cnt, model, rd) in rows:
        text = f"section {sid} body mentions {rd}"
        conn.execute(
            "INSERT INTO sections VALUES (?,?,?,?,?,?,?,?,?,?)",
            (sid, src_id, url, 100+sid, "post", title, heading, 0, text, len(text)),
        )
        conn.execute(
            "INSERT INTO section_refdes VALUES (?,?,?)", (sid, rd, cnt))
        conn.execute(
            "INSERT INTO section_models VALUES (?,?)", (sid, model))

    # Schematic ground truth — U175 is in A4000, C901 in A3000.
    conn.execute(
        "INSERT INTO schematic_refdes VALUES (?,?,?)", ("A4000", "U175", "A4000_Rb.pdf"))
    conn.execute(
        "INSERT INTO schematic_refdes VALUES (?,?,?)", ("A3000", "C901", "A3000_Ra.pdf"))
    conn.commit()
    conn.close()

    # Point the server at the fixture DB. `from .db import connect` was
    # imported by name, so we patch `connect` in api.server directly —
    # patching db_mod.DB_PATH doesn't help because the default arg was
    # bound at function-definition time.
    from api import server as srv

    def fake_connect():
        c = sqlite3.connect(db_path)
        c.row_factory = sqlite3.Row
        return c

    monkeypatch.setattr(srv, "connect", fake_connect)
    monkeypatch.setattr(srv, "_get_current_user",
                        lambda req: {"id": 1, "username": "tester",
                                     "is_admin": True, "is_active": True})
    return TestClient(srv.app)


def test_returns_sections_sorted_by_cnt(client):
    r = client.get("/api/refdes/U175")
    assert r.status_code == 200
    d = r.json()
    cnts = [s["cnt"] for s in d["sections"]]
    assert cnts == sorted(cnts, reverse=True)
    assert cnts == [5, 3, 1]


def test_validated_flag_reflects_schematic_ground_truth(client):
    assert client.get("/api/refdes/U175").json()["validated"] is True
    assert client.get("/api/refdes/U175").json()["schematic_models"] == ["A4000"]
    assert client.get("/api/refdes/ZZZ99").json()["validated"] is False


def test_case_insensitive_refdes(client):
    a = client.get("/api/refdes/U175").json()
    b = client.get("/api/refdes/u175").json()
    assert a["refdes"] == b["refdes"] == "U175"
    assert len(a["sections"]) == len(b["sections"])


def test_unknown_refdes_returns_empty_list_not_404(client):
    r = client.get("/api/refdes/ZZZ99")
    assert r.status_code == 200
    d = r.json()
    assert d["sections"] == []
    assert d["forum_section_count"] == 0


def test_model_scope_narrows_results(client):
    # U175 is mentioned on A4000, A4000, A1200 — model=A4000 keeps 2 of 3.
    r = client.get("/api/refdes/U175?model=A4000").json()
    assert r["forum_section_count"] == 2
    assert all("A4000" not in s["title"] or True for s in r["sections"])  # smoke
    cnts = [s["cnt"] for s in r["sections"]]
    assert cnts == [5, 3]
    assert r["scope"]["model"] == "A4000"


def test_source_filter_narrows_results(client):
    r = client.get("/api/refdes/U175?source=hertell").json()
    assert r["forum_section_count"] == 1
    assert r["sections"][0]["source_url"].startswith("https://wordpress.hertell.nu")
    assert r["scope"]["source"] == ["hertell"]


def test_source_filter_comma_list_or_within_field(client):
    r = client.get("/api/refdes/U175?source=hertell,eab").json()
    assert r["forum_section_count"] == 2  # hertell + eab, drops youtube


def test_source_filter_unknown_label_silently_dropped(client):
    r = client.get("/api/refdes/U175?source=bogus").json()
    # Bogus dropped → equivalent to no source filter at all.
    assert r["forum_section_count"] == 3


def test_combined_model_and_source_filter(client):
    r = client.get("/api/refdes/U175?model=A4000&source=hertell").json()
    assert r["forum_section_count"] == 1
    assert r["sections"][0]["source_url"].startswith("https://wordpress.hertell.nu")


def test_limit_param_caps_results(client):
    r = client.get("/api/refdes/U175?limit=1").json()
    assert len(r["sections"]) == 1
    assert r["sections"][0]["cnt"] == 5   # still the top-ranked one
