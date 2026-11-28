"""Shared fixtures for the S6-ACAD-030 sample tests."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.auth import AuthContext  # noqa: E402
from src.store import Store, parse_ts  # noqa: E402


def auth(user_id: str = "user-a", **kwargs) -> AuthContext:
    """Trusted auth context for the sample: stands in for the session /
    JWT the production FastAPI dependency would build."""
    return AuthContext(actor_id=user_id, **kwargs)


def load_store() -> Store:
    raw = json.loads((ROOT / "data" / "fixtures.json").read_text(encoding="utf-8"))
    enrollments = []
    for item in raw["enrollments"]:
        item = dict(item)
        item["end_at"] = parse_ts(item["end_at"])
        enrollments.append(item)
    return Store(enrollments)


def ts(text: str) -> datetime:
    return parse_ts(text)


def good_payload(**overrides):
    payload = {
        "rating_overall": 5,
        "rating_content": 4,
        "rating_instructor": 5,
        "rating_organization": 4,
        "comment": "内容充实，讲解清晰，收获很大。",
        "tags": ["内容充实", "讲解清晰"],
        "is_anonymous": False,
        # Optimistic-lock version the caller read (GET returns the
        # current version; PUT must carry it). Submit ignores it.
        "version": 1,
    }
    payload.update(overrides)
    return payload
