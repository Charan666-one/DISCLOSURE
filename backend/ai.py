"""Optional AI assistance, powered by Claude (Anthropic) or Groq.

Design rules (see README "AI and machine learning"):
* Off unless a provider credential is configured: ANTHROPIC_API_KEY (or
  ANTHROPIC_AUTH_TOKEN) for Claude, GROQ_API_KEY for Groq.  When both are set,
  Claude is used unless DISCLOSURE_AI_PROVIDER=groq.  DISCLOSURE_AI=off forces
  everything off.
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
from datetime import date, timedelta
from functools import lru_cache
from typing import Any, Literal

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
def _has_credential(provider: str) -> bool:
    if provider == "anthropic":
        return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
    return bool(os.environ.get("GROQ_API_KEY"))


def _model_for(provider: str) -> str:
    override = os.environ.get("DISCLOSURE_AI_MODEL", "").strip()
    # Ignore a model ID that obviously belongs to the other provider (e.g. after switching keys).
    if override and override.startswith("claude-") == (provider == "anthropic"):
        return override
    return PROVIDERS[provider]["model"]


def ai_settings() -> dict[str, Any]:
    switch = os.environ.get("DISCLOSURE_AI", "auto").strip().lower()
    choice = os.environ.get("DISCLOSURE_AI_PROVIDER", "auto").strip().lower()
    if choice in PROVIDERS:
        provider = choice
    elif _has_credential("anthropic"):
        provider = "anthropic"
    elif _has_credential("groq"):
        provider = "groq"
    else:
        provider = "anthropic"  # DISCLOSURE_AI=on with credentials from `ant auth login`
    info = PROVIDERS[provider]
    installed = importlib.util.find_spec(info["package"]) is not None
    enabled = installed and switch not in OFF_VALUES and (_has_credential(provider) or switch == "on")
    if enabled:
        reason = None
    elif switch in OFF_VALUES:
        reason = "Disabled with DISCLOSURE_AI=off"
    elif not installed:
        reason = f"Install the {info['package']} package"
    elif choice in PROVIDERS:
        reason = f"Set {info['key']} on the server to enable AI features"
    else:
        reason = "Set GROQ_API_KEY or ANTHROPIC_API_KEY on the server to enable AI features"
    return {
        "enabled": enabled,
        "provider": provider,
        "label": info["label"],
        "model": _model_for(provider),
        "reason": reason,
    }


@lru_cache(maxsize=1)
def _client():
    import anthropic

    return anthropic.Anthropic(timeout=90.0, max_retries=2)


def get_client():
    """Indirection so tests can substitute a fake Anthropic client."""
    return _client()


@lru_cache(maxsize=1)
def _groq_client():
    import groq

    return groq.Groq(timeout=60.0, max_retries=2)


def get_groq_client():
    """Indirection so tests can substitute a fake Groq client."""
    return _groq_client()


def _call(output_type: type[BaseModel], system: str, prompt: str, effort: str) -> BaseModel:
    settings = ai_settings()
    if not settings["enabled"]:
        raise AIError(503, settings["reason"])
    if settings["provider"] == "groq":
        return _call_groq(output_type, system, prompt, effort, settings["model"])
    return _call_anthropic(output_type, system, prompt, effort, settings["model"])


def _call_anthropic(output_type: type[BaseModel], system: str, prompt: str, effort: str, model: str) -> BaseModel:
    import anthropic

    try:
        response = get_client().beta.messages.parse(
            model=model,
            max_tokens=16000,
            system=system,
            messages=[{"role": "user", "content": prompt}],
            output_format=output_type,
            output_config={"effort": effort},
            # If a safety classifier declines, retry server-side on Anthropic's recommended model.
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )
    except anthropic.AuthenticationError as exc:
        raise AIError(503, "The Anthropic API key was rejected; check ANTHROPIC_API_KEY") from exc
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


def _call_groq(output_type: type[BaseModel], system: str, prompt: str, effort: str, model: str) -> BaseModel:
    import groq

    options: dict[str, Any] = {}
    if model.startswith("openai/gpt-oss"):
        options["reasoning_effort"] = effort  # low / medium / high on reasoning models
    try:
        response = get_groq_client().chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            response_format={
                "type": "json_schema",
                "json_schema": {"name": output_type.__name__, "strict": True, "schema": strict_schema(output_type)},
            },
            max_completion_tokens=8000,
            **options,
        )
    except groq.AuthenticationError as exc:
        raise AIError(503, "The Groq API key was rejected; check GROQ_API_KEY") from exc
    except groq.PermissionDeniedError as exc:
        raise AIError(503, "The Groq API key cannot use this model") from exc
    except groq.RateLimitError as exc:
        raise AIError(429, "Groq is rate limited right now; try again in a minute") from exc
    except groq.BadRequestError as exc:
        logger.error("Groq rejected the request", extra={"error_type": type(exc).__name__})
        raise AIError(502, "Groq could not process this request; try again or rephrase it") from exc
    except groq.APIStatusError as exc:
        raise AIError(502, f"Groq is unavailable ({exc.status_code}); try again later") from exc
    except groq.APIConnectionError as exc:
        raise AIError(503, "Could not reach the Groq API from the server") from exc

    choice = response.choices[0] if response.choices else None
    content = choice.message.content if choice else None
    if choice is None or choice.finish_reason == "length" or not content:
        raise AIError(502, "Groq returned an incomplete answer; try again")
    try:
        return output_type.model_validate_json(content)
    except ValidationError as exc:
        raise AIError(502, "Groq returned an answer in the wrong format; try again") from exc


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
