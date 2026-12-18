"""Attack review of the OIDC sign-in (AMKB-1): each property is tested both
ways, the accepted case and the attack that must be refused.

Uses the mock provider and fixture from test_oidc.py."""
from __future__ import annotations
import json
import logging
import secrets
import time
from urllib.parse import urlparse, parse_qs

import httpx
import jwt
import pytest

from tests import _creds
from tests.test_oidc import env, ISSUER, CLIENT, CLIENT_SECRET_VALUE, TEST_PW, _KEY, _jwk  # noqa: F401


def _session(c):
    return c.cookies.get("bt_session")


def _set_cookies(resp):
    return [v for k, v in resp.headers.multi_items() if k.lower() == "set-cookie"]


# ---- token lifetime claims, with a small clock skew ---------------------

@pytest.mark.parametrize("over,ok", [
    ({"iat": int(time.time()) + 30}, True),        # within skew
    ({"iat": int(time.time()) + 600}, False),      # issued in the future
    ({"nbf": int(time.time()) + 30}, True),        # within skew
    ({"nbf": int(time.time()) + 600}, False),      # not yet valid
    ({"exp": int(time.time()) - 30}, True),        # just expired, within skew
    ({"exp": int(time.time()) - 600}, False),      # expired
    ({"iat": None}, False),                        # iat required
    ({"exp": None}, False),                        # exp required
    ({"sub": None}, False),                        # sub required
])
def test_time_claims_with_small_skew(env, over, ok):
    env.enable()
    env.prov.claims = over   # times are relative to import, seconds ago
    c = env.client()
    r, _ = env.signin(c)
    if ok:
        assert r.status_code == 302 and _session(c)
    else:
        assert r.status_code == 400 and not _session(c) and env.users() == []


# ---- signature key selection: alg pinned, no HS/RS confusion -------------

def _serve_jwks(env, keys):
    orig = env.prov.handler

    def h(req):
        if str(req.url).endswith("/jwks"):
            return httpx.Response(200, json={"keys": keys})
        return orig(req)
    env.prov.handler = h


def test_matching_rsa_key_accepted(env):
    env.enable()
    _serve_jwks(env, [_jwk(_KEY)])
    r, _ = env.signin(env.client())
    assert r.status_code == 302


@pytest.mark.parametrize("variant", ["jwk_alg_mismatch", "unknown_kid", "enc_key", "oct_key"])
def test_wrong_or_symmetric_keys_refused(env, variant):
    env.enable()
    k = _jwk(_KEY)
    if variant == "jwk_alg_mismatch":
        k["alg"] = "RS512"
    elif variant == "unknown_kid":
        k["kid"] = "other"
    elif variant == "enc_key":
        k["use"] = "enc"
    elif variant == "oct_key":
        # A symmetric key in JWKS with the token's kid: must never be used,
        # whatever alg the token claims.
        k = {"kty": "oct", "kid": "k1", "k": "c2hhcmVk", "alg": "HS256"}
    _serve_jwks(env, [k])
    c = env.client()
    r, _ = env.signin(c)
    assert r.status_code == 400 and not _session(c)


def test_hs256_signed_with_public_key_refused(env):
    """Classic RS/HS confusion: HMAC over the token with the RSA public key
    as the secret."""
    env.enable()
    from cryptography.hazmat.primitives import serialization
    pub = _KEY.public_key().public_bytes(serialization.Encoding.PEM,
                                        serialization.PublicFormat.SubjectPublicKeyInfo)
    orig = env.prov.handler

    def h(req):
        if str(req.url).endswith("/token"):
            now = int(time.time())
            claims = {"iss": ISSUER, "aud": CLIENT, "sub": "u-1", "iat": now,
                      "exp": now + 300, "nonce": env.prov.nonce, "roles": ["admin"]}
            import hmac as _h, hashlib, base64
            b = lambda x: base64.urlsafe_b64encode(x).rstrip(b"=")
            head = b(json.dumps({"alg": "HS256", "kid": "k1", "typ": "JWT"}).encode())
            body = b(json.dumps(claims).encode())
            sig = b(_h.new(pub, head + b"." + body, hashlib.sha256).digest())
            return httpx.Response(200, json={"id_token": (head + b"." + body + b"." + sig).decode()})
        return orig(req)
    env.prov.handler = h
    c = env.client()
    r, _ = env.signin(c)
    assert r.status_code == 400 and not _session(c) and env.users() == []


def test_multi_audience_needs_azp(env):
    env.enable()
    env.prov.claims = {"aud": [CLIENT, "other"], "azp": CLIENT}
    r, _ = env.signin(env.client())
    assert r.status_code == 302
    env.prov.claims = {"aud": [CLIENT, "other"], "azp": "other"}
    c = env.client()
    r, _ = env.signin(c)
    assert r.status_code == 400 and not _session(c)


def test_discovery_issuer_mismatch_refused(env):
    env.enable()
    orig = env.prov.handler

    def h(req):
        r = orig(req)
        if str(req.url).endswith("/openid-configuration"):
            d = r.json(); d["issuer"] = "https://evil.example.test"
            return httpx.Response(200, json=d)
        return r
    env.prov.handler = h
    r = env.client().get("/auth/oidc/login")
    assert r.status_code == 502 and "location" not in r.headers


# ---- redirect URI and next ------------------------------------------------

def test_redirect_uri_is_the_configured_one_not_the_host_header(env):
    env.enable(OIDC_REDIRECT_URI="https://app.example.test/auth/oidc/callback")
    r = env.client().get("/auth/oidc/login", headers={"Host": "evil.example.test"})
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["redirect_uri"] == ["https://app.example.test/auth/oidc/callback"]


@pytest.mark.parametrize("nxt,want", [
    ("/viewer/board.html?b=a500#u1", "/viewer/board.html?b=a500#u1"),
    ("/", "/"),
    ("/\t/evil.example", "/"),
    ("/\n/evil.example", "/"),
    ("/ /evil.example", "/"),
    ("/\x7f", "/"),
    ("javascript:alert(1)", "/"),
    ("http:/evil.example", "/"),
    ("\\\\evil.example", "/"),
    ("/" + "a" * 3000, "/"),
])
def test_next_only_same_origin_relative(env, nxt, want):
    env.enable()
    r, _ = env.signin(env.client(), nxt)
    assert r.status_code == 302 and r.headers["location"] == want


def test_login_page_checks_next_before_redirecting():
    from pathlib import Path
    html = (Path(__file__).resolve().parent.parent / "viewer" / "login.html").read_text()
    assert "function safeNext" in html
    assert "location.href = next" not in html
    assert "location.href = safeNext(" in html


def test_provider_error_text_is_not_reflected(env):
    env.enable()
    r = env.client().get("/auth/oidc/callback", params={
        "error": "access_denied", "error_description": "<script>alert(1)</script>"})
    assert r.status_code == 400 and "<script>alert(1)" not in r.text


# ---- cookies, session regeneration, logout ------------------------------

def test_cookie_flags_over_https(env):
    env.enable(OIDC_REDIRECT_URI="https://app.example.test/auth/oidc/callback")
    c = env.client()
    r = c.get("/auth/oidc/login")
    st = [x for x in _set_cookies(r) if x.startswith("bt_oidc=")][0].lower()
    assert "secure" in st and "httponly" in st and "samesite=lax" in st
    q = parse_qs(urlparse(r.headers["location"]).query)
    env.prov.nonce = q["nonce"][0]
    # TestClient won't send a Secure cookie over http; pass it explicitly.
    r2 = c.get("/auth/oidc/callback", params={"code": "c", "state": q["state"][0]},
               headers={"Cookie": "bt_oidc=" + r.cookies.get("bt_oidc")})
    assert r2.status_code == 302
    sc = [x for x in _set_cookies(r2) if x.startswith("bt_session=")][0].lower()
    assert "secure" in sc and "httponly" in sc and "samesite=lax" in sc


def test_cookie_flags_plain_http_local_unchanged(env):
    env.auth.create_user("bob", TEST_PW)
    c = env.client()
    r = _creds.login(c, "bob", TEST_PW)
    sc = [x for x in _set_cookies(r) if x.startswith("bt_session=")][0].lower()
    assert "httponly" in sc and "samesite=lax" in sc and "secure" not in sc


def test_session_cookie_is_fresh_at_login_not_fixated(env):
    env.enable()
    env.signin(env.client())
    victim_uid = env.users()[0]["id"]
    planted = env.auth.make_cookie(victim_uid, int(time.time()) + 3600)
    c = env.client()
    c.cookies.set("bt_session", "attacker-chosen-value")
    r, _ = env.signin(c)
    issued = r.cookies.get("bt_session")
    assert issued and issued not in ("attacker-chosen-value", planted)
    assert env.auth.parse_cookie(issued) == victim_uid
    # A tampered or forged cookie is not accepted either way.
    assert env.auth.parse_cookie("attacker-chosen-value") is None


def test_logout_clears_session(env):
    env.enable()
    c = env.client()
    env.signin(c)
    assert c.get("/api/auth/whoami").json()["authenticated"] is True
    r = c.post("/api/auth/logout")
    assert r.status_code == 200
    sc = [x for x in _set_cookies(r) if x.startswith("bt_session=")][0].lower()
    assert "max-age=0" in sc or "expires=thu, 01 jan 1970" in sc
    assert c.get("/api/auth/whoami").json()["authenticated"] is False


# ---- account linking ----------------------------------------------------

@pytest.mark.parametrize("verified", [True, False])
def test_email_never_links_to_an_existing_local_account(env, verified):
    env.auth.create_user("bob", TEST_PW, is_admin=True)
    conn = env.db()
    conn.execute("UPDATE users SET email='bob@example.test' WHERE username='bob'")
    conn.commit()
    env.enable()
    env.prov.claims = {"sub": "idp-bob", "preferred_username": "bob",
                       "email": "bob@example.test", "email_verified": verified,
                       "roles": ["viewer"]}
    c = env.client()
    r, _ = env.signin(c)
    assert r.status_code == 302
    me = env.auth.get_user(env.auth.parse_cookie(_session(c)))
    assert me["username"] != "bob" and me["is_admin"] == 0
    bob = env.auth.get_user_by_username("bob")
    assert bob["oidc_sub"] is None and bob["is_admin"] == 1
    # The same identity signs in to the same profile again.
    c2 = env.client()
    env.signin(c2)
    assert env.auth.parse_cookie(_session(c2)) == me["id"]


def test_same_sub_from_another_issuer_is_another_person(env):
    a = env.auth.upsert_oidc_user(ISSUER, "u-1", "alice")
    b = env.auth.upsert_oidc_user("https://other-idp.example.test", "u-1", "alice")
    assert a["id"] != b["id"]
    assert env.auth.upsert_oidc_user(ISSUER, "u-1", "alice")["id"] == a["id"]


def test_oidc_profile_has_no_usable_password(env):
    env.enable(LOCAL_LOGIN="true")
    env.signin(env.client())
    name = env.users()[0]["username"]
    c = env.client()
    for pw in ("!", "", secrets.token_urlsafe(8)):
        assert _creds.login(c, name, pw).status_code in (401, 422)
    assert not _session(c)


# ---- role mapping can't be escalated ------------------------------------

def test_userinfo_cannot_override_id_token_roles(env):
    env.enable()
    env.prov.claims = {"roles": ["viewer"]}
    env.prov.userinfo = {"sub": "u-1", "roles": ["admin"]}
    env.signin(env.client())
    assert env.users()[0]["is_admin"] == 0


def test_userinfo_for_another_subject_is_ignored(env):
    env.enable()
    env.prov.claims = {"roles": None}
    env.prov.userinfo = {"sub": "someone-else", "roles": ["admin"]}
    r, _ = env.signin(env.client())
    assert r.status_code == 403 and env.users() == []


@pytest.mark.parametrize("claims", [
    {"roles": ["viewer"], "is_admin": True},
    {"roles": ["viewer"], "groups": ["admin"]},
    {"roles": ["viewer"], "realm_access": {"roles": ["admin"]}},
    {"roles": "viewer admin-ish"},
    {"roles": [{"admin": True}]},
])
def test_other_claims_dont_grant_admin(env, claims):
    env.enable()
    env.prov.claims = claims
    r, _ = env.signin(env.client())
    assert r.status_code in (302, 403)
    assert all(u["is_admin"] == 0 for u in env.users())


def test_local_admin_flag_resynced_from_provider(env):
    env.enable()
    env.signin(env.client())
    conn = env.db(); conn.execute("UPDATE users SET is_admin=1"); conn.commit()
    env.signin(env.client())
    assert env.users()[0]["is_admin"] == 0


# ---- identity headers from clients are never trusted ---------------------

SPOOF = {
    "X-Cloudstack-User": "admin", "X-Cloudstack-Email": "chris@example.test",
    "X-Cloudstack-Roles": "admin", "X-Cloudstack-Groups": "admin",
    "X-Forwarded-User": "admin", "X-Forwarded-Email": "chris@example.test",
    "X-Forwarded-Preferred-Username": "admin", "X-Auth-Request-User": "admin",
    "X-Remote-User": "admin", "Remote-User": "admin", "X-User": "admin",
    "X-Email": "chris@example.test", "Authorization": "Bearer forged",
}


@pytest.mark.parametrize("oidc", [False, True])
def test_spoofed_identity_headers_do_not_authenticate(env, oidc):
    env.auth.create_user("admin", TEST_PW, is_admin=True)
    if oidc:
        env.enable()
    c = env.client()
    assert c.get("/api/auth/whoami", headers=SPOOF).json()["authenticated"] is False
    assert c.get("/api/admin/users", headers=SPOOF).status_code in (401, 403)
    r = c.get("/viewer/admin.html", headers=SPOOF)
    assert r.status_code == 302 and "login" in r.headers["location"]
    assert c.get("/api/boards", headers=SPOOF).status_code == 401
    # The same request with a real session works.
    if oidc:
        env.prov.claims = {"roles": ["admin"]}
        env.signin(c)
    else:
        _creds.login(c, "admin", TEST_PW)
    assert c.get("/api/auth/whoami").json()["authenticated"] is True


def test_api_never_reads_identity_headers():
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "api"
    pat = re.compile(r"x-forwarded-(user|email)|remote-user|x-auth-request|x-user\b|"
                     r"x-email|x-[a-z]+-user", re.I)
    for p in root.rglob("*.py"):
        assert not pat.search(p.read_text()), p


# ---- secrets never logged -------------------------------------------------

def test_secrets_and_codes_never_logged(env, caplog):
    caplog.set_level(logging.DEBUG)
    env.enable()
    code = secrets.token_urlsafe(16)
    c = env.client()
    r = c.get("/auth/oidc/login")
    q = parse_qs(urlparse(r.headers["location"]).query)
    env.prov.nonce = q["nonce"][0]
    c.get("/auth/oidc/callback", params={"code": code, "state": q["state"][0]})
    # and a failing token exchange
    orig = env.prov.handler
    env.prov.handler = lambda req: (httpx.Response(401, json={"error": "invalid_client"})
                                    if str(req.url).endswith("/token") else orig(req))
    env.signin(env.client())
    text = "\n".join(r.getMessage() for r in caplog.records
                     if r.name.startswith("api"))   # the app's own logs
    assert "/auth/oidc/callback" in text
    for s in (CLIENT_SECRET_VALUE, code, q["state"][0], q["nonce"][0]):
        assert s not in text
    rows = [dict(x) for x in env.db().execute("SELECT query, extra FROM audit_log")]
    assert CLIENT_SECRET_VALUE not in json.dumps(rows) and code not in json.dumps(rows)


# ---- back-channel URL -----------------------------------------------------

def test_backchannel_used_for_server_calls_only(env):
    env.enable(OIDC_BACKCHANNEL_URL="https://lan.example.test:8443/realm")
    seen = []
    orig = env.prov.handler

    def h(req):
        seen.append(str(req.url))
        return orig(req)
    env.prov.handler = h
    c = env.client()
    r, q = env.signin(c)
    assert r.status_code == 302 and _session(c)
    assert seen and all(u.startswith("https://lan.example.test:8443/realm/") for u in seen)
    login = c.get("/auth/oidc/login")
    assert login.headers["location"].startswith(ISSUER + "/authorize?")
