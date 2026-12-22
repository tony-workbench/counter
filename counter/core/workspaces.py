"""Workspaces and their tokens. There are no accounts: a workspace is opened by its token and by nothing else.

start() makes an empty workspace and a random token for it. The token is shown once, to the caller, and kept here only
as a digest. Whoever holds it can read and change that one workspace; to move data elsewhere, export it to a file and
load the file in the other workspace.
"""
from __future__ import annotations

import secrets

from .db import Database
from .ids import digest, new_id, now_iso


class AuthError(PermissionError):
    pass


def start(db: Database) -> dict[str, str]:
    ws = new_id("ws")
    token = "ws-" + secrets.token_urlsafe(32)
    with db.tx() as c:
        c.execute("INSERT INTO workspaces (workspace_id, created_at, kind) VALUES (?,?,'anonymous')", (ws, now_iso()))
        c.execute("INSERT INTO sessions (token_digest, workspace_id, created_at) VALUES (?,?,?)", (digest(token), ws, now_iso()))
    return {"token": token, "workspace_id": ws}


def resolve(db: Database, token: str) -> dict[str, str]:
    """The workspace this token opens, or AuthError (HTTP 401)."""
    if not token:
        raise AuthError("no workspace token")
    row = db.one("SELECT workspace_id, revoked FROM sessions WHERE token_digest=?", (digest(token),))
    if row is None or row["revoked"]:
        raise AuthError("unknown workspace token")
    return {"workspace_id": row["workspace_id"]}
