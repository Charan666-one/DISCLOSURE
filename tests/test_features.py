"""Tests for productivity features: progress semantics, trash, agenda, export/import,
session renewal, multi-device sessions, scheduled backups, and query efficiency."""

from datetime import date, datetime, timedelta, timezone
import time

from backend import main
from backend.auth import SESSION_COOKIE, token_digest
from backend.backup import list_backups, prune_backups, run_scheduled_backup
from backend.config import load_settings
from backend.tree import NodeTree

SECRET = "test-session-secret-with-at-least-32-bytes"


def create_node(client, title, **values):
    response = client.post("/api/nodes", json={"title": title, **values})
    assert response.status_code == 201, response.text
    return response.json()


def tree(client):
    response = client.get("/api/nodes")
    assert response.status_code == 200
    return response.json()


# ---------------------------------------------------------------- progress
def test_completed_leaf_counts_as_done_and_cancelled_children_are_ignored(client):
    goal = create_node(client, "Goal")
    done = create_node(client, "Done", parent_id=goal["id"])
    create_node(client, "Open", parent_id=goal["id"])
    dropped = create_node(client, "Dropped", parent_id=goal["id"])

    client.patch(f"/api/nodes/{done['id']}", json={"status": "completed"})
    assert tree(client)[0]["progress"] == 33.33

    client.patch(f"/api/nodes/{dropped['id']}", json={"status": "cancelled"})
    assert tree(client)[0]["progress"] == 50

    # An explicit override still wins over status.
    client.patch(f"/api/nodes/{done['id']}", json={"progress_override": 40})
    assert tree(client)[0]["progress"] == 20

    # Completing the parent marks it fully done.
    client.patch(f"/api/nodes/{goal['id']}", json={"status": "completed"})
    assert tree(client)[0]["progress"] == 100


def test_deep_hierarchy_does_not_hit_recursion_limits(client):
    parent = create_node(client, "Level 0")
    for level in range(1, 150):
        parent = create_node(client, f"Level {level}", parent_id=parent["id"])
    client.patch(f"/api/nodes/{parent['id']}", json={"status": "completed"})
    response = client.get("/api/nodes")
    assert response.status_code == 200
    assert response.json()[0]["progress"] == 100

    # The progress calculation itself is iterative, so even very deep trees work.
    rows = [
        {
            "id": f"n{index}", "parent_id": f"n{index - 1}" if index else None,
            "status": "completed" if index == 5000 else "not_started",
            "progress_override": None, "priority": 3,
        }
        for index in range(5001)
    ]
    assert NodeTree(rows, {}).progress("n0") == 100


def test_listing_tree_uses_constant_number_of_queries(client):
    root = create_node(client, "Root")
    for index in range(30):
        child = create_node(client, f"Child {index}", parent_id=root["id"])
        create_node(client, f"Grandchild {index}", parent_id=child["id"])

    statements = []
    original_connect = main.connect

    def tracing_connect():
        connection = original_connect()
        connection.set_trace_callback(statements.append)
        return connection

    main.connect = tracing_connect
    try:
        assert client.get("/api/nodes").status_code == 200
    finally:
        main.connect = original_connect
    selects = [statement for statement in statements if statement.lstrip().upper().startswith("SELECT")]
    assert len(selects) < 10, selects


# ---------------------------------------------------------------- dates
def test_dates_are_validated_and_normalized(client):
    assert client.post("/api/nodes", json={"title": "Bad", "due_date": "next week"}).status_code == 422
    assert client.post(
        "/api/nodes", json={"title": "Bad", "start_date": "2026-05-02", "due_date": "2026-05-01"}
    ).status_code == 422
    node = create_node(client, "Blank dates", start_date="", due_date="2026-05-01")
    assert node["start_date"] is None and node["due_date"] == "2026-05-01"
    assert client.patch(f"/api/nodes/{node['id']}", json={"due_date": "31/12/2026"}).status_code == 422
    assert client.patch(f"/api/nodes/{node['id']}", json={"due_date": None}).status_code == 200
    assert client.patch(f"/api/nodes/{node['id']}", json={"start_date": "2026-06-01"}).status_code == 200
    assert client.patch(f"/api/nodes/{node['id']}", json={"due_date": "2026-05-01"}).status_code == 422


# ---------------------------------------------------------------- trash
def test_deleted_subtree_can_be_restored_with_ids_dependencies_and_history(client):
    project = create_node(client, "Project")
    other = create_node(client, "Other", parent_id=project["id"])
    branch = create_node(client, "Branch", parent_id=project["id"], tags=["x"], due_date="2027-01-01")
    leaf = create_node(client, "Leaf", parent_id=branch["id"])
    assert client.post(
        f"/api/nodes/{leaf['id']}/dependencies", json={"target_id": other["id"]}
    ).status_code == 201
    client.patch(f"/api/nodes/{leaf['id']}", json={"status": "in_progress"})

    assert client.delete(f"/api/nodes/{branch['id']}").status_code == 204
    trash = client.get("/api/trash").json()
    assert len(trash) == 1
    assert trash[0]["title"] == "Branch" and trash[0]["node_count"] == 2
    assert trash[0]["node_id"] == branch["id"]
    assert trash[0]["parent_exists"] is True

    restored = client.post(f"/api/trash/{trash[0]['event_id']}/restore")
    assert restored.status_code == 200, restored.text
    body = restored.json()
    assert body == {
        "id": branch["id"],
        "project_id": project["id"],
        "nodes_restored": 2,
        "dependencies_restored": 1,
    }
    children = tree(client)[0]["children"]
    assert [child["title"] for child in children] == ["Other", "Branch"]
    restored_branch = children[1]
    assert restored_branch["tags"] == ["x"] and restored_branch["due_date"] == "2027-01-01"
    assert restored_branch["children"][0]["id"] == leaf["id"]
    assert restored_branch["children"][0]["status"] == "in_progress"
    assert client.get(f"/api/nodes/{leaf['id']}").json()["dependencies"][0]["target_id"] == other["id"]

    leaf_history = [event["event_type"] for event in client.get(f"/api/nodes/{leaf['id']}/history").json()]
    assert "status.changed" in leaf_history and "node.created" in leaf_history
    branch_history = [event["event_type"] for event in client.get(f"/api/nodes/{branch['id']}/history").json()]
    assert branch_history[:2] == ["node.restored", "node.deleted"]

    assert client.get("/api/trash").json() == []
    assert client.post(f"/api/trash/{trash[0]['event_id']}/restore").status_code == 409


def test_restore_falls_back_to_project_when_parent_is_gone(client):
    project = create_node(client, "Project")
    child = create_node(client, "Child", parent_id=project["id"])
    client.delete(f"/api/nodes/{child['id']}")
    client.delete(f"/api/nodes/{project['id']}")
    trash = {item["title"]: item for item in client.get("/api/trash").json()}
    assert trash["Child"]["parent_exists"] is False
    response = client.post(f"/api/trash/{trash['Child']['event_id']}/restore")
    assert response.status_code == 200
    assert [root["title"] for root in tree(client)] == ["Child"]
    assert client.post("/api/trash/not-an-event/restore").status_code == 404


# ---------------------------------------------------------------- agenda
def test_agenda_groups_attention_items_across_projects(client):
    today = date(2026, 6, 15)
    alpha = create_node(client, "Alpha")
    beta = create_node(client, "Beta")
    late = create_node(client, "Late", parent_id=alpha["id"], due_date="2026-06-10", priority=5)
    soon = create_node(client, "Soon", parent_id=beta["id"], due_date="2026-06-18")
    create_node(client, "Later", parent_id=beta["id"], due_date="2026-08-01")
    doing = create_node(client, "Doing", parent_id=alpha["id"], status="in_progress")
    stuck = create_node(client, "Stuck", parent_id=beta["id"], status="blocked")
    finished = create_node(client, "Finished", parent_id=alpha["id"], due_date="2026-06-01")
    client.patch(f"/api/nodes/{finished['id']}", json={"status": "completed"})

    response = client.get(f"/api/agenda?today={today.isoformat()}&days=7")
    assert response.status_code == 200
    data = response.json()
    assert [item["id"] for item in data["overdue"]] == [late["id"]]
    assert data["overdue"][0]["project_title"] == "Alpha"
    assert [item["id"] for item in data["due_soon"]] == [soon["id"]]
    assert [item["id"] for item in data["in_progress"]] == [doing["id"]]
    assert [item["id"] for item in data["blocked"]] == [stuck["id"]]
    assert data["stats"]["projects"] == 2
    assert data["stats"]["overdue"] == 1
    assert data["stats"]["completed_this_week"] == 1
    assert data["stats"]["streak_days"] == 0  # 'today' is not the real current date
    assert data["recent_activity"][0]["event_type"] == "status.changed"

    live = client.get("/api/agenda").json()
    assert live["stats"]["streak_days"] == 1
    assert client.get("/api/agenda?today=tomorrow").status_code == 422


# ---------------------------------------------------------------- export/import
def test_export_then_import_creates_independent_copy(client):
    project = create_node(client, "Project", description="desc")
    first = create_node(client, "First", parent_id=project["id"], tags=["a"])
    second = create_node(client, "Second", parent_id=project["id"])
    create_node(client, "Nested", parent_id=second["id"], due_date="2027-02-02")
    client.post(f"/api/nodes/{first['id']}/dependencies", json={"target_id": second["id"]})

    exported = client.get("/api/export")
    assert exported.status_code == 200
    assert "attachment" in exported.headers["content-disposition"]
    data = exported.json()
    assert data["format"] == "disclosure-export"
    assert len(data["nodes"]) == 4 and len(data["dependencies"]) == 1
    assert data["events"]

    imported = client.post("/api/import", json=data)
    assert imported.status_code == 201, imported.text
    result = imported.json()
    assert result["nodes_imported"] == 4 and result["dependencies_imported"] == 1

    roots = tree(client)
    assert [root["title"] for root in roots] == ["Project", "Project"]
    copy = roots[1]
    assert copy["id"] != project["id"] and copy["description"] == "desc"
    assert [child["title"] for child in copy["children"]] == ["First", "Second"]
    assert copy["children"][1]["children"][0]["due_date"] == "2027-02-02"
    assert copy["children"][0]["dependency_count"] == 1


def test_import_rejects_broken_hierarchies(client):
    missing_parent = {"nodes": [{"id": "a", "title": "A", "parent_id": "ghost"}]}
    assert client.post("/api/import", json=missing_parent).status_code == 400
    cycle = {"nodes": [
        {"id": "a", "title": "A", "parent_id": "b"},
        {"id": "b", "title": "B", "parent_id": "a"},
    ]}
    assert client.post("/api/import", json=cycle).status_code == 400
    duplicate = {"nodes": [{"id": "a", "title": "A"}, {"id": "a", "title": "B"}]}
    assert client.post("/api/import", json=duplicate).status_code == 400
    assert client.post("/api/import", json={"format": "other", "nodes": [{"id": "a", "title": "A"}]}).status_code == 400
    assert tree(client) == []


# ---------------------------------------------------------------- sessions
def test_signing_in_on_another_device_keeps_existing_sessions(client, unauthenticated_client):
    from fastapi.testclient import TestClient

    with TestClient(main.app) as second_device:
        csrf = second_device.get("/api/auth/csrf").json()["csrf_token"]
        assert second_device.post(
            "/api/auth/login", json={"password": "test-password"}, headers={"X-CSRF-Token": csrf}
        ).status_code == 200
        assert second_device.get("/api/nodes").status_code == 200
    assert client.get("/api/nodes").status_code == 200


def test_active_session_is_renewed_before_expiry(client):
    digest = token_digest(client.cookies.get(SESSION_COOKIE), SECRET)
    soon = int(time.time()) + 60
    with main.connect() as connection:
        connection.execute("UPDATE auth_sessions SET expires_at = ? WHERE token_hash = ?", (soon, digest))
    response = client.get("/api/nodes")
    assert response.status_code == 200
    assert SESSION_COOKIE in response.headers.get("set-cookie", "")
    with main.connect() as connection:
        expires_at = connection.execute(
            "SELECT expires_at FROM auth_sessions WHERE token_hash = ?", (digest,)
        ).fetchone()[0]
    assert expires_at > soon + 3600


def test_session_renewal_respects_absolute_lifetime(client):
    digest = token_digest(client.cookies.get(SESSION_COOKIE), SECRET)
    now = int(time.time())
    with main.connect() as connection:
        connection.execute(
            "UPDATE auth_sessions SET created_at = ?, expires_at = ? WHERE token_hash = ?",
            (now - 31 * 24 * 3600, now + 60, digest),
        )
    response = client.get("/api/nodes")
    assert response.status_code == 200
    assert SESSION_COOKIE not in response.headers.get("set-cookie", "")


# ---------------------------------------------------------------- backups
def test_scheduled_backup_runs_when_stale_and_prunes_old_copies(client, tmp_path, monkeypatch):
    create_node(client, "Backed up")
    backup_dir = tmp_path / "auto-backups"
    monkeypatch.setenv("GOAL_TRACKER_BACKUP_DIR", str(backup_dir))
    monkeypatch.setenv("GOAL_TRACKER_AUTO_BACKUP_HOURS", "24")
    monkeypatch.setenv("GOAL_TRACKER_BACKUP_RETENTION", "2")
    settings = load_settings()

    backup_dir.mkdir()
    for days_ago in (5, 4, 3):
        stamp = (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y%m%dT%H%M%S.%fZ")
        (backup_dir / f"disclosure-{stamp}.sqlite3").write_bytes(b"old")

    created = run_scheduled_backup(settings)
    assert created is not None
    backups = list_backups(backup_dir)
    assert len(backups) == 2 and backups[0] == created
    # A fresh backup exists, so the next run is skipped.
    assert run_scheduled_backup(settings) is None

    monkeypatch.setenv("GOAL_TRACKER_AUTO_BACKUP_HOURS", "0")
    assert run_scheduled_backup(load_settings()) is None
    assert prune_backups(backup_dir, 1) == [backups[1]]


def test_invalid_numeric_settings_are_rejected(monkeypatch):
    import pytest

    monkeypatch.setenv("SESSION_TTL_HOURS", "forever")
    with pytest.raises(RuntimeError):
        load_settings()
    monkeypatch.setenv("SESSION_TTL_HOURS", "0")
    with pytest.raises(RuntimeError):
        load_settings()
    monkeypatch.setenv("SESSION_TTL_HOURS", "24")
    assert load_settings().session_ttl_seconds == 86400
