"""Claude first, Groq as backup, and offline answers when no AI is available."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json

import anthropic
import httpx2
import pytest

from backend import ai
from tests.test_ai_insights import FakeCompletions, FakeMessages, complete, create_node
from types import SimpleNamespace


def claude_error(status: int):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    cls = anthropic.RateLimitError if status == 429 else anthropic.InternalServerError
    return cls("failed", response=httpx2.Response(status, request=request), body=None)


@pytest.fixture
def both_keys(monkeypatch):
    monkeypatch.setattr(ai, "_config_loader", None)
    for name in ("ANTHROPIC_AUTH_TOKEN", "DISCLOSURE_AI", "DISCLOSURE_AI_PROVIDER", "DISCLOSURE_AI_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "claude-test-key")
    monkeypatch.setenv("GROQ_API_KEY", "groq-test-key")

    def install(claude: FakeMessages, groq: FakeCompletions):
        monkeypatch.setattr(ai, "get_client", lambda *args: SimpleNamespace(beta=SimpleNamespace(messages=claude)))
        monkeypatch.setattr(ai, "get_groq_client", lambda *args: SimpleNamespace(chat=SimpleNamespace(completions=groq)))
        return claude, groq

    return install


DESCRIPTION = ai.DescriptionProposal(description="Train and compare three baseline models.", rationale="clearer")


def test_automatic_mode_prefers_claude_and_names_groq_as_backup(client, both_keys):
    settings = ai.ai_settings()
    assert settings["provider"] == "anthropic" and settings["backup"] == "groq"
    status = client.get("/api/ai/status").json()
    assert status["label"] == "Claude" and status["backup"] == "Groq"

    claude, groq = both_keys(FakeMessages(result=DESCRIPTION), FakeCompletions(content="{}"))
    goal = create_node(client, "Train model")
    body = client.post(f"/api/ai/nodes/{goal['id']}/assist", json={"action": "improve_description"}).json()
    assert body["provider"] == "Claude" and body["notice"] is None
    assert len(claude.calls) == 1 and groq.calls == []


@pytest.mark.parametrize("status", [429, 529])
def test_groq_answers_when_claude_fails(client, both_keys, status):
    claude, groq = both_keys(FakeMessages(error=claude_error(status)),
                             FakeCompletions(content=json.dumps(DESCRIPTION.model_dump())))
    goal = create_node(client, "Train model")
    response = client.post(f"/api/ai/nodes/{goal['id']}/assist", json={"action": "improve_description"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider"] == "Groq" and "Groq answered instead" in body["notice"]
    assert len(claude.calls) == 1 and len(groq.calls) == 1


def test_both_providers_failing_reports_both(client, both_keys, monkeypatch):
    monkeypatch.setattr(ai, "GROQ_RETRY_PAUSE_SECONDS", 0)
    from tests.test_ai_insights import groq_error
    import groq as groq_sdk

    both_keys(FakeMessages(error=claude_error(429)), FakeCompletions(error=groq_error(groq_sdk.InternalServerError, 500)))
    goal = create_node(client, "Train model")
    response = client.post(f"/api/ai/nodes/{goal['id']}/assist", json={"action": "improve_description"})
    assert response.status_code == 502
    assert "Claude is rate limited" in response.json()["detail"] and "backup (Groq) failed too" in response.json()["detail"]


def test_no_backup_when_a_provider_is_chosen_or_the_request_is_refused(client, both_keys, monkeypatch):
    claude, groq = both_keys(FakeMessages(result=DESCRIPTION, stop_reason="refusal"), FakeCompletions(content="{}"))
    goal = create_node(client, "Train model")
    response = client.post(f"/api/ai/nodes/{goal['id']}/assist", json={"action": "improve_description"})
    assert response.status_code == 422 and groq.calls == []  # a refusal is about the request, not an outage

    monkeypatch.setenv("DISCLOSURE_AI_PROVIDER", "anthropic")
    assert ai.ai_settings()["backup"] is None
    claude.error = claude_error(429)
    assert client.post(f"/api/ai/nodes/{goal['id']}/assist", json={"action": "improve_description"}).status_code == 429
    assert groq.calls == []


def test_weekly_review_works_offline(client, monkeypatch):
    monkeypatch.setattr(ai, "_config_loader", None)
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "GROQ_API_KEY", "DISCLOSURE_AI_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    today = datetime.now(timezone.utc).date()
    project = create_node(client, "Garden")
    done = create_node(client, "Plant tomatoes", parent_id=project["id"])
    complete(client, done["id"])
    late = create_node(client, "Build raised bed", parent_id=project["id"], due_date=(today - timedelta(days=1)).isoformat())
    review = client.post("/api/ai/review", json={"today": today.isoformat()}).json()
    assert review["source"] == "rules" and review["provider"] is None
    assert "1 block completed" in review["headline"]
    assert any("Plant tomatoes" in win for win in review["wins"])
    assert any("Build raised bed" in item for item in review["stuck"])
    assert review["focus"][0]["node_id"] == late["id"] and review["focus"][0]["project_id"] == project["id"]
    assert review["advice"].startswith("Clear or reschedule")


def test_weekly_review_falls_back_when_ai_fails(client, monkeypatch):
    monkeypatch.setattr(ai, "_config_loader", None)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("DISCLOSURE_AI_PROVIDER", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "claude-test-key")
    messages = FakeMessages(error=claude_error(429))
    monkeypatch.setattr(ai, "get_client", lambda *args: SimpleNamespace(beta=SimpleNamespace(messages=messages)))
    create_node(client, "Garden")
    review = client.post("/api/ai/review", json={}).json()
    assert review["source"] == "rules" and "offline review" in review["notice"]
    review = client.post("/api/ai/review", json={"use_ai": False}).json()
    assert review["source"] == "rules" and review["notice"] is None and len(messages.calls) == 1
