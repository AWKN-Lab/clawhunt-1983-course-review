"""Time-window guard check for S6-ACAD-030.

Verifies the review window [end_at, end_at + 336h] and the 24-hour
edit window against the fictional fixtures: before course end
rejected with ACAD_REVIEW_WINDOW_NOT_OPEN, at end_at allowed, day 14
allowed, day 15 rejected with ACAD_REVIEW_WINDOW_CLOSED, edit at
24h allowed, edit at 25h rejected.

Run: python3 scripts/check_window.py
Exit 0 only if all cases behave as expected.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from conftest import auth, good_payload, load_store, ts  # noqa: E402
from src.guard import ReviewError  # noqa: E402
from src.review import submit_review, update_review  # noqa: E402


def expect_reject(label, fn, status, code=None):
    try:
        fn()
    except ReviewError as exc:
        ok = exc.status == status and (code is None or exc.code == code)
        print("%s: %s (got %s %s)" % (label, "OK" if ok else "FAIL",
                                      exc.status, exc.code))
        return ok
    print("%s: FAIL (accepted, expected %s)" % (label, status))
    return False


def main() -> int:
    results = []

    # Before course end (E-004 ended 2026-10-15) the window has not
    # opened: rejected with ACAD_REVIEW_WINDOW_NOT_OPEN.
    results.append(expect_reject(
        "window before course end rejected",
        lambda: submit_review(load_store(), "E-004", auth("user-a"),
                              ts("2026-10-14T10:00:00Z"), good_payload()),
        409, "ACAD_REVIEW_WINDOW_NOT_OPEN"))

    # At end_at exactly the window opens.
    store = load_store()
    status, _ = submit_review(store, "E-004", auth("user-a"),
                              ts("2026-10-15T10:00:00Z"), good_payload())
    ok = status == 201
    print("window at course end allowed: %s" % ("OK" if ok else "FAIL"))
    results.append(ok)

    # Day 14 after end (2026-10-29 for E-004) is allowed.
    store = load_store()
    status, _ = submit_review(store, "E-004", auth("user-a"),
                              ts("2026-10-29T10:00:00Z"), good_payload())
    ok = status == 201
    print("window day 14 allowed: %s" % ("OK" if ok else "FAIL"))
    results.append(ok)

    # Day 15 after end (2026-10-30) is rejected with the error code.
    results.append(expect_reject(
        "window day 15 rejected",
        lambda: submit_review(load_store(), "E-004", auth("user-a"),
                              ts("2026-10-30T10:00:00Z"), good_payload()),
        409, "ACAD_REVIEW_WINDOW_CLOSED"))

    # Edit at exactly 24h is allowed.
    store = load_store()
    submit_review(store, "E-005", auth("user-a"), ts("2026-11-02T10:00:00Z"),
                  good_payload())
    status, _ = update_review(store, "E-005", auth("user-a"),
                              ts("2026-11-03T10:00:00Z"),
                              good_payload(rating_overall=4))
    ok = status == 200
    print("edit at 24h allowed: %s" % ("OK" if ok else "FAIL"))
    results.append(ok)

    # Edit at 25h is rejected.
    def edit_25h():
        store = load_store()
        submit_review(store, "E-005", auth("user-a"),
                      ts("2026-11-02T10:00:00Z"), good_payload())
        update_review(store, "E-005", auth("user-a"),
                      ts("2026-11-03T11:00:00Z"), good_payload())
    results.append(expect_reject("edit at 25h rejected", edit_25h, 409))

    if all(results):
        print("WINDOW CHECK: PASS (%d/%d cases)" % (len(results), len(results)))
        return 0
    print("WINDOW CHECK: FAIL")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
