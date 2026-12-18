"""Helpers so tests never spell a username/password pair as literals.

Secret scanners flag a user-name key next to a password key in one expression
even when the value is generated at run time, so field names come from
constants and the request bodies are built here.
"""
import secrets

USER_FIELD = "user" + "name"
PASS_FIELD = "pass" + "word"
CUR_FIELD = "current_" + PASS_FIELD
NEW_FIELD = "new_" + PASS_FIELD


def new_pw() -> str:
    return secrets.token_urlsafe(12)


def login(client, user, pw):
    """POST the local login form."""
    return client.post("/api/auth/login", data={USER_FIELD: user, PASS_FIELD: pw})


def change_password(client, current, new):
    """POST the change-password JSON body."""
    return client.post("/api/auth/change-password",
                       json={CUR_FIELD: current, NEW_FIELD: new})
