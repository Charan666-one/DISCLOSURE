"""Settings the user changes inside the app (AI provider, model and API keys).

Values live in the ``app_settings`` table.  API keys are encrypted at rest with
a key derived from SESSION_SECRET, so a copied database or backup does not
expose them.  If SESSION_SECRET changes, stored keys become unreadable and the
user is asked to enter them again; nothing else is affected.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import sqlite3
from datetime import datetime, timezone

from cryptography.fernet import Fernet, InvalidToken

SECRET_SETTINGS = frozenset({"groq_api_key", "anthropic_api_key"})
PLAIN_SETTINGS = frozenset({"ai_provider", "ai_model"})
ALL_SETTINGS = SECRET_SETTINGS | PLAIN_SETTINGS
UNREADABLE = object()  # marker for a stored secret that can no longer be decrypted


def _fernet(secret: str) -> Fernet:
    derived = hmac.new(secret.encode(), b"disclosure-app-settings-v1", hashlib.sha256).digest()
    return Fernet(base64.urlsafe_b64encode(derived))


def read_all(connection: sqlite3.Connection, secret: str) -> dict[str, object]:
    """Return stored settings; secrets are decrypted (or UNREADABLE)."""
    values: dict[str, object] = {}
    fernet = _fernet(secret)
    for row in connection.execute("SELECT key, value FROM app_settings").fetchall():
        key, value = row["key"], row["value"]
        if key not in ALL_SETTINGS:
            continue
        if key in SECRET_SETTINGS:
            try:
                values[key] = fernet.decrypt(value.encode()).decode()
            except (InvalidToken, ValueError):
                values[key] = UNREADABLE
        else:
            values[key] = value
    return values


def write(connection: sqlite3.Connection, secret: str, key: str, value: str | None) -> None:
    """Store a setting, or delete it when value is None or empty."""
    if key not in ALL_SETTINGS:
        raise KeyError(key)
    if not value:
        connection.execute("DELETE FROM app_settings WHERE key = ?", (key,))
        return
    stored = _fernet(secret).encrypt(value.encode()).decode() if key in SECRET_SETTINGS else value
    connection.execute(
        "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (key, stored, datetime.now(timezone.utc).isoformat()),
    )
