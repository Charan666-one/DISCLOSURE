"""Universal quick capture: immediate persistence, offline rules, the inbox,
approved actions with undo, AI interpretation and the timeline."""

from datetime import date

import pytest

from backend import ai, main
from backend.capture_rules import classify

TODAY = "2026-03-10"  # a Tuesday


def create_node(client, title, **values):
    response = client.post("/api/nodes", json={"title": title, **values})
    assert response.status_code == 201, response.text
    return response.json()


def capture(client, text, **values):
    response = client.post("/api/captures", json={"text": text, "today": TODAY, **values})
    assert response.status_code in (200, 201), response.text
    return response.json()


def apply(client, item, **body):
    return client.post(f"/api/captures/{item['id']}/apply", json=body)


def node(client, node_id):
    return client.get(f"/api/nodes/{node_id}").json()


def children(client, root_id):
    return next(root for root in client.get("/api/nodes").json() if root["id"] == root_id)["children"]


@pytest.fixture
def calls(monkeypatch):
    """AI enabled with a scripted answer; counts every model call."""
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "DISCLOSURE_AI", "DISCLOSURE_AI_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "test-key-not-real")
    record = {"prompts": [], "answer": None}

    def fake_call(output_type, system, prompt, effort, max_tokens=16000, groq_effort=None):
        record["prompts"].append(prompt)
        if callable(record["answer"]):
            return record["answer"](prompt)
        if isinstance(record["answer"], Exception):
            raise record["answer"]
        return record["answer"]

    monkeypatch.setattr(ai, "_call", fake_call)
    return record


def reading(**values):
    base = dict(kind="blocker", action="journal", node_id=None, parent_id=None, title="", description="", priority=3,
                due_date=None, estimate_hours=None, candidate_ids=[], question="", reason="Because")
    return ai.CaptureReading(**{**base, **values})


def ref(prompt, path):
    """The short reference the prompt gave to a block."""
    return next(line.split(" | ")[0][2:] for line in prompt.splitlines() if line.endswith(f"| {path}"))


@pytest.fixture
def gate(client):
    root = create_node(client, "Operating Systems", node_type="project")
    process = create_node(client, "Process management", node_type="phase", parent_id=root["id"])
    cpu = create_node(client, "CPU scheduling", parent_id=process["id"])
    deadlock = create_node(client, "Deadlocks", parent_id=process["id"])
    app = create_node(client, "Portfolio app", node_type="project")
    backend = create_node(client, "Backend", node_type="phase", parent_id=app["id"])
    return {"root": root, "process": process, "cpu": cpu, "deadlock": deadlock, "app": app, "backend": backend}


# ---------------------------------------------------------------- rules
@pytest.mark.parametrize("text,kind", [
    ("Prepare for GATE 2027.", "task"), ("Learn React.", "task"), ("Complete DBMS normalization.", "task"),
    ("I completed CPU scheduling today.", "completed"), ("I'm struggling with semaphores.", "blocker"),
    ("I’m struggling with semaphores.", "blocker"),
    ("Explore an AI startup idea.", "idea"), ("Finish the backend by Friday.", "task"),
    ("Add a revision schedule.", "task"), ("I spent today debugging authentication.", "completed"),
    ("Completed the DBMS normalization chapter.", "completed"),
    ("Deployment is blocked because the database connection fails.", "blocker"),
    ("Explore vector databases.", "idea"), ("Fix deployment issue.", "task"),
    ("I haven't finished the report", "note"), ("If the backend is done, deploy it", "note"),
    ("Is the backend finished?", "note"), ("No longer stuck on pointers", "note"),
    ("The professor prefers handwritten notes", "note"), ("Groceries by friday", "task"),
])
def test_wording_decides_the_kind(text, kind):
    assert classify(text) == kind


def test_rules_propose_the_right_action_without_changing_anything(client, gate):
    before = client.get("/api/nodes").json()

    def proposal(text, **values):
        return capture(client, text, **values)["capture"]["proposal"]

    done = proposal("I completed CPU scheduling today.")
    assert (done["action"], done["node_id"]) == ("complete_node", gate["cpu"]["id"])
    stuck = proposal("I'm struggling with deadlocks.")
    assert (stuck["action"], stuck["node_id"]) == ("journal", gate["deadlock"]["id"])
    assert proposal("Deadlocks is blocked because the notes are missing")["action"] == "block_node"
    update = proposal("Finish the backend by Friday.")
    assert (update["action"], update["node_id"], update["due_date"]) == ("update_node", gate["backend"]["id"], "2026-03-13")
    assert proposal("Complete CPU scheduling.")["action"] == "link"  # already planned: no duplicate task
    assert proposal("Worked on CPU scheduling")["action"] == "journal"  # progress is not completion
    goal = proposal("Prepare for GATE 2027.", project_id=gate["app"]["id"])
    assert goal["action"] == "plan" and goal["parent_id"] is None
    branch = proposal("Add a revision schedule.", project_id=gate["root"]["id"])
    assert branch["action"] == "plan" and branch["parent_id"] == gate["root"]["id"]
    assert proposal("Explore vector databases.")["action"] == "none"  # an idea never becomes a project by itself
    tagged = proposal("Write README @portfolio !high")
    assert tagged["parent_id"] == gate["app"]["id"] and tagged["priority"] == 5 and tagged["title"] == "Write README"
    assert client.get("/api/nodes").json() == before


# ---------------------------------------------------------------- persistence
def test_saving_is_immediate_exact_and_never_duplicates(client, calls, gate):
    text = "  Buy milk tomorrow  "
    first = client.post("/api/captures", json={"id": "client-id-0001", "text": text, "today": TODAY,
                                               "captured_at": "2026-03-10T08:00:00.000Z"})
    assert first.status_code == 201
    item = first.json()["capture"]
    assert item["original_text"] == text and item["text"] == "Buy milk tomorrow"
    assert item["captured_at"].startswith("2026-03-10T08:00:00") and first.json()["needs_ai"] is False
    replay = client.post("/api/captures", json={"id": "client-id-0001", "text": text, "today": TODAY})
    assert replay.status_code == 200 and replay.json()["duplicate"] is True
    double = capture(client, "buy milk tomorrow", captured_at="2026-03-10T08:00:20Z")
    assert double["duplicate"] is True and double["capture"]["id"] == "client-id-0001"
    later = capture(client, "buy milk tomorrow", captured_at="2026-03-11T08:00:20Z")
    assert later["duplicate"] is False
    clash = client.post("/api/captures", json={"id": "client-id-0001", "text": "Something else"})
    assert clash.status_code == 409
    assert client.post("/api/captures", json={"text": "   "}).status_code == 422
    assert capture(client, "From the future", captured_at="2999-01-01T00:00:00Z")["capture"]["captured_at"] < "2999"
    assert calls["prompts"] == []  # saving never waits for a model


def test_captures_need_a_session(unauthenticated_client):
    assert unauthenticated_client.get("/api/captures").status_code == 401
    assert unauthenticated_client.post("/api/captures", json={"text": "x"}).status_code == 401
    assert unauthenticated_client.get("/api/timeline").status_code == 401


# ---------------------------------------------------------------- inbox
def test_inbox_search_filter_edit_delete_and_restore(client, gate):
    milk = capture(client, "Buy 100% cocoa")["capture"]
    idea = capture(client, "Buy a drone", kind="idea")["capture"]
    assert idea["kind"] == "idea" and idea["kind_source"] == "user"
    listing = client.get("/api/captures").json()
    assert [item["id"] for item in listing["items"]] == [idea["id"], milk["id"]] and listing["inbox_count"] == 2
    assert [i["id"] for i in client.get("/api/captures", params={"q": "100%"}).json()["items"]] == [milk["id"]]
    assert [i["id"] for i in client.get("/api/captures?kind=idea").json()["items"]] == [idea["id"]]
    edited = client.patch(f"/api/captures/{milk['id']}", json={"text": "I'm stuck on deadlocks"}).json()
    assert edited["kind"] == "blocker" and edited["original_text"] == "Buy 100% cocoa"
    assert edited["proposal"]["node_id"] == gate["deadlock"]["id"]
    assert [i["id"] for i in client.get(f"/api/captures?project_id={gate['root']['id']}").json()["items"]] == [milk["id"]]
    # A category the user picked survives an edit of the text.
    assert client.patch(f"/api/captures/{idea['id']}", json={"text": "I finished it"}).json()["kind"] == "idea"
    assert client.patch(f"/api/captures/{idea['id']}", json={"text": "  "}).status_code == 422
    assert client.delete(f"/api/captures/{milk['id']}").status_code == 204
    assert client.get("/api/captures").json()["total"] == 1
    client.post(f"/api/captures/{milk['id']}/reopen", json={})
    assert client.get("/api/captures").json()["total"] == 2


def test_bulk_organise_is_all_or_nothing(client, gate):
    task = capture(client, "Call the bank p4")["capture"]
    note = capture(client, "The office closes early")["capture"]
    ids = [task["id"], note["id"]]
    missing = client.post("/api/captures/bulk", json={"ids": [*ids, "missing-id"], "op": "file", "target_id": gate["app"]["id"]})
    assert missing.status_code == 404 and client.get("/api/captures").json()["total"] == 2
    assert len(children(client, gate["app"]["id"])) == 1
    done = client.post("/api/captures/bulk", json={"ids": ids, "op": "file", "target_id": gate["app"]["id"]})
    assert done.status_code == 200 and done.json()["inbox_count"] == 0
    child = children(client, gate["app"]["id"])[-1]
    assert child["title"] == "Call the bank" and child["priority"] == 4
    journal = client.get(f"/api/projects/{gate['app']['id']}/journal").json()
    assert [entry["body"] for entry in journal] == ["The office closes early"]
    client.post("/api/captures/bulk", json={"ids": ids, "op": "reopen"})  # undo
    assert client.get("/api/captures").json()["total"] == 2
    assert client.get(f"/api/projects/{gate['app']['id']}/journal").json() == []
    assert len(children(client, gate["app"]["id"])) == 1
    client.post("/api/captures/bulk", json={"ids": ids, "op": "kind", "kind": "idea"})
    assert {item["kind"] for item in client.get("/api/captures").json()["items"]} == {"idea"}


# ---------------------------------------------------------------- approved actions
def test_completing_needs_approval_and_can_be_undone(client, gate):
    item = capture(client, "I completed CPU scheduling today.")["capture"]
    assert node(client, gate["cpu"]["id"])["status"] == "not_started"
    done = apply(client, item, action="complete_node", node_id=gate["cpu"]["id"])
    assert done.status_code == 200 and done.json()["capture"]["state"] == "processed"
    assert node(client, gate["cpu"]["id"])["completed_at"]
    again = apply(client, item, action="complete_node", node_id=gate["cpu"]["id"])
    assert again.status_code == 409  # a double click applies once
    client.post(f"/api/captures/{item['id']}/reopen", json={"revert": True})
    assert node(client, gate["cpu"]["id"])["status"] == "not_started"
    assert node(client, gate["cpu"]["id"])["completed_at"] is None
    assert apply(client, item, action="complete_node", node_id=gate["root"]["id"]).status_code == 422


def test_cascade_completes_open_children_only_when_asked(client, gate):
    item = capture(client, "Finished process management")["capture"]
    apply(client, item, action="complete_node", node_id=gate["process"]["id"], cascade=True)
    assert node(client, gate["deadlock"]["id"])["status"] == "completed"
    client.post(f"/api/captures/{item['id']}/reopen", json={"revert": True})
    assert node(client, gate["deadlock"]["id"])["status"] == "not_started"


def test_undo_keeps_later_changes_and_plain_reopen_leaves_the_project_alone(client, gate):
    item = capture(client, "Deadlocks is blocked")["capture"]
    apply(client, item, action="block_node", node_id=gate["deadlock"]["id"])
    entry = client.get(f"/api/projects/{gate['root']['id']}/journal").json()[0]
    assert entry["kind"] == "problem" and entry["node_id"] == gate["deadlock"]["id"]
    client.patch(f"/api/nodes/{gate['deadlock']['id']}", json={"status": "in_progress"})
    client.post(f"/api/captures/{item['id']}/reopen", json={"revert": True})
    assert node(client, gate["deadlock"]["id"])["status"] == "in_progress"
    task = capture(client, "Write tests")["capture"]
    created = apply(client, task, action="create_task", task={"title": "Write tests", "parent_id": gate["backend"]["id"]})
    created_id = created.json()["capture"]["node"]["id"]
    client.post(f"/api/captures/{task['id']}/reopen", json={})
    assert node(client, created_id)["title"] == "Write tests"


def test_update_changes_only_the_given_fields(client, gate):
    item = capture(client, "Finish the backend by Friday.")["capture"]
    apply(client, item, action="update_node", node_id=gate["backend"]["id"], due_date="2026-03-13")
    saved = node(client, gate["backend"]["id"])
    assert saved["due_date"] == "2026-03-13" and saved["priority"] == 3 and saved["status"] == "not_started"
    empty = capture(client, "Another")["capture"]
    assert apply(client, empty, action="update_node", node_id=gate["backend"]["id"]).status_code == 422
    assert client.get("/api/captures").json()["total"] == 1  # the failed attempt kept the entry


def test_deleting_and_restoring_a_block_keeps_the_entry_linked(client, gate):
    item = capture(client, "Complete CPU scheduling")["capture"]
    apply(client, item, action="link", node_id=gate["cpu"]["id"])
    client.delete(f"/api/nodes/{gate['root']['id']}")
    entry = client.get("/api/captures?state=processed").json()["items"][0]
    assert entry["node"] is None and entry["text"] == "Complete CPU scheduling"
    trash = client.get("/api/trash").json()[0]
    client.post(f"/api/trash/{trash['event_id']}/restore")
    assert client.get("/api/captures?state=processed").json()["items"][0]["node"]["id"] == gate["cpu"]["id"]


# ---------------------------------------------------------------- AI
def test_only_unclear_or_complex_entries_ask_for_ai(client, calls, gate):
    assert capture(client, "I completed CPU scheduling today.")["needs_ai"] is False
    assert capture(client, "Buy milk")["needs_ai"] is False
    assert capture(client, "Explore vector databases")["needs_ai"] is False
    assert capture(client, "I'm struggling with semaphores.")["needs_ai"] is True
    assert capture(client, "Rework the plan. Move testing first. Drop the old API. Add a beta phase.")["needs_ai"] is True
    assert calls["prompts"] == []


def test_ai_finds_the_topic_but_changes_nothing(client, calls, gate):
    before = client.get("/api/nodes").json()
    item = capture(client, "I'm struggling with semaphores.")["capture"]
    path = "Operating Systems / Process management"
    calls["answer"] = lambda prompt: reading(node_id=ref(prompt, path))
    body = client.post(f"/api/captures/{item['id']}/interpret").json()
    assert body["notice"] is None and body["capture"]["ai_state"] == "done"
    assert body["capture"]["proposal"]["node"]["id"] == gate["process"]["id"]
    assert gate["process"]["id"] not in calls["prompts"][0]  # short references, not database ids
    assert client.get("/api/nodes").json() == before


def test_ai_answers_are_validated(client, calls, gate):
    item = capture(client, "I'm struggling with semaphores.")["capture"]
    calls["answer"] = reading(node_id="invented", action="journal")
    proposal = client.post(f"/api/captures/{item['id']}/interpret").json()["capture"]["proposal"]
    assert proposal["action"] == "none" and proposal["node_id"] is None
    # Completing is only ever suggested for something reported as completed.
    task = capture(client, "Revise scheduling algorithms", kind="task")["capture"]
    calls["answer"] = lambda prompt: reading(
        kind="completed", action="complete_node",
        node_id=ref(prompt, "Operating Systems / Process management / CPU scheduling"))
    result = client.post(f"/api/captures/{task['id']}/interpret").json()["capture"]
    assert result["kind"] == "task" and result["proposal"]["action"] == "none"


def test_ai_failure_keeps_the_entry_and_its_rules_proposal(client, calls, gate):
    item = capture(client, "I completed CPU scheduling today.")["capture"]
    calls["answer"] = ai.AIError(429, "Groq is rate limited right now")
    body = client.post(f"/api/captures/{item['id']}/interpret").json()
    assert body["notice"] == "Groq is rate limited right now" and body["capture"]["ai_state"] == "failed"
    assert body["capture"]["proposal"]["action"] == "complete_node"


def test_edits_made_while_the_ai_thinks_win(client, calls, gate):
    item = capture(client, "I'm struggling with semaphores.")["capture"]

    def slow(prompt):
        client.patch(f"/api/captures/{item['id']}", json={"text": "Buy milk"})
        return reading(node_id="b1")

    calls["answer"] = slow
    body = client.post(f"/api/captures/{item['id']}/interpret").json()["capture"]
    assert body["text"] == "Buy milk" and body["kind"] == "task" and body["ai_state"] == "none"


def test_ai_questions_name_blocks_by_title(client, calls, gate):
    item = capture(client, "I'm struggling with semaphores.")["capture"]
    calls["answer"] = reading(candidate_ids=["b1", "b2"], question="Is it 'b1' (b2) or b99?")
    question = client.post(f"/api/captures/{item['id']}/interpret").json()["capture"]["proposal"]["question"]
    assert "b1" not in question and "b2" not in question and question.count("“") == 2 and "b99" in question


def test_interpret_without_ai_says_so(client, monkeypatch, gate):
    monkeypatch.setenv("DISCLOSURE_AI", "off")
    item = capture(client, "I'm struggling with semaphores.")
    assert item["needs_ai"] is False
    assert client.post(f"/api/captures/{item['capture']['id']}/interpret").status_code == 503


# ---------------------------------------------------------------- timeline
def test_timeline_separates_planned_from_completed_and_lists_things_once(client, gate):
    done = capture(client, "I completed CPU scheduling today.")["capture"]
    apply(client, done, action="complete_node", node_id=gate["cpu"]["id"])
    task = capture(client, "Write tests")["capture"]
    created = apply(client, task, action="create_task",
                    task={"title": "Write tests", "parent_id": gate["backend"]["id"]}).json()["capture"]
    stuck = capture(client, "I'm struggling with deadlocks.")["capture"]
    apply(client, stuck, action="journal", node_id=gate["deadlock"]["id"])
    client.post("/api/journal", json={"project_id": gate["app"]["id"], "kind": "decision", "body": "Use SQLite"})

    def texts(**params):
        return [item["text"] for item in client.get("/api/timeline", params=params).json()["items"]]

    assert texts(outcome="completed") == ["I completed CPU scheduling today."]
    assert texts(outcome="blocked") == ["I'm struggling with deadlocks."]
    assert "Write tests" in texts(outcome="planned") and texts().count("Write tests") == 1
    assert texts(outcome="note") == ["Use SQLite"]
    assert "Use SQLite" not in texts(project_id=gate["root"]["id"])
    client.patch(f"/api/nodes/{created['node']['id']}", json={"status": "completed"})
    assert "Write tests" in texts(outcome="completed") and "Write tests" not in texts(outcome="planned")
    # Pages neither repeat nor skip.
    seen, before = [], None
    while True:
        page = client.get("/api/timeline", params={"limit": 3, **({"before": before} if before else {})}).json()
        seen += [item["id"] for item in page["items"]]
        before = page["next_before"]
        if not before:
            break
    everything = [item["id"] for item in client.get("/api/timeline?limit=200").json()["items"]]
    assert seen == everything and len(set(seen)) == len(seen)


def test_timeline_pages_do_not_skip_things_recorded_at_the_same_instant(client, gate):
    capture(client, "Buy milk")
    client.post("/api/journal", json={"project_id": gate["app"]["id"], "kind": "decision", "body": "Use SQLite"})
    with main.connect() as connection:
        moment = connection.execute("SELECT MAX(created_at) FROM events").fetchone()[0]
        connection.execute("UPDATE events SET created_at = ?", (moment,))
        connection.execute("UPDATE captures SET captured_at = ?", (moment,))
        connection.execute("UPDATE journal_entries SET created_at = ?", (moment,))
    everything = [item["id"] for item in client.get("/api/timeline?limit=200").json()["items"]]
    assert len(everything) > 6
    for limit in (1, 2, 5):
        seen, before = [], None
        while True:
            page = client.get("/api/timeline", params={"limit": limit, **({"before": before} if before else {})}).json()
            seen += [item["id"] for item in page["items"]]
            before = page["next_before"]
            if not before:
                break
        assert seen == everything
    assert client.get("/api/timeline", params={"before": moment}).json()["items"] == []  # a bare time still works


# ---------------------------------------------------------------- export / import
def test_import_keeps_pending_suggestions_pointing_at_the_copies(client, gate):
    capture(client, "I completed CPU scheduling")
    capture(client, "Buy milk")
    data = client.get("/api/export").json()
    assert client.post("/api/import", json=data).json()["captures_imported"] == 0
    with main.connect() as connection:
        connection.execute("DELETE FROM captures")
        originals = {row[0] for row in connection.execute("SELECT id FROM nodes")}
    assert client.post("/api/import", json=data).json()["captures_imported"] == 2
    entry = next(item for item in client.get("/api/captures").json()["items"] if "CPU" in item["text"])
    assert entry["proposal"]["action"] == "complete_node"
    assert entry["proposal"]["node"]["title"] == "CPU scheduling" and entry["proposal"]["node_id"] not in originals
    assert apply(client, entry, action="complete_node", node_id=entry["proposal"]["node_id"]).status_code == 200

    # A suggestion whose block is not in the file is dropped; exports without suggestions still import.
    for item, lost in ((item, "CPU" in item["text"]) for item in data["captures"]):
        item["id"] = f"{item['id'][:-1]}x"
        if lost:
            item["proposal"]["node_id"] = "not-in-this-file"
        else:
            del item["proposal"], item["ai_state"], item["ai_note"], item["context_project_id"]
    assert client.post("/api/import", json=data).json()["captures_imported"] == 2
    items = {item["id"]: item for item in client.get("/api/captures").json()["items"]}
    copies = [items[item["id"]]["proposal"] for item in data["captures"]]
    assert all(proposal is None or proposal["action"] == "none" for proposal in copies)


def test_export_and_import_keep_entries_without_repeating_them(client, gate, tmp_path, monkeypatch):
    item = capture(client, "Complete CPU scheduling")["capture"]
    apply(client, item, action="link", node_id=gate["cpu"]["id"])
    capture(client, "Buy milk")
    data = client.get("/api/export").json()
    assert len(data["captures"]) == 2
    assert client.post("/api/import", json=data).json()["captures_imported"] == 0
    with main.connect() as connection:
        connection.execute("DELETE FROM captures")
    assert client.post("/api/import", json=data).json()["captures_imported"] == 2
    entries = {entry["text"]: entry for entry in client.get("/api/captures?state=all").json()["items"]}
    assert entries["Buy milk"]["state"] == "inbox"
    assert entries["Complete CPU scheduling"]["node"]["title"] == "CPU scheduling"
    assert date.fromisoformat(data["captures"][0]["captured_day"]) == date(2026, 3, 10)
