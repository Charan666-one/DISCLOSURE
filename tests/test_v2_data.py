"""V2 data layer: migration of V1 databases, dependency integrity, completion
timestamps and the work-item progress calculation."""

import sqlite3

from backend import main
from backend.tree import NodeTree

V1_SCHEMA = """
CREATE TABLE nodes (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
    node_type TEXT NOT NULL DEFAULT 'goal', parent_id TEXT REFERENCES nodes(id) ON DELETE CASCADE,
    position INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'not_started',
    progress_override REAL, priority INTEGER NOT NULL DEFAULT 3, start_date TEXT, due_date TEXT,
    tags TEXT NOT NULL DEFAULT '[]', notes TEXT NOT NULL DEFAULT '', attachments TEXT NOT NULL DEFAULT '[]',
    metadata TEXT NOT NULL DEFAULT '{}', canvas_x REAL, canvas_y REAL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE dependencies (
    source_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    target_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    kind TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(source_id, target_id, kind)
);
CREATE TABLE events (
    id TEXT PRIMARY KEY, node_id TEXT REFERENCES nodes(id) ON DELETE SET NULL, node_title TEXT NOT NULL,
    event_type TEXT NOT NULL, from_value TEXT, to_value TEXT, note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
);
"""


def create_node(client, title, **values):
    response = client.post("/api/nodes", json={"title": title, **values})
    assert response.status_code == 201, response.text
    return response.json()


def find(nodes, node_id):
    for node in nodes:
        if node["id"] == node_id:
            return node
        found = find(node["children"], node_id)
        if found:
            return found
    return None


# ---------------------------------------------------------------- migration
def test_v1_database_is_migrated_in_place_without_losing_data(tmp_path, monkeypatch):
    database = tmp_path / "v1.db"
    monkeypatch.setenv("GOAL_TRACKER_DB", str(database))
    with sqlite3.connect(database) as connection:
        connection.executescript(V1_SCHEMA)
        rows = [
            ("p", "Thesis", None, 0, "in_progress", '{"source":"manual"}'),
            ("a", "Read papers", "p", 0, "completed", '{"estimated_days":2}'),
            ("b", "Write intro", "p", 1, "not_started", "{}"),
        ]
        for node_id, title, parent, position, status, metadata in rows:
            connection.execute(
                """INSERT INTO nodes (id,title,parent_id,position,status,metadata,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (node_id, title, parent, position, status, metadata, "2026-01-01T00:00:00+00:00",
                 "2026-01-05T00:00:00+00:00"),
            )
        connection.execute("INSERT INTO dependencies VALUES ('b','a','depends_on','2026-01-02T00:00:00+00:00')")
        connection.execute(
            """INSERT INTO events VALUES ('e1','a','Read papers','status.changed','"in_progress"','"completed"','',
               '2026-01-03T00:00:00+00:00')"""
        )

    main.initialize_database()
    main.initialize_database()  # idempotent
    with main.connect() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 2
        tree = NodeTree.load(connection)
        assert [tree.rows[i]["title"] for i in ("p", "a", "b")] == ["Thesis", "Read papers", "Write intro"]
        # Completion time is backfilled from the status-change event.
        assert tree.rows["a"]["completed_at"] == "2026-01-03T00:00:00+00:00"
        assert tree.rows["b"]["completed_at"] is None
        assert tree.rows["a"]["metadata"] == '{"estimated_days":2}'
        assert connection.execute("SELECT COUNT(*) FROM dependencies").fetchone()[0] == 1
        for table in ("journal_entries", "plan_items", "weekly_goals"):
            assert connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


# ------------------------------------------------------- dependency integrity
def test_mixed_depends_on_and_blocks_cycles_are_rejected(client):
    project = create_node(client, "Project")
    a = create_node(client, "Design", parent_id=project["id"])
    b = create_node(client, "Build", parent_id=project["id"])
    c = create_node(client, "Test", parent_id=project["id"])
    # Build depends on Design; Test depends on Build.
    assert client.post(f"/api/nodes/{b['id']}/dependencies", json={"target_id": a["id"]}).status_code == 201
    assert client.post(f"/api/nodes/{c['id']}/dependencies", json={"target_id": b["id"]}).status_code == 201
    # "Test blocks Design" means Design needs Test: a cycle through mixed kinds.
    response = client.post(f"/api/nodes/{c['id']}/dependencies", json={"target_id": a["id"], "kind": "blocks"})
    assert response.status_code == 409 and "cycle" in response.json()["detail"]
    # "Design depends on Test" via blocks the other way round is the same cycle.
    response = client.post(f"/api/nodes/{a['id']}/dependencies", json={"target_id": c["id"]})
    assert response.status_code == 409
    # A plain relation is never an ordering constraint.
    assert client.post(f"/api/nodes/{a['id']}/dependencies",
                       json={"target_id": c["id"], "kind": "related"}).status_code == 201


def test_prerequisites_between_parent_and_child_are_rejected(client):
    project = create_node(client, "Project")
    phase = create_node(client, "Phase", parent_id=project["id"])
    task = create_node(client, "Task", parent_id=phase["id"])
    for source, target in ((task, phase), (phase, task), (task, project)):
        response = client.post(f"/api/nodes/{source['id']}/dependencies", json={"target_id": target["id"]})
        assert response.status_code == 409 and "parent or child" in response.json()["detail"]
    # Related links between parent and child are fine.
    assert client.post(f"/api/nodes/{task['id']}/dependencies",
                       json={"target_id": phase["id"], "kind": "related"}).status_code == 201


def test_moving_a_block_under_its_prerequisite_is_rejected(client):
    project = create_node(client, "Project")
    design = create_node(client, "Design", parent_id=project["id"])
    build = create_node(client, "Build", parent_id=project["id"])
    step = create_node(client, "Step", parent_id=build["id"])
    assert client.post(f"/api/nodes/{step['id']}/dependencies", json={"target_id": design["id"]}).status_code == 201
    response = client.patch(f"/api/nodes/{build['id']}", json={"parent_id": design["id"]})
    assert response.status_code == 409 and "prerequisites" in response.json()["detail"]
    other = create_node(client, "Other", parent_id=project["id"])
    assert client.patch(f"/api/nodes/{build['id']}", json={"parent_id": other["id"]}).status_code == 200


# ------------------------------------------------------ completion timestamp
def test_completion_time_is_set_and_cleared(client):
    project = create_node(client, "Project")
    task = create_node(client, "Task", parent_id=project["id"])
    assert task["completed_at"] is None
    done = client.patch(f"/api/nodes/{task['id']}", json={"status": "completed"}).json()
    assert done["completed_at"]
    reopened = client.patch(f"/api/nodes/{task['id']}", json={"status": "in_progress"}).json()
    assert reopened["completed_at"] is None
    client.post("/api/bulk/status", json={"changes": [{"id": task["id"], "status": "completed"}]})
    assert client.get(f"/api/nodes/{task['id']}").json()["completed_at"]
    created_done = create_node(client, "Already done", parent_id=project["id"], status="completed")
    assert created_done["completed_at"]


def test_effort_fields_round_trip_and_validate(client):
    task = create_node(client, "Task", estimate_hours=6, actual_hours=2.5)
    assert (task["estimate_hours"], task["actual_hours"]) == (6, 2.5)
    updated = client.patch(f"/api/nodes/{task['id']}", json={"actual_hours": 7}).json()
    assert updated["actual_hours"] == 7
    assert client.patch(f"/api/nodes/{task['id']}", json={"estimate_hours": -1}).status_code == 422


# ------------------------------------------------------------ progress maths
def test_work_item_progress_counts_each_leaf_once(client):
    project = create_node(client, "Project")
    # Phase A: 1 leaf task, done. Phase B: 3 leaf tasks (one nested deeper), 1 done.
    a = create_node(client, "A", parent_id=project["id"])
    create_node(client, "A1", parent_id=a["id"], status="completed")
    b = create_node(client, "B", parent_id=project["id"])
    create_node(client, "B1", parent_id=b["id"], status="completed")
    b2 = create_node(client, "B2", parent_id=b["id"])
    create_node(client, "B2a", parent_id=b2["id"])
    create_node(client, "B2b", parent_id=b2["id"])
    create_node(client, "B3", parent_id=b["id"], status="cancelled")  # ignored

    leaves = find(client.get("/api/nodes?aggregation=leaves").json(), project["id"])
    equal = find(client.get("/api/nodes?aggregation=equal").json(), project["id"])
    # Work items: 2 of 4 leaves done = 50%. Equal branches: (100 + (100+0)/2)/2 = 75%.
    assert leaves["progress"] == 50
    assert equal["progress"] == 75
    assert find([leaves], b["id"])["progress"] == round(100 / 3, 2)

    # Completing a branch counts all its leaves as done.
    client.patch(f"/api/nodes/{b2['id']}", json={"status": "completed"})
    assert find(client.get("/api/nodes?aggregation=leaves").json(), project["id"])["progress"] == 100

    with main.connect() as connection:
        assert NodeTree.load(connection, "leaves").work_items(project["id"]) == (4, 4)


def test_work_item_progress_uses_manual_percentage_on_leaves_only(client):
    project = create_node(client, "Project", progress_override=90)
    leaf = create_node(client, "Leaf", parent_id=project["id"], progress_override=40)
    create_node(client, "Other leaf", parent_id=project["id"])
    nodes = client.get("/api/nodes?aggregation=leaves").json()
    assert find(nodes, leaf["id"])["progress"] == 40
    assert find(nodes, project["id"])["progress"] == 20  # (40 + 0) / 2; branch override ignored
    assert find(client.get("/api/nodes?aggregation=equal").json(), project["id"])["progress"] == 90
