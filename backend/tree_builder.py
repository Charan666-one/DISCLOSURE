"""Validation, construction and persistence of whole project trees.

Used by AI tree generation and by any other batch creation. Nothing here calls
a model: the AI produces a flat draft (``normalize_generated`` repairs and
validates it into a nested proposal), the user reviews and edits it, and
``save_tree`` validates the approved tree again and writes it in one
transaction.

Hierarchy (children) and dependencies (``depends_on``) are separate: a node's
parent is where it sits in the tree; its ``depends_on`` refs are work that must
finish first. A node may never depend on its own ancestor or descendant.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.db import (
    check_dependency,
    get_node,
    insert_node,
    prerequisite_graph,
    project_root,
    reaches,
    record_event,
    utc_now,
)

NODE_TYPES = ("phase", "milestone", "task", "subtask")
RANK = {name: index for index, name in enumerate(NODE_TYPES)}
MAX_GENERATED_NODES = 150
MAX_SAVED_NODES = 400
MAX_DEPTH = 8
REF_PATTERN = re.compile(r"[^A-Za-z0-9_.-]")


# ------------------------------------------------------------ AI draft schema
class GeneratedNode(BaseModel):
    """One node of the model's flat answer (flat lists keep strict schemas simple)."""

    ref: str
    parent_ref: str | None
    type: Literal["phase", "milestone", "task", "subtask"]
    title: str
    description: str
    priority: int
    estimate_hours: float | None
    due_date: str | None
    depends_on: list[str]


class GeneratedTree(BaseModel):
    project_title: str
    overview: str
    objectives: list[str]
    nodes: list[GeneratedNode]
    risks: list[str]


def _day(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        return None


def _clean_ref(value: str, used: set[str]) -> str:
    ref = REF_PATTERN.sub("", (value or "").strip())[:40] or "n"
    candidate, index = ref, 2
    while candidate in used:
        candidate = f"{ref}_{index}"
        index += 1
    return candidate


def _hours(value: float | None) -> float | None:
    if value is None:
        return None
    try:
        hours = float(value)
    except (TypeError, ValueError):
        return None
    return round(min(max(hours, 0.0), 10000.0), 1) if hours > 0 else None


def normalize_generated(raw: GeneratedTree, start: str | None, deadline: str | None) -> dict[str, Any]:
    """Repair and validate the model's draft into a nested, consistent proposal.

    Returns the proposal plus ``warnings`` describing every repair, so the user
    sees what was changed. Raises ValueError when nothing usable remains.
    """
    warnings: list[str] = []
    used: set[str] = set()
    nodes: dict[str, dict[str, Any]] = {}
    original_refs: dict[str, str] = {}
    order: list[str] = []
    for item in raw.nodes:
        title = " ".join(item.title.split())[:300]
        if not title:
            warnings.append("Dropped a node without a title")
            continue
        if len(order) >= MAX_GENERATED_NODES:
            warnings.append(f"Kept the first {MAX_GENERATED_NODES} nodes")
            break
        if item.ref in original_refs:
            warnings.append(f"Renamed duplicate id {item.ref!r}")
        ref = _clean_ref(item.ref, used)
        used.add(ref)
        original_refs.setdefault(item.ref, ref)
        nodes[ref] = {
            "ref": ref,
            "_parent": item.parent_ref,
            "type": item.type,
            "title": title,
            "description": item.description.strip()[:2000],
            "priority": min(5, max(1, int(item.priority))) if isinstance(item.priority, int) else 3,
            "estimate_hours": _hours(item.estimate_hours),
            "due_date": _day(item.due_date),
            "_depends": list(item.depends_on),
            "children": [],
        }
        order.append(ref)
    if not order:
        raise ValueError("The AI returned no usable nodes")

    # Parents: unknown parents become top level; a parent chain that loops is cut.
    parent_of: dict[str, str | None] = {}
    for ref in order:
        wanted = nodes[ref]["_parent"]
        parent = original_refs.get(wanted) if wanted else None
        if wanted and parent is None:
            warnings.append(f"{nodes[ref]['title']!r} referred to a missing parent; moved to the top level")
        if parent == ref:
            parent = None
        parent_of[ref] = parent
    for ref in order:
        seen, current = {ref}, parent_of[ref]
        while current is not None:
            if current in seen:
                warnings.append(f"Broke a parent loop at {nodes[ref]['title']!r}")
                parent_of[ref] = None
                break
            seen.add(current)
            current = parent_of[current]

    # Depth and type hierarchy, walking top-down in list order.
    roots: list[str] = []
    depth: dict[str, int] = {}

    def resolve_depth(ref: str) -> int:
        chain = []
        current: str | None = ref
        while current is not None and current not in depth:
            chain.append(current)
            current = parent_of[current]
        base = depth[current] if current is not None else -1
        for item in reversed(chain):
            base += 1
            depth[item] = base
        return depth[ref]

    for ref in order:
        resolve_depth(ref)
    for ref in sorted(order, key=lambda item: depth[item]):
        parent = parent_of[ref]
        if parent is not None and depth[ref] >= MAX_DEPTH:
            # Too deep: attach to the deepest allowed ancestor.
            ancestor = parent
            while depth[ancestor] >= MAX_DEPTH - 1:
                ancestor = parent_of[ancestor]
            parent_of[ref] = ancestor
            depth[ref] = depth[ancestor] + 1
            warnings.append(f"Moved {nodes[ref]['title']!r} up: the tree was too deep")
            parent = ancestor
        node = nodes[ref]
        if parent is None:
            roots.append(ref)
            continue
        parent_rank = RANK[nodes[parent]["type"]]
        if RANK[node["type"]] <= parent_rank and not (node["type"] == "subtask" and parent_rank == RANK["subtask"]):
            node["type"] = NODE_TYPES[min(parent_rank + 1, len(NODE_TYPES) - 1)]
        nodes[parent]["children"].append(node)
    # Keep list order for roots and children (the model lists execution order).
    position = {ref: index for index, ref in enumerate(order)}
    for node in nodes.values():
        node["children"].sort(key=lambda child: position[child["ref"]])
    roots.sort(key=lambda ref: position[ref])

    # Dates: inside [start, deadline] and never after the parent's due date.
    def clamp_dates(node: dict[str, Any], ceiling: str | None) -> None:
        due = node["due_date"]
        if due and start and due < start:
            due = start
        if due and ceiling and due > ceiling:
            due = ceiling
        node["due_date"] = due
        for child in node["children"]:
            clamp_dates(child, due or ceiling)

    for ref in roots:
        clamp_dates(nodes[ref], deadline)

    # Dependencies: known refs only, never self/ancestor/descendant, never cycles.
    ancestors_of: dict[str, set[str]] = {}
    for ref in order:
        chain, current = set(), parent_of[ref]
        while current is not None:
            chain.add(current)
            current = parent_of[current]
        ancestors_of[ref] = chain
    needs: dict[str, set[str]] = {}
    dropped = 0
    for ref in order:
        resolved: list[str] = []
        for wanted in nodes[ref]["_depends"]:
            target = original_refs.get(wanted)
            if (
                target is None or target == ref or target in resolved
                or target in ancestors_of[ref] or ref in ancestors_of[target]
                or reaches(needs, target, ref)
            ):
                dropped += 1
                continue
            resolved.append(target)
            needs.setdefault(ref, set()).add(target)
        nodes[ref]["depends_on"] = resolved
    if dropped:
        warnings.append(f"Removed {dropped} invalid or circular dependency link{'s' if dropped != 1 else ''}")

    for node in nodes.values():
        node.pop("_parent", None)
        node.pop("_depends", None)
    counts = {name: sum(1 for node in nodes.values() if node["type"] == name) for name in NODE_TYPES}
    return {
        "project": {
            "title": " ".join(raw.project_title.split())[:300] or "New project",
            "overview": raw.overview.strip()[:2000],
            "objectives": [item.strip()[:300] for item in raw.objectives if item.strip()][:6],
            "risks": [item.strip()[:400] for item in raw.risks if item.strip()][:5],
        },
        "nodes": [nodes[ref] for ref in roots],
        "stats": {
            "total": len(order),
            "by_type": counts,
            "dependencies": sum(len(node["depends_on"]) for node in nodes.values()),
            "estimate_hours": round(sum(node["estimate_hours"] or 0 for node in nodes.values()
                                        if not node["children"]), 1),
        },
        "warnings": list(dict.fromkeys(warnings)),
        "start_date": start,
        "due_date": deadline,
    }


# --------------------------------------------------------- approved tree input
class TreeNodeIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    ref: str = Field(min_length=1, max_length=60)
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(default="", max_length=5000)
    type: str = Field(default="task", min_length=1, max_length=80)
    priority: int = Field(default=3, ge=1, le=5)
    estimate_hours: float | None = Field(default=None, ge=0, le=100000)
    start_date: str | None = None
    due_date: str | None = None
    depends_on: list[str] = Field(default_factory=list, max_length=50)
    children: list["TreeNodeIn"] = Field(default_factory=list, max_length=200)

    @field_validator("start_date", "due_date")
    @classmethod
    def iso(cls, value: str | None) -> str | None:
        if value in (None, ""):
            return None
        day = _day(value)
        if day is None:
            raise ValueError("dates must use the YYYY-MM-DD format")
        return day


class ProjectIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(default="", max_length=5000)
    start_date: str | None = None
    due_date: str | None = None

    @field_validator("start_date", "due_date")
    @classmethod
    def iso(cls, value: str | None) -> str | None:
        return TreeNodeIn.iso(value)


class TreeApplyPayload(BaseModel):
    """An approved tree: either a new project, or new blocks under an existing block."""

    model_config = ConfigDict(extra="forbid")
    project: ProjectIn | None = None
    parent_id: str | None = Field(default=None, max_length=200)
    nodes: list[TreeNodeIn] = Field(min_length=1, max_length=200)
    source: Literal["ai", "manual", "import"] = "ai"


def flatten(nodes: list[TreeNodeIn]) -> list[tuple[TreeNodeIn, TreeNodeIn | None, int]]:
    """(node, parent, depth) in tree order; iterative so deep input cannot overflow."""
    result = []
    stack = [(node, None, 0) for node in reversed(nodes)]
    while stack:
        node, parent, depth = stack.pop()
        result.append((node, parent, depth))
        stack.extend((child, node, depth + 1) for child in reversed(node.children))
    return result


def validate_tree(payload: TreeApplyPayload) -> list[tuple[TreeNodeIn, TreeNodeIn | None, int]]:
    """Reject inconsistent input with a clear 422 before anything is written."""
    if (payload.project is None) == (payload.parent_id is None):
        raise HTTPException(status_code=422, detail="Save the tree as a new project or under one existing block")
    flat = flatten(payload.nodes)
    if len(flat) > MAX_SAVED_NODES:
        raise HTTPException(status_code=422, detail=f"A tree can hold at most {MAX_SAVED_NODES} blocks at once")
    refs: dict[str, TreeNodeIn] = {}
    for node, _, depth in flat:
        if depth >= MAX_DEPTH + 4:
            raise HTTPException(status_code=422, detail="The tree is nested too deeply")
        if node.ref in refs:
            raise HTTPException(status_code=422, detail=f"Duplicate block reference {node.ref!r}")
        if not node.title.strip():
            raise HTTPException(status_code=422, detail="Every block needs a title")
        if node.start_date and node.due_date and node.start_date > node.due_date:
            raise HTTPException(status_code=422, detail=f"{node.title!r} starts after its due date")
        refs[node.ref] = node
    ancestors: dict[str, set[str]] = {}
    for node, parent, _ in flat:
        ancestors[node.ref] = (ancestors[parent.ref] | {parent.ref}) if parent else set()
    needs: dict[str, set[str]] = {}
    for node, _, _ in flat:
        for target in node.depends_on:
            if target not in refs:
                raise HTTPException(status_code=422, detail=f"{node.title!r} depends on an unknown block")
            if target == node.ref or target in ancestors[node.ref] or node.ref in ancestors[target]:
                raise HTTPException(status_code=422,
                                    detail=f"{node.title!r} cannot depend on itself, its parent or its child")
            if reaches(needs, target, node.ref):
                raise HTTPException(status_code=422, detail="The dependencies form a cycle")
            needs.setdefault(node.ref, set()).add(target)
    return flat


def save_tree(connection: sqlite3.Connection, payload: TreeApplyPayload) -> dict[str, Any]:
    """Write an approved tree in the caller's transaction; returns the created IDs."""
    flat = validate_tree(payload)
    now = utc_now()
    note = "ai tree" if payload.source == "ai" else payload.source
    if payload.project is not None:
        project = payload.project
        root_id = insert_node(
            connection, title=project.title.strip(), description=project.description, node_type="project",
            parent_id=None, start_date=project.start_date, due_date=project.due_date,
            metadata={"source": payload.source}, created_at=now, updated_at=now,
        )
        record_event(connection, root_id, project.title.strip(), "node.created",
                     to_value={"title": project.title.strip(), "node_type": "project"}, note=note)
        project_id = root_id
    else:
        parent = get_node(connection, payload.parent_id)
        root_id = parent["id"]
        project_id = project_root(connection, root_id)
    ids: dict[str, str] = {}
    next_child: dict[str, int] = {}
    for node, parent, _ in flat:
        parent_id = ids[parent.ref] if parent else root_id
        if parent_id not in next_child:
            next_child[parent_id] = connection.execute(
                "SELECT COALESCE(MAX(position), -1) + 1 FROM nodes WHERE parent_id = ?", (parent_id,)
            ).fetchone()[0]
        title = node.title.strip()
        ids[node.ref] = insert_node(
            connection, title=title, description=node.description.strip(), node_type=node.type.strip().lower(),
            parent_id=parent_id, position=next_child[parent_id], priority=node.priority,
            start_date=node.start_date, due_date=node.due_date, estimate_hours=node.estimate_hours,
            metadata={"source": payload.source}, created_at=now, updated_at=now,
        )
        next_child[parent_id] += 1
        record_event(connection, ids[node.ref], title, "node.created",
                     to_value={"title": title, "parent_id": parent_id, "node_type": node.type}, note=note)
    graph = prerequisite_graph(connection)
    edges = 0
    for node, _, _ in flat:
        for target in node.depends_on:
            check_dependency(connection, ids[node.ref], ids[target], "depends_on", needs=graph)
            connection.execute(
                "INSERT OR IGNORE INTO dependencies (source_id, target_id, kind, created_at) VALUES (?,?,?,?)",
                (ids[node.ref], ids[target], "depends_on", now),
            )
            graph.setdefault(ids[node.ref], set()).add(ids[target])
            edges += 1
    return {
        "project_id": project_id,
        "root_id": root_id,
        "created": [ids[node.ref] for node, _, _ in flat],
        "ids": ids,
        "count": len(flat) + (1 if payload.project is not None else 0),
        "dependencies": edges,
    }
