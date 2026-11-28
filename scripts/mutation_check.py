"""Mutation self-proof for S6-ACAD-030: each mutation must be caught.

For every rule, two facts are proven:
  (a) with the guard disabled (monkeypatched to a no-op), the bad input
      slips through -- the guard is load-bearing, not decorative;
  (b) with the guard restored, the same bad input is rejected with the
      expected status and code.
A mutation is CAUGHT only when both hold.

M1: eligibility removed -> absent enrollment submit; real code must 403.
M2: window check removed -> day-15 submit; real code must 409
    ACAD_REVIEW_WINDOW_CLOSED.
M3: duplicate check removed -> second POST; real code must 409
    ACAD_REVIEW_ALREADY_EXISTS.
M4: edit-window check removed -> PUT 25h after submit; real code must 409.
M5: sensitive scan removed -> sensitive comment; real code must pending.
M6: payload validation removed -> rating_overall 6; real code must 400.
M7: payload validation removed -> 301-char comment; real code must 400.
M8: payload validation removed -> 6 tags; real code must 400.

Run: python3 scripts/mutation_check.py
Exit 0 only if all 8 mutations are caught.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from conftest import auth, good_payload, load_store, ts  # noqa: E402
from src import guard  # noqa: E402
from src.guard import ReviewError  # noqa: E402
from src.review import submit_review, update_review  # noqa: E402


def _noop(*args, **kwargs):
    return None


def _always_visible(comment: str) -> str:
    return "visible"


def run_mutation(name, patch_attr, patch_value, bad_call, expect_status,
                 expect_code=None):
    """Return True when the mutation is CAUGHT."""
    original = getattr(guard, patch_attr)
    # (a) guard disabled: bad input must slip through.
    setattr(guard, patch_attr, patch_value)
    try:
        slipped = False
        try:
            bad_call()
            slipped = True
        except ReviewError:
            slipped = False
    finally:
        setattr(guard, patch_attr, original)
    if not slipped:
        print("%s: MISSED (bad input still blocked with guard disabled)" % name)
        return False
    # (b) guard restored: bad input must be rejected as expected.
    try:
        bad_call()
    except ReviewError as exc:
        if exc.status == expect_status and (expect_code is None
                                            or exc.code == expect_code):
            print("%s: CAUGHT (guard disabled -> slips through; "
                  "guard on -> %s %s)" % (name, exc.status, exc.code))
            return True
        print("%s: MISSED (wrong rejection %s %s, want %s %s)"
              % (name, exc.status, exc.code, expect_status, expect_code))
        return False
    print("%s: MISSED (bad input accepted with guard on)" % name)
    return False


def main() -> int:
    caught = 0
    total = 0

    def check(name, *args, **kwargs):
        nonlocal caught, total
        total += 1
        if run_mutation(name, *args, **kwargs):
            caught += 1

    # M1: eligibility removed, absent enrollment must 403 when guard is on.
    check("M1", "check_eligibility", _noop,
          lambda: submit_review(load_store(), "E-002", auth("user-a"),
                                ts("2026-11-05T10:00:00Z"), good_payload()),
          403)
    # M2: window check removed, day-15 submit must 409 with the code.
    check("M2", "check_window", _noop,
          lambda: submit_review(load_store(), "E-004", auth("user-a"),
                                ts("2026-10-30T10:00:00Z"), good_payload()),
          409, "ACAD_REVIEW_WINDOW_CLOSED")
    # M3: duplicate check removed, second POST must 409.
    def m3_bad():
        store = load_store()
        submit_review(store, "E-001", auth("user-a"),
                      ts("2026-11-05T10:00:00Z"), good_payload())
        submit_review(store, "E-001", auth("user-a"),
                      ts("2026-11-05T11:00:00Z"), good_payload())
    check("M3", "check_duplicate", _noop, m3_bad,
          409, "ACAD_REVIEW_ALREADY_EXISTS")
    # M4: edit-window check removed, PUT at 25h must 409.
    def m4_bad():
        store = load_store()
        submit_review(store, "E-005", auth("user-a"),
                      ts("2026-11-02T10:00:00Z"), good_payload())
        update_review(store, "E-005", auth("user-a"),
                      ts("2026-11-03T11:00:00Z"), good_payload())
    check("M4", "check_edit_window", _noop, m4_bad, 409)
    # M5: sensitive scan removed, sensitive comment must be pending.
    def m5_bad():
        store = load_store()
        status, body = submit_review(
            store, "E-001", auth("user-a"), ts("2026-11-05T10:00:00Z"),
            good_payload(comment="这课是诈骗，千万别来。"))
        if body["status"] != "visible":
            raise ReviewError(500, "MUTATION_UNEXPECTED",
                              "expected visible with scan disabled")
    # For M5 the "slip" is visible status; the restored check is the
    # status itself, so verify it directly instead of via run_mutation.
    total += 1
    original = guard.review_status_for
    setattr(guard, "review_status_for", _always_visible)
    try:
        try:
            m5_bad()
            slipped = True
        except ReviewError:
            slipped = False
    finally:
        setattr(guard, "review_status_for", original)
    store = load_store()
    _, body = submit_review(store, "E-001", auth("user-a"),
                            ts("2026-11-05T10:00:00Z"),
                            good_payload(comment="这课是诈骗，千万别来。"))
    if slipped and body["status"] == "pending":
        print("M5: CAUGHT (scan disabled -> visible; scan on -> pending)")
        caught += 1
    else:
        print("M5: MISSED (slipped=%s, restored status=%s)"
              % (slipped, body["status"]))
    # M6: payload validation removed, rating 6 must 400.
    check("M6", "check_payload", _noop,
          lambda: submit_review(load_store(), "E-001", auth("user-a"),
                                ts("2026-11-05T10:00:00Z"),
                                good_payload(rating_overall=6)),
          400)
    # M7: payload validation removed, 301-char comment must 400.
    check("M7", "check_payload", _noop,
          lambda: submit_review(load_store(), "E-001", auth("user-a"),
                                ts("2026-11-05T10:00:00Z"),
                                good_payload(comment="好" * 301)),
          400)
    # M8: payload validation removed, 6 tags must 400.
    check("M8", "check_payload", _noop,
          lambda: submit_review(load_store(), "E-001", auth("user-a"),
                                ts("2026-11-05T10:00:00Z"),
                                good_payload(tags=["内容充实", "讲解清晰",
                                                   "节奏适中", "案例实用",
                                                   "互动充分", "资料齐全"])),
          400)

    if caught == total:
        print("MUTATION CHECK: PASS (%d/%d caught)" % (caught, total))
        return 0
    print("MUTATION CHECK: FAIL (%d/%d caught)" % (caught, total))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
