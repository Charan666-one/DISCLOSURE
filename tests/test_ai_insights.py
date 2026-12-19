"""Tests for local ML insights and the optional AI assistance (Claude and Groq are mocked)."""

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import json

import anthropic
import groq
import httpx
import httpx2
import pytest

from backend import ai, main
from backend.insights import InsightEngine, TfidfIndex, parse_quick_add, tokenize


def create_node(client, title, **values):
    response = client.post("/api/nodes", json={"title": title, **values})
    assert response.status_code == 201, response.text
    return response.json()


def backdate(node_id, created_days_ago, completed_days_ago=None):
    """Rewrite history so a block looks like it was created/completed in the past."""
    now = datetime.now(timezone.utc)
    created = (now - timedelta(days=created_days_ago)).isoformat()
    with main.connect() as connection:
        connection.execute("UPDATE nodes SET created_at = ? WHERE id = ?", (created, node_id))
        connection.execute(
            "UPDATE events SET created_at = ? WHERE node_id = ? AND event_type = 'node.created'",
            (created, node_id),
        )
        if completed_days_ago is not None:
            connection.execute(
                """UPDATE events SET created_at = ? WHERE node_id = ? AND event_type = 'status.changed'
                   AND to_value = '"completed"'""",
                ((now - timedelta(days=completed_days_ago)).isoformat(), node_id),
            )


def complete(client, node_id):
    assert client.patch(f"/api/nodes/{node_id}", json={"status": "completed"}).status_code == 200


# ------------------------------------------------------------------ text model
def test_tokenizer_and_tfidf_rank_related_text_highest():
    assert tokenize("Running the marathons quickly!") == ["runn", "marathon", "quickly"]
    index = TfidfIndex({
        "a": "Write chapter one of the novel",
        "b": "Write chapter two of the novel",
        "c": "Book dentist appointment",
    })
    nearest = index.nearest(index.vectors["a"], exclude={"a"})
    assert nearest[0][0] == "b"
    assert all(key != "c" for key, _ in nearest)


def test_rule_based_quick_add_parser():
    today = date(2026, 6, 10)  # a Wednesday
    draft = parse_quick_add("Draft chapter 2 by friday #writing #novel !high", today)
    assert draft["title"] == "Draft chapter 2"
    assert draft["due_date"] == "2026-06-12"
    assert draft["tags"] == ["writing", "novel"]
    assert draft["priority"] == 5
    assert parse_quick_add("call mom tomorrow", today)["due_date"] == "2026-06-11"
    assert parse_quick_add("renew passport in 2 weeks p2", today)["due_date"] == "2026-06-24"
    assert parse_quick_add("renew passport in 2 weeks p2", today)["priority"] == 2
    assert parse_quick_add("plan trip on wednesday", today)["due_date"] == "2026-06-17"
    assert parse_quick_add("tax return 2026-07-01 started", today)["status"] == "in_progress"
    assert parse_quick_add("budget review end of month", today)["due_date"] == "2026-06-30"


# --------------------------------------------------------------- insights API
def test_duration_model_learns_from_completed_blocks(client):
    project = create_node(client, "Fitness")
    for index, days in enumerate([2, 3, 4, 2, 3]):
        run = create_node(client, f"Run 5k session {index}", parent_id=project["id"], node_type="workout")
        complete(client, run["id"])
        backdate(run["id"], created_days_ago=days + 1, completed_days_ago=1)
    target = create_node(client, "Run 5k session next", parent_id=project["id"], node_type="workout")

    data = client.get(f"/api/nodes/{target['id']}/insights").json()
    estimate = data["duration_estimate"]
    assert estimate["method"] == "similar completed blocks"
    assert 1.5 <= estimate["days"] <= 3.5
    assert data["forecast"]["eta"] is not None
    assert data["similar"][0]["title"].startswith("Run 5k session")

    model = client.get("/api/insights").json()["model"]["duration"]
    assert model["samples"] == 5
    assert "knn_mae_days" in model and "baseline_mae_days" in model


def test_project_forecast_flags_deadline_risk(client):
    today = datetime.now(timezone.utc).date()
    slow = create_node(client, "Slow project", due_date=(today + timedelta(days=3)).isoformat())
    backdate(slow["id"], created_days_ago=30)
    blocks = [create_node(client, f"Step {index}", parent_id=slow["id"]) for index in range(10)]
    complete(client, blocks[0]["id"])  # 10% done in the last 14 days -> ~0.7%/day

    fast = create_node(client, "Fast project", due_date=(today + timedelta(days=60)).isoformat())
    steps = [create_node(client, f"Task {index}", parent_id=fast["id"]) for index in range(4)]
    for step in steps[:3]:
        complete(client, step["id"])

    forecasts = {item["title"]: item for item in client.get("/api/insights").json()["project_forecasts"]}
    assert forecasts["Slow project"]["risk"] == "off_track"
    assert forecasts["Fast project"]["risk"] == "on_track"
    assert forecasts["Fast project"]["eta"] <= (today + timedelta(days=60)).isoformat()


def test_next_actions_rank_urgent_and_unblocking_work_with_reasons(client):
    today = datetime.now(timezone.utc).date()
    project = create_node(client, "Launch")
    overdue = create_node(client, "Fix login bug", parent_id=project["id"],
                          due_date=(today - timedelta(days=2)).isoformat())
    foundation = create_node(client, "Set up database", parent_id=project["id"])
    waiting = create_node(client, "Build API", parent_id=project["id"], priority=5)
    create_node(client, "Write blog post", parent_id=project["id"], priority=1)
    client.post(f"/api/nodes/{waiting['id']}/dependencies", json={"target_id": foundation["id"]})

    actions = client.get("/api/insights").json()["next_actions"]
    ids = [item["id"] for item in actions]
    assert ids[0] == overdue["id"]
    assert "Overdue by 2 days" in actions[0]["reasons"]
    assert waiting["id"] not in ids  # waits on an unfinished prerequisite
    foundation_item = next(item for item in actions if item["id"] == foundation["id"])
    assert "Unblocks 1 other block" in foundation_item["reasons"]
    assert ids.index(foundation["id"]) < ids.index(next(item["id"] for item in actions if item["title"] == "Write blog post"))


def test_patterns_and_stale_detection(client):
    project = create_node(client, "Habits")
    done = create_node(client, "Meditate", parent_id=project["id"],
                       due_date=datetime.now(timezone.utc).date().isoformat())
    complete(client, done["id"])
    idle = create_node(client, "Learn guitar", parent_id=project["id"], status="in_progress")
    backdate(idle["id"], created_days_ago=20)

    patterns = client.get("/api/insights").json()["patterns"]
    assert patterns["weekly_completions"][-1]["completed"] == 1
    assert len(patterns["weekly_completions"]) == 8
    assert patterns["on_time_rate"] == 1.0
    assert [item["title"] for item in patterns["stale"]] == ["Learn guitar"]


def test_suggest_tags_and_duplicates_from_history(client):
    project = create_node(client, "Spanish")
    create_node(client, "Practice Spanish verbs", parent_id=project["id"], tags=["language", "daily"])
    create_node(client, "Spanish verbs flashcards", parent_id=project["id"], tags=["language"])
    response = client.get("/api/insights/suggest", params={"title": "Spanish verbs practice", "tags": "daily"})
    data = response.json()
    assert data["tags"] == ["language"]
    assert data["similar"][0]["title"] == "Practice Spanish verbs"
    assert data["similar"][0]["possible_duplicate"] is True
    assert client.get("/api/insights/suggest").json() == {"tags": [], "similar": []}


def test_insight_engine_handles_empty_database(client):
    data = client.get("/api/insights").json()
    assert data["next_actions"] == [] and data["project_forecasts"] == []
    assert data["model"]["duration"]["samples"] == 0
    with main.connect() as connection:
        assert InsightEngine.load(connection).next_actions() == []


# ------------------------------------------------------------------ Claude
class FakeMessages:
    def __init__(self, result=None, error=None, stop_reason="end_turn"):
        self.result, self.error, self.stop_reason, self.calls = result, error, stop_reason, []

    def parse(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return SimpleNamespace(stop_reason=self.stop_reason, parsed_output=self.result)


@pytest.fixture
def fake_claude(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    monkeypatch.delenv("DISCLOSURE_AI", raising=False)
    monkeypatch.delenv("DISCLOSURE_AI_PROVIDER", raising=False)
    monkeypatch.delenv("DISCLOSURE_AI_MODEL", raising=False)

    def install(**kwargs):
        messages = FakeMessages(**kwargs)
        monkeypatch.setattr(ai, "get_client", lambda: SimpleNamespace(beta=SimpleNamespace(messages=messages)))
        return messages

    return install


def test_ai_is_disabled_without_credentials(client, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("DISCLOSURE_AI_PROVIDER", raising=False)
    status = client.get("/api/ai/status").json()
    assert status["enabled"] is False and status["provider"] is None
    assert "GROQ_API_KEY" in status["reason"] and "ANTHROPIC_API_KEY" in status["reason"]
    node = create_node(client, "Goal")
    assert client.post(f"/api/ai/nodes/{node['id']}/breakdown", json={}).status_code == 503
    parsed = client.post("/api/assist/parse", json={"text": "Buy milk tomorrow #home"}).json()
    assert parsed["source"] == "rules" and parsed["draft"]["tags"] == ["home"]


def test_ai_switch_can_force_disable(client, fake_claude, monkeypatch):
    fake_claude()
    monkeypatch.setenv("DISCLOSURE_AI", "off")
    assert client.get("/api/ai/status").json()["enabled"] is False


def test_quick_add_with_claude_validates_output(client, fake_claude):
    project = create_node(client, "Novel")
    chapter = create_node(client, "Chapter 2", parent_id=project["id"])
    messages = fake_claude(result=ai.QuickAddDraft(
        title="Draft the opening scene", description="", node_type="Task", priority=9,
        start_date="2026-06-20", due_date="2026-06-12", tags=["#writing", "writing"],
        status="not_started", parent_id=chapter["id"],
    ))
    response = client.post("/api/assist/parse", json={
        "text": "draft the opening scene by friday", "project_id": project["id"], "today": "2026-06-10",
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"] == "ai" and body["provider"] == "Claude"
    draft = body["draft"]
    assert draft["priority"] == 5 and draft["node_type"] == "task"
    assert draft["start_date"] is None and draft["due_date"] == "2026-06-12"
    assert draft["tags"] == ["writing"] and draft["parent_id"] == chapter["id"]

    call = messages.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["output_format"] is ai.QuickAddDraft
    assert call["output_config"] == {"effort": "low"}
    assert call["fallbacks"] == "default" and call["betas"] == ["server-side-fallback-2026-07-01"]
    assert chapter["id"] in call["messages"][0]["content"]
    assert "Wednesday 2026-06-10" in call["messages"][0]["content"]


def test_quick_add_rejects_invented_parent_and_falls_back_on_errors(client, fake_claude):
    fake_claude(result=ai.QuickAddDraft(
        title="X", description="", node_type="task", priority=3, start_date=None, due_date="not a date",
        tags=[], status="not_started", parent_id="made-up-id",
    ))
    draft = client.post("/api/assist/parse", json={"text": "x"}).json()["draft"]
    assert draft["parent_id"] is None and draft["due_date"] is None

    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    fake_claude(error=anthropic.RateLimitError(
        "rate limited", response=httpx2.Response(429, request=request), body=None))
    body = client.post("/api/assist/parse", json={"text": "Pay rent tomorrow"}).json()
    assert body["source"] == "rules" and "rate limited" in body["notice"]
    assert body["draft"]["title"] == "Pay rent"


def test_breakdown_proposal_and_bulk_accept(client, fake_claude):
    goal = create_node(client, "Run a half marathon", description="Finish under 2 hours")
    create_node(client, "Buy running shoes", parent_id=goal["id"])
    messages = fake_claude(result=ai.BreakdownProposal(
        summary="Build up gradually over 12 weeks.",
        blocks=[
            ai.ProposedBlock(title="Buy running shoes", description="dup", node_type="task", priority=3, estimated_days=1),
            ai.ProposedBlock(title="Run 3x per week", description="Base mileage", node_type="habit", priority=5, estimated_days=28),
            ai.ProposedBlock(title="Long run of 18 km", description="Endurance", node_type="Milestone", priority=0, estimated_days=None),
        ],
    ))
    response = client.post(f"/api/ai/nodes/{goal['id']}/breakdown", json={"guidance": "I am a beginner"})
    assert response.status_code == 200, response.text
    proposal = response.json()
    assert [block["title"] for block in proposal["blocks"]] == ["Run 3x per week", "Long run of 18 km"]
    assert proposal["blocks"][1]["priority"] == 1 and proposal["blocks"][1]["node_type"] == "milestone"
    prompt = messages.calls[0]["messages"][0]["content"]
    assert "Finish under 2 hours" in prompt and "Buy running shoes" in prompt and "beginner" in prompt
    assert messages.calls[0]["output_config"] == {"effort": "medium"}

    accepted = client.post(f"/api/nodes/{goal['id']}/children", json={"blocks": proposal["blocks"], "source": "ai"})
    assert accepted.status_code == 201
    children = client.get("/api/nodes").json()[0]["children"]
    assert [child["title"] for child in children] == ["Buy running shoes", "Run 3x per week", "Long run of 18 km"]
    assert children[1]["metadata"] == {"source": "ai", "estimated_days": 28.0}
    history = client.get(f"/api/nodes/{children[1]['id']}/history").json()
    assert history[0]["note"] == "ai breakdown"


def test_ai_refusal_and_auth_errors_are_reported(client, fake_claude):
    goal = create_node(client, "Goal")
    fake_claude(result=None, stop_reason="refusal")
    response = client.post(f"/api/ai/nodes/{goal['id']}/breakdown", json={})
    assert response.status_code == 422 and "declined" in response.json()["detail"]

    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    fake_claude(error=anthropic.AuthenticationError(
        "bad key", response=httpx2.Response(401, request=request), body=None))
    response = client.post(f"/api/ai/nodes/{goal['id']}/breakdown", json={})
    assert response.status_code == 503 and "ANTHROPIC_API_KEY" in response.json()["detail"]
    assert client.post("/api/ai/nodes/missing/breakdown", json={}).status_code == 404


def test_weekly_review_uses_only_real_facts_and_valid_focus_ids(client, fake_claude):
    today = datetime.now(timezone.utc).date()
    project = create_node(client, "Garden")
    done = create_node(client, "Plant tomatoes", parent_id=project["id"])
    complete(client, done["id"])
    late = create_node(client, "Build raised bed", parent_id=project["id"],
                       due_date=(today - timedelta(days=1)).isoformat())
    messages = fake_claude(result=ai.WeeklyReview(
        headline="A good start.", wins=["Planted tomatoes"], stuck=["Raised bed is late"],
        focus=[ai.ReviewFocus(node_id=late["id"], why="It is overdue"),
               ai.ReviewFocus(node_id="hallucinated", why="?")],
        advice="Schedule it.", reflection_question="What helped?",
    ))
    response = client.post("/api/ai/review", json={"today": today.isoformat()})
    assert response.status_code == 200, response.text
    review = response.json()
    assert review["focus"] == [{
        "node_id": late["id"], "title": "Build raised bed", "why": "It is overdue", "project_id": project["id"],
    }]
    prompt = messages.calls[0]["messages"][0]["content"]
    assert "Plant tomatoes" in prompt and "Build raised bed" in prompt and late["id"] in prompt


def test_bulk_children_validation(client):
    goal = create_node(client, "Goal")
    assert client.post(f"/api/nodes/{goal['id']}/children", json={"blocks": []}).status_code == 422
    assert client.post(f"/api/nodes/{goal['id']}/children", json={"blocks": [{"title": "  "}]}).status_code == 422
    assert client.post("/api/nodes/missing/children", json={"blocks": [{"title": "A"}]}).status_code == 404
    assert client.get("/api/nodes").json()[0]["children"] == []


# ------------------------------------------------------------------ Groq
class FakeCompletions:
    def __init__(self, content=None, error=None, finish_reason="stop"):
        self.content, self.error, self.finish_reason, self.calls = content, error, finish_reason, []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        message = SimpleNamespace(content=self.content)
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason=self.finish_reason, message=message)])


@pytest.fixture
def fake_groq(monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "DISCLOSURE_AI", "DISCLOSURE_AI_PROVIDER", "DISCLOSURE_AI_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "test-key-not-real")

    def install(**kwargs):
        completions = FakeCompletions(**kwargs)
        monkeypatch.setattr(ai, "get_groq_client", lambda: SimpleNamespace(chat=SimpleNamespace(completions=completions)))
        return completions

    return install


def groq_error(cls, status):
    request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    return cls("error", response=httpx.Response(status, request=request), body=None)


def test_provider_selection(monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "DISCLOSURE_AI", "DISCLOSURE_AI_PROVIDER", "DISCLOSURE_AI_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "g")
    settings = ai.ai_settings()
    assert settings["enabled"] and settings["provider"] == "groq" and settings["model"] == "openai/gpt-oss-120b"
    # A Claude model ID left over in the environment is ignored for Groq, and vice versa.
    monkeypatch.setenv("DISCLOSURE_AI_MODEL", "claude-opus-5-5")
    assert ai.ai_settings()["model"] == "openai/gpt-oss-120b"
    monkeypatch.setenv("DISCLOSURE_AI_MODEL", "qwen/qwen3-32b")
    assert ai.ai_settings()["model"] == "qwen/qwen3-32b"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a")
    settings = ai.ai_settings()
    assert settings["provider"] == "anthropic" and settings["model"] == "claude-opus-5-5"
    monkeypatch.setenv("DISCLOSURE_AI_PROVIDER", "groq")
    assert ai.ai_settings()["provider"] == "groq"
    monkeypatch.delenv("GROQ_API_KEY")
    settings = ai.ai_settings()
    assert not settings["enabled"] and settings["reason"] == "Set GROQ_API_KEY on the server to enable AI features"


def test_strict_schema_inlines_models_and_requires_every_field():
    schema = ai.strict_schema(ai.BreakdownProposal)
    assert "$defs" not in json.dumps(schema) and "$ref" not in json.dumps(schema)
    assert schema["additionalProperties"] is False and schema["required"] == ["summary", "blocks"]
    item = schema["properties"]["blocks"]["items"]
    assert item["additionalProperties"] is False
    assert item["required"] == ["title", "description", "node_type", "priority", "estimated_days"]
    assert {"type": "null"} in item["properties"]["estimated_days"]["anyOf"]
    assert "title" in item["properties"]  # field named "title" survives metadata stripping


def test_quick_add_with_groq(client, fake_groq):
    project = create_node(client, "Novel")
    chapter = create_node(client, "Chapter 2", parent_id=project["id"])
    completions = fake_groq(content=json.dumps({
        "title": "Draft the opening scene", "description": "", "node_type": "task", "priority": 4,
        "start_date": None, "due_date": "2026-06-12", "tags": ["writing"], "status": "not_started",
        "parent_id": chapter["id"],
    }))
    status = client.get("/api/ai/status").json()
    assert status["enabled"] and status["label"] == "Groq" and status["model"] == "openai/gpt-oss-120b"
    body = client.post("/api/assist/parse", json={
        "text": "draft the opening scene by friday", "project_id": project["id"], "today": "2026-06-10",
    }).json()
    assert body["source"] == "ai" and body["provider"] == "Groq"
    assert body["draft"]["parent_id"] == chapter["id"] and body["draft"]["due_date"] == "2026-06-12"
    call = completions.calls[0]
    assert call["model"] == "openai/gpt-oss-120b" and call["reasoning_effort"] == "low"
    assert call["messages"][0]["role"] == "system" and chapter["id"] in call["messages"][1]["content"]
    response_format = call["response_format"]
    assert response_format["type"] == "json_schema" and response_format["json_schema"]["strict"] is True
    assert response_format["json_schema"]["schema"] == ai.strict_schema(ai.QuickAddDraft)


def test_groq_errors_and_bad_output(client, fake_groq):
    goal = create_node(client, "Goal")
    url = f"/api/ai/nodes/{goal['id']}/breakdown"
    fake_groq(content='{"summary": "x"}')
    response = client.post(url, json={})
    assert response.status_code == 502 and "wrong format" in response.json()["detail"]
    fake_groq(content='{"summary": "x", "blocks": []', finish_reason="length")
    assert "incomplete" in client.post(url, json={}).json()["detail"]
    fake_groq(error=groq_error(groq.AuthenticationError, 401))
    response = client.post(url, json={})
    assert response.status_code == 503 and "GROQ_API_KEY" in response.json()["detail"]
    fake_groq(error=groq_error(groq.RateLimitError, 429))
    assert client.post(url, json={}).status_code == 429
    body = client.post("/api/assist/parse", json={"text": "Pay rent tomorrow"}).json()
    assert body["source"] == "rules" and "Groq is rate limited" in body["notice"]


def test_breakdown_with_groq(client, fake_groq):
    goal = create_node(client, "Learn to cook")
    create_node(client, "Buy knives", parent_id=goal["id"])
    completions = fake_groq(content=json.dumps({"summary": "Basics first.", "blocks": [
        {"title": "Buy knives", "description": "", "node_type": "task", "priority": 3, "estimated_days": 1},
        {"title": "Cook five recipes", "description": "Done when five dishes are made.", "node_type": "milestone",
         "priority": 9, "estimated_days": None},
    ]}))
    proposal = client.post(f"/api/ai/nodes/{goal['id']}/breakdown", json={"guidance": "vegetarian"}).json()
    assert [block["title"] for block in proposal["blocks"]] == ["Cook five recipes"]
    assert proposal["blocks"][0]["priority"] == 5
    assert completions.calls[0]["reasoning_effort"] == "medium"
    assert "vegetarian" in completions.calls[0]["messages"][1]["content"]
