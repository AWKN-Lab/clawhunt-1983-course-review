-- S6-ACAD-030 reviews table: one review per enrollment, one review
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
