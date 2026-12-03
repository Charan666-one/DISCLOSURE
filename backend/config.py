from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from argon2.exceptions import InvalidHashError
from argon2 import extract_parameters


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "goals.db"
DEVELOPMENT_HOSTS = ("localhost", "127.0.0.1", "testserver")


@dataclass(frozen=True)
class Settings:
    environment: str
    database_path: Path
    password_hash: str
    session_secret: str
    allowed_hosts: tuple[str, ...]
    trusted_origins: tuple[str, ...]
    backup_directory: Path

    @property
    def production(self) -> bool:
        return self.environment == "production"


def load_settings(validate: bool = False) -> Settings:
    environment = os.environ.get("APP_ENV", "development").strip().lower()
    if environment not in {"development", "production"}:
        raise RuntimeError("APP_ENV must be development or production")

    raw_database = os.environ.get("GOAL_TRACKER_DB")
    if validate and environment == "production" and not raw_database:
        raise RuntimeError("GOAL_TRACKER_DB must be set in production")
    database_path = Path(raw_database or DEFAULT_DB).expanduser()

    raw_hosts = os.environ.get("ALLOWED_HOSTS", "")
    allowed_hosts = tuple(host.strip() for host in raw_hosts.split(",") if host.strip())
    if not allowed_hosts and environment == "development":
        allowed_hosts = DEVELOPMENT_HOSTS

    password_hash = os.environ.get("AUTH_PASSWORD_HASH", "")
    session_secret = os.environ.get("SESSION_SECRET", "")
    raw_trusted_origins = os.environ.get("TRUSTED_ORIGINS", "")
    trusted_origins = tuple(
        origin.strip().rstrip("/")
        for origin in raw_trusted_origins.split(",")
        if origin.strip()
    )
    if not trusted_origins and environment == "development":
        trusted_origins = (
            "http://localhost:8000",
            "http://127.0.0.1:8000",
        )
    raw_backup_directory = os.environ.get("GOAL_TRACKER_BACKUP_DIR")
    backup_directory = Path(raw_backup_directory).expanduser() if raw_backup_directory else database_path.parent / "backups"

    if validate:
        if not password_hash.startswith("$argon2id$"):
            raise RuntimeError("AUTH_PASSWORD_HASH must be an Argon2id password hash")
        try:
            extract_parameters(password_hash)
        except InvalidHashError as exc:
            raise RuntimeError("AUTH_PASSWORD_HASH is not a valid Argon2id hash") from exc
        if len(session_secret.encode("utf-8")) < 32:
            raise RuntimeError("SESSION_SECRET must contain at least 32 bytes")
        if environment == "production":
            if not raw_database or not database_path.is_absolute():
                raise RuntimeError("GOAL_TRACKER_DB must be an absolute path in production")
            if not allowed_hosts or "*" in allowed_hosts:
                raise RuntimeError("ALLOWED_HOSTS must list explicit production hostnames")
            if not trusted_origins or "*" in trusted_origins:
                raise RuntimeError("TRUSTED_ORIGINS must list explicit HTTPS origins")
            if any(not origin.startswith("https://") for origin in trusted_origins):
                raise RuntimeError("TRUSTED_ORIGINS must use HTTPS in production")

    return Settings(
        environment=environment,
        database_path=database_path,
        password_hash=password_hash,
        session_secret=session_secret,
        allowed_hosts=allowed_hosts or DEVELOPMENT_HOSTS,
        trusted_origins=trusted_origins,
        backup_directory=backup_directory,
    )
