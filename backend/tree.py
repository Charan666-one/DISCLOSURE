"""In-memory hierarchy helpers.

The tracker stores nodes as an adjacency list.  Loading every node once and
building the tree in Python replaces the previous per-node query pattern
(children were queried twice per node plus a dependency count), turning an
O(N) number of SQLite round-trips into a constant number per request.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from typing import Any, Iterable

NODE_ORDER = "ORDER BY position, created_at, id"


def json_value(value: str | None) -> Any:
    return None if value is None else json.loads(value)


class NodeTree:
    """A snapshot of the node table with calculated progress."""

    def __init__(
        self,
        rows: Iterable[sqlite3.Row],
        dependency_counts: dict[str, int],
        aggregation: str = "equal",
    ) -> None:
        self.aggregation = aggregation
        self.rows: dict[str, sqlite3.Row] = {}
        self.children: dict[str | None, list[sqlite3.Row]] = defaultdict(list)
        for row in rows:
            self.rows[row["id"]] = row
            self.children[row["parent_id"]].append(row)
        self.dependency_counts = dependency_counts
        self._progress: dict[str, float] = {}

    @classmethod
    def load(cls, connection: sqlite3.Connection, aggregation: str = "equal") -> "NodeTree":
        rows = connection.execute(f"SELECT * FROM nodes {NODE_ORDER}").fetchall()
        counts = {
            row[0]: row[1]
            for row in connection.execute(
                """SELECT node_id, COUNT(*) FROM (
                       SELECT source_id AS node_id FROM dependencies
                       UNION ALL
                       SELECT target_id AS node_id FROM dependencies
                   ) GROUP BY node_id"""
            )
        }
        return cls(rows, counts, aggregation)

    # ------------------------------------------------------------------ progress
    def progress(self, node_id: str) -> float:
        if node_id in self._progress:
            return self._progress[node_id]
        # Iterative post-order so very deep trees never hit the recursion limit.
        stack: list[tuple[str, bool]] = [(node_id, False)]
        while stack:
            current, expanded = stack.pop()
            if current in self._progress:
                continue
            row = self.rows[current]
            if row["progress_override"] is not None:
                self._progress[current] = float(row["progress_override"])
                continue
            counted = [
                child for child in self.children.get(current, []) if child["status"] != "cancelled"
            ]
            if row["status"] == "completed" or not counted:
                self._progress[current] = 100.0 if row["status"] == "completed" else 0.0
                continue
            if not expanded:
                stack.append((current, True))
                stack.extend(
                    (child["id"], False)
                    for child in counted
                    if child["id"] not in self._progress
                )
                continue
            values = [self._progress[child["id"]] for child in counted]
            if self.aggregation == "weighted":
                weights = [child["priority"] for child in counted]
                result = sum(v * w for v, w in zip(values, weights)) / sum(weights)
            else:
                result = sum(values) / len(values)
            self._progress[current] = round(result, 2)
        return self._progress[node_id]

    # ------------------------------------------------------------- serialization
    def serialize_row(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "title": row["title"],
            "description": row["description"],
            "node_type": row["node_type"],
            "parent_id": row["parent_id"],
            "position": row["position"],
            "status": row["status"],
            "progress_override": row["progress_override"],
            "progress": self.progress(row["id"]),
            "priority": row["priority"],
            "start_date": row["start_date"],
            "due_date": row["due_date"],
            "tags": json_value(row["tags"]),
            "notes": row["notes"],
            "attachments": json_value(row["attachments"]),
            "metadata": json_value(row["metadata"]),
            "canvas_x": row["canvas_x"],
            "canvas_y": row["canvas_y"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "dependency_count": self.dependency_counts.get(row["id"], 0),
        }

    def serialize(self, node_id: str, include_children: bool = True) -> dict[str, Any]:
        root = self.serialize_row(self.rows[node_id])
        if not include_children:
            return root
        stack = [root]
        while stack:
            current = stack.pop()
            current["children"] = [
                self.serialize_row(child) for child in self.children.get(current["id"], [])
            ]
            stack.extend(current["children"])
        return root

    def roots(self) -> list[dict[str, Any]]:
        return [self.serialize(row["id"]) for row in self.children.get(None, [])]

    # ------------------------------------------------------------------ queries
    def subtree_ids(self, node_id: str) -> list[str]:
        result: list[str] = []
        stack = [node_id]
        while stack:
            current = stack.pop()
            result.append(current)
            stack.extend(child["id"] for child in self.children.get(current, []))
        return result

    def project_of(self, node_id: str) -> str:
        current = self.rows[node_id]
        seen = {current["id"]}
        while current["parent_id"] is not None and current["parent_id"] in self.rows:
            current = self.rows[current["parent_id"]]
            if current["id"] in seen:
                break
            seen.add(current["id"])
        return current["id"]

    def path(self, node_id: str) -> list[str]:
        titles: list[str] = []
        current: sqlite3.Row | None = self.rows.get(node_id)
        seen: set[str] = set()
        while current is not None and current["id"] not in seen:
            seen.add(current["id"])
            titles.append(current["title"])
            current = self.rows.get(current["parent_id"]) if current["parent_id"] else None
        return list(reversed(titles))
