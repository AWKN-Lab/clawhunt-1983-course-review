"""Tests for S6-ACAD-030 course review submission.

AC1: absent enrollment submitting returns 403.
AC2: submitting on day 15 after course end returns 409 with
     ACAD_REVIEW_WINDOW_CLOSED.
AC3: a review hitting a sensitive word has status=pending.
AC4: PUT 25 hours after submission returns 409.

Every test names the rule it pins. Boundaries: day 14 allowed, day 15
rejected; edit at exactly 24h allowed, at 25h rejected.
"""
from __future__ import annotations

import pytest

from conftest import good_payload, load_store, ts
from src.guard import ReviewError
from src.review import get_review, submit_review, update_review


def err(fn):
    with pytest.raises(ReviewError) as excinfo:
        fn()
    return excinfo.value


# --- AC1: eligibility -------------------------------------------------

def test_ac1_absent_enrollment_returns_403():
    store = load_store()
    e = err(lambda: submit_review(store, "E-002", "user-a",
                                  ts("2026-11-05T10:00:00Z"), good_payload()))
    assert e.status == 403
    assert "E-002" not in store.reviews


def test_ac1_non_owner_returns_403():
    store = load_store()
    e = err(lambda: submit_review(store, "E-003", "user-a",
                                  ts("2026-11-05T10:00:00Z"), good_payload()))
    assert e.status == 403


def test_ac1_enrolled_not_completed_returns_403():
    store = load_store()
    e = err(lambda: submit_review(store, "E-006", "user-a",
                                  ts("2026-11-05T10:00:00Z"), good_payload()))
    assert e.status == 403


def test_ac1_completed_owner_returns_201():
    store = load_store()
    status, body = submit_review(store, "E-001", "user-a",
                                 ts("2026-11-05T10:00:00Z"), good_payload())
    assert status == 201
    assert body["status"] == "visible"
    assert body["enrollment_id"] == "E-001"


def test_missing_enrollment_returns_404():
    store = load_store()
    e = err(lambda: submit_review(store, "E-999", "user-a",
                                  ts("2026-11-05T10:00:00Z"), good_payload()))
    assert e.status == 404


# --- AC2: time window ---------------------------------------------------

def test_ac2_day_15_returns_409_window_closed():
    store = load_store()
    # E-004 ended 2026-10-15; day 15 is 2026-10-30.
    e = err(lambda: submit_review(store, "E-004", "user-a",
                                  ts("2026-10-30T10:00:00Z"), good_payload()))
    assert e.status == 409
    assert e.code == "ACAD_REVIEW_WINDOW_CLOSED"


def test_ac2_day_20_returns_409_window_closed():
    store = load_store()
    e = err(lambda: submit_review(store, "E-004", "user-a",
                                  ts("2026-11-04T10:00:00Z"), good_payload()))
    assert e.status == 409
    assert e.code == "ACAD_REVIEW_WINDOW_CLOSED"


def test_ac2_day_14_allowed():
    store = load_store()
    # E-004 ended 2026-10-15; end + 14 days is 2026-10-29.
    status, _ = submit_review(store, "E-004", "user-a",
                              ts("2026-10-29T10:00:00Z"), good_payload())
    assert status == 201


def test_ac2_one_second_past_window_rejected():
    store = load_store()
    e = err(lambda: submit_review(store, "E-004", "user-a",
                                  ts("2026-10-29T10:00:01Z"), good_payload()))
    assert e.status == 409
    assert e.code == "ACAD_REVIEW_WINDOW_CLOSED"


# --- AC3: sensitive words ----------------------------------------------

def test_ac3_sensitive_comment_status_pending():
    store = load_store()
    status, body = submit_review(
        store, "E-001", "user-a", ts("2026-11-05T10:00:00Z"),
        good_payload(comment="这课是诈骗，千万别来。"))
    assert status == 201
    assert body["status"] == "pending"


def test_ac3_clean_comment_status_visible():
    store = load_store()
    status, body = submit_review(store, "E-001", "user-a",
                                 ts("2026-11-05T10:00:00Z"), good_payload())
    assert status == 201
    assert body["status"] == "visible"


def test_ac3_pending_review_excluded_from_summary():
    store = load_store()
    submit_review(store, "E-001", "user-a", ts("2026-11-05T10:00:00Z"),
                  good_payload(comment="这是退款骗局。"))
    assert store.summary["C-101"]["visible_count"] == 0
    assert store.summary["C-101"]["avg_overall"] is None


def test_ac3_edit_to_sensitive_turns_pending():
    store = load_store()
    submit_review(store, "E-005", "user-a", ts("2026-11-02T10:00:00Z"),
                  good_payload())
    status, body = update_review(
        store, "E-005", "user-a", ts("2026-11-02T12:00:00Z"),
        good_payload(comment="内容有辱骂，不推荐。"))
    assert status == 200
    assert body["status"] == "pending"


# --- AC4: edit window ----------------------------------------------------

def test_ac4_put_25h_after_submit_returns_409():
    store = load_store()
    submit_review(store, "E-005", "user-a", ts("2026-11-02T10:00:00Z"),
                  good_payload())
    e = err(lambda: update_review(store, "E-005", "user-a",
                                  ts("2026-11-03T11:00:00Z"), good_payload()))
    assert e.status == 409


def test_ac4_put_at_exactly_24h_allowed():
    store = load_store()
    submit_review(store, "E-005", "user-a", ts("2026-11-02T10:00:00Z"),
                  good_payload())
    status, body = update_review(store, "E-005", "user-a",
                                 ts("2026-11-03T10:00:00Z"),
                                 good_payload(rating_overall=4))
    assert status == 200
    assert body["rating_overall"] == 4
    assert body["edit_count"] == 1


def test_ac4_second_put_returns_409():
    store = load_store()
    submit_review(store, "E-005", "user-a", ts("2026-11-02T10:00:00Z"),
                  good_payload())
    update_review(store, "E-005", "user-a", ts("2026-11-02T12:00:00Z"),
                  good_payload(rating_overall=4))
    e = err(lambda: update_review(store, "E-005", "user-a",
                                  ts("2026-11-02T13:00:00Z"),
                                  good_payload(rating_overall=3)))
    assert e.status == 409
    assert e.code == "ACAD_REVIEW_ALREADY_EDITED"


def test_ac4_put_without_review_returns_404():
    store = load_store()
    e = err(lambda: update_review(store, "E-005", "user-a",
                                  ts("2026-11-02T12:00:00Z"), good_payload()))
    assert e.status == 404


# --- One review per enrollment -------------------------------------------

def test_duplicate_post_returns_409():
    store = load_store()
    submit_review(store, "E-001", "user-a", ts("2026-11-05T10:00:00Z"),
                  good_payload())
    e = err(lambda: submit_review(store, "E-001", "user-a",
                                  ts("2026-11-05T11:00:00Z"), good_payload()))
    assert e.status == 409
    assert e.code == "ACAD_REVIEW_ALREADY_EXISTS"
    assert len(store.reviews) == 1


# --- Payload validation ---------------------------------------------------

def test_rating_overall_missing_returns_400():
    store = load_store()
    payload = good_payload()
    del payload["rating_overall"]
    e = err(lambda: submit_review(store, "E-001", "user-a",
                                  ts("2026-11-05T10:00:00Z"), payload))
    assert e.status == 400


def test_rating_overall_6_returns_400():
    store = load_store()
    e = err(lambda: submit_review(store, "E-001", "user-a",
                                  ts("2026-11-05T10:00:00Z"),
                                  good_payload(rating_overall=6)))
    assert e.status == 400


def test_rating_overall_0_returns_400():
    store = load_store()
    e = err(lambda: submit_review(store, "E-001", "user-a",
                                  ts("2026-11-05T10:00:00Z"),
                                  good_payload(rating_overall=0)))
    assert e.status == 400


def test_optional_rating_6_returns_400():
    store = load_store()
    e = err(lambda: submit_review(store, "E-001", "user-a",
                                  ts("2026-11-05T10:00:00Z"),
                                  good_payload(rating_content=6)))
    assert e.status == 400


def test_comment_300_chars_ok_301_returns_400():
    store = load_store()
    status, _ = submit_review(store, "E-001", "user-a",
                              ts("2026-11-05T10:00:00Z"),
                              good_payload(comment="好" * 300))
    assert status == 201
    store2 = load_store()
    e = err(lambda: submit_review(store2, "E-001", "user-a",
                                  ts("2026-11-05T10:00:00Z"),
                                  good_payload(comment="好" * 301)))
    assert e.status == 400


def test_tags_6_returns_400():
    store = load_store()
    e = err(lambda: submit_review(
        store, "E-001", "user-a", ts("2026-11-05T10:00:00Z"),
        good_payload(tags=["内容充实", "讲解清晰", "节奏适中",
                           "案例实用", "互动充分", "资料齐全"])))
    assert e.status == 400


def test_tags_unknown_phrase_returns_400():
    store = load_store()
    e = err(lambda: submit_review(store, "E-001", "user-a",
                                  ts("2026-11-05T10:00:00Z"),
                                  good_payload(tags=["随手写一句"])))
    assert e.status == 400


def test_tags_5_ok():
    store = load_store()
    status, body = submit_review(
        store, "E-001", "user-a", ts("2026-11-05T10:00:00Z"),
        good_payload(tags=["内容充实", "讲解清晰", "节奏适中",
                           "案例实用", "互动充分"]))
    assert status == 201
    assert len(body["tags"]) == 5


# --- GET / events / summary ------------------------------------------------

def test_get_review_returns_submitted():
    store = load_store()
    submit_review(store, "E-001", "user-a", ts("2026-11-05T10:00:00Z"),
                  good_payload())
    status, body = get_review(store, "E-001", "user-a")
    assert status == 200
    assert body["rating_overall"] == 5


def test_get_missing_review_returns_404():
    store = load_store()
    e = err(lambda: get_review(store, "E-001", "user-a"))
    assert e.status == 404


def test_get_by_non_owner_returns_403():
    store = load_store()
    submit_review(store, "E-001", "user-a", ts("2026-11-05T10:00:00Z"),
                  good_payload())
    e = err(lambda: get_review(store, "E-001", "user-b"))
    assert e.status == 403


def test_event_emitted_on_submit_and_update():
    store = load_store()
    submit_review(store, "E-005", "user-a", ts("2026-11-02T10:00:00Z"),
                  good_payload())
    update_review(store, "E-005", "user-a", ts("2026-11-02T12:00:00Z"),
                  good_payload(rating_overall=4))
    assert len(store.events) == 2
    assert all(ev["event"] == "academy.review.changed" for ev in store.events)
    assert [ev["action"] for ev in store.events] == ["submitted", "updated"]


def test_summary_recompute_counts_visible_only():
    store = load_store()
    submit_review(store, "E-001", "user-a", ts("2026-11-05T10:00:00Z"),
                  good_payload(rating_overall=5))
    submit_review(store, "E-008", "user-a", ts("2026-11-05T10:00:00Z"),
                  good_payload(rating_overall=3))
    assert store.summary["C-103"]["visible_count"] == 1
    assert store.summary["C-103"]["avg_overall"] == 3.0
    assert store.summary["C-101"]["visible_count"] == 1
    assert store.summary["C-101"]["avg_overall"] == 5.0


def test_anonymous_flag_preserved():
    store = load_store()
    status, body = submit_review(store, "E-001", "user-a",
                                 ts("2026-11-05T10:00:00Z"),
                                 good_payload(is_anonymous=True))
    assert status == 201
    assert body["is_anonymous"] is True
