"""V2 execution endpoints: dependency detail, activity, resume, journal,
daily and weekly planning, and manual quick capture. None of these may call
an AI provider."""

from datetime import date, timedelta

import pytest

from backend import ai

TODAY = date(2026, 3, 10)  # a Tuesday


def create_node(client, title, **values):
    response = client.post("/api/nodes", json={"title": title, **values})
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture(autouse=True)
def no_ai(monkeypatch):
    """Fail loudly if any ordinary operation reaches an AI provider."""
    def forbidden(*args, **kwargs):
        raise AssertionError("ordinary operations must not call an AI model")
    monkeypatch.setattr(ai, "_call", forbidden)


@pytest.fixture
def project(client):
    root = create_node(client, "Forest fire detection", node_type="project")
    research = create_node(client, "Research", node_type="phase", parent_id=root["id"])
    build = create_node(client, "Build", node_type="phase", parent_id=root["id"])
    dataset = create_node(client, "Collect dataset", node_type="task", parent_id=research["id"], priority=4)
    papers = create_node(client, "Read papers", node_type="task", parent_id=research["id"], status="completed")
    train = create_node(client, "Train model", node_type="task", parent_id=build["id"])
    evaluate = create_node(client, "Evaluate model", node_type="task", parent_id=build["id"],
                           due_date=(TODAY - timedelta(days=1)).isoformat())
    client.post(f"/api/nodes/{train['id']}/dependencies", json={"target_id": dataset["id"]})
    client.post(f"/api/nodes/{dataset['id']}/dependencies", json={"target_id": evaluate["id"], "kind": "blocks"})
    return {"root": root, "research": research, "build": build, "dataset": dataset, "papers": papers,
            "train": train, "evaluate": evaluate}


def test_dependency_detail_separates_prerequisites_dependents_and_waiting(client, project):
    detail = client.get(f"/api/nodes/{project['train']['id']}/dependencies").json()
    assert [item["title"] for item in detail["prerequisites"]] == ["Collect dataset"]
    assert detail["waiting"] is True and detail["dependents"] == []
    dataset = client.get(f"/api/nodes/{project['dataset']['id']}/dependencies").json()
    assert {item["title"] for item in dataset["dependents"]} == {"Train model", "Evaluate model"}
    client.patch(f"/api/nodes/{project['dataset']['id']}", json={"status": "completed"})
    assert client.get(f"/api/nodes/{project['train']['id']}/dependencies").json()["waiting"] is False
    assert len(client.get("/api/dependencies").json()) == 2


def test_agenda_lists_blocks_waiting_on_prerequisites(client, project):
    agenda = client.get(f"/api/agenda?today={TODAY}").json()
    waiting = {item["title"]: item["waiting_on"] for item in agenda["waiting"]}
    assert waiting == {"Train model": ["Collect dataset"], "Evaluate model": ["Collect dataset"]}
    assert [item["title"] for item in agenda["overdue"]] == ["Evaluate model"]


def test_activity_merges_history_and_journal(client, project):
    task = project["dataset"]
    client.patch(f"/api/nodes/{task['id']}", json={"status": "in_progress"})
    client.post("/api/journal", json={"node_id": task["id"], "kind": "decision", "body": "Use FLAME dataset"})
    activity = client.get(f"/api/nodes/{task['id']}/activity").json()
    kinds = [item.get("journal_kind") or item["event_type"] for item in activity["items"]]
    assert kinds[0] == "decision" and "status.changed" in kinds and "node.created" in kinds
    whole = client.get(f"/api/nodes/{project['root']['id']}/activity?include_children=true").json()
    assert any(item.get("journal_kind") == "decision" for item in whole["items"])


def test_project_resume_reports_phase_blockers_and_next_action(client, project):
    client.patch(f"/api/nodes/{project['train']['id']}", json={"title": "Train CNN model"})
    resume = client.get(f"/api/projects/{project['root']['id']}/resume?today={TODAY}").json()
    assert resume["current_phase"]["title"] == "Research"
    assert resume["last_active_task"]["title"] == "Train CNN model"
    assert resume["work_items"] == {"done": 1, "total": 4}
    assert resume["progress"] == 25
    reasons = {item["title"]: item["reason"] for item in resume["blockers"]}
    assert reasons["Train CNN model"] == "Waiting for Collect dataset"
    # Collect dataset is the only actionable leaf: the others wait on it.
    assert resume["next_action"]["title"] == "Collect dataset"
    assert resume["next_action"]["reason"] == "High priority"
    child = client.get(f"/api/projects/{project['research']['id']}/resume")
    assert child.status_code == 422


def test_next_actions_prefer_in_progress_then_overdue(client):
    root = create_node(client, "P")
    create_node(client, "Low", parent_id=root["id"], priority=1)
    overdue = create_node(client, "Late", parent_id=root["id"], due_date="2026-03-01")
    active = create_node(client, "Doing", parent_id=root["id"], status="in_progress")
    titles = [item["title"] for item in client.get(f"/api/next-actions?today={TODAY}").json()]
    assert titles[:3] == ["Doing", "Late", "Low"]
    assert active and overdue


def test_journal_crud_and_validation(client, project):
    root = project["root"]
    created = client.post("/api/journal", json={"project_id": root["id"], "kind": "problem", "body": "  GPU OOM  "})
    assert created.status_code == 201 and created.json()["body"] == "GPU OOM"
    entry = created.json()
    updated = client.patch(f"/api/journal/{entry['id']}", json={"kind": "solution", "body": "Batch size 16"}).json()
    assert (updated["kind"], updated["body"]) == ("solution", "Batch size 16")
    assert client.post("/api/journal", json={"body": "nothing"}).status_code == 422
    assert client.post("/api/journal", json={"project_id": project["research"]["id"], "body": "x"}).status_code == 422
    other = create_node(client, "Other project")
    wrong = client.post("/api/journal", json={"project_id": other["id"], "node_id": project["train"]["id"], "body": "x"})
    assert wrong.status_code == 422
    assert len(client.get(f"/api/projects/{root['id']}/journal").json()) == 1
    assert client.get("/api/journal").json()[0]["project_title"] == "Forest fire detection"
    assert client.delete(f"/api/journal/{entry['id']}").status_code == 204
    assert client.get(f"/api/projects/{root['id']}/journal").json() == []


def test_journal_survives_delete_and_restore_and_follows_moves(client, project):
    root = project["root"]
    client.post("/api/journal", json={"project_id": root["id"], "body": "Kick-off notes"})
    client.post("/api/journal", json={"node_id": project["train"]["id"], "body": "Try ResNet"})
    other = create_node(client, "Other project")
    # Moving a block to another project takes its journal entries along.
    client.patch(f"/api/nodes/{project['build']['id']}", json={"parent_id": other["id"]})
    assert [e["body"] for e in client.get(f"/api/projects/{other['id']}/journal").json()] == ["Try ResNet"]
    client.patch(f"/api/nodes/{project['build']['id']}", json={"parent_id": root["id"]})
    assert client.delete(f"/api/nodes/{root['id']}").status_code == 204
    trash = client.get("/api/trash").json()
    assert client.post(f"/api/trash/{trash[0]['event_id']}/restore").status_code == 200
    bodies = sorted(e["body"] for e in client.get(f"/api/projects/{root['id']}/journal").json())
    assert bodies == ["Kick-off notes", "Try ResNet"]
    linked = [e for e in client.get(f"/api/projects/{root['id']}/journal").json() if e["body"] == "Try ResNet"]
    assert linked[0]["node_id"] == project["train"]["id"]


def test_daily_plan_references_blocks_without_copying(client, project):
    day = TODAY.isoformat()
    before = client.get("/api/nodes").json()
    first = client.post("/api/plan/items", json={"node_id": project["dataset"]["id"], "plan_date": day})
    assert first.status_code == 201
    again = client.post("/api/plan/items", json={"node_id": project["dataset"]["id"], "plan_date": day})
    assert again.status_code == 200 and again.json()["plan_item_id"] == first.json()["plan_item_id"]
    client.post("/api/plan/items", json={"node_id": project["train"]["id"], "plan_date": day})
    assert client.get("/api/nodes").json() == before  # hierarchy unchanged
    assert client.post("/api/plan/items", json={"node_id": project["root"]["id"], "plan_date": day}).status_code == 422

    plan = client.get(f"/api/plan/day?date={day}").json()
    assert [item["title"] for item in plan["planned"]] == ["Collect dataset", "Train model"]
    assert plan["focus"]["title"] == "Collect dataset"
    assert [item["title"] for item in plan["overdue"]] == ["Evaluate model"]
    ids = [item["plan_item_id"] for item in plan["planned"]]
    assert client.post("/api/plan/reorder", json={"plan_date": day, "ids": ids[::-1]}).status_code == 200
    assert client.post("/api/plan/reorder", json={"plan_date": day, "ids": ids[:1]}).status_code == 409
    assert client.get(f"/api/plan/day?date={day}").json()["planned"][0]["title"] == "Train model"

    client.patch(f"/api/nodes/{project['dataset']['id']}", json={"status": "completed"})
    tomorrow = (TODAY + timedelta(days=1)).isoformat()
    later = client.get(f"/api/plan/day?date={tomorrow}").json()
    assert [item["title"] for item in later["carryover"]] == ["Train model"]
    moved = client.post("/api/plan/rollover", json={"to_date": tomorrow}).json()
    assert moved["moved"] == 1
    assert [item["title"] for item in client.get(f"/api/plan/day?date={tomorrow}").json()["planned"]] == ["Train model"]

    # Deleting the block removes its plan references.
    item_id = client.get(f"/api/plan/day?date={tomorrow}").json()["planned"][0]["plan_item_id"]
    assert client.delete(f"/api/plan/items/{item_id}").status_code == 204
    assert client.delete(f"/api/plan/items/{item_id}").status_code == 404


def test_completed_today_uses_completion_time(client, project):
    client.patch(f"/api/nodes/{project['dataset']['id']}", json={"status": "completed"})
    plan = client.get("/api/plan/day").json()
    assert "Collect dataset" in [item["title"] for item in plan["completed"]]


def test_weekly_plan_goals_and_summaries(client, project):
    week = client.get(f"/api/plan/week?start={TODAY}").json()
    assert week["week_start"] == "2026-03-09" and len(week["days"]) == 7
    goal = client.post("/api/plan/goals", json={"week_start": TODAY.isoformat(), "title": "Finish research",
                                                "project_id": project["root"]["id"]})
    assert goal.status_code == 201 and goal.json()["week_start"] == "2026-03-09"
    done = client.patch(f"/api/plan/goals/{goal.json()['id']}", json={"done": True}).json()
    assert done["done"] is True
    client.post("/api/plan/items", json={"node_id": project["train"]["id"], "plan_date": "2026-03-11"})
    week = client.get(f"/api/plan/week?start={TODAY}").json()
    assert [g["title"] for g in week["goals"]] == ["Finish research"]
    assert week["planned_count"] == 1 and week["unfinished"][0]["title"] == "Train model"
    summary = {p["title"]: p for p in week["projects"]}["Forest fire detection"]
    assert summary["work_items"] == {"done": 1, "total": 4} and summary["planned_this_week"] == 1
    assert client.delete(f"/api/plan/goals/{goal.json()['id']}").status_code == 204
    assert client.post("/api/plan/goals", json={"week_start": "nope", "title": "x"}).status_code == 422


def test_manual_capture_goes_to_inbox_or_parent(client, project):
    inboxed = client.post("/api/capture", json={"title": "Idea: drone imagery", "priority": 4}).json()
    assert inboxed["inbox"] is True
    again = client.post("/api/capture", json={"title": "Another idea"}).json()
    assert again["project_id"] == inboxed["project_id"]  # one Inbox only
    roots = client.get("/api/nodes").json()
    inbox = [root for root in roots if root["node_type"] == "inbox"]
    assert len(inbox) == 1 and len(inbox[0]["children"]) == 2
    placed = client.post("/api/capture", json={
        "title": "Write evaluation report", "parent_id": project["build"]["id"], "due_date": "2026-03-12",
        "depends_on": [project["evaluate"]["id"]], "plan_date": TODAY.isoformat(), "estimate_hours": 3,
    })
    assert placed.status_code == 201
    node = placed.json()["node"]
    assert node["parent_id"] == project["build"]["id"] and node["estimate_hours"] == 3
    assert client.get(f"/api/nodes/{node['id']}/dependencies").json()["waiting"] is True
    assert any(item["id"] == node["id"] for item in client.get(f"/api/plan/day?date={TODAY}").json()["planned"])
    assert client.get("/api/agenda").json()["stats"]["projects"] == 1  # the Inbox is not a project
    bad = client.post("/api/capture", json={"title": "x", "parent_id": project["build"]["id"],
                                            "depends_on": [project["build"]["id"]]})
    assert bad.status_code == 409  # a block cannot need its own parent
