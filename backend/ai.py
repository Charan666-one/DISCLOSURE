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

import importlib.util
import logging
import os
import time
from datetime import date, timedelta
from functools import lru_cache
from typing import Any, Callable, Literal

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
    return {
        "enabled": enabled,
        "provider": provider,
        "label": info["label"],
        "model": _model_for(provider, stored),
        "api_key": _api_key(provider, stored),  # None: let the SDK read its environment variable
        "reason": reason,
    }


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
    if settings["provider"] == "groq":
        return _call_groq(output_type, system, prompt, groq_effort or effort, settings["model"], settings["api_key"], max_tokens)
    return _call_anthropic(output_type, system, prompt, effort, settings["model"], settings["api_key"], max_tokens)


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


QUICK_ADD_SYSTEM = """You turn one line of free text into a draft block for a personal goal tracker.
Rules:
- title: short, imperative, without dates, priority words or hashtags.
- description: only details the user actually wrote beyond the title; otherwise "".
- node_type: one lowercase word such as task, goal, milestone, habit, project or research.
- priority: 1 (low) to 5 (high). Explicit markers win: !high, !urgent or p5 mean 5; !low or p1 mean 1; pN means N. Otherwise words like important, urgent or asap mean 4 or 5, someday means 1 or 2, and no signal means 3.
- dates: resolve relative dates ("friday", "next week", "in 3 days") against today's date, ISO YYYY-MM-DD; null when absent.
- tags: hashtags or obvious topic words the user wrote; at most 5; no '#'.
- status: in_progress only if the user says they already started.
- parent_id: the id of the best-fitting existing block from the candidate list, or null if none clearly fits. Never invent ids."""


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


BREAKDOWN_SYSTEM = """You help someone break a goal in their personal tracker into the next level of concrete sub-blocks.
Rules:
- Propose between 3 and 8 sub-blocks, in the order they should be done.
- Each title is a short, specific, verifiable action or milestone (no numbering).
- description: one sentence on what "done" looks like.
- Do not repeat blocks that already exist under this goal.
- node_type: one lowercase word (task, milestone, research, habit, ...).
- priority: 1 (low) to 5 (high), relative to the other proposed blocks.
- estimated_days: realistic effort in days for one person, or null if unknowable.
- summary: one sentence explaining the approach.
Match the user's language and level of ambition."""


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


REVIEW_SYSTEM = """You are a warm, concise coach writing someone's weekly review of their personal goals.
You receive facts computed from their tracker. Use only those facts; never invent progress.
- headline: one sentence capturing the week.
- wins: up to 4 concrete accomplishments (empty if none; then be encouraging, not fake).
- stuck: up to 3 things that are overdue, stale, blocked or at risk, phrased constructively.
- focus: 2 to 4 items for next week, chosen ONLY from the candidate list, each with a one-sentence why.
- advice: one practical suggestion based on their patterns.
- reflection_question: one short question to think about.
Plain sentences, no markdown."""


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


PLAN_SYSTEM = """You are an expert planner. You create a complete, realistic, executable plan for one goal in a personal goal tracker.
Structure: phases (milestones, in order) -> tasks -> optional subtasks.
Rules:
- 3 to 7 phases. Each phase is a meaningful milestone with a clear outcome; its description says what "done" looks like.
- Keep every description to one short sentence.
- 2 to 7 tasks per phase. Each task title is a specific, verifiable action starting with a verb (no numbering, no dates in titles).
- Subtasks only where a task clearly needs 2 to 5 concrete steps; otherwise an empty list. Never more than 5.
- Do not repeat anything listed as already existing.
- node_type: one lowercase word (task, research, practice, milestone, habit, review ...).
- priority: 1 (low) to 5 (high); reserve 5 for critical-path work.
- estimated_days: realistic effort in working days for this person, using their weekly hours; null if unknowable.
- Dates: ISO YYYY-MM-DD, never before the start date. Schedule phases sequentially with realistic durations that fit the weekly hours.
  If there is a deadline, every date must be on or before it; if the work cannot fit, plan the most valuable scope and say so in risks.
  If there is no deadline, schedule at a sustainable pace. Task due dates must fall inside their phase.
- depends_on_previous: true when the phase cannot start before the previous one is finished.
- Include a final phase or task to review, test, publish or celebrate the result when that fits the goal.
- summary: two sentences describing the approach and pace. risks: up to 4 short, specific risks with mitigations.
Match the language and ambition of the goal. Use only the information given; ask nothing."""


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
