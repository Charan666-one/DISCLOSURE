from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import time


SESSION_COOKIE = "disclosure_session"
CSRF_COOKIE = "disclosure_csrf"
SESSION_TTL_SECONDS = 7 * 24 * 60 * 60
# A session is renewed while in use, but never beyond this absolute lifetime.
SESSION_MAX_LIFETIME_SECONDS = 30 * 24 * 60 * 60
# Concurrent signed-in devices (phone, laptop, ...); the oldest are revoked first.
MAX_ACTIVE_SESSIONS = 10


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
    connection: sqlite3.Connection,
    secret: str,
    now: int | None = None,
    ttl_seconds: int = SESSION_TTL_SECONDS,
) -> tuple[str, str, int]:
    current_time = int(time.time()) if now is None else now
    token = generate_token()
    csrf_token = generate_token()
    expires_at = current_time + ttl_seconds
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


def renew_session(
    connection: sqlite3.Connection,
    session: sqlite3.Row,
    ttl_seconds: int = SESSION_TTL_SECONDS,
    now: int | None = None,
) -> int | None:
    """Slide an active session's expiry forward once half of its TTL is used.

    Returns the new remaining lifetime in seconds when renewed, otherwise None.
    """
    current_time = int(time.time()) if now is None else now
    if session["expires_at"] - current_time > ttl_seconds // 2:
        return None
    hard_limit = session["created_at"] + SESSION_MAX_LIFETIME_SECONDS
    expires_at = min(current_time + ttl_seconds, hard_limit)
    if expires_at <= session["expires_at"]:
        return None
    connection.execute(
        "UPDATE auth_sessions SET expires_at = ? WHERE token_hash = ?",
        (expires_at, session["token_hash"]),
    )
    return expires_at - current_time


def prune_sessions(connection: sqlite3.Connection, now: int, keep: int) -> None:
    """Remove expired sessions and keep at most ``keep`` of the newest ones."""
    connection.execute("DELETE FROM auth_sessions WHERE expires_at <= ?", (now,))
    connection.execute(
        """DELETE FROM auth_sessions WHERE token_hash NOT IN (
               SELECT token_hash FROM auth_sessions
               ORDER BY created_at DESC, token_hash LIMIT ?
           )""",
        (max(0, keep),),
    )
