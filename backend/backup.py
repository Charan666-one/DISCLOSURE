from __future__ import annotations

import argparse
import base64
import hashlib
import os
import re
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from backend.config import Settings, load_settings


REQUIRED_TABLES = {"nodes", "dependencies", "events"}
REQUIRED_COLUMNS = {
    "nodes": {"id", "title", "parent_id", "position", "created_at", "updated_at"},
    "dependencies": {"source_id", "target_id", "kind", "created_at"},
    "events": {"id", "node_id", "node_title", "event_type", "created_at"},
}


BACKUP_NAME_PATTERN = re.compile(r"^disclosure-\d{8}T\d{6}\.\d{6}Z\.sqlite3$")


class BackupUploadError(RuntimeError):
    pass


def list_backups(backup_directory: Path) -> list[Path]:
    """Return timestamped backups, newest first."""
    directory = backup_directory.expanduser()
    if not directory.is_dir():
        return []
    return sorted(
        (path for path in directory.iterdir() if path.is_file() and BACKUP_NAME_PATTERN.match(path.name)),
        key=lambda path: path.name,
        reverse=True,
    )


def prune_backups(backup_directory: Path, retention: int) -> list[Path]:
    """Delete the oldest timestamped backups beyond ``retention``; return deleted paths."""
    if retention < 1:
        raise ValueError("Backup retention must keep at least one backup")
    removed = list_backups(backup_directory)[retention:]
    for path in removed:
        path.unlink(missing_ok=True)
    return removed


def latest_backup_age_seconds(backup_directory: Path, now: float | None = None) -> float | None:
    backups = list_backups(backup_directory)
    if not backups:
        return None
    current = datetime.now(timezone.utc).timestamp() if now is None else now
    stamp = datetime.strptime(backups[0].name[len("disclosure-"):-len(".sqlite3")], "%Y%m%dT%H%M%S.%fZ")
    return current - stamp.replace(tzinfo=timezone.utc).timestamp()


def run_scheduled_backup(settings: Settings) -> Path | None:
    """Create a verified local backup if the newest one is older than the interval.

    Used by the application's background scheduler. Remote upload is attempted
    when configured; failures are raised so the caller can log them.
    """
    if settings.auto_backup_hours <= 0 or not settings.database_path.exists():
        return None
    age = latest_backup_age_seconds(settings.backup_directory)
    if age is not None and age < settings.auto_backup_hours * 3600:
        return None
    backup_path = create_backup(settings.database_path, settings.backup_directory)
    prune_backups(settings.backup_directory, settings.backup_retention)
    if settings.remote_backup_bucket:
        upload_independent_backup(backup_path, settings)
    return backup_path


def _readonly_connection(path: Path) -> sqlite3.Connection:
    uri = f"file:{quote(str(path.resolve()))}?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=10)
    connection.row_factory = sqlite3.Row
    return connection


def verify_backup(path: Path) -> None:
    if not path.is_file():
        raise FileNotFoundError(f"Backup not found: {path}")
    with closing(_readonly_connection(path)) as connection:
        result = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise RuntimeError(f"Backup integrity check failed: {result}")
        tables = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        missing = REQUIRED_TABLES - tables
        if missing:
            raise RuntimeError("Backup is missing required tracker tables")
        for table, required_columns in REQUIRED_COLUMNS.items():
            columns = {
                row["name"]
                for row in connection.execute(f"PRAGMA table_info({table})")
            }
            missing_columns = required_columns - columns
            if missing_columns:
                raise RuntimeError(
                    f"Backup is missing required {table} columns"
                )


def create_backup(database_path: Path, backup_directory: Path) -> Path:
    database_path = database_path.expanduser().resolve(strict=True)
    backup_directory = backup_directory.expanduser().resolve()
    if backup_directory == database_path:
        raise ValueError("Backup directory cannot be the database file")
    backup_directory.mkdir(mode=0o700, parents=True, exist_ok=True)

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    destination = backup_directory / f"disclosure-{timestamp}.sqlite3"
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".disclosure-backup-", suffix=".partial", dir=backup_directory
    )
    os.close(descriptor)
    temporary_path = Path(temporary_name)
    try:
        with closing(_readonly_connection(database_path)) as source:
            target = sqlite3.connect(temporary_path, timeout=10)
            try:
                source.backup(target)
                target.commit()
            finally:
                target.close()
        verify_backup(temporary_path)
        os.chmod(temporary_path, 0o600)
        os.link(temporary_path, destination)
    finally:
        temporary_path.unlink(missing_ok=True)
    return destination


def upload_independent_backup(backup_path: Path, settings: Settings) -> str | None:
    bucket = settings.remote_backup_bucket
    if bucket is None:
        return None

    verify_backup(backup_path)
    prefix = settings.remote_backup_prefix
    key = f"{prefix}/{backup_path.name}" if prefix else backup_path.name
    try:
        client = boto3.client(
            "s3",
            region_name=settings.remote_backup_region,
            endpoint_url=settings.remote_backup_endpoint_url,
        )
        with backup_path.open("rb") as source:
            size = os.fstat(source.fileno()).st_size
            checksum = hashlib.sha256()
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                checksum.update(chunk)
            source.seek(0)
            client.put_object(
                Bucket=bucket,
                Key=key,
                Body=source,
                ContentLength=size,
                ContentType="application/vnd.sqlite3",
                ChecksumSHA256=base64.b64encode(checksum.digest()).decode("ascii"),
                IfNoneMatch="*",
            )
    except ClientError as exc:
        error_code = exc.response.get("Error", {}).get("Code")
        if not isinstance(error_code, str) or not re.fullmatch(
            r"[A-Za-z0-9._-]{1,64}", error_code
        ):
            error_code = "remote service error"
        raise BackupUploadError(
            f"S3-compatible backup upload failed ({error_code})"
        ) from None
    except (BotoCoreError, OSError) as exc:
        raise BackupUploadError(
            f"S3-compatible backup upload failed ({type(exc).__name__})"
        ) from None
    return f"s3://{bucket}/{key}"


def restore_backup(
    backup_path: Path,
    database_path: Path,
    pre_restore_backup_directory: Path | None = None,
) -> None:
    backup_path = backup_path.expanduser().resolve(strict=True)
    database_path = database_path.expanduser().resolve()
    if backup_path == database_path:
        raise ValueError("Backup and database paths must be different")
    verify_backup(backup_path)
    database_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".disclosure-restore-", suffix=".sqlite3", dir=database_path.parent
    )
    os.close(descriptor)
    temporary_path = Path(temporary_name)
    try:
        with closing(_readonly_connection(backup_path)) as source:
            target = sqlite3.connect(temporary_path, timeout=10)
            try:
                source.backup(target)
                target.commit()
            finally:
                target.close()
        verify_backup(temporary_path)
        os.chmod(temporary_path, 0o600)

        if database_path.exists():
            pre_restore_directory = (
                pre_restore_backup_directory
                if pre_restore_backup_directory is not None
                else database_path.parent / "backups"
            )
            create_backup(database_path, pre_restore_directory)
            with closing(sqlite3.connect(database_path, timeout=10)) as current:
                checkpoint = current.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                if checkpoint is None or checkpoint[0] != 0:
                    raise RuntimeError("Database checkpoint is busy; stop the application and retry")
            Path(f"{database_path}-wal").unlink(missing_ok=True)
            Path(f"{database_path}-shm").unlink(missing_ok=True)
        os.replace(temporary_path, database_path)
    finally:
        temporary_path.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create, validate, or restore DISCLOSURE SQLite backups.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("create", help="Create a timestamped SQLite backup")
    commands.add_parser("list", help="List local backups, newest first")
    prune_parser = commands.add_parser("prune", help="Delete old local backups beyond the retention count")
    prune_parser.add_argument("--keep", type=int, default=None, help="Backups to keep (default: GOAL_TRACKER_BACKUP_RETENTION)")
    verify_parser = commands.add_parser("verify", help="Check a backup's integrity")
    verify_parser.add_argument("backup", type=Path)
    restore_parser = commands.add_parser("restore", help="Restore a backup while the app is stopped")
    restore_parser.add_argument("backup", type=Path)
    restore_parser.add_argument("--confirm", action="store_true", help="Confirm replacing the configured database")
    args = parser.parse_args(argv)

    try:
        settings = load_settings(validate=False)
        if args.command == "create":
            backup_path = create_backup(
                settings.database_path, settings.backup_directory
            )
            print(backup_path)
            if settings.remote_backup_bucket:
                try:
                    remote_path = upload_independent_backup(backup_path, settings)
                except BackupUploadError as exc:
                    print(
                        f"{exc}; verified local backup retained at {backup_path}",
                        file=sys.stderr,
                    )
                    return 1
                print(f"Independent backup uploaded to {remote_path}")
        elif args.command == "list":
            backups = list_backups(settings.backup_directory)
            if not backups:
                print(f"No backups in {settings.backup_directory}")
            for path in backups:
                print(f"{path}  {path.stat().st_size / 1024:.1f} KiB")
        elif args.command == "prune":
            keep = settings.backup_retention if args.keep is None else args.keep
            removed = prune_backups(settings.backup_directory, keep)
            print(f"Removed {len(removed)} old backup(s); kept up to {keep}.")
        elif args.command == "verify":
            verify_backup(args.backup)
            print("Backup integrity verified.")
        elif args.command == "restore":
            if not args.confirm:
                parser.error("restore requires --confirm because it replaces the configured database")
            restore_backup(
                args.backup,
                settings.database_path,
                settings.backup_directory,
            )
            print("Database restored. Restart the application.")
    except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
        print(f"Backup operation failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
