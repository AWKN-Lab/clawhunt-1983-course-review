"""In-memory store for the S6-ACAD-030 sample.

Fictional data only. Production wiring (PostgreSQL via SQLAlchemy,
enrollments table, reviews table, event bus) is described in README.
"""
from __future__ import annotations

from datetime import datetime, timezone


def parse_ts(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


class Store:
    def __init__(self, enrollments, now=None):
        # enrollments: list of dicts with id / course_id / user_id /
        # status / end_at (datetime).
        self.enrollments = {e["id"]: dict(e) for e in enrollments}
        self.reviews = {}          # enrollment_id -> review dict
        self.events = []           # academy.review.changed events
        self.summary = {}          # course_id -> {visible_count, avg_overall}
        self._seq = 0

    def next_review_id(self) -> str:
        self._seq += 1
        return "review-%04d" % self._seq

    def emit_changed(self, enrollment_id: str, review_id: str, action: str,
                     now: datetime):
        self.events.append({
            "event": "academy.review.changed",
            "enrollment_id": enrollment_id,
            "review_id": review_id,
            "action": action,
            "at": now.astimezone(timezone.utc).isoformat(),
        })

    def recompute_summary(self, course_id: str):
        visible = [r for r in self.reviews.values()
                   if r["course_id"] == course_id
                   and r["status"] == "visible"
                   and not r.get("deleted", False)]
        if visible:
            avg = sum(r["rating_overall"] for r in visible) / len(visible)
        else:
            avg = None
        self.summary[course_id] = {
            "visible_count": len(visible),
            "avg_overall": avg,
        }
