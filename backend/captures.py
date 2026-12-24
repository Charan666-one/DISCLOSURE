"""Universal quick capture: record first, organise later.

* POST /api/captures saves the text exactly as typed, at once, without AI. The
  client supplies the id, so a retry or an offline replay never duplicates it.
* The rules in ``capture_rules`` attach a *proposal* ("mark X completed").
* POST /api/captures/{id}/interpret asks the AI for a better proposal. It runs
  after the entry is safely stored and can fail without losing anything.
* POST /api/captures/{id}/apply carries out what the user approved. This and
  the bulk endpoint are the only places here that touch a project.
* GET /api/timeline merges captures, journal entries and status changes.
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend import ai
from backend.capture_rules import interpret, match_blocks
from backend.db import connect, encode, get_node, project_root, record_event, status_side_effects, utc_now
from backend.tree import NodeTree, json_value
from backend.workspace import (
    DONE_STATUSES,
    CapturePayload,
    create_captured_node,
    delete_subtree,
    event_item,
    parse_day,
    resolve_day,
)

router = APIRouter(prefix="/api")
Kind = Literal["task", "idea", "completed", "blocker", "note"]
State = Literal["inbox", "processed", "archived"]
JOURNAL_KIND = {"completed": "accomplished", "blocker": "problem", "idea": "note", "note": "note", "task": "next_step"}
DUPLICATE_WINDOW = timedelta(seconds=60)
EVENT_NOTE = "quick capture"
MAX_TEXT = 5000


# ---------------------------------------------------------------- helpers
def _stamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _captured_time(value: str | None) -> str:
    """When the user typed it (offline entries arrive later), never in the future."""
    now = datetime.now(timezone.utc)
    if value:
        try:
            typed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="captured_at must be an ISO timestamp") from exc
        if typed.tzinfo is None:
            typed = typed.replace(tzinfo=timezone.utc)
        return _stamp(min(typed, now))
    return _stamp(now)


def _get(connection: sqlite3.Connection, capture_id: str) -> sqlite3.Row:
    row = connection.execute("SELECT * FROM captures WHERE id = ?", (capture_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Entry not found")
    return row


def _open(connection: sqlite3.Connection, capture_id: str) -> sqlite3.Row:
    row = _get(connection, capture_id)
    if row["deleted_at"] or row["state"] != "inbox":
        raise HTTPException(status_code=409, detail="This entry has already been organized")
    return row


def _place(tree: NodeTree, node_id: str | None) -> dict[str, Any] | None:
    if node_id not in tree.rows:
        return None
    row = tree.rows[node_id]
    return {"id": node_id, "title": row["title"], "path": " / ".join(tree.path(node_id)), "status": row["status"],
            "node_type": row["node_type"], "project_id": tree.project_of(node_id)}


def _proposal(row: sqlite3.Row, tree: NodeTree) -> dict[str, Any] | None:
    """The stored proposal with block names; None when its block no longer exists or changed."""
    proposal = json_value(row["proposal"])
    if not proposal or row["state"] != "inbox":
        return None
    proposal["node"] = _place(tree, proposal["node_id"])
    proposal["parent"] = _place(tree, proposal["parent_id"])
    proposal["candidates"] = [place for cid in proposal["candidates"] if (place := _place(tree, cid))]
    gone = (proposal["node_id"] and not proposal["node"]) or (proposal["parent_id"] and not proposal["parent"])
    finished = (proposal["action"] in {"complete_node", "block_node", "update_node"} and proposal["node"]
                and proposal["node"]["status"] in DONE_STATUSES)
    if gone or finished:
        proposal.update(action="none", node_id=None, parent_id=None, node=None, parent=None)
    return proposal


def capture_item(row: sqlite3.Row, tree: NodeTree) -> dict[str, Any]:
    node = _place(tree, row["node_id"])
    project_id = node["project_id"] if node else row["project_id"] if row["project_id"] in tree.rows else None
    return {
        "id": row["id"], "text": row["text"], "original_text": row["original_text"],
        "kind": row["kind"], "kind_source": row["kind_source"], "state": row["state"],
        "ai_state": row["ai_state"], "ai_note": row["ai_note"],
        "proposal": _proposal(row, tree),
        "project_id": project_id, "project_title": tree.rows[project_id]["title"] if project_id else None,
        "node": node, "action": row["action"],
        "captured_at": row["captured_at"], "updated_at": row["updated_at"], "processed_at": row["processed_at"],
        "deleted": row["deleted_at"] is not None,
    }


def _interpret_row(tree: NodeTree, text: str, day: str, context: str | None,
                   chosen_kind: str | None) -> tuple[str, dict[str, Any], bool]:
    return interpret(text, tree, parse_day(day) or date.today(), context, chosen_kind)


def inbox_count(connection: sqlite3.Connection) -> int:
    return connection.execute(
        "SELECT COUNT(*) FROM captures WHERE state = 'inbox' AND deleted_at IS NULL"
    ).fetchone()[0]


# ---------------------------------------------------------------- record
class CaptureCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str | None = Field(default=None, min_length=8, max_length=64, pattern=r"^[A-Za-z0-9-]+$")
    text: str = Field(min_length=1, max_length=MAX_TEXT)
    kind: Kind | None = None
    project_id: str | None = Field(default=None, max_length=200)  # what the user was looking at: a hint only
    captured_at: str | None = Field(default=None, max_length=40)
    today: str | None = Field(default=None, max_length=10)
    tz_offset: int = Field(default=0, ge=-840, le=840)

    @field_validator("text")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Type what you want to capture")
        return value


@router.post("/captures", status_code=201)
def create_capture(payload: CaptureCreate, response: Response) -> dict[str, Any]:
    """Store an entry immediately. Never calls an AI model."""
    day, _ = resolve_day(payload.today, payload.tz_offset)
    captured_at = _captured_time(payload.captured_at)
    capture_id = payload.id or str(uuid.uuid4())
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute("SELECT * FROM captures WHERE id = ?", (capture_id,)).fetchone()
        if existing is not None and existing["original_text"] != payload.text:
            raise HTTPException(status_code=409, detail="Another entry already uses this id")
        if existing is None:
            # The same words twice within a minute is a double press, not two entries.
            since = _stamp(datetime.fromisoformat(captured_at) - DUPLICATE_WINDOW)
            until = _stamp(datetime.fromisoformat(captured_at) + DUPLICATE_WINDOW)
            existing = connection.execute(
                """SELECT * FROM captures WHERE lower(trim(original_text)) = lower(trim(?)) AND state = 'inbox'
                   AND deleted_at IS NULL AND captured_at BETWEEN ? AND ? AND (? IS NULL OR kind = ?) LIMIT 1""",
                (payload.text, since, until, payload.kind, payload.kind),
            ).fetchone()
        tree = NodeTree.load(connection)
        if existing is not None:
            response.status_code = 200
            return {"capture": capture_item(existing, tree), "duplicate": True, "needs_ai": False,
                    "inbox_count": inbox_count(connection)}
        kind, proposal, needs_ai = _interpret_row(tree, payload.text, day.isoformat(), payload.project_id, payload.kind)
        connection.execute(
            """INSERT INTO captures (id, original_text, text, kind, kind_source, proposal, context_project_id,
                                     captured_day, captured_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (capture_id, payload.text, payload.text.strip(), kind, "user" if payload.kind else "rules",
             encode(proposal), payload.project_id, day.isoformat(), captured_at, utc_now()),
        )
        return {"capture": capture_item(_get(connection, capture_id), tree), "duplicate": False,
                "needs_ai": needs_ai and ai.ai_settings()["enabled"], "inbox_count": inbox_count(connection)}


@router.get("/captures")
def list_captures(state: Literal["inbox", "processed", "archived", "all"] = "inbox", kind: Kind | None = None,
                  project_id: str | None = Query(default=None, max_length=200),
                  q: str = Query(default="", max_length=200),
                  limit: int = Query(default=100, ge=1, le=500),
                  offset: int = Query(default=0, ge=0)) -> dict[str, Any]:
    clauses, params = ["deleted_at IS NULL"], []
    if state != "all":
        clauses.append("state = ?")
        params.append(state)
    if kind:
        clauses.append("kind = ?")
        params.append(kind)
    for word in q.split():
        pattern = "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        clauses.append("(text LIKE ? ESCAPE '\\' OR original_text LIKE ? ESCAPE '\\')")
        params += [pattern, pattern]
    with connect() as connection:
        tree = NodeTree.load(connection)
        rows = connection.execute(
            f"SELECT * FROM captures WHERE {' AND '.join(clauses)} ORDER BY captured_at DESC, id DESC", params
        ).fetchall()
        items = [capture_item(row, tree) for row in rows]
        count = inbox_count(connection)
    if project_id:
        # Unfiled entries match by the project their suggestion points at.
        items = [item for item in items if project_id in _projects_of(item)]
    return {"items": items[offset: offset + limit], "total": len(items), "inbox_count": count}


def _projects_of(item: dict[str, Any]) -> set[str]:
    proposal = item["proposal"] or {}
    places = [proposal.get("node"), proposal.get("parent"), *proposal.get("candidates", [])]
    return {item["project_id"], *(place["project_id"] for place in places if place)} - {None}


class CaptureUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str | None = Field(default=None, min_length=1, max_length=MAX_TEXT)
    kind: Kind | None = None


@router.patch("/captures/{capture_id}")
def update_capture(capture_id: str, payload: CaptureUpdate) -> dict[str, Any]:
    """Edit an unfiled entry. The original text stays in ``original_text``."""
    if payload.text is None and payload.kind is None:
        raise HTTPException(status_code=400, detail="No fields provided")
    if payload.text is not None and not payload.text.strip():
        raise HTTPException(status_code=422, detail="Write something, or delete the entry")
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = _open(connection, capture_id)
        tree = NodeTree.load(connection)
        text = payload.text.strip() if payload.text is not None else row["text"]
        chosen = payload.kind or (row["kind"] if row["kind_source"] == "user" else None)
        kind, proposal, _ = _interpret_row(tree, text, row["captured_day"], row["context_project_id"], chosen)
        connection.execute(
            """UPDATE captures SET text = ?, kind = ?, kind_source = ?, proposal = ?, ai_state = 'none', ai_note = '',
                                   updated_at = ? WHERE id = ?""",
            (text, kind, "user" if chosen else "rules", encode(proposal), utc_now(), capture_id),
        )
        return capture_item(_get(connection, capture_id), tree)


@router.delete("/captures/{capture_id}", status_code=204)
def delete_capture(capture_id: str) -> Response:
    """Hide an entry. The row stays, so /reopen can bring it back."""
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _get(connection, capture_id)
        connection.execute("UPDATE captures SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL",
                           (utc_now(), capture_id))
    return Response(status_code=204)


# ---------------------------------------------------------------- AI interpretation
def _ai_blocks(tree: NodeTree, text: str, project_id: str | None) -> list[dict[str, Any]]:
    """What the AI may refer to: every project, the closest matches, and the open project's blocks."""
    ids = [row["id"] for row in tree.children.get(None, []) if row["node_type"] != "inbox"][:60]
    ids += [node_id for node_id, _ in match_blocks(text, tree, limit=30)]
    # Topics named differently from the text (semaphores -> Process synchronization)
    # only show up when the outline itself is offered: breadth first, open project first.
    roots = ([project_id] if project_id else []) + ids[:60]
    for depth_limit in (1, 2, 3, 4):
        for root in dict.fromkeys(roots):
            level = [root]
            for _ in range(depth_limit):
                level = [child["id"] for parent in level for child in tree.children.get(parent, [])]
            ids += level
    blocks = []
    for node_id in dict.fromkeys(ids):
        row = tree.rows[node_id]
        if row["status"] == "cancelled":
            continue
        blocks.append({"id": node_id, "path": " / ".join(tree.path(node_id)), "status": row["status"],
                       "is_project": row["parent_id"] is None})
        if len(blocks) >= 160:
            break
    return blocks


@router.post("/captures/{capture_id}/interpret")
def interpret_capture(capture_id: str) -> dict[str, Any]:
    """Ask the AI what an already saved entry means. Stores a proposal, changes nothing else."""
    with connect() as connection:
        row = _open(connection, capture_id)
        tree = NodeTree.load(connection)
    settings = ai.ai_settings()
    if not settings["enabled"]:
        raise HTTPException(status_code=503, detail=f"AI is off: {settings['reason']}")
    context_id = row["context_project_id"] if row["context_project_id"] in tree.rows else None
    if context_id and tree.rows[context_id]["node_type"] == "inbox":
        context_id = None
    chosen = row["kind"] if row["kind_source"] == "user" else None
    context = f"viewing project {tree.rows[context_id]['title']!r}" if context_id else ""
    notice, reading = None, None
    try:
        reading = ai.interpret_capture(row["text"], parse_day(row["captured_day"]) or date.today(),
                                       _ai_blocks(tree, row["text"], context_id), context, chosen)
    except ai.AIError as exc:
        notice = exc.detail
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        current = _get(connection, capture_id)
        # The entry may have been edited or filed while the model was thinking: the user wins.
        untouched = (current["state"] == "inbox" and not current["deleted_at"]
                     and current["updated_at"] == row["updated_at"])
        if untouched and reading:
            kind, proposal = reading
            connection.execute(
                """UPDATE captures SET kind = ?, kind_source = ?, proposal = ?, ai_state = 'done', ai_note = ?,
                                       updated_at = ? WHERE id = ?""",
                (kind, "user" if chosen else "ai", encode(proposal), ai.served()["notice"] or "", utc_now(), capture_id),
            )
        elif untouched:
            connection.execute("UPDATE captures SET ai_state = 'failed', ai_note = ? WHERE id = ?", (notice, capture_id))
        return {"capture": capture_item(_get(connection, capture_id), NodeTree.load(connection)), "notice": notice}


# ---------------------------------------------------------------- apply (user approved)
class CaptureApply(BaseModel):
    """What to do with an entry. ``planned`` records a plan saved through /api/trees/apply."""

    model_config = ConfigDict(extra="forbid")
    action: Literal["create_task", "complete_node", "block_node", "update_node", "journal", "link", "planned", "archive"]
    node_id: str | None = Field(default=None, max_length=200)
    cascade: bool = False
    task: CapturePayload | None = None
    due_date: str | None = Field(default=None, max_length=10)
    priority: int | None = Field(default=None, ge=1, le=5)
    estimate_hours: float | None = Field(default=None, ge=0, le=100000)

    @field_validator("due_date")
    @classmethod
    def iso(cls, value: str | None) -> str | None:
        if value and parse_day(value) is None:
            raise ValueError("dates must use the YYYY-MM-DD format")
        return value or None


def _set_fields(connection: sqlite3.Connection, node: sqlite3.Row, changes: dict[str, Any]) -> dict[str, Any] | None:
    """Change a block with the usual history; returns what is needed to undo it."""
    changes = {field: value for field, value in changes.items() if node[field] != value}
    if not changes:
        return None
    before = {field: node[field] for field in changes}
    now = utc_now()
    events = {"status": "status.changed", "due_date": "deadline.changed"}
    for field, event_type in events.items():
        if field in changes:
            record_event(connection, node["id"], node["title"], event_type, from_value=before[field],
                         to_value=changes[field], note=EVENT_NOTE)
    if rest := {field: value for field, value in changes.items() if field not in events}:
        record_event(connection, node["id"], node["title"], "node.updated", to_value=rest, note=EVENT_NOTE)
    values = {**changes, "updated_at": now}
    if "status" in changes:
        values.update(status_side_effects(changes["status"], node["status"], now))
    connection.execute(f"UPDATE nodes SET {', '.join(f'{field} = ?' for field in values)} WHERE id = ?",
                       (*values.values(), node["id"]))
    return {"id": node["id"], "before": before, "after": changes}


def _write_journal(connection: sqlite3.Connection, row: sqlite3.Row, node_id: str) -> str:
    root = project_root(connection, node_id)
    entry_id, now = str(uuid.uuid4()), utc_now()
    connection.execute(
        """INSERT INTO journal_entries (id, project_id, node_id, kind, body, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?)""",
        (entry_id, root, None if root == node_id else node_id, JOURNAL_KIND[row["kind"]], row["text"],
         row["captured_at"], now),
    )
    return entry_id


def _apply(connection: sqlite3.Connection, row: sqlite3.Row, payload: CaptureApply) -> None:
    action, node_id, journal_id = payload.action, payload.node_id, None
    changed: list[dict[str, Any]] = []
    created = None
    if action == "create_task":
        if payload.task is None:
            raise HTTPException(status_code=422, detail="Give the task a title")
        node_id, _ = create_captured_node(connection, payload.task)
        created = node_id
    elif action != "archive":
        if not node_id:
            raise HTTPException(status_code=422, detail="Choose a project or a block")
        node = get_node(connection, node_id)
        if action in {"complete_node", "block_node", "update_node"} and node["parent_id"] is None:
            raise HTTPException(status_code=422, detail="Choose a block inside a project, not the whole project")
        if action in {"block_node", "update_node"} and node["status"] in DONE_STATUSES:
            raise HTTPException(status_code=409, detail="That block is already finished")
        if action == "complete_node":
            targets = [node]
            if payload.cascade:
                tree = NodeTree.load(connection)
                targets += [tree.rows[child] for child in tree.subtree_ids(node_id)[1:]
                            if tree.rows[child]["status"] not in DONE_STATUSES]
            changed = [_set_fields(connection, target, {"status": "completed"}) for target in targets]
        elif action == "block_node":
            changed = [_set_fields(connection, node, {"status": "blocked"})]
            journal_id = _write_journal(connection, row, node_id)
        elif action == "update_node":
            wanted = {field: getattr(payload, field) for field in ("due_date", "priority", "estimate_hours")
                      if getattr(payload, field) is not None}
            if not wanted:
                raise HTTPException(status_code=422, detail="Nothing to update")
            if node["start_date"] and wanted.get("due_date") and node["start_date"] > wanted["due_date"]:
                raise HTTPException(status_code=422, detail="Start date cannot be after the due date")
            changed = [_set_fields(connection, node, wanted)]
        elif action == "journal":
            journal_id = _write_journal(connection, row, node_id)
    now = utc_now()
    connection.execute(
        """UPDATE captures SET state = ?, action = ?, node_id = ?, project_id = ?, journal_id = ?, action_data = ?,
                               processed_at = ?, updated_at = ? WHERE id = ?""",
        ("archived" if action == "archive" else "processed", action, node_id,
         project_root(connection, node_id) if node_id else None, journal_id,
         encode({"created": created, "changed": [item for item in changed if item]}), now, now, row["id"]),
    )


@router.post("/captures/{capture_id}/apply")
def apply_capture(capture_id: str, payload: CaptureApply) -> dict[str, Any]:
    """Carry out one approved action and move the entry out of the inbox, in one transaction."""
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _apply(connection, _open(connection, capture_id), payload)
        return {"capture": capture_item(_get(connection, capture_id), NodeTree.load(connection)),
                "inbox_count": inbox_count(connection)}


def _reopen(connection: sqlite3.Connection, row: sqlite3.Row, revert: bool) -> None:
    now = utc_now()
    if row["deleted_at"]:
        connection.execute("UPDATE captures SET deleted_at = NULL, updated_at = ? WHERE id = ?", (now, row["id"]))
        return
    if row["state"] == "inbox":
        return
    if revert:
        data = json_value(row["action_data"]) or {}
        for change in data.get("changed", []):
            node = connection.execute("SELECT * FROM nodes WHERE id = ?", (change["id"],)).fetchone()
            # Leave alone anything the user has changed again since.
            if node is not None:
                _set_fields(connection, node, {field: old for field, old in change["before"].items()
                                               if node[field] == change["after"][field]})
        if row["journal_id"]:
            connection.execute("DELETE FROM journal_entries WHERE id = ?", (row["journal_id"],))
        created = data.get("created")
        if created and connection.execute("SELECT 1 FROM nodes WHERE id = ?", (created,)).fetchone():
            delete_subtree(connection, created)
    connection.execute(
        """UPDATE captures SET state = 'inbox', action = NULL, node_id = NULL, project_id = NULL, journal_id = NULL,
                               action_data = '{}', processed_at = NULL, updated_at = ? WHERE id = ?""",
        (now, row["id"]),
    )


class CaptureReopen(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revert: bool = False  # also undo what filing it did to the project


@router.post("/captures/{capture_id}/reopen")
def reopen_capture(capture_id: str, payload: CaptureReopen) -> dict[str, Any]:
    """Bring an entry back to the inbox (undo a deletion, or undo filing it)."""
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _reopen(connection, _get(connection, capture_id), payload.revert)
        return {"capture": capture_item(_get(connection, capture_id), NodeTree.load(connection)),
                "inbox_count": inbox_count(connection)}


class CaptureBulk(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[str] = Field(min_length=1, max_length=500)
    op: Literal["file", "kind", "archive", "delete", "reopen"]
    target_id: str | None = Field(default=None, max_length=200)
    kind: Kind | None = None


@router.post("/captures/bulk")
def bulk_captures(payload: CaptureBulk) -> dict[str, Any]:
    """Organise many entries at once, all or nothing. ``file`` turns tasks into
    blocks under the target and adds everything else to its journal."""
    if payload.op == "file" and not payload.target_id:
        raise HTTPException(status_code=422, detail="Choose a project or a block")
    if payload.op == "kind" and not payload.kind:
        raise HTTPException(status_code=422, detail="Choose a category")
    ids = list(dict.fromkeys(payload.ids))
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        tree = NodeTree.load(connection)
        for capture_id in ids:
            row = _get(connection, capture_id)
            if payload.op == "reopen":
                _reopen(connection, row, revert=True)
                continue
            if payload.op == "delete":
                connection.execute("UPDATE captures SET deleted_at = ? WHERE id = ?", (utc_now(), capture_id))
                continue
            row = _open(connection, capture_id)
            if payload.op == "archive":
                _apply(connection, row, CaptureApply(action="archive"))
                continue
            chosen = payload.kind if payload.op == "kind" else row["kind"]
            _, proposal, _ = _interpret_row(tree, row["text"], row["captured_day"], row["context_project_id"], chosen)
            if payload.op == "kind":
                connection.execute(
                    """UPDATE captures SET kind = ?, kind_source = 'user', proposal = ?, ai_state = 'none',
                                           updated_at = ? WHERE id = ?""",
                    (chosen, encode(proposal), utc_now(), capture_id),
                )
            elif chosen == "task":
                _apply(connection, row, CaptureApply(action="create_task", task=CapturePayload(
                    title=proposal["title"], parent_id=payload.target_id, priority=proposal["priority"],
                    due_date=proposal["due_date"], estimate_hours=proposal["estimate_hours"], tags=proposal["tags"][:20],
                    source="rules")))
            else:
                _apply(connection, row, CaptureApply(action="journal", node_id=payload.target_id))
        return {"ids": ids, "inbox_count": inbox_count(connection)}


# ---------------------------------------------------------------- timeline
# What an entry says about the work: "completed" is only ever something the user
# reported or did, "planned" is still open.
_CAPTURE_OUTCOME = """CASE
    WHEN c.kind = 'completed' THEN 'completed'
    WHEN c.kind = 'blocker' THEN 'blocked'
    WHEN c.kind = 'task' AND n.status = 'completed' AND n.parent_id IS NOT NULL THEN 'completed'
    WHEN c.kind = 'task' AND n.status = 'blocked' THEN 'blocked'
    WHEN c.kind = 'task' THEN 'planned'
    ELSE 'note' END"""
_JOURNAL_OUTCOME = """CASE j.kind WHEN 'accomplished' THEN 'completed' WHEN 'problem' THEN 'blocked'
    WHEN 'next_step' THEN 'planned' ELSE 'note' END"""
_EVENT_OUTCOME = """CASE WHEN e.event_type = 'status.changed' AND e.to_value = '"completed"' THEN 'completed'
    WHEN e.event_type = 'status.changed' AND e.to_value = '"blocked"' THEN 'blocked' ELSE 'planned' END"""


@router.get("/timeline")
def timeline(project_id: str | None = Query(default=None, max_length=200),
             outcome: Literal["all", "completed", "planned", "blocked", "note"] = "all",
             before: str | None = Query(default=None, max_length=300),
             limit: int = Query(default=60, ge=1, le=200)) -> dict[str, Any]:
    """Everything recorded, newest first, with planned and finished work kept apart.

    ``before`` is the ``next_before`` of the previous page: the time of its last item and, because
    many things can be recorded at the same instant, which item that was. A bare time also works.
    """
    before_time, _, before_key = (before or "").partition("|")
    with connect() as connection:
        tree = NodeTree.load(connection)
        scope = ""
        scope_ids: list[str] = []
        if project_id:
            get_node(connection, project_id)
            scope_ids = tree.subtree_ids(project_id)
            connection.execute("CREATE TEMP TABLE scope (id TEXT PRIMARY KEY)")
            connection.executemany("INSERT INTO scope VALUES (?)", [(item,) for item in scope_ids])
            scope = "SELECT id FROM scope"

        def fetch(sql: str, source: str, time_column: str, outcome_sql: str, scope_sql: str) -> list[sqlite3.Row]:
            clauses, params = [], []
            key = f"'{source}:' || {time_column.split('.')[0]}.id"
            if before_key:
                clauses.append(f"({time_column} < ? OR ({time_column} = ? AND {key} < ?))")
                params += [before_time, before_time, before_key]
            elif before_time:
                clauses.append(f"{time_column} < ?")
                params.append(before_time)
            if outcome != "all":
                clauses.append(f"{outcome_sql} = ?")
                params.append(outcome)
            if scope:
                clauses.append(scope_sql)
            extra = "".join(f" AND {clause}" for clause in clauses)
            return connection.execute(f"{sql}{extra} ORDER BY {time_column} DESC, {key} DESC LIMIT ?", (*params, limit + 1)).fetchall()

        captured = fetch(
            f"SELECT c.*, {_CAPTURE_OUTCOME} AS outcome FROM captures c LEFT JOIN nodes n ON n.id = c.node_id "
            "WHERE c.deleted_at IS NULL", "capture", "c.captured_at", _CAPTURE_OUTCOME,
            f"(c.node_id IN ({scope}) OR c.project_id IN ({scope}))")
        journal = fetch(
            f"SELECT j.*, {_JOURNAL_OUTCOME} AS outcome FROM journal_entries j "
            "WHERE NOT EXISTS (SELECT 1 FROM captures c WHERE c.journal_id = j.id AND c.deleted_at IS NULL)",
            "journal", "j.created_at", _JOURNAL_OUTCOME, f"(j.project_id IN ({scope}) OR j.node_id IN ({scope}))")
        events = fetch(
            f"SELECT e.*, {_EVENT_OUTCOME} AS outcome FROM events e LEFT JOIN nodes n ON n.id = e.node_id "
            f"WHERE e.node_id IS NOT NULL AND e.note <> '{EVENT_NOTE}' AND (e.event_type = 'status.changed' OR "
            "(e.event_type = 'node.created' AND n.node_type <> 'inbox' AND (e.note IN ('', 'captured to inbox') OR n.parent_id IS NULL))) "
            "AND NOT EXISTS (SELECT 1 FROM captures c WHERE c.node_id = e.node_id AND c.action = 'create_task' "
            "AND e.event_type = 'node.created')",
            "event", "e.created_at", _EVENT_OUTCOME, f"e.node_id IN ({scope})")
        items = [{**capture_item(row, tree), "type": "capture", "outcome": row["outcome"], "at": row["captured_at"]}
                 for row in captured]
        for row in journal:
            place = _place(tree, row["node_id"]) or _place(tree, row["project_id"])
            items.append({"type": "journal", "id": row["id"], "text": row["body"], "journal_kind": row["kind"],
                          "outcome": row["outcome"], "at": row["created_at"], "node": place,
                          "project_id": place["project_id"] if place else None,
                          "project_title": tree.rows[place["project_id"]]["title"] if place else None})
        for row in events:
            place = _place(tree, row["node_id"])
            items.append({**event_item(row), "type": "event", "outcome": row["outcome"], "at": row["created_at"],
                          "text": row["node_title"], "node": place, "project_id": place["project_id"],
                          "project_title": tree.rows[place["project_id"]]["title"]})
    items.sort(key=lambda item: (item["at"], f"{item['type']}:{item['id']}"), reverse=True)
    more = len(items) > limit
    items = items[:limit]
    last = items[-1] if more else None
    return {"items": items, "next_before": f"{last['at']}|{last['type']}:{last['id']}" if last else None}


# ---------------------------------------------------------------- export / import
class ImportProposal(BaseModel):
    """A pending suggestion. Its block ids point into the same export."""

    source: Literal["rules", "ai"] = "rules"
    provider: str | None = Field(default=None, max_length=200)
    action: Literal["none", "create_task", "complete_node", "block_node", "update_node", "journal", "link", "plan"] = "none"
    node_id: str | None = Field(default=None, max_length=200)
    parent_id: str | None = Field(default=None, max_length=200)
    title: str = Field(default="", max_length=MAX_TEXT)
    description: str = Field(default="", max_length=MAX_TEXT)
    priority: int = Field(default=3, ge=1, le=5)
    due_date: date | None = None
    estimate_hours: float | None = Field(default=None, ge=0, le=100000)
    tags: list[str] = Field(default_factory=list, max_length=100)
    candidates: list[str] = Field(default_factory=list, max_length=20)
    question: str = Field(default="", max_length=1000)
    reason: str = Field(default="", max_length=1000)

    def remapped(self, id_map: dict[str, str]) -> dict[str, Any]:
        """Pointing at the imported copies; without its block a suggestion has nothing to act on."""
        values = self.model_dump(mode="json")
        values["node_id"] = id_map.get(self.node_id or "")
        values["parent_id"] = id_map.get(self.parent_id or "")
        values["candidates"] = [id_map[item] for item in self.candidates if item in id_map]
        needs_node = self.action in {"complete_node", "block_node", "update_node", "journal", "link"}
        if (needs_node and not values["node_id"]) or (self.parent_id and not values["parent_id"]):
            values.update(action="none", node_id=None, parent_id=None)
        return values


class ImportCapture(BaseModel):
    id: str = Field(min_length=8, max_length=64)
    original_text: str = Field(min_length=1, max_length=MAX_TEXT)
    text: str = Field(min_length=1, max_length=MAX_TEXT)
    kind: Kind = "note"
    kind_source: Literal["user", "rules", "ai"] = "rules"
    state: State = "inbox"
    node_id: str | None = Field(default=None, max_length=200)
    project_id: str | None = Field(default=None, max_length=200)
    action: str | None = Field(default=None, max_length=40)
    captured_day: str = Field(min_length=10, max_length=10)
    captured_at: str = Field(max_length=40)
    processed_at: str | None = Field(default=None, max_length=40)
    proposal: ImportProposal | None = None  # absent in older exports
    ai_state: Literal["none", "done", "failed"] = "none"
    ai_note: str = Field(default="", max_length=2000)
    context_project_id: str | None = Field(default=None, max_length=200)

    @field_validator("text", "original_text")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Entries cannot be blank")
        return value


def export_rows(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    columns = ", ".join(ImportCapture.model_fields)
    return [{**dict(row), "proposal": json_value(row["proposal"]) or None} for row in connection.execute(
        f"SELECT {columns} FROM captures WHERE deleted_at IS NULL ORDER BY captured_at, id")]


def import_rows(connection: sqlite3.Connection, rows: list[ImportCapture], id_map: dict[str, str]) -> int:
    """Add entries that are not here yet; importing the same file twice never repeats them."""
    imported = 0
    for item in rows:
        values = {**item.model_dump(), "captured_at": _captured_time(item.captured_at), "updated_at": utc_now(),
                  "node_id": id_map.get(item.node_id or ""), "project_id": id_map.get(item.project_id or ""),
                  "context_project_id": id_map.get(item.context_project_id or ""),
                  "proposal": encode(item.proposal.remapped(id_map)) if item.proposal else "{}"}
        imported += connection.execute(
            f"INSERT OR IGNORE INTO captures ({', '.join(values)}) VALUES ({','.join('?' for _ in values)})",
            tuple(values.values()),
        ).rowcount
    return imported
