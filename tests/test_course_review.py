"""Tests for S6-ACAD-030 course review submission.

AC1: absent enrollment submitting returns 403.
AC2: submitting on day 15 after course end returns 409 with
     ACAD_REVIEW_WINDOW_CLOSED.
AC3: a review hitting a sensitive word has status=pending.
AC4: PUT 25 hours after submission returns 409.

Every test names the rule it pins. Boundaries: day 14 allowed, day 15
rejected; edit at exactly 24h allowed, at 25h rejected; window is
[end_at, end_at + 336h] -- before course end rejected, at end_at
allowed. M10-M12 rework tests at the end cover the window lower
bound and the 336-hour count, concurrency / rollback / production
transaction conflict handling, and the trusted auth context.
"""
from __future__ import annotations

import pytest

from conftest import auth, good_payload, load_store, ts
from src.guard import ReviewError
from src.review import get_review, submit_review, update_review


def err(fn):
    with pytest.raises(ReviewError) as excinfo:
        fn()
    return excinfo.value


# --- AC1: eligibility -------------------------------------------------

def test_ac1_absent_enrollment_returns_403():
    store = load_store()
    e = err(lambda: submit_review(store, "E-002", auth("user-a"),
                                  ts("2026-11-05T10:00:00Z"), good_payload()))
    assert e.status == 403
    assert "E-002" not in store.reviews


def test_ac1_non_owner_returns_403():
    store = load_store()
    e = err(lambda: submit_review(store, "E-003", auth("user-a"),
                                  ts("2026-11-05T10:00:00Z"), good_payload()))
    assert e.status == 403


def test_ac1_enrolled_not_completed_returns_403():
    store = load_store()
    e = err(lambda: submit_review(store, "E-006", auth("user-a"),
                                  ts("2026-11-05T10:00:00Z"), good_payload()))
    assert e.status == 403


def test_ac1_completed_owner_returns_201():
    store = load_store()
    status, body = submit_review(store, "E-001", auth("user-a"),
                                 ts("2026-11-05T10:00:00Z"), good_payload())
    assert status == 201
    assert body["status"] == "visible"
    assert body["enrollment_id"] == "E-001"


def test_missing_enrollment_returns_404():
    store = load_store()
    e = err(lambda: submit_review(store, "E-999", auth("user-a"),
                                  ts("2026-11-05T10:00:00Z"), good_payload()))
    assert e.status == 404


# --- AC2: time window ---------------------------------------------------

def test_ac2_day_15_returns_409_window_closed():
    store = load_store()
    # E-004 ended 2026-10-15; day 15 is 2026-10-30.
    e = err(lambda: submit_review(store, "E-004", auth("user-a"),
                                  ts("2026-10-30T10:00:00Z"), good_payload()))
    assert e.status == 409
    assert e.code == "ACAD_REVIEW_WINDOW_CLOSED"


def test_ac2_day_20_returns_409_window_closed():
    store = load_store()
    e = err(lambda: submit_review(store, "E-004", auth("user-a"),
                                  ts("2026-11-04T10:00:00Z"), good_payload()))
    assert e.status == 409
    assert e.code == "ACAD_REVIEW_WINDOW_CLOSED"


def test_ac2_day_14_allowed():
    store = load_store()
    # E-004 ended 2026-10-15; end + 14 days is 2026-10-29.
    status, _ = submit_review(store, "E-004", auth("user-a"),
                              ts("2026-10-29T10:00:00Z"), good_payload())
    assert status == 201


def test_ac2_one_second_past_window_rejected():
    store = load_store()
    e = err(lambda: submit_review(store, "E-004", auth("user-a"),
                                  ts("2026-10-29T10:00:01Z"), good_payload()))
    assert e.status == 409
    assert e.code == "ACAD_REVIEW_WINDOW_CLOSED"


# --- AC3: sensitive words ----------------------------------------------

def test_ac3_sensitive_comment_status_pending():
    store = load_store()
    status, body = submit_review(
        store, "E-001", auth("user-a"), ts("2026-11-05T10:00:00Z"),
        good_payload(comment="这课是诈骗，千万别来。"))
    assert status == 201
    assert body["status"] == "pending"


def test_ac3_clean_comment_status_visible():
    store = load_store()
    status, body = submit_review(store, "E-001", auth("user-a"),
                                 ts("2026-11-05T10:00:00Z"), good_payload())
    assert status == 201
    assert body["status"] == "visible"


def test_ac3_pending_review_excluded_from_summary():
    store = load_store()
    submit_review(store, "E-001", auth("user-a"), ts("2026-11-05T10:00:00Z"),
                  good_payload(comment="这是退款骗局。"))
    assert store.summary["C-101"]["visible_count"] == 0
    assert store.summary["C-101"]["avg_overall"] is None


def test_ac3_edit_to_sensitive_turns_pending():
    store = load_store()
    submit_review(store, "E-005", auth("user-a"), ts("2026-11-02T10:00:00Z"),
                  good_payload())
    status, body = update_review(
        store, "E-005", auth("user-a"), ts("2026-11-02T12:00:00Z"),
        good_payload(comment="内容有辱骂，不推荐。"))
    assert status == 200
    assert body["status"] == "pending"


# --- AC4: edit window ----------------------------------------------------

def test_ac4_put_25h_after_submit_returns_409():
    store = load_store()
    submit_review(store, "E-005", auth("user-a"), ts("2026-11-02T10:00:00Z"),
                  good_payload())
    e = err(lambda: update_review(store, "E-005", auth("user-a"),
                                  ts("2026-11-03T11:00:00Z"), good_payload()))
    assert e.status == 409


def test_ac4_put_at_exactly_24h_allowed():
    store = load_store()
    submit_review(store, "E-005", auth("user-a"), ts("2026-11-02T10:00:00Z"),
                  good_payload())
    status, body = update_review(store, "E-005", auth("user-a"),
                                 ts("2026-11-03T10:00:00Z"),
                                 good_payload(rating_overall=4))
    assert status == 200
    assert body["rating_overall"] == 4
    assert body["edit_count"] == 1


def test_ac4_second_put_returns_409():
    store = load_store()
    submit_review(store, "E-005", auth("user-a"), ts("2026-11-02T10:00:00Z"),
                  good_payload())
    update_review(store, "E-005", auth("user-a"), ts("2026-11-02T12:00:00Z"),
                  good_payload(rating_overall=4))
    # The second PUT carries the fresh version (2) the first edit
    # produced. M21: check_version (version match + edit_count = 0)
    # runs before the edit-window check, so the edit_count rule is
    # the one that rejects it -- 409 ACAD_REVIEW_CONFLICT, not the
    # time window and not the retired ACAD_REVIEW_ALREADY_EDITED.
    e = err(lambda: update_review(store, "E-005", auth("user-a"),
                                  ts("2026-11-02T13:00:00Z"),
                                  good_payload(rating_overall=3, version=2)))
    assert e.status == 409
    assert e.code == "ACAD_REVIEW_CONFLICT"
    stored = store.reviews["E-005"]
    assert stored["rating_overall"] == 4  # first edit's content, untouched
    assert stored["version"] == 2
    assert stored["edit_count"] == 1
    assert len(store.events) == 2  # submit + the one successful edit


def test_ac4_put_without_review_returns_404():
    store = load_store()
    e = err(lambda: update_review(store, "E-005", auth("user-a"),
                                  ts("2026-11-02T12:00:00Z"), good_payload()))
    assert e.status == 404


# --- One review per enrollment -------------------------------------------

def test_duplicate_post_returns_409():
    store = load_store()
    submit_review(store, "E-001", auth("user-a"), ts("2026-11-05T10:00:00Z"),
                  good_payload())
    e = err(lambda: submit_review(store, "E-001", auth("user-a"),
                                  ts("2026-11-05T11:00:00Z"), good_payload()))
    assert e.status == 409
    assert e.code == "ACAD_REVIEW_ALREADY_EXISTS"
    assert len(store.reviews) == 1


# --- Payload validation ---------------------------------------------------

def test_rating_overall_missing_returns_400():
    store = load_store()
    payload = good_payload()
    del payload["rating_overall"]
    e = err(lambda: submit_review(store, "E-001", auth("user-a"),
                                  ts("2026-11-05T10:00:00Z"), payload))
    assert e.status == 400


def test_rating_overall_6_returns_400():
    store = load_store()
    e = err(lambda: submit_review(store, "E-001", auth("user-a"),
                                  ts("2026-11-05T10:00:00Z"),
                                  good_payload(rating_overall=6)))
    assert e.status == 400


def test_rating_overall_0_returns_400():
    store = load_store()
    e = err(lambda: submit_review(store, "E-001", auth("user-a"),
                                  ts("2026-11-05T10:00:00Z"),
                                  good_payload(rating_overall=0)))
    assert e.status == 400


def test_optional_rating_6_returns_400():
    store = load_store()
    e = err(lambda: submit_review(store, "E-001", auth("user-a"),
                                  ts("2026-11-05T10:00:00Z"),
                                  good_payload(rating_content=6)))
    assert e.status == 400


def test_comment_300_chars_ok_301_returns_400():
    store = load_store()
    status, _ = submit_review(store, "E-001", auth("user-a"),
                              ts("2026-11-05T10:00:00Z"),
                              good_payload(comment="好" * 300))
    assert status == 201
    store2 = load_store()
    e = err(lambda: submit_review(store2, "E-001", auth("user-a"),
                                  ts("2026-11-05T10:00:00Z"),
                                  good_payload(comment="好" * 301)))
    assert e.status == 400


def test_tags_6_returns_400():
    store = load_store()
    e = err(lambda: submit_review(
        store, "E-001", auth("user-a"), ts("2026-11-05T10:00:00Z"),
        good_payload(tags=["内容充实", "讲解清晰", "节奏适中",
                           "案例实用", "互动充分", "资料齐全"])))
    assert e.status == 400


def test_tags_unknown_phrase_returns_400():
    store = load_store()
    e = err(lambda: submit_review(store, "E-001", auth("user-a"),
                                  ts("2026-11-05T10:00:00Z"),
                                  good_payload(tags=["随手写一句"])))
    assert e.status == 400


def test_tags_5_ok():
    store = load_store()
    status, body = submit_review(
        store, "E-001", auth("user-a"), ts("2026-11-05T10:00:00Z"),
        good_payload(tags=["内容充实", "讲解清晰", "节奏适中",
                           "案例实用", "互动充分"]))
    assert status == 201
    assert len(body["tags"]) == 5


# --- GET / events / summary ------------------------------------------------

def test_get_review_returns_submitted():
    store = load_store()
    submit_review(store, "E-001", auth("user-a"), ts("2026-11-05T10:00:00Z"),
                  good_payload())
    status, body = get_review(store, "E-001", auth("user-a"))
    assert status == 200
    assert body["rating_overall"] == 5


def test_get_missing_review_returns_404():
    store = load_store()
    e = err(lambda: get_review(store, "E-001", auth("user-a")))
    assert e.status == 404


def test_get_by_non_owner_returns_403():
    store = load_store()
    submit_review(store, "E-001", auth("user-a"), ts("2026-11-05T10:00:00Z"),
                  good_payload())
    e = err(lambda: get_review(store, "E-001", auth("user-b")))
    assert e.status == 403


def test_event_emitted_on_submit_and_update():
    store = load_store()
    submit_review(store, "E-005", auth("user-a"), ts("2026-11-02T10:00:00Z"),
                  good_payload())
    update_review(store, "E-005", auth("user-a"), ts("2026-11-02T12:00:00Z"),
                  good_payload(rating_overall=4))
    assert len(store.events) == 2
    assert all(ev["event"] == "academy.review.changed" for ev in store.events)
    assert [ev["action"] for ev in store.events] == ["submitted", "updated"]


def test_summary_recompute_counts_visible_only():
    store = load_store()
    submit_review(store, "E-001", auth("user-a"), ts("2026-11-05T10:00:00Z"),
                  good_payload(rating_overall=5))
    submit_review(store, "E-008", auth("user-a"), ts("2026-11-05T10:00:00Z"),
                  good_payload(rating_overall=3))
    assert store.summary["C-103"]["visible_count"] == 1
    assert store.summary["C-103"]["avg_overall"] == 3.0
    assert store.summary["C-101"]["visible_count"] == 1
    assert store.summary["C-101"]["avg_overall"] == 5.0


def test_anonymous_flag_preserved():
    store = load_store()
    status, body = submit_review(store, "E-001", auth("user-a"),
                                 ts("2026-11-05T10:00:00Z"),
                                 good_payload(is_anonymous=True))
    assert status == 201
    assert body["is_anonymous"] is True

# --- M10 (rework): window lower bound + 336 hours -----------------------
# The window is [end_at, end_at + 336h]. Submitting before the course
# ends is rejected (ACAD_REVIEW_WINDOW_NOT_OPEN); 14 days is 336
# hours, counted exactly.

def test_ac2_before_course_end_returns_409_not_open():
    store = load_store()
    # E-004 ended 2026-10-15; one day before the end the window has
    # not opened yet.
    e = err(lambda: submit_review(store, "E-004", auth("user-a"),
                                  ts("2026-10-14T10:00:00Z"), good_payload()))
    assert e.status == 409
    assert e.code == "ACAD_REVIEW_WINDOW_NOT_OPEN"
    assert "E-004" not in store.reviews


def test_ac2_one_second_before_end_rejected():
    store = load_store()
    e = err(lambda: submit_review(store, "E-004", auth("user-a"),
                                  ts("2026-10-15T09:59:59Z"), good_payload()))
    assert e.status == 409
    assert e.code == "ACAD_REVIEW_WINDOW_NOT_OPEN"


def test_ac2_at_exact_end_allowed():
    store = load_store()
    status, _ = submit_review(store, "E-004", auth("user-a"),
                              ts("2026-10-15T10:00:00Z"), good_payload())
    assert status == 201


def test_ac2_window_is_336_hours():
    from src.guard import REVIEW_WINDOW_HOURS, REVIEW_WINDOW_DAYS
    assert REVIEW_WINDOW_DAYS == 14
    assert REVIEW_WINDOW_HOURS == 336  # 14 days
    from datetime import timedelta
    assert timedelta(hours=REVIEW_WINDOW_HOURS) == timedelta(days=14)


# --- M11 (rework): concurrency, atomicity, production unique index -----
# The sample dict cannot prove cross-process uniqueness; these tests
# pin what the sample does guarantee (serialised check-then-insert,
# rollback on failure, no silent overwrite) plus the production
# transaction path in src/production.py.

def test_duplicate_concurrent_posts_only_one_wins():
    import threading
    store = load_store()
    barrier = threading.Barrier(2)
    outcomes = []

    def attempt():
        barrier.wait()
        try:
            status, _ = submit_review(store, "E-001", auth("user-a"),
                                      ts("2026-11-05T10:00:00Z"),
                                      good_payload())
            outcomes.append(status)
        except ReviewError as exc:
            outcomes.append((exc.status, exc.code))

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(outcomes, key=str) == sorted(
        [201, (409, "ACAD_REVIEW_ALREADY_EXISTS")], key=str)
    assert len(store.reviews) == 1


def test_failed_submit_leaves_no_review_rollback():
    store = load_store()

    def boom(course_id):
        raise RuntimeError("summary recompute failed")

    store.recompute_summary = boom
    with pytest.raises(RuntimeError):
        submit_review(store, "E-001", auth("user-a"),
                      ts("2026-11-05T10:00:00Z"), good_payload())
    assert "E-001" not in store.reviews
    assert store.events == []
    assert store.summary == {}


def test_failed_update_restores_original_review():
    store = load_store()
    submit_review(store, "E-005", auth("user-a"),
                  ts("2026-11-02T10:00:00Z"), good_payload())
    before = dict(store.reviews["E-005"])

    def boom(course_id):
        raise RuntimeError("summary recompute failed")

    store.recompute_summary = boom
    with pytest.raises(RuntimeError):
        update_review(store, "E-005", auth("user-a"),
                      ts("2026-11-02T12:00:00Z"),
                      good_payload(rating_overall=1))
    after = store.reviews["E-005"]
    assert after["rating_overall"] == before["rating_overall"] == 5
    assert after["edit_count"] == 0
    assert after["edited_at"] is None
    assert after["version"] == 1  # failed edit never bumps version
    assert after["version"] == before["version"]
    assert len(store.events) == 1  # only the submit event
    assert store.summary["C-102"]["visible_count"] == 1


def test_duplicate_post_does_not_overwrite_original():
    store = load_store()
    submit_review(store, "E-001", auth("user-a"),
                  ts("2026-11-05T10:00:00Z"), good_payload(rating_overall=5))
    e = err(lambda: submit_review(store, "E-001", auth("user-a"),
                                  ts("2026-11-05T11:00:00Z"),
                                  good_payload(rating_overall=1)))
    assert e.status == 409
    assert e.code == "ACAD_REVIEW_ALREADY_EXISTS"
    assert len(store.reviews) == 1
    assert store.reviews["E-001"]["rating_overall"] == 5  # untouched


class _FakeResult:
    """Test double for a SQLAlchemy Result (only rowcount is used)."""

    def __init__(self, rowcount):
        self.rowcount = rowcount


class FakeSession:
    """Test double for a SQLAlchemy Session (src/production.py).

    row: the stored "database" row dict for execute(); the
    conditional UPDATE only writes when params["version"] still
    equals the stored version AND the stored edit_count is still 0
    (M21) -- the same semantics as UPDATE ... WHERE id = :id AND
    version = :version AND edit_count = 0. On a match the count is
    bumped by the "database" (M22: edit_count = edit_count + 1),
    never from the callback's params. execute() records the
    execution_options it was called with; when autoflush is not
    explicitly disabled it models the premature-flush hazard: the
    pending mutation lands as an unconditional write (rowcount 1)
    before the condition is evaluated, so the condition cannot
    reject it. rollback() undoes an executed-but-uncommitted
    UPDATE, as a real transaction rollback would.
    """

    def __init__(self, fail_on=None, fail_error=None, row=None):
        self.fail_on = fail_on  # "flush" | "commit" | None
        self.fail_error = fail_error
        self.added = []
        self.rolled_back = False
        self.committed = False
        self.row = row
        self._row_before = None
        self.last_execution_options = None

    def add(self, row):
        self.added.append(row)

    def flush(self):
        if self.fail_on == "flush":
            raise self.fail_error

    def commit(self):
        if self.fail_on == "commit":
            raise self.fail_error
        self.committed = True
        # A committed transaction is durable: a later rollback must
        # not undo it, so drop the pre-transaction snapshot here
        # (M21: the second-update test commits the first edit, then
        # rolls back the conflicting second one).
        self._row_before = None

    def rollback(self):
        self.rolled_back = True
        if self._row_before is not None and self.row is not None:
            self.row.clear()
            self.row.update(self._row_before)
            self._row_before = None

    def execute(self, stmt, params=None, execution_options=None):
        params = params or {}
        self.last_execution_options = execution_options
        if self.row is None:
            raise RuntimeError("no stored row for conditional update")
        # M22: a premature flush writes the pending mutation without
        # the condition. Model it: with autoflush enabled (the
        # default), the mutation lands unconditionally and the
        # condition never gets to reject it (rowcount 1).
        if not (execution_options or {}).get("autoflush") is False:
            self._row_before = dict(self.row)
            for key, value in params.items():
                if key in ("id", "version"):
                    continue
                self.row[key] = value
            self.row["version"] = self.row["version"] + 1
            return _FakeResult(1)
        if params.get("version") != self.row.get("version"):
            return _FakeResult(0)
        # M21: the atomic condition also requires edit_count = 0 on
        # the stored row; a second edit (even with the fresh version)
        # matches zero rows.
        if self.row.get("edit_count") != 0:
            return _FakeResult(0)
        self._row_before = dict(self.row)
        for key, value in params.items():
            if key in ("id", "version"):
                continue
            self.row[key] = value
        # M22: the count is bumped by the database, never from the
        # callback's params (:edit_count is no longer sent).
        self.row["edit_count"] = self.row.get("edit_count", 0) + 1
        self.row["version"] = self.row["version"] + 1
        return _FakeResult(1)


def test_production_insert_conflict_returns_409_not_silent_overwrite():
    from src.production import IntegrityError, insert_review_tx
    existing = {"enrollment_id": "E-001", "rating_overall": 5}
    session = FakeSession(fail_on="flush",
                          fail_error=IntegrityError("duplicate key"))
    e = err(lambda: insert_review_tx(
        session, {"enrollment_id": "E-001", "rating_overall": 1}))
    assert e.status == 409
    assert e.code == "ACAD_REVIEW_ALREADY_EXISTS"
    assert session.rolled_back is True
    assert session.committed is False
    assert existing["rating_overall"] == 5  # existing row untouched


def test_production_insert_rollback_on_unexpected_error():
    from src.production import insert_review_tx
    session = FakeSession(fail_on="commit",
                          fail_error=RuntimeError("db down"))
    with pytest.raises(RuntimeError):
        insert_review_tx(session, {"enrollment_id": "E-001"})
    assert session.rolled_back is True
    assert session.committed is False


def test_production_migration_has_unique_constraints():
    from pathlib import Path
    from src.production import REVIEWS_DDL
    migration = (Path(__file__).resolve().parents[1]
                 / "migrations" / "001_reviews_unique.sql")
    sql = migration.read_text(encoding="utf-8")
    assert "uq_reviews_enrollment_id" in sql
    assert "uq_reviews_user_course" in sql
    assert "UNIQUE" in sql
    assert "user_id, course_id" in sql
    assert "enrollment_id" in sql
    # DDL in code and migration file must not drift apart.
    assert REVIEWS_DDL.strip() == sql.strip()


# --- M12 (rework): trusted auth context ---------------------------------
# actor_id comes from AuthContext, never from a caller-supplied string.

def test_actor_mismatch_returns_403():
    store = load_store()
    e = err(lambda: submit_review(store, "E-001", auth("user-a"),
                                  ts("2026-11-05T10:00:00Z"), good_payload(),
                                  claimed_actor_id="user-b"))
    assert e.status == 403
    assert e.code == "ACAD_REVIEW_ACTOR_MISMATCH"
    assert "E-001" not in store.reviews


def test_unauthenticated_context_returns_401():
    store = load_store()
    e = err(lambda: submit_review(store, "E-001",
                                  auth("user-a", authenticated=False),
                                  ts("2026-11-05T10:00:00Z"), good_payload()))
    assert e.status == 401
    assert e.code == "ACAD_REVIEW_UNAUTHENTICATED"


def test_missing_auth_context_returns_401():
    store = load_store()
    e = err(lambda: submit_review(store, "E-001", None,
                                  ts("2026-11-05T10:00:00Z"), good_payload()))
    assert e.status == 401


def test_raw_string_actor_rejected_returns_401():
    store = load_store()
    e = err(lambda: submit_review(store, "E-001", "user-a",
                                  ts("2026-11-05T10:00:00Z"), good_payload()))
    assert e.status == 401
    assert e.code == "ACAD_REVIEW_UNAUTHENTICATED"


def test_claimed_actor_matching_auth_allowed():
    store = load_store()
    status, body = submit_review(store, "E-001", auth("user-a"),
                                 ts("2026-11-05T10:00:00Z"), good_payload(),
                                 claimed_actor_id="user-a")
    assert status == 201
    assert body["user_id"] == "user-a"


def test_get_review_actor_mismatch_returns_403():
    store = load_store()
    submit_review(store, "E-001", auth("user-a"),
                  ts("2026-11-05T10:00:00Z"), good_payload())
    e = err(lambda: get_review(store, "E-001", auth("user-a"),
                               claimed_actor_id="user-b"))
    assert e.status == 403
    assert e.code == "ACAD_REVIEW_ACTOR_MISMATCH"


# --- M17 (rework): optimistic locking for concurrent edits ----------
# Every review carries version (starts at 1, +1 per successful PUT).
# GET returns the current version; the PUT body must carry the
# version the caller read. A stale version is rejected with 409
# ACAD_REVIEW_CONFLICT and the stored review is untouched. The
# sample check (guard.check_version) mirrors the production
# conditional UPDATE in src/production.py: UPDATE ... SET ...,
# version = version + 1 WHERE id = :id AND version = :version
# AND edit_count = 0 (M21: the one-edit rule is part of the same
# atomic condition, so a re-read fresh version cannot reopen the
# edit). M22: edit_count itself is bumped by the database
# (edit_count = edit_count + 1), never written back from the
# mutate callback, and the UPDATE runs with autoflush disabled so
# a dirty ORM row cannot flush past the condition.

def test_update_concurrent_edits_only_one_wins():
    import threading
    store = load_store()
    submit_review(store, "E-005", auth("user-a"),
                  ts("2026-11-02T10:00:00Z"), good_payload())
    barrier = threading.Barrier(2)
    outcomes = []

    def attempt(rating):
        barrier.wait()
        try:
            status, body = update_review(
                store, "E-005", auth("user-a"), ts("2026-11-02T12:00:00Z"),
                good_payload(rating_overall=rating))
            outcomes.append((status, body["rating_overall"],
                             body["version"]))
        except ReviewError as exc:
            outcomes.append((exc.status, exc.code))

    threads = [threading.Thread(target=attempt, args=(rating,))
               for rating in (4, 1)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    winners = [o for o in outcomes if o[0] == 200]
    conflicts = [o for o in outcomes
                 if o == (409, "ACAD_REVIEW_CONFLICT")]
    assert len(winners) == 1
    assert len(conflicts) == 1
    stored = store.reviews["E-005"]
    assert stored["rating_overall"] == winners[0][1]  # winner's content
    assert stored["version"] == 2
    assert stored["edit_count"] == 1
    assert len(store.events) == 2  # submit + the one winning edit


def test_update_stale_version_returns_409_conflict():
    store = load_store()
    submit_review(store, "E-005", auth("user-a"),
                  ts("2026-11-02T10:00:00Z"), good_payload())
    e = err(lambda: update_review(
        store, "E-005", auth("user-a"), ts("2026-11-02T12:00:00Z"),
        good_payload(rating_overall=1, version=99)))
    assert e.status == 409
    assert e.code == "ACAD_REVIEW_CONFLICT"
    stored = store.reviews["E-005"]
    assert stored["rating_overall"] == 5  # untouched
    assert stored["version"] == 1
    assert stored["edit_count"] == 0
    assert stored["edited_at"] is None
    assert len(store.events) == 1  # only the submit event


def test_update_missing_version_returns_400():
    store = load_store()
    submit_review(store, "E-005", auth("user-a"),
                  ts("2026-11-02T10:00:00Z"), good_payload())
    payload = good_payload()
    del payload["version"]
    e = err(lambda: update_review(store, "E-005", auth("user-a"),
                                  ts("2026-11-02T12:00:00Z"), payload))
    assert e.status == 400
    assert e.code == "ACAD_REVIEW_INVALID_INPUT"
    assert store.reviews["E-005"]["version"] == 1


def test_update_version_increments_on_success():
    store = load_store()
    _, submitted = submit_review(store, "E-005", auth("user-a"),
                                 ts("2026-11-02T10:00:00Z"), good_payload())
    assert submitted["version"] == 1
    _, got = get_review(store, "E-005", auth("user-a"))
    assert got["version"] == 1
    status, body = update_review(store, "E-005", auth("user-a"),
                                 ts("2026-11-02T12:00:00Z"),
                                 good_payload(rating_overall=4, version=1))
    assert status == 200
    assert body["version"] == 2
    assert body["edit_count"] == 1
    _, got = get_review(store, "E-005", auth("user-a"))
    assert got["version"] == 2
    assert got["rating_overall"] == 4


def _production_update_row():
    return {"id": "review-0001", "enrollment_id": "E-005",
            "rating_overall": 5, "rating_content": 4,
            "rating_instructor": 5, "rating_organization": 4,
            "comment": "内容充实。", "tags": ["内容充实"],
            "is_anonymous": False, "status": "visible",
            "submitted_at": None, "edited_at": None,
            "edit_count": 0, "version": 1}


def _mutate_to_rating_1(row):
    row["rating_overall"] = 1
    row["comment"] = "改后评价。"
    row["edit_count"] = 1


def test_production_update_conflict_returns_409():
    from src.production import update_review_tx
    stored = _production_update_row()
    working = dict(stored)
    session = FakeSession(row=stored)
    e = err(lambda: update_review_tx(session, working, _mutate_to_rating_1,
                                     expected_version=99))
    assert e.status == 409
    assert e.code == "ACAD_REVIEW_CONFLICT"
    assert session.rolled_back is True
    assert session.committed is False
    assert stored["rating_overall"] == 5  # stored row untouched
    assert stored["version"] == 1
    assert working["rating_overall"] == 5  # in-memory row restored
    assert working["version"] == 1


def test_production_update_success_bumps_version():
    from src.production import update_review_tx
    stored = _production_update_row()
    working = dict(stored)
    session = FakeSession(row=stored)
    row = update_review_tx(session, working, _mutate_to_rating_1,
                           expected_version=1)
    assert session.committed is True
    assert session.rolled_back is False
    assert stored["rating_overall"] == 1
    assert stored["version"] == 2
    assert row["version"] == 2
    assert row["edit_count"] == 1


def test_production_update_rollback_on_unexpected_error():
    from src.production import update_review_tx
    stored = _production_update_row()
    working = dict(stored)
    session = FakeSession(fail_on="commit",
                          fail_error=RuntimeError("db down"), row=stored)
    with pytest.raises(RuntimeError):
        update_review_tx(session, working, _mutate_to_rating_1,
                         expected_version=1)
    assert session.rolled_back is True
    assert session.committed is False
    assert stored["rating_overall"] == 5  # rollback undid the UPDATE
    assert stored["version"] == 1
    assert working["rating_overall"] == 5  # in-memory row restored
    assert working["version"] == 1


def test_production_migration_version_column():
    from pathlib import Path
    from src.production import VERSION_DDL
    migration = (Path(__file__).resolve().parents[1]
                 / "migrations" / "002_reviews_version.sql")
    sql = migration.read_text(encoding="utf-8")
    assert "ALTER TABLE reviews ADD COLUMN" in sql
    assert "version INTEGER NOT NULL DEFAULT 1" in sql
    # DDL in code and migration file must not drift apart.
    assert VERSION_DDL.strip() == sql.strip()

# --- M21 (rework): one edit only, enforced atomically ---------------
# The pre-M21 version-only condition still accepted a second edit
# once the caller re-read the fresh version. Production now adds
# AND edit_count = 0 to the same conditional UPDATE, and the sample
# enforces the same rule in guard.check_version (before the
# edit-window check). Counter-examples: a second edit carrying the
# fresh version is rejected with 409 ACAD_REVIEW_CONFLICT at both
# layers, the stored review untouched, edit_count still 1. Positive
# control: the first edit still succeeds (version + 1, edit_count 1).

def test_m21_second_put_fresh_version_409():
    store = load_store()
    submit_review(store, "E-005", auth("user-a"),
                  ts("2026-11-02T10:00:00Z"), good_payload())
    status, body = update_review(store, "E-005", auth("user-a"),
                                 ts("2026-11-02T12:00:00Z"),
                                 good_payload(rating_overall=4, version=1))
    assert status == 200
    assert body["version"] == 2
    assert body["edit_count"] == 1
    # Re-read the fresh version from GET, then PUT again with it.
    _, got = get_review(store, "E-005", auth("user-a"))
    assert got["version"] == 2
    assert got["edit_count"] == 1
    e = err(lambda: update_review(
        store, "E-005", auth("user-a"), ts("2026-11-02T13:00:00Z"),
        good_payload(rating_overall=3, version=got["version"])))
    assert e.status == 409
    assert e.code == "ACAD_REVIEW_CONFLICT"
    stored = store.reviews["E-005"]
    assert stored["rating_overall"] == 4  # first edit's content, untouched
    assert stored["version"] == 2
    assert stored["edit_count"] == 1
    assert stored["edited_at"] is not None
    assert len(store.events) == 2  # submit + the one successful edit


def test_production_m21_first_update_succeeds():
    from src.production import update_review_tx
    stored = _production_update_row()
    working = dict(stored)
    session = FakeSession(row=stored)
    row = update_review_tx(session, working, _mutate_to_rating_1,
                           expected_version=1)
    assert session.committed is True
    assert session.rolled_back is False
    assert row["version"] == 2
    assert row["edit_count"] == 1
    assert stored["version"] == 2
    assert stored["edit_count"] == 1
    assert stored["rating_overall"] == 1


def test_m21_prod_second_update_409():
    from src.production import update_review_tx
    stored = _production_update_row()
    working = dict(stored)
    session = FakeSession(row=stored)
    # First edit succeeds with the version read at submit time.
    update_review_tx(session, working, _mutate_to_rating_1,
                     expected_version=1)
    assert stored["version"] == 2
    assert stored["edit_count"] == 1
    assert stored["rating_overall"] == 1
    # Second edit carries the fresh version re-read after the first
    # edit: the version matches, but stored edit_count is already 1,
    # so the atomic condition matches zero rows.
    working2 = dict(stored)

    def _mutate_to_rating_3(row):
        row["rating_overall"] = 3
        row["comment"] = "第二次修改。"
        row["edit_count"] = 1

    e = err(lambda: update_review_tx(session, working2,
                                     _mutate_to_rating_3,
                                     expected_version=2))
    assert e.status == 409
    assert e.code == "ACAD_REVIEW_CONFLICT"
    assert session.rolled_back is True
    assert stored["rating_overall"] == 1  # first edit's content, untouched
    assert stored["version"] == 2
    assert stored["edit_count"] == 1
    assert working2["rating_overall"] == 1  # in-memory row restored
    assert working2["version"] == 2


# --- M22 (rework): count bumped by the database, callback not trusted --
# The pre-M22 SET wrote edit_count = :edit_count from the mutate
# callback. A callback that forgets the count leaves the stored count
# at 0 after a successful first edit, so a second edit carrying the
# fresh version still matches the WHERE condition. Production now
# increments the count in the database (edit_count = edit_count + 1)
# and never sends :edit_count; the in-memory row is refreshed from
# the pre-mutate snapshot + 1. The conditional UPDATE also runs with
# autoflush disabled: the mutated ORM row is dirty, and a default
# Session.execute() would flush it as an unconditional UPDATE before
# the condition runs. Counter-examples: both edits use a callback
# that never touches edit_count -- the first still lands with
# edit_count 1, the second is rejected with 409.

def _mutate_omit_count(row):
    # Deliberately does NOT touch edit_count (M22 counter-example).
    row["rating_overall"] = 1
    row["comment"] = "改后评价。"


def test_m22_omit_count_first_update_increments():
    from src.production import update_review_tx
    stored = _production_update_row()
    working = dict(stored)
    session = FakeSession(row=stored)
    row = update_review_tx(session, working, _mutate_omit_count,
                           expected_version=1)
    assert session.committed is True
    assert session.rolled_back is False
    # The database bumped the count even though the callback never
    # set it; the in-memory row is refreshed from snapshot + 1.
    assert row["version"] == 2
    assert row["edit_count"] == 1
    assert working["edit_count"] == 1
    assert stored["version"] == 2
    assert stored["edit_count"] == 1
    assert stored["rating_overall"] == 1


def test_m22_omit_count_second_update_409():
    from src.production import update_review_tx
    stored = _production_update_row()
    working = dict(stored)
    session = FakeSession(row=stored)
    # First edit succeeds with a callback that never sets the count.
    update_review_tx(session, working, _mutate_omit_count,
                     expected_version=1)
    assert stored["version"] == 2
    assert stored["edit_count"] == 1
    assert stored["rating_overall"] == 1
    # Second edit carries the fresh version re-read after the first
    # edit, again with a callback that never sets the count: the
    # stored count is already 1, so the atomic condition matches
    # zero rows. (Pre-M22 the stored count would still be 0 here
    # and this edit would have succeeded.)
    working2 = dict(stored)
    e = err(lambda: update_review_tx(session, working2,
                                     _mutate_omit_count,
                                     expected_version=2))
    assert e.status == 409
    assert e.code == "ACAD_REVIEW_CONFLICT"
    assert session.rolled_back is True
    assert stored["rating_overall"] == 1  # first edit's content, untouched
    assert stored["version"] == 2
    assert stored["edit_count"] == 1
    assert working2["rating_overall"] == 1  # in-memory row restored
    assert working2["version"] == 2
    assert working2["edit_count"] == 1


def test_m22_no_autoflush_blocks_flush():
    from src.production import _stmt, update_review_tx, UPDATE_REVIEW_SQL
    # A row already edited once (edit_count 1, version 2).
    stored = _production_update_row()
    stored["rating_overall"] = 1
    stored["comment"] = "改后评价。"
    stored["edit_count"] = 1
    stored["version"] = 2

    def _mutate_to_rating_3(row):
        row["rating_overall"] = 3
        row["comment"] = "第二次修改。"
        row["edit_count"] = 1

    params = {"rating_overall": 3, "rating_content": 4,
              "rating_instructor": 5, "rating_organization": 4,
              "comment": "第二次修改。", "tags": ["内容充实"],
              "is_anonymous": False, "status": "visible",
              "edited_at": None, "id": "review-0001", "version": 2}
    # (a) Hazard: execute() with autoflush left enabled flushes the
    # pending mutation as an unconditional write -- the second edit
    # lands even though the stored count is already 1.
    session = FakeSession(row=stored)
    result = session.execute(_stmt(UPDATE_REVIEW_SQL), params)
    assert result.rowcount == 1
    assert stored["rating_overall"] == 3  # bypass: condition never ran
    assert stored["version"] == 3
    # (b) Wiring: update_review_tx disables autoflush, so the same
    # second edit is rejected and the stored row is untouched.
    stored2 = _production_update_row()
    stored2["rating_overall"] = 1
    stored2["comment"] = "改后评价。"
    stored2["edit_count"] = 1
    stored2["version"] = 2
    working2 = dict(stored2)
    session2 = FakeSession(row=stored2)
    e = err(lambda: update_review_tx(session2, working2,
                                     _mutate_to_rating_3,
                                     expected_version=2))
    assert e.status == 409
    assert e.code == "ACAD_REVIEW_CONFLICT"
    assert session2.last_execution_options == {"autoflush": False}
    assert stored2["rating_overall"] == 1  # untouched
    assert stored2["version"] == 2
    assert stored2["edit_count"] == 1
