from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import time


SESSION_COOKIE = "disclosure_session"
CSRF_COOKIE = "disclosure_csrf"
SESSION_TTL_SECONDS = 12 * 60 * 60


def generate_token() -> str:
    return secrets.token_urlsafe(32)


def token_digest(token: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), token.encode("utf-8"), hashlib.sha256).hexdigest()


def csrf_matches(cookie_token: str | None, header_token: str | None) -> bool:
    return bool(
        cookie_token
        and header_token
        and hmac.compare_digest(cookie_token, header_token)
    )


def active_session(
    connection: sqlite3.Connection,
    token: str | None,
    secret: str,
    now: int | None = None,
) -> sqlite3.Row | None:
    if not token:
        return None
    current_time = int(time.time()) if now is None else now
    digest = token_digest(token, secret)
    row = connection.execute(
        "SELECT * FROM auth_sessions WHERE token_hash = ?", (digest,)
    ).fetchone()
    if row is None:
        return None
    if row["expires_at"] <= current_time:
        connection.execute("DELETE FROM auth_sessions WHERE token_hash = ?", (digest,))
        return None
    return row


def create_session(
    connection: sqlite3.Connection, secret: str, now: int | None = None
) -> tuple[str, str, int]:
    current_time = int(time.time()) if now is None else now
    token = generate_token()
    csrf_token = generate_token()
    expires_at = current_time + SESSION_TTL_SECONDS
    connection.execute(
        """INSERT INTO auth_sessions
           (token_hash, csrf_hash, created_at, expires_at)
           VALUES (?, ?, ?, ?)""",
        (
            token_digest(token, secret),
            token_digest(csrf_token, secret),
            current_time,
            expires_at,
        ),
    )
    return token, csrf_token, expires_at
