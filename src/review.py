"""Course review submission service for S6-ACAD-030.

Implements POST / PUT / GET /api/mini/academy/enrollments/{id}/review
as pure functions returning (http_status, body_dict), so the rules can
be tested without a web server. Production wiring (FastAPI route,
SQLAlchemy, Alembic, PostgreSQL 16) is described in README and
src/production.py; the rule order below is the contract:

POST: auth context -> actor_id (else 401/403) -> enrollment exists
  -> eligibility (owner + completed, else 403)
  -> window ([end_at, end_at + 336h], else 409)
  -> payload validation (else 400) -> duplicate (else 409)
  -> sensitive scan (hit -> pending, else visible)
  -> emit academy.review.changed, recompute summary.
PUT: auth context -> enrollment exists -> eligibility
  -> review exists (else 404) -> version check (PUT body must carry
  the version read from GET; missing -> 400, stale -> 409
  ACAD_REVIEW_CONFLICT; already edited -> 409 ACAD_REVIEW_CONFLICT
  even with the fresh version, M21) -> edit window (within 24h,
  else 409) -> payload validation -> re-scan sensitive words ->
  emit event, recompute summary. A successful PUT bumps version
  by 1 and sets edit_count to 1.
GET: auth context -> enrollment exists -> eligibility
  -> review exists (else 404).

Simulation boundary: the pure functions take an AuthContext (see
src/auth.py) instead of a caller-supplied actor_id string. In
production the FastAPI route builds that context from the session /
JWT; no real auth service is connected here.

Atomicity in this sample: the duplicate check and the insert run
inside one write lock, and the insert / edit plus event plus summary
recompute are rolled back together if any step fails, so a failed
write never leaves a half-written review behind. This lock only
serialises one process; the production guarantee is the database
unique index plus transaction in src/production.py. Concurrent edits
are guarded by optimistic locking: every review carries a version
(starts at 1, +1 per successful PUT) and an edit_count (0, set to 1
by the one successful PUT), the PUT body must carry the version the
caller read, a stale version is rejected with 409
ACAD_REVIEW_CONFLICT, and a second edit is rejected with the same
409 even when the caller carries the fresh version (M21) -- the
sample check (guard.check_version) mirrors the production
conditional UPDATE in src/production.py, which only writes when the
stored version still equals the caller's version AND the stored
edit_count is still 0.
"""
from __future__ import annotations

import copy

from src import guard
from src.auth import resolve_actor_id
from src.guard import ReviewError


def _public_review(review: dict) -> dict:
    return {
        "id": review["id"],
        "enrollment_id": review["enrollment_id"],
        "course_id": review["course_id"],
        "user_id": review["user_id"],
        "rating_overall": review["rating_overall"],
        "rating_content": review["rating_content"],
        "rating_instructor": review["rating_instructor"],
        "rating_organization": review["rating_organization"],
        "comment": review["comment"],
        "tags": list(review["tags"]),
        "is_anonymous": review["is_anonymous"],
        "status": review["status"],
        "submitted_at": review["submitted_at"].isoformat(),
        "edited_at": (review["edited_at"].isoformat()
                      if review["edited_at"] else None),
        "edit_count": review["edit_count"],
        "version": review["version"],
    }


def submit_review(store, enrollment_id: str, auth, now, payload: dict,
                  claimed_actor_id=None):
    """POST a review. Returns (201, review_body).

    auth is an AuthContext from the trusted auth layer (see
    src/auth.py); a raw caller-supplied actor_id string is rejected.
    claimed_actor_id, if given, must match the context actor.
    """
    actor_id = resolve_actor_id(auth, claimed_actor_id)
    enrollment = guard.check_enrollment_exists(store, enrollment_id)
    guard.check_eligibility(enrollment, actor_id)
    guard.check_window(enrollment, now)
    guard.check_payload(payload)
    with store.write_lock:
        guard.check_duplicate(store, enrollment_id)
        events_before = len(store.events)
        summary_before = copy.deepcopy(store.summary)
        review = {
            "id": store.next_review_id(),
            "enrollment_id": enrollment_id,
            "course_id": enrollment["course_id"],
            "user_id": actor_id,
            "rating_overall": payload["rating_overall"],
            "rating_content": payload.get("rating_content"),
            "rating_instructor": payload.get("rating_instructor"),
            "rating_organization": payload.get("rating_organization"),
            "comment": payload.get("comment") or "",
            "tags": list(payload.get("tags") or []),
            "is_anonymous": bool(payload.get("is_anonymous", False)),
            "status": guard.review_status_for(payload.get("comment") or ""),
            "submitted_at": now,
            "edited_at": None,
            "edit_count": 0,
            "version": 1,
        }
        try:
            store.reviews[enrollment_id] = review
            store.emit_changed(enrollment_id, review["id"], "submitted", now)
            store.recompute_summary(enrollment["course_id"])
        except Exception:
            # Roll back the whole write: no half-written review,
            # no orphan event, summary as before.
            store.reviews.pop(enrollment_id, None)
            del store.events[events_before:]
            store.summary = summary_before
            raise
    return 201, _public_review(review)


def update_review(store, enrollment_id: str, auth, now, payload: dict,
                  claimed_actor_id=None):
    """PUT a review (once, within 24h). Returns (200, review_body)."""
    actor_id = resolve_actor_id(auth, claimed_actor_id)
    enrollment = guard.check_enrollment_exists(store, enrollment_id)
    guard.check_eligibility(enrollment, actor_id)
    review = store.reviews.get(enrollment_id)
    if review is None:
        raise ReviewError(404, "ACAD_REVIEW_NOT_FOUND",
                          "no review for enrollment %s" % enrollment_id)
    with store.write_lock:
        # Optimistic lock first: a stale writer gets 409
        # ACAD_REVIEW_CONFLICT even when the edit window has also
        # closed, and an already-edited review gets the same 409
        # even when the caller carries the fresh version just
        # re-read from GET (M21: check_version enforces both the
        # version match and edit_count = 0, mirroring the
        # production conditional UPDATE). A non-dict payload leaves
        # expected_version None, which check_version rejects with
        # 400; check_payload below raises the same 400 for a
        # non-dict payload.
        expected_version = (payload.get("version")
                            if isinstance(payload, dict) else None)
        guard.check_version(review, expected_version)
        guard.check_edit_window(review, now)
        guard.check_payload(payload)
        events_before = len(store.events)
        summary_before = copy.deepcopy(store.summary)
        review_before = copy.deepcopy(review)
        try:
            review["rating_overall"] = payload["rating_overall"]
            review["rating_content"] = payload.get("rating_content")
            review["rating_instructor"] = payload.get("rating_instructor")
            review["rating_organization"] = payload.get("rating_organization")
            review["comment"] = payload.get("comment") or ""
            review["tags"] = list(payload.get("tags") or [])
            review["is_anonymous"] = bool(payload.get("is_anonymous", False))
            review["status"] = guard.review_status_for(review["comment"])
            review["edited_at"] = now
            review["edit_count"] += 1
            review["version"] += 1
            store.emit_changed(enrollment_id, review["id"], "updated", now)
            store.recompute_summary(enrollment["course_id"])
        except Exception:
            # One modification is atomic: restore the previous review,
            # drop the event, restore the summary. The restore also
            # puts version back, so a failed edit never bumps it.
            store.reviews[enrollment_id] = review_before
            del store.events[events_before:]
            store.summary = summary_before
            raise
    return 200, _public_review(review)


def get_review(store, enrollment_id: str, auth, claimed_actor_id=None):
    """GET a review. Returns (200, review_body)."""
    actor_id = resolve_actor_id(auth, claimed_actor_id)
    enrollment = guard.check_enrollment_exists(store, enrollment_id)
    guard.check_eligibility(enrollment, actor_id)
    review = store.reviews.get(enrollment_id)
    if review is None:
        raise ReviewError(404, "ACAD_REVIEW_NOT_FOUND",
                          "no review for enrollment %s" % enrollment_id)
    return 200, _public_review(review)
