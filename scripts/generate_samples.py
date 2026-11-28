"""Generate sample outputs for S6-ACAD-030.

Runs five scenarios against the fictional fixtures and writes one JSON
file per scenario into data/sample_outputs/.

Run: python3 scripts/generate_samples.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from conftest import auth, good_payload, load_store, ts  # noqa: E402
from src.guard import ReviewError  # noqa: E402
from src.review import submit_review, update_review  # noqa: E402


def record(label, status, body=None, error=None):
    out = {"scenario": label, "http_status": status}
    if body is not None:
        out["body"] = body
    if error is not None:
        out["error"] = {"status": error.status, "code": error.code,
                        "message": error.message}
    return out


def main() -> int:
    out_dir = ROOT / "data" / "sample_outputs"
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Happy path: completed owner submits inside the window.
    store = load_store()
    status, body = submit_review(store, "E-001", auth("user-a"),
                                 ts("2026-11-05T10:00:00Z"), good_payload())
    (out_dir / "01-happy-path.json").write_text(
        json.dumps(record("happy-path submit", status, body)
                   | {"events": store.events,
                      "summary": store.summary},
                   ensure_ascii=False, indent=2), encoding="utf-8")

    # 2. Sensitive word: status pending, excluded from summary.
    store = load_store()
    status, body = submit_review(
        store, "E-001", auth("user-a"), ts("2026-11-05T10:00:00Z"),
        good_payload(comment="这课是诈骗，千万别来。"))
    (out_dir / "02-sensitive-pending.json").write_text(
        json.dumps(record("sensitive-word submit", status, body)
                   | {"events": store.events,
                      "summary": store.summary},
                   ensure_ascii=False, indent=2), encoding="utf-8")

    # 3. Day 15 after course end: 409 ACAD_REVIEW_WINDOW_CLOSED.
    store = load_store()
    try:
        submit_review(store, "E-004", auth("user-a"),
                      ts("2026-10-30T10:00:00Z"), good_payload())
        result = record("day-15 submit", 201)
    except ReviewError as exc:
        result = record("day-15 submit", exc.status, error=exc)
    (out_dir / "03-day15-window-closed.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    # 4. PUT 25h after submission: 409.
    store = load_store()
    submit_review(store, "E-005", auth("user-a"), ts("2026-11-02T10:00:00Z"),
                  good_payload())
    try:
        status, body = update_review(store, "E-005", auth("user-a"),
                                     ts("2026-11-03T11:00:00Z"),
                                     good_payload())
        result = record("put-25h", status, body)
    except ReviewError as exc:
        result = record("put-25h", exc.status, error=exc)
    (out_dir / "04-put-25h-rejected.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    # 5. Duplicate POST: 409 ACAD_REVIEW_ALREADY_EXISTS.
    store = load_store()
    submit_review(store, "E-001", auth("user-a"), ts("2026-11-05T10:00:00Z"),
                  good_payload())
    try:
        status, body = submit_review(store, "E-001", auth("user-a"),
                                     ts("2026-11-05T11:00:00Z"),
                                     good_payload())
        result = record("duplicate post", status, body)
    except ReviewError as exc:
        result = record("duplicate post", exc.status, error=exc)
    (out_dir / "05-duplicate-post.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    print("generated 5 sample outputs in data/sample_outputs/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
