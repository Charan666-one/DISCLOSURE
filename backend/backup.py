from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from backend.config import load_settings


REQUIRED_TABLES = {"nodes", "dependencies", "events"}
REQUIRED_COLUMNS = {
    "nodes": {"id", "title", "parent_id", "position", "created_at", "updated_at"},
    "dependencies": {"source_id", "target_id", "kind", "created_at"},
    "events": {"id", "node_id", "node_title", "event_type", "created_at"},
}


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
    verify_parser = commands.add_parser("verify", help="Check a backup's integrity")
    verify_parser.add_argument("backup", type=Path)
    restore_parser = commands.add_parser("restore", help="Restore a backup while the app is stopped")
    restore_parser.add_argument("backup", type=Path)
    restore_parser.add_argument("--confirm", action="store_true", help="Confirm replacing the configured database")
    args = parser.parse_args(argv)
    settings = load_settings(validate=False)

    try:
        if args.command == "create":
            print(create_backup(settings.database_path, settings.backup_directory))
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
