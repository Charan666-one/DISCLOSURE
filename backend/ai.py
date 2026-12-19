"""Optional Claude-powered assistance.

Design rules (see README "AI and ML"):
* Off unless an Anthropic credential is configured (ANTHROPIC_API_KEY or
  ANTHROPIC_AUTH_TOKEN); DISCLOSURE_AI=off forces it off.
* Claude only *proposes*.  Every response is a draft the user reviews in the UI;
  nothing here writes to the database.
* Only the text needed for the request is sent (titles, descriptions, dates,
  statuses).  Notes and attachments are never sent.
* Output is constrained with structured outputs and re-validated server-side.
"""

from __future__ import annotations

import importlib.util
import logging
import os
from datetime import date, timedelta
from functools import lru_cache
from typing import Any, Literal

from pydantic import BaseModel

logger = logging.getLogger("disclosure.ai")
DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


class AIError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


# ----------------------------------------------------------------- settings
def ai_settings() -> dict[str, Any]:
    switch = os.environ.get("DISCLOSURE_AI", "auto").strip().lower()
    has_credential = bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
    installed = importlib.util.find_spec("anthropic") is not None
    enabled = installed and switch not in {"off", "0", "false", "no"} and (has_credential or switch == "on")
    return {
        "enabled": enabled,
        "model": os.environ.get("DISCLOSURE_AI_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL,
        "reason": None if enabled else (
            "Install the anthropic package" if not installed
            else "Disabled with DISCLOSURE_AI=off" if switch in {"off", "0", "false", "no"}
            else "Set ANTHROPIC_API_KEY on the server to enable Claude features"
        ),
    }


@lru_cache(maxsize=1)
def _client():
    import anthropic

    return anthropic.Anthropic(timeout=90.0, max_retries=2)


def get_client():
    """Indirection so tests can substitute a fake client."""
    return _client()


def _call(output_type: type[BaseModel], system: str, prompt: str, effort: str) -> BaseModel:
    settings = ai_settings()
    if not settings["enabled"]:
        raise AIError(503, settings["reason"])
    import anthropic

    try:
        response = get_client().beta.messages.parse(
            model=settings["model"],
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
- priority: 1 (low) to 5 (high); 3 when the text gives no signal.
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
