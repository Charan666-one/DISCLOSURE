"""Execution features that never call an AI model.

* Dependency detail for the control panel (prerequisites, dependents, waiting).
* Project resume: where you left off and the suggested next action.
* Project journal: decisions, problems, solutions, next steps, observations.
* Daily plan and weekly objectives that *reference* existing blocks.
* Manual quick capture into a project or the Inbox.

All endpoints sit under /api, so the app's auth and CSRF middleware covers them.
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.db import (
    JOURNAL_KINDS,
    NODE_COLUMNS,
    OPEN_STATUSES,
    check_dependency,
    connect,
    ensure_inbox,
    get_node,
    insert_node,
    prerequisite_graph,
    project_root,
    record_event,
    utc_now,
)
from backend.tree import NodeTree, json_value

router = APIRouter(prefix="/api")
DONE_STATUSES = {"completed", "cancelled"}
JournalKind = Literal["accomplished", "decision", "problem", "solution", "next_step", "observation", "note"]
assert set(JournalKind.__args__) == set(JOURNAL_KINDS)  # type: ignore[attr-defined]


# ---------------------------------------------------------------- helpers
def resolve_day(value: str | None, tz_offset: int) -> tuple[date, timedelta]:
    """The user's local date (from the browser) and their UTC offset."""
    offset = timedelta(minutes=tz_offset)
    try:
        current = date.fromisoformat(value) if value else (datetime.now(timezone.utc) - offset).date()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Dates must use the YYYY-MM-DD format") from exc
    return current, offset


def local_day(timestamp: str | None, offset: timedelta) -> date | None:
    if not timestamp:
        return None
    try:
        return (datetime.fromisoformat(timestamp) - offset).date()
    except ValueError:
        return None


def parse_day(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def task_item(tree: NodeTree, row: sqlite3.Row, **extra: Any) -> dict[str, Any]:
    """The compact block summary used by every list (radar, plan, resume)."""
    project_id = tree.project_of(row["id"])
    return {
        "id": row["id"],
        "title": row["title"],
        "node_type": row["node_type"],
        "status": row["status"],
        "priority": row["priority"],
        "due_date": row["due_date"],
        "estimate_hours": row["estimate_hours"],
        "progress": tree.progress(row["id"]),
        "project_id": project_id,
        "project_title": tree.rows[project_id]["title"],
        "path": " / ".join(tree.path(row["id"])[1:-1]),
        **extra,
    }


def waiting_on(tree: NodeTree, needs: dict[str, set[str]], node_id: str) -> list[str]:
    """Unfinished prerequisites of a block."""
    return [
        other for other in needs.get(node_id, ())
        if other in tree.rows and tree.rows[other]["status"] not in DONE_STATUSES
    ]


def ordered_subtree(tree: NodeTree, node_id: str) -> list[str]:
    """Depth-first IDs in the order the tree shows them."""
    result: list[str] = []
    stack = [node_id]
    while stack:
        current = stack.pop()
        result.append(current)
        stack.extend(reversed([child["id"] for child in tree.children.get(current, [])]))
    return result


def is_leaf(tree: NodeTree, node_id: str) -> bool:
    return not any(child["status"] != "cancelled" for child in tree.children.get(node_id, []))


def next_actions(tree: NodeTree, needs: dict[str, set[str]], root_id: str | None,
                 today: date, limit: int = 5) -> list[dict[str, Any]]:
    """Rank open, actionable leaf blocks: what to work on next, without an AI call.

    Order: already in progress, then overdue, then nearest deadline, then
    priority, then the order the plan lists them in.
    """
    roots = [root_id] if root_id else [row["id"] for row in tree.children.get(None, [])]
    order = [node for root in roots for node in ordered_subtree(tree, root)]
    candidates = []
    for index, node_id in enumerate(order):
        row = tree.rows[node_id]
        if row["status"] not in {"not_started", "in_progress"} or row["parent_id"] is None:
            continue
        if not is_leaf(tree, node_id) or waiting_on(tree, needs, node_id):
            continue
        if _inside_finished_branch(tree, node_id):
            continue
        due = parse_day(row["due_date"])
        if row["status"] == "in_progress":
            reason = "Already in progress"
        elif due and due < today:
            reason = f"Overdue since {due.isoformat()}"
        elif due and due <= today + timedelta(days=7):
            reason = "Due today" if due == today else f"Due {due.isoformat()}"
        elif row["priority"] >= 4:
            reason = "High priority"
        else:
            reason = "Next in plan order"
        key = (
            0 if row["status"] == "in_progress" else 1,
            0 if due and due < today else 1,
            due.isoformat() if due else "9999-12-31",
            -row["priority"],
            index,
        )
        candidates.append((key, task_item(tree, row, reason=reason)))
    candidates.sort(key=lambda pair: pair[0])
    return [item for _, item in candidates[:limit]]


def _inside_finished_branch(tree: NodeTree, node_id: str) -> bool:
    current = tree.rows[node_id]["parent_id"]
    while current is not None and current in tree.rows:
        if tree.rows[current]["status"] in DONE_STATUSES | {"paused"}:
            return True
        current = tree.rows[current]["parent_id"]
    return False


def event_item(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "kind": "event",
        "node_id": row["node_id"],
        "node_title": row["node_title"],
        "event_type": row["event_type"],
        "from_value": None if row["event_type"] == "node.deleted" else json_value(row["from_value"]),
        "to_value": json_value(row["to_value"]),
        "note": row["note"],
        "created_at": row["created_at"],
    }


def journal_item(row: sqlite3.Row, tree: NodeTree | None = None) -> dict[str, Any]:
    node_id = row["node_id"]
    return {
        "id": row["id"],
        "project_id": row["project_id"],
        "node_id": node_id,
        "node_title": tree.rows[node_id]["title"] if tree and node_id in tree.rows else None,
        "kind": row["kind"],
        "body": row["body"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def require_project(connection: sqlite3.Connection, project_id: str) -> sqlite3.Row:
    row = get_node(connection, project_id)
    if row["parent_id"] is not None:
        raise HTTPException(status_code=422, detail="That block is not a project")
    return row


# ---------------------------------------------------------- deletion
def subtree_snapshot(connection: sqlite3.Connection, node_id: str) -> dict[str, Any]:
    tree = NodeTree.load(connection)
    ids = tree.subtree_ids(node_id)  # pre-order: parents precede children
    placeholders = ",".join("?" for _ in ids)
    dependencies = [
        dict(row)
        for row in connection.execute(
            f"""SELECT source_id, target_id, kind, created_at FROM dependencies
                WHERE source_id IN ({placeholders}) OR target_id IN ({placeholders})""",
            (*ids, *ids),
        )
    ]
    events = {
        row["id"]: row["node_id"]
        for row in connection.execute(
            f"SELECT id, node_id FROM events WHERE node_id IN ({placeholders})", ids
        )
    }
    journal = [
        dict(row)
        for row in connection.execute(
            f"SELECT * FROM journal_entries WHERE project_id IN ({placeholders})", ids
        )
    ]
    journal_links = {
        row["id"]: row["node_id"]
        for row in connection.execute(
            f"SELECT id, node_id FROM journal_entries WHERE node_id IN ({placeholders})", ids
        )
    }
    plan_items = [
        dict(row)
        for row in connection.execute(f"SELECT * FROM plan_items WHERE node_id IN ({placeholders})", ids)
    ]
    capture_links = [
        dict(row)
        for row in connection.execute(
            f"""SELECT id, node_id, project_id FROM captures
                WHERE node_id IN ({placeholders}) OR project_id IN ({placeholders})""",
            (*ids, *ids),
        )
    ]
    return {
        "nodes": [{column: tree.rows[item][column] for column in NODE_COLUMNS} for item in ids],
        "dependencies": dependencies,
        "events": events,
        "journal": journal,          # entries of a deleted project (removed with it)
        "journal_links": journal_links,  # entries elsewhere that pointed at a deleted block
        "plan_items": plan_items,
        "capture_links": capture_links,
    }


def delete_subtree(connection: sqlite3.Connection, node_id: str) -> None:
    """Move a block and everything under it to Recently deleted (restorable for 30 days)."""
    node = get_node(connection, node_id)
    snapshot = subtree_snapshot(connection, node_id)
    record_event(
        connection,
        node_id,
        node["title"],
        "node.deleted",
        from_value=snapshot,
        to_value={"subtree_root": node_id, "node_count": len(snapshot["nodes"])},
    )
    connection.execute("DELETE FROM nodes WHERE id = ?", (node_id,))


# ---------------------------------------------------------- dependencies
@router.get("/nodes/{node_id}/dependencies")
def dependency_detail(node_id: str) -> dict[str, Any]:
    """Prerequisites, dependents and related blocks, with whether this block is waiting."""
    with connect() as connection:
        get_node(connection, node_id)
        tree = NodeTree.load(connection)
        rows = connection.execute(
            "SELECT source_id, target_id, kind, created_at FROM dependencies WHERE source_id = ? OR target_id = ?",
            (node_id, node_id),
        ).fetchall()
    prerequisites, dependents, related = [], [], []
    for row in rows:
        source, target, kind = row["source_id"], row["target_id"], row["kind"]
        other = target if source == node_id else source
        if other not in tree.rows:
            continue
        link = {"source_id": source, "target_id": target, "kind": kind, "created_at": row["created_at"]}
        item = task_item(tree, tree.rows[other], link=link)
        if kind == "related":
            related.append(item)
        elif (kind == "depends_on" and source == node_id) or (kind == "blocks" and target == node_id):
            prerequisites.append(item)
        else:
            dependents.append(item)
    unfinished = [item for item in prerequisites if item["status"] not in DONE_STATUSES]
    status = tree.rows[node_id]["status"]
    return {
        "node_id": node_id,
        "prerequisites": prerequisites,
        "dependents": dependents,
        "related": related,
        "waiting": bool(unfinished) and status not in DONE_STATUSES,
        "waiting_on": [item["id"] for item in unfinished],
        "blocked": status == "blocked",
    }


@router.get("/dependencies")
def all_dependencies() -> list[dict[str, Any]]:
    """Every dependency edge (for drawing the dependency overlay)."""
    with connect() as connection:
        return [
            dict(row) for row in connection.execute(
                "SELECT source_id, target_id, kind, created_at FROM dependencies ORDER BY created_at"
            )
        ]


# ---------------------------------------------------------------- activity
@router.get("/nodes/{node_id}/activity")
def node_activity(node_id: str, include_children: bool = False,
                  limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
    """History events and journal entries for a block, newest first."""
    with connect() as connection:
        get_node(connection, node_id)
        tree = NodeTree.load(connection)
        ids = tree.subtree_ids(node_id) if include_children else [node_id]
        placeholders = ",".join("?" for _ in ids)
        events = [event_item(row) for row in connection.execute(
            f"SELECT * FROM events WHERE node_id IN ({placeholders}) ORDER BY created_at DESC, id DESC LIMIT ?",
            (*ids, limit),
        )]
        is_project = tree.rows[node_id]["parent_id"] is None
        journal_sql = (
            "SELECT * FROM journal_entries WHERE project_id = ? ORDER BY created_at DESC LIMIT ?"
            if is_project and include_children
            else f"SELECT * FROM journal_entries WHERE node_id IN ({placeholders}) ORDER BY created_at DESC LIMIT ?"
        )
        params = (node_id, limit) if is_project and include_children else (*ids, limit)
        journal = [{**journal_item(row, tree), "kind": "journal", "journal_kind": row["kind"]}
                   for row in connection.execute(journal_sql, params)]
    items = sorted(events + journal, key=lambda item: item["created_at"], reverse=True)[:limit]
    node = tree.rows[node_id]
    return {
        "node_id": node_id,
        "created_at": node["created_at"],
        "completed_at": node["completed_at"],
        "items": items,
    }


# ------------------------------------------------------------------ resume
@router.get("/projects/{project_id}/resume")
def project_resume(project_id: str, today: str | None = Query(default=None, max_length=10),
                   tz_offset: int = Query(default=0, ge=-840, le=840)) -> dict[str, Any]:
    """Everything needed to pick a project back up: no AI involved."""
    current, _ = resolve_day(today, tz_offset)
    with connect() as connection:
        require_project(connection, project_id)
        tree = NodeTree.load(connection, "leaves")
        needs = prerequisite_graph(connection)
        ids = ordered_subtree(tree, project_id)
        placeholders = ",".join("?" for _ in ids)
        last_event = connection.execute(
            f"SELECT * FROM events WHERE node_id IN ({placeholders}) ORDER BY created_at DESC, id DESC LIMIT 1",
            ids,
        ).fetchone()
        last_task_row = connection.execute(
            f"""SELECT node_id FROM events WHERE node_id IN ({placeholders}) AND node_id <> ?
                AND event_type NOT IN ('map.position.changed','node.reordered')
                ORDER BY created_at DESC, id DESC LIMIT 40""",
            (*ids, project_id),
        ).fetchall()
        last_entry = connection.execute(
            "SELECT * FROM journal_entries WHERE project_id = ? ORDER BY created_at DESC LIMIT 1", (project_id,)
        ).fetchone()
    last_active = None
    for row in last_task_row:
        node = tree.rows.get(row["node_id"])
        if node is not None:
            last_active = task_item(tree, node)
            break
    phases = [child for child in tree.children.get(project_id, []) if child["status"] != "cancelled"]
    current_phase = next((child for child in phases if child["status"] not in DONE_STATUSES), None)
    blockers = []
    for node_id in ids[1:]:
        row = tree.rows[node_id]
        if row["status"] in DONE_STATUSES:
            continue
        if row["status"] == "blocked":
            blockers.append(task_item(tree, row, reason="Marked blocked"))
        elif row["status"] in OPEN_STATUSES and (pending := waiting_on(tree, needs, node_id)):
            names = ", ".join(tree.rows[other]["title"] for other in pending[:2])
            blockers.append(task_item(tree, row, reason=f"Waiting for {names}"))
    overdue = [
        task_item(tree, tree.rows[node_id]) for node_id in ids[1:]
        if tree.rows[node_id]["status"] in OPEN_STATUSES
        and (due := parse_day(tree.rows[node_id]["due_date"])) and due < current
    ]
    done, total = tree.work_items(project_id)
    suggestions = next_actions(tree, needs, project_id, current, limit=3)
    return {
        "project_id": project_id,
        "title": tree.rows[project_id]["title"],
        "progress": tree.progress(project_id),
        "work_items": {"done": done, "total": total},
        "last_activity": event_item(last_event) if last_event else None,
        "last_active_task": last_active,
        "current_phase": task_item(tree, current_phase) if current_phase else None,
        "blockers": blockers[:10],
        "blocker_count": len(blockers),
        "overdue_count": len(overdue),
        "next_action": suggestions[0] if suggestions else None,
        "next_actions": suggestions,
        "last_journal": journal_item(last_entry, tree) if last_entry else None,
    }


@router.get("/next-actions")
def global_next_actions(today: str | None = Query(default=None, max_length=10),
                        tz_offset: int = Query(default=0, ge=-840, le=840),
                        project_id: str | None = None,
                        limit: int = Query(default=5, ge=1, le=20)) -> list[dict[str, Any]]:
    current, _ = resolve_day(today, tz_offset)
    with connect() as connection:
        if project_id:
            require_project(connection, project_id)
        tree = NodeTree.load(connection, "leaves")
        needs = prerequisite_graph(connection)
    return next_actions(tree, needs, project_id, current, limit)


# ----------------------------------------------------------------- journal
class JournalCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str | None = Field(default=None, max_length=200)
    node_id: str | None = Field(default=None, max_length=200)
    kind: JournalKind = "note"
    body: str = Field(min_length=1, max_length=20000)

    @field_validator("body")
    @classmethod
    def body_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Write something first")
        return value.strip()


class JournalUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: JournalKind | None = None
    body: str | None = Field(default=None, min_length=1, max_length=20000)
    node_id: str | None = Field(default=None, max_length=200)

    @field_validator("body")
    @classmethod
    def body_not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("Write something first")
        return value.strip() if value else value


@router.get("/projects/{project_id}/journal")
def list_journal(project_id: str, node_id: str | None = None, kind: JournalKind | None = None,
                 limit: int = Query(default=200, ge=1, le=1000)) -> list[dict[str, Any]]:
    with connect() as connection:
        require_project(connection, project_id)
        tree = NodeTree.load(connection)
        clauses, params = ["project_id = ?"], [project_id]
        if node_id:
            clauses.append("node_id = ?")
            params.append(node_id)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        rows = connection.execute(
            f"SELECT * FROM journal_entries WHERE {' AND '.join(clauses)} ORDER BY created_at DESC, id DESC LIMIT ?",
            (*params, limit),
        ).fetchall()
    return [journal_item(row, tree) for row in rows]


@router.get("/journal")
def recent_journal(limit: int = Query(default=50, ge=1, le=500)) -> list[dict[str, Any]]:
    """Latest entries across every project (Journal view)."""
    with connect() as connection:
        tree = NodeTree.load(connection)
        rows = connection.execute(
            "SELECT * FROM journal_entries ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [
        {**journal_item(row, tree), "project_title": tree.rows[row["project_id"]]["title"]}
        for row in rows if row["project_id"] in tree.rows
    ]


@router.post("/journal", status_code=201)
def create_journal(payload: JournalCreate) -> dict[str, Any]:
    if not payload.project_id and not payload.node_id:
        raise HTTPException(status_code=422, detail="Choose a project or a block for this entry")
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if payload.node_id:
            get_node(connection, payload.node_id)
            project_id = project_root(connection, payload.node_id)
            if payload.project_id and payload.project_id != project_id:
                raise HTTPException(status_code=422, detail="That block belongs to a different project")
        else:
            project_id = require_project(connection, payload.project_id)["id"]
        entry_id = str(uuid.uuid4())
        now = utc_now()
        connection.execute(
            """INSERT INTO journal_entries (id, project_id, node_id, kind, body, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?)""",
            (entry_id, project_id, payload.node_id, payload.kind, payload.body, now, now),
        )
        row = connection.execute("SELECT * FROM journal_entries WHERE id = ?", (entry_id,)).fetchone()
        return journal_item(row, NodeTree.load(connection))


def _get_entry(connection: sqlite3.Connection, entry_id: str) -> sqlite3.Row:
    row = connection.execute("SELECT * FROM journal_entries WHERE id = ?", (entry_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Journal entry not found")
    return row


@router.patch("/journal/{entry_id}")
def update_journal(entry_id: str, payload: JournalUpdate) -> dict[str, Any]:
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=400, detail="No fields provided")
    for field in ("kind", "body"):
        if field in changes and changes[field] is None:
            raise HTTPException(status_code=422, detail=f"{field} cannot be empty")
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        entry = _get_entry(connection, entry_id)
        if changes.get("node_id"):
            get_node(connection, changes["node_id"])
            if project_root(connection, changes["node_id"]) != entry["project_id"]:
                raise HTTPException(status_code=422, detail="That block belongs to a different project")
        changes["updated_at"] = utc_now()
        connection.execute(
            f"UPDATE journal_entries SET {', '.join(f'{field} = ?' for field in changes)} WHERE id = ?",
            (*changes.values(), entry_id),
        )
        return journal_item(_get_entry(connection, entry_id), NodeTree.load(connection))


@router.delete("/journal/{entry_id}", status_code=204)
def delete_journal(entry_id: str) -> Response:
    with connect() as connection:
        _get_entry(connection, entry_id)
        connection.execute("DELETE FROM journal_entries WHERE id = ?", (entry_id,))
    return Response(status_code=204)


# ------------------------------------------------------------ daily plan
class PlanItemCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node_id: str = Field(min_length=1, max_length=200)
    plan_date: str = Field(min_length=10, max_length=10)

    @field_validator("plan_date")
    @classmethod
    def iso(cls, value: str) -> str:
        if parse_day(value) is None:
            raise ValueError("plan_date must use the YYYY-MM-DD format")
        return value


class PlanReorder(BaseModel):
    plan_date: str = Field(min_length=10, max_length=10)
    ids: list[str] = Field(max_length=500)


class PlanRollover(BaseModel):
    to_date: str = Field(min_length=10, max_length=10)
    item_ids: list[str] | None = Field(default=None, max_length=500)


def _plan_rows(connection: sqlite3.Connection, start: date, end: date) -> list[sqlite3.Row]:
    return connection.execute(
        "SELECT * FROM plan_items WHERE plan_date BETWEEN ? AND ? ORDER BY plan_date, position, created_at",
        (start.isoformat(), end.isoformat()),
    ).fetchall()


def _planned(tree: NodeTree, row: sqlite3.Row) -> dict[str, Any] | None:
    node = tree.rows.get(row["node_id"])
    if node is None:
        return None
    return task_item(tree, node, plan_item_id=row["id"], plan_date=row["plan_date"])


@router.get("/plan/day")
def day_plan(day: str | None = Query(default=None, alias="date", max_length=10),
             tz_offset: int = Query(default=0, ge=-840, le=840)) -> dict[str, Any]:
    current, offset = resolve_day(day, tz_offset)
    with connect() as connection:
        tree = NodeTree.load(connection, "leaves")
        needs = prerequisite_graph(connection)
        planned_rows = _plan_rows(connection, current, current)
        carry_rows = connection.execute(
            "SELECT * FROM plan_items WHERE plan_date < ? AND plan_date >= ? ORDER BY plan_date DESC, position",
            (current.isoformat(), (current - timedelta(days=14)).isoformat()),
        ).fetchall()
    planned = [item for row in planned_rows if (item := _planned(tree, row))]
    planned_ids = {item["id"] for item in planned}
    carryover, seen = [], set()
    for row in carry_rows:
        item = _planned(tree, row)
        if item and item["status"] in OPEN_STATUSES and item["id"] not in planned_ids and item["id"] not in seen:
            seen.add(item["id"])
            carryover.append(item)
    overdue, due_today, high_priority, completed = [], [], [], []
    for row in tree.rows.values():
        if row["parent_id"] is None:
            continue
        if row["status"] == "completed" and local_day(row["completed_at"], offset) == current:
            completed.append(task_item(tree, row))
        if row["status"] not in OPEN_STATUSES or row["id"] in planned_ids:
            continue
        due = parse_day(row["due_date"])
        if due and due < current:
            overdue.append(task_item(tree, row))
        elif due == current:
            due_today.append(task_item(tree, row))
        elif row["priority"] >= 5 and is_leaf(tree, row["id"]) and row["status"] != "paused":
            high_priority.append(task_item(tree, row))
    focus = next((item for item in planned if item["status"] in {"in_progress", "not_started"}), None)
    by_due = lambda item: (item["due_date"] or "9999-12-31", -item["priority"])  # noqa: E731
    return {
        "date": current.isoformat(),
        "planned": planned,
        "carryover": carryover,
        "overdue": sorted(overdue, key=by_due),
        "due_today": sorted(due_today, key=by_due),
        "high_priority": sorted(high_priority, key=by_due)[:10],
        "suggested": [item for item in next_actions(tree, needs, None, current, 8) if item["id"] not in planned_ids][:5],
        "completed": completed,
        "focus": focus,
        "planned_hours": round(sum(item["estimate_hours"] or 0 for item in planned), 2),
    }


@router.post("/plan/items", status_code=201)
def add_plan_item(payload: PlanItemCreate, response: Response) -> dict[str, Any]:
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        node = get_node(connection, payload.node_id)
        if node["parent_id"] is None:
            raise HTTPException(status_code=422, detail="Plan a block inside a project, not the whole project")
        existing = connection.execute(
            "SELECT * FROM plan_items WHERE node_id = ? AND plan_date = ?", (payload.node_id, payload.plan_date)
        ).fetchone()
        if existing is None:
            position = connection.execute(
                "SELECT COALESCE(MAX(position), -1) + 1 FROM plan_items WHERE plan_date = ?", (payload.plan_date,)
            ).fetchone()[0]
            item_id = str(uuid.uuid4())
            connection.execute(
                "INSERT INTO plan_items (id, node_id, plan_date, position, created_at) VALUES (?,?,?,?,?)",
                (item_id, payload.node_id, payload.plan_date, position, utc_now()),
            )
            record_event(connection, node["id"], node["title"], "plan.added", to_value=payload.plan_date)
        else:
            item_id = existing["id"]
            response.status_code = 200
        row = connection.execute("SELECT * FROM plan_items WHERE id = ?", (item_id,)).fetchone()
        return _planned(NodeTree.load(connection, "leaves"), row)


@router.delete("/plan/items/{item_id}", status_code=204)
def remove_plan_item(item_id: str) -> Response:
    with connect() as connection:
        cursor = connection.execute("DELETE FROM plan_items WHERE id = ?", (item_id,))
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Plan item not found")
    return Response(status_code=204)


@router.post("/plan/reorder")
def reorder_plan(payload: PlanReorder) -> dict[str, Any]:
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        existing = {row["id"] for row in connection.execute(
            "SELECT id FROM plan_items WHERE plan_date = ?", (payload.plan_date,)
        )}
        if set(payload.ids) != existing:
            raise HTTPException(status_code=409, detail="The plan changed; reload and try again")
        for position, item_id in enumerate(payload.ids):
            connection.execute("UPDATE plan_items SET position = ? WHERE id = ?", (position, item_id))
    return {"plan_date": payload.plan_date, "ids": payload.ids}


@router.post("/plan/rollover")
def rollover_plan(payload: PlanRollover) -> dict[str, Any]:
    """Move unfinished planned blocks from earlier days to ``to_date``."""
    target = parse_day(payload.to_date)
    if target is None:
        raise HTTPException(status_code=422, detail="to_date must use the YYYY-MM-DD format")
    moved = 0
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        rows = connection.execute(
            """SELECT plan_items.* FROM plan_items JOIN nodes ON nodes.id = plan_items.node_id
               WHERE plan_date < ? AND nodes.status IN ('not_started','in_progress','blocked','paused')
               ORDER BY plan_date, position""",
            (payload.to_date,),
        ).fetchall()
        wanted = set(payload.item_ids) if payload.item_ids is not None else None
        position = connection.execute(
            "SELECT COALESCE(MAX(position), -1) + 1 FROM plan_items WHERE plan_date = ?", (payload.to_date,)
        ).fetchone()[0]
        for row in rows:
            if wanted is not None and row["id"] not in wanted:
                continue
            already = connection.execute(
                "SELECT 1 FROM plan_items WHERE node_id = ? AND plan_date = ?", (row["node_id"], payload.to_date)
            ).fetchone()
            if already:
                connection.execute("DELETE FROM plan_items WHERE id = ?", (row["id"],))
            else:
                connection.execute(
                    "UPDATE plan_items SET plan_date = ?, position = ? WHERE id = ?",
                    (payload.to_date, position, row["id"]),
                )
                position += 1
            moved += 1
    return {"moved": moved, "to_date": payload.to_date}


# ----------------------------------------------------------------- week
class GoalCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    week_start: str = Field(min_length=10, max_length=10)
    title: str = Field(min_length=1, max_length=300)
    project_id: str | None = Field(default=None, max_length=200)


class GoalUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, min_length=1, max_length=300)
    done: bool | None = None
    position: int | None = Field(default=None, ge=0, le=1000)
    project_id: str | None = Field(default=None, max_length=200)


def monday_of(value: date) -> date:
    return value - timedelta(days=value.weekday())


def goal_item(row: sqlite3.Row) -> dict[str, Any]:
    return {**dict(row), "done": bool(row["done"])}


@router.get("/plan/week")
def week_plan(start: str | None = Query(default=None, max_length=10),
              tz_offset: int = Query(default=0, ge=-840, le=840)) -> dict[str, Any]:
    current, offset = resolve_day(start, tz_offset)
    week_start = monday_of(current)
    week_end = week_start + timedelta(days=6)
    with connect() as connection:
        tree = NodeTree.load(connection, "leaves")
        plan_rows = _plan_rows(connection, week_start, week_end)
        goals = [goal_item(row) for row in connection.execute(
            "SELECT * FROM weekly_goals WHERE week_start = ? ORDER BY position, created_at", (week_start.isoformat(),)
        )]
    days = {(week_start + timedelta(days=index)).isoformat(): [] for index in range(7)}
    planned_ids: set[str] = set()
    for row in plan_rows:
        if item := _planned(tree, row):
            days[row["plan_date"]].append(item)
            planned_ids.add(item["id"])
    completed, due_this_week = [], []
    per_project: dict[str, dict[str, Any]] = {}
    for row in tree.rows.values():
        if row["parent_id"] is None:
            continue
        project_id = tree.project_of(row["id"])
        day = local_day(row["completed_at"], offset) if row["status"] == "completed" else None
        if day and week_start <= day <= week_end:
            completed.append(task_item(tree, row, completed_on=day.isoformat()))
            stats = per_project.setdefault(project_id, {"completed": 0})
            stats["completed"] += 1
        due = parse_day(row["due_date"])
        if row["status"] in OPEN_STATUSES and due and week_start <= due <= week_end:
            due_this_week.append(task_item(tree, row))
    unfinished = [
        item for items in days.values() for item in items if item["status"] in OPEN_STATUSES
    ]
    projects = []
    for root in tree.children.get(None, []):
        if root["node_type"] == "inbox" and not tree.children.get(root["id"]):
            continue
        done, total = tree.work_items(root["id"])
        projects.append({
            "id": root["id"],
            "title": root["title"],
            "node_type": root["node_type"],
            "progress": tree.progress(root["id"]),
            "work_items": {"done": done, "total": total},
            "completed_this_week": per_project.get(root["id"], {}).get("completed", 0),
            "planned_this_week": sum(
                1 for items in days.values() for item in items if item["project_id"] == root["id"]
            ),
        })
    return {
        "week_start": week_start.isoformat(),
        "week_end": week_end.isoformat(),
        "goals": goals,
        "days": [{"date": key, "items": value} for key, value in days.items()],
        "planned_count": len(planned_ids),
        "completed": sorted(completed, key=lambda item: item["completed_on"]),
        "unfinished": unfinished,
        "due_this_week": sorted(due_this_week, key=lambda item: item["due_date"]),
        "projects": projects,
    }


@router.post("/plan/goals", status_code=201)
def create_goal(payload: GoalCreate) -> dict[str, Any]:
    start = parse_day(payload.week_start)
    if start is None:
        raise HTTPException(status_code=422, detail="week_start must use the YYYY-MM-DD format")
    if not payload.title.strip():
        raise HTTPException(status_code=422, detail="Write the objective first")
    week = monday_of(start).isoformat()
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if payload.project_id:
            require_project(connection, payload.project_id)
        position = connection.execute(
            "SELECT COALESCE(MAX(position), -1) + 1 FROM weekly_goals WHERE week_start = ?", (week,)
        ).fetchone()[0]
        goal_id, now = str(uuid.uuid4()), utc_now()
        connection.execute(
            """INSERT INTO weekly_goals (id, week_start, title, done, position, project_id, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (goal_id, week, payload.title.strip(), 0, position, payload.project_id, now, now),
        )
        return goal_item(connection.execute("SELECT * FROM weekly_goals WHERE id = ?", (goal_id,)).fetchone())


@router.patch("/plan/goals/{goal_id}")
def update_goal(goal_id: str, payload: GoalUpdate) -> dict[str, Any]:
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=400, detail="No fields provided")
    if "title" in changes:
        if not (changes["title"] or "").strip():
            raise HTTPException(status_code=422, detail="Write the objective first")
        changes["title"] = changes["title"].strip()
    if "done" in changes:
        if changes["done"] is None:
            raise HTTPException(status_code=422, detail="done cannot be empty")
        changes["done"] = int(changes["done"])
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute("SELECT 1 FROM weekly_goals WHERE id = ?", (goal_id,)).fetchone() is None:
            raise HTTPException(status_code=404, detail="Objective not found")
        if changes.get("project_id"):
            require_project(connection, changes["project_id"])
        changes["updated_at"] = utc_now()
        connection.execute(
            f"UPDATE weekly_goals SET {', '.join(f'{field} = ?' for field in changes)} WHERE id = ?",
            (*changes.values(), goal_id),
        )
        return goal_item(connection.execute("SELECT * FROM weekly_goals WHERE id = ?", (goal_id,)).fetchone())


@router.delete("/plan/goals/{goal_id}", status_code=204)
def delete_goal(goal_id: str) -> Response:
    with connect() as connection:
        if connection.execute("DELETE FROM weekly_goals WHERE id = ?", (goal_id,)).rowcount == 0:
            raise HTTPException(status_code=404, detail="Objective not found")
    return Response(status_code=204)


# ------------------------------------------------------------ quick capture
class CapturePayload(BaseModel):
    """Manual quick capture: no AI. Without a parent the block goes to the Inbox."""

    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(default="", max_length=5000)
    parent_id: str | None = Field(default=None, max_length=200)
    node_type: str = Field(default="task", min_length=1, max_length=80)
    priority: int = Field(default=3, ge=1, le=5)
    due_date: str | None = Field(default=None, max_length=10)
    estimate_hours: float | None = Field(default=None, ge=0, le=100000)
    tags: list[str] = Field(default_factory=list, max_length=20)
    depends_on: list[str] = Field(default_factory=list, max_length=20)
    plan_date: str | None = Field(default=None, max_length=10)
    source: Literal["manual", "ai", "rules"] = "manual"

    @field_validator("due_date", "plan_date")
    @classmethod
    def iso(cls, value: str | None) -> str | None:
        if value in (None, ""):
            return None
        if parse_day(value) is None:
            raise ValueError("dates must use the YYYY-MM-DD format")
        return value


def create_captured_node(connection: sqlite3.Connection, payload: CapturePayload) -> tuple[str, bool]:
    """Insert the captured block inside the caller's transaction; returns (node id, went to the Inbox)."""
    title = payload.title.strip()
    if not title:
        raise HTTPException(status_code=422, detail="Type what you want to capture")
    inbox = not payload.parent_id
    if payload.parent_id:
        get_node(connection, payload.parent_id)
        parent_id = payload.parent_id
    else:
        parent_id = ensure_inbox(connection)
    node_id = insert_node(
        connection, title=title, description=payload.description, node_type=payload.node_type,
        parent_id=parent_id, priority=payload.priority, due_date=payload.due_date,
        estimate_hours=payload.estimate_hours, tags=[tag.strip() for tag in payload.tags if tag.strip()],
        metadata={"source": f"capture:{payload.source}"},
    )
    record_event(connection, node_id, title, "node.created",
                 to_value={"title": title, "parent_id": parent_id, "node_type": payload.node_type},
                 note="captured to inbox" if inbox else "quick capture")
    for prerequisite in payload.depends_on:
        get_node(connection, prerequisite)
        check_dependency(connection, node_id, prerequisite, "depends_on")
        connection.execute(
            "INSERT OR IGNORE INTO dependencies (source_id, target_id, kind, created_at) VALUES (?,?,?,?)",
            (node_id, prerequisite, "depends_on", utc_now()),
        )
    if payload.plan_date:
        connection.execute(
            "INSERT INTO plan_items (id, node_id, plan_date, position, created_at) VALUES (?,?,?,?,?)",
            (str(uuid.uuid4()), node_id, payload.plan_date,
             connection.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM plan_items WHERE plan_date = ?",
                                (payload.plan_date,)).fetchone()[0], utc_now()),
        )
    return node_id, inbox


@router.post("/capture", status_code=201)
def capture(payload: CapturePayload) -> dict[str, Any]:
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        node_id, inbox = create_captured_node(connection, payload)
        tree = NodeTree.load(connection, "leaves")
        return {"node": tree.serialize(node_id, include_children=False), "inbox": inbox,
                "project_id": tree.project_of(node_id)}
