"""Local, private machine-learning insights.

Everything here runs in-process on your own tracker history: no network calls,
no third-party models.  The techniques are deliberately small and explainable:

* TF-IDF text vectors + cosine similarity  -> similar/duplicate blocks, tag suggestions
* k-nearest-neighbour regression           -> "how long will this take?" from blocks you finished
  (evaluated with leave-one-out error against a global-median baseline)
* linear progress velocity                 -> per-project finish forecast and deadline risk
* transparent weighted scoring             -> "next best actions" with human-readable reasons
* simple aggregates                        -> weekly completions, best weekday, on-time rate
* rule-based parser                        -> natural-language quick add that works offline
"""

from __future__ import annotations

import math
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import cached_property
from datetime import date, datetime, timedelta, timezone
from statistics import median
from typing import Any, Iterable

from backend.tree import NodeTree, json_value

OPEN_STATUSES = {"not_started", "in_progress", "blocked", "paused"}
DONE_STATUSES = {"completed", "cancelled"}
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MIN_DURATION_SAMPLES = 3
STALE_DAYS = 14

STOPWORDS = frozenset(
    """a an and are as at be but by for from has have how i in into is it its my of on or our
    so that the their then there these this to up was we what when which will with you your do
    get make new task goal block project""".split()
)


# --------------------------------------------------------------------------- text
def tokenize(text: str) -> list[str]:
    tokens = []
    for token in re.findall(r"[a-z0-9]+", text.lower()):
        if len(token) < 2 or token in STOPWORDS:
            continue
        for suffix in ("ing", "ies", "ed", "es", "s"):
            if len(token) > len(suffix) + 3 and token.endswith(suffix):
                token = token[: -len(suffix)] + ("y" if suffix == "ies" else "")
                break
        tokens.append(token)
    return tokens


def node_text(row: Any) -> str:
    tags = row["tags"]
    if isinstance(tags, str):
        tags = json_value(tags) or []
    return " ".join([row["title"], row["title"], row["description"] or "", " ".join(tags), row["node_type"] or ""])


class TfidfIndex:
    """A tiny TF-IDF vector space over node text (pure Python, sparse dicts)."""

    def __init__(self, documents: dict[str, str]) -> None:
        tokenized = {key: tokenize(text) for key, text in documents.items()}
        document_frequency: Counter[str] = Counter()
        for tokens in tokenized.values():
            document_frequency.update(set(tokens))
        total = len(tokenized)
        self.idf = {
            term: math.log((1 + total) / (1 + count)) + 1.0 for term, count in document_frequency.items()
        }
        self.default_idf = math.log(1 + total) + 1.0
        self.vectors = {key: self.vectorize_tokens(tokens) for key, tokens in tokenized.items()}

    def vectorize_tokens(self, tokens: list[str]) -> dict[str, float]:
        counts = Counter(tokens)
        vector = {
            term: (1 + math.log(count)) * self.idf.get(term, self.default_idf)
            for term, count in counts.items()
        }
        norm = math.sqrt(sum(value * value for value in vector.values()))
        return {term: value / norm for term, value in vector.items()} if norm else {}

    def vectorize(self, text: str) -> dict[str, float]:
        return self.vectorize_tokens(tokenize(text))

    @staticmethod
    def cosine(left: dict[str, float], right: dict[str, float]) -> float:
        if len(left) > len(right):
            left, right = right, left
        return sum(value * right.get(term, 0.0) for term, value in left.items())

    def nearest(
        self,
        vector: dict[str, float],
        candidates: Iterable[str] | None = None,
        k: int = 5,
        minimum: float = 0.05,
        exclude: set[str] | None = None,
    ) -> list[tuple[str, float]]:
        exclude = exclude or set()
        keys = self.vectors.keys() if candidates is None else candidates
        scored = [
            (key, self.cosine(vector, self.vectors[key]))
            for key in keys
            if key not in exclude and key in self.vectors
        ]
        scored = [item for item in scored if item[1] >= minimum]
        scored.sort(key=lambda item: (-item[1], item[0]))
        return scored[:k]


# --------------------------------------------------------------------------- dates
def parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def parse_day(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def days_between(start: datetime, end: datetime) -> float:
    return (end - start).total_seconds() / 86400


def weighted_median(pairs: list[tuple[float, float]]) -> float:
    """Median of values weighted by (value, weight) pairs."""
    ordered = sorted(pairs)
    total = sum(weight for _, weight in ordered)
    running = 0.0
    for value, weight in ordered:
        running += weight
        if running >= total / 2:
            return value
    return ordered[-1][0]


# --------------------------------------------------------------------------- engine
@dataclass
class InsightEngine:
    tree: NodeTree
    now: datetime
    today: date
    completed_at: dict[str, datetime] = field(default_factory=dict)
    last_activity: dict[str, datetime] = field(default_factory=dict)
    dependencies: list[sqlite3.Row] = field(default_factory=list)
    project_events: Counter = field(default_factory=Counter)
    _forecasts: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False)

    @classmethod
    def load(
        cls,
        connection: sqlite3.Connection,
        aggregation: str = "equal",
        today: date | None = None,
        now: datetime | None = None,
    ) -> "InsightEngine":
        tree = NodeTree.load(connection, aggregation)
        current = now or datetime.now(timezone.utc)
        engine = cls(tree=tree, now=current, today=today or current.date())
        for node_id, created_at in connection.execute(
            """SELECT node_id, MAX(created_at) FROM events
               WHERE event_type = 'status.changed' AND to_value = '"completed"' AND node_id IS NOT NULL
               GROUP BY node_id"""
        ):
            if (stamp := parse_timestamp(created_at)) is not None:
                engine.completed_at[node_id] = stamp
        for node_id, created_at in connection.execute(
            "SELECT node_id, MAX(created_at) FROM events WHERE node_id IS NOT NULL GROUP BY node_id"
        ):
            if (stamp := parse_timestamp(created_at)) is not None:
                engine.last_activity[node_id] = stamp
        cutoff = (current - timedelta(days=14)).isoformat()
        for (node_id,) in connection.execute(
            "SELECT node_id FROM events WHERE node_id IS NOT NULL AND created_at >= ?", (cutoff,)
        ):
            if node_id in tree.rows:
                engine.project_events[tree.project_of(node_id)] += 1
        engine.dependencies = connection.execute(
            "SELECT source_id, target_id, kind FROM dependencies"
        ).fetchall()
        return engine

    # ------------------------------------------------------------------ helpers
    @cached_property
    def index(self) -> TfidfIndex:
        return TfidfIndex({node_id: node_text(row) for node_id, row in self.tree.rows.items()})

    def start_of(self, row: Any) -> datetime:
        start_day = parse_day(row["start_date"])
        if start_day is not None:
            return datetime(start_day.year, start_day.month, start_day.day, tzinfo=timezone.utc)
        return parse_timestamp(row["created_at"]) or self.now

    def open_children(self, node_id: str) -> list[Any]:
        return [child for child in self.tree.children.get(node_id, []) if child["status"] not in DONE_STATUSES]

    def counted_leaves(self, node_id: str) -> list[str]:
        """Non-cancelled leaves of a subtree (the node itself when it has no children)."""
        leaves = []
        for item in self.tree.subtree_ids(node_id):
            row = self.tree.rows[item]
            if row["status"] == "cancelled":
                continue
            if not any(child["status"] != "cancelled" for child in self.tree.children.get(item, [])):
                leaves.append(item)
        return leaves

    # ---------------------------------------------------------- duration model
    def duration_samples(self) -> dict[str, float]:
        """Days from start to completion for finished blocks (the model's training data)."""
        samples = {}
        for node_id, finished in self.completed_at.items():
            row = self.tree.rows.get(node_id)
            if row is None or row["status"] != "completed":
                continue
            samples[node_id] = max(0.04, days_between(self.start_of(row), finished))
        return samples

    def _knn_estimate(
        self, vector: dict[str, float], samples: dict[str, float], node_type: str | None, exclude: set[str]
    ) -> tuple[float, str, int] | None:
        neighbours = self.index.nearest(vector, samples.keys(), k=5, minimum=0.15, exclude=exclude)
        if neighbours:
            return (
                weighted_median([(samples[key], similarity) for key, similarity in neighbours]),
                "similar completed blocks",
                len(neighbours),
            )
        same_type = [
            value for key, value in samples.items()
            if key not in exclude and node_type and self.tree.rows[key]["node_type"] == node_type
        ]
        if len(same_type) >= MIN_DURATION_SAMPLES:
            return median(same_type), f"completed '{node_type}' blocks", len(same_type)
        pool = [value for key, value in samples.items() if key not in exclude]
        if len(pool) >= MIN_DURATION_SAMPLES:
            return median(pool), "all completed blocks", len(pool)
        return None

    def estimate_duration(self, node_id: str) -> dict[str, Any] | None:
        samples = self.duration_samples()
        row = self.tree.rows[node_id]
        result = self._knn_estimate(self.index.vectors.get(node_id, {}), samples, row["node_type"], {node_id})
        if result is None:
            return None
        days, method, support = result
        return {"days": round(days, 1), "method": method, "based_on": support}

    def duration_model_quality(self) -> dict[str, Any]:
        """Leave-one-out error of the kNN estimate vs. a global-median baseline."""
        samples = self.duration_samples()
        info: dict[str, Any] = {"samples": len(samples)}
        if len(samples) < 5:
            info["status"] = f"learning: finish {5 - len(samples)} more block(s) to evaluate the model"
            return info
        knn_errors, baseline_errors = [], []
        for key, actual in samples.items():
            others = [value for other, value in samples.items() if other != key]
            baseline_errors.append(abs(median(others) - actual))
            estimate = self._knn_estimate(
                self.index.vectors.get(key, {}), samples, self.tree.rows[key]["node_type"], {key}
            )
            knn_errors.append(abs((estimate[0] if estimate else median(others)) - actual))
        info["knn_mae_days"] = round(sum(knn_errors) / len(knn_errors), 2)
        info["baseline_mae_days"] = round(sum(baseline_errors) / len(baseline_errors), 2)
        info["status"] = (
            "beating the baseline" if info["knn_mae_days"] < info["baseline_mae_days"] else "not yet better than the baseline"
        )
        return info

    # --------------------------------------------------------------- forecasts
    def forecast(self, node_id: str) -> dict[str, Any]:
        if node_id not in self._forecasts:
            self._forecasts[node_id] = self._forecast(node_id)
        return dict(self._forecasts[node_id])

    def _forecast(self, node_id: str) -> dict[str, Any]:
        row = self.tree.rows[node_id]
        progress = self.tree.progress(node_id)
        due = parse_day(row["due_date"])
        result: dict[str, Any] = {
            "node_id": node_id,
            "title": row["title"],
            "progress": progress,
            "due_date": row["due_date"],
            "eta": None,
            "velocity_per_week": 0.0,
            "risk": "unknown",
            "method": None,
            "confidence": "low",
        }
        if row["status"] == "completed" or progress >= 100:
            result.update(risk="done", eta=self.today.isoformat(), method="complete")
            return result
        if row["status"] == "cancelled":
            result.update(risk="cancelled")
            return result

        leaves = self.counted_leaves(node_id)
        window_start = self.now - timedelta(days=14)
        recent = [leaf for leaf in leaves if self.completed_at.get(leaf, datetime.min.replace(tzinfo=timezone.utc)) >= window_start]
        elapsed = max(1.0, days_between(self.start_of(row), self.now))
        velocity = 0.0  # percentage points per day
        if recent and leaves:
            velocity = len(recent) / len(leaves) * 100 / 14
            result["method"] = "recent completions (14 days)"
            result["confidence"] = "medium" if len(recent) >= 3 else "low"
        elif progress > 0:
            velocity = progress / elapsed
            result["method"] = "average pace since start"
            result["confidence"] = "medium" if elapsed >= 14 else "low"

        eta: date | None = None
        if velocity > 0:
            eta = self.today + timedelta(days=math.ceil((100 - progress) / velocity))
        elif not self.tree.children.get(node_id):
            estimate = self.estimate_duration(node_id)
            if estimate is not None:
                eta = max(self.today, (self.start_of(row) + timedelta(days=estimate["days"])).date())
                result["method"] = f"duration model ({estimate['method']})"
        result["velocity_per_week"] = round(velocity * 7, 1)
        result["eta"] = eta.isoformat() if eta else None

        if due is not None and due < self.today:
            result["risk"] = "overdue"
        elif due is not None and eta is not None:
            slack = (due - eta).days
            result["risk"] = "on_track" if slack >= 0 else "at_risk" if slack >= -7 else "off_track"
            result["slack_days"] = slack
        elif due is not None and (due - self.today).days <= 7:
            result["risk"] = "at_risk"  # due soon with no measurable progress
        elif eta is not None:
            result["risk"] = "no_deadline"
        return result

    # ------------------------------------------------------------ next actions
    def next_actions(self, limit: int = 7) -> list[dict[str, Any]]:
        open_ids = {key for key, row in self.tree.rows.items() if row["status"] not in DONE_STATUSES}
        unblocks: Counter[str] = Counter()
        waiting_on: dict[str, list[str]] = defaultdict(list)
        for dependency in self.dependencies:
            source, target, kind = dependency["source_id"], dependency["target_id"], dependency["kind"]
            if kind == "depends_on" and source in open_ids and target in open_ids:
                unblocks[target] += 1
                waiting_on[source].append(target)
            elif kind == "blocks" and source in open_ids and target in open_ids:
                unblocks[source] += 1
                waiting_on[target].append(source)
        total_recent = sum(self.project_events.values()) or 1
        project_risk = {
            root["id"]: self.forecast(root["id"])["risk"] for root in self.tree.children.get(None, [])
        }

        scored = []
        for node_id, row in self.tree.rows.items():
            if row["status"] not in {"not_started", "in_progress"} or self.open_children(node_id):
                continue
            if waiting_on.get(node_id):
                continue  # not actionable until its prerequisites are finished
            reasons: list[tuple[float, str]] = []
            due = parse_day(row["due_date"])
            urgency = 0.0
            if due is not None:
                days_left = (due - self.today).days
                if days_left < 0:
                    urgency = 1.0 + min(-days_left, 14) / 28
                    reasons.append((3 * urgency, f"Overdue by {-days_left} day{'s' if days_left != -1 else ''}"))
                else:
                    urgency = 1 / (1 + days_left / 3)
                    label = "Due today" if days_left == 0 else "Due tomorrow" if days_left == 1 else f"Due in {days_left} days"
                    reasons.append((3 * urgency, label))
            priority = (row["priority"] - 1) / 4
            if row["priority"] >= 4:
                reasons.append((1.5 * priority, "High priority"))
            momentum = 1.0 if row["status"] == "in_progress" else 0.0
            if momentum:
                reasons.append((1.0, "Already in progress"))
            unblock_value = min(unblocks[node_id], 3) / 3
            if unblocks[node_id]:
                reasons.append((1.5 * unblock_value, f"Unblocks {unblocks[node_id]} other block{'s' if unblocks[node_id] > 1 else ''}"))
            project_id = self.tree.project_of(node_id)
            focus = self.project_events[project_id] / total_recent
            if focus >= 0.3:
                reasons.append((0.5 * focus, "Part of the project you're focused on"))
            risk = 1.0 if project_risk.get(project_id) in {"at_risk", "off_track", "overdue"} else 0.0
            if risk:
                reasons.append((1.0, "Its project is behind schedule"))
            idle = days_between(self.last_activity.get(node_id, self.start_of(row)), self.now)
            stale = 1.0 if momentum and idle >= 7 else 0.0
            if stale:
                reasons.append((0.5, f"Idle for {int(idle)} days"))
            score = 3 * urgency + 1.5 * priority + momentum + 1.5 * unblock_value + 0.5 * focus + risk + 0.5 * stale
            reasons.sort(key=lambda item: -item[0])
            scored.append({
                "id": node_id,
                "title": row["title"],
                "status": row["status"],
                "priority": row["priority"],
                "due_date": row["due_date"],
                "project_id": project_id,
                "project_title": self.tree.rows[project_id]["title"],
                "score": round(score, 3),
                "reasons": [label for _, label in reasons[:3]] or ["Ready to start"],
            })
        scored.sort(key=lambda item: (-item["score"], item["due_date"] or "9999-12-31", item["title"].lower()))
        return scored[:limit]

    # ---------------------------------------------------------------- patterns
    def patterns(self, tz_offset: timedelta = timedelta(0)) -> dict[str, Any]:
        local_days = {node_id: (stamp - tz_offset).date() for node_id, stamp in self.completed_at.items()
                      if self.tree.rows.get(node_id) is not None and self.tree.rows[node_id]["status"] == "completed"}
        week_start = self.today - timedelta(days=self.today.weekday())
        weekly = []
        for offset in range(7, -1, -1):
            start = week_start - timedelta(weeks=offset)
            weekly.append({
                "week_start": start.isoformat(),
                "completed": sum(1 for day in local_days.values() if start <= day < start + timedelta(days=7)),
            })
        recent = [day for day in local_days.values() if (self.today - day).days <= 90]
        weekday_counts = Counter(day.weekday() for day in recent)
        best_weekday = WEEKDAYS[weekday_counts.most_common(1)[0][0]] if len(recent) >= 5 else None
        with_due = [
            (node_id, parse_day(self.tree.rows[node_id]["due_date"]))
            for node_id in local_days
            if parse_day(self.tree.rows[node_id]["due_date"]) is not None
        ]
        on_time = sum(1 for node_id, due in with_due if local_days[node_id] <= due)
        samples = list(self.duration_samples().values())
        stale = []
        for node_id, row in self.tree.rows.items():
            if row["status"] != "in_progress":
                continue
            idle = days_between(self.last_activity.get(node_id, self.start_of(row)), self.now)
            if idle >= STALE_DAYS:
                stale.append({
                    "id": node_id,
                    "title": row["title"],
                    "project_id": self.tree.project_of(node_id),
                    "idle_days": int(idle),
                })
        stale.sort(key=lambda item: -item["idle_days"])
        return {
            "weekly_completions": weekly,
            "best_weekday": best_weekday,
            "on_time_rate": round(on_time / len(with_due), 2) if with_due else None,
            "on_time_sample": len(with_due),
            "median_days_to_complete": round(median(samples), 1) if samples else None,
            "stale": stale[:10],
        }

    # ----------------------------------------------------------- suggestions
    def suggest(self, text: str, exclude_id: str | None = None, existing_tags: Iterable[str] = ()) -> dict[str, Any]:
        vector = self.index.vectorize(text)
        exclude = {exclude_id} if exclude_id else set()
        neighbours = self.index.nearest(vector, k=8, minimum=0.12, exclude=exclude)
        existing = {tag.lower() for tag in existing_tags}
        votes: Counter[str] = Counter()
        for node_id, similarity in neighbours:
            for tag in json_value(self.tree.rows[node_id]["tags"]) or []:
                if tag.lower() not in existing:
                    votes[tag] += similarity
        similar = [
            {
                "id": node_id,
                "title": self.tree.rows[node_id]["title"],
                "status": self.tree.rows[node_id]["status"],
                "project_id": self.tree.project_of(node_id),
                "similarity": round(similarity, 2),
                "possible_duplicate": similarity >= 0.75,
            }
            for node_id, similarity in neighbours[:5]
        ]
        return {
            "tags": [tag for tag, score in votes.most_common(5) if score >= 0.12],
            "similar": similar,
        }

    def node_insights(self, node_id: str) -> dict[str, Any]:
        row = self.tree.rows[node_id]
        suggestions = self.suggest(node_text(row), exclude_id=node_id, existing_tags=json_value(row["tags"]) or [])
        descendants = set(self.tree.subtree_ids(node_id))
        path_ids = set()
        current = row
        while current["parent_id"]:
            path_ids.add(current["parent_id"])
            current = self.tree.rows[current["parent_id"]]
        return {
            "forecast": self.forecast(node_id),
            "duration_estimate": None if self.tree.children.get(node_id) else self.estimate_duration(node_id),
            "similar": [item for item in suggestions["similar"] if item["id"] not in descendants | path_ids],
            "suggested_tags": suggestions["tags"],
        }

    def overview(self, tz_offset: timedelta = timedelta(0)) -> dict[str, Any]:
        forecasts = [self.forecast(root["id"]) for root in self.tree.children.get(None, [])]
        return {
            "generated_at": self.now.isoformat(),
            "next_actions": self.next_actions(),
            "project_forecasts": forecasts,
            "patterns": self.patterns(tz_offset),
            "model": {"duration": self.duration_model_quality()},
        }


# ---------------------------------------------------------------- quick add
_WEEKDAY_NAMES = {name.lower(): index for index, name in enumerate(WEEKDAYS)}
_WEEKDAY_NAMES.update({name[:3].lower(): index for index, name in enumerate(WEEKDAYS)})


def _next_weekday(today: date, weekday: int) -> date:
    days = (weekday - today.weekday()) % 7
    return today + timedelta(days=days or 7)


def parse_quick_add(text: str, today: date) -> dict[str, Any]:
    """Deterministic natural-language parser: '#tags', '!high', 'by friday', 'in 3 days', ISO dates."""
    working = f" {text.strip()} "
    draft: dict[str, Any] = {
        "title": "", "description": "", "node_type": "task", "priority": 3,
        "start_date": None, "due_date": None, "tags": [], "status": "not_started", "parent_id": None,
    }

    def take(pattern: str) -> re.Match | None:
        nonlocal working
        match = re.search(pattern, working, flags=re.IGNORECASE)
        if match:
            working = working[: match.start()] + " " + working[match.end():]
        return match

    while (match := take(r"(?<!\w)#([\w-]{1,100})")):
        if match.group(1) not in draft["tags"]:
            draft["tags"].append(match.group(1))
    if take(r"(?<!\w)(!!+|!high|!urgent|\burgent\b|\bhigh priority\b|\bp5\b|\basap\b)"):
        draft["priority"] = 5
    elif take(r"(?<!\w)(!low|\blow priority\b|\bp1\b|\bsomeday\b)"):
        draft["priority"] = 1
    elif (match := take(r"\bp([1-5])\b")):
        draft["priority"] = int(match.group(1))

    due: date | None = None
    if (match := take(r"\b(?:by|due|on|before)?\s*(\d{4}-\d{2}-\d{2})\b")):
        due = parse_day(match.group(1))
    elif take(r"\b(?:by|due)?\s*(?:today|tonight|eod)\b"):
        due = today
    elif take(r"\b(?:by|due)?\s*tomorrow\b"):
        due = today + timedelta(days=1)
    elif (match := take(r"\bin\s+(\d{1,3})\s+(day|days|week|weeks|month|months)\b")):
        amount = int(match.group(1))
        unit = match.group(2).lower()
        due = today + timedelta(days=amount * (30 if unit.startswith("month") else 7 if unit.startswith("week") else 1))
    elif take(r"\b(?:by|due)?\s*next\s+week\b"):
        due = today + timedelta(days=7)
    elif take(r"\b(?:by|due)?\s*(?:end of (?:the )?month|eom)\b"):
        next_month = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
        due = next_month - timedelta(days=1)
    elif take(r"\b(?:by|due)?\s*(?:end of (?:the )?week|eow|this weekend)\b"):
        due = today + timedelta(days=(6 - today.weekday()) or 7)
    elif (match := take(r"\b(?:by|due|on|next|this)?\s*(" + "|".join(sorted(_WEEKDAY_NAMES, key=len, reverse=True)) + r")\b")):
        due = _next_weekday(today, _WEEKDAY_NAMES[match.group(1).lower()])
    draft["due_date"] = due.isoformat() if due else None

    if take(r"\b(?:started|in progress|doing)\b"):
        draft["status"] = "in_progress"
    title = re.sub(r"\s+", " ", working).strip(" ,.;:-")
    title = re.sub(r"\b(by|due|on)$", "", title, flags=re.IGNORECASE).strip(" ,.;:-")
    draft["title"] = (title[:1].upper() + title[1:])[:300] if title else text.strip()[:300]
    return draft
