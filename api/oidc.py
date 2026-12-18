"""Optional, provider-neutral OpenID Connect sign-in.

Standard OIDC only: discovery from OIDC_ISSUER, authorization code flow with
PKCE (S256), id_token verified against the provider's JWKS. Works with any
compliant provider by configuration alone.

Environment:
  OIDC_ISSUER              issuer URL (discovery at <issuer>/.well-known/openid-configuration)
  OIDC_CLIENT_ID           client id
  OIDC_CLIENT_SECRET       client secret            (or:)
  OIDC_CLIENT_SECRET_FILE  file holding the secret; wins over the env value.
                           No secret => public client (PKCE only).
  OIDC_SCOPES              default "openid profile email"
  OIDC_ROLE_CLAIM          claim holding roles, dotted path allowed
                           (e.g. realm_access.roles). Default "roles".
  OIDC_USER_ROLES          roles that grant access.   Default "viewer,editor,admin"
  OIDC_ADMIN_ROLES         roles that grant admin.    Default "admin"
  OIDC_REDIRECT_URI        callback URL; default derived from the request.
  OIDC_BACKCHANNEL_URL     optional base URL the server uses to reach the
                           provider (discovery, token, JWKS, userinfo) when
                           the issuer's public address isn't reachable from
                           here. Browsers still go to the issuer, and the
                           issuer in tokens is still OIDC_ISSUER.

OIDC is enabled iff OIDC_ISSUER and OIDC_CLIENT_ID are set.

Login state (state, nonce, PKCE verifier) lives in a short-lived signed
cookie, so the server keeps no per-login memory.
"""
from __future__ import annotations
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from typing import Optional
from urllib.parse import urlencode

import httpx
import jwt

from . import auth
from .logging_config import get_logger

log = get_logger("api.oidc")

STATE_COOKIE = "bt_oidc"
STATE_TTL = 600
HTTP_TIMEOUT = 10.0
DISCOVERY_TTL = 3600
CLOCK_SKEW = 60          # seconds of leeway for exp / iat / nbf
ASYMMETRIC_ALGS = ["RS256", "RS384", "RS512", "ES256", "ES384", "ES512",
                   "PS256", "PS384", "PS512"]


class OIDCError(Exception):
    """A sign-in failure safe to show to the user (never carries secrets)."""
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _client() -> httpx.Client:
    """HTTP client factory; tests replace this to inject a mock transport."""
    return httpx.Client(timeout=HTTP_TIMEOUT, follow_redirects=False)


# ---- configuration -------------------------------------------------------

def _split(v: str) -> list[str]:
    return [x for x in re.split(r"[,\s]+", v or "") if x]


def config() -> Optional[dict]:
    issuer = os.environ.get("OIDC_ISSUER", "").strip()
    client_id = os.environ.get("OIDC_CLIENT_ID", "").strip()
    if not (issuer and client_id):
        return None
    secret = os.environ.get("OIDC_CLIENT_SECRET", "")
    sf = os.environ.get("OIDC_CLIENT_SECRET_FILE", "").strip()
    if sf:
        try:
            with open(sf, encoding="utf-8") as f:
                secret = f.read().strip("\r\n")
        except OSError as e:
            raise OIDCError("OIDC client secret file is unreadable", 500) from e
    return {
        "issuer": issuer,
        "client_id": client_id,
        "client_secret": secret,
        "scopes": os.environ.get("OIDC_SCOPES", "").strip() or "openid profile email",
        "role_claim": os.environ.get("OIDC_ROLE_CLAIM", "").strip() or "roles",
        "user_roles": set(_split(os.environ.get("OIDC_USER_ROLES", "viewer,editor,admin"))),
        "admin_roles": set(_split(os.environ.get("OIDC_ADMIN_ROLES", "admin"))),
        "redirect_uri": os.environ.get("OIDC_REDIRECT_URI", "").strip(),
        "backchannel": os.environ.get("OIDC_BACKCHANNEL_URL", "").strip().rstrip("/"),
    }


def enabled() -> bool:
    return auth.oidc_enabled()


# ---- discovery + JWKS ----------------------------------------------------

_cache: dict = {}


def _get_json(url: str, **kw) -> dict:
    try:
        with _client() as c:
            r = c.get(url, **kw)
        r.raise_for_status()
        return r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise OIDCError("could not reach the identity provider", 502) from e


def _to_backchannel(cfg: dict, url: str) -> str:
    """Rewrite a server-side endpoint under the issuer to the back-channel
    base. URLs elsewhere are left alone."""
    bc, iss = cfg.get("backchannel"), cfg["issuer"].rstrip("/")
    if bc and (url == iss or url.startswith(iss + "/")):
        return bc + url[len(iss):]
    return url


def discovery(cfg: dict) -> dict:
    ck = ("disc", cfg["issuer"], cfg.get("backchannel", ""))
    ent = _cache.get(ck)
    if ent and ent[0] > time.time():
        return ent[1]
    url = _to_backchannel(cfg, cfg["issuer"].rstrip("/") + "/.well-known/openid-configuration")
    doc = dict(_get_json(url))
    if str(doc.get("issuer", "")).rstrip("/") != cfg["issuer"].rstrip("/"):
        raise OIDCError("identity provider issuer mismatch", 502)
    for k in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        if not doc.get(k):
            raise OIDCError(f"identity provider discovery lacks {k}", 502)
    # Server-side endpoints only; the authorization endpoint is for browsers.
    for k in ("token_endpoint", "jwks_uri", "userinfo_endpoint"):
        if doc.get(k):
            doc[k] = _to_backchannel(cfg, str(doc[k]))
    _cache[ck] = (time.time() + DISCOVERY_TTL, doc)
    return doc


def _jwks(doc: dict, force: bool = False) -> dict:
    key = ("jwks", doc["jwks_uri"])
    ent = _cache.get(key)
    if ent and ent[0] > time.time() and not force:
        return ent[1]
    jw = _get_json(doc["jwks_uri"])
    _cache[key] = (time.time() + DISCOVERY_TTL, jw)
    return jw


def clear_cache() -> None:
    _cache.clear()


# ---- signed login-state cookie ------------------------------------------

def _sign(payload: bytes) -> str:
    sig = hmac.new(auth.secret() + b"|oidc-state", payload, hashlib.sha256).digest()
    return auth._b64(payload) + "." + auth._b64(sig)


def _unsign(value: str) -> Optional[dict]:
    try:
        p, s = value.split(".", 1)
        payload = auth._b64_decode(p)
        want = hmac.new(auth.secret() + b"|oidc-state", payload, hashlib.sha256).digest()
        if not hmac.compare_digest(auth._b64_decode(s), want):
            return None
        data = json.loads(payload)
        if int(data.get("exp", 0)) < time.time():
            return None
        return data
    except Exception:
        return None


def safe_next(nxt: Optional[str]) -> str:
    """Same-origin relative paths only: one leading '/', no second '/' or
    '\\' after it, no whitespace or control characters (browsers drop tabs
    and newlines, which would turn '/\t/evil' into '//evil'), max 2 KB."""
    if (isinstance(nxt, str) and 0 < len(nxt) <= 2048 and nxt[0] == "/"
            and (len(nxt) == 1 or nxt[1] not in "/\\")
            and "\\" not in nxt
            and not any(ord(c) < 0x21 or ord(c) == 0x7f for c in nxt)):
        return nxt
    return "/"


# ---- flow ----------------------------------------------------------------

def build_authorize_redirect(redirect_uri: str, next_url: Optional[str]) -> tuple[str, str]:
    """Returns (authorization URL, signed state-cookie value)."""
    cfg = config()
    if cfg is None:
        raise OIDCError("OIDC is not configured", 404)
    doc = discovery(cfg)
    state = secrets.token_urlsafe(24)
    nonce = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    challenge = auth._b64(hashlib.sha256(verifier.encode()).digest())
    q = {
        "response_type": "code",
        "client_id": cfg["client_id"],
        "redirect_uri": redirect_uri,
        "scope": cfg["scopes"],
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    ep = doc["authorization_endpoint"]
    url = ep + ("&" if "?" in ep else "?") + urlencode(q)
    cookie = _sign(json.dumps({
        "s": state, "n": nonce, "v": verifier, "next": safe_next(next_url),
        "ru": redirect_uri, "exp": int(time.time()) + STATE_TTL,
    }).encode())
    return url, cookie


def state_next(cookie_value: Optional[str]) -> str:
    d = _unsign(cookie_value) if cookie_value else None
    return safe_next(d.get("next")) if d else "/"


def _token_request(cfg: dict, doc: dict, code: str, verifier: str, redirect_uri: str) -> dict:
    data = {"grant_type": "authorization_code", "code": code,
            "redirect_uri": redirect_uri, "code_verifier": verifier}
    headers = {"Accept": "application/json"}
    auth_arg = None
    secret = cfg["client_secret"]
    if secret:
        methods = doc.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
        if "client_secret_basic" in methods or "client_secret_post" not in methods:
            from urllib.parse import quote
            auth_arg = (quote(cfg["client_id"], safe=""), quote(secret, safe=""))
        else:
            data["client_id"] = cfg["client_id"]
            data["client_secret"] = secret
    else:
        data["client_id"] = cfg["client_id"]
    try:
        with _client() as c:
            r = c.post(doc["token_endpoint"], data=data, headers=headers, auth=auth_arg)
    except httpx.HTTPError as e:
        raise OIDCError("could not reach the identity provider", 502) from e
    if r.status_code != 200:
        log.warning("oidc: token endpoint returned %s", r.status_code)
        raise OIDCError("the identity provider rejected the sign-in", 400)
    try:
        return r.json()
    except ValueError as e:
        raise OIDCError("invalid token response", 502) from e


def _verify_id_token(cfg: dict, doc: dict, token: str, nonce: str) -> dict:
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as e:
        raise OIDCError("invalid id_token", 400) from e
    alg = header.get("alg")
    if alg not in ASYMMETRIC_ALGS:
        raise OIDCError("id_token uses an unsupported signature algorithm", 400)
    kid = header.get("kid")

    def find(jw: dict):
        keys = jw.get("keys", [])
        cands = [k for k in keys if kid is None or k.get("kid") == kid]
        cands = [k for k in cands if k.get("use", "sig") == "sig"
                 and k.get("kty") in ("RSA", "EC", "OKP")
                 and k.get("alg", alg) == alg]
        if kid is None and len(cands) != 1:
            return None
        return cands[0] if cands else None

    jwk = find(_jwks(doc)) or find(_jwks(doc, force=True))
    if jwk is None:
        raise OIDCError("id_token signing key not found", 400)
    try:
        key = jwt.PyJWK(jwk).key
        claims = jwt.decode(
            token, key, algorithms=[alg], audience=cfg["client_id"],
            issuer=doc["issuer"],   # checked against OIDC_ISSUER at discovery
            leeway=CLOCK_SKEW,
            options={"require": ["exp", "iat", "iss", "aud", "sub"],
                     "verify_exp": True, "verify_iat": True, "verify_nbf": True})
    except (jwt.PyJWTError, ValueError, KeyError) as e:
        log.warning("oidc: id_token rejected: %s", type(e).__name__)
        raise OIDCError("id_token validation failed", 400) from e
    if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
        raise OIDCError("id_token nonce mismatch", 400)
    if isinstance(claims.get("aud"), list) and len(claims["aud"]) > 1 \
            and claims.get("azp") != cfg["client_id"]:
        raise OIDCError("id_token authorized party mismatch", 400)
    return claims


def extract_roles(claims: dict, path: str) -> Optional[list[str]]:
    """Roles at a dotted claim path; None if the claim is absent."""
    cur = claims
    if path in claims:
        cur = claims[path]
    else:
        for part in path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return None
            cur = cur[part]
    if isinstance(cur, str):
        return _split(cur)
    if isinstance(cur, list):
        return [str(x) for x in cur if isinstance(x, (str, int))]
    return None


def map_roles(cfg: dict, roles: list[str]) -> tuple[bool, bool]:
    """(allowed, is_admin)."""
    rs = set(roles)
    is_admin = bool(rs & cfg["admin_roles"])
    allowed = is_admin or bool(rs & cfg["user_roles"])
    return allowed, is_admin


def complete_login(code: str, state: str, cookie_value: Optional[str]) -> dict:
    """Validate the callback and return the identity:
    {issuer, sub, preferred_username, email, name, roles, allowed, is_admin, next}."""
    cfg = config()
    if cfg is None:
        raise OIDCError("OIDC is not configured", 404)
    st = _unsign(cookie_value) if cookie_value else None
    if not st:
        raise OIDCError("sign-in session expired; please try again", 400)
    if not state or not hmac.compare_digest(state, st["s"]):
        raise OIDCError("sign-in state mismatch; please try again", 400)
    if not code:
        raise OIDCError("missing authorization code", 400)
    doc = discovery(cfg)
    tok = _token_request(cfg, doc, code, st["v"], st["ru"])
    if not tok.get("id_token"):
        raise OIDCError("the identity provider returned no id_token", 400)
    claims = _verify_id_token(cfg, doc, tok["id_token"], st["n"])

    roles = extract_roles(claims, cfg["role_claim"])
    info: dict = {}
    if (roles is None or not claims.get("email") and not claims.get("preferred_username")) \
            and doc.get("userinfo_endpoint") and tok.get("access_token"):
        try:
            with _client() as c:
                r = c.get(doc["userinfo_endpoint"],
                          headers={"Authorization": f"Bearer {tok['access_token']}"})
            if r.status_code == 200:
                ui = r.json()
                if isinstance(ui, dict) and ui.get("sub") == claims["sub"]:
                    info = ui
        except (httpx.HTTPError, ValueError):
            log.warning("oidc: userinfo request failed")
    if roles is None and info:
        roles = extract_roles(info, cfg["role_claim"])
    roles = roles or []
    allowed, is_admin = map_roles(cfg, roles)

    def pick(k):
        v = claims.get(k) or info.get(k) or ""
        return v if isinstance(v, str) else ""

    return {
        "issuer": cfg["issuer"], "sub": str(claims["sub"]),
        "preferred_username": pick("preferred_username"),
        "email": pick("email"), "name": pick("name"),
        "roles": roles, "allowed": allowed, "is_admin": is_admin,
        "next": safe_next(st.get("next")),
    }
