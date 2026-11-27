"""Contract tests beyond the public smoke tests.

These pin the behaviour promised by the README contract and invariants:
explicit reviewers, deadlines, default revocation on expiry, audit trail,
single review per grant, disjoint confirmed/revoked coverage, and batch
independence.
"""

from datetime import datetime, timedelta

import pytest

from engine.rev.cycle import (
    CONFIRM,
    REVOKE,
    assign_reviewer,
    build_cycle,
    check_disjoint,
    cycle_batch,
    decide,
    finalize,
    is_expired,
    record_decision,
)

NOW = datetime(2026, 1, 15, 9, 0, 0)
POLICY = {"id": "c1", "window_days": 7, "reviewers": ["alice", "bob"]}


def make_grant(gid, user="u1", permission="read", reviewer=None):
    grant = {"id": gid, "user": user, "permission": permission}
    if reviewer is not None:
        grant["reviewer"] = reviewer
    return grant


def test_build_cycle_without_reviewers_rejects():
    with pytest.raises(ValueError):
        build_cycle([make_grant("g1")], {"id": "c", "reviewers": []}, NOW)


def test_preferred_reviewer_is_used_when_listed():
    grant = make_grant("g1", reviewer="bob")
    assert assign_reviewer(grant, ["alice", "bob"]) == "bob"


def test_deadline_is_reached_exactly_at_window_end():
    cycle = build_cycle(
        [make_grant("g1")], dict(POLICY, window_days=0), NOW
    )
    assert is_expired(cycle, NOW) is True
    assert is_expired(cycle, NOW - timedelta(seconds=1)) is False


def test_undecided_grant_stays_pending_before_deadline():
    cycle = build_cycle([make_grant("g1")], POLICY, NOW)
    result = finalize(cycle, NOW + timedelta(days=6))
    assert result["pending"] == ["g1"]
    assert result["confirmed"] == []
    assert result["revoked"] == []
    assert result["expired"] is False


def test_expired_cycle_covers_every_grant_disjointly():
    grants = [
        make_grant("g1"),
        make_grant("g2", permission="write"),
        make_grant("g3", permission="admin"),
    ]
    cycle = build_cycle(grants, dict(POLICY, window_days=1), NOW)
    record_decision(cycle, grants[0], CONFIRM, "alice", NOW)
    record_decision(cycle, grants[1], REVOKE, "alice", NOW)

    result = finalize(cycle, NOW + timedelta(days=2))

    assert result["confirmed"] == ["g1"]
    assert sorted(result["revoked"]) == ["g2", "g3"]
    assert result["pending"] == []
    assert check_disjoint(result) is True
    covered = set(result["confirmed"]) | set(result["revoked"])
    assert covered == {"g1", "g2", "g3"}


def test_explicit_confirm_survives_expiry_and_stays_disjoint():
    cycle = build_cycle(
        [make_grant("g1"), make_grant("g2")],
        dict(POLICY, window_days=1),
        NOW,
    )
    record_decision(cycle, make_grant("g1"), CONFIRM, "alice", NOW)

    result = finalize(cycle, NOW + timedelta(days=10))

    assert result["confirmed"] == ["g1"]
    assert result["revoked"] == ["g2"]
    assert check_disjoint(result) is True


def test_trail_keeps_every_recorded_decision_in_grant_order():
    grants = [make_grant("g1"), make_grant("g2", permission="write")]
    cycle = build_cycle(grants, POLICY, NOW)
    first = record_decision(cycle, grants[0], CONFIRM, "alice", NOW)
    second = record_decision(cycle, grants[1], REVOKE, "alice", NOW)

    result = finalize(cycle, NOW)

    assert result["trail"] == [first, second]
    for record in result["trail"]:
        assert record["at"] == NOW.isoformat()
        assert record["decision"] in (CONFIRM, REVOKE)
        assert record["reviewer"]


def test_record_decision_rejects_second_review_of_same_grant():
    cycle = build_cycle([make_grant("g1")], POLICY, NOW)
    record_decision(cycle, make_grant("g1"), CONFIRM, "alice", NOW)

    with pytest.raises(ValueError):
        record_decision(cycle, make_grant("g1"), REVOKE, "alice", NOW)

    # The first conclusion is untouched and remains the audit trail.
    result = finalize(cycle, NOW)
    assert result["confirmed"] == ["g1"]
    assert result["trail"][0]["decision"] == CONFIRM


def test_record_decision_rejects_wrong_reviewer():
    cycle = build_cycle([make_grant("g1")], POLICY, NOW)
    with pytest.raises(ValueError):
        record_decision(cycle, make_grant("g1"), CONFIRM, "bob", NOW)
    assert cycle["decisions"] == {}


def test_record_decision_rejects_unknown_grant():
    cycle = build_cycle([make_grant("g1")], POLICY, NOW)
    with pytest.raises(ValueError):
        record_decision(cycle, make_grant("g-other"), CONFIRM, "alice", NOW)


def test_decide_still_validates_inputs():
    with pytest.raises(ValueError):
        decide(make_grant("g1"), "maybe", "alice", NOW)
    with pytest.raises(ValueError):
        decide(make_grant("g1"), CONFIRM, "  ", NOW)


def test_batch_does_not_leak_decisions_between_cycles():
    first = build_cycle(
        [make_grant("g1", user="u1")], dict(POLICY, id="c1"), NOW
    )
    second = build_cycle(
        [make_grant("g1", user="u2", permission="write")],
        dict(POLICY, id="c2"),
        NOW,
    )
    third = build_cycle(
        [make_grant("g1", user="u3", permission="admin")],
        dict(POLICY, id="c3", window_days=0),
        NOW,
    )
    record_decision(first, make_grant("g1", user="u1"), REVOKE, "alice", NOW)
    record_decision(third, make_grant("g1", user="u3"), CONFIRM, "alice", NOW)

    batch = cycle_batch([first, second, third], NOW)

    assert batch["cycles"]["c1"]["revoked"] == ["g1"]
    assert batch["cycles"]["c1"]["confirmed"] == []
    assert batch["cycles"]["c2"]["confirmed"] == []
    assert batch["cycles"]["c2"]["pending"] == ["g1"]
    # c3 expires at NOW: its own confirm survives and nothing leaked in.
    assert batch["cycles"]["c3"]["confirmed"] == ["g1"]
    assert batch["cycles"]["c3"]["revoked"] == []


def test_batch_input_cycles_are_not_mutated():
    first = build_cycle(
        [make_grant("g1")], dict(POLICY, id="c1"), NOW
    )
    second = build_cycle(
        [make_grant("g1", user="u2")], dict(POLICY, id="c2"), NOW
    )
    snapshot = {cid: dict(cyc["decisions"]) for cid, cyc in
                (("c1", first), ("c2", second))}

    cycle_batch([first, second], NOW)

    assert first["decisions"] == snapshot["c1"]
    assert second["decisions"] == snapshot["c2"]
