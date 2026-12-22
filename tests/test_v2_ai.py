"""V2 AI operations: tree generation (validation + preview + batch save),
quick task with clarification and rules fallback, assist actions and the
reorganize apply step. The model is replaced by a scripted fake."""

import pytest

from backend import ai
from backend.tree_builder import GeneratedNode, GeneratedTree, normalize_generated


def node(ref, parent, kind, title, deps=(), due=None, hours=None, priority=3):
    return GeneratedNode(ref=ref, parent_ref=parent, type=kind, title=title, description=f"{title} done",
                         priority=priority, estimate_hours=hours, due_date=due, depends_on=list(deps))


def tree(*nodes):
    return GeneratedTree(project_title="Forest fire detection", overview="Detect fires early.",
                         objectives=["95% recall"], nodes=list(nodes), risks=["Small dataset"])


@pytest.fixture
def scripted(monkeypatch):
    """Enable AI with a fake provider; queue answers per output type."""
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "DISCLOSURE_AI", "DISCLOSURE_AI_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "test-key-not-real")
    answers, calls = {}, []

    def fake_call(output_type, system, prompt, effort, max_tokens=16000, groq_effort=None):
        calls.append({"type": output_type.__name__, "prompt": prompt, "max_tokens": max_tokens})
        answer = answers[output_type.__name__]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(ai, "_call", fake_call)
    return answers, calls


def create_node(client, title, **values):
    response = client.post("/api/nodes", json={"title": title, **values})
    assert response.status_code == 201, response.text
    return response.json()


# --------------------------------------------------------- normalization
def test_normalize_builds_nested_tree_in_execution_order():
    result = normalize_generated(tree(
        node("p1", None, "phase", "Research"),
        node("p1t1", "p1", "task", "Collect dataset", hours=8),
        node("p2", None, "phase", "Build"),
        node("p2t1", "p2", "task", "Train model", deps=["p1t1"], hours=12),
        node("p2t1s1", "p2t1", "subtask", "Tune learning rate", hours=2),
    ), None, None)
    assert [n["title"] for n in result["nodes"]] == ["Research", "Build"]
    train = result["nodes"][1]["children"][0]
    assert train["depends_on"] == ["p1t1"] and train["children"][0]["type"] == "subtask"
    assert result["stats"]["total"] == 5 and result["stats"]["dependencies"] == 1
    assert result["stats"]["estimate_hours"] == 10  # leaves only: 8 + 2, the parent's 12 is not double counted
    assert result["warnings"] == []


def test_normalize_repairs_malformed_output_and_reports_it():
    result = normalize_generated(tree(
        node("a", None, "phase", "Phase A"),
        node("a", None, "phase", "Phase A again"),               # duplicate ref
        node("t", "missing", "task", "Orphan task"),               # unknown parent
        node("m", "a", "phase", "Nested phase"),                  # type under same level
        node("x", "y", "task", "Loop X"), node("y", "x", "task", "Loop Y"),  # parent loop
        node("c1", "a", "task", "Child one", deps=["c2", "a", "nope", "c1"]),
        node("c2", "a", "task", "Child two", deps=["c1"]),        # cycle with c1
        node("blank", "a", "task", "   "),
    ), "2026-03-01", "2026-04-01")
    titles = {n["title"]: n for n in _walk(result["nodes"])}
    assert "Orphan task" in [n["title"] for n in result["nodes"]]
    assert titles["Nested phase"]["type"] == "milestone"
    assert titles["Child one"]["depends_on"] == ["c2"]  # self, parent and unknown refs dropped
    assert titles["Child two"]["depends_on"] == []      # would close a cycle
    assert len({n["ref"] for n in _walk(result["nodes"])}) == result["stats"]["total"] == 8
    text = " ".join(result["warnings"])
    assert "duplicate" in text and "missing parent" in text and "loop" in text and "circular" in text


def test_normalize_clamps_dates_to_window_and_parent():
    result = normalize_generated(tree(
        node("p", None, "phase", "Phase", due="2026-05-30"),
        node("t", "p", "task", "Task", due="2026-06-30"),
        node("e", None, "phase", "Early", due="2025-01-01"),
    ), "2026-03-01", "2026-04-01")
    phase, early = result["nodes"]
    assert phase["due_date"] == "2026-04-01" and phase["children"][0]["due_date"] == "2026-04-01"
    assert early["due_date"] == "2026-03-01"


def test_normalize_rejects_empty_answers():
    with pytest.raises(ValueError):
        normalize_generated(tree(node("a", None, "phase", "  ")), None, None)


def _walk(nodes):
    for item in nodes:
        yield item
        yield from _walk(item["children"])


# -------------------------------------------------------- generate + apply
def test_generate_tree_returns_preview_without_saving(client, scripted):
    answers, calls = scripted
    answers["GeneratedTree"] = tree(node("p1", None, "phase", "Research"),
                                    node("p1t1", "p1", "task", "Collect dataset"))
    before = client.get("/api/nodes").json()
    response = client.post("/api/ai/generate-tree", json={
        "description": "Build an AI forest fire detection app with FastAPI", "due_date": "2026-06-01",
        "today": "2026-03-01", "detail": "compact", "feedback": "fewer phases"})
    assert response.status_code == 200, response.text
    proposal = response.json()
    assert proposal["project"]["title"] == "Forest fire detection" and proposal["provider"] == "Groq"
    assert client.get("/api/nodes").json() == before  # nothing saved
    assert "fewer phases" in calls[0]["prompt"] and "compact" in calls[0]["prompt"]
    bad = client.post("/api/ai/generate-tree", json={"description": "x" * 20, "start_date": "2026-05-01",
                                                     "due_date": "2026-04-01"})
    assert bad.status_code == 422


def test_generate_tree_under_existing_block_lists_existing_work(client, scripted):
    answers, calls = scripted
    project = create_node(client, "App")
    create_node(client, "Write README", parent_id=project["id"])
    answers["GeneratedTree"] = tree(node("a", None, "task", "Add CI"))
    response = client.post("/api/ai/generate-tree", json={"description": "Plan the release work",
                                                          "parent_id": project["id"]})
    assert response.status_code == 200 and response.json()["parent_id"] == project["id"]
    assert "Write README" in calls[0]["prompt"] and "App" in calls[0]["prompt"]


def test_generate_tree_surfaces_provider_errors(client, scripted):
    answers, _ = scripted
    answers["GeneratedTree"] = ai.AIError(429, "Groq is rate limited right now; try again in a minute")
    response = client.post("/api/ai/generate-tree", json={"description": "A sufficiently long description"})
    assert response.status_code == 429 and "rate limited" in response.json()["detail"]


def test_ai_disabled_gives_clear_error(client, monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "GROQ_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    response = client.post("/api/ai/generate-tree", json={"description": "A sufficiently long description"})
    assert response.status_code == 503


def approved_tree():
    return [
        {"ref": "p1", "title": "Research", "type": "phase", "children": [
            {"ref": "t1", "title": "Collect dataset", "type": "task", "estimate_hours": 8, "due_date": "2026-03-10"},
        ]},
        {"ref": "p2", "title": "Build", "type": "phase", "children": [
            {"ref": "t2", "title": "Train model", "type": "task", "depends_on": ["t1"], "priority": 5,
             "children": [{"ref": "s1", "title": "Tune", "type": "subtask"}]},
        ]},
    ]


def test_apply_tree_creates_project_in_one_batch(client):
    response = client.post("/api/trees/apply", json={
        "project": {"title": "Forest fire", "description": "Detect fires"}, "nodes": approved_tree()})
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["count"] == 6 and result["dependencies"] == 1
    roots = client.get("/api/nodes").json()
    project = next(root for root in roots if root["id"] == result["project_id"])
    assert project["node_type"] == "project"
    assert [child["title"] for child in project["children"]] == ["Research", "Build"]
    train = project["children"][1]["children"][0]
    assert (train["priority"], train["node_type"], train["children"][0]["node_type"]) == (5, "task", "subtask")
    detail = client.get(f"/api/nodes/{train['id']}/dependencies").json()
    assert detail["prerequisites"][0]["title"] == "Collect dataset"
    assert project["children"][0]["children"][0]["estimate_hours"] == 8


def test_apply_tree_under_existing_block_keeps_existing_children(client):
    project = create_node(client, "Existing")
    first = create_node(client, "Already here", parent_id=project["id"])
    response = client.post("/api/trees/apply", json={"parent_id": project["id"], "nodes": approved_tree()})
    assert response.status_code == 201
    children = client.get(f"/api/nodes/{project['id']}").json()
    roots = client.get("/api/nodes").json()
    existing = next(root for root in roots if root["id"] == project["id"])
    assert [child["title"] for child in existing["children"]] == ["Already here", "Research", "Build"]
    assert existing["children"][0]["id"] == first["id"] and children["id"] == project["id"]


@pytest.mark.parametrize("nodes, message", [
    ([{"ref": "a", "title": "A"}, {"ref": "a", "title": "B"}], "Duplicate"),
    ([{"ref": "a", "title": "A", "depends_on": ["zzz"]}], "unknown"),
    ([{"ref": "a", "title": "A", "children": [{"ref": "b", "title": "B", "depends_on": ["a"]}]}], "parent"),
    ([{"ref": "a", "title": "A", "depends_on": ["b"]}, {"ref": "b", "title": "B", "depends_on": ["a"]}], "cycle"),
    ([{"ref": "a", "title": "A", "start_date": "2026-05-01", "due_date": "2026-04-01"}], "starts after"),
])
def test_apply_tree_rejects_invalid_trees_and_saves_nothing(client, nodes, message):
    before = client.get("/api/nodes").json()
    response = client.post("/api/trees/apply", json={"project": {"title": "P"}, "nodes": nodes})
    assert response.status_code == 422 and message in response.json()["detail"]
    assert client.get("/api/nodes").json() == before


def test_apply_tree_needs_exactly_one_destination(client):
    project = create_node(client, "P")
    both = client.post("/api/trees/apply", json={"project": {"title": "X"}, "parent_id": project["id"],
                                                 "nodes": [{"ref": "a", "title": "A"}]})
    neither = client.post("/api/trees/apply", json={"nodes": [{"ref": "a", "title": "A"}]})
    assert both.status_code == neither.status_code == 422
    missing = client.post("/api/trees/apply", json={"parent_id": "nope", "nodes": [{"ref": "a", "title": "A"}]})
    assert missing.status_code == 404


# ------------------------------------------------------------- quick task
def quick_draft(**overrides):
    base = dict(title="Complete model evaluation", description="", node_type="task", priority=5,
                due_date="2026-03-02", estimate_hours=None, project_id=None, parent_id=None, depends_on=[],
                placement="clear", candidate_ids=[], clarification_question="", plan_today=False)
    base.update(overrides)
    return ai.QuickTaskDraft(**base)


@pytest.fixture
def ml_project(client):
    project = create_node(client, "Forest fire")
    build = create_node(client, "Build", parent_id=project["id"])
    test = create_node(client, "Testing", parent_id=project["id"])
    return project, build, test


def test_quick_task_clear_placement_and_validation(client, scripted, ml_project):
    answers, calls = scripted
    project, build, test = ml_project
    answers["QuickTaskDraft"] = quick_draft(parent_id=test["id"], depends_on=[build["id"], "invented"])
    response = client.post("/api/ai/quick-task", json={"text": "Complete model evaluation tomorrow with high priority",
                                                       "project_id": project["id"], "today": "2026-03-01"})
    body = response.json()
    assert body["source"] == "ai" and body["needs_clarification"] is False
    assert body["draft"]["parent_id"] == test["id"] and body["draft"]["project_id"] == project["id"]
    assert [item["id"] for item in body["depends_on"]] == [build["id"]]
    assert body["parent"]["path"] == "Forest fire / Testing"
    assert calls[0]["max_tokens"] <= 2500 and test["id"] in calls[0]["prompt"]


def test_quick_task_asks_for_clarification_instead_of_guessing(client, scripted, ml_project):
    answers, _ = scripted
    project, build, test = ml_project
    answers["QuickTaskDraft"] = quick_draft(placement="ambiguous", parent_id=build["id"],
                                            candidate_ids=[build["id"], test["id"], "made-up"],
                                            clarification_question="Build or Testing?")
    body = client.post("/api/ai/quick-task", json={"text": "Add tests", "project_id": project["id"]}).json()
    assert body["needs_clarification"] is True and body["question"] == "Build or Testing?"
    assert [item["id"] for item in body["candidates"]] == [build["id"], test["id"]]
    assert body["draft"]["parent_id"] is None


def test_quick_task_with_no_fitting_place_goes_to_inbox(client, scripted, ml_project):
    answers, _ = scripted
    answers["QuickTaskDraft"] = quick_draft(title="Buy groceries", placement="none")
    body = client.post("/api/ai/quick-task", json={"text": "Buy groceries"}).json()
    assert body["draft"]["placement"] == "none" and body["draft"]["parent_id"] is None


def test_quick_task_falls_back_to_rules(client, scripted, ml_project):
    answers, _ = scripted
    project, build, _ = ml_project
    answers["QuickTaskDraft"] = ai.AIError(429, "Groq is rate limited right now")
    body = client.post("/api/ai/quick-task", json={
        "text": "Write report 2h tomorrow !high", "project_id": project["id"], "selected_id": build["id"],
        "today": "2026-03-01"}).json()
    assert body["source"] == "rules" and "offline parser" in body["notice"]
    draft = body["draft"]
    assert (draft["title"], draft["priority"], draft["due_date"], draft["estimate_hours"]) == \
        ("Write report", 5, "2026-03-02", 2.0)
    assert draft["parent_id"] == build["id"]
    offline = client.post("/api/ai/quick-task", json={"text": "Plan sprint @forest", "use_ai": False}).json()
    assert offline["draft"]["parent_id"] == project["id"] and offline["draft"]["title"] == "Plan sprint"


# -------------------------------------------------------------- assist tab
def test_assist_actions_only_use_listed_ids(client, scripted, ml_project):
    answers, _ = scripted
    project, build, test = ml_project
    leaf = create_node(client, "Train model", parent_id=build["id"])

    answers["DescriptionProposal"] = ai.DescriptionProposal(description="Train and validate.", rationale="Clearer")
    result = client.post(f"/api/ai/nodes/{build['id']}/assist", json={"action": "improve_description"}).json()
    assert result["description"] == "Train and validate."

    answers["MissingSteps"] = ai.MissingSteps(summary="s", steps=[
        ai.MissingStep(parent_id="invented", title="Write evaluation script", description="", type="task",
                       priority=9, estimate_hours=3, rationale="needed")])
    steps = client.post(f"/api/ai/nodes/{build['id']}/assist", json={"action": "missing_steps"}).json()["steps"]
    assert steps[0]["parent_id"] == build["id"] and steps[0]["priority"] == 5

    answers["NextActions"] = ai.NextActions(summary="s", actions=[
        ai.NextAction(node_id=leaf["id"], reason="unblocked"), ai.NextAction(node_id="ghost", reason="x")])
    actions = client.post(f"/api/ai/nodes/{project['id']}/assist", json={"action": "next_actions"}).json()
    assert [item["node_id"] for item in actions["actions"]] == [leaf["id"]]

    answers["BlockerReport"] = ai.BlockerReport(summary="s", blockers=[
        ai.Blocker(title="No GPU", explanation="e", severity="high", mitigation="Use Colab", node_id="ghost")])
    blockers = client.post(f"/api/ai/nodes/{project['id']}/assist", json={"action": "blockers"}).json()
    assert blockers["blockers"][0]["node_id"] is None

    single = client.post(f"/api/ai/nodes/{build['id']}/assist", json={"action": "reorganize"})
    assert single.status_code == 422  # one child only


def test_reorganize_proposal_and_apply(client, scripted):
    answers, _ = scripted
    project = create_node(client, "App")
    kids = [create_node(client, title, parent_id=project["id"]) for title in ("Login", "Logo", "Signup", "Colors")]
    answers["Reorganization"] = ai.Reorganization(
        groups=[ai.Group(title="Auth", description="", child_ids=[kids[0]["id"], kids[2]["id"], "ghost"]),
                ai.Group(title="Design", description="", child_ids=[kids[1]["id"], kids[0]["id"]])],
        ungrouped=[], order=["Design", "Auth"], rationale="Group by area")
    proposal = client.post(f"/api/ai/nodes/{project['id']}/assist", json={"action": "reorganize"}).json()
    assert proposal["groups"][0]["child_ids"] == [kids[0]["id"], kids[2]["id"]]
    assert proposal["groups"][1]["child_ids"] == [kids[1]["id"]]  # Login already placed
    assert proposal["ungrouped"] == [kids[3]["id"]]
    assert proposal["order"] == ["Design", "Auth", kids[3]["id"]]

    applied = client.post(f"/api/nodes/{project['id']}/reorganize", json={
        "groups": [{"title": g["title"], "child_ids": g["child_ids"]} for g in proposal["groups"]],
        "order": proposal["order"]})
    assert applied.status_code == 200 and applied.json()["moved"] == 3
    root = next(r for r in client.get("/api/nodes").json() if r["id"] == project["id"])
    assert [c["title"] for c in root["children"]] == ["Design", "Auth", "Colors"]
    assert [c["title"] for c in root["children"][1]["children"]] == ["Login", "Signup"]
    stale = client.post(f"/api/nodes/{project['id']}/reorganize", json={"groups": [], "order": [kids[3]["id"]]})
    assert stale.status_code == 409
