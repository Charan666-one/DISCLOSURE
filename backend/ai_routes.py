"""HTTP endpoints for the two main AI operations and the AI Assist tab.

* POST /api/ai/generate-tree: description -> validated tree proposal (not saved).
* POST /api/trees/apply: save an approved tree in one transaction (no AI).
* POST /api/ai/quick-task: one sentence -> one task draft, or a clarification
  question when the place is ambiguous. Falls back to a rules parser.
* POST /api/ai/nodes/{id}/assist: improve description, missing steps,
  blockers, next actions or reorganize (proposals only).
* POST /api/nodes/{id}/reorganize: apply an approved regrouping (no AI).

The AI service only proposes. Every write goes through validated endpoints.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from backend import ai
from backend.db import connect, get_node, insert_node, prerequisite_graph, record_event, utc_now
from backend.insights import parse_quick_add
from backend.tree import NodeTree
from backend.tree_builder import TreeApplyPayload, save_tree
from backend.workspace import DONE_STATUSES, resolve_day, waiting_on

router = APIRouter(prefix="/api")


def _failure(exc: ai.AIError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


# ------------------------------------------------------------ tree generation
class GenerateTreePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str = Field(min_length=10, max_length=4000)
    title: str | None = Field(default=None, max_length=300)
    parent_id: str | None = Field(default=None, max_length=200)
    start_date: str | None = Field(default=None, max_length=10)
    due_date: str | None = Field(default=None, max_length=10)
    hours_per_week: float | None = Field(default=None, gt=0, le=168)
    detail: Literal["compact", "standard", "detailed"] = "standard"
    feedback: str | None = Field(default=None, max_length=1000)
    today: str | None = Field(default=None, max_length=10)
    tz_offset: int = Field(default=0, ge=-840, le=840)


@router.post("/ai/generate-tree")
def generate_tree(payload: GenerateTreePayload) -> dict[str, Any]:
    """Return a proposal only; the user approves it via /api/trees/apply."""
    current, _ = resolve_day(payload.today, payload.tz_offset)
    request = payload.model_dump()
    if payload.parent_id:
        with connect() as connection:
            get_node(connection, payload.parent_id)
            tree = NodeTree.load(connection)
        request["context_path"] = " / ".join(tree.path(payload.parent_id))
        request["existing"] = [tree.rows[node]["title"] for node in tree.subtree_ids(payload.parent_id)[1:]]
    try:
        proposal = ai.generate_tree(request, current)
    except ai.AIError as exc:
        raise _failure(exc) from exc
    proposal["provider"] = ai.served()["label"]
    proposal["notice"] = ai.served()["notice"]
    proposal["parent_id"] = payload.parent_id
    return proposal


@router.post("/trees/apply", status_code=201)
def apply_tree(payload: TreeApplyPayload) -> dict[str, Any]:
    """Save an approved tree (AI-generated or not) as one transaction."""
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        return save_tree(connection, payload)


# ------------------------------------------------------------------ quick task
class QuickTaskPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=1000)
    project_id: str | None = Field(default=None, max_length=200)
    selected_id: str | None = Field(default=None, max_length=200)
    use_ai: bool = True
    today: str | None = Field(default=None, max_length=10)
    tz_offset: int = Field(default=0, ge=-840, le=840)


HOURS = re.compile(r"\b(\d+(?:\.\d+)?)\s*(h|hr|hrs|hours?)\b|\b(\d+)\s*(m|min|mins|minutes)\b", re.I)


def _blocks(tree: NodeTree, focus_project: str | None) -> list[dict[str, str]]:
    """Places a task may go: every project, plus the branches of the current project."""
    blocks: list[dict[str, str]] = []
    for root in tree.children.get(None, []):
        if root["node_type"] == "inbox":
            continue
        ids = tree.subtree_ids(root["id"]) if root["id"] == focus_project else [root["id"]]
        for node_id in ids:
            row = tree.rows[node_id]
            if row["status"] in DONE_STATUSES and node_id != root["id"]:
                continue
            if node_id != root["id"] and not tree.children.get(node_id) and len(ids) > 60:
                continue  # very large projects: offer branches, not every leaf
            blocks.append({"id": node_id, "path": " / ".join(tree.path(node_id)), "project_id": root["id"]})
    return blocks[:220]


def _rules_task(text: str, current: date, tree: NodeTree, project_id: str | None,
                selected_id: str | None) -> dict[str, Any]:
    draft = parse_quick_add(text, current)
    title = draft["title"]
    estimate = None
    if match := HOURS.search(title):
        estimate = float(match.group(1)) if match.group(1) else round(int(match.group(3)) / 60, 2)
        title = (title[: match.start()] + title[match.end():]).strip(" ,-")
    target_project = None
    if match := re.search(r"(?<!\w)@([\w-]{2,60})", title):
        wanted = match.group(1).lower().replace("-", " ")
        hits = [row["id"] for row in tree.children.get(None, [])
                if row["node_type"] != "inbox" and row["title"].lower().startswith(wanted)]
        if len(hits) == 1:
            target_project = hits[0]
            title = (title[: match.start()] + title[match.end():]).strip()
    parent = None
    if target_project:
        parent = target_project
    elif selected_id and selected_id in tree.rows:
        parent = selected_id
    elif project_id and project_id in tree.rows:
        parent = project_id
    return {
        "title": " ".join(title.split())[:300] or text.strip()[:300],
        "description": "",
        "node_type": "task",
        "priority": draft["priority"],
        "due_date": draft["due_date"],
        "estimate_hours": estimate,
        "project_id": tree.project_of(parent) if parent else None,
        "parent_id": parent,
        "depends_on": [],
        "placement": "clear" if parent else "none",
        "candidates": [],
        "question": "",
        "plan_today": False,
        "tags": draft["tags"],
    }


def _describe(tree: NodeTree, node_id: str) -> dict[str, Any]:
    return {"id": node_id, "title": tree.rows[node_id]["title"], "path": " / ".join(tree.path(node_id)),
            "project_id": tree.project_of(node_id), "node_type": tree.rows[node_id]["node_type"]}


@router.post("/ai/quick-task")
def quick_task(payload: QuickTaskPayload) -> dict[str, Any]:
    """Draft one task from a sentence. Nothing is saved until the user confirms."""
    current, _ = resolve_day(payload.today, payload.tz_offset)
    with connect() as connection:
        tree = NodeTree.load(connection)
    project_id = tree.project_of(payload.project_id) if payload.project_id in tree.rows else None
    selected = payload.selected_id if payload.selected_id in tree.rows else None
    notice = None
    settings = ai.ai_settings()
    draft = None
    source = "rules"
    if payload.use_ai and settings["enabled"]:
        blocks = _blocks(tree, project_id)
        context = []
        if project_id:
            context.append(f"viewing project {tree.rows[project_id]['title']!r} (id {project_id})")
        if selected and selected != project_id:
            context.append(f"selected block {' / '.join(tree.path(selected))!r} (id {selected})")
            if not any(block["id"] == selected for block in blocks):
                blocks.append({"id": selected, "path": " / ".join(tree.path(selected)),
                               "project_id": tree.project_of(selected)})
        try:
            draft = ai.quick_task(payload.text, current, blocks, "; ".join(context))
            draft["tags"] = []
            source = "ai"
        except ai.AIError as exc:
            notice = f"{exc.detail}. Used the offline parser instead."
    if draft is None:
        draft = _rules_task(payload.text, current, tree, project_id, selected)
    response = {
        "source": source,
        "provider": ai.served()["label"] if source == "ai" else None,
        "notice": notice or (ai.served()["notice"] if source == "ai" else None),
        "draft": draft,
        "needs_clarification": draft["placement"] == "ambiguous",
        "question": draft["question"],
        "candidates": [_describe(tree, cid) for cid in draft["candidates"] if cid in tree.rows],
        "parent": _describe(tree, draft["parent_id"]) if draft["parent_id"] else None,
        "depends_on": [_describe(tree, cid) for cid in draft["depends_on"] if cid in tree.rows],
    }
    return response


# ---------------------------------------------------------------- assist tab
class AssistPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["improve_description", "missing_steps", "blockers", "next_actions", "reorganize"]
    guidance: str = Field(default="", max_length=1000)
    today: str | None = Field(default=None, max_length=10)
    tz_offset: int = Field(default=0, ge=-840, le=840)


def _assist_context(tree: NodeTree, needs: dict[str, set[str]], node_id: str) -> dict[str, Any]:
    row = tree.rows[node_id]
    outline, ids, open_ids = [], [], []
    stack = [(node_id, 0)]
    while stack and len(outline) < 120:
        current, depth = stack.pop()
        item = tree.rows[current]
        ids.append(current)
        if item["status"] not in DONE_STATUSES and current != node_id:
            if not tree.children.get(current) and not waiting_on(tree, needs, current):
                open_ids.append(current)
        waits = waiting_on(tree, needs, current)
        suffix = f" | waiting for {', '.join(tree.rows[w]['title'] for w in waits[:2])}" if waits else ""
        due = f" | due {item['due_date']}" if item["due_date"] else ""
        outline.append(f"{'  ' * depth}{current} | {item['node_type']} | {item['status']} | {item['title']}{due}{suffix}")
        stack.extend((child["id"], depth + 1) for child in reversed(tree.children.get(current, [])))
    if not open_ids and row["status"] not in DONE_STATUSES:
        open_ids.append(node_id)
    return {
        "id": node_id,
        "path": " / ".join(tree.path(node_id)),
        "node_type": row["node_type"],
        "status": row["status"],
        "priority": row["priority"],
        "due_date": row["due_date"],
        "description": row["description"],
        "prerequisites": [tree.rows[other]["title"] for other in needs.get(node_id, ()) if other in tree.rows],
        "outline": outline,
        "ids": ids,
        "open_ids": open_ids,
        "child_ids": [child["id"] for child in tree.children.get(node_id, [])],
    }


@router.post("/ai/nodes/{node_id}/assist")
def assist(node_id: str, payload: AssistPayload) -> dict[str, Any]:
    current, _ = resolve_day(payload.today, payload.tz_offset)
    with connect() as connection:
        get_node(connection, node_id)
        tree = NodeTree.load(connection)
        needs = prerequisite_graph(connection)
    context = _assist_context(tree, needs, node_id)
    if payload.action == "reorganize" and len(context["child_ids"]) < 2:
        raise HTTPException(status_code=422, detail="Reorganize needs a block with at least two sub-blocks")
    try:
        result = ai.assist(payload.action, context, payload.guidance.strip(), current)
    except ai.AIError as exc:
        raise _failure(exc) from exc
    titles = {item: tree.rows[item]["title"] for item in context["ids"]}
    result["titles"] = titles
    result["provider"] = ai.served()["label"]
    result["notice"] = ai.served()["notice"]
    return result


# ------------------------------------------------------- apply reorganization
class GroupIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(default="", max_length=2000)
    node_type: str = Field(default="milestone", min_length=1, max_length=80)
    child_ids: list[str] = Field(min_length=1, max_length=200)


class ReorganizePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    groups: list[GroupIn] = Field(default_factory=list, max_length=10)
    order: list[str] = Field(min_length=1, max_length=220)  # group titles and direct child ids


@router.post("/nodes/{node_id}/reorganize")
def reorganize(node_id: str, payload: ReorganizePayload) -> dict[str, Any]:
    """Group and reorder direct children in one transaction (undo: Ctrl+Z restores via history)."""
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        parent = get_node(connection, node_id)
        children = [row["id"] for row in connection.execute(
            "SELECT id FROM nodes WHERE parent_id = ? ORDER BY position, created_at", (node_id,)
        )]
        child_set = set(children)
        grouped: set[str] = set()
        titles = set()
        for group in payload.groups:
            if group.title.strip() in titles:
                raise HTTPException(status_code=422, detail="Group titles must be different")
            titles.add(group.title.strip())
            for child in group.child_ids:
                if child not in child_set or child in grouped:
                    raise HTTPException(status_code=422, detail="Each sub-block can join one group only")
                grouped.add(child)
        expected = titles | (child_set - grouped)
        if set(payload.order) != expected or len(payload.order) != len(expected):
            raise HTTPException(status_code=409, detail="The sub-blocks changed; reload and try again")
        previous = {child: index for index, child in enumerate(children)}
        group_ids: dict[str, str] = {}
        now = utc_now()
        for position, item in enumerate(payload.order):
            if item in titles:
                group = next(g for g in payload.groups if g.title.strip() == item)
                group_id = insert_node(connection, title=item, description=group.description,
                                       node_type=group.node_type, parent_id=node_id, position=position,
                                       metadata={"source": "ai reorganize"}, created_at=now, updated_at=now)
                group_ids[item] = group_id
                record_event(connection, group_id, item, "node.created",
                             to_value={"title": item, "parent_id": node_id}, note="reorganize")
                for index, child in enumerate(group.child_ids):
                    connection.execute("UPDATE nodes SET parent_id = ?, position = ?, updated_at = ? WHERE id = ?",
                                       (group_id, index, now, child))
                    title = connection.execute("SELECT title FROM nodes WHERE id = ?", (child,)).fetchone()[0]
                    record_event(connection, child, title, "node.moved", from_value=node_id, to_value=group_id,
                                 note="reorganize")
            else:
                connection.execute("UPDATE nodes SET position = ?, updated_at = ? WHERE id = ?",
                                   (position, now, item))
        record_event(connection, node_id, parent["title"], "node.reorganized",
                     to_value={"groups": list(group_ids), "previous_order": list(previous)})
    return {"node_id": node_id, "groups": group_ids, "moved": len(grouped)}
