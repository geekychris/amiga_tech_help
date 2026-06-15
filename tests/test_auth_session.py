"""Security regression tests for the cookie / session-secret binding.

Backstop the 2026-06-14 incident: with the OLD cookie format
`<user_id>.<expires_at>.<hmac>` signed only against (user_id, expires_at),
a DB reset that recycled user IDs let an old user's cookie validate as
the NEW user behind the recycled id.

These tests verify that each of the following invalidates a previously-
issued cookie for that user:

  1. recreating the user (same id, new session_secret)
  2. changing the user's password
  3. calling rotate_session_secret() explicitly
  4. deleting + reinserting the row outright

And that under normal operation, a freshly-minted cookie does still
validate.
"""
from __future__ import annotations
import sqlite3
import sys
import time as _time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture
def auth(tmp_path, monkeypatch):
    """Hermetic auth module backed by a temp auth.sqlite."""
    db = tmp_path / "auth.sqlite"

    from api import db as db_mod, auth as auth_mod
    monkeypatch.setattr(db_mod, "AUTH_DB_PATH", db)

    def fake_connect_auth():
        c = sqlite3.connect(db)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        return c

    monkeypatch.setattr(db_mod, "connect_auth", fake_connect_auth)
    monkeypatch.setattr(auth_mod, "connect",    fake_connect_auth)
    monkeypatch.setenv("BOINGTRACE_SECRET_KEY", "x" * 32)
    # Reset the cached HMAC secret so the env override takes effect.
    monkeypatch.setattr(auth_mod, "_SECRET", b"")

    auth_mod.ensure_schema()
    return auth_mod


def test_fresh_cookie_validates(auth):
    u = auth.create_user("alice", "passw0rd")
    cookie = auth.make_cookie(u["id"], int(_time.time()) + 3600)
    assert cookie != ""
    assert auth.parse_cookie(cookie) == u["id"]


def test_cookie_for_unknown_user_returns_empty_string(auth):
    """When asked to mint a cookie for a user that doesn't have a
    session_secret (because the user doesn't exist), make_cookie
    returns "" rather than a forgeable token."""
    cookie = auth.make_cookie(9999, int(_time.time()) + 3600)
    assert cookie == ""


def test_recreated_user_with_same_id_rejects_old_cookie(auth):
    """The 2026-06-14 incident: old cookie for user_id=N must NOT
    validate after that id is recycled to a new user."""
    u1 = auth.create_user("stefan", "passw0rd")
    old_cookie = auth.make_cookie(u1["id"], int(_time.time()) + 3600)
    assert auth.parse_cookie(old_cookie) == u1["id"]

    # Delete + recreate with the same auto-assigned id.
    conn = auth.connect()
    conn.execute("DELETE FROM users WHERE id = ?", (u1["id"],))
    conn.commit()
    conn.execute(
        "INSERT INTO users (id, username, password_hash, created_at, "
        "                   session_secret, is_active) "
        "VALUES (?, ?, ?, ?, ?, 1)",
        (u1["id"], "mrtoast", "fake-hash", int(_time.time()),
         # Different session_secret from the original stefan.
         auth._b64(auth.secrets.token_bytes(32)))
    )
    conn.commit()

    assert auth.parse_cookie(old_cookie) is None
    # And a freshly-minted cookie for the SAME id under the new owner
    # still works.
    new_cookie = auth.make_cookie(u1["id"], int(_time.time()) + 3600)
    assert auth.parse_cookie(new_cookie) == u1["id"]


def test_password_change_invalidates_existing_cookies(auth):
    u = auth.create_user("bob", "before6")
    old_cookie = auth.make_cookie(u["id"], int(_time.time()) + 3600)
    assert auth.parse_cookie(old_cookie) == u["id"]

    auth.set_password(u["id"], "after-much-better")
    assert auth.parse_cookie(old_cookie) is None
    # New cookie post-change works.
    new_cookie = auth.make_cookie(u["id"], int(_time.time()) + 3600)
    assert auth.parse_cookie(new_cookie) == u["id"]


def test_rotate_session_secret_invalidates_existing_cookies(auth):
    u = auth.create_user("carol", "passw0rd")
    old = auth.make_cookie(u["id"], int(_time.time()) + 3600)
    assert auth.parse_cookie(old) == u["id"]
    auth.rotate_session_secret(u["id"])
    assert auth.parse_cookie(old) is None


def test_expired_cookie_rejected_regardless_of_signature(auth):
    u = auth.create_user("dave", "passw0rd")
    expired = auth.make_cookie(u["id"], int(_time.time()) - 10)
    assert auth.parse_cookie(expired) is None


def test_tampered_cookie_rejected(auth):
    u = auth.create_user("eve", "passw0rd")
    good = auth.make_cookie(u["id"], int(_time.time()) + 3600)
    # Flip a char in the signature segment.
    uid, exp, sig = good.split(".", 2)
    bad = f"{uid}.{exp}.{sig[:-1]}{'A' if sig[-1] != 'A' else 'B'}"
    assert auth.parse_cookie(bad) is None


def test_garbage_cookie_safe(auth):
    assert auth.parse_cookie("not-a-cookie") is None
    assert auth.parse_cookie("") is None
    assert auth.parse_cookie(None) is None
    assert auth.parse_cookie("1.notanumber.zzz") is None


def test_change_password_endpoint_reissues_cookie(tmp_path, monkeypatch):
    """After /api/auth/change-password rotates the session_secret, the
    response must set a fresh cookie bound to the NEW secret, otherwise
    the browser's old cookie is dead-on-arrival on the next request and
    the user is silently logged out."""
    import sqlite3 as _sq3
    from fastapi.testclient import TestClient
    from api import db as db_mod, auth as auth_mod, server as srv

    db = tmp_path / "auth.sqlite"

    def fc():
        c = _sq3.connect(db); c.row_factory = _sq3.Row; return c

    monkeypatch.setattr(db_mod,   "AUTH_DB_PATH", db)
    monkeypatch.setattr(db_mod,   "connect_auth", fc)
    monkeypatch.setattr(auth_mod, "connect",      fc)
    monkeypatch.setenv("BOINGTRACE_SECRET_KEY", "y" * 32)
    monkeypatch.setattr(auth_mod, "_SECRET", b"")

    auth_mod.ensure_schema()
    auth_mod.create_user("alice", "before6")

    client = TestClient(srv.app, raise_server_exceptions=False)
    r = client.post("/api/auth/login",
                    data={"username": "alice", "password": "before6"})
    assert r.status_code == 200
    pre_cookie = client.cookies.get("bt_session")
    assert pre_cookie

    r = client.post("/api/auth/change-password",
                    json={"current_password": "before6",
                          "new_password":     "after-much-better"})
    assert r.status_code == 200, r.text
    # A fresh cookie should have been set in the response.
    post_cookie = client.cookies.get("bt_session")
    assert post_cookie
    assert post_cookie != pre_cookie

    # And the new cookie must validate against the new secret.
    r = client.get("/api/auth/whoami")
    assert r.status_code == 200
    assert r.json()["user"]["username"] == "alice"


def test_existing_users_get_backfilled_secret_on_ensure_schema(tmp_path, monkeypatch):
    """A DB that was created before this fix (users.session_secret column
    missing OR NULL) gets the column added + filled in by ensure_schema."""
    db = tmp_path / "auth.sqlite"
    # Hand-craft a legacy users table without session_secret.
    c = sqlite3.connect(db)
    c.executescript("""
        CREATE TABLE users (
            id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL,
            display_name TEXT, email TEXT, password_hash TEXT NOT NULL,
            is_admin INTEGER, must_change_password INTEGER, is_active INTEGER,
            created_at INTEGER, created_by INTEGER, last_seen INTEGER
        );
        CREATE TABLE feature_flags (name TEXT PRIMARY KEY, enabled INTEGER,
            description TEXT, updated_at INTEGER, updated_by INTEGER);
        CREATE TABLE audit_log (id INTEGER PRIMARY KEY, ts INTEGER, user_id INTEGER,
            username TEXT, ip TEXT, method TEXT, path TEXT, status INTEGER,
            ms INTEGER, query TEXT, extra TEXT);
    """)
    c.execute(
        "INSERT INTO users (username, password_hash, created_at, is_active) "
        "VALUES (?,?,?,1)", ("legacy_user", "hash", int(_time.time()))
    )
    c.commit(); c.close()

    from api import db as db_mod, auth as auth_mod
    monkeypatch.setattr(db_mod, "AUTH_DB_PATH", db)
    def fc():
        cn = sqlite3.connect(db); cn.row_factory = sqlite3.Row; return cn
    monkeypatch.setattr(db_mod, "connect_auth", fc)
    monkeypatch.setattr(auth_mod, "connect",    fc)

    auth_mod.ensure_schema()
    c = sqlite3.connect(db)
    cols = {r[1] for r in c.execute("PRAGMA table_info(users)")}
    assert "session_secret" in cols
    row = c.execute("SELECT session_secret FROM users").fetchone()
    assert row[0] and len(row[0]) > 0
