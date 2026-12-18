"""OIDC sign-in against a mock provider (httpx.MockTransport), plus the
standalone/local-login guarantees."""
from __future__ import annotations
import base64
import hashlib
import json
import secrets
import sqlite3
import sys
import time
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization

from tests import _creds

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

ISSUER = "https://idp.example.test/realm"
CLIENT = "boingschema"
# Generated per run so no credential literal lives in the repo.
TEST_PW = secrets.token_urlsafe(12)
CLIENT_SECRET_VALUE = secrets.token_urlsafe(12)
REDIRECT = "http://testserver/auth/oidc/callback"
_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwk(key, kid="k1"):
    d = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    d.update(kid=kid, use="sig", alg="RS256")
    return d


class Provider:
    """Mock IdP. Set .claims/.userinfo before the callback."""
    def __init__(self):
        self.claims = {}
        self.userinfo = None
        self.token_requests = []
        self.sign_key = _KEY
        self.alg = "RS256"
        self.auth_methods = None
        self.nonce_override = None
        self.nonce = None

    def id_token(self, **over):
        now = int(time.time())
        c = {"iss": ISSUER, "aud": CLIENT, "sub": "u-1", "iat": now,
             "exp": now + 300, "nonce": self.nonce_override or self.nonce,
             "preferred_username": "alice", "email": "alice@example.test",
             "roles": ["viewer"]}
        c.update(self.claims); c.update(over)
        c = {k: v for k, v in c.items() if v is not None}
        if self.alg == "HS256":
            return jwt.encode(c, "shared", algorithm="HS256", headers={"kid": "k1"})
        if self.alg == "none":
            return jwt.encode(c, None, algorithm="none", headers={"kid": "k1"})
        pem = self.sign_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption())
        return jwt.encode(c, pem, algorithm="RS256", headers={"kid": "k1"})

    def handler(self, req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        if u.endswith("/.well-known/openid-configuration"):
            doc = {"issuer": ISSUER,
                   "authorization_endpoint": ISSUER + "/authorize",
                   "token_endpoint": ISSUER + "/token",
                   "jwks_uri": ISSUER + "/jwks",
                   "userinfo_endpoint": ISSUER + "/userinfo"}
            if self.auth_methods:
                doc["token_endpoint_auth_methods_supported"] = self.auth_methods
            return httpx.Response(200, json=doc)
        if u.endswith("/jwks"):
            return httpx.Response(200, json={"keys": [_jwk(_KEY)]})
        if u.endswith("/token"):
            self.token_requests.append(req)
            return httpx.Response(200, json={"id_token": self.id_token(),
                                             "access_token": "at", "token_type": "Bearer"})
        if u.endswith("/userinfo"):
            return httpx.Response(200, json=self.userinfo or {})
        return httpx.Response(404)


@pytest.fixture
def env(tmp_path, monkeypatch):
    from api import db as db_mod, auth as auth_mod, server as srv, oidc as oidc_mod
    from fastapi.testclient import TestClient
    db = tmp_path / "auth.sqlite"

    def fc():
        c = sqlite3.connect(db); c.row_factory = sqlite3.Row; return c

    monkeypatch.setattr(db_mod, "AUTH_DB_PATH", db)
    monkeypatch.setattr(db_mod, "connect_auth", fc)
    monkeypatch.setattr(auth_mod, "connect", fc)
    monkeypatch.setenv("BOINGTRACE_SECRET_KEY", "z" * 32)
    monkeypatch.setattr(auth_mod, "_SECRET", b"")
    for k in ("OIDC_ISSUER", "OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET",
              "OIDC_CLIENT_SECRET_FILE", "OIDC_SCOPES", "OIDC_ROLE_CLAIM",
              "OIDC_ADMIN_ROLES", "OIDC_USER_ROLES", "OIDC_REDIRECT_URI", "LOCAL_LOGIN"):
        monkeypatch.delenv(k, raising=False)
    auth_mod.ensure_schema()
    prov = Provider()
    monkeypatch.setattr(oidc_mod, "_client",
                        lambda: httpx.Client(transport=httpx.MockTransport(prov.handler)))
    oidc_mod.clear_cache()

    class E: pass
    e = E()
    e.auth, e.srv, e.oidc, e.prov, e.db, e.mp = auth_mod, srv, oidc_mod, prov, fc, monkeypatch
    e.client = lambda: TestClient(srv.app, raise_server_exceptions=False,
                                  follow_redirects=False)

    def enable(**extra):
        monkeypatch.setenv("OIDC_ISSUER", ISSUER)
        monkeypatch.setenv("OIDC_CLIENT_ID", CLIENT)
        monkeypatch.setenv("OIDC_CLIENT_SECRET", CLIENT_SECRET_VALUE)
        for k, v in extra.items():
            monkeypatch.setenv(k, v)
    e.enable = enable

    def signin(client, next_="/viewer/x"):
        r = client.get("/auth/oidc/login", params={"next": next_})
        assert r.status_code == 302, r.text
        q = parse_qs(urlparse(r.headers["location"]).query)
        prov.nonce = q["nonce"][0]
        return client.get("/auth/oidc/callback",
                          params={"code": "abc", "state": q["state"][0]}), q
    e.signin = signin
    e.users = lambda: [dict(r) for r in fc().execute("SELECT * FROM users")]
    return e


def test_no_oidc_env_local_login_unchanged(env):
    env.auth.create_user("bob", TEST_PW)
    c = env.client()
    assert env.oidc.enabled() is False
    assert c.get("/api/auth/config").json() == {"oidc": False, "local_login": True}
    assert _creds.login(c, "bob", secrets.token_urlsafe(12)).status_code == 401
    r = _creds.login(c, "bob", TEST_PW)
    assert r.status_code == 200
    uid = env.auth.parse_cookie(c.cookies.get("bt_session"))
    assert env.auth.get_user(uid)["username"] == "bob"
    assert c.get("/auth/oidc/login").status_code == 404


def test_login_redirect_uses_pkce_s256(env):
    env.enable()
    c = env.client()
    r = c.get("/auth/oidc/login", params={"next": "/viewer/"})
    assert r.status_code == 302
    loc = r.headers["location"]
    assert loc.startswith(ISSUER + "/authorize?")
    q = {k: v[0] for k, v in parse_qs(urlparse(loc).query).items()}
    assert q["response_type"] == "code" and q["client_id"] == CLIENT
    assert q["redirect_uri"] == REDIRECT
    assert q["scope"] == "openid profile email"
    assert q["code_challenge_method"] == "S256"
    assert q["state"] and q["nonce"]
    assert CLIENT_SECRET_VALUE not in loc
    st = env.oidc._unsign(r.cookies.get("bt_oidc"))
    want = base64.urlsafe_b64encode(hashlib.sha256(st["v"].encode()).digest()).rstrip(b"=").decode()
    assert q["code_challenge"] == want
    assert st["s"] == q["state"] and st["n"] == q["nonce"]


def test_callback_creates_profile_and_session(env):
    env.enable()
    c = env.client()
    r, q = env.signin(c, "/viewer/x")
    assert r.status_code == 302 and r.headers["location"] == "/viewer/x"
    form = parse_qs(env.prov.token_requests[0].content.decode())
    assert form["code_verifier"][0] and form["grant_type"] == ["authorization_code"]
    assert env.prov.token_requests[0].headers["authorization"].startswith("Basic ")
    uid = env.auth.parse_cookie(c.cookies.get("bt_session"))
    u = env.users()[0]
    assert u["id"] == uid and u["oidc_issuer"] == ISSUER and u["oidc_sub"] == "u-1"
    assert u["username"] == "alice" and u["email"] == "alice@example.test"
    assert u["must_change_password"] == 0 and u["is_admin"] == 0
    assert u["password_hash"] == "!"
    a = [dict(x) for x in env.db().execute("SELECT * FROM audit_log")][-1]
    extra = json.loads(a["extra"])
    assert extra["sub"] == "u-1" and extra["email"] == "alice@example.test"
    assert extra["preferred_username"] == "alice" and a["username"] == "alice"
    assert c.get("/api/auth/whoami").json()["user"]["auth_source"] == "oidc"


def test_second_login_reuses_profile(env):
    env.enable()
    env.signin(env.client())
    env.prov.claims = {"email": "new@example.test", "roles": ["admin"]}
    env.signin(env.client())
    us = env.users()
    assert len(us) == 1 and us[0]["email"] == "new@example.test" and us[0]["is_admin"] == 1


@pytest.mark.parametrize("roles,admin,allowed", [
    (["admin"], 1, True), (["viewer"], 0, True), (["editor"], 0, True),
])
def test_role_mapping_admin_and_viewer(env, roles, admin, allowed):
    env.enable()
    env.prov.claims = {"roles": roles}
    r, _ = env.signin(env.client())
    assert r.status_code == 302
    assert env.users()[0]["is_admin"] == admin


def test_role_claim_variants(env):
    env.enable(OIDC_ROLE_CLAIM="realm_access.roles", OIDC_ADMIN_ROLES="boss")
    env.prov.claims = {"roles": None, "realm_access": {"roles": ["boss"]}}
    r, _ = env.signin(env.client())
    assert r.status_code == 302 and env.users()[0]["is_admin"] == 1
    # demotion at next login
    env.prov.claims = {"roles": None, "realm_access": {"roles": ["viewer"]}}
    env.signin(env.client())
    assert env.users()[0]["is_admin"] == 0


def test_roles_from_userinfo(env):
    env.enable()
    env.prov.claims = {"roles": None}
    env.prov.userinfo = {"sub": "u-1", "roles": ["admin"]}
    r, _ = env.signin(env.client())
    assert r.status_code == 302 and env.users()[0]["is_admin"] == 1


@pytest.mark.parametrize("claims", [{"roles": []}, {"roles": ["guest"]}, {"roles": None}])
def test_ungranted_user_refused(env, claims):
    env.enable()
    env.prov.claims = claims
    c = env.client()
    r, _ = env.signin(c)
    assert r.status_code == 403 and "Access not granted" in r.text
    assert "bt_session" not in c.cookies
    assert env.users() == []
    a = [dict(x) for x in env.db().execute("SELECT * FROM audit_log")][-1]
    assert json.loads(a["extra"])["event"] == "oidc_refused"


def test_revoked_existing_profile_loses_cookie(env):
    env.enable()
    c = env.client()
    env.signin(c)
    assert env.auth.parse_cookie(c.cookies.get("bt_session"))
    old = c.cookies.get("bt_session")
    env.prov.claims = {"roles": []}
    r, _ = env.signin(env.client())
    assert r.status_code == 403
    assert env.auth.parse_cookie(old) is None


@pytest.mark.parametrize("what", ["nonce", "aud", "iss", "expired", "sig", "hs256", "none"])
def test_callback_rejects_bad_tokens(env, what):
    env.enable()
    p = env.prov
    if what == "nonce": p.nonce_override = "wrong"
    if what == "aud": p.claims = {"aud": "other"}
    if what == "iss": p.claims = {"iss": "https://evil.test"}
    if what == "expired": p.claims = {"exp": int(time.time()) - 60}
    if what == "sig": p.sign_key = _OTHER
    if what == "hs256": p.alg = "HS256"
    if what == "none": p.alg = "none"
    c = env.client()
    r, _ = env.signin(c)
    assert r.status_code in (400, 403)
    assert "bt_session" not in c.cookies and env.users() == []


def test_callback_rejects_bad_state(env):
    env.enable()
    c = env.client()
    r = c.get("/auth/oidc/login")
    q = parse_qs(urlparse(r.headers["location"]).query)
    env.prov.nonce = q["nonce"][0]
    good_cookie = r.cookies.get("bt_oidc")
    assert c.get("/auth/oidc/callback", params={"code": "x", "state": "tampered"}).status_code == 400
    c2 = env.client()   # no state cookie at all
    assert c2.get("/auth/oidc/callback", params={"code": "x", "state": q["state"][0]}).status_code == 400
    c.cookies.set("bt_oidc", good_cookie[:-3] + "AAA", path="/auth/oidc/")
    assert c.get("/auth/oidc/callback", params={"code": "x", "state": q["state"][0]}).status_code == 400
    assert env.users() == []


def test_expired_state_cookie(env, monkeypatch):
    env.enable()
    c = env.client()
    r = c.get("/auth/oidc/login")
    q = parse_qs(urlparse(r.headers["location"]).query)
    real = time.time
    monkeypatch.setattr(env.oidc.time, "time", lambda: real() + 3600)
    assert c.get("/auth/oidc/callback", params={"code": "x", "state": q["state"][0]}).status_code == 400


def test_sub_not_username_binds_identity(env):
    env.enable()
    env.auth.create_user("admin", TEST_PW, is_admin=True)
    env.prov.claims = {"preferred_username": "admin", "sub": "other-9"}
    c = env.client()
    r, _ = env.signin(c)
    assert r.status_code == 302
    uid = env.auth.parse_cookie(c.cookies.get("bt_session"))
    u = env.auth.get_user(uid)
    assert u["username"] != "admin" and u["is_admin"] == 0
    assert {x["username"] for x in env.users()} == {"admin", u["username"]}


@pytest.mark.parametrize("bad", ["https://evil.example", "//evil.example", "/\\evil.example", ""])
def test_next_param_is_same_site_only(env, bad):
    env.enable()
    r, _ = env.signin(env.client(), bad)
    assert r.headers["location"] == "/"


def test_local_login_off_when_oidc_set(env):
    env.auth.create_user("bob", TEST_PW)
    env.enable()
    c = env.client()
    assert c.get("/api/auth/config").json() == {"oidc": True, "local_login": False}
    assert _creds.login(c, "bob", TEST_PW).status_code == 403
    env.mp.setenv("LOCAL_LOGIN", "true")
    assert c.get("/api/auth/config").json()["local_login"] is True
    assert _creds.login(c, "bob", TEST_PW).status_code == 200


def test_client_secret_from_file(env, tmp_path):
    f = tmp_path / "secret"; f.write_text("filesecret\n")
    env.enable(OIDC_CLIENT_SECRET_FILE=str(f))
    r, _ = env.signin(env.client())
    assert r.status_code == 302
    hdr = env.prov.token_requests[0].headers["authorization"]
    assert base64.b64decode(hdr.split()[1]).decode() == f"{CLIENT}:filesecret"


def test_client_secret_post_when_only_method(env):
    env.enable()
    env.prov.auth_methods = ["client_secret_post"]
    env.signin(env.client())
    req = env.prov.token_requests[0]
    assert "authorization" not in req.headers
    assert parse_qs(req.content.decode())["client_secret"] == [CLIENT_SECRET_VALUE]


def test_public_client_sends_no_secret(env):
    env.enable(OIDC_CLIENT_SECRET="")
    env.signin(env.client())
    form = parse_qs(env.prov.token_requests[0].content.decode())
    assert "client_secret" not in form and form["client_id"] == [CLIENT]


def test_no_provider_names_in_api():
    import re
    bad = re.compile(r"hitorro|cloud-?stack", re.I)
    for p in (ROOT / "api").rglob("*.py"):
        assert not bad.search(p.read_text()), p


def test_server_imports_without_raw_dir():
    from api import server
    assert server.app is not None
    if not (ROOT / "raw").is_dir():
        assert all(getattr(r, "path", "") != "/raw" for r in server.app.routes)
