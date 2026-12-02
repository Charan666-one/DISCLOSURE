import pytest
import sqlite3
from fastapi.testclient import TestClient

from backend import main


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("GOAL_TRACKER_DB", str(tmp_path / "test.db"))
    main.initialize_database()
    with TestClient(main.app) as test_client:
        yield test_client


def create_node(client, title, **values):
    response = client.post("/api/nodes", json={"title": title, **values})
    assert response.status_code == 201
    return response.json()


def test_nested_nodes_aggregate_and_record_status_history(client):
    goal = create_node(client, "Learn Italian")
    first = create_node(client, "Practice", parent_id=goal["id"], priority=1, progress_override=100)
    create_node(client, "Study", parent_id=goal["id"], priority=3, progress_override=0)

    equal_tree = client.get("/api/nodes?aggregation=equal").json()
    weighted_tree = client.get("/api/nodes?aggregation=weighted").json()
    assert equal_tree[0]["progress"] == 50
    assert weighted_tree[0]["progress"] == 25

    updated = client.patch(f"/api/nodes/{first['id']}", json={"status": "in_progress"})
    assert updated.status_code == 200
    history = client.get(f"/api/nodes/{first['id']}/history").json()
    assert [event["event_type"] for event in history][:2] == ["status.changed", "node.created"]


def test_move_rejects_parent_cycle(client):
    parent = create_node(client, "Parent")
    child = create_node(client, "Child", parent_id=parent["id"])
    response = client.patch(f"/api/nodes/{parent['id']}", json={"parent_id": child["id"]})
    assert response.status_code == 409
    assert response.json()["detail"].startswith("A node cannot be moved")


def test_sibling_order_can_be_changed_and_move_appends(client):
    parent = create_node(client, "Parent")
    first = create_node(client, "First", parent_id=parent["id"])
    second = create_node(client, "Second", parent_id=parent["id"])
    third = create_node(client, "Third", parent_id=parent["id"])
    moved = client.patch(f"/api/nodes/{third['id']}", json={"position": 0})
    assert moved.status_code == 200
    children = client.get("/api/nodes").json()[0]["children"]
    assert [child["title"] for child in children] == ["Third", "First", "Second"]

    other_parent = create_node(client, "Other")
    response = client.patch(f"/api/nodes/{first['id']}", json={"parent_id": other_parent["id"]})
    assert response.status_code == 200
    children = client.get("/api/nodes").json()
    other = next(node for node in children if node["id"] == other_parent["id"])
    assert other["children"][0]["id"] == first["id"]


def test_dependencies_are_distinct_and_cycles_are_rejected(client):
    first = create_node(client, "First")
    second = create_node(client, "Second")
    third = create_node(client, "Third")
    assert client.post(
        f"/api/nodes/{first['id']}/dependencies",
        json={"target_id": second["id"], "kind": "depends_on"},
    ).status_code == 201
    assert client.post(
        f"/api/nodes/{second['id']}/dependencies",
        json={"target_id": third["id"], "kind": "depends_on"},
    ).status_code == 201
    cycle = client.post(
        f"/api/nodes/{third['id']}/dependencies",
        json={"target_id": first["id"], "kind": "depends_on"},
    )
    assert cycle.status_code == 409
    assert "cycle" in cycle.json()["detail"]


def test_deleting_subtree_preserves_event_history(client):
    parent = create_node(client, "Parent")
    child = create_node(client, "Child", parent_id=parent["id"])
    response = client.delete(f"/api/nodes/{parent['id']}")
    assert response.status_code == 204
    assert client.get("/api/nodes").json() == []
    with main.connect() as connection:
        preserved = connection.execute(
            "SELECT node_title, event_type, node_id FROM events WHERE node_title = ?",
            ("Parent",),
        ).fetchall()
    assert any(row["event_type"] == "node.deleted" and row["node_id"] is None for row in preserved)
    assert client.get(f"/api/nodes/{child['id']}").status_code == 404


def test_blank_titles_are_rejected(client):
    response = client.post("/api/nodes", json={"title": "   "})
    assert response.status_code == 422


def test_canvas_coordinates_persist_and_record_history(client):
    node = create_node(client, "Map node", canvas_x=120, canvas_y=240)
    updated = client.patch(
        f"/api/nodes/{node['id']}", json={"canvas_x": 330, "canvas_y": 450}
    )
    assert updated.status_code == 200
    assert (updated.json()["canvas_x"], updated.json()["canvas_y"]) == (330, 450)
    history = client.get(f"/api/nodes/{node['id']}/history").json()
    map_event = next(event for event in history if event["event_type"] == "map.position.changed")
    assert map_event["from_value"] == {"x": 120.0, "y": 240.0}
    assert map_event["to_value"] == {"x": 330, "y": 450}


def test_reset_layout_clears_project_and_descendant_positions(client):
    project = create_node(client, "Project", canvas_x=80, canvas_y=90)
    block = create_node(client, "Block", parent_id=project["id"], canvas_x=300, canvas_y=400)
    response = client.post(f"/api/nodes/{project['id']}/reset-layout")
    assert response.status_code == 200
    assert response.json()["nodes_reset"] == 2
    nodes = client.get("/api/nodes").json()
    assert nodes[0]["canvas_x"] is None
    assert nodes[0]["children"][0]["canvas_y"] is None
    history = client.get(f"/api/nodes/{block['id']}/history").json()
    assert history[0]["event_type"] == "map.layout.reset"


def test_additive_migration_keeps_legacy_node_data(tmp_path, monkeypatch):
    database = tmp_path / "legacy.db"
    monkeypatch.setenv("GOAL_TRACKER_DB", str(database))
    with sqlite3.connect(database) as connection:
        connection.execute(
            """CREATE TABLE nodes (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, parent_id TEXT,
                position INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )"""
        )
        connection.execute(
            "INSERT INTO nodes VALUES (?,?,?,?,?,?)",
            ("legacy-id", "Existing project", None, 0, "created", "updated"),
        )

    main.initialize_database()
    with main.connect() as connection:
        migrated = connection.execute(
            "SELECT id,title,canvas_x,canvas_y FROM nodes WHERE id='legacy-id'"
        ).fetchone()
    assert tuple(migrated) == ("legacy-id", "Existing project", None, None)
