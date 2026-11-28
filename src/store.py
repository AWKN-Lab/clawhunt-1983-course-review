"""In-memory store for the S6-ACAD-030 sample.

Fictional data only. Production wiring (PostgreSQL via SQLAlchemy,
enrollments table, reviews table, event bus) is described in README
and src/production.py.

Concurrency limit of this sample, stated plainly: the dict below
cannot prove a concurrency-safe unique constraint. The write lock
only serialises this sample's own check-then-insert so two threads
in one process cannot both slip past the duplicate check; it proves
nothing about two processes or two hosts. Production uniqueness
rests on the database unique indexes (see
migrations/001_reviews_unique.sql) plus a transaction that wraps
the write, with a unique-violation conflict returning an explicit
409 instead of silently overwriting. Concurrent edits are guarded
by optimistic locking on top: each review carries version (starts
at 1, +1 per successful PUT); the sample enforces it in
guard.check_version, production enforces it with one conditional
UPDATE (see src/production.py).
"""
from __future__ import annotations

import threading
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
        # Serialises this sample's check-then-insert / check-then-edit
        # so one process cannot race past the duplicate or edit checks.
        # It is not a substitute for the production DB unique index.
        self.write_lock = threading.Lock()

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
