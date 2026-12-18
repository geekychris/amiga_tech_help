"""FastAPI server for the Amiga knowledge base.

Endpoints:
    GET /api/stats                          corpus summary
    GET /api/search?q=...&limit=20          FTS5 keyword search
    GET /api/issues?refdes=U175&model=A4000 structured lookup by chip/refdes/model
    GET /api/issues?chip=Paula              ditto by custom-chip name
    GET /api/section/{id}                   full text of a section

Also serves /viewer/, /kicad/, /raw/ as static files so the same origin
hosts the UI and the API (no CORS needed).

Run:
    uvicorn api.server:app --reload --port 8765
"""
from __future__ import annotations
from pathlib import Path
from typing import Optional

import os
import sqlite3
import time

from fastapi import FastAPI, HTTPException, Query, Request, Response, Form, Depends, Cookie, UploadFile, File
from fastapi.staticfiles import StaticFiles
from fastapi.responses import RedirectResponse, JSONResponse, FileResponse, HTMLResponse
from pydantic import BaseModel
import time as _time

from .db import connect, connect_auth, DB_PATH
from .advise import advise
from . import annotations as anno
from . import auth as auth_mod
from . import oidc as oidc_mod
from . import llm as llm_mod
from . import llm_log as llm_log_mod
from . import feedback as feedback_mod
from . import board_images as board_images_mod
from .logging_config import get_logger

log = get_logger("api.server")

ROOT = Path(__file__).resolve().parent.parent

app = FastAPI(title="amiga-knowledge", version="0.1")

# Make sure user-data tables exist and there's at least one admin. The
# corpus tables get DROPped + rebuilt on every `python -m api.db` run,
# but these are user-generated and must survive. All schemas use
# CREATE TABLE IF NOT EXISTS so they're no-ops after first run.
try:
    anno.ensure_schema()
except Exception as e:
    log.warning("annotations.ensure_schema() failed: %s — table will be created lazily", e)
try:
    auth_mod.ensure_schema()
    auth_mod.bootstrap_admin()
except Exception as e:
    log.warning("auth bootstrap failed: %s", e)
try:
    llm_log_mod.ensure_schema()
except Exception as e:
    log.warning("llm_log.ensure_schema() failed: %s", e)
try:
    feedback_mod.ensure_schema()
except Exception as e:
    log.warning("feedback.ensure_schema() failed: %s", e)
try:
    board_images_mod.ensure_schema()
except Exception as e:
    log.warning("board_images.ensure_schema() failed: %s", e)


# ---- auth helpers + middleware ------------------------------------------
# Paths that are reachable without a session cookie. Everything else
# requires the user to be logged in.
PUBLIC_PATH_PREFIXES = (
    "/api/auth/",
    "/auth/oidc/",           # OIDC login + callback (no session yet)
    "/api/advise/feedback",  # anonymous votes are deliberately allowed
    "/api/health",           # docker healthcheck + scripts/stack.sh
    "/viewer/login.html",
    "/viewer/about.html",
    "/viewer/boingtrace.png",
    "/viewer/ask-tab.css",   # so login.html's shared styling renders
    "/docs", "/openapi.json", "/redoc",
)


def _get_current_user(request: Request) -> Optional[dict]:
    cookie = request.cookies.get(auth_mod.COOKIE_NAME)
    uid = auth_mod.parse_cookie(cookie)
    if uid is None:
        return None
    return auth_mod.get_user(uid)


def require_user(request: Request) -> dict:
    u = _get_current_user(request)
    if u is None or not u.get("is_active"):
        raise HTTPException(401, "login required")
    return u


def require_admin(request: Request) -> dict:
    u = require_user(request)
    if not u.get("is_admin"):
        raise HTTPException(403, "admin required")
    return u


def _path_is_public(path: str) -> bool:
    return any(path.startswith(p) for p in PUBLIC_PATH_PREFIXES)


@app.middleware("http")
async def auth_and_audit_middleware(request: Request, call_next):
    """Single middleware that both gatekeeps unauthenticated requests AND
    records every request to the audit_log table (with user identity if
    known)."""
    t0 = _time.perf_counter()
    path = request.url.path

    # The static request-logger middleware below is the original; keep
    # it skipping noisy assets. For everything else, gatekeep.
    public = _path_is_public(path) or path == "/" or path.endswith(
        (".css", ".js", ".png", ".jpg", ".svg", ".ico", ".woff2", ".mjs", ".map", ".pdf")
    )

    current = _get_current_user(request)

    # Gatekeep: HTML / API requests require auth unless the path is public.
    if not public and current is None:
        # API → 401 JSON. HTML → 302 to login.
        if path.startswith("/api/"):
            return JSONResponse({"detail": "login required"}, status_code=401)
        return RedirectResponse(url=f"/viewer/login.html?next={path}", status_code=302)

    # If admin-only path, enforce.
    if path.startswith("/viewer/admin") or path.startswith("/api/admin/"):
        if current is None or not current.get("is_admin"):
            if path.startswith("/api/"):
                return JSONResponse({"detail": "admin required"}, status_code=403)
            return RedirectResponse(url="/viewer/login.html", status_code=302)

    response = await call_next(request)

    dt_ms = int((_time.perf_counter() - t0) * 1000)

    # Audit only API + viewer page hits — skip purely static assets to keep
    # the table readable.
    audit_worthy = path.startswith("/api/") or (
        path.startswith("/viewer/") and path.endswith((".html", "/"))
    ) or path == "/"
    if audit_worthy and not path.startswith(("/api/llm/health", "/api/stats", "/api/health")):
        try:
            auth_mod.write_audit(
                user_id  = current["id"] if current else None,
                username = current["username"] if current else None,
                ip       = request.client.host if request.client else None,
                method   = request.method,
                path     = path,
                status   = response.status_code,
                ms       = dt_ms,
                query    = request.url.query[:500] if request.url.query else None,
            )
        except Exception as e:
            log.warning("audit write failed: %s", e)
    # Refresh last_seen lazily.
    if current:
        try: auth_mod.touch_last_seen(current["id"])
        except Exception: pass
    return response


# ---- auth endpoints ------------------------------------------------------

@app.post("/api/auth/login")
def auth_login(response: Response, username: str = Form(...), password: str = Form(...)):
    if not auth_mod.local_login_enabled():
        raise HTTPException(403, "password login is disabled; use single sign-on")
    user = auth_mod.get_user_by_username(username)
    if not user or not auth_mod.verify_password(password, user["password_hash"]):
        raise HTTPException(401, "invalid username or password")
    if not user.get("is_active"):
        raise HTTPException(403, "account disabled")
    # Transparent bcrypt downgrade: if the stored hash is at a higher
    # cost than the current default, rehash it now that we have the
    # plaintext. Next login will be ~4x faster.
    if auth_mod.needs_rehash(user["password_hash"]):
        try:
            auth_mod.rehash_password(user["id"], password)
        except Exception as e:
            log.warning("bcrypt rehash failed for uid=%s: %s", user["id"], e)
    exp = int(_time.time()) + auth_mod.COOKIE_MAX_AGE
    cookie = auth_mod.make_cookie(user["id"], exp)
    response.set_cookie(auth_mod.COOKIE_NAME, cookie,
                        max_age=auth_mod.COOKIE_MAX_AGE,
                        httponly=True, samesite="lax",
                        secure=_cookie_secure())
    return {
        "ok": True,
        "user": {
            "id": user["id"], "username": user["username"],
            "display_name": user["display_name"], "is_admin": user["is_admin"],
            "must_change_password": user["must_change_password"],
        },
    }


def _cookie_secure() -> bool:
    """Mark cookies Secure when the app is served over https (known from
    OIDC_REDIRECT_URI); plain-http standalone installs keep working."""
    return os.environ.get("OIDC_REDIRECT_URI", "").lower().startswith("https://")


def _oidc_redirect_uri(request: Request) -> str:
    cfg = oidc_mod.config()
    if cfg and cfg["redirect_uri"]:
        return cfg["redirect_uri"]
    return str(request.base_url).rstrip("/") + "/auth/oidc/callback"


def _denied_page(title: str, message: str, status: int) -> HTMLResponse:
    from html import escape
    body = (f"<!doctype html><meta charset=utf-8><title>{escape(title)}</title>"
            "<body style='font:15px system-ui;background:#0e0e14;color:#ddd;"
            "display:flex;justify-content:center;padding-top:15vh'>"
            "<div style='max-width:460px'>"
            f"<h1 style='color:#f88'>{escape(title)}</h1><p>{escape(message)}</p>"
            "<p><a style='color:#9df' href='/viewer/login.html'>Back to sign-in</a></p>"
            "</div></body>")
    return HTMLResponse(body, status_code=status)


@app.get("/api/auth/config")
def auth_config():
    return {"oidc": auth_mod.oidc_enabled(),
            "local_login": auth_mod.local_login_enabled()}


@app.get("/auth/oidc/login")
def oidc_login(request: Request, next: str = "/"):
    if not auth_mod.oidc_enabled():
        raise HTTPException(404, "not found")
    try:
        url, state_cookie = oidc_mod.build_authorize_redirect(
            _oidc_redirect_uri(request), next)
    except oidc_mod.OIDCError as e:
        return _denied_page("Sign-in unavailable", str(e), e.status)
    resp = RedirectResponse(url, status_code=302)
    resp.set_cookie(oidc_mod.STATE_COOKIE, state_cookie, max_age=oidc_mod.STATE_TTL,
                    httponly=True, samesite="lax", secure=_cookie_secure(),
                    path="/auth/oidc/")
    return resp


@app.get("/auth/oidc/callback")
def oidc_callback(request: Request, code: str = "", state: str = "",
                  error: str = "", error_description: str = ""):
    if not auth_mod.oidc_enabled():
        raise HTTPException(404, "not found")
    ip = request.client.host if request.client else None

    def audit(status, user, extra):
        auth_mod.write_audit(user["id"] if user else None,
                             user["username"] if user else None, ip, "GET",
                             "/auth/oidc/callback", status, 0, None, extra)

    def fail(title, msg, status):
        r = _denied_page(title, msg, status)
        r.delete_cookie(oidc_mod.STATE_COOKIE, path="/auth/oidc/")
        return r

    if error:
        return fail("Sign-in failed", "The identity provider reported an error.", 400)
    state_cookie = request.cookies.get(oidc_mod.STATE_COOKIE)
    try:
        ident = oidc_mod.complete_login(code, state, state_cookie)
    except oidc_mod.OIDCError as e:
        return fail("Sign-in failed", str(e), e.status)
    extra = {"issuer": ident["issuer"], "sub": ident["sub"],
             "preferred_username": ident["preferred_username"],
             "email": ident["email"], "roles": ident["roles"]}
    existing = auth_mod.get_user_by_oidc(ident["issuer"], ident["sub"])
    if not ident["allowed"] or (existing and not existing.get("is_active")):
        if existing:
            # Revoked: kill any live cookies for this profile.
            auth_mod.rotate_session_secret(existing["id"])
        audit(403, existing, {**extra, "event": "oidc_refused"})
        return fail("Access not granted",
                    "Your account signed in, but it has no role for this app. "
                    "Ask an administrator to grant you the viewer, editor or "
                    "admin role.", 403)
    user = auth_mod.upsert_oidc_user(
        ident["issuer"], ident["sub"], ident["preferred_username"],
        ident["email"], ident["name"], ident["is_admin"])
    exp = int(_time.time()) + auth_mod.COOKIE_MAX_AGE
    cookie = auth_mod.make_cookie(user["id"], exp)
    if not cookie:
        return fail("Sign-in failed", "Could not start a session.", 500)
    audit(302, user, {**extra, "event": "oidc_login"})
    resp = RedirectResponse(ident["next"], status_code=302)
    resp.set_cookie(auth_mod.COOKIE_NAME, cookie, max_age=auth_mod.COOKIE_MAX_AGE,
                    httponly=True, samesite="lax", secure=_cookie_secure())
    resp.delete_cookie(oidc_mod.STATE_COOKIE, path="/auth/oidc/")
    return resp


@app.post("/api/auth/logout")
def auth_logout(response: Response):
    response.delete_cookie(auth_mod.COOKIE_NAME)
    return {"ok": True}


@app.get("/api/auth/whoami")
def auth_whoami(request: Request):
    u = _get_current_user(request)
    if not u:
        return {"authenticated": False}
    return {"authenticated": True, "user": {
        "id": u["id"], "username": u["username"],
        "display_name": u["display_name"], "is_admin": u["is_admin"],
        "must_change_password": u["must_change_password"],
        "email": u.get("email") or "",
        "auth_source": "oidc" if u.get("oidc_sub") else "local",
    }}


class ChangePasswordBody(BaseModel):
    current_password: str
    new_password:     str


@app.post("/api/auth/change-password")
def auth_change_password(request: Request, response: Response,
                         body: ChangePasswordBody):
    u = require_user(request)
    full = auth_mod.get_user_by_username(u["username"])
    if full.get("oidc_sub") or full["password_hash"] == "!":
        raise HTTPException(400, "this account signs in through single sign-on; "
                                 "it has no local password")
    if not auth_mod.verify_password(body.current_password, full["password_hash"]):
        raise HTTPException(401, "current password incorrect")
    auth_mod.set_password(u["id"], body.new_password)
    # set_password() rotates session_secret, which invalidates EVERY
    # existing cookie for this user — including the one the browser is
    # using right now. Re-issue a fresh one against the new secret so
    # the user stays logged in. (Without this, the next request after
    # change-password redirects back to /login.html.)
    exp = int(_time.time()) + auth_mod.COOKIE_MAX_AGE
    cookie = auth_mod.make_cookie(u["id"], exp)
    if cookie:
        response.set_cookie(auth_mod.COOKIE_NAME, cookie,
                            max_age=auth_mod.COOKIE_MAX_AGE,
                            httponly=True, samesite="lax",
                            secure=_cookie_secure())
    return {"ok": True}


# ---- admin endpoints -----------------------------------------------------

import os as _os
import urllib.request as _urlreq
import urllib.error as _urlerr

GRAVEL_URL = _os.environ.get("GRAVEL_URL", "http://127.0.0.1:8766")


_GRAVEL_USER_READ_PATHS = {
    "v1/schema", "v1/stats", "v1/query",
}


def _is_user_gravel_read(method: str, rest: str) -> bool:
    """Whitelist for the non-admin Gravel proxy: only safe reads."""
    if method == "GET":
        if rest in _GRAVEL_USER_READ_PATHS:
            return True
        if rest.startswith("v1/node/") or rest.startswith("v1/node-by-key/") \
                or rest.startswith("v1/nodes-of-type/") or rest.startswith("v1/neighbors/"):
            return True
        return False
    if method == "POST" and rest == "v1/query":
        return True
    return False


async def _proxy_gravel(request: Request, rest: str) -> Response:
    upstream = GRAVEL_URL.rstrip("/") + "/" + rest
    if request.url.query:
        upstream += "?" + request.url.query
    body = await request.body()
    req = _urlreq.Request(
        upstream,
        data=body if body else None,
        method=request.method,
    )
    ct = request.headers.get("content-type")
    if ct:
        req.add_header("Content-Type", ct)
    try:
        with _urlreq.urlopen(req, timeout=30) as resp:
            return Response(
                content=resp.read(),
                status_code=resp.status,
                media_type=resp.headers.get("content-type", "application/octet-stream"),
            )
    except _urlerr.HTTPError as e:
        return Response(content=e.read(), status_code=e.code,
                        media_type=e.headers.get("content-type", "text/plain"))
    except Exception as e:
        return JSONResponse({"error": f"gravel-server unreachable: {e}"}, status_code=502)


@app.api_route(
    "/api/gravel/{rest:path}",
    methods=["GET", "POST", "OPTIONS"],
)
async def gravel_proxy_readonly(request: Request, rest: str):
    """Non-admin Gravel proxy. Reads only; writes go to /api/admin/gravel/."""
    if request.method == "OPTIONS":
        return Response(status_code=204)
    if not _is_user_gravel_read(request.method, rest):
        raise HTTPException(403, "this gravel route is admin-only")
    return await _proxy_gravel(request, rest)


@app.api_route(
    "/api/admin/gravel/{rest:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
)
async def admin_gravel_proxy(request: Request, rest: str):
    """Same-origin reverse-proxy for gravel-server, admin-only.

    Middleware already enforces is_admin for `/api/admin/`; this handler
    just streams the upstream response. Lets the admin graph viewer use
    `fetch('/api/admin/gravel/v1/...')` without CORS or a second login.
    """
    require_admin(request)
    return await _proxy_gravel(request, rest)


class CreateUserBody(BaseModel):
    username:     str
    password:     str
    display_name: Optional[str] = ""
    email:        Optional[str] = ""
    is_admin:     bool = False


class SetFlagBody(BaseModel):
    enabled: bool


@app.get("/api/admin/users")
def admin_list_users(request: Request):
    require_admin(request)
    return {"users": auth_mod.list_users()}


@app.post("/api/admin/users")
def admin_create_user(request: Request, body: CreateUserBody):
    u = require_admin(request)
    try:
        new = auth_mod.create_user(body.username, body.password,
                                    body.display_name or "", body.email or "",
                                    is_admin=body.is_admin, created_by=u["id"])
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"user": new}


@app.delete("/api/admin/users/{user_id}")
def admin_disable_user(request: Request, user_id: int):
    require_admin(request)
    auth_mod.set_active(user_id, False)
    return {"ok": True}


@app.post("/api/admin/users/{user_id}/reset-password")
def admin_reset_password(request: Request, user_id: int, new_password: str = Form(...)):
    require_admin(request)
    auth_mod.set_password(user_id, new_password)
    # Force the next login to ask for a fresh one. Users live in the
    # auth DB, not the corpus DB — use connect_auth.
    c = connect_auth()
    c.execute("UPDATE users SET must_change_password = 1 WHERE id = ?", (user_id,))
    c.commit()
    return {"ok": True}


@app.post("/api/admin/users/{user_id}/set-admin")
def admin_set_admin(request: Request, user_id: int, is_admin: bool = Form(...)):
    require_admin(request)
    auth_mod.set_admin(user_id, is_admin)
    return {"ok": True}


@app.get("/api/admin/flags")
def admin_list_flags(request: Request):
    require_admin(request)
    return {"flags": auth_mod.list_flags()}


@app.get("/api/features")
def public_feature_flags(request: Request):
    """Anyone authenticated can read the flag set so the UI can hide
    disabled features. The actual gatekeeping happens server-side."""
    require_user(request)
    flags = {f["name"]: bool(f["enabled"]) for f in auth_mod.list_flags()}
    return {"flags": flags}


@app.patch("/api/admin/flags/{flag_name}")
def admin_set_flag(request: Request, flag_name: str, body: SetFlagBody):
    u = require_admin(request)
    auth_mod.set_flag(flag_name, body.enabled, updated_by=u["id"])
    return {"ok": True}


@app.get("/api/admin/audit")
def admin_audit(request: Request, limit: int = 200, offset: int = 0,
                user_id: Optional[int] = None):
    require_admin(request)
    return {"events": auth_mod.list_audit(limit=limit, offset=offset, user_id=user_id)}


@app.middleware("http")
async def request_logger(request: Request, call_next):
    """Log each request: method, path, query, status, duration. Skips static
    assets to keep the log readable when the viewer pulls SVGs.
    """
    t0 = time.perf_counter()
    path = request.url.path
    # Skip noisy static fetches — we still log /api/* and /viewer/*.html.
    skip = path.startswith(("/kicad/_svg_cache/", "/raw/", "/api/health"))
    skip = skip or path.endswith((".svg", ".png", ".jpg", ".css", ".js", ".ico"))
    response = await call_next(request)
    if not skip:
        dt_ms = (time.perf_counter() - t0) * 1000
        q = ("?" + request.url.query) if request.url.query else ""
        if path.startswith("/auth/oidc/") and q:
            q = "?<redacted>"   # authorization code + state: never logged
        log.info("%s %s%s -> %d  (%.0f ms)",
                 request.method, path, q, response.status_code, dt_ms)
    return response


def _section_row_to_dict(r) -> dict:
    return {
        "id": r["id"],
        "source_url": r["source_url"],
        "post_id": r["post_id"],
        "title": r["title"],
        "heading": r["heading"],
        "section_idx": r["section_idx"],
        "char_count": r["char_count"],
        "source": _source_label(r["source_url"]),
    }


# Mechanical source mapping. Each entry is (label, LIKE-pattern) — both
# applied in SQL (via `_source_case_sql`) for facet/filter queries and in
# Python (via `_source_label`) when projecting individual rows. Hardcoded so
# the filter/facet stays cheap (no JOIN) and so the same label is used
# everywhere — add a row here when a new crawler comes online.
SOURCE_LABELS: list[tuple[str, str]] = [
    ("youtube",   "%youtube.com%"),
    ("hertell",   "%hertell%"),
    ("eab",       "%eab.abime%"),
    ("amigaorg",  "%amiga.org%"),
    ("amigawiki", "%amigawiki%"),
]
SOURCE_LABEL_SET = {label for label, _ in SOURCE_LABELS} | {"other"}


def _source_case_sql(col: str = "s.source_url") -> str:
    """SQL CASE that turns a source_url into the friendly source label.

    Patterns are hardcoded constants (not user input), so direct
    interpolation is safe. The expression is wrapped in parens so callers
    can plonk it into WHERE / SELECT / GROUP BY without precedence
    surprises.
    """
    whens = " ".join(
        f"WHEN {col} LIKE '{pat}' THEN '{label}'"
        for label, pat in SOURCE_LABELS
    )
    return f"(CASE {whens} ELSE 'other' END)"


def _source_label(url: Optional[str]) -> str:
    if not url:
        return "other"
    low = url.lower()
    for label, pat in SOURCE_LABELS:
        if pat.strip("%") in low:
            return label
    return "other"


def _refdes_for_sections(conn, section_ids: list[int]) -> dict[int, dict]:
    """Return {section_id: {refdes: [...], chips: [...], models: [...]}}
    so the UI can render clickable pills inside each result card.
    """
    if not section_ids:
        return {}
    placeholders = ",".join("?" * len(section_ids))
    out: dict[int, dict] = {sid: {"refdes": [], "chips": [], "models": []} for sid in section_ids}
    for r in conn.execute(
        f"SELECT section_id, refdes, cnt FROM section_refdes "
        f"WHERE section_id IN ({placeholders}) ORDER BY cnt DESC",
        section_ids,
    ):
        out[r["section_id"]]["refdes"].append({"refdes": r["refdes"], "cnt": r["cnt"]})
    for r in conn.execute(
        f"SELECT section_id, chip, cnt FROM section_chips "
        f"WHERE section_id IN ({placeholders}) ORDER BY cnt DESC",
        section_ids,
    ):
        out[r["section_id"]]["chips"].append({"chip": r["chip"], "cnt": r["cnt"]})
    for r in conn.execute(
        f"SELECT section_id, model FROM section_models "
        f"WHERE section_id IN ({placeholders})",
        section_ids,
    ):
        out[r["section_id"]]["models"].append(r["model"])
    return out


@app.get("/api/health")
def health(deep: bool = False) -> JSONResponse:
    """Unauthenticated liveness + data-readiness probe.

    Returns 200 whenever the process is serving and the knowledge DB opens,
    so the docker healthcheck doesn't flap when spark (the LLM host) is down.
    `?deep=1` also probes gravel + Ollama; those are reported, not enforced.
    """
    from . import vec as vec_mod
    from .llm import OLLAMA_URL
    out: dict = {"status": "ok"}
    try:
        c = connect()
        out["sections"] = c.execute("SELECT COUNT(*) FROM sections").fetchone()[0]
        try:
            out["embeddings"] = c.execute(
                "SELECT COUNT(*) FROM section_embeddings").fetchone()[0]
        except sqlite3.OperationalError:
            out["embeddings"] = 0
        out["vec_index"] = vec_mod.has_index()
    except Exception as e:
        return JSONResponse({"status": "error", "error": f"knowledge DB: {e}"},
                            status_code=503)
    if deep:
        for name, url in (("gravel", f"{GRAVEL_URL}/v1/stats"),
                          ("ollama", f"{OLLAMA_URL}/api/tags")):
            try:
                with _urlreq.urlopen(url, timeout=3) as r:
                    out[name] = r.status == 200
            except Exception:
                out[name] = False
    return JSONResponse(out)


@app.get("/api/stats")
def stats() -> dict:
    if not DB_PATH.exists():
        raise HTTPException(503, "knowledge DB not built — run `python -m api.db`")
    c = connect()
    out = {
        "sources":       c.execute("SELECT COUNT(*) FROM sources").fetchone()[0],
        "sections":      c.execute("SELECT COUNT(*) FROM sections").fetchone()[0],
        "unique_refdes": c.execute("SELECT COUNT(DISTINCT refdes) FROM section_refdes").fetchone()[0],
        "unique_chips":  c.execute("SELECT COUNT(DISTINCT chip) FROM section_chips").fetchone()[0],
        "unique_models": c.execute("SELECT COUNT(DISTINCT model) FROM section_models").fetchone()[0],
    }
    # top_refdes is annotated with how many schematic PDFs contain the
    # token. A token that appears in 0 schematics is almost certainly a
    # false positive (F12 = WinUAE key, R1200 = ReAmiga shorthand).
    out["top_refdes"] = [
        {"refdes": r["refdes"], "n": r["n"],
         "schematics": r["schem_count"],
         "validated": bool(r["schem_count"])}
        for r in c.execute(
            """
            SELECT sr.refdes,
                   SUM(sr.cnt) AS n,
                   (SELECT COUNT(DISTINCT pdf_file)
                    FROM schematic_refdes WHERE refdes = sr.refdes) AS schem_count
            FROM section_refdes sr
            GROUP BY sr.refdes
            ORDER BY n DESC
            LIMIT 25
            """
        )
    ]
    out["top_chips"] = [
        {"chip": r["chip"], "n": r["n"]}
        for r in c.execute(
            "SELECT chip, SUM(cnt) AS n FROM section_chips "
            "GROUP BY chip ORDER BY n DESC LIMIT 15"
        )
    ]
    out["models"] = [
        {"model": r["model"], "n": r["n"]}
        for r in c.execute(
            "SELECT model, COUNT(*) AS n FROM section_models "
            "GROUP BY model ORDER BY n DESC"
        )
    ]
    return out


@app.get("/api/search")
def search(
    q: str = Query(..., min_length=2, description="FTS5 query string"),
    limit: int = Query(20, ge=1, le=100),
) -> dict:
    c = connect()
    rows = c.execute(
        """
        SELECT s.*,
               snippet(sections_fts, 2, '<mark>', '</mark>', '…', 18) AS snippet,
               rank
        FROM sections_fts
        JOIN sections s ON s.id = sections_fts.rowid
        WHERE sections_fts MATCH ?
        ORDER BY rank
        LIMIT ?
        """,
        (q, limit),
    ).fetchall()
    ids = [r["id"] for r in rows]
    extras = _refdes_for_sections(c, ids)
    return {
        "query": q,
        "count": len(rows),
        "results": [
            {**_section_row_to_dict(r),
             "snippet": r["snippet"], "rank": r["rank"],
             **extras.get(r["id"], {})}
            for r in rows
        ],
    }


@app.get("/api/filter")
def filter_sections(
    refdes: Optional[str] = Query(None, description="refdes(es); comma-separated for OR"),
    chip:   Optional[str] = Query(None, description="chip(s); comma-separated for OR"),
    model:  Optional[str] = Query(None, description="model(s); comma-separated for OR"),
    source: Optional[str] = Query(None, description="source label(s); comma-separated for OR (hertell|youtube|eab|amigawiki|other)"),
    q:      Optional[str] = Query(None, description="full-text substring (FTS5 syntax)"),
    min_chars: Optional[int] = Query(None, ge=0),
    max_chars: Optional[int] = Query(None, ge=0),
    sort:   str = Query("score", regex="^(score|chars|title|recent)$"),
    limit:  int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict:
    """Parametric AND-filter over the section corpus.

    Each of `refdes`, `chip`, `model`, `source` may be a comma-separated
    OR-set ("U175,U176") — within that field the values are OR-ed; across
    fields the filters are AND-ed. `q` adds an FTS5 substring match against
    sections_fts. `sort` ∈ {score, chars, title, recent}.

    Returns:
      { total, count, offset, results: [...], facets: {...} }
    """
    c = connect()
    refdes_list = [r.strip().upper() for r in (refdes or "").split(",") if r.strip()]
    chip_list   = [c2.strip()         for c2 in (chip or "").split(",")   if c2.strip()]
    model_list  = [m.strip().upper()  for m in (model or "").split(",")   if m.strip()]
    # Source labels are lowercase tokens (hertell/youtube/eab/amigawiki/other).
    # Anything unrecognised is silently dropped — the alternative (returning
    # an empty result set) would be confusing for typos.
    source_list = [s.strip().lower()  for s in (source or "").split(",")  if s.strip()]
    source_list = [s for s in source_list if s in SOURCE_LABEL_SET]

    where: list[str] = []
    params: list[object] = []

    if refdes_list:
        ph = ",".join("?" * len(refdes_list))
        where.append(f"s.id IN (SELECT section_id FROM section_refdes WHERE refdes IN ({ph}))")
        params.extend(refdes_list)
    if chip_list:
        ph = ",".join("?" * len(chip_list))
        where.append(f"s.id IN (SELECT section_id FROM section_chips WHERE chip IN ({ph}))")
        params.extend(chip_list)
    if model_list:
        ph = ",".join("?" * len(model_list))
        where.append(f"s.id IN (SELECT section_id FROM section_models WHERE model IN ({ph}))")
        params.extend(model_list)
    if source_list:
        ph = ",".join("?" * len(source_list))
        where.append(f"{_source_case_sql()} IN ({ph})")
        params.extend(source_list)
    if q:
        where.append("s.id IN (SELECT rowid FROM sections_fts WHERE sections_fts MATCH ?)")
        params.append(q)
    if min_chars is not None:
        where.append("s.char_count >= ?"); params.append(min_chars)
    if max_chars is not None:
        where.append("s.char_count <= ?"); params.append(max_chars)

    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    # Score = total refdes-cnt + chip-cnt for the matched filters (so a
    # section that mentions U175 a lot ranks above one with a passing
    # mention).
    score_sql = (
        "COALESCE((SELECT SUM(cnt) FROM section_refdes "
        "          WHERE section_id = s.id" +
        (f" AND refdes IN ({','.join('?'*len(refdes_list))})" if refdes_list else "") +
        "), 0) + "
        "COALESCE((SELECT SUM(cnt) FROM section_chips "
        "          WHERE section_id = s.id" +
        (f" AND chip IN ({','.join('?'*len(chip_list))})" if chip_list else "") +
        "), 0)"
    )
    score_params = refdes_list + chip_list

    order_by = {
        "score":  "score DESC, s.char_count DESC",
        "chars":  "s.char_count DESC",
        "title":  "s.title COLLATE NOCASE ASC",
        "recent": "s.id DESC",
    }[sort]

    total_row = c.execute(
        f"SELECT COUNT(*) AS n FROM sections s{where_sql}", params
    ).fetchone()
    total = total_row["n"] if total_row else 0

    sql = (
        f"SELECT s.*, ({score_sql}) AS score "
        f"FROM sections s{where_sql} "
        f"ORDER BY {order_by} LIMIT ? OFFSET ?"
    )
    rows = c.execute(sql, (*score_params, *params, limit, offset)).fetchall()

    ids = [r["id"] for r in rows]
    extras = _refdes_for_sections(c, ids)

    # Facets across the FULL filtered set (not just the page), so the user
    # sees "12 sections mention Paula" etc.
    facets: dict[str, list[dict]] = {"refdes": [], "chips": [], "models": [], "sources": []}
    if ids or where_sql:
        # Get all matching ids for facet aggregation.
        all_ids = [r["id"] for r in c.execute(
            f"SELECT s.id FROM sections s{where_sql}", params
        )]
        if all_ids:
            ph = ",".join("?" * len(all_ids))
            facets["refdes"] = [
                {"refdes": r["refdes"], "n": r["n"]}
                for r in c.execute(
                    f"SELECT refdes, SUM(cnt) AS n FROM section_refdes "
                    f"WHERE section_id IN ({ph}) GROUP BY refdes ORDER BY n DESC LIMIT 20",
                    all_ids,
                )
            ]
            facets["chips"] = [
                {"chip": r["chip"], "n": r["n"]}
                for r in c.execute(
                    f"SELECT chip, SUM(cnt) AS n FROM section_chips "
                    f"WHERE section_id IN ({ph}) GROUP BY chip ORDER BY n DESC LIMIT 15",
                    all_ids,
                )
            ]
            facets["models"] = [
                {"model": r["model"], "n": r["n"]}
                for r in c.execute(
                    f"SELECT model, COUNT(*) AS n FROM section_models "
                    f"WHERE section_id IN ({ph}) GROUP BY model ORDER BY n DESC",
                    all_ids,
                )
            ]
            facets["sources"] = [
                {"source": r["source"], "n": r["n"]}
                for r in c.execute(
                    f"SELECT {_source_case_sql()} AS source, COUNT(*) AS n "
                    f"FROM sections s WHERE s.id IN ({ph}) "
                    f"GROUP BY source ORDER BY n DESC",
                    all_ids,
                )
            ]

    return {
        "filters": {"refdes": refdes_list, "chip": chip_list, "model": model_list,
                    "source": source_list,
                    "q": q, "min_chars": min_chars, "max_chars": max_chars,
                    "sort": sort},
        "total": total, "count": len(rows), "offset": offset, "limit": limit,
        "facets": facets,
        "results": [
            {**_section_row_to_dict(r), "score": r["score"],
             **extras.get(r["id"], {})}
            for r in rows
        ],
    }


@app.get("/api/semantic")
def semantic_search(
    q: str = Query(..., min_length=3, description="natural-language query"),
    limit: int = Query(20, ge=1, le=100),
    model: Optional[str] = None,
) -> dict:
    """Embed the query with nomic-embed-text and rank corpus sections by
    cosine similarity. No LLM generation step.

    Uses sqlite-vec for ANN when available, falls back to a Python cosine
    loop otherwise. The fallback returns the same top-K (this endpoint
    is correctness-equivalent in both modes).
    """
    import math
    from .llm import embed, unpack_vec
    from . import vec as vec_mod

    c = connect()
    qvec = embed(q)

    # Optional model scope: build the allowed-id set up front.
    allowed: Optional[set[int]] = None
    if model:
        allowed = {r[0] for r in c.execute(
            "SELECT section_id FROM section_models WHERE model = ?",
            (model.upper(),)
        ).fetchall()}
        if not allowed:
            return {"query": q, "count": 0, "results": [], "engine": "scope-empty"}

    if vec_mod.has_index():
        # Fast path. Over-fetch when a model filter is in play because the ANN
        # doesn't know about it — we filter post-hoc.
        k = limit if allowed is None else min(limit * 5, 500)
        hits = vec_mod.knn(qvec, k)
        if allowed is not None:
            hits = [h for h in hits if h[0] in allowed][:limit]
        else:
            hits = hits[:limit]
        if not hits:
            raise HTTPException(503, "no section_embeddings — run `python -m extract.embed` and `python -m api.vec` first")
        ids = [hid for hid, _ in hits]
        rows = c.execute(
            f"SELECT s.* FROM sections s WHERE s.id IN ({','.join('?'*len(ids))})",
            ids,
        ).fetchall()
        by_id = {r["id"]: r for r in rows}
        extras = _refdes_for_sections(c, ids)
        return {
            "query": q,
            "count": len(hits),
            "engine": "sqlite-vec",
            "results": [
                {**_section_row_to_dict(by_id[i]),
                 "similarity": round(sim, 4),
                 **extras.get(i, {})}
                for i, sim in hits if i in by_id
            ],
        }

    # Slow path — Python cosine loop, kept for environments without the
    # sqlite-vec extension. Same top-K as the fast path, since both reduce to
    # cosine over the same vectors.
    qnorm = math.sqrt(sum(x*x for x in qvec)) or 1.0
    rows = c.execute("""
        SELECT s.id, s.source_url, s.post_id, s.title, s.heading,
               s.section_idx, s.char_count, e.vec
          FROM section_embeddings e
          JOIN sections s ON s.id = e.section_id
    """).fetchall()
    if not rows:
        raise HTTPException(503, "no section_embeddings — run `python -m extract.embed` first")
    if allowed is not None:
        rows = [r for r in rows if r["id"] in allowed]
    scored: list[tuple[float, dict]] = []
    for r in rows:
        vec = unpack_vec(r["vec"])
        vnorm = math.sqrt(sum(x*x for x in vec)) or 1.0
        cos = sum(a*b for a, b in zip(qvec, vec)) / (qnorm * vnorm)
        scored.append((cos, _section_row_to_dict(r)))
    scored.sort(key=lambda x: x[0], reverse=True)
    top = scored[:limit]
    extras = _refdes_for_sections(c, [s[1]["id"] for s in top])
    return {
        "query": q,
        "count": len(top),
        "engine": "python-loop",
        "results": [
            {**s, "similarity": round(score, 4), **extras.get(s["id"], {})}
            for score, s in top
        ],
    }


@app.get("/api/issues")
def issues(
    refdes: Optional[str] = None,
    chip: Optional[str] = None,
    model: Optional[str] = None,
    limit: int = Query(20, ge=1, le=100),
) -> dict:
    """Return sections matching any combination of refdes/chip/model filters.

    All filters are AND-ed. Ranking is by (refdes count + chip count) desc,
    then by section char_count desc as a tie-breaker — longer sections tend
    to be substantive guides, short ones tend to be passing mentions.
    """
    if not (refdes or chip or model):
        raise HTTPException(400, "supply at least one of refdes, chip, model")

    where: list[str] = []
    params: list[object] = []
    score_terms: list[str] = []

    # WHERE clauses (params bind to these in order).
    if refdes:
        where.append(
            "EXISTS (SELECT 1 FROM section_refdes WHERE section_id = s.id AND refdes = ?)"
        )
        params.append(refdes.upper())
    if chip:
        where.append(
            "EXISTS (SELECT 1 FROM section_chips WHERE section_id = s.id AND chip = ?)"
        )
        params.append(chip)
    if model:
        where.append(
            "EXISTS (SELECT 1 FROM section_models WHERE section_id = s.id AND model = ?)"
        )
        params.append(model.upper())

    # Score subqueries (params bind first, before WHERE).
    if refdes:
        score_terms.append(
            "COALESCE((SELECT cnt FROM section_refdes WHERE section_id = s.id AND refdes = ?), 0)"
        )
    if chip:
        score_terms.append(
            "COALESCE((SELECT cnt FROM section_chips WHERE section_id = s.id AND chip = ?), 0)"
        )

    score_sql = (" + ".join(score_terms) if score_terms else "1")
    # The score subqueries appear in SELECT; their parameters bind first, then
    # the WHERE parameters, then limit.
    select_params: list[object] = []
    if refdes:
        select_params.append(refdes.upper())
    if chip:
        select_params.append(chip)

    sql = f"""
        SELECT s.*, ({score_sql}) AS score
        FROM sections s
        WHERE {' AND '.join(where)}
        ORDER BY score DESC, s.char_count DESC
        LIMIT ?
    """
    c = connect()
    rows = c.execute(sql, (*select_params, *params, limit)).fetchall()

    # Schematic validation for the refdes (if any) against the model (if any).
    refdes_validation = None
    if refdes:
        rd_u = refdes.upper()
        if model:
            hit = c.execute(
                "SELECT 1 FROM schematic_refdes WHERE model = ? AND refdes = ? LIMIT 1",
                (model.upper(), rd_u),
            ).fetchone()
            in_models = [model.upper()] if hit else []
        else:
            in_models = [r["model"] for r in c.execute(
                "SELECT DISTINCT model FROM schematic_refdes WHERE refdes = ? "
                "ORDER BY model", (rd_u,)
            )]
        refdes_validation = {
            "refdes": rd_u,
            "in_schematics_for_models": in_models,
            "validated": bool(in_models),
        }

    ids = [r["id"] for r in rows]
    extras = _refdes_for_sections(c, ids)
    return {
        "filters": {"refdes": refdes, "chip": chip, "model": model},
        "validation": refdes_validation,
        "count": len(rows),
        "results": [
            {**_section_row_to_dict(r), "score": r["score"],
             **extras.get(r["id"], {})}
            for r in rows
        ],
    }


@app.get("/api/llm/health")
def llm_health() -> dict:
    """Probe the configured Ollama backend; report config + reachability.

    Lets the UI surface "spark.local · nemotron · OK" so the user
    can verify which model is actually in use without reading server logs.
    """
    import json as _json
    import urllib.error as _ue
    import urllib.request as _ur
    from .llm import OLLAMA_URL, EMBED_MODEL, CHAT_MODEL

    out = {
        "ollama_url": OLLAMA_URL,
        "embed_model": EMBED_MODEL,
        "chat_model":  CHAT_MODEL,
        "reachable":   False,
        "models":      [],
        "error":       None,
    }
    try:
        req = _ur.Request(f"{OLLAMA_URL}/api/tags")
        with _ur.urlopen(req, timeout=5) as r:
            data = _json.loads(r.read())
        out["reachable"] = True
        out["models"] = sorted({m["name"] for m in data.get("models", [])})
    except _ue.URLError as e:
        out["error"] = str(e)
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    log.info("llm_health url=%s reachable=%s models=%d",
             OLLAMA_URL, out["reachable"], len(out["models"]))
    return out


_pdf_pages_cache: Optional[dict] = None
_kicad_sheets_cache: Optional[dict] = None
_pdf_xy_cache: Optional[dict] = None
_chip_map_cache: Optional[dict] = None


def _load_chip_map() -> dict:
    """Load processed/chip_to_refdes_by_model.json — model → chip → refdes.

    Built by `python -m extract.chip_refdes_map`. Used by viewers that need
    to resolve a chip name (e.g. "Paula") to the board-specific refdes
    (e.g. U400 on A4000) so they can pan to it.
    """
    global _chip_map_cache
    if _chip_map_cache is not None:
        return _chip_map_cache
    import json as _json
    from pathlib import Path
    p = Path(__file__).resolve().parent.parent / "processed" / "chip_to_refdes_by_model.json"
    _chip_map_cache = _json.loads(p.read_text()) if p.exists() else {}
    return _chip_map_cache


def _load_pdf_xy() -> dict:
    """Lazy-load processed/schematic_refdes_xy.json.

    Built by `python -m extract.pdf_refdes_xy`. Returns
        {"by_pdf": {pdf: {refdes: [{page, x0,y0,x1,y1, page_w, page_h}]}},
         "page_sizes": {pdf: [{w, h}, ...]}}
    """
    global _pdf_xy_cache
    if _pdf_xy_cache is not None:
        return _pdf_xy_cache
    import json as _json
    from pathlib import Path
    p = Path(__file__).resolve().parent.parent / "processed" / "schematic_refdes_xy.json"
    _pdf_xy_cache = _json.loads(p.read_text()) if p.exists() else {"by_pdf": {}, "page_sizes": {}}
    return _pdf_xy_cache


def _load_pdf_pages() -> dict:
    global _pdf_pages_cache
    if _pdf_pages_cache is not None:
        return _pdf_pages_cache
    from pathlib import Path
    import json as _json
    p = Path(__file__).resolve().parent.parent / "processed" / "schematic_pages.json"
    _pdf_pages_cache = _json.loads(p.read_text()) if p.exists() else {"by_model": {}}
    return _pdf_pages_cache


def _load_kicad_sheets() -> dict:
    global _kicad_sheets_cache
    if _kicad_sheets_cache is not None:
        return _kicad_sheets_cache
    from pathlib import Path
    import json as _json
    p = Path(__file__).resolve().parent.parent / "processed" / "kicad_sheets.json"
    _kicad_sheets_cache = _json.loads(p.read_text()) if p.exists() else {}
    return _kicad_sheets_cache


@app.get("/api/schematic-pages")
def schematic_pages(
    refdes: str,
    model: Optional[str] = None,
    board: Optional[str] = None,
) -> dict:
    """Resolve a refdes to (a) AmigaWiki PDF pages and (b) KiCad SVG sheets.

    - `model` scopes the PDF lookup (e.g. only A4000 schematics).
    - `board` scopes the KiCad sheet lookup to a specific cloned repo dir
      (e.g. `amiga2000-rev6.2`). When omitted, returns matches across all
      indexed boards so the UI can let the user pick.

    Response shape:
      {
        "refdes": "U200",
        "pdf_matches":   [{pdf, page, model}, ...],
        "kicad_matches": [{board, sheet_name, sheet_path, svg_path, model}, ...],
        # Back-compat: the old shape's `matches` field aliases pdf_matches.
        "matches":       [...]
      }
    """
    if not refdes:
        raise HTTPException(400, "refdes is required")
    rd = refdes.upper()

    # --- PDF index (page + optional xy from the text-layer extractor)
    pdf_data = _load_pdf_pages()
    by_model = pdf_data.get("by_model", {})
    xy_data  = _load_pdf_xy().get("by_pdf", {})
    pdf_matches: list[dict] = []

    def _enrich(hit: dict, m: str) -> dict:
        xy_hits = xy_data.get(hit["pdf"], {}).get(rd, [])
        xy = next((h for h in xy_hits if h["page"] == hit["page"]), None)
        return {**hit, "model": m, **({"xy": xy} if xy else {})}

    if model:
        m = model.upper()
        for hit in (by_model.get(m, {}).get(rd) or []):
            pdf_matches.append(_enrich(hit, m))
    else:
        for m, refmap in by_model.items():
            for hit in (refmap.get(rd) or []):
                pdf_matches.append(_enrich(hit, m))

    # --- KiCad sheet index
    kicad_data = _load_kicad_sheets()
    kicad_matches: list[dict] = []
    if board:
        for hit in (kicad_data.get(board, {}).get(rd) or []):
            kicad_matches.append({**hit, "board": board})
    else:
        for b, refmap in kicad_data.items():
            # If a model filter is supplied, drop boards that don't match it.
            for hit in (refmap.get(rd) or []):
                if model and (hit.get("model") or "").upper() != model.upper():
                    continue
                kicad_matches.append({**hit, "board": b})

    return {
        "refdes":        rd,
        "pdf_matches":   pdf_matches,
        "kicad_matches": kicad_matches,
        # Back-compat alias for callers from the previous API shape.
        "matches":       pdf_matches,
    }


@app.get("/api/chip-map/{model}")
def chip_map(model: str) -> dict:
    """Return {chip_name: {refdes, page, pdf, distance}} for one model.

    Use case: NetScope viewer for an A4000 needs to know that "Paula" is
    refdes U400 on this board so a Paula lookup pans the canvas to U400.
    The mapping itself is derived from each model's schematic PDF text layer
    by `extract.chip_refdes_map`.
    """
    cm = _load_chip_map()
    # Match case-insensitively but preserve canonical model code.
    target = model.upper()
    for k, v in cm.items():
        if k.upper() == target:
            return {"model": k, "by_chip": v}
    return {"model": model.upper(), "by_chip": {}}


@app.get("/api/schematic-xy")
def schematic_xy(
    pdf: Optional[str] = None,
    refdes: Optional[str] = None,
) -> dict:
    """Return the refdes-with-coordinates index for one PDF (the common case
    from the viewer), or the full per-(pdf, refdes) lookup if only `refdes`
    is given.

      GET /api/schematic-xy?pdf=A4000_Rb.pdf
        → { by_pdf: { 'A4000_Rb.pdf': { 'U175': [{page,x0,y0,...}, ...] } },
            page_sizes: { 'A4000_Rb.pdf': [{w,h},...] } }

      GET /api/schematic-xy?refdes=U175
        → { matches: [{pdf, page, x0,y0,x1,y1, page_w, page_h}, ...] }
    """
    data = _load_pdf_xy()
    if pdf:
        sub = data.get("by_pdf", {}).get(pdf, {})
        return {
            "by_pdf":     {pdf: sub},
            "page_sizes": {pdf: data.get("page_sizes", {}).get(pdf, [])},
        }
    if refdes:
        rd = refdes.upper()
        matches: list[dict] = []
        for fn, refmap in data.get("by_pdf", {}).items():
            for hit in (refmap.get(rd) or []):
                matches.append({"pdf": fn, **hit})
        return {"refdes": rd, "matches": matches}
    raise HTTPException(400, "supply at least one of pdf or refdes")


@app.get("/api/boards")
def list_boards() -> dict:
    """Manifest of every cloneable/renderable board for the model picker.

    Each entry now also reports `pcb_format_label` / `pcb_renderer` so the
    UI can show "KiCad 7 sexpr · KiCanvas WebGL" next to each board card and
    on the viewer header.

    Both kinds of board are returned:
      - KiCad clones from kicad/_inventory.json (interactive via KiCanvas
        or SVG fallback)
      - NetScope amigapcb mirror boards from raw/netscope/latest/index.json
        (interactive via the canvas viewer at /viewer/board-netscope.html)
    """
    import json
    from pathlib import Path
    out: list[dict] = []

    root = Path(__file__).resolve().parent.parent
    inv_path = root / "kicad" / "_inventory.json"
    if inv_path.exists():
        inv = json.loads(inv_path.read_text())
        for b in inv["boards"]:
            pcbs = b.get("pcbs", [])
            kicanvas = any(p.get("kicanvas") for p in pcbs)
            svg_ok = any(p.get("kicad_cli_svg") for p in pcbs)
            first_pcb = pcbs[0] if pcbs else {}
            out.append({
                "kind":             "kicad",
                "dir":              b["dir"],
                "model":            b.get("model"),
                "label":            b.get("label"),
                "origin":           b.get("origin"),
                "kicanvas":         kicanvas,
                "svg":              svg_ok and not kicanvas,
                "netscope":         False,
                "pcb":              first_pcb.get("name"),
                "pcb_version":      first_pcb.get("version"),
                "pcb_format_label": first_pcb.get("format_label"),
                "pcb_renderer":     first_pcb.get("renderer"),
                "url":              None,   # client constructs from kicanvas / svg
            })

    # NetScope mirror — one entry per board in the mirror's index.json.
    ns_root = root / "raw" / "netscope" / "latest"
    ns_index = ns_root / "index.json"
    if ns_index.exists():
        # NetScope's board "group" → our model code (matches what the UI
        # uses for scope filtering).
        GROUP_TO_MODEL = {
            "a500": "A500+", "a600": "A600",
            "a1200": "A1200",
            "a4000": "A4000", "a4000t": "A4000",
            "cd32": "CD32",
            "exp":  "A2000",  # A2386sx bridgeboard
        }
        data = json.loads(ns_index.read_text())
        for b in data.get("data", {}).get("boards", []):
            bid = b["id"]
            out.append({
                "kind":             "netscope",
                "dir":              bid,
                "model":            GROUP_TO_MODEL.get(b.get("group"), b.get("group", "?")),
                "label":            f"{b.get('name','?')} (NetScope)",
                "origin":           "amigapcb.org via NetScope mirror",
                "kicanvas":         False,
                "svg":              False,
                "netscope":         True,
                "pcb":              None,
                "pcb_version":      None,
                "pcb_format_label": "NetScope raster + parts JSON",
                "pcb_renderer":     "canvas-netscope",
                "url":              f"/viewer/board-netscope.html?board={bid}",
                "info":             b.get("info") or "",
            })
    return {"boards": out}


@app.get("/api/board-source/{board_dir}")
def board_source(board_dir: str) -> dict:
    """Return the full inventory entry for one board — used by the viewer
    header to show 'Source: <format> · <renderer> · <origin>'.
    """
    import json
    from pathlib import Path
    inv_path = Path(__file__).resolve().parent.parent / "kicad" / "_inventory.json"
    if not inv_path.exists():
        raise HTTPException(503, "inventory missing — run `python -m kicad._inventory`")
    inv = json.loads(inv_path.read_text())
    for b in inv["boards"]:
        if b["dir"] == board_dir:
            return b
    raise HTTPException(404, f"unknown board {board_dir!r}")


@app.get("/api/board-sheets/{board_dir}")
def board_sheets(board_dir: str) -> dict:
    """For a given board: list every KiCad schematic sheet and the
    {chip_name → {refdes, sheet, svg, value}} mapping.

    The chip mapping reads from the index built by extract.kicad_sheets,
    which inspects the (property "Value" ...) on each placed symbol. So
    "Paula" on A2000 resolves to U200 — the actual Paula chip — and the
    UI can deep-link to that part on the sheet, not just open the sheet.

    When a chip appears on multiple sheets (e.g. A600 references Paula on
    both its top-level Amiga600.sch and detail Sheet4.sch), we pick the
    most-specific sheet using these heuristics:
      1) Sheet name matches the chip name (case-insensitive)
      2) Sheet name is NOT the top-level project sheet
      3) Otherwise the first hit
    """
    import json as _json
    from pathlib import Path
    p = Path(__file__).resolve().parent.parent / "processed" / "kicad_sheets.json"
    if not p.exists():
        return {"board": board_dir, "sheets": [], "by_chip": {}}
    data = _json.loads(p.read_text())
    board_data = data.get(board_dir, {})
    by_refdes = board_data.get("by_refdes", {})
    by_chip_raw = board_data.get("by_chip", {})

    # Build the sheet roster from the refdes index (dedupe).
    seen_sheets: dict[str, dict] = {}
    for hits in by_refdes.values():
        for hit in hits:
            name = hit.get("sheet_name")
            if not name or name in seen_sheets:
                continue
            seen_sheets[name] = {
                "sheet_name": name,
                "sheet_path": hit.get("sheet_path"),
                "svg_path":   hit.get("svg_path"),
            }

    # Pick the best sheet per chip (see heuristics in docstring).
    def best_hit(chip: str, hits: list[dict]) -> dict:
        if not hits:
            return {}
        chip_lc = chip.lower().replace(" ", "")
        for h in hits:
            sn = (h.get("sheet_name") or "").lower().replace(" ", "")
            if chip_lc and chip_lc in sn:
                return h
        # 2: avoid the top-level sheet (named like the board dir or project).
        top_candidates = {board_dir.lower(), board_dir.replace("-", "").lower()}
        for h in hits:
            sn = (h.get("sheet_name") or "").lower()
            if sn not in top_candidates and not sn.endswith("project"):
                return h
        return hits[0]

    by_chip: dict[str, dict] = {}
    for chip, hits in by_chip_raw.items():
        h = best_hit(chip, hits)
        if not h:
            continue
        by_chip[chip] = {
            "refdes":     h.get("refdes"),
            "sheet_name": h.get("sheet_name"),
            "sheet_path": h.get("sheet_path"),
            "svg_path":   h.get("svg_path"),
            "value":      h.get("value"),
        }

    return {
        "board":   board_dir,
        "sheets":  sorted(seen_sheets.values(), key=lambda s: s["sheet_name"]),
        "by_chip": by_chip,
    }


@app.get("/api/board-positions/{board_dir}")
def board_positions(board_dir: str) -> dict:
    """Return {viewbox, refdes:{x_mm,y_mm}} for one board, used by the
    viewer to pan-to-refdes."""
    import json
    from pathlib import Path
    p = Path(__file__).resolve().parent.parent / "processed" / "board_positions.json"
    if not p.exists():
        raise HTTPException(503, "board_positions.json missing — run extract.board_positions")
    data = json.loads(p.read_text())
    if board_dir not in data:
        raise HTTPException(404, f"no positions for {board_dir}")
    return data[board_dir]


# ----- BOM (refdes → value + footprint, mechanically extracted from KiCad) ---

def _load_bom() -> dict:
    """Load processed/bom.json. Empty dict if absent (extractor not yet run)."""
    import json
    p = Path(__file__).resolve().parent.parent / "processed" / "bom.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except Exception:
        return {}


@app.get("/api/bom/{board_dir}")
def bom_board(board_dir: str) -> dict:
    """Full BOM for a board: {refdes: {value, footprint, sheet, source}}."""
    data = _load_bom()
    if board_dir not in data:
        raise HTTPException(404, f"no BOM for {board_dir!r}")
    bom = data[board_dir]
    return {
        "board": board_dir,
        "count": len(bom),
        "refdes": bom,
    }


@app.get("/api/bom/{board_dir}/{refdes}")
def bom_refdes(board_dir: str, refdes: str) -> dict:
    """One refdes's BOM entry. 404 if absent — UI hides the panel."""
    data = _load_bom()
    if board_dir not in data:
        raise HTTPException(404, f"no BOM for {board_dir!r}")
    rd = refdes.upper()
    entry = data[board_dir].get(rd)
    if entry is None:
        raise HTTPException(404, f"no BOM entry for {board_dir}/{rd}")
    return {"board": board_dir, "refdes": rd, **entry}


# ----- KiCad net graph (refdes ↔ net connectivity) --------------------------

def _load_nets() -> dict:
    """Load processed/nets.json. Empty dict if absent."""
    import json
    p = Path(__file__).resolve().parent.parent / "processed" / "nets.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except Exception:
        return {}


@app.get("/api/net/{board_dir}/{net_name}")
def net_members(board_dir: str, net_name: str) -> dict:
    """List every (refdes, pad) on a named net of one board."""
    data = _load_nets()
    if board_dir not in data:
        raise HTTPException(404, f"no nets for {board_dir!r}")
    members = data[board_dir]["nets"].get(net_name)
    if not members:
        raise HTTPException(404, f"net {net_name!r} not found on {board_dir}")
    return {"board": board_dir, "net": net_name,
            "count": len(members), "members": members}


@app.get("/api/refdes/{refdes}/notes")
def refdes_notes(refdes: str, limit: int = 20) -> dict:
    """Cross-board user notes for a refdes. Surfaced by the jump-menu so
    community wisdom about U175-on-any-A4000-board shows up wherever
    U175 is clicked."""
    notes = anno.list_for_refdes_any_board(refdes, limit=limit)
    return {"refdes": refdes.upper(), "count": len(notes), "notes": notes}


# ----- Board photos: register + serve --------------------------------------

@app.get("/api/board-images/{board_dir}")
def list_board_images(request: Request, board_dir: str) -> dict:
    """List every registered photo for a board (admin + viewer use this)."""
    images = board_images_mod.list_for_board(board_dir)
    return {"board": board_dir, "count": len(images), "images": images}


@app.get("/api/board-images/{board_dir}/{image_id}")
def get_board_image(request: Request, board_dir: str, image_id: int) -> dict:
    img = board_images_mod.get_one(image_id)
    if not img or img.get("board_dir") != board_dir:
        raise HTTPException(404, "not found")
    return img


@app.post("/api/admin/board-images")
async def admin_upload_board_image(request: Request,
                                    file: UploadFile = File(...),
                                    board_dir: str = Form(...),
                                    label: Optional[str] = Form(None)) -> dict:
    require_admin(request)
    body = await file.read()
    if not body:
        raise HTTPException(400, "empty upload")
    u = _get_current_user(request)
    rec = board_images_mod.save_image(
        board_dir=board_dir,
        filename=file.filename or "photo.png",
        body=body,
        label=label,
        uploaded_by=(u or {}).get("id"),
    )
    return rec


class CalibrationBody(BaseModel):
    anchors: list[dict]                  # each {refdes, sx, sy, tx, ty}
    notes:   Optional[str] = None


@app.patch("/api/admin/board-images/{image_id}/calibration")
def admin_save_calibration(request: Request, image_id: int,
                           body: CalibrationBody) -> dict:
    require_admin(request)
    try:
        rec = board_images_mod.save_calibration(
            image_id, body.anchors, notes=body.notes)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        # Includes DegenerateAnchorsError — friendlier code
        raise HTTPException(400, f"calibration failed: {e}")
    return rec


@app.delete("/api/admin/board-images/{image_id}")
def admin_delete_board_image(request: Request, image_id: int) -> dict:
    require_admin(request)
    try:
        board_images_mod.delete(image_id)
    except LookupError:
        raise HTTPException(404, "not found")
    return {"ok": True}


@app.get("/board-photos/{board_dir}/{filename}")
def serve_board_photo(request: Request, board_dir: str, filename: str):
    """Static-style serve for uploaded board photos. Auth-gated by the
    middleware (only logged-in users see them)."""
    from fastapi.responses import FileResponse
    root = Path(__file__).resolve().parent.parent / "raw" / "board_photos"
    # Path traversal guard.
    target = (root / board_dir / filename).resolve()
    if not str(target).startswith(str(root.resolve())):
        raise HTTPException(400, "invalid path")
    if not target.is_file():
        raise HTTPException(404, "photo not found")
    return FileResponse(str(target))


@app.get("/api/connected/{board_dir}/{refdes}")
def connected_for_refdes(board_dir: str, refdes: str) -> dict:
    """Return the {pad: net} map for one refdes, plus the full net members
    on each touched net. Used by 'click U400, highlight every connected
    refdes' in the viewer."""
    data = _load_nets()
    if board_dir not in data:
        raise HTTPException(404, f"no nets for {board_dir!r}")
    rd = refdes.upper()
    pad_to_net = data[board_dir]["by_refdes"].get(rd)
    if not pad_to_net:
        raise HTTPException(404, f"no pads for {board_dir}/{rd}")
    # Pin-out + the cross-reference: who else is on each net we touch.
    all_nets = data[board_dir]["nets"]
    pins = []
    for pad, net in pad_to_net.items():
        members = [m for m in all_nets.get(net, []) if m["refdes"] != rd]
        pins.append({"pad": pad, "net": net,
                     "connects_to": members[:32]})  # cap to keep responses lean
    return {"board": board_dir, "refdes": rd,
            "pin_count": len(pins), "pins": pins}


@app.get("/api/refdes/{refdes}")
def lookup_refdes(
    refdes: str,
    model:  Optional[str] = Query(None, description="scope sections to this model code"),
    source: Optional[str] = Query(None, description="comma-list of source labels (hertell|youtube|eab|amigawiki|other)"),
    limit:  int = Query(20, ge=1, le=200),
) -> dict:
    """Cross-source view of a single refdes:
       - which schematic PDFs / models contain it
       - how many forum-extracted mentions, in which sections
       - the top-N sections (ranked by per-section cnt of this refdes),
         optionally scoped to `model` and/or `source`

    `model` is a corpus-tag filter (matches section_models). `source` is
    a comma-list of friendly source labels — same vocabulary as
    /api/filter's `source=` param.

    This is what the "see sections that mention U175" side panel calls.
    """
    rd = refdes.upper()
    c = connect()
    schematics = [
        {"model": r["model"], "pdf_file": r["pdf_file"]}
        for r in c.execute(
            "SELECT model, pdf_file FROM schematic_refdes WHERE refdes = ? "
            "ORDER BY model, pdf_file", (rd,)
        )
    ]

    # Optional source filter. Unknown labels silently drop (consistent with
    # /api/filter behaviour).
    source_list = [s.strip().lower() for s in (source or "").split(",") if s.strip()]
    source_list = [s for s in source_list if s in SOURCE_LABEL_SET]

    where = ["sr.refdes = ?"]
    params: list[object] = [rd]
    if model:
        where.append(
            "s.id IN (SELECT section_id FROM section_models WHERE model = ?)"
        )
        params.append(model.upper())
    if source_list:
        ph = ",".join("?" * len(source_list))
        where.append(f"{_source_case_sql()} IN ({ph})")
        params.extend(source_list)
    where_sql = " AND ".join(where)

    forum_mentions = c.execute(
        f"SELECT COUNT(*) AS n, COALESCE(SUM(sr.cnt), 0) AS total_cnt "
        f"FROM section_refdes sr JOIN sections s ON s.id = sr.section_id "
        f"WHERE {where_sql}",
        params,
    ).fetchone()

    sections = [
        {**_section_row_to_dict(r), "cnt": r["cnt"]}
        for r in c.execute(
            f"""
            SELECT s.*, sr.cnt
            FROM section_refdes sr JOIN sections s ON s.id = sr.section_id
            WHERE {where_sql}
            ORDER BY sr.cnt DESC, s.char_count DESC
            LIMIT ?
            """, (*params, limit),
        )
    ]
    return {
        "refdes": rd,
        "scope": {"model": (model.upper() if model else None),
                  "source": source_list, "limit": limit},
        "validated": bool(schematics),
        "schematic_models": sorted({s["model"] for s in schematics}),
        "schematic_pdfs":   schematics,
        "forum_section_count": forum_mentions["n"] or 0,
        "forum_total_count":   forum_mentions["total_cnt"] or 0,
        "sections": sections,
    }


@app.get("/api/section/{section_id}")
def get_section(section_id: int) -> dict:
    c = connect()
    r = c.execute(
        "SELECT * FROM sections WHERE id = ?", (section_id,)
    ).fetchone()
    if r is None:
        raise HTTPException(404, "section not found")

    refdes = [
        {"refdes": x["refdes"], "cnt": x["cnt"]}
        for x in c.execute(
            "SELECT refdes, cnt FROM section_refdes WHERE section_id = ? "
            "ORDER BY cnt DESC", (section_id,)
        )
    ]
    chips = [
        {"chip": x["chip"], "cnt": x["cnt"]}
        for x in c.execute(
            "SELECT chip, cnt FROM section_chips WHERE section_id = ? "
            "ORDER BY cnt DESC", (section_id,)
        )
    ]
    models = [
        x["model"] for x in c.execute(
            "SELECT model FROM section_models WHERE section_id = ?", (section_id,)
        )
    ]
    pdfs = [
        x["pdf_url"] for x in c.execute(
            "SELECT pdf_url FROM section_pdfs WHERE section_id = ?", (section_id,)
        )
    ]
    return {
        **_section_row_to_dict(r),
        "text": r["text"],
        "refdes": refdes,
        "custom_chips": chips,
        "models": models,
        "linked_pdfs": pdfs,
    }


class AnnotationCreateBody(BaseModel):
    board:        str
    refdes:       str
    body:         str
    author_name:  Optional[str] = None
    client_token: Optional[str] = None


class AnnotationUpdateBody(BaseModel):
    body:         str
    client_token: str


@app.get("/api/annotations")
def list_annotations(
    board: Optional[str] = None,
    refdes: Optional[str] = None,
):
    """List notes filtered by board and/or refdes (most recent first)."""
    return {"annotations": anno.list_for(board=board, refdes=refdes)}


@app.get("/api/annotations/counts")
def annotation_counts(board: str):
    """Per-refdes annotation counts for one board — used to badge pills."""
    return {"board": board, "counts": anno.counts_by_refdes(board)}


@app.post("/api/annotations")
def create_annotation(body: AnnotationCreateBody):
    try:
        rec = anno.create(
            board=body.board, refdes=body.refdes, body=body.body,
            author_name=body.author_name, client_token=body.client_token,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    return rec


@app.patch("/api/annotations/{annotation_id}")
def update_annotation(annotation_id: int, body: AnnotationUpdateBody):
    try:
        return anno.update(annotation_id, body.body, body.client_token)
    except LookupError:
        raise HTTPException(404, "annotation not found")
    except PermissionError:
        raise HTTPException(403, "client_token doesn't match the owner")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/annotations/{annotation_id}")
def delete_annotation(annotation_id: int, client_token: str):
    try:
        anno.delete(annotation_id, client_token)
    except LookupError:
        raise HTTPException(404, "annotation not found")
    except PermissionError:
        raise HTTPException(403, "client_token doesn't match the owner")
    return {"deleted": annotation_id}


class AdviseBody(BaseModel):
    query: str
    model: Optional[str] = None
    chat_model: Optional[str] = None
    k_retrieve: int = 6


def _telemetry_for(request: Request) -> dict:
    """Pull user/ip/page out of the request for advise() telemetry."""
    u = _get_current_user(request)
    return {
        "user_id":  (u or {}).get("id"),
        "username": (u or {}).get("username"),
        "ip":       request.client.host if request.client else None,
        "page":     request.headers.get("referer") or "",
    }


def _require_llm_reachable() -> None:
    """Raise 503 fast if Ollama isn't reachable. Otherwise advise() would
    block up to CHAT_TIMEOUT_S (10 minutes) when spark is offline."""
    err = llm_mod.reachability_error()
    if err:
        raise HTTPException(503, f"AI service unavailable: {err}")


@app.post("/api/advise")
def post_advise(request: Request, body: AdviseBody) -> dict:
    """Symptom-to-checks: hybrid retrieval + local LLM with jump-targets.

    Body: {"query": "my amiga shows a yellow screen", "model": "A4000"?, "chat_model": "nemotron:latest"?}
    Returns the LLM's structured advice (see api/advise.py for schema).
    """
    if not body.query or len(body.query) < 3:
        raise HTTPException(400, "query is required (min 3 chars)")
    _require_llm_reachable()
    return advise(
        body.query,
        model_override=body.model,
        chat_model=body.chat_model,
        k_retrieve=body.k_retrieve,
        **_telemetry_for(request),
    )


@app.get("/api/advise")
def get_advise(
    request: Request,
    q: str = Query(..., min_length=3),
    model: Optional[str] = None,
    chat_model: Optional[str] = None,
    k_retrieve: int = 6,
) -> dict:
    """GET convenience wrapper for browser-based testing."""
    _require_llm_reachable()
    return advise(q, model_override=model, chat_model=chat_model,
                  k_retrieve=k_retrieve, **_telemetry_for(request))


# ---- admin: LLM log browser ---------------------------------------------

@app.get("/api/admin/llm-log")
def admin_llm_log(request: Request, limit: int = 100, offset: int = 0,
                  user_id: Optional[int] = None):
    require_admin(request)
    return {"events": llm_log_mod.list_log(limit=limit, offset=offset,
                                           user_id=user_id)}


@app.get("/api/admin/llm-log/stats")
def admin_llm_log_stats(request: Request, since_hours: int = 24):
    require_admin(request)
    return llm_log_mod.stats(since_hours=since_hours)


@app.get("/api/admin/llm-log/{log_id}")
def admin_llm_log_detail(request: Request, log_id: int):
    require_admin(request)
    row = llm_log_mod.get_one(log_id)
    if not row:
        raise HTTPException(404, "not found")
    return row


# ---- feedback on Ask AI checks ------------------------------------------

class FeedbackBody(BaseModel):
    llm_log_id: int
    check_idx:  int
    vote:       str           # 'up' | 'down' | 'fixed'
    comment:    Optional[str] = None


@app.post("/api/advise/feedback")
def post_feedback(request: Request, body: FeedbackBody) -> dict:
    """Record a thumbs / fixed vote on one check from an advise() call.

    Anonymous votes allowed (we want signal even from logged-out users);
    voter identity is user_id when present, else ip. Voting twice on
    the same (llm_log_id, check_idx, voter) updates rather than inserts.
    """
    if body.vote not in feedback_mod.VALID_VOTES:
        raise HTTPException(400, f"vote must be one of {feedback_mod.VALID_VOTES}")
    u = _get_current_user(request)
    saved = feedback_mod.record(
        llm_log_id=body.llm_log_id,
        check_idx=body.check_idx,
        vote=body.vote,
        comment=(body.comment or None),
        user_id=u["id"] if u else None,
        username=u["username"] if u else None,
        ip=request.client.host if request.client else None,
    )
    return {"ok": True, "id": saved.get("id")}


@app.get("/api/admin/feedback")
def admin_feedback(request: Request, limit: int = 100,
                   llm_log_id: Optional[int] = None) -> dict:
    require_admin(request)
    return {"events": feedback_mod.list_recent(limit=limit, llm_log_id=llm_log_id)}


@app.get("/api/admin/feedback/stats")
def admin_feedback_stats(request: Request, since_hours: int = 168) -> dict:
    require_admin(request)
    return feedback_mod.stats(since_hours=since_hours)


@app.get("/api/admin/activity")
def admin_activity(request: Request, since_hours: int = 168) -> dict:
    """Rolled-up activity digest: top queries, users, refdes, sections,
    models, boards over the last `since_hours` window. Backed by
    audit_log + llm_log."""
    require_admin(request)
    from . import activity as activity_mod
    return activity_mod.digest(since_hours=since_hours)


# ---- date-resilient PDF route ---------------------------------------------
# The AmigaWiki mirror lives at raw/amigawiki/<YYYY-MM-DD>/pdfs/. Hardcoding
# a date in the UI breaks any deploy whose mirror was crawled on a different
# day. /pdfs/<filename> resolves to the latest dated dir on disk.
from fastapi.responses import FileResponse

@app.get("/pdfs/{filename}")
def get_pdf(filename: str):
    safe = Path(filename).name
    if safe != filename or "/" in filename or ".." in filename:
        raise HTTPException(400, "bad filename")
    base = ROOT / "raw" / "amigawiki"
    if not base.is_dir():
        raise HTTPException(503, "amigawiki mirror missing — run crawl/mirror_amigawiki_schematics.sh")
    dated = sorted(d for d in base.iterdir() if d.is_dir() and d.name[:4].isdigit())
    if not dated:
        raise HTTPException(503, "no dated mirror under raw/amigawiki/")
    path = dated[-1] / "pdfs" / safe
    if not path.is_file():
        raise HTTPException(404, f"PDF {safe!r} not in mirror {dated[-1].name}/pdfs/")
    return FileResponse(path, media_type="application/pdf", filename=safe)


# ---- static mounts ---------------------------------------------------------
# Order matters: /api/* is defined above, so the SPA-style mounts below are
# fine to live at /viewer, /kicad, /raw.

app.mount("/viewer", StaticFiles(directory=ROOT / "viewer", html=True), name="viewer")
app.mount("/kicad",  StaticFiles(directory=ROOT / "kicad"),  name="kicad")
if (ROOT / "raw").is_dir():   # absent on a fresh checkout / test run
    app.mount("/raw", StaticFiles(directory=ROOT / "raw"), name="raw")


@app.get("/")
def root() -> RedirectResponse:
    return RedirectResponse("/viewer/")
