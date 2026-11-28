-- S6-ACAD-030 optimistic lock for concurrent edits (M17).
-- PostgreSQL 16. Alembic migration file:
-- migrations/002_reviews_version.sql
-- Production update is one conditional UPDATE (see
-- UPDATE_REVIEW_SQL below): the row is only written when its stored
-- version still equals the version the caller read; rowcount 0
-- means another transaction already modified the row: roll back
-- and return 409 ACAD_REVIEW_CONFLICT, the stored row untouched.
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS version INTEGER NOT NULL DEFAULT 1;
