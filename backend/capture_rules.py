"""Offline understanding of a quick capture: what kind of entry it is, which
existing block it is about, and what could be done with it.

Pure functions over text and an in-memory tree: no database, no network, no AI.
The result is only ever a *proposal*; nothing here changes a project.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from backend.insights import parse_day, parse_quick_add, tokenize
from backend.tree import NodeTree

KINDS = ("task", "idea", "completed", "blocker", "note")
DONE_STATUSES = {"completed", "cancelled"}
STRONG, WEAK = 0.75, 0.5
LONG_TEXT = 220  # characters: longer entries usually hold more than one instruction

HOURS = re.compile(r"\b(\d+(?:\.\d+)?)\s*(h|hr|hrs|hours?)\b|\b(\d+)\s*(m|min|mins|minutes)\b", re.I)


def _any(*words: str) -> str:
    return "(?:" + "|".join(words) + ")"


_NOT_BLOCKED = re.compile(r"\b(?:no longer|not|isn'?t|aren'?t|never)\s+(?:blocked|stuck|struggling)\b", re.I)
_BLOCKER = re.compile(
    r"\b(?:blocked|stuck|struggling)\b"
    r"|\b(?:having|have|had) (?:trouble|difficulty|problems?|issues?)\b"
    r"|\b(?:keeps?|is|are|still) (?:failing|broken|not working|crashing)\b|\b(?:doesn'?t|does not|won'?t) work\b"
    r"|\bkeeps? (?:crashing|breaking)\b|^(?:i\s+)?(?:can'?t|cannot|am unable to|unable to|don'?t understand)\b"
    r"|\b(?:i'?m|i am|still) (?:confused|waiting (?:on|for))\b|^waiting (?:on|for)\b"
    r"|^[\w -]{2,60}\bfails\b", re.I)
_PAST = _any("completed", "finished", "solved", "fixed", "shipped", "submitted", "implemented", "wrote", "built",
             "deployed", "passed", "learned", "learnt", "studied", "practiced", "practised", "revised", "reviewed",
             "watched", "debugged", "launched", "merged", "tested", "cleaned", "refactored", "resolved", "did", "made",
             "added", "attended", "delivered", "released", "published", "designed", "updated", "worked on", "sent")
_COMPLETED = re.compile(
    rf"^(?:i(?:'?ve| have)?\s+)?(?:just\s+|finally\s+|already\s+|today\s+i\s+)?(?:{_PAST})\b"
    r"|^i(?:'?ve| have)?\s+(?:just |finally |already )?(?:read|spent)\b|^spent\b|^done\b|^i(?:'m| am) done with\b"
    r"|\b(?:is|are) (?:now |finally )?(?:done|complete|completed|finished|fixed|working now)\s*[.!]*$", re.I)
_NOT_DONE = re.compile(
    r"^(?:if|when|once|after|until|unless)\b|\b(?:haven'?t|have not|not|isn'?t|didn'?t|never)\s+(?:\w+\s+)?"
    r"(?:completed?|finished?|done|fixed|solved)\b|\?\s*$", re.I)
_IDEA = re.compile(r"^(?:idea|what if|maybe|explore|consider|think about|brainstorm|could we|it would be)\b|\bidea\b", re.I)
_GOAL = re.compile(
    r"^(?:i (?:want|need|plan|have) to\s+|goal:?\s+)?"
    r"(?:(?:prepare|study|train) for\b|(?:learn|master|become|get certified|get fit)\b"
    rf"|(?:build|create|develop|launch|start|design)\b.*\b{_any('app', 'application', 'platform', 'startup', 'business', 'company', 'website', 'product', 'assistant', 'saas', 'game', 'course', 'portfolio')}\b)",
    re.I)
_SMALL_EVENT = re.compile(r"\b(?:meeting|call|stand-?up|dinner|lunch|appointment|trip to|visit)\b", re.I)
_STRUCTURE = re.compile(
    r"^(?:add|create|make|draft|set up|build|plan)\b.*\b"
    r"(?:schedule|roadmap|phase|phases|timetable|curriculum|syllabus|study plan|revision plan|milestones|breakdown)\b", re.I)
_TASK = re.compile(
    r"^(?:todo|to do|to-do|remember to|don'?t forget to|(?:i |we )?(?:need|have|must|should|want|ought)(?: to)?)\b"
    rf"|^{_any('add', 'apply', 'arrange', 'ask', 'book', 'build', 'buy', 'call', 'cancel', 'change', 'check', 'clean', 'collect', 'complete', 'configure', 'contact', 'create', 'debug', 'define', 'deploy', 'design', 'develop', 'do', 'document', 'download', 'draft', 'email', 'evaluate', 'finalize', 'find', 'finish', 'fix', 'follow up', 'get', 'go', 'implement', 'improve', 'install', 'integrate', 'investigate', 'launch', 'learn', 'make', 'measure', 'merge', 'message', 'migrate', 'move', 'optimize', 'order', 'organize', 'pay', 'plan', 'practice', 'practise', 'prepare', 'publish', 'read', 'refactor', 'register', 'remove', 'renew', 'reorganize', 'replace', 'reply', 'research', 'resolve', 'restructure', 'review', 'revise', 'rework', 'run', 'schedule', 'send', 'set up', 'setup', 'ship', 'solve', 'start', 'study', 'submit', 'talk to', 'test', 'train', 'update', 'upload', 'watch', 'write')}\b",
    re.I)

# Words that say what happened rather than what it is about; ignored when matching blocks.
_FILLER = {
    "complete", "finish", "done", "solve", "fix", "struggle", "stuck", "block", "today", "yesterday", "tomorrow",
    "work", "start", "learn", "study", "spent", "spend", "day", "chapter", "topic", "just", "finally", "still",
    "trouble", "problem", "issue", "help", "am", "ve", "need", "can", "cannot", "explore", "idea", "because", "all",
    "hour", "morning", "evening", "week", "add", "prepare", "next", "if", "no", "not", "longer", "haven",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
}


def _stem(token: str) -> str:
    """``tokenize`` strips simple suffixes; also fold "completed"/"complete" and "semaphores"/"semaphore"."""
    token = token[:-1] if len(token) > 4 and token.endswith("e") else token
    return token[:-1] if len(token) > 4 and token[-1] == token[-2] and token[-1] not in "sl" else token


_FILLER_STEMS = {_stem(word) for word in _FILLER}


def subject_tokens(text: str) -> set[str]:
    return {stem for stem in map(_stem, tokenize(text)) if stem not in _FILLER_STEMS}


def classify(text: str) -> str:
    """The kind of entry, from its wording alone."""
    line = " ".join(text.replace("’", "'").split())
    if not _NOT_DONE.search(line) and _COMPLETED.search(line):
        return "completed"
    if _BLOCKER.search(line) and not _NOT_BLOCKED.search(line) and not line.endswith("?"):
        # "Fix the login that keeps failing" is work to do, not a report of being stuck.
        if not re.match(r"(?:fix|resolve|debug|investigate|solve)\b", line, re.I):
            return "blocker"
    if _IDEA.search(line):
        return "idea"
    if _GOAL.search(line) or _TASK.search(line):
        return "task"
    # A deadline or an effort marker means there is something to do.
    if re.search(r"(?<!\w)(?:!high|!low|!urgent|!!|p[1-5]\b)", line, re.I):
        return "task"
    if re.search(r"\b(?:by|due)\s+(?:today|tomorrow|next|mon|tue|wed|thu|fri|sat|sun|end of|\d{4}-)", line, re.I):
        return "task"
    return "note"


def match_blocks(text: str, tree: NodeTree, limit: int = 5) -> list[tuple[str, float]]:
    """Existing blocks the text talks about, best first, scored 0 to 1.

    Mostly "how much of the block's title appears in the text", plus how much
    of the text the title explains.
    """
    words = subject_tokens(text)
    if not words:
        return []
    scored = []
    for node_id, row in tree.rows.items():
        if row["node_type"] == "inbox" or row["status"] == "cancelled":
            continue
        title = subject_tokens(row["title"])
        shared = len(title & words)
        if not shared:
            continue
        score = 0.6 * shared / len(title) + 0.4 * shared / len(words)
        if score >= WEAK:
            open_first = row["status"] not in DONE_STATUSES
            scored.append((round(score, 3), open_first, node_id))
    scored.sort(key=lambda item: (-item[0], not item[1]))
    return [(node_id, score) for score, _, node_id in scored[:limit]]


def _confident(matches: list[tuple[str, float]], tree: NodeTree) -> str | None:
    """The one block clearly meant, or None when nothing or several things fit."""
    if not matches or matches[0][1] < STRONG:
        return None
    if len(matches) > 1 and matches[0][1] - matches[1][1] < 0.08:
        first, second = (tree.rows[matches[index][0]]["status"] in DONE_STATUSES for index in (0, 1))
        if first == second:
            return None
    return matches[0][0]


def _draft(text: str, today: date) -> dict[str, Any]:
    draft = parse_quick_add(text, today)
    title, estimate = draft["title"], None
    if match := HOURS.search(title):
        estimate = float(match.group(1)) if match.group(1) else round(int(match.group(3)) / 60, 2)
        title = " ".join((title[: match.start()] + title[match.end():]).split()).strip(" ,-")
    title = re.sub(r"^(?:todo:?|to[- ]do:?|remember to|don'?t forget to|(?:i |we )?(?:need|have|want) to)\s+", "",
                   title, flags=re.I).strip(" .") or text.strip()
    return {"title": (title[:1].upper() + title[1:])[:300], "due_date": draft["due_date"],
            "priority": draft["priority"], "estimate_hours": estimate, "tags": draft["tags"]}


def empty_proposal() -> dict[str, Any]:
    return {
        "source": "rules", "provider": None, "action": "none", "node_id": None, "parent_id": None,
        "title": "", "description": "", "priority": 3, "due_date": None, "estimate_hours": None, "tags": [],
        "candidates": [], "question": "", "reason": "",
    }


def interpret(text: str, tree: NodeTree, today: date, context_project: str | None = None,
              chosen_kind: str | None = None) -> tuple[str, dict[str, Any], bool]:
    """(kind, proposal, needs_ai).

    ``needs_ai`` is True only for entries the rules cannot place on their own:
    several instructions in one entry, a structural change, or progress and
    blockers whose block is unclear. Ordinary entries never ask for AI.
    """
    context_project = context_project if context_project in tree.rows else None
    if context_project and tree.rows[context_project]["node_type"] == "inbox":
        context_project = None
    matching_text = text
    tagged_project = None
    if tag := re.search(r"(?<!\w)@([\w-]{2,60})", text):
        wanted = tag.group(1).lower().replace("-", " ")
        hits = [row["id"] for row in tree.children.get(None, [])
                if row["node_type"] != "inbox" and row["title"].lower().startswith(wanted)]
        if len(hits) == 1:
            tagged_project = hits[0]
            matching_text = " ".join((text[: tag.start()] + text[tag.end():]).split())
    kind = chosen_kind or classify(matching_text)
    draft = _draft(matching_text, today)
    # "Deployment is blocked because the database fails" is about the deployment.
    topic = re.split(r"\b(?:because|since|due to|as)\b", matching_text, maxsplit=1, flags=re.I)[0] if kind == "blocker" else ""
    matches = match_blocks(topic if subject_tokens(topic) else matching_text, tree)
    if tagged_project:
        matches = [item for item in matches if tree.project_of(item[0]) == tagged_project]
    target = _confident(matches, tree)
    project = tagged_project or (tree.project_of(target) if target else None)
    has_projects = any(row["node_type"] != "inbox" for row in tree.children.get(None, []))
    proposal = {**empty_proposal(), **draft}
    if not target and matches:
        proposal["candidates"] = [node_id for node_id, _ in matches]
    needs_ai = False
    line = " ".join(matching_text.split())

    if kind in {"completed", "blocker"}:
        proposal.update(due_date=None, estimate_hours=None, priority=3)
        is_block = bool(target) and tree.rows[target]["parent_id"] is not None
        is_open = is_block and tree.rows[target]["status"] not in DONE_STATUSES
        # Only "I finished X" may suggest completing X; "worked on X" is progress, not completion.
        partial = re.search(r"\b(?:spent|worked on|part of|half|some of|started|most of)\b", line, re.I)
        if kind == "completed" and is_open and not partial:
            proposal.update(action="complete_node", node_id=target, reason="This block matches what you finished")
        elif kind == "blocker" and is_open and re.search(r"\bblocked\b", line, re.I):
            proposal.update(action="block_node", node_id=target, reason="You said this block is blocked")
        elif target or project:
            proposal.update(action="journal", node_id=target or project, reason="Mentions this block")
        else:
            needs_ai = has_projects
    elif kind == "task":
        soon = draft["due_date"] and parse_day(draft["due_date"]) <= today + timedelta(days=14)
        goal = _GOAL.search(line) and not soon and not _SMALL_EVENT.search(line)
        if target and tree.rows[target]["parent_id"] is not None:
            if tree.rows[target]["status"] in DONE_STATUSES:
                proposal.update(action="create_task", parent_id=tree.rows[target]["parent_id"],
                                reason="A similar block is already completed")
            elif draft["due_date"] or draft["priority"] != 3 or draft["estimate_hours"]:
                proposal.update(action="update_node", node_id=target, reason="Already in your plan; updates its details")
            else:
                proposal.update(action="link", node_id=target, reason="Already in your plan")
        elif _STRUCTURE.search(line) and not soon:
            proposal.update(action="plan", parent_id=target or project or context_project,
                            reason="This changes the plan's structure, so it gets a preview")
            needs_ai = has_projects and not (target or project)
        elif target:  # the project itself is already there
            proposal.update(action="link", node_id=target, reason="This project already exists")
        elif goal:
            proposal.update(action="plan", reason="A large goal: plan it as its own project")
        elif tagged_project:
            proposal.update(action="create_task", parent_id=tagged_project, reason="You named this project")
        elif len(matches) == 1 or (len(matches) > 1 and matches[0][1] - matches[1][1] >= 0.08):
            proposal.update(action="create_task", parent_id=matches[0][0], reason="Closest matching block")
        elif context_project:
            proposal.update(action="create_task", parent_id=context_project, reason="The project you were viewing")
    elif target or project:
        proposal.update(action="journal", node_id=target or project, reason="Mentions this block")

    # Three or more sentences with something to do in them, or a long entry, is more than one instruction.
    sentences = [part for part in re.split(r"(?<=[.!?;])\s+|\n+", text.strip()) if part]
    several = len(sentences) >= 3 and any(classify(part) != "note" for part in sentences)
    if chosen_kind not in {"note", "idea"} and (len(text) > LONG_TEXT or several):
        needs_ai = True
    return kind, proposal, needs_ai
