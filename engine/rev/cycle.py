"""Quarterly access review cycle engine.

A cycle groups the grants that are up for review, the reviewer chosen for
each grant, the decisions recorded for those grants, and the deadline after
which undecided grants fall back to revocation.
"""

from __future__ import annotations

from datetime import timedelta

CONFIRM = "confirm"
REVOKE = "revoke"
VALID_DECISIONS = (CONFIRM, REVOKE)


def build_cycle(grants, policy, now) -> dict:
    """Build a review cycle for grants under policy at the given time.

    Every grant receives an explicit reviewer taken from the policy
    reviewer list.  The cycle keeps its deadline so that expiry can be
    evaluated later without consulting the policy again.
    """
    policy = dict(policy or {})
    reviewers = list(policy.get("reviewers") or [])
    window_days = policy.get("window_days", 7)
    kept = [dict(grant) for grant in grants]
    assignments = {}
    for grant in kept:
        # Raises when no reviewer can be made responsible for the grant:
        # a cycle must never carry an unassigned permission.
        assignments[grant["id"]] = assign_reviewer(grant, reviewers)
    return {
        "id": policy.get("id", "cycle"),
        "grants": kept,
        "reviewers": reviewers,
        "window_days": window_days,
        "deadline": now + timedelta(days=window_days),
        "assignments": assignments,
        "decisions": {},
        "status": "open",
    }


def assign_reviewer(grant, reviewers) -> str:
    """Return the reviewer responsible for one grant.

    A grant may carry a preferred reviewer; otherwise the first reviewer
    from the cycle list is used.  A grant without any possible reviewer is
    a configuration error, never a silent empty assignment.
    """
    preferred = grant.get("reviewer")
    if preferred:
        return preferred
    if reviewers:
        return reviewers[0]
    raise ValueError(
        f"grant {grant.get('id')} cannot be assigned: no reviewer available"
    )


def decide(grant, decision, reviewer, now) -> dict:
    """Build one review decision audit record.

    This only validates and shapes the record; use :func:`record_decision`
    to attach it to a cycle, which enforces single-review and reviewer
    ownership rules.
    """
    if decision not in VALID_DECISIONS:
        raise ValueError(f"unknown decision: {decision}")
    if not reviewer or not str(reviewer).strip():
        raise ValueError("a decision needs a reviewer")
    return {
        "grant_id": grant["id"],
        "decision": decision,
        "reviewer": reviewer,
        "at": now.isoformat(),
    }


def record_decision(cycle, grant, decision, reviewer, now) -> dict:
    """Record a review decision on a grant inside a cycle.

    Enforces the review contract on top of :func:`decide`:

    * the grant must belong to the cycle;
    * the reviewer must be the reviewer assigned to that grant;
    * a grant can only be reviewed once -- a second decision on the same
      grant is rejected instead of overwriting the first one.

    The audit record is stored on the cycle and returned.
    """
    gid = grant["id"]
    grant_ids = {item["id"] for item in cycle.get("grants", [])}
    if gid not in grant_ids:
        raise ValueError(f"grant {gid} is not part of cycle {cycle.get('id')}")

    assigned = (cycle.get("assignments") or {}).get(gid)
    if not assigned:
        raise ValueError(f"grant {gid} has no reviewer")
    if reviewer != assigned:
        raise ValueError(
            f"grant {gid} is assigned to {assigned}, not {reviewer}"
        )

    decisions = cycle.setdefault("decisions", {})
    if gid in decisions:
        raise ValueError(f"grant {gid} has already been reviewed")

    record = decide(grant, decision, reviewer, now)
    decisions[gid] = record
    return record


def is_expired(cycle, now) -> bool:
    """Return whether the cycle deadline has been reached at now."""
    deadline = cycle.get("deadline")
    if deadline is None:
        return False
    return now >= deadline


def finalize(cycle, now) -> dict:
    """Split grants into confirmed, revoked and pending at now.

    Explicit decisions are honoured on both sides of the deadline:
    confirmed grants stay confirmed and revoked grants stay revoked.
    Grants without a decision remain pending while the cycle is still
    open; once the deadline is reached they default to revocation, so an
    expired cycle leaves nothing pending and the confirmed and revoked
    sets are disjoint and cover every grant.
    """
    grants = cycle.get("grants", [])
    decisions = cycle.get("decisions") or {}
    expired = is_expired(cycle, now)
    confirmed = []
    revoked = []
    pending = []
    trail = []
    for grant in grants:
        gid = grant["id"]
        record = decisions.get(gid)
        if record is not None:
            trail.append(record)
            if record.get("decision") == CONFIRM:
                confirmed.append(gid)
            else:
                revoked.append(gid)
        elif expired:
            # Deadline passed with no decision: default revocation.
            revoked.append(gid)
        else:
            pending.append(gid)
    return {
        "cycle_id": cycle.get("id"),
        "confirmed": confirmed,
        "revoked": revoked,
        "pending": pending,
        "expired": expired,
        "trail": trail,
    }


def check_disjoint(result) -> bool:
    """Return True when no grant is both confirmed and revoked."""
    confirmed = set(result.get("confirmed", ()))
    revoked = set(result.get("revoked", ()))
    return not (confirmed & revoked)


def validate_cycle(cycle) -> list[str]:
    """Return the list of structural problems found in a cycle."""
    problems = []
    grants = cycle.get("grants", [])
    assignments = cycle.get("assignments") or {}
    seen = set()
    for grant in grants:
        gid = grant.get("id")
        if not assignments.get(gid):
            problems.append(f"grant {gid} has no reviewer")
        key = (grant.get("user"), grant.get("permission"))
        if key in seen:
            problems.append(
                f"duplicate permission {key[1]} for user {key[0]}"
            )
        seen.add(key)
    return problems


def cycle_batch(cycles, now) -> dict:
    """Finalize several cycles independently and key results by cycle id.

    Each cycle is finalized from its own decisions only; decisions never
    leak from one batch member to another.
    """
    results = {}
    for cycle in cycles:
        results[cycle.get("id")] = finalize(cycle, now)
    return {"cycles": results}
