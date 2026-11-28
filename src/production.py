"""Production database wiring for S6-ACAD-030 (reference, not executed
by the sample).

The in-memory dict in src/store.py cannot prove a concurrency-safe
unique constraint or the atomicity of one modification: two
processes could both pass the duplicate check and both insert. In
production the guarantee comes from the database, not from the
application check:

1. Unique indexes (see migrations/001_reviews_unique.sql, kept
   byte-identical to REVIEWS_DDL below):
   - UNIQUE (enrollment_id): one review per enrollment -- the
     primary one-review-per-enrollment enforcement.
   - UNIQUE (user_id, course_id): one review per user per course --
     the business-level one-review rule.
   If the core team allows re-enrollment with a second review, drop
   the second index and keep only (enrollment_id).
2. Transactions: every write (submit and edit) runs inside one
   transaction that covers the review row, the event outbox row and
   the summary recompute. On any failure the transaction rolls back
   and nothing is half-written. A unique-violation conflict returns
   an explicit 409 ACAD_REVIEW_ALREADY_EXISTS; it never silently
   overwrites the existing review.
3. The application-level duplicate check (guard.check_duplicate)
   stays as a fast-path pre-check only; the unique index is the
   enforcement that survives concurrent writers.
4. Optimistic locking for concurrent edits (M17) plus the one-edit
   rule (M21, M22): the reviews table carries a version integer
   (default 1, see VERSION_DDL / migrations/002_reviews_version.sql).
   update_review_tx below is one conditional UPDATE -- it only
   writes when the stored version still equals the version the
   caller read AND the review has not been edited yet
   (edit_count = 0), and bumps version by 1 in the same statement.
   rowcount 0 means another transaction already modified the row,
   or the review was already edited once: roll back and return 409
   ACAD_REVIEW_CONFLICT, the stored row untouched. A plain mutate +
   flush + commit without the condition (the pre-M17 shape) lets two
   concurrent transactions both succeed and lose an update; a
   version-only condition (the pre-M21 shape) still accepts a second
   edit once the caller re-reads the fresh version, so edit_count
   must be part of the same atomic condition. The count itself is
   incremented by the database (M22: edit_count = edit_count + 1),
   never written back from the mutate callback: a callback that
   forgets to set edit_count must not leave the stored count at 0,
   or a second edit with the fresh version would succeed.
   (M23) The mutate callback only ever sees an independent dict copy
   of the row, never the Session-managed ORM object, so it cannot
   dirty the object and is never handed the session, so it cannot
   flush it either. The conditional UPDATE runs inside a
   no_autoflush context -- execution_options={"autoflush": False}
   does NOT suppress the pre-execute flush for Core text()
   statements (verified against SQLAlchemy 2.1.9: the dirty row
   still flushed first, which made the sample's own callback fail
   with a false 409); only the no_autoflush context holds the
   flush back for text(). Before commit() the ORM object is
   expired, discarding any unflushed change a callback reached
   through a closure, so commit() has nothing to flush past the
   condition; after commit() the object is refreshed from the
   database, so the in-memory row matches the stored row and is
   clean.
   (M24) mutate() itself runs inside the no_autoflush context,
   and the stored counters are re-read after it returns: the
   object is expired and refreshed, and the reloaded version /
   edit_count must still equal the pre-mutate snapshot. A closure
   that reset edit_count to 0 on an already-edited review and
   flushed it would otherwise reopen the conditional UPDATE
   (the flushed 0 matches WHERE edit_count = 0 again); the
   re-check sees the stored count moved and rejects the edit
   with 409 before the UPDATE runs, and the rollback undoes the
   flushed reset. Formal wiring passes mutate() a controlled
   pure data transform of the dict copy only -- never a callback
   that captured a Session or a managed ORM object; the re-check
   is defence in depth for a closure that broke that contract,
   not a licence to pass one.

insert_review_tx / update_review_tx below are the production
pattern, written against a SQLAlchemy Session interface. The tests
exercise them with a fake session that raises IntegrityError on a
duplicate insert (proving the conflict path and the rollback) and
that simulates the conditional UPDATE's rowcount for edits
(proving the conflict path, the version bump, the atomic count
increment and the rollback), and with a real SQLAlchemy Session
over an independent in-memory SQLite database (proving the M23
ORM behaviour: the callback only sees a dict copy, a hostile
closure cannot write through, and the object comes back clean
with the stored values; and the M24 counter-example: a closure
that resets edit_count on an edited review and flushes it is
caught by the post-mutate counter re-check and rejected with
409, the stored row untouched).
"""
from __future__ import annotations

try:  # SQLAlchemy is a production dependency, not a sample one.
    from sqlalchemy import text as _sa_text
    from sqlalchemy.exc import IntegrityError
except ImportError:  # pragma: no cover - sample runs without SQLAlchemy.
    _sa_text = None

    class IntegrityError(Exception):
        """Stand-in for sqlalchemy.exc.IntegrityError when SQLAlchemy
        is not installed (sample-only fallback)."""


class _UpdateConflict(Exception):
    """Internal: the conditional UPDATE matched zero rows."""


def _stmt(sql: str):
    """Wrap raw SQL as a SQLAlchemy text() clause when SQLAlchemy is
    available; otherwise pass the string through (the sample's fake
    session accepts it)."""
    return _sa_text(sql) if _sa_text is not None else sql


from src.guard import ReviewError

# Keep byte-identical to migrations/001_reviews_unique.sql (a test
# enforces this, so the two cannot drift apart silently).
REVIEWS_DDL = """-- S6-ACAD-030 reviews table: one review per enrollment, one review
-- per (user, course). PostgreSQL 16. Alembic migration file:
-- migrations/001_reviews_unique.sql
CREATE TABLE IF NOT EXISTS reviews (
    id              TEXT PRIMARY KEY,
    enrollment_id   TEXT NOT NULL,
    course_id       TEXT NOT NULL,
    user_id         TEXT NOT NULL,
    rating_overall  SMALLINT NOT NULL CHECK (rating_overall BETWEEN 1 AND 5),
    rating_content  SMALLINT CHECK (rating_content BETWEEN 1 AND 5),
    rating_instructor SMALLINT CHECK (rating_instructor BETWEEN 1 AND 5),
    rating_organization SMALLINT CHECK (rating_organization BETWEEN 1 AND 5),
    comment         TEXT NOT NULL DEFAULT '',
    tags            TEXT[] NOT NULL DEFAULT '{}',
    is_anonymous    BOOLEAN NOT NULL DEFAULT FALSE,
    status          TEXT NOT NULL DEFAULT 'visible',
    submitted_at    TIMESTAMPTZ NOT NULL,
    edited_at       TIMESTAMPTZ,
    edit_count      SMALLINT NOT NULL DEFAULT 0
);

-- One review per enrollment (primary enforcement).
CREATE UNIQUE INDEX IF NOT EXISTS uq_reviews_enrollment_id
    ON reviews (enrollment_id);
-- One review per user per course (business-level rule).
CREATE UNIQUE INDEX IF NOT EXISTS uq_reviews_user_course
    ON reviews (user_id, course_id);
"""

# Optimistic lock for concurrent edits (M17), the one-edit rule
# (M21) and the atomic count increment (M22). Keep byte-identical
# to migrations/002_reviews_version.sql
# (a test enforces this, as with REVIEWS_DDL / 001).
# (M24) the stored counters are re-read after mutate() and must
# still match the pre-mutate snapshot; see update_review_tx.
VERSION_DDL = """-- S6-ACAD-030 optimistic lock for concurrent edits (M17), the
-- one-edit rule (M21) and the atomic count increment (M22).
-- PostgreSQL 16. Alembic migration file:
-- migrations/002_reviews_version.sql
-- Production update is one conditional UPDATE (see
-- UPDATE_REVIEW_SQL below): the row is only written when its stored
-- version still equals the version the caller read AND the review
-- has not been edited yet (edit_count = 0); the count is bumped by
-- the database (edit_count = edit_count + 1), never written back
-- from the mutate callback. The callback only sees an independent
-- dict copy of the row (M23), never the managed ORM object; the
-- UPDATE runs inside a no_autoflush context, the object is expired
-- before commit() and refreshed from the database after it, so no
-- ORM flush can write past the condition; rowcount 0 means
-- another transaction already modified the row, or the review was
-- already edited once: roll back and return 409
-- ACAD_REVIEW_CONFLICT, the stored row untouched.
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS version INTEGER NOT NULL DEFAULT 1;
"""

# One conditional UPDATE: set the new field values and bump version
# by 1, only when the stored version still equals the caller's AND
# the review has not been edited yet (M21: edit_count = 0). The
# count is bumped by the database itself (M22: edit_count =
# edit_count + 1) -- it is never written back from the mutate
# callback, so a callback that forgets the count cannot leave the
# stored count at 0 and reopen the edit. The version-only condition
# (pre-M21) still accepted a second edit once the caller re-read
# the fresh version, so edit_count is part of the same atomic
# condition; there is exactly one SQL definition for this update
# (this constant), and update_review_tx executes this constant --
# no second copy of the condition exists. (M23) The callback only
# sees a dict copy of the row; field values for this UPDATE are
# read from that copy, never from the managed ORM object.
# (M24) Before this UPDATE runs, the stored version / edit_count
# are re-read after mutate() and must still equal the pre-mutate
# snapshot, so a closure that reset the count and flushed cannot
# reopen the condition.
UPDATE_REVIEW_SQL = (
    "UPDATE reviews SET rating_overall = :rating_overall, "
    "rating_content = :rating_content, "
    "rating_instructor = :rating_instructor, "
    "rating_organization = :rating_organization, "
    "comment = :comment, tags = :tags, is_anonymous = :is_anonymous, "
    "status = :status, edited_at = :edited_at, "
    "edit_count = edit_count + 1, version = version + 1 "
    "WHERE id = :id AND version = :version AND edit_count = 0"
)

_UPDATE_FIELDS = ("rating_overall", "rating_content", "rating_instructor",
                  "rating_organization", "comment", "tags", "is_anonymous",
                  "status", "edited_at", "edit_count")


def _field(row, name):
    """Read a field from a dict row or an ORM object alike."""
    if isinstance(row, dict):
        return row.get(name)
    return getattr(row, name, None)


def insert_review_tx(session, review_row):
    """Insert one review inside a transaction. Returns review_row.

    session: a SQLAlchemy Session (add / flush / commit / rollback).
    On a unique-violation (IntegrityError) the transaction is rolled
    back and an explicit 409 ACAD_REVIEW_ALREADY_EXISTS is raised --
    the existing row is left untouched, never silently overwritten.
    On any other failure the transaction is rolled back and the
    original error propagates.
    """
    try:
        session.add(review_row)
        session.flush()
        session.commit()
    except IntegrityError:
        session.rollback()
        raise ReviewError(409, "ACAD_REVIEW_ALREADY_EXISTS",
                          "one enrollment can only be reviewed once")
    except Exception:
        session.rollback()
        raise
    return review_row


def update_review_tx(session, review_row, mutate, expected_version):
    """Apply one modification as a single conditional UPDATE.

    session: a SQLAlchemy Session (execute / commit / rollback /
    expire / refresh). expected_version: the version the caller
    read (GET returns the current version; the PUT body carries
    it). mutate() receives ONLY an independent dict copy of the
    row (M23) -- never the Session-managed ORM object and never
    the session -- and performs the field changes on that copy;
    the conditional UPDATE then persists them only if the stored
    version still equals expected_version AND the stored
    edit_count is still 0 (M21: one edit only -- a re-read fresh
    version does not reopen the edit), bumping version and
    edit_count by 1 in the same statement. The count is bumped by
    the database (M22: edit_count = edit_count + 1); mutate() is
    not trusted to set it -- a callback that forgets the count
    still leaves the stored count at 1 after the first edit, so
    a second edit with the fresh version sees rowcount 0. The
    UPDATE runs inside a no_autoflush context: a default
    Session.execute() would flush a dirty ORM row as an
    unconditional UPDATE before the condition runs, and
    execution_options={"autoflush": False} does NOT stop that
    flush for Core text() statements (verified against
    SQLAlchemy 2.1.9). Before commit() the ORM object is expired,
    discarding any unflushed change a callback reached through a
    closure, so commit() cannot flush anything past the
    condition; after commit() the object is refreshed from the
    database, so the returned row carries the stored values and
    is clean. (M24) mutate() itself runs inside the no_autoflush
    context, and the stored counters are re-read after it returns
    (expire + refresh, compared with the pre-mutate snapshot): a
    closure that reset edit_count to 0 on an already-edited
    review and flushed it would otherwise reopen the condition
    (the flushed 0 matches WHERE edit_count = 0), so the
    re-check rejects the edit with 409 before the UPDATE runs
    and the rollback undoes the flushed reset. Formal wiring
    passes mutate() a controlled pure data transform of the dict
    copy only, never a callback that captured a Session or a
    managed ORM object; the re-check is defence in depth, not a
    licence to pass a capturing callback. Two concurrent transactions cannot both succeed:
    the second sees rowcount 0, rolls back and gets an explicit
    409 ACAD_REVIEW_CONFLICT, and the stored row keeps the
    winner's values. A second edit after a successful first edit
    also sees rowcount 0 (stored edit_count is already 1) and
    gets the same 409, the stored row untouched. On any failure
    the transaction is rolled back and the original error
    propagates (or the explicit 409 for a conflict); the
    in-memory row was never mutated by this function, so a
    failed edit leaves it as it was.
    """
    snapshot = {f: _field(review_row, f) for f in _UPDATE_FIELDS}
    snapshot["version"] = _field(review_row, "version")
    # M24: counters as stored before mutate() runs. A closure that
    # resets edit_count on an already-edited review and flushes it
    # changes the stored row, not just the object; the post-mutate
    # re-check below compares against this snapshot.
    entry_version = snapshot["version"]
    entry_edit_count = snapshot.get("edit_count")
    # M23: the callback only ever sees this independent dict copy.
    # The managed ORM object is never passed to mutate(), so the
    # callback cannot dirty it and cannot be handed the session.
    draft = dict(snapshot)
    try:
        # M24: mutate() runs inside the no_autoflush context (it
        # used to run outside it), and the stored counters are
        # re-read before the UPDATE: expire discards any unflushed
        # change a closure left on the object, refresh reloads the
        # stored counters, and any move from the entry snapshot --
        # e.g. edit_count reset to 0 and flushed -- rejects the
        # edit with 409 before the condition can run. mutate() is
        # a controlled pure data transform of the dict copy; the
        # production wiring never passes a callback that captured
        # a Session or a managed ORM object.
        with session.no_autoflush:
            mutate(draft)
            session.expire(review_row)
            session.refresh(review_row)
            if (_field(review_row, "version") != entry_version
                    or _field(review_row, "edit_count")
                    != entry_edit_count):
                raise _UpdateConflict()
            # edit_count is NOT sent as a parameter: the database
            # increments it (M22: edit_count = edit_count + 1), so the
            # stored count does not depend on the callback remembering
            # to set it. Sending :edit_count would reintroduce the
            # callback-dependent write. Field values come from the
            # draft copy (M23), never from the managed ORM object.
            params = {f: draft.get(f) for f in _UPDATE_FIELDS
                      if f != "edit_count"}
            params["id"] = _field(review_row, "id")
            params["version"] = expected_version
            # M23: no_autoflush is the mechanism that holds the
            # pre-execute flush back for text() statements (see the
            # module docstring); execution_options autoflush=False
            # alone does not.
            result = session.execute(_stmt(UPDATE_REVIEW_SQL), params)
        if result.rowcount == 0:
            raise _UpdateConflict()
        # M23: expire before commit -- a callback that reached the
        # managed object through a closure may still have dirtied
        # it, and commit() force-flushes dirty objects. Expiring
        # discards those unflushed changes, so commit() has
        # nothing to flush past the condition.
        session.expire(review_row)
        session.commit()
    except _UpdateConflict:
        session.rollback()
        raise ReviewError(409, "ACAD_REVIEW_CONFLICT",
                          "review was modified by another transaction; "
                          "re-read the review and retry with the new version")
    except IntegrityError:
        session.rollback()
        raise ReviewError(409, "ACAD_REVIEW_ALREADY_EXISTS",
                          "one enrollment can only be reviewed once")
    except Exception:
        session.rollback()
        raise
    # M23: refresh from the database after commit -- the conditional
    # UPDATE already wrote the new values and bumped both counters,
    # so the in-memory row is reloaded from the stored row instead
    # of being set from the callback, and it comes back clean.
    session.refresh(review_row)
    return review_row
