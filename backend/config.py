from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from argon2.exceptions import InvalidHashError
from argon2 import extract_parameters


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "goals.db"
DEVELOPMENT_HOSTS = ("localhost", "127.0.0.1", "testserver")
DEFAULT_SESSION_TTL_HOURS = 7 * 24
DEFAULT_AUTO_BACKUP_HOURS = 24
DEFAULT_BACKUP_RETENTION = 14


def _bounded_number(name: str, default: float, minimum: float, maximum: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a number") from exc
    if not minimum <= value <= maximum:
        raise RuntimeError(f"{name} must be between {minimum:g} and {maximum:g}")
    return value


def normalize_origin(
    value: str,
    *,
    allow_referer_path: bool = False,
    allow_config_root_path: bool = False,
) -> str:
    if (
        not value
        or value != value.strip()
        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)
    ):
        raise ValueError("Invalid origin")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Invalid origin") from exc

    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.netloc or parsed.hostname is None:
        raise ValueError("Invalid origin")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Invalid origin")
    if not allow_referer_path:
        if "?" in value or "#" in value:
            raise ValueError("Invalid origin")
        if parsed.path and not (allow_config_root_path and parsed.path == "/"):
            raise ValueError("Invalid origin")
        if parsed.query or parsed.fragment:
            raise ValueError("Invalid origin")
    if parsed.netloc.endswith(":"):
        raise ValueError("Invalid origin")

    hostname = parsed.hostname.lower()
    if "%" in hostname:
        raise ValueError("Invalid origin")
    if ":" in hostname:
        try:
            hostname = f"[{ipaddress.IPv6Address(hostname).compressed}]"
        except ValueError as exc:
            raise ValueError("Invalid origin") from exc
    else:
        try:
            hostname = hostname.encode("idna").decode("ascii").lower()
        except UnicodeError as exc:
            raise ValueError("Invalid origin") from exc
        try:
            hostname = str(ipaddress.IPv4Address(hostname))
        except ValueError:
            if all(char in "0123456789." for char in hostname):
                raise ValueError("Invalid origin")
            validation_hostname = hostname[:-1] if hostname.endswith(".") else hostname
            labels = validation_hostname.split(".")
            if not validation_hostname or any(
                not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in labels
            ):
                raise ValueError("Invalid origin")

    if port == 0:
        raise ValueError("Invalid origin")
    if port is not None and not (
        (scheme == "http" and port == 80)
        or (scheme == "https" and port == 443)
    ):
        hostname = f"{hostname}:{port}"
    return f"{scheme}://{hostname}"


@dataclass(frozen=True)
class Settings:
    environment: str
    database_path: Path
    password_hash: str
    session_secret: str
    allowed_hosts: tuple[str, ...]
    trusted_origins: tuple[str, ...]
    backup_directory: Path
    remote_backup_bucket: str | None
    remote_backup_prefix: str
    remote_backup_region: str | None
    remote_backup_endpoint_url: str | None
    session_ttl_seconds: int = DEFAULT_SESSION_TTL_HOURS * 3600
    auto_backup_hours: float = DEFAULT_AUTO_BACKUP_HOURS
    backup_retention: int = DEFAULT_BACKUP_RETENTION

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
    raw_trusted_origins = tuple(
        origin.strip()
        for origin in raw_trusted_origins.split(",")
        if origin.strip()
    )
    try:
        trusted_origins = tuple(
            dict.fromkeys(
                normalize_origin(origin, allow_config_root_path=True)
                for origin in raw_trusted_origins
            )
        )
    except ValueError as exc:
        raise RuntimeError("TRUSTED_ORIGINS must contain valid web origins") from exc
    if not trusted_origins and environment == "development":
        trusted_origins = (
            "http://localhost:8000",
            "http://127.0.0.1:8000",
        )
    raw_backup_directory = os.environ.get("GOAL_TRACKER_BACKUP_DIR")
    backup_directory = Path(raw_backup_directory).expanduser() if raw_backup_directory else database_path.parent / "backups"
    remote_backup_bucket = os.environ.get("GOAL_TRACKER_REMOTE_BACKUP_BUCKET", "").strip() or None
    remote_backup_prefix = os.environ.get(
        "GOAL_TRACKER_REMOTE_BACKUP_PREFIX", "disclosure"
    ).strip().strip("/")
    remote_backup_region = os.environ.get(
        "GOAL_TRACKER_REMOTE_BACKUP_REGION", ""
    ).strip() or None
    raw_remote_endpoint = os.environ.get(
        "GOAL_TRACKER_REMOTE_BACKUP_ENDPOINT_URL", ""
    ).strip()
    remote_backup_endpoint_url = None
    if raw_remote_endpoint:
        try:
            remote_backup_endpoint_url = normalize_origin(
                raw_remote_endpoint, allow_config_root_path=True
            )
        except ValueError as exc:
            raise RuntimeError(
                "GOAL_TRACKER_REMOTE_BACKUP_ENDPOINT_URL must be a valid HTTP(S) endpoint origin"
            ) from exc
    if remote_backup_bucket and (
        "/" in remote_backup_bucket
        or "\\" in remote_backup_bucket
        or any(char.isspace() for char in remote_backup_bucket)
    ):
        raise RuntimeError("GOAL_TRACKER_REMOTE_BACKUP_BUCKET must be a bucket name")
    if remote_backup_prefix and any(
        part in {".", ".."} for part in remote_backup_prefix.split("/")
    ):
        raise RuntimeError("GOAL_TRACKER_REMOTE_BACKUP_PREFIX must be a safe object prefix")
    if not remote_backup_bucket and (
        remote_backup_region or remote_backup_endpoint_url
    ):
        raise RuntimeError(
            "Configure GOAL_TRACKER_REMOTE_BACKUP_BUCKET with remote backup options"
        )
    if (
        environment == "production"
        and remote_backup_endpoint_url is not None
        and not remote_backup_endpoint_url.startswith("https://")
    ):
        raise RuntimeError(
            "GOAL_TRACKER_REMOTE_BACKUP_ENDPOINT_URL must use HTTPS in production"
        )

    session_ttl_seconds = int(
        _bounded_number("SESSION_TTL_HOURS", DEFAULT_SESSION_TTL_HOURS, 1, 720) * 3600
    )
    auto_backup_hours = _bounded_number(
        "GOAL_TRACKER_AUTO_BACKUP_HOURS", DEFAULT_AUTO_BACKUP_HOURS, 0, 24 * 30
    )
    backup_retention = int(
        _bounded_number("GOAL_TRACKER_BACKUP_RETENTION", DEFAULT_BACKUP_RETENTION, 1, 1000)
    )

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
        remote_backup_bucket=remote_backup_bucket,
        remote_backup_prefix=remote_backup_prefix,
        remote_backup_region=remote_backup_region,
        remote_backup_endpoint_url=remote_backup_endpoint_url,
        session_ttl_seconds=session_ttl_seconds,
        auto_backup_hours=auto_backup_hours,
        backup_retention=backup_retention,
    )
