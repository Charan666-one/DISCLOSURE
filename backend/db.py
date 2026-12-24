"""Database access, schema migrations and integrity rules.

Everything that touches SQLite directly lives here so the API modules can share
one definition of a node row, one event log writer and one set of hierarchy and
dependency rules.

Two relationships are kept strictly apart:

* **Hierarchy** (``nodes.parent_id``): what a block is part of.
* **Dependencies** (``dependencies`` table): what must happen first.
  ``A depends_on B`` and ``B blocks A`` both mean "A needs B finished first".
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from backend.config import load_settings

SCHEMA_VERSION = 2
STATUSES = ("not_started", "in_progress", "blocked", "completed", "paused", "cancelled")
OPEN_STATUSES = {"not_started", "in_progress", "blocked", "paused"}
JOURNAL_KINDS = ("accomplished", "decision", "problem", "solution", "next_step", "observation", "note")

NODE_COLUMNS = (
    "id", "title", "description", "node_type", "parent_id", "position", "status",
    "progress_override", "priority", "start_date", "due_date", "tags", "notes",
    "attachments", "metadata", "canvas_x", "canvas_y", "created_at", "updated_at",
    "estimate_hours", "actual_hours", "completed_at",
)
NODE_DEFAULTS: dict[str, Any] = {
    "description": "", "node_type": "task", "status": "not_started", "progress_override": None,
    "priority": 3, "start_date": None, "due_date": None, "tags": "[]", "notes": "",
    "attachments": "[]", "metadata": "{}", "canvas_x": None, "canvas_y": None,
    "estimate_hours": None, "actual_hours": None, "completed_at": None,
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def db_path() -> Path:
    return load_settings().database_path


def connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(descriptor)
    connection = sqlite3.connect(path, timeout=10, factory=ClosingConnection)
    os.chmod(path, 0o600)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    # WAL + NORMAL is durable across application crashes and much faster for
    # the many small transactions this app performs.
    connection.execute("PRAGMA synchronous = NORMAL")
    connection.execute("PRAGMA busy_timeout = 10000")
    return connection


BASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL CHECK(length(trim(title)) > 0),
    description TEXT NOT NULL DEFAULT '',
    node_type TEXT NOT NULL DEFAULT 'goal',
    parent_id TEXT REFERENCES nodes(id) ON DELETE CASCADE,
    position INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'not_started'
        CHECK(status IN ('not_started','in_progress','blocked','completed','paused','cancelled')),
    progress_override REAL
        CHECK(progress_override IS NULL OR (progress_override >= 0 AND progress_override <= 100)),
    priority INTEGER NOT NULL DEFAULT 3 CHECK(priority BETWEEN 1 AND 5),
    start_date TEXT,
    due_date TEXT,
    tags TEXT NOT NULL DEFAULT '[]',
    notes TEXT NOT NULL DEFAULT '',
    attachments TEXT NOT NULL DEFAULT '[]',
    metadata TEXT NOT NULL DEFAULT '{}',
    canvas_x REAL,
    canvas_y REAL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_nodes_parent_position ON nodes(parent_id, position);
CREATE TABLE IF NOT EXISTS dependencies (
    source_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    target_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK(kind IN ('depends_on','blocks','related')),
    created_at TEXT NOT NULL,
    PRIMARY KEY(source_id, target_id, kind),
    CHECK(source_id <> target_id)
);
CREATE INDEX IF NOT EXISTS idx_dependencies_target ON dependencies(target_id, kind);
CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    node_id TEXT REFERENCES nodes(id) ON DELETE SET NULL,
    node_title TEXT NOT NULL,
    event_type TEXT NOT NULL,
    from_value TEXT,
    to_value TEXT,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_node_created ON events(node_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_created ON events(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_type_created ON events(event_type, created_at DESC);
CREATE TABLE IF NOT EXISTS auth_sessions (
    token_hash TEXT PRIMARY KEY,
    csrf_hash TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_auth_sessions_expiry ON auth_sessions(expires_at);
CREATE TABLE IF NOT EXISTS login_attempts (
    client_key_hash TEXT PRIMARY KEY,
    failures INTEGER NOT NULL,
    window_started_at INTEGER NOT NULL,
    blocked_until INTEGER
);
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
-- V2: project journal, daily plan references and weekly objectives.
CREATE TABLE IF NOT EXISTS journal_entries (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    node_id TEXT REFERENCES nodes(id) ON DELETE SET NULL,
    kind TEXT NOT NULL DEFAULT 'note'
        CHECK(kind IN ('accomplished','decision','problem','solution','next_step','observation','note')),
    body TEXT NOT NULL CHECK(length(trim(body)) > 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_journal_project_created ON journal_entries(project_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_journal_node ON journal_entries(node_id);
CREATE TABLE IF NOT EXISTS plan_items (
    id TEXT PRIMARY KEY,
    node_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    plan_date TEXT NOT NULL,
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE(node_id, plan_date)
);
CREATE INDEX IF NOT EXISTS idx_plan_items_date ON plan_items(plan_date, position);
CREATE TABLE IF NOT EXISTS weekly_goals (
    id TEXT PRIMARY KEY,
    week_start TEXT NOT NULL,
    title TEXT NOT NULL CHECK(length(trim(title)) > 0),
    done INTEGER NOT NULL DEFAULT 0 CHECK(done IN (0, 1)),
    position INTEGER NOT NULL DEFAULT 0,
    project_id TEXT REFERENCES nodes(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_weekly_goals_week ON weekly_goals(week_start, position);
-- Universal quick capture: every entry exactly as typed, saved before anything interprets it.
-- Rows are never removed by the app; deleting one sets deleted_at.
CREATE TABLE IF NOT EXISTS captures (
    id TEXT PRIMARY KEY,
    original_text TEXT NOT NULL CHECK(length(trim(original_text)) > 0),
    text TEXT NOT NULL CHECK(length(trim(text)) > 0),
    kind TEXT NOT NULL CHECK(kind IN ('task','idea','completed','blocker','note')),
    kind_source TEXT NOT NULL DEFAULT 'rules' CHECK(kind_source IN ('user','rules','ai')),
    state TEXT NOT NULL DEFAULT 'inbox' CHECK(state IN ('inbox','processed','archived')),
    ai_state TEXT NOT NULL DEFAULT 'none' CHECK(ai_state IN ('none','done','failed')),
    ai_note TEXT NOT NULL DEFAULT '',
    proposal TEXT NOT NULL DEFAULT '{}',
    context_project_id TEXT,
    project_id TEXT REFERENCES nodes(id) ON DELETE SET NULL,
    node_id TEXT REFERENCES nodes(id) ON DELETE SET NULL,
    journal_id TEXT REFERENCES journal_entries(id) ON DELETE SET NULL,
    action TEXT,
    action_data TEXT NOT NULL DEFAULT '{}',
    captured_day TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    processed_at TEXT,
    deleted_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_captures_state ON captures(state, captured_at DESC);
CREATE INDEX IF NOT EXISTS idx_captures_time ON captures(captured_at DESC);
CREATE INDEX IF NOT EXISTS idx_captures_node ON captures(node_id);
"""

# Columns added after the first release. ALTER TABLE ... ADD COLUMN keeps every
# existing row; the CHECK constraints apply to new values.
ADDED_NODE_COLUMNS = {
    "canvas_x": "REAL",
    "canvas_y": "REAL",
    "estimate_hours": "REAL CHECK(estimate_hours IS NULL OR (estimate_hours >= 0 AND estimate_hours <= 100000))",
    "actual_hours": "REAL CHECK(actual_hours IS NULL OR (actual_hours >= 0 AND actual_hours <= 100000))",
    "completed_at": "TEXT",
}


def initialize_database() -> None:
    """Create the schema and migrate older databases in place (never drops data)."""
    with connect() as connection:
        connection.executescript(f"BEGIN IMMEDIATE;\n{BASE_SCHEMA}\nCOMMIT;")
        connection.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(nodes)").fetchall()}
        for column, definition in ADDED_NODE_COLUMNS.items():
            if column not in columns:
                connection.execute(f"ALTER TABLE nodes ADD COLUMN {column} {definition}")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version < 2 and "status" in columns:
            # Completion time for blocks completed before V2: the latest
            # status change to "completed", else the last update.
            connection.execute(
                """UPDATE nodes SET completed_at = COALESCE(
                       (SELECT MAX(created_at) FROM events
                        WHERE events.node_id = nodes.id AND event_type = 'status.changed'
                          AND to_value = '"completed"'),
                       updated_at)
                   WHERE status = 'completed' AND completed_at IS NULL"""
            )
        connection.execute("CREATE INDEX IF NOT EXISTS idx_nodes_completed ON nodes(completed_at)")
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        connection.execute("COMMIT")


# ---------------------------------------------------------------- node rows
def insert_node(connection: sqlite3.Connection, **values: Any) -> str:
    """Insert one node row; unspecified columns take their defaults."""
    now = utc_now()
    row = {**NODE_DEFAULTS, "created_at": now, "updated_at": now, **values}
    row.setdefault("id", str(uuid.uuid4()))
    for field in ("tags", "attachments", "metadata"):
        if not isinstance(row[field], str):
            row[field] = encode(row[field])
    if row["status"] == "completed" and not row.get("completed_at"):
        row["completed_at"] = row["updated_at"]
    if row.get("position") is None:
        row["position"] = next_position(connection, row["parent_id"])
    missing = {"id", "title", "parent_id"} - row.keys()
    if missing:
        raise ValueError(f"insert_node needs {sorted(missing)}")
    connection.execute(
        f"INSERT INTO nodes ({','.join(NODE_COLUMNS)}) VALUES ({','.join('?' for _ in NODE_COLUMNS)})",
        tuple(row[column] for column in NODE_COLUMNS),
    )
    return row["id"]


def next_position(connection: sqlite3.Connection, parent_id: str | None) -> int:
    return connection.execute(
        "SELECT COALESCE(MAX(position), -1) + 1 FROM nodes WHERE parent_id IS ?", (parent_id,)
    ).fetchone()[0]


def status_side_effects(new_status: str, old_status: str | None, now: str) -> dict[str, Any]:
    """Extra columns to write when a status changes (completion timestamp)."""
    if new_status == old_status:
        return {}
    if new_status == "completed":
        return {"completed_at": now}
    if old_status == "completed":
        return {"completed_at": None}
    return {}


def record_event(
    connection: sqlite3.Connection,
    node_id: str | None,
    node_title: str,
    event_type: str,
    from_value: Any = None,
    to_value: Any = None,
    note: str = "",
) -> None:
    connection.execute(
        """INSERT INTO events
           (id,node_id,node_title,event_type,from_value,to_value,note,created_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (
            str(uuid.uuid4()),
            node_id,
            node_title,
            event_type,
            None if from_value is None else encode(from_value),
            None if to_value is None else encode(to_value),
            note,
            utc_now(),
        ),
    )


def get_node(connection: sqlite3.Connection, node_id: str) -> sqlite3.Row:
    row = connection.execute("SELECT * FROM nodes WHERE id = ?", (node_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Node not found")
    return row


def ancestors(connection: sqlite3.Connection, node_id: str | None) -> list[str]:
    """IDs from ``node_id`` up to its project root (inclusive, nearest first)."""
    result: list[str] = []
    seen: set[str] = set()
    current = node_id
    while current is not None and current not in seen:
        seen.add(current)
        result.append(current)
        row = connection.execute("SELECT parent_id FROM nodes WHERE id = ?", (current,)).fetchone()
        current = None if row is None else row["parent_id"]
    return result


def is_descendant(connection: sqlite3.Connection, candidate_id: str, node_id: str) -> bool:
    """True when ``candidate_id`` is ``node_id`` or lies anywhere beneath it."""
    return node_id in ancestors(connection, candidate_id)


def project_root(connection: sqlite3.Connection, node_id: str) -> str:
    chain = ancestors(connection, node_id)
    return chain[-1] if chain else node_id


# ------------------------------------------------------- dependency integrity
def prerequisite_graph(connection: sqlite3.Connection) -> dict[str, set[str]]:
    """needs[A] = the blocks A waits for (from depends_on and blocks edges)."""
    needs: dict[str, set[str]] = {}
    for row in connection.execute(
        "SELECT source_id, target_id, kind FROM dependencies WHERE kind IN ('depends_on','blocks')"
    ):
        if row["kind"] == "depends_on":
            needs.setdefault(row["source_id"], set()).add(row["target_id"])
        else:  # source blocks target: target needs source
            needs.setdefault(row["target_id"], set()).add(row["source_id"])
    return needs


def reaches(needs: dict[str, set[str]], start: str, sought: str) -> bool:
    pending, visited = [start], set()
    while pending:
        current = pending.pop()
        if current == sought:
            return True
        if current in visited:
            continue
        visited.add(current)
        pending.extend(needs.get(current, ()))
    return False


def prerequisite_pair(source_id: str, target_id: str, kind: str) -> tuple[str, str] | None:
    """(needer, needed) for an ordering edge, or None for a plain 'related' link."""
    if kind == "depends_on":
        return source_id, target_id
    if kind == "blocks":
        return target_id, source_id
    return None


def check_dependency(connection: sqlite3.Connection, source_id: str, target_id: str, kind: str,
                     needs: dict[str, set[str]] | None = None) -> None:
    """Raise HTTP 409 when an edge would be self-referential, cyclic or hierarchical."""
    if source_id == target_id:
        raise HTTPException(status_code=409, detail="A node cannot relate to itself")
    pair = prerequisite_pair(source_id, target_id, kind)
    if pair is None:
        return
    needer, needed = pair
    if is_descendant(connection, needer, needed) or is_descendant(connection, needed, needer):
        raise HTTPException(
            status_code=409,
            detail="A block cannot depend on its own parent or child; the hierarchy already relates them",
        )
    graph = prerequisite_graph(connection) if needs is None else needs
    if reaches(graph, needed, needer):
        raise HTTPException(status_code=409, detail="Dependency would create a cycle")


def check_move_keeps_dependencies(connection: sqlite3.Connection, node_id: str, new_parent_id: str | None) -> None:
    """Moving a subtree must not put a prerequisite pair into an ancestor/descendant line."""
    if new_parent_id is None:
        return
    subtree = set(subtree_ids(connection, node_id))
    new_ancestors = set(ancestors(connection, new_parent_id))
    for row in connection.execute(
        "SELECT source_id, target_id FROM dependencies WHERE kind IN ('depends_on','blocks')"
    ):
        ends = {row["source_id"], row["target_id"]}
        if ends & subtree and ends & new_ancestors:
            raise HTTPException(
                status_code=409,
                detail="This move would put a block under one of its own prerequisites; remove that dependency first",
            )


def subtree_ids(connection: sqlite3.Connection, node_id: str) -> list[str]:
    rows = connection.execute(
        """WITH RECURSIVE subtree(id) AS (
               SELECT ? UNION
               SELECT nodes.id FROM nodes JOIN subtree ON nodes.parent_id = subtree.id)
           SELECT id FROM subtree""",
        (node_id,),
    ).fetchall()
    return [row["id"] for row in rows]


# ---------------------------------------------------------------- inbox
INBOX_TYPE = "inbox"


def ensure_inbox(connection: sqlite3.Connection) -> str:
    """The single Inbox root for captured, not-yet-organised blocks (created on first use)."""
    row = connection.execute(
        "SELECT id FROM nodes WHERE parent_id IS NULL AND node_type = ? ORDER BY created_at LIMIT 1",
        (INBOX_TYPE,),
    ).fetchone()
    if row is not None:
        return row["id"]
    inbox_id = insert_node(
        connection, title="Inbox", node_type=INBOX_TYPE, parent_id=None,
        description="Captured ideas and tasks waiting to be organised into a project.",
    )
    record_event(connection, inbox_id, "Inbox", "node.created", to_value={"title": "Inbox", "node_type": INBOX_TYPE})
    return inbox_id
