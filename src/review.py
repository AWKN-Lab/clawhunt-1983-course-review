"""Course review submission service for S6-ACAD-030.

Implements POST / PUT / GET /api/mini/academy/enrollments/{id}/review
as pure functions returning (http_status, body_dict), so the rules can
be tested without a web server. Production wiring (FastAPI route,
SQLAlchemy, Alembic, PostgreSQL 16) is described in README; the rule
order below is the contract:

POST: enrollment exists -> eligibility (owner + completed, else 403)
  -> window (end_at + 14 days, else 409 ACAD_REVIEW_WINDOW_CLOSED)
  -> payload validation (else 400) -> duplicate (else 409)
  -> sensitive scan (hit -> pending, else visible)
  -> emit academy.review.changed, recompute summary.
PUT: enrollment exists -> eligibility -> review exists (else 404)
  -> edit window (once, within 24h, else 409) -> payload validation
  -> re-scan sensitive words -> emit event, recompute summary.
GET: enrollment exists -> eligibility -> review exists (else 404).
"""
from __future__ import annotations

from src import guard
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
    }


def submit_review(store, enrollment_id: str, actor_id: str, now, payload: dict):
    """POST a review. Returns (201, review_body)."""
    enrollment = guard.check_enrollment_exists(store, enrollment_id)
    guard.check_eligibility(enrollment, actor_id)
    guard.check_window(enrollment, now)
    guard.check_payload(payload)
    guard.check_duplicate(store, enrollment_id)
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
    }
    store.reviews[enrollment_id] = review
    store.emit_changed(enrollment_id, review["id"], "submitted", now)
    store.recompute_summary(enrollment["course_id"])
    return 201, _public_review(review)


def update_review(store, enrollment_id: str, actor_id: str, now, payload: dict):
    """PUT a review (once, within 24h). Returns (200, review_body)."""
    enrollment = guard.check_enrollment_exists(store, enrollment_id)
    guard.check_eligibility(enrollment, actor_id)
    review = store.reviews.get(enrollment_id)
    if review is None:
        raise ReviewError(404, "ACAD_REVIEW_NOT_FOUND",
                          "no review for enrollment %s" % enrollment_id)
    guard.check_edit_window(review, now)
    guard.check_payload(payload)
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
    store.emit_changed(enrollment_id, review["id"], "updated", now)
    store.recompute_summary(enrollment["course_id"])
    return 200, _public_review(review)


def get_review(store, enrollment_id: str, actor_id: str):
    """GET a review. Returns (200, review_body)."""
    enrollment = guard.check_enrollment_exists(store, enrollment_id)
    guard.check_eligibility(enrollment, actor_id)
    review = store.reviews.get(enrollment_id)
    if review is None:
        raise ReviewError(404, "ACAD_REVIEW_NOT_FOUND",
                          "no review for enrollment %s" % enrollment_id)
    return 200, _public_review(review)
