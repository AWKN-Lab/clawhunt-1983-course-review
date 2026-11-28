"""Trusted authentication context for S6-ACAD-030 (sample).

Simulation boundary: in this sample the service functions are pure
functions, so the caller hands them an AuthContext object directly.
That object stands in for what production builds from the session /
JWT inside a FastAPI dependency -- it is NOT read from the request
body, and a caller-supplied actor_id string is never trusted on its
own. Production wiring: the FastAPI route depends on the platform
auth dependency (session / JWT), which yields the authenticated
actor_id; the route passes that AuthContext down. If the request
body also carries an actor_id claim, it must equal the context's
actor_id or the request is rejected with 403
ACAD_REVIEW_ACTOR_MISMATCH. No real auth service is connected here.
"""
from __future__ import annotations

from dataclasses import dataclass

from src.guard import ReviewError


@dataclass(frozen=True)
class AuthContext:
    """Who the platform says the caller is.

    actor_id: authenticated user id from the session / JWT.
    authenticated: False means no valid session (anonymous caller).
    source: where the identity came from ("session" or "jwt").
    """

    actor_id: str
    authenticated: bool = True
    source: str = "session"


def resolve_actor_id(auth, claimed_actor_id=None) -> str:
    """Return the trusted actor_id, or raise.

    - auth is None, not an AuthContext, unauthenticated, or has an
      empty actor_id -> 401 ACAD_REVIEW_UNAUTHENTICATED.
    - a caller-supplied claimed_actor_id that differs from the
      context actor -> 403 ACAD_REVIEW_ACTOR_MISMATCH.
    A matching claim is accepted but ignored: the context wins.
    A raw string passed where an AuthContext is expected is rejected
    with 401 -- caller-supplied actor ids are never trusted.
    """
    if (auth is None or not isinstance(auth, AuthContext)
            or not auth.authenticated or not auth.actor_id):
        raise ReviewError(401, "ACAD_REVIEW_UNAUTHENTICATED",
                          "no authenticated actor in context")
    if (claimed_actor_id is not None
            and claimed_actor_id != auth.actor_id):
        raise ReviewError(403, "ACAD_REVIEW_ACTOR_MISMATCH",
                          "claimed actor does not match authenticated actor")
    return auth.actor_id
