"""Tests for the per-check feedback loop on Ask AI suggestions."""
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
    sqlite3.connect(db_path).close()

    from api import feedback as fb_mod, server as srv

    def fake_connect():
        c = sqlite3.connect(db_path)
        c.row_factory = sqlite3.Row
        return c

    monkeypatch.setattr(srv, "connect", fake_connect)
    monkeypatch.setattr(fb_mod, "connect", fake_connect)

    # Schema must be (re-)created against the patched DB.
    fb_mod.ensure_schema()

    # Default to logged-in regular user — let individual tests override.
    monkeypatch.setattr(srv, "_get_current_user",
                        lambda req: {"id": 42, "username": "alice",
                                     "is_admin": False, "is_active": True})
    return TestClient(srv.app), srv, fb_mod


def test_schema_creates_table(client):
    _, _, fb_mod = client
    with fb_mod.connect() as c:
        cols = [r[1] for r in c.execute("PRAGMA table_info(advise_feedback)")]
    for col in ("id", "ts", "llm_log_id", "check_idx", "vote",
                "comment", "user_id", "username", "ip", "voter_key"):
        assert col in cols


def test_post_vote_records_row(client):
    tc, srv, _ = client
    r = tc.post("/api/advise/feedback",
                json={"llm_log_id": 100, "check_idx": 0, "vote": "up"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert isinstance(body["id"], int)


def test_post_invalid_vote_400(client):
    tc, _, _ = client
    r = tc.post("/api/advise/feedback",
                json={"llm_log_id": 100, "check_idx": 0, "vote": "bogus"})
    assert r.status_code == 400


def test_duplicate_vote_per_user_updates(client):
    """Same (llm_log_id, check_idx, user) voting twice should update,
    not insert a second row. Final row's vote = the latest."""
    tc, _, fb_mod = client
    tc.post("/api/advise/feedback",
            json={"llm_log_id": 100, "check_idx": 0, "vote": "up"})
    tc.post("/api/advise/feedback",
            json={"llm_log_id": 100, "check_idx": 0, "vote": "fixed",
                  "comment": "yep!"})
    rows = fb_mod.list_recent()
    assert len(rows) == 1
    assert rows[0]["vote"] == "fixed"
    assert rows[0]["comment"] == "yep!"


def test_fixed_distinct_from_up_in_stats(client):
    tc, _, fb_mod = client
    tc.post("/api/advise/feedback",
            json={"llm_log_id": 100, "check_idx": 0, "vote": "fixed"})
    tc.post("/api/advise/feedback",
            json={"llm_log_id": 101, "check_idx": 0, "vote": "up"})
    s = fb_mod.stats()
    assert s["by_vote"] == {"fixed": 1, "up": 1}


def test_anonymous_vote_keyed_on_ip(client, monkeypatch):
    """When no session cookie is present, voter_key falls back to ip and
    the vote is still recorded."""
    tc, srv, fb_mod = client
    monkeypatch.setattr(srv, "_get_current_user", lambda req: None)
    r = tc.post("/api/advise/feedback",
                json={"llm_log_id": 200, "check_idx": 0, "vote": "up"})
    assert r.status_code == 200
    rows = fb_mod.list_recent(llm_log_id=200)
    assert len(rows) == 1
    assert rows[0]["user_id"] is None
    assert rows[0]["username"] is None


def test_admin_feedback_requires_admin(client, monkeypatch):
    tc, srv, _ = client
    monkeypatch.setattr(srv, "_get_current_user",
                        lambda req: {"id": 1, "username": "alice",
                                     "is_admin": False, "is_active": True})
    r = tc.get("/api/admin/feedback")
    assert r.status_code == 403


def test_admin_feedback_listing(client, monkeypatch):
    tc, srv, _ = client
    monkeypatch.setattr(srv, "_get_current_user",
                        lambda req: {"id": 1, "username": "admin",
                                     "is_admin": True, "is_active": True})
    tc.post("/api/advise/feedback",
            json={"llm_log_id": 10, "check_idx": 0, "vote": "up"})
    r = tc.get("/api/admin/feedback")
    assert r.status_code == 200
    d = r.json()
    assert len(d["events"]) == 1
    assert d["events"][0]["llm_log_id"] == 10


def test_top_checks_orders_by_fixed_then_up(client):
    tc, _, fb_mod = client
    # Two different checks, varied votes.
    # check (10, 0) gets a single "up" → up=1, fixed=0
    # check (10, 1) gets two "fixed"  → up=0, fixed=2 (from two different IPs)
    tc.post("/api/advise/feedback",
            json={"llm_log_id": 10, "check_idx": 0, "vote": "up"})
    tc.post("/api/advise/feedback",
            json={"llm_log_id": 10, "check_idx": 1, "vote": "fixed"},
            headers={"X-Forwarded-For": "1.2.3.4"})
    # Vote from a different user.
    import api.server as srv2
    srv2._get_current_user_orig = srv2._get_current_user
    srv2._get_current_user = lambda req: {"id": 99, "username": "bob",
                                          "is_admin": False, "is_active": True}
    try:
        tc.post("/api/advise/feedback",
                json={"llm_log_id": 10, "check_idx": 1, "vote": "fixed"})
    finally:
        srv2._get_current_user = srv2._get_current_user_orig

    s = fb_mod.stats()
    top = s["top_checks"]
    # The "fixed" check ranks before the "up" check.
    assert top[0]["check_idx"] == 1
    assert top[0]["fixed"] == 2
    assert top[1]["check_idx"] == 0
    assert top[1]["up"] == 1
