"""Authentication / sessions / feature flags / audit log.

Design goals (deliberately small):
  - SQLite tables (users, feature_flags, audit_log) created with
    CREATE TABLE IF NOT EXISTS, so api.db's drop-and-rebuild doesn't wipe
    user accounts.
  - Sessions via signed cookies (HMAC-SHA256(secret, user_id|expires)).
    No JWT, no session store — the cookie IS the credential.
  - Secret loaded from BOINGTRACE_SECRET_KEY env var; if absent, generated
    once and persisted into processed/secret_key so re-creating the
    container doesn't invalidate every cookie.
  - bcrypt for password hashing.
  - bootstrap_admin() runs on first start: if no admin exists, creates
    user 'admin' with the password from BOINGTRACE_ADMIN_PASSWORD. No
    password is ever generated or logged; without the env var no admin
    is created.
  - Optional OIDC sign-in (api/oidc.py) maps an identity (issuer, sub) to
    a local profile via upsert_oidc_user(); the session cookie is the same.

The cookie format:
    bt_session=<user_id>.<expires_at>.<hmac_b64>
"""
from __future__ import annotations
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path
from typing import Optional

import bcrypt

from .db import connect_auth as connect, DB_PATH
from .logging_config import get_logger

log = get_logger("api.auth")

ROOT = Path(__file__).resolve().parent.parent
SECRET_KEY_FILE = ROOT / "processed" / ".secret_key"

COOKIE_NAME    = "bt_session"
COOKIE_MAX_AGE = 60 * 60 * 24 * 30   # 30 days
# Names of feature flags the UI checks. The DB carries any name, but these
# are the ones the app currently understands.
KNOWN_FLAGS = [
    ("feature.ask_ai",     "Ask AI (LLM-powered symptom advisor)"),
    ("feature.search",     "Unified Search tab"),
    ("feature.annotations","User notes per (board, refdes)"),
    ("feature.netscope",   "NetScope raster + parts viewer"),
    ("feature.kicanvas",   "Interactive KiCanvas board viewer"),
    ("feature.pdf_jump",   "PDF.js schematic viewer with refdes highlight"),
    ("feature.eab_corpus", "Allow Ask/Search to surface EAB threads"),
    ("feature.youtube_corpus", "Allow Ask/Search to surface YouTube transcripts"),
    ("feature.amigaorg_corpus","Allow Ask/Search to surface amiga.org threads"),
]


# --------------------------------------------------------------------------
# Secret key + signing
# --------------------------------------------------------------------------

def _load_secret() -> bytes:
    raw = os.environ.get("BOINGTRACE_SECRET_KEY")
    if raw:
        return raw.encode()
    if SECRET_KEY_FILE.exists():
        return SECRET_KEY_FILE.read_bytes()
    SECRET_KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    SECRET_KEY_FILE.write_bytes(key)
    SECRET_KEY_FILE.chmod(0o600)
    log.warning("auth: generated a new secret key at %s — sessions are persistent across restarts", SECRET_KEY_FILE)
    return key


_SECRET: bytes = b""


def secret() -> bytes:
    global _SECRET
    if not _SECRET:
        _SECRET = _load_secret()
    return _SECRET


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _b64_decode(s: str) -> bytes:
    # Base64-urlsafe with padding stripped — restore it.
    pad = "=" * ((4 - len(s) % 4) % 4)
    return base64.urlsafe_b64decode(s + pad)


def _get_session_secret(user_id: int) -> Optional[bytes]:
    """Look up the per-user session_secret. Returns None if the user
    doesn't exist OR is missing a session_secret (which can happen
    immediately post-migration, before we lazily populate one)."""
    try:
        row = connect().execute(
            "SELECT session_secret FROM users WHERE id = ?", (user_id,)
        ).fetchone()
    except Exception:
        # users table may not exist yet on first boot, before ensure_schema().
        return None
    if row is None:
        return None
    raw = row[0]   # row_factory is sqlite3.Row OR tuple; either way [0] works
    if not raw:
        return None
    try:
        return _b64_decode(raw)
    except Exception:
        return None


def make_cookie(user_id: int, expires_at: int,
                session_secret: Optional[bytes] = None) -> str:
    """Build a signed session cookie of the form
    `<user_id>.<expires_at>.<hmac_b64>`.

    The HMAC binds (user_id, expires_at, session_secret), so when the
    user behind a recycled user_id changes (DB reset → new user with
    the same primary key), or when the user rotates their password, the
    session_secret changes and old cookies stop validating. Defends
    against the 2026-06-14 incident where stefan's old cookie validated
    as the new owner of user_id=2 after the DB was recreated.

    If `session_secret` isn't supplied, it's looked up by user_id. A
    user without a session_secret in the DB cannot be issued a cookie
    (returns "" instead of a forged one — callers should treat that as
    a refusal to authenticate)."""
    if session_secret is None:
        session_secret = _get_session_secret(user_id)
    if not session_secret:
        # No secret → can't bind the session safely. Caller mustn't get
        # a cookie at all.
        return ""
    payload = f"{user_id}.{expires_at}".encode()
    sig = hmac.new(secret() + session_secret, payload, hashlib.sha256).digest()
    return f"{user_id}.{expires_at}.{_b64(sig)}"


def parse_cookie(value: Optional[str]) -> Optional[int]:
    """Verify the signature and return the user_id if valid + unexpired.

    The cookie's HMAC is verified against the current per-user
    session_secret, so any change to a user's secret (password change,
    explicit revoke, or recycled user_id from a DB reset) invalidates
    every previously-issued cookie for that id."""
    if not value:
        return None
    try:
        uid_s, exp_s, sig_b64 = value.split(".", 2)
        uid = int(uid_s); exp = int(exp_s)
    except (ValueError, AttributeError):
        return None
    if exp < int(time.time()):
        return None
    sess_secret = _get_session_secret(uid)
    if not sess_secret:
        return None
    expected = make_cookie(uid, exp, session_secret=sess_secret)
    if not expected:
        return None
    if not hmac.compare_digest(value, expected):
        return None
    return uid


def rotate_session_secret(user_id: int) -> None:
    """Generate a fresh 32-byte random session_secret for `user_id` and
    persist it. Invalidates every cookie previously issued to this
    user."""
    new_secret = _b64(secrets.token_bytes(32))
    conn = connect()
    conn.execute("UPDATE users SET session_secret = ? WHERE id = ?",
                 (new_secret, user_id))
    conn.commit()


# --------------------------------------------------------------------------
# Schema + bootstrap
# --------------------------------------------------------------------------

def ensure_schema() -> None:
    conn = connect()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        id                   INTEGER PRIMARY KEY,
        username             TEXT UNIQUE NOT NULL,
        display_name         TEXT,
        email                TEXT,
        password_hash        TEXT NOT NULL,
        is_admin             INTEGER DEFAULT 0,
        must_change_password INTEGER DEFAULT 1,
        is_active            INTEGER DEFAULT 1,
        created_at           INTEGER NOT NULL,
        created_by           INTEGER,
        last_seen            INTEGER,
        -- Random 32 bytes (base64url) bound into every session cookie's
        -- HMAC. Rotated on password change / explicit revoke / DB reset.
        -- See make_cookie() for the security argument.
        session_secret       TEXT
    );

    CREATE TABLE IF NOT EXISTS feature_flags (
        name        TEXT PRIMARY KEY,
        enabled     INTEGER NOT NULL DEFAULT 1,
        description TEXT,
        updated_at  INTEGER NOT NULL,
        updated_by  INTEGER
    );

    CREATE TABLE IF NOT EXISTS audit_log (
        id        INTEGER PRIMARY KEY,
        ts        INTEGER NOT NULL,
        user_id   INTEGER,
        username  TEXT,
        ip        TEXT,
        method    TEXT,
        path      TEXT,
        status    INTEGER,
        ms        INTEGER,
        query     TEXT,
        extra     TEXT   -- JSON for endpoint-specific detail
    );
    CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts DESC);
    CREATE INDEX IF NOT EXISTS idx_audit_user ON audit_log(user_id, ts DESC);
    """)
    conn.commit()

    # Lazy schema migration: older user rows pre-date the `session_secret`
    # column. ALTER TABLE adds it if missing, then any user without a
    # value gets a fresh 32-byte secret (which transparently invalidates
    # every cookie that user might have lingering from before the fix).
    cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
    if "session_secret" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN session_secret TEXT")
        conn.commit()
        log.warning("auth: added users.session_secret column")
    # OIDC identity binding: (issuer, sub) identifies the person, never the
    # username. Nullable, so local accounts are unaffected.
    for col in ("oidc_issuer", "oidc_sub"):
        if col not in cols:
            conn.execute(f"ALTER TABLE users ADD COLUMN {col} TEXT")
            conn.commit()
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_oidc "
                 "ON users(oidc_issuer, oidc_sub) WHERE oidc_sub IS NOT NULL")
    conn.commit()
    # Backfill any user with NULL/empty session_secret.
    missing = [r[0] for r in conn.execute(
        "SELECT id FROM users WHERE session_secret IS NULL OR session_secret = ''"
    )]
    for uid in missing:
        conn.execute("UPDATE users SET session_secret = ? WHERE id = ?",
                     (_b64(secrets.token_bytes(32)), uid))
    if missing:
        conn.commit()
        log.warning("auth: backfilled session_secret for %d existing user(s); "
                    "any previously-issued cookies are now invalid",
                    len(missing))

    # Seed the known feature flags as enabled-by-default if absent.
    now = int(time.time())
    for name, desc in KNOWN_FLAGS:
        conn.execute(
            "INSERT OR IGNORE INTO feature_flags (name, enabled, description, updated_at) "
            "VALUES (?, 1, ?, ?)", (name, desc, now)
        )
    conn.commit()


def oidc_enabled() -> bool:
    """True when OIDC sign-in is configured (issuer + client id set)."""
    return bool(os.environ.get("OIDC_ISSUER", "").strip()
                and os.environ.get("OIDC_CLIENT_ID", "").strip())


def local_login_enabled() -> bool:
    """Password login is on unless OIDC is configured; with OIDC it needs
    LOCAL_LOGIN=true."""
    if not oidc_enabled():
        return True
    return os.environ.get("LOCAL_LOGIN", "").strip().lower() in ("1", "true", "yes", "on")


MIN_ADMIN_PASSWORD = 8


def bootstrap_admin() -> None:
    """Make sure there's at least one admin. Idempotent.

    The password comes only from BOINGTRACE_ADMIN_PASSWORD. It is never
    generated and never written to a log. Without it (and no existing
    admin) nothing is created."""
    if not local_login_enabled():
        return   # OIDC-only: admins come from the role claim
    conn = connect()
    n = conn.execute("SELECT COUNT(*) FROM users WHERE is_admin = 1 AND is_active = 1").fetchone()[0]
    if n:
        return
    pw = os.environ.get("BOINGTRACE_ADMIN_PASSWORD", "")
    if not pw:
        log.error("BOOTSTRAP: no admin user exists and BOINGTRACE_ADMIN_PASSWORD is not set; "
                  "set it (min %d chars) and restart to create the 'admin' account.",
                  MIN_ADMIN_PASSWORD)
        return
    if len(pw) < MIN_ADMIN_PASSWORD:
        log.error("BOOTSTRAP: BOINGTRACE_ADMIN_PASSWORD is shorter than %d chars; "
                  "admin user not created.", MIN_ADMIN_PASSWORD)
        return
    if conn.execute("SELECT 1 FROM users WHERE username = 'admin'").fetchone():
        log.error("BOOTSTRAP: a non-admin user named 'admin' already exists; admin not created.")
        return
    conn.execute(
        "INSERT INTO users (username, display_name, password_hash, is_admin, must_change_password, "
        "                   is_active, created_at, session_secret) "
        "VALUES (?, ?, ?, 1, 1, 1, ?, ?)",
        ("admin", "Administrator", hash_password(pw), int(time.time()),
         _b64(secrets.token_bytes(32)))
    )
    conn.commit()
    log.warning("BOOTSTRAP: created admin user 'admin' from BOINGTRACE_ADMIN_PASSWORD "
                "(must change password at first login).")


# --------------------------------------------------------------------------
# User helpers
# --------------------------------------------------------------------------

# bcrypt.gensalt() defaults to cost 12 (~700ms/verify on mp2's CPU).
# Cost 10 is ~4x faster (~175ms) and still well above the OWASP 2023 floor
# of cost 10 for bcrypt. Lower login latency > extra cost-12 hardening for
# this app (small user set, no admin panel over the public internet).
BCRYPT_COST = 10


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt(BCRYPT_COST)).decode()


def verify_password(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode(), hashed.encode())
    except (ValueError, TypeError):
        return False


def needs_rehash(hashed: str) -> bool:
    """Return True if `hashed` was produced with a cost > BCRYPT_COST and
    should be transparently downgraded on next successful verify.
    bcrypt hashes look like `$2b$12$...` — the cost is the third field."""
    try:
        return int(hashed.split("$")[2]) > BCRYPT_COST
    except (IndexError, ValueError):
        return False


def rehash_password(user_id: int, pw: str) -> None:
    """Persist a fresh hash of `pw` at BCRYPT_COST for this user. Does NOT
    rotate session_secret — this is called after we've already verified
    the user's identity via their current password, so their existing
    sessions stay valid."""
    conn = connect()
    conn.execute("UPDATE users SET password_hash = ? WHERE id = ?",
                 (hash_password(pw), user_id))
    conn.commit()


def get_user(user_id: int) -> Optional[dict]:
    row = connect().execute(
        "SELECT id, username, display_name, email, is_admin, must_change_password, "
        "       is_active, created_at, last_seen, oidc_issuer, oidc_sub "
        "FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    return dict(row) if row else None


def get_user_by_username(username: str) -> Optional[dict]:
    row = connect().execute(
        "SELECT * FROM users WHERE username = ? AND is_active = 1",
        (username,)
    ).fetchone()
    return dict(row) if row else None


def get_user_by_oidc(issuer: str, sub: str) -> Optional[dict]:
    row = connect().execute(
        "SELECT * FROM users WHERE oidc_issuer = ? AND oidc_sub = ?", (issuer, sub)
    ).fetchone()
    return dict(row) if row else None


def _sanitize_username(raw: str) -> str:
    out = "".join(c if (c.isalnum() or c in "._-") else "_" for c in (raw or "").strip())
    return out[:64].strip("._-") or ""


def upsert_oidc_user(issuer: str, sub: str, preferred_username: str = "",
                     email: str = "", display_name: str = "",
                     is_admin: bool = False) -> dict:
    """Find the profile for (issuer, sub), creating it on first sign-in, and
    re-sync is_admin / email / display_name. Matching is by identity only,
    never by username, so an IdP user called 'admin' cannot become the
    local admin. OIDC profiles get an unusable password hash."""
    conn = connect()
    row = get_user_by_oidc(issuer, sub)
    if row:
        conn.execute(
            "UPDATE users SET is_admin = ?, email = ?, display_name = ? WHERE id = ?",
            (1 if is_admin else 0, email or row.get("email") or "",
             display_name or row.get("display_name") or row["username"], row["id"]))
        conn.commit()
        return get_user(row["id"])
    base = (_sanitize_username(preferred_username)
            or _sanitize_username((email or "").split("@")[0])
            or _sanitize_username(sub) or "user")
    name, i = base, 1
    while conn.execute("SELECT 1 FROM users WHERE username = ?", (name,)).fetchone():
        i += 1
        name = f"{base}-{i}"
    cur = conn.execute(
        "INSERT INTO users (username, display_name, email, password_hash, is_admin, "
        "                   must_change_password, is_active, created_at, session_secret, "
        "                   oidc_issuer, oidc_sub) "
        "VALUES (?,?,?,?,?,0,1,?,?,?,?)",
        (name, display_name or preferred_username or name, email or "", "!",
         1 if is_admin else 0, int(time.time()), _b64(secrets.token_bytes(32)),
         issuer, sub))
    conn.commit()
    return get_user(cur.lastrowid)


def touch_last_seen(user_id: int) -> None:
    conn = connect()
    conn.execute("UPDATE users SET last_seen = ? WHERE id = ?",
                 (int(time.time()), user_id))
    conn.commit()


def list_users() -> list[dict]:
    return [dict(r) for r in connect().execute(
        "SELECT id, username, display_name, email, is_admin, must_change_password, "
        "       is_active, created_at, last_seen "
        "FROM users ORDER BY created_at"
    )]


def create_user(username: str, password: str, display_name: str = "",
                email: str = "", is_admin: bool = False,
                created_by: Optional[int] = None) -> dict:
    if not username or not password:
        raise ValueError("username and password required")
    if len(password) < 6:
        raise ValueError("password must be at least 6 chars")
    conn = connect()
    if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
        raise ValueError(f"username {username!r} already exists")
    sess_secret = _b64(secrets.token_bytes(32))
    cur = conn.execute(
        "INSERT INTO users (username, display_name, email, password_hash, "
        "                   is_admin, must_change_password, is_active, created_at, "
        "                   created_by, session_secret) "
        "VALUES (?,?,?,?,?,1,1,?,?,?)",
        (username, display_name or username, email or "",
         hash_password(password), 1 if is_admin else 0,
         int(time.time()), created_by, sess_secret)
    )
    conn.commit()
    return get_user(cur.lastrowid)


def set_password(user_id: int, new_password: str) -> None:
    """Change a user's password AND rotate their session_secret, which
    invalidates every previously-issued cookie for them. Standard pattern
    (Devise et al.) — a password change should log out other devices."""
    if len(new_password) < 6:
        raise ValueError("password must be at least 6 chars")
    new_sess = _b64(secrets.token_bytes(32))
    conn = connect()
    conn.execute(
        "UPDATE users SET password_hash = ?, must_change_password = 0, "
        "                 session_secret = ? WHERE id = ?",
        (hash_password(new_password), new_sess, user_id)
    )
    conn.commit()


def set_admin(user_id: int, is_admin: bool) -> None:
    conn = connect()
    conn.execute("UPDATE users SET is_admin = ? WHERE id = ?",
                 (1 if is_admin else 0, user_id))
    conn.commit()


def set_active(user_id: int, is_active: bool) -> None:
    conn = connect()
    conn.execute("UPDATE users SET is_active = ? WHERE id = ?",
                 (1 if is_active else 0, user_id))
    conn.commit()


# --------------------------------------------------------------------------
# Feature flags
# --------------------------------------------------------------------------

def list_flags() -> list[dict]:
    return [dict(r) for r in connect().execute(
        "SELECT name, enabled, description, updated_at, updated_by "
        "FROM feature_flags ORDER BY name"
    )]


def flag_enabled(name: str) -> bool:
    row = connect().execute(
        "SELECT enabled FROM feature_flags WHERE name = ?", (name,)
    ).fetchone()
    return bool(row and row["enabled"])


def set_flag(name: str, enabled: bool, updated_by: Optional[int] = None,
             description: Optional[str] = None) -> None:
    conn = connect()
    if conn.execute("SELECT 1 FROM feature_flags WHERE name = ?", (name,)).fetchone():
        conn.execute(
            "UPDATE feature_flags SET enabled = ?, updated_at = ?, updated_by = ?"
            + (", description = ?" if description is not None else "")
            + " WHERE name = ?",
            ((1 if enabled else 0, int(time.time()), updated_by, *( [description] if description is not None else [] ), name))
        )
    else:
        conn.execute(
            "INSERT INTO feature_flags (name, enabled, description, updated_at, updated_by) "
            "VALUES (?,?,?,?,?)",
            (name, 1 if enabled else 0, description or "", int(time.time()), updated_by)
        )
    conn.commit()


# --------------------------------------------------------------------------
# Audit log
# --------------------------------------------------------------------------

def write_audit(user_id: Optional[int], username: Optional[str],
                ip: Optional[str], method: str, path: str,
                status: int, ms: int, query: Optional[str] = None,
                extra: Optional[dict] = None) -> None:
    try:
        conn = connect()
        conn.execute(
            "INSERT INTO audit_log (ts, user_id, username, ip, method, path, "
            "                       status, ms, query, extra) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (int(time.time()), user_id, username, ip, method, path,
             status, ms, query, json.dumps(extra) if extra else None)
        )
        conn.commit()
    except Exception as e:
        log.warning("audit insert failed: %s", e)


def list_audit(limit: int = 200, offset: int = 0,
               user_id: Optional[int] = None) -> list[dict]:
    where = ""
    params: list = []
    if user_id is not None:
        where = " WHERE user_id = ?"; params.append(user_id)
    params.extend([limit, offset])
    return [dict(r) for r in connect().execute(
        f"SELECT * FROM audit_log{where} ORDER BY id DESC LIMIT ? OFFSET ?", params
    )]
