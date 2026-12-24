"""Optional AI assistance, powered by Claude (Anthropic) or Groq.

Design rules (see README "AI and machine learning"):
* Off unless a provider key is configured, either in the app (More → AI
  settings, stored encrypted) or on the server: ANTHROPIC_API_KEY (or
  ANTHROPIC_AUTH_TOKEN) for Claude, GROQ_API_KEY for Groq.  Keys saved in the
  app win over environment variables.  When both providers have keys, Claude is
  used unless the provider is set to Groq.  DISCLOSURE_AI=off on the server
  forces everything off.
* The model only *proposes*.  Every response is a draft the user reviews in the
  UI; nothing here writes to the database.
* Only the text needed for the request is sent (titles, descriptions, dates,
  statuses).  Notes and attachments are never sent.
* Output is constrained to a JSON schema and re-validated server-side.
"""

from __future__ import annotations

import contextvars
import importlib.util
import logging
import os
import re
import time
from datetime import date, timedelta
from functools import lru_cache
from typing import Any, Callable, Literal

from backend.prompts import (  # noqa: F401  (re-exported for callers and tests)
    ASSIST_SYSTEMS,
    BREAKDOWN_SYSTEM,
    CAPTURE_SYSTEM,
    PLAN_SYSTEM,
    QUICK_ADD_SYSTEM,
    QUICK_TASK_SYSTEM,
    REVIEW_SYSTEM,
    TREE_DETAIL,
    TREE_SYSTEM,
)
from pydantic import BaseModel, ValidationError

logger = logging.getLogger("disclosure.ai")
FALLBACK_BETA = "server-side-fallback-2026-07-01"
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
OFF_VALUES = {"off", "0", "false", "no"}
PROVIDERS: dict[str, dict[str, str]] = {
    "anthropic": {"label": "Claude", "package": "anthropic", "model": "claude-opus-5-5", "key": "ANTHROPIC_API_KEY"},
    "groq": {"label": "Groq", "package": "groq", "model": "openai/gpt-oss-120b", "key": "GROQ_API_KEY"},
}
DEFAULT_MODEL = PROVIDERS["anthropic"]["model"]


class AIError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


# ----------------------------------------------------------------- settings
# The app registers a loader for settings saved in AI settings (provider, model,
# API keys).  Saved values win over environment variables; removing one falls
# back to the environment again.
_config_loader: Callable[[], dict[str, Any]] | None = None


def set_config_loader(loader: Callable[[], dict[str, Any]] | None) -> None:
    global _config_loader
    _config_loader = loader


def _stored() -> dict[str, Any]:
    if _config_loader is None:
        return {}
    try:
        return _config_loader()
    except Exception:  # settings must never break the app; fall back to the environment
        logger.exception("Could not read saved AI settings")
        return {}


def key_status(stored: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """Where each provider's key comes from, without revealing it."""
    stored = _stored() if stored is None else stored
    result = {}
    for provider, info in PROVIDERS.items():
        saved = stored.get(f"{provider}_api_key")
        env = bool(os.environ.get(info["key"]) or (provider == "anthropic" and os.environ.get("ANTHROPIC_AUTH_TOKEN")))
        if isinstance(saved, str):
            result[provider] = {"configured": True, "source": "app", "hint": f"••••{saved[-4:]}", "unreadable": False}
        else:
            result[provider] = {
                "configured": env,
                "source": "environment" if env else None,
                "hint": None,
                "unreadable": saved is not None,
            }
    return result


def _api_key(provider: str, stored: dict[str, Any]) -> str | None:
    saved = stored.get(f"{provider}_api_key")
    return saved if isinstance(saved, str) else None


def _has_credential(provider: str, stored: dict[str, Any]) -> bool:
    if _api_key(provider, stored):
        return True
    if provider == "anthropic":
        return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
    return bool(os.environ.get("GROQ_API_KEY"))


def _model_for(provider: str, stored: dict[str, Any]) -> str:
    override = str(stored.get("ai_model") or os.environ.get("DISCLOSURE_AI_MODEL", "")).strip()
    # Ignore a model ID that obviously belongs to the other provider (e.g. after switching keys).
    if override and override.startswith("claude-") == (provider == "anthropic"):
        return override
    return PROVIDERS[provider]["model"]


def ai_settings() -> dict[str, Any]:
    stored = _stored()
    switch = os.environ.get("DISCLOSURE_AI", "auto").strip().lower()
    saved_choice = str(stored.get("ai_provider") or "auto").lower()
    choice = saved_choice if saved_choice != "auto" else os.environ.get("DISCLOSURE_AI_PROVIDER", "auto").strip().lower()
    if choice in PROVIDERS:
        provider = choice
    elif _has_credential("anthropic", stored):
        provider = "anthropic"
    elif _has_credential("groq", stored):
        provider = "groq"
    elif stored.get("anthropic_api_key") is not None or stored.get("groq_api_key") is not None:
        # A saved key exists but can't be decrypted: point the message at it.
        provider = "anthropic" if stored.get("anthropic_api_key") is not None else "groq"
    else:
        provider = "anthropic"  # DISCLOSURE_AI=on with credentials from `ant auth login`
    info = PROVIDERS[provider]
    installed = importlib.util.find_spec(info["package"]) is not None
    has_key = _has_credential(provider, stored)
    enabled = (
        installed and switch not in OFF_VALUES and saved_choice != "off" and (has_key or switch == "on")
    )
    if enabled:
        reason = None
    elif switch in OFF_VALUES:
        reason = "Disabled on the server with DISCLOSURE_AI=off"
    elif saved_choice == "off":
        reason = "Turned off in More → AI settings"
    elif not installed:
        reason = f"Install the {info['package']} package"
    elif stored.get(f"{provider}_api_key") is not None:
        reason = f"The saved {info['label']} key can't be read any more; enter it again in More → AI settings"
    elif choice in PROVIDERS:
        reason = f"Add a {info['label']} API key in More → AI settings"
    else:
        reason = "Add a Groq or Anthropic API key in More → AI settings"
    # Automatic mode: Claude answers first; if it fails (outage, rate limit, rejected key) and a Groq key
    # is configured, Groq takes over for that request. An explicit provider choice gets no backup.
    backup = None
    if enabled and choice not in PROVIDERS and provider == "anthropic" and _has_credential("groq", stored) \
            and importlib.util.find_spec(PROVIDERS["groq"]["package"]) is not None:
        backup = "groq"
    return {
        "enabled": enabled,
        "provider": provider,
        "label": info["label"],
        "model": _model_for(provider, stored),
        "api_key": _api_key(provider, stored),  # None: let the SDK read its environment variable
        "reason": reason,
        "backup": backup,
        "backup_label": PROVIDERS[backup]["label"] if backup else None,
        "backup_model": _model_for(backup, stored) if backup else None,
        "backup_api_key": _api_key(backup, stored) if backup else None,
    }


# Which provider answered the current request, and why, when a backup stepped in.
_served: contextvars.ContextVar[dict[str, str | None] | None] = contextvars.ContextVar("disclosure_ai_served", default=None)
BACKUP_STATUSES = {429, 502, 503}  # failures of the provider itself, not of the request


def served() -> dict[str, str | None]:
    """The provider that produced the last answer in this request: label and an optional notice."""
    current = _served.get()
    if current:
        return current
    return {"label": ai_settings()["label"], "notice": None}


@lru_cache(maxsize=4)
def _client(api_key: str | None = None):
    import anthropic

    return anthropic.Anthropic(api_key=api_key, timeout=300.0, max_retries=2) if api_key else \
        anthropic.Anthropic(timeout=300.0, max_retries=2)


def get_client(api_key: str | None = None):
    """Indirection so tests can substitute a fake Anthropic client."""
    return _client(api_key)


@lru_cache(maxsize=4)
def _groq_client(api_key: str | None = None):
    import groq

    return groq.Groq(api_key=api_key, timeout=120.0, max_retries=2) if api_key else \
        groq.Groq(timeout=120.0, max_retries=2)


def get_groq_client(api_key: str | None = None):
    """Indirection so tests can substitute a fake Groq client."""
    return _groq_client(api_key)


def _call(
    output_type: type[BaseModel], system: str, prompt: str, effort: str, max_tokens: int = 16000,
    groq_effort: str | None = None,
) -> BaseModel:
    settings = ai_settings()
    if not settings["enabled"]:
        raise AIError(503, settings["reason"])
    _served.set({"label": settings["label"], "notice": None})
    if settings["provider"] == "groq":
        return _call_groq(output_type, system, prompt, groq_effort or effort, settings["model"], settings["api_key"], max_tokens)
    try:
        return _call_anthropic(output_type, system, prompt, effort, settings["model"], settings["api_key"], max_tokens)
    except AIError as exc:
        if not settings["backup"] or exc.status_code not in BACKUP_STATUSES:
            raise
        logger.warning("Claude failed; using the backup provider", extra={"status": exc.status_code})
        _served.set({"label": settings["backup_label"], "notice": f"{exc.detail}. {settings['backup_label']} answered instead."})
        try:
            return _call_groq(output_type, system, prompt, groq_effort or effort, settings["backup_model"],
                              settings["backup_api_key"], max_tokens)
        except AIError as backup_exc:
            raise AIError(backup_exc.status_code,
                          f"{exc.detail}, and the backup ({settings['backup_label']}) failed too: {backup_exc.detail}") from backup_exc


def _call_anthropic(
    output_type: type[BaseModel], system: str, prompt: str, effort: str, model: str, api_key: str | None,
    max_tokens: int = 16000,
) -> BaseModel:
    import anthropic

    try:
        response = get_client(api_key).beta.messages.parse(
            model=model,
            # Non-streaming requests must stay under the SDK's long-request threshold.
            max_tokens=min(max_tokens, 20000),
            system=system,
            messages=[{"role": "user", "content": prompt}],
            output_format=output_type,
            output_config={"effort": effort},
            # If a safety classifier declines, retry server-side on Anthropic's recommended model.
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )
    except anthropic.AuthenticationError as exc:
        raise AIError(503, "The Anthropic API key was rejected; check it in More → AI settings") from exc
    except anthropic.PermissionDeniedError as exc:
        raise AIError(503, "The Anthropic API key cannot use this model") from exc
    except anthropic.RateLimitError as exc:
        raise AIError(429, "Claude is rate limited right now; try again in a minute") from exc
    except anthropic.BadRequestError as exc:
        logger.error("Claude rejected the request", extra={"error_type": type(exc).__name__})
        raise AIError(502, "Claude could not process this request") from exc
    except anthropic.APIStatusError as exc:
        raise AIError(502, f"Claude is unavailable ({exc.status_code}); try again later") from exc
    except anthropic.APIConnectionError as exc:
        raise AIError(503, "Could not reach the Anthropic API from the server") from exc

    if response.stop_reason == "refusal":
        raise AIError(422, "Claude declined this request; try rephrasing it")
    if response.stop_reason == "max_tokens" or response.parsed_output is None:
        raise AIError(502, "Claude returned an incomplete answer; try again")
    return response.parsed_output


def strict_schema(output_type: type[BaseModel]) -> dict[str, Any]:
    """JSON schema in the form strict structured outputs require.

    Nested models are inlined, every property is required (optional values are
    nullable instead) and objects reject extra keys.
    """
    raw = output_type.model_json_schema()
    definitions = raw.get("$defs", {})

    def walk(node: dict[str, Any]) -> dict[str, Any]:
        if "$ref" in node:
            return walk(definitions[node["$ref"].rsplit("/", 1)[-1]])
        result = {key: value for key, value in node.items() if key not in {"title", "default", "$defs"}}
        if "properties" in result:
            result["properties"] = {name: walk(sub) for name, sub in result["properties"].items()}
            result["required"] = list(result["properties"])
            result["additionalProperties"] = False
        if "items" in result:
            result["items"] = walk(result["items"])
        if "anyOf" in result:
            result["anyOf"] = [walk(sub) for sub in result["anyOf"]]
        return result

    return walk(raw)


def _call_groq(
    output_type: type[BaseModel], system: str, prompt: str, effort: str, model: str, api_key: str | None,
    max_tokens: int = 16000,
) -> BaseModel:
    import groq

    options: dict[str, Any] = {}
    if model.startswith("openai/gpt-oss"):
        options["reasoning_effort"] = effort  # low / medium / high on reasoning models
    # Groq counts max_completion_tokens against the per-minute token limit (8,000 on the free tier) and
    # refuses oversized requests with 413 before generating anything, so keep the reservation modest.
    limit = min(max_tokens, GROQ_MAX_COMPLETION_TOKENS)
    shrunk = False
    # Groq occasionally produces output that fails its own schema check (a one-off sampling slip);
    # one automatic retry turns most of those into a normal answer.
    slip_retried = False
    for _attempt in range(3):
        try:
            response = get_groq_client(api_key).chat.completions.create(
                model=model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                response_format={
                    "type": "json_schema",
                    "json_schema": {"name": output_type.__name__, "strict": True, "schema": strict_schema(output_type)},
                },
                max_completion_tokens=limit,
                **options,
            )
        except groq.AuthenticationError as exc:
            raise AIError(503, "The Groq API key was rejected; check it in More → AI settings") from exc
        except groq.PermissionDeniedError as exc:
            raise AIError(503, "The Groq API key cannot use this model") from exc
        except groq.RateLimitError as exc:
            raise AIError(429, "Groq is rate limited right now; try again in a minute") from exc
        except groq.BadRequestError as exc:
            if "max completion tokens" in str(exc):
                raise AIError(502, "The answer was too long to finish; try again, or ask for a smaller scope") from exc
            code = _groq_error_code(exc)
            retry = not slip_retried and code in GROQ_RETRYABLE_CODES
            logger.warning("Groq rejected the request", extra={"error_type": type(exc).__name__, "error_code": code, "retrying": retry})
            if retry:
                slip_retried = True
                continue
            raise AIError(502, "Groq could not process this request; try again or rephrase it") from exc
        except groq.APIStatusError as exc:
            if exc.status_code == 413:
                logger.warning("Groq request exceeds the token limit", extra={"max_completion_tokens": limit})
                if not shrunk and limit > 3000:
                    # The check depends on recent usage; a short pause and a smaller reservation usually pass,
                    # while still leaving room for a full plan (about 4,500 tokens).
                    limit, shrunk = max(3000, limit * 3 // 4), True
                    time.sleep(GROQ_RETRY_PAUSE_SECONDS)
                    continue
                raise AIError(429, "This is more than your Groq plan allows per minute; wait a minute and "
                                   "try again, or ask for a smaller scope") from exc
            raise AIError(502, f"Groq is unavailable ({exc.status_code}); try again later") from exc
        except groq.APIConnectionError as exc:
            raise AIError(503, "Could not reach the Groq API from the server") from exc

        choice = response.choices[0] if response.choices else None
        content = choice.message.content if choice else None
        if choice is not None and choice.finish_reason == "length":
            raise AIError(502, "Groq returned an incomplete answer; try again")
        if choice is None or not content:
            if not slip_retried:
                slip_retried = True
                continue
            raise AIError(502, "Groq returned an incomplete answer; try again")
        try:
            return output_type.model_validate_json(content)
        except ValidationError as exc:
            if not slip_retried:
                slip_retried = True
                logger.warning("Groq answer failed validation; retrying")
                continue
            raise AIError(502, "Groq returned an answer in the wrong format; try again") from exc
    raise AIError(502, "Groq could not produce an answer; try again")  # pragma: no cover


GROQ_MAX_COMPLETION_TOKENS = 8000
GROQ_RETRY_PAUSE_SECONDS = 3
GROQ_RETRYABLE_CODES = {"json_validate_failed", "output_parse_failed", "tool_use_failed"}


def _groq_error_code(exc: Exception) -> str | None:
    """The machine-readable code of a Groq error (never the generated text, which can hold user data)."""
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        error = body.get("error", body)
        if isinstance(error, dict) and isinstance(error.get("code"), str):
            return error["code"]
    return None


class ConnectionCheck(BaseModel):
    reply: str


def test_connection() -> dict[str, Any]:
    """One tiny request to confirm the configured key and model work."""
    settings = ai_settings()
    started = time.monotonic()
    _call(ConnectionCheck, "This is a connection test. Set reply to the word ok.", "Connection test.", effort="low")
    return {
        "ok": True,
        "provider": settings["label"],
        "model": settings["model"],
        "latency_ms": round((time.monotonic() - started) * 1000),
    }


def _date_context(today: date) -> str:
    return f"Today is {WEEKDAYS[today.weekday()]} {today.isoformat()}."


def _valid_day(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        return None


def _clean_tags(tags: list[str]) -> list[str]:
    result: list[str] = []
    for tag in tags:
        tag = tag.strip().lstrip("#")[:100]
        if tag and tag.lower() not in {item.lower() for item in result}:
            result.append(tag)
    return result[:10]


# ------------------------------------------------------------- quick add
class QuickAddDraft(BaseModel):
    title: str
    description: str
    node_type: str
    priority: int
    start_date: str | None
    due_date: str | None
    tags: list[str]
    status: Literal["not_started", "in_progress"]
    parent_id: str | None




def parse_quick_add(text: str, today: date, candidates: list[dict[str, str]]) -> dict[str, Any]:
    listing = "\n".join(f"- {item['id']}: {item['path']}" for item in candidates) or "(none)"
    prompt = (
        f"{_date_context(today)}\n\nCandidate parent blocks (id: path):\n{listing}\n\n"
        f"Text to convert:\n<text>\n{text}\n</text>"
    )
    draft = _call(QuickAddDraft, QUICK_ADD_SYSTEM, prompt, effort="low")
    valid_parents = {item["id"] for item in candidates}
    start, due = _valid_day(draft.start_date), _valid_day(draft.due_date)
    if start and due and start > due:
        start = None
    return {
        "title": (draft.title.strip() or text.strip())[:300],
        "description": draft.description.strip()[:5000],
        "node_type": (draft.node_type.strip().lower() or "task")[:80],
        "priority": min(5, max(1, int(draft.priority))),
        "start_date": start,
        "due_date": due,
        "tags": _clean_tags(draft.tags),
        "status": draft.status,
        "parent_id": draft.parent_id if draft.parent_id in valid_parents else None,
    }


# ------------------------------------------------------------- breakdown
class ProposedBlock(BaseModel):
    title: str
    description: str
    node_type: str
    priority: int
    estimated_days: float | None


class BreakdownProposal(BaseModel):
    summary: str
    blocks: list[ProposedBlock]




def propose_breakdown(context: dict[str, Any], guidance: str, today: date) -> dict[str, Any]:
    existing = "\n".join(f"- {title}" for title in context["existing_children"]) or "(none)"
    prompt = (
        f"{_date_context(today)}\n\n"
        f"Project path: {context['path']}\n"
        f"Goal to break down: {context['title']}\n"
        f"Description: {context['description'] or '(none)'}\n"
        f"Status: {context['status']}; due: {context['due_date'] or 'not set'}\n"
        f"Existing sub-blocks:\n{existing}\n"
        + (f"\nUser guidance: {guidance}\n" if guidance else "")
    )
    proposal = _call(BreakdownProposal, BREAKDOWN_SYSTEM, prompt, effort="medium")
    existing_titles = {title.strip().lower() for title in context["existing_children"]}
    blocks = []
    for block in proposal.blocks:
        title = block.title.strip()[:300]
        if not title or title.lower() in existing_titles:
            continue
        blocks.append({
            "title": title,
            "description": block.description.strip()[:5000],
            "node_type": (block.node_type.strip().lower() or "task")[:80],
            "priority": min(5, max(1, int(block.priority))),
            "estimated_days": (
                round(max(0.0, min(float(block.estimated_days), 3650.0)), 1)
                if block.estimated_days is not None else None
            ),
        })
    return {"summary": proposal.summary.strip(), "blocks": blocks[:12]}


# ---------------------------------------------------------- weekly review
class ReviewFocus(BaseModel):
    node_id: str
    why: str


class WeeklyReview(BaseModel):
    headline: str
    wins: list[str]
    stuck: list[str]
    focus: list[ReviewFocus]
    advice: str
    reflection_question: str




def weekly_review(facts: dict[str, Any], today: date) -> dict[str, Any]:
    def lines(items: list[str]) -> str:
        return "\n".join(f"- {item}" for item in items) or "(none)"

    prompt = (
        f"{_date_context(today)} Review period: {(today - timedelta(days=7)).isoformat()} to {today.isoformat()}.\n\n"
        f"Completed this week:\n{lines(facts['completed'])}\n\n"
        f"Other activity: {facts['activity_summary']}\n\n"
        f"Overdue:\n{lines(facts['overdue'])}\n\n"
        f"In progress but idle for 2+ weeks:\n{lines(facts['stale'])}\n\n"
        f"Blocked:\n{lines(facts['blocked'])}\n\n"
        f"Project forecasts:\n{lines(facts['forecasts'])}\n\n"
        f"Patterns: {facts['patterns']}\n\n"
        f"Candidate focus items (id: title - reasons):\n{lines(facts['candidates'])}"
    )
    review = _call(WeeklyReview, REVIEW_SYSTEM, prompt, effort="medium")
    valid = facts["candidate_ids"]
    return {
        "headline": review.headline.strip(),
        "wins": [item.strip() for item in review.wins if item.strip()][:4],
        "stuck": [item.strip() for item in review.stuck if item.strip()][:3],
        "focus": [
            {"node_id": item.node_id, "title": valid[item.node_id], "why": item.why.strip()}
            for item in review.focus
            if item.node_id in valid
        ][:4],
        "advice": review.advice.strip(),
        "reflection_question": review.reflection_question.strip(),
    }


# ------------------------------------------------------------ full project plan
class PlanSubtask(BaseModel):
    title: str
    estimated_days: float | None


class PlanTask(BaseModel):
    title: str
    description: str
    node_type: str
    priority: int
    estimated_days: float | None
    due_date: str | None
    subtasks: list[PlanSubtask]


class PlanPhase(BaseModel):
    title: str
    description: str
    start_date: str | None
    due_date: str | None
    depends_on_previous: bool
    tasks: list[PlanTask]


class ProjectPlan(BaseModel):
    summary: str
    weekly_hours_assumed: float | None
    phases: list[PlanPhase]
    risks: list[str]




def _clamp_day(value: str | None, low: str, high: str | None) -> str | None:
    day = _valid_day(value)
    if day is None:
        return None
    if day < low:
        day = low
    if high and day > high:
        day = high
    return day


def _days(value: float | None) -> float | None:
    if value is None:
        return None
    return round(max(0.0, min(float(value), 3650.0)), 1)


def generate_plan(context: dict[str, Any], today: date) -> dict[str, Any]:
    """Return a validated, schedule-consistent plan proposal (nothing is saved)."""
    start = _valid_day(context.get("start_date")) or today.isoformat()
    deadline = _valid_day(context.get("due_date"))
    if deadline and deadline < start:
        deadline = None
    existing = "\n".join(f"- {title}" for title in context.get("existing", [])) or "(none)"
    hours = context.get("hours_per_week")
    prompt = (
        f"{_date_context(today)}\n\n"
        f"Goal: {context['title']}\n"
        f"Details: {context.get('description') or '(none)'}\n"
        + (f"Part of: {context['path']}\n" if context.get("path") else "")
        + f"Start date: {start}\n"
        f"Deadline: {deadline or 'none'}\n"
        f"Time available: {f'{hours:g} hours per week' if hours else 'not stated; assume a sustainable part-time pace'}\n"
        f"Already existing under this goal:\n{existing}\n"
        + (f"\nPlanner guidance from the user: {context['guidance']}\n" if context.get("guidance") else "")
    )
    # Claude plans at high effort; Groq's fast models do better at medium inside the free-tier token budget.
    plan = _call(ProjectPlan, PLAN_SYSTEM, prompt, effort="high", max_tokens=20000, groq_effort="medium")

    existing_titles = {title.strip().lower() for title in context.get("existing", [])}
    seen: set[str] = set(existing_titles)

    def fresh(title: str) -> str | None:
        title = title.strip()[:300]
        key = title.lower()
        if not title or key in seen:
            return None
        seen.add(key)
        return title

    phases = []
    previous_due = start
    for phase in plan.phases[:8]:
        title = fresh(phase.title)
        if title is None:
            continue
        phase_start = _clamp_day(phase.start_date, start, deadline) or previous_due
        phase_due = _clamp_day(phase.due_date, phase_start, deadline)
        tasks = []
        for task in phase.tasks[:8]:
            task_title = fresh(task.title)
            if task_title is None:
                continue
            subtasks = []
            for sub in task.subtasks[:6]:
                sub_title = sub.title.strip()[:300]
                if sub_title and sub_title.lower() not in {item["title"].lower() for item in subtasks}:
                    subtasks.append({"title": sub_title, "estimated_days": _days(sub.estimated_days)})
            tasks.append({
                "title": task_title,
                "description": task.description.strip()[:5000],
                "node_type": (task.node_type.strip().lower() or "task")[:80],
                "priority": min(5, max(1, int(task.priority))),
                "estimated_days": _days(task.estimated_days),
                "due_date": _clamp_day(task.due_date, phase_start, phase_due or deadline),
                "subtasks": subtasks,
            })
        if not tasks:
            continue
        phases.append({
            "title": title,
            "description": phase.description.strip()[:5000],
            "start_date": phase_start,
            "due_date": phase_due,
            "depends_on_previous": bool(phase.depends_on_previous) and bool(phases),
            "tasks": tasks,
        })
        previous_due = phase_due or phase_start
    if not phases:
        raise AIError(502, "The AI returned an empty plan; try again or add more detail")
    return {
        "summary": plan.summary.strip(),
        "weekly_hours_assumed": plan.weekly_hours_assumed,
        "risks": [risk.strip() for risk in plan.risks if risk.strip()][:4],
        "start_date": start,
        "due_date": deadline,
        "phases": phases,
    }


# ======================================================================
# V2: whole-tree generation, quick task and assist actions.
# Each returns a validated proposal; nothing here touches the database.
# ======================================================================
def generate_tree(request: dict[str, Any], today: date) -> dict[str, Any]:
    """Generate a complete project tree proposal from a description."""
    from backend.tree_builder import GeneratedTree, normalize_generated

    start = _valid_day(request.get("start_date")) or (today.isoformat() if request.get("due_date") else None)
    deadline = _valid_day(request.get("due_date"))
    if deadline and start and deadline < start:
        raise AIError(422, "The deadline is before the start date")
    detail = request.get("detail") or "standard"
    hours = request.get("hours_per_week")
    existing = request.get("existing") or []
    prompt = (
        f"{_date_context(today)}\n{TREE_DETAIL.get(detail, TREE_DETAIL['standard'])}\n\n"
        + (f"Project name: {request['title']}\n" if request.get("title") else "")
        + (f"This tree goes under the existing block: {request['context_path']}\n" if request.get("context_path") else "")
        + f"Start date: {start or 'not set (leave due dates null)'}\n"
        f"Deadline: {deadline or 'none'}\n"
        f"Time available: {f'{hours:g} hours per week' if hours else 'not stated'}\n"
        + ("Already existing (do not repeat):\n" + "\n".join(f"- {title}" for title in existing[:60]) + "\n"
           if existing else "")
        + (f"\nChanges the user wants compared with the previous draft: {request['feedback']}\n"
           if request.get("feedback") else "")
        + f"\nProject description:\n<description>\n{request['description']}\n</description>"
    )
    raw = _call(GeneratedTree, TREE_SYSTEM, prompt, effort="high", max_tokens=20000, groq_effort="medium")
    try:
        proposal = normalize_generated(raw, start, deadline)
    except ValueError as exc:
        raise AIError(502, "The AI returned an empty tree; try again or add more detail") from exc
    if request.get("title"):
        proposal["project"]["title"] = request["title"].strip()[:300]
    return proposal


class QuickTaskDraft(BaseModel):
    title: str
    description: str
    node_type: Literal["task", "subtask", "milestone"]
    priority: int
    due_date: str | None
    estimate_hours: float | None
    project_id: str | None
    parent_id: str | None
    depends_on: list[str]
    placement: Literal["clear", "ambiguous", "none"]
    candidate_ids: list[str]
    clarification_question: str
    plan_today: bool


def quick_task(text: str, today: date, blocks: list[dict[str, str]], context: str) -> dict[str, Any]:
    """Extract one task and where it belongs. ``blocks`` are the only valid ids."""
    listing = "\n".join(f"- {item['id']}: {item['path']}" for item in blocks) or "(no projects yet)"
    prompt = (
        f"{_date_context(today)}\nCurrent context: {context or 'none'}\n\n"
        f"Blocks the task can go under (id: path, the first part of the path is the project):\n{listing}\n\n"
        f"Sentence:\n<text>\n{text}\n</text>"
    )
    # A small output budget: Groq counts the reservation against the per-minute token limit.
    draft = _call(QuickTaskDraft, QUICK_TASK_SYSTEM, prompt, effort="low", max_tokens=2500)
    by_id = {item["id"]: item for item in blocks}
    parent = draft.parent_id if draft.parent_id in by_id else None
    project = draft.project_id if draft.project_id in by_id else None
    if parent:
        project = by_id[parent]["project_id"]
    elif project:
        project = by_id[project]["project_id"]
        parent = project
    candidates = [cid for cid in dict.fromkeys(draft.candidate_ids) if cid in by_id][:5]
    placement = draft.placement
    if placement == "ambiguous" and len(candidates) < 2:
        placement = "clear" if parent else "none"
    if placement == "clear" and not parent:
        placement = "none"
    due = _valid_day(draft.due_date)
    estimate = draft.estimate_hours
    return {
        "title": (draft.title.strip() or text.strip())[:300],
        "description": draft.description.strip()[:5000],
        "node_type": draft.node_type,
        "priority": min(5, max(1, int(draft.priority))),
        "due_date": due,
        "estimate_hours": round(float(estimate), 2) if estimate and estimate > 0 else None,
        "project_id": project if placement != "none" else None,
        "parent_id": parent if placement == "clear" else None,
        "depends_on": [item for item in dict.fromkeys(draft.depends_on) if item in by_id][:10],
        "placement": placement,
        "candidates": candidates if placement == "ambiguous" else [],
        "question": draft.clarification_question.strip()[:300] if placement == "ambiguous" else "",
        "plan_today": bool(draft.plan_today),
    }


# ------------------------------------------------------------- capture interpretation
class CaptureReading(BaseModel):
    kind: Literal["task", "idea", "completed", "blocker", "note"]
    action: Literal["create_task", "complete_node", "block_node", "update_node", "link", "journal", "plan", "none"]
    node_id: str | None
    parent_id: str | None
    title: str
    description: str
    priority: int
    due_date: str | None
    estimate_hours: float | None
    candidate_ids: list[str]
    question: str
    reason: str


# What an entry of each kind may lead to. A kind the user picked is never
# reinterpreted, and only "completed" can lead to completing a block.
CAPTURE_ACTIONS = {
    "task": {"create_task", "update_node", "link", "plan", "none"},
    "idea": {"create_task", "journal", "link", "none"},
    "completed": {"complete_node", "journal", "link", "none"},
    "blocker": {"block_node", "journal", "link", "create_task", "none"},
    "note": {"journal", "link", "none"},
}


def interpret_capture(text: str, today: date, blocks: list[dict[str, Any]], context: str,
                      chosen_kind: str | None = None) -> tuple[str, dict[str, Any]]:
    """(kind, proposal) for one captured entry. Only the listed ``blocks`` can be referred to."""
    # Short references instead of UUIDs: a third of the tokens, which matters on Groq's free tier.
    by_ref = {f"b{index}": item for index, item in enumerate(blocks, 1)}
    listing = "\n".join(f"- {ref} | {item['status']} | {item['path']}" for ref, item in by_ref.items())
    prompt = (
        f"{_date_context(today)}\nCurrent context: {context or 'none'}\n"
        + (f"The person marked this entry as: {chosen_kind}. Keep that kind.\n" if chosen_kind else "")
        + "\nExisting blocks (id | status | path, the first part of the path is the project):\n"
        f"{listing or '(nothing yet)'}\n\n<entry>\n{text}\n</entry>"
    )
    reading = _call(CaptureReading, CAPTURE_SYSTEM, prompt, effort="low", max_tokens=2500)
    kind = chosen_kind or reading.kind
    action = reading.action if reading.action in CAPTURE_ACTIONS[kind] else "none"
    node = by_ref.get(reading.node_id or "")
    parent = by_ref.get(reading.parent_id or "")
    candidates = [by_ref[ref]["id"] for ref in dict.fromkeys(reading.candidate_ids) if ref in by_ref][:5]
    if action in {"complete_node", "block_node", "update_node"}:
        if not node or node["is_project"] or node["status"] in {"completed", "cancelled"}:
            action = "none" if not node else "journal" if kind in {"completed", "blocker"} else "link"
    elif action in {"link", "journal"} and not node:
        action = "none"
    estimate = reading.estimate_hours
    placed = node or parent

    def readable(words: str) -> str:
        """The references mean nothing to the person, so show titles if the model repeats one."""
        named = re.sub(r"['“\"]?\b(b\d+)\b['”\"]?",
                       lambda found: f"“{by_ref[found[1]]['path'].split(' / ')[-1]}”" if found[1] in by_ref else found[0], words)
        return " ".join(named.split())[:300]

    return kind, {
        "source": "ai", "provider": served()["label"], "action": action,
        "node_id": node["id"] if node and action not in {"create_task", "plan", "none"} else None,
        "parent_id": parent["id"] if parent and action in {"create_task", "plan"} else None,
        "title": (" ".join(reading.title.split()) or text.strip())[:300],
        "description": reading.description.strip()[:5000],
        "priority": min(5, max(1, int(reading.priority))),
        "due_date": _valid_day(reading.due_date),
        "estimate_hours": round(float(estimate), 2) if estimate and estimate > 0 else None,
        "tags": [],
        "candidates": [] if placed else candidates,
        "question": readable(reading.question) if candidates and not placed else "",
        "reason": readable(reading.reason),
    }


# --------------------------------------------------------------- assist actions
class DescriptionProposal(BaseModel):
    description: str
    rationale: str


class MissingStep(BaseModel):
    parent_id: str
    title: str
    description: str
    type: Literal["milestone", "task", "subtask"]
    priority: int
    estimate_hours: float | None
    rationale: str


class MissingSteps(BaseModel):
    steps: list[MissingStep]
    summary: str


class Blocker(BaseModel):
    title: str
    explanation: str
    severity: Literal["low", "medium", "high"]
    mitigation: str
    node_id: str | None


class BlockerReport(BaseModel):
    blockers: list[Blocker]
    summary: str


class NextAction(BaseModel):
    node_id: str
    reason: str


class NextActions(BaseModel):
    actions: list[NextAction]
    summary: str


class Group(BaseModel):
    title: str
    description: str
    child_ids: list[str]


class Reorganization(BaseModel):
    groups: list[Group]
    ungrouped: list[str]
    order: list[str]
    rationale: str


ASSIST_ACTIONS: dict[str, type[BaseModel]] = {
    "improve_description": DescriptionProposal,
    "missing_steps": MissingSteps,
    "blockers": BlockerReport,
    "next_actions": NextActions,
    "reorganize": Reorganization,
}


def assist(action: str, context: dict[str, Any], guidance: str, today: date) -> dict[str, Any]:
    """Run one assist action on a block. ``context`` lists the only ids the model may use."""
    output_type = ASSIST_ACTIONS.get(action)
    if output_type is None:
        raise AIError(422, "Unknown assist action")
    lines = "\n".join(context["outline"]) or "(no sub-blocks)"
    prompt = (
        f"{_date_context(today)}\n\nBlock: {context['path']}\nType: {context['node_type']}\n"
        f"Status: {context['status']}; priority {context['priority']}; due {context['due_date'] or 'none'}\n"
        f"Description: {context['description'] or '(none)'}\n"
        f"Prerequisites: {', '.join(context['prerequisites']) or 'none'}\n\n"
        f"Branch outline (id | type | status | title; indentation shows nesting):\n{lines}\n"
        + (f"\nUser guidance: {guidance}\n" if guidance else "")
    )
    effort = "medium" if action in {"missing_steps", "reorganize", "blockers"} else "low"
    result = _call(output_type, ASSIST_SYSTEMS[action], prompt, effort=effort, max_tokens=4000)
    ids = set(context["ids"])
    open_ids = set(context["open_ids"])
    children = list(context["child_ids"])
    if action == "improve_description":
        text = result.description.strip()
        if not text:
            raise AIError(502, "The AI returned an empty description; try again")
        return {"action": action, "description": text[:5000], "rationale": result.rationale.strip()}
    if action == "missing_steps":
        steps = []
        for step in result.steps[:8]:
            title = " ".join(step.title.split())[:300]
            if not title:
                continue
            steps.append({
                "parent_id": step.parent_id if step.parent_id in ids else context["id"],
                "title": title, "description": step.description.strip()[:2000], "type": step.type,
                "priority": min(5, max(1, int(step.priority))),
                "estimate_hours": round(step.estimate_hours, 1) if step.estimate_hours and step.estimate_hours > 0 else None,
                "rationale": step.rationale.strip(),
            })
        return {"action": action, "steps": steps, "summary": result.summary.strip()}
    if action == "blockers":
        return {"action": action, "summary": result.summary.strip(), "blockers": [
            {"title": item.title.strip()[:300], "explanation": item.explanation.strip(), "severity": item.severity,
             "mitigation": item.mitigation.strip(), "node_id": item.node_id if item.node_id in ids else None}
            for item in result.blockers[:6] if item.title.strip()
        ]}
    if action == "next_actions":
        actions, seen = [], set()
        for item in result.actions:
            if item.node_id in open_ids and item.node_id not in seen:
                seen.add(item.node_id)
                actions.append({"node_id": item.node_id, "reason": item.reason.strip()})
        return {"action": action, "summary": result.summary.strip(), "actions": actions[:5]}
    # reorganize: every direct child exactly once; invented ids dropped.
    placed: set[str] = set()
    groups = []
    for group in result.groups[:6]:
        members = [cid for cid in dict.fromkeys(group.child_ids) if cid in children and cid not in placed]
        title = " ".join(group.title.split())[:300]
        if title and members:
            placed.update(members)
            groups.append({"title": title, "description": group.description.strip()[:1000], "child_ids": members})
    ungrouped = [cid for cid in children if cid not in placed]
    group_titles = {group["title"] for group in groups}
    order = [item for item in dict.fromkeys(result.order) if item in group_titles or item in ungrouped]
    order += [group["title"] for group in groups if group["title"] not in order]
    order += [cid for cid in ungrouped if cid not in order]
    return {"action": action, "groups": groups, "ungrouped": ungrouped, "order": order,
            "rationale": result.rationale.strip()}
