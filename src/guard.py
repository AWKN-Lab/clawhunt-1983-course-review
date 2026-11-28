"""Course review guards for S6-ACAD-030 (sample reference implementation).

Each guard raises ReviewError when its rule is violated. The service in
review.py calls these guards; the mutation self-proof disables one guard
at a time (monkeypatch) to prove the guard is the thing that blocks the
bad input, then restores it.
"""
from __future__ import annotations

from datetime import datetime, timedelta

REVIEW_WINDOW_DAYS = 14
# 14 days = 336 hours. The window is an exact hour count, not a calendar
# count: end_at + 336h inclusive is the last submittable instant.
REVIEW_WINDOW_HOURS = 336
EDIT_WINDOW_HOURS = 24
MAX_COMMENT_CHARS = 300
MAX_TAGS = 5

PRESET_TAGS = (
    "内容充实",
    "讲解清晰",
    "节奏适中",
    "案例实用",
    "互动充分",
    "资料齐全",
    "收获很大",
    "建议加餐",
)

# Sample sensitive-word list (fictional test tokens only, no real data).
SENSITIVE_WORDS = ("诈骗", "退款骗局", "辱骂")


class ReviewError(Exception):
    """An API-shaped error: HTTP status + machine code + message."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def check_enrollment_exists(store, enrollment_id: str):
    enrollment = store.enrollments.get(enrollment_id)
    if enrollment is None:
        raise ReviewError(404, "ACAD_ENROLLMENT_NOT_FOUND",
                          "enrollment %s not found" % enrollment_id)
    return enrollment


def check_eligibility(enrollment, actor_id: str):
    """Only the enrollee themself, with a completed enrollment, may review."""
    if enrollment["user_id"] != actor_id:
        raise ReviewError(403, "ACAD_REVIEW_NOT_OWNER",
                          "only the enrollee themself may review")
    if enrollment["status"] != "completed":
        raise ReviewError(403, "ACAD_REVIEW_NOT_ELIGIBLE",
                          "enrollment status %s cannot review"
                          % enrollment["status"])


def check_window(enrollment, now: datetime):
    """Review window: [end_at, end_at + 336h], both ends inclusive.

    Both bounds are checked:
    - before end_at: the course has not ended yet, the window has not
      opened -> 409 ACAD_REVIEW_WINDOW_NOT_OPEN;
    - after end_at + 336h (14 days): the window has closed ->
      409 ACAD_REVIEW_WINDOW_CLOSED.
    Submitting after the course ends but before the deadline is allowed.
    """
    end_at = enrollment["end_at"]
    if now < end_at:
        raise ReviewError(409, "ACAD_REVIEW_WINDOW_NOT_OPEN",
                          "review window opens at course end")
    if now > end_at + timedelta(hours=REVIEW_WINDOW_HOURS):
        raise ReviewError(409, "ACAD_REVIEW_WINDOW_CLOSED",
                          "review window closed 336 hours after course end")


def check_duplicate(store, enrollment_id: str):
    if enrollment_id in store.reviews:
        raise ReviewError(409, "ACAD_REVIEW_ALREADY_EXISTS",
                          "one enrollment can only be reviewed once")


def check_edit_window(review, now: datetime):
    """PUT is allowed within 24 hours after submission.

    Only the time bound lives here. The once-only rule is enforced
    by check_version (M21): a review whose edit_count is already 1
    is rejected there with 409 ACAD_REVIEW_CONFLICT before this
    time check runs, mirroring the production conditional UPDATE
    (WHERE ... AND edit_count = 0). The edit_count branch that
    used to live here (409 ACAD_REVIEW_ALREADY_EDITED) is retired:
    one enforcement point, one error code, the same as production.
    """
    if now > review["submitted_at"] + timedelta(hours=EDIT_WINDOW_HOURS):
        raise ReviewError(409, "ACAD_REVIEW_EDIT_WINDOW_CLOSED",
                          "edit window closed 24 hours after submission")


def check_version(review, expected_version):
    """Optimistic-lock check for PUT (M17) plus the one-edit rule (M21).

    expected_version is the version the caller read: GET returns the
    current version and the PUT body must carry it. Missing or
    non-integer -> 400; already edited (edit_count >= 1) -> 409
    ACAD_REVIEW_CONFLICT even when the caller carries the fresh
    version just re-read from GET -- a fresh version does not reopen
    the edit; stale (not equal to the stored version) -> 409
    ACAD_REVIEW_CONFLICT, and the stored review is left untouched.
    The edit_count check runs before the edit-window check, so a
    second edit gets the conflict even when it is still inside the
    24-hour window; the caller cannot retry a second edit. In
    production the same rule is one conditional UPDATE (see
    src/production.py): WHERE id = :id AND version = :version AND
    edit_count = 0, rowcount 0 means conflict.
    """
    if (isinstance(expected_version, bool)
            or not isinstance(expected_version, int)):
        raise ReviewError(400, "ACAD_REVIEW_INVALID_INPUT",
                          "version is required and must be an integer")
    if expected_version < 1:
        raise ReviewError(400, "ACAD_REVIEW_INVALID_INPUT",
                          "version must be at least 1")
    if review["edit_count"] >= 1:
        raise ReviewError(409, "ACAD_REVIEW_CONFLICT",
                          "review was already edited once; "
                          "a review can only be edited once")
    if expected_version != review["version"]:
        raise ReviewError(409, "ACAD_REVIEW_CONFLICT",
                          "review was modified by another transaction; "
                          "re-read the review and retry with the new version")


def _check_rating(value, field: str, required: bool):
    if value is None:
        if required:
            raise ReviewError(400, "ACAD_REVIEW_INVALID_INPUT",
                              "%s is required" % field)
        return
    if isinstance(value, bool) or not isinstance(value, int):
        raise ReviewError(400, "ACAD_REVIEW_INVALID_INPUT",
                          "%s must be an integer" % field)
    if value < 1 or value > 5:
        raise ReviewError(400, "ACAD_REVIEW_INVALID_INPUT",
                          "%s must be between 1 and 5" % field)


def check_payload(payload: dict):
    """Validate rating / comment / tags / is_anonymous fields."""
    if not isinstance(payload, dict):
        raise ReviewError(400, "ACAD_REVIEW_INVALID_INPUT",
                          "payload must be an object")
    _check_rating(payload.get("rating_overall"), "rating_overall", True)
    for field in ("rating_content", "rating_instructor", "rating_organization"):
        _check_rating(payload.get(field), field, False)
    comment = payload.get("comment", "")
    if comment is None:
        comment = ""
    if not isinstance(comment, str):
        raise ReviewError(400, "ACAD_REVIEW_INVALID_INPUT",
                          "comment must be a string")
    if len(comment) > MAX_COMMENT_CHARS:
        raise ReviewError(400, "ACAD_REVIEW_INVALID_INPUT",
                          "comment must be at most 300 characters")
    tags = payload.get("tags", [])
    if tags is None:
        tags = []
    if not isinstance(tags, list) or any(not isinstance(t, str) for t in tags):
        raise ReviewError(400, "ACAD_REVIEW_INVALID_INPUT",
                          "tags must be a list of strings")
    if len(tags) > MAX_TAGS:
        raise ReviewError(400, "ACAD_REVIEW_INVALID_INPUT",
                          "tags must be at most 5 items")
    if len(set(tags)) != len(tags):
        raise ReviewError(400, "ACAD_REVIEW_INVALID_INPUT",
                          "tags must not repeat")
    for tag in tags:
        if tag not in PRESET_TAGS:
            raise ReviewError(400, "ACAD_REVIEW_INVALID_INPUT",
                              "tag %s is not a preset phrase" % tag)
    is_anonymous = payload.get("is_anonymous", False)
    if not isinstance(is_anonymous, bool):
        raise ReviewError(400, "ACAD_REVIEW_INVALID_INPUT",
                          "is_anonymous must be a boolean")


def sensitive_scan(comment: str):
    """Return the first sensitive word hit in comment, or None."""
    if not comment:
        return None
    for word in SENSITIVE_WORDS:
        if word in comment:
            return word
    return None


def review_status_for(comment: str) -> str:
    """Hit -> pending (human review); no hit -> visible."""
    return "pending" if sensitive_scan(comment) is not None else "visible"
