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

insert_review_tx / update_review_tx below are the production
pattern, written against a SQLAlchemy Session interface. The tests
exercise them with a fake session that raises IntegrityError on a
duplicate insert, proving the conflict path and the rollback.
"""
from __future__ import annotations

try:  # SQLAlchemy is a production dependency, not a sample one.
    from sqlalchemy.exc import IntegrityError
except ImportError:  # pragma: no cover - sample runs without SQLAlchemy.
    class IntegrityError(Exception):
        """Stand-in for sqlalchemy.exc.IntegrityError when SQLAlchemy
        is not installed (sample-only fallback)."""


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


def update_review_tx(session, review_row, mutate):
    """Apply one modification atomically inside a transaction.

    mutate(review_row) performs the field changes in memory; flush +
    commit then persist them as one unit. If mutate, flush or commit
    fails, the transaction is rolled back and the stored row keeps
    its previous values -- a failed edit never leaves a half-edited
    review behind.
    """
    try:
        mutate(review_row)
        session.flush()
        session.commit()
    except Exception:
        session.rollback()
        raise
    return review_row
