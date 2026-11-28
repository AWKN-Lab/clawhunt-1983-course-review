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
   rule (M21): the reviews table carries a version integer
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
   must be part of the same atomic condition.

insert_review_tx / update_review_tx below are the production
pattern, written against a SQLAlchemy Session interface. The tests
exercise them with a fake session that raises IntegrityError on a
duplicate insert (proving the conflict path and the rollback) and
that simulates the conditional UPDATE's rowcount for edits
(proving the conflict path, the version bump and the rollback).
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

# Optimistic lock for concurrent edits (M17) plus the one-edit rule
# (M21). Keep byte-identical to migrations/002_reviews_version.sql
# (a test enforces this, as with REVIEWS_DDL / 001).
VERSION_DDL = """-- S6-ACAD-030 optimistic lock for concurrent edits (M17) and the
-- one-edit rule (M21).
-- PostgreSQL 16. Alembic migration file:
-- migrations/002_reviews_version.sql
-- Production update is one conditional UPDATE (see
-- UPDATE_REVIEW_SQL below): the row is only written when its stored
-- version still equals the version the caller read AND the review
-- has not been edited yet (edit_count = 0); rowcount 0 means
-- another transaction already modified the row, or the review was
-- already edited once: roll back and return 409
-- ACAD_REVIEW_CONFLICT, the stored row untouched.
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS version INTEGER NOT NULL DEFAULT 1;
"""

# One conditional UPDATE: set the new field values and bump version
# by 1, only when the stored version still equals the caller's AND
# the review has not been edited yet (M21: edit_count = 0). The
# version-only condition (pre-M21) still accepted a second edit
# once the caller re-read the fresh version, so edit_count is part
# of the same atomic condition; there is exactly one SQL definition
# for this update (this constant), and update_review_tx executes
# this constant -- no second copy of the condition exists.
UPDATE_REVIEW_SQL = (
    "UPDATE reviews SET rating_overall = :rating_overall, "
    "rating_content = :rating_content, "
    "rating_instructor = :rating_instructor, "
    "rating_organization = :rating_organization, "
    "comment = :comment, tags = :tags, is_anonymous = :is_anonymous, "
    "status = :status, edited_at = :edited_at, edit_count = :edit_count, "
    "version = version + 1 "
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


def _set_field(row, name, value):
    """Write a field to a dict row or an ORM object alike."""
    if isinstance(row, dict):
        row[name] = value
    else:
        setattr(row, name, value)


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

    session: a SQLAlchemy Session (execute / commit / rollback).
    expected_version: the version the caller read (GET returns the
    current version; the PUT body carries it). mutate(review_row)
    performs the field changes in memory; the conditional UPDATE
    then persists them only if the stored version still equals
    expected_version AND the stored edit_count is still 0 (M21:
    one edit only -- a re-read fresh version does not reopen the
    edit), bumping version by 1 in the same statement. Two
    concurrent transactions cannot both succeed: the second sees
    rowcount 0, rolls back and gets an explicit 409
    ACAD_REVIEW_CONFLICT, and the stored row keeps the winner's
    values. A second edit after a successful first edit also sees
    rowcount 0 (stored edit_count is already 1) and gets the same
    409, the stored row untouched. On any failure the transaction
    is rolled back, the in-memory row is restored to its previous
    values (so a failed edit never bumps version), and the original
    error propagates (or the explicit 409 for a conflict).
    """
    snapshot = {f: _field(review_row, f) for f in _UPDATE_FIELDS}
    snapshot["version"] = _field(review_row, "version")
    try:
        mutate(review_row)
        params = {f: _field(review_row, f) for f in _UPDATE_FIELDS}
        params["id"] = _field(review_row, "id")
        params["version"] = expected_version
        result = session.execute(_stmt(UPDATE_REVIEW_SQL), params)
        if result.rowcount == 0:
            raise _UpdateConflict()
        session.commit()
    except _UpdateConflict:
        session.rollback()
        for f, v in snapshot.items():
            _set_field(review_row, f, v)
        raise ReviewError(409, "ACAD_REVIEW_CONFLICT",
                          "review was modified by another transaction; "
                          "re-read the review and retry with the new version")
    except IntegrityError:
        session.rollback()
        for f, v in snapshot.items():
            _set_field(review_row, f, v)
        raise ReviewError(409, "ACAD_REVIEW_ALREADY_EXISTS",
                          "one enrollment can only be reviewed once")
    except Exception:
        session.rollback()
        for f, v in snapshot.items():
            _set_field(review_row, f, v)
        raise
    _set_field(review_row, "version", expected_version + 1)
    return review_row
