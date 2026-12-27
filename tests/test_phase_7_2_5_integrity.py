"""Phase 7.2.5 Dedicated Integrity Test Suite.

Covers:
Finding 1: Mixed Timestamped and Untimestamped Attempts (temporal ambiguity, certainty states, UTC contracts).
Finding 2: Canonical Deduplication Collision Risk (action/selector discrimination, retries in same second, status updates).
Finding 3: History Determinism (stable tie-breakers, input-order invariance).
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import random
import tempfile
import pytest

from qa_agent.core.database import get_run_test_cases, save_run
from qa_agent.core.models import (
    Credentials,
    FunctionalAction,
    InteractionEdge,
    InteractionNode,
    PageSnapshot,
    RunRequest,
    RunResult,
    TestCase,
    TimestampClassification,
    TransitionVerificationResult,
    classify_timestamp,
    parse_iso_utc,
)
from qa_agent.logic.coverage import build_interaction_graph, calculate_coverage_metrics
from qa_agent.logic.transition_verifier import TransitionStatus, TransitionVerifier


@pytest.fixture
def base_url():
    return "http://localhost:3001"


# ===========================================================================
# PART 1: Mixed Timestamped and Untimestamped Attempts (Finding 1)
# ===========================================================================

def test_01_mixed_timestamped_and_untimestamped_exposes_ambiguity():
    """Scenario 1: Coexistence of timestamped and un-timestamped attempts exposes ambiguity."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    # Add a timestamped attempt and an un-timestamped attempt
    edge.record_attempt({"run_id": "r1", "test_id": "t1", "status": "verified", "timestamp": "2026-11-06T10:00:00Z"})
    edge.record_attempt({"run_id": "r2", "test_id": "t2", "status": "failed", "timestamp": ""})

    # Both attempts must be preserved
    assert edge.total_attempts == 2
    assert len(edge.history) == 2
    # Chronology certainty must explicitly indicate temporal ambiguity
    assert edge.chronology_certainty == "ambiguous_mixed"
    # Latest outcome cannot falsely claim verified or failed
    assert edge.latest_outcome == "inconclusive"
    assert edge.status == "inconclusive"
    assert "ambiguity" in edge.evidence.lower()


def test_02_all_legacy_records_preserves_persisted_sequence_without_absolute_claim():
    """Scenario 2: When all records lack timestamps, persisted sequence is preserved as legacy."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    edge.record_attempt({"run_id": "r1", "test_id": "t1", "status": "verified", "sequence_idx": 1})
    edge.record_attempt({"run_id": "r1", "test_id": "t2", "status": "failed", "sequence_idx": 2})

    assert edge.total_attempts == 2
    assert [h["status"] for h in edge.history] == ["verified", "failed"]
    assert edge.chronology_certainty == "legacy_persisted"
    assert edge.latest_outcome == "failed"


def test_03_all_valid_timestamped_records_establishes_chronology():
    """Scenario 3: When all records have valid timestamps, strict UTC chronology is established."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    edge.record_attempt({"run_id": "r1", "test_id": "t1", "status": "failed", "timestamp": "2026-11-06T10:00:00Z"})
    edge.record_attempt({"run_id": "r2", "test_id": "t2", "status": "verified", "timestamp": "2026-11-06T10:05:00Z"})

    assert edge.total_attempts == 2
    assert edge.chronology_certainty == "established"
    assert edge.latest_outcome == "verified"
    assert edge.status == "verified"


def test_04_naive_timestamps_from_verified_utc_contract():
    """Scenario 4: Naive ISO timestamps from UTC generation contract normalize accurately."""
    classification, dt = classify_timestamp("2026-11-06T10:00:00", trusted_utc=True)
    assert classification == TimestampClassification.NAIVE_UTC_CONTRACT
    assert dt == datetime(2026, 11, 6, 10, 0, 0, tzinfo=timezone.utc)

    edge = InteractionEdge(id="e1", source="s1", target="s2")
    # Naive timestamp at 10:00 UTC with verified UTC producer provenance
    edge.record_attempt({"run_id": "r1", "test_id": "t1", "status": "failed", "timestamp": "2026-11-06T10:00:00", "trusted_utc": True})
    # Timezone-aware timestamp at 10:30 UTC
    edge.record_attempt({"run_id": "r2", "test_id": "t2", "status": "verified", "timestamp": "2026-11-06T16:00:00+05:30"})

    assert edge.total_attempts == 2
    assert edge.chronology_certainty == "established"
    assert [h["status"] for h in edge.history] == ["failed", "verified"]
    assert edge.latest_outcome == "verified"


def test_05_malformed_timestamps_mixed_with_valid_exposes_ambiguity():
    """Scenario 5: Malformed timestamps mixed with valid timestamps expose ambiguous_mixed."""
    classification, dt = classify_timestamp("corrupted-date-xyz")
    assert classification == TimestampClassification.MALFORMED
    assert dt is None

    edge = InteractionEdge(id="e1", source="s1", target="s2")
    edge.record_attempt({"run_id": "r1", "test_id": "t1", "status": "verified", "timestamp": "2026-11-06T10:00:00Z"})
    edge.record_attempt({"run_id": "r2", "test_id": "t2", "status": "failed", "timestamp": "corrupted-date-xyz"})

    assert edge.total_attempts == 2
    assert edge.chronology_certainty == "ambiguous_mixed"
    assert edge.latest_outcome == "inconclusive"


def test_06_identical_instants_with_conflicting_statuses_remain_inconclusive():
    """Scenario 6: Multiple attempts at identical instant with conflicting statuses are inconclusive."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    edge.record_attempt({"attempt_id": "att-1", "run_id": "r1", "test_id": "t1", "status": "verified", "timestamp": "2026-11-06T10:00:00Z"})
    edge.record_attempt({"attempt_id": "att-2", "run_id": "r2", "test_id": "t2", "status": "failed", "timestamp": "2026-11-06T10:00:00Z"})

    assert edge.total_attempts == 2
    assert edge.chronology_certainty == "ambiguous_instant"
    assert edge.latest_outcome == "inconclusive"
    assert edge.status == "inconclusive"


def test_07_identical_instants_with_matching_statuses_established():
    """Scenario 7: Multiple attempts at identical instant with matching statuses are established."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    edge.record_attempt({"attempt_id": "att-1", "run_id": "r1", "test_id": "t1", "status": "verified", "timestamp": "2026-11-06T10:00:00Z"})
    edge.record_attempt({"attempt_id": "att-2", "run_id": "r2", "test_id": "t2", "status": "verified", "timestamp": "2026-11-06T10:00:00Z"})

    assert edge.total_attempts == 2
    assert edge.chronology_certainty == "established"
    assert edge.latest_outcome == "verified"


def test_08_persistence_and_recovery_of_ambiguity_metadata():
    """Scenario 8: SQLite round-trip preserves chronology_certainty and ambiguous status."""
    with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tf:
        db_path = tf.name

    try:
        req = RunRequest(url="http://app/#/")
        tc = TestCase(
            id="FUNC-AMBIG-001",
            title="Ambiguity Persistence",
            transition_verifications=[
                TransitionVerificationResult(
                    source_state="http://app/#/A",
                    target_state="http://app/#/B",
                    action_type="click",
                    action_selector="#btn",
                    status="verified",
                    timestamp="2026-11-06T10:00:00Z",
                ),
                TransitionVerificationResult(
                    source_state="http://app/#/A",
                    target_state="http://app/#/B",
                    action_type="click",
                    action_selector="#btn",
                    status="failed",
                    timestamp="",  # Untimestamped
                ),
            ],
        )
        run_res = RunResult(request=req, run_id="run-ambig-725", test_cases=[tc])
        save_run(run_res, db_url=db_path)

        recovered_tcs = get_run_test_cases("run-ambig-725", db_url=db_path)
        assert len(recovered_tcs) == 1

        graph = build_interaction_graph(
            pages=[PageSnapshot(url="http://app/#/A"), PageSnapshot(url="http://app/#/B")],
            test_cases=recovered_tcs,
        )
        edge = list(graph.edges.values())[0]
        assert edge.total_attempts == 2
        assert edge.chronology_certainty == "ambiguous_mixed"
        assert edge.latest_outcome == "inconclusive"

        # Edge serialization round-trip
        edge_dict = edge.to_dict()
        assert edge_dict["chronology_certainty"] == "ambiguous_mixed"
        restored_edge = InteractionEdge.from_dict(edge_dict)
        assert restored_edge.chronology_certainty == "ambiguous_mixed"
    finally:
        Path(db_path).unlink(missing_ok=True)


# ===========================================================================
# PART 2: Canonical Deduplication Collision Risk (Finding 2)
# ===========================================================================

def test_09_same_attempt_id_repeated_during_graph_reconstruction():
    """Scenario 9: Replaying identical attempt_id does not duplicate records."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    record = {"attempt_id": "step_1_att", "run_id": "r1", "test_id": "t1", "status": "verified", "timestamp": "2026-11-06T10:00:00Z"}
    edge.record_attempt(record)
    edge.record_attempt(record)

    assert edge.total_attempts == 1
    assert len(edge.history) == 1


def test_10_same_attempt_id_with_status_update():
    """Scenario 10: Status update to an existing attempt updates in place without appending."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    initial = {"attempt_id": "step_1_att", "run_id": "r1", "test_id": "t1", "status": "failed", "timestamp": "2026-11-06T10:00:00Z"}
    updated = {"attempt_id": "step_1_att", "run_id": "r1", "test_id": "t1", "status": "verified", "timestamp": "2026-11-06T10:00:00Z"}

    edge.record_attempt(initial)
    assert edge.latest_outcome == "failed"

    edge.record_attempt(updated)
    assert edge.total_attempts == 1
    assert len(edge.history) == 1
    assert edge.history[0]["status"] == "verified"
    assert edge.latest_outcome == "verified"
    assert edge.success_rate == 100.0


def test_11_two_different_actions_in_same_run_test_with_identical_timestamps():
    """Scenario 11: Distinct actions at identical timestamp are not collapsed."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    action_1 = {
        "run_id": "r1",
        "test_id": "t1",
        "action": "click",
        "selector": "button#btn1",
        "status": "verified",
        "timestamp": "2026-11-06T10:00:00Z",
    }
    action_2 = {
        "run_id": "r1",
        "test_id": "t1",
        "action": "click",
        "selector": "button#btn2",
        "status": "verified",
        "timestamp": "2026-11-06T10:00:00Z",
    }

    edge.record_attempt(action_1)
    edge.record_attempt(action_2)

    assert edge.total_attempts == 2
    assert len(edge.history) == 2
    selectors = [h["selector"] for h in edge.history]
    assert "button#btn1" in selectors and "button#btn2" in selectors


def test_12_two_legitimate_retries_in_same_second():
    """Scenario 12: Retries sharing the same timestamp second are preserved via retry_count."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    retry_0 = {
        "run_id": "r1",
        "test_id": "t1",
        "step_index": 2,
        "retry_count": 0,
        "action": "click",
        "selector": "#submit",
        "status": "failed",
        "timestamp": "2026-11-06T10:00:00Z",
    }
    retry_1 = {
        "run_id": "r1",
        "test_id": "t1",
        "step_index": 2,
        "retry_count": 1,
        "action": "click",
        "selector": "#submit",
        "status": "verified",
        "timestamp": "2026-11-06T10:00:00Z",
    }

    edge.record_attempt(retry_0)
    edge.record_attempt(retry_1)

    assert edge.total_attempts == 2
    assert [h["retry_count"] for h in edge.history] == [0, 1]


def test_13_different_step_indices_in_same_run_test():
    """Scenario 13: Separate steps in the same test are preserved even with identical actions."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    step_1 = {"run_id": "r1", "test_id": "t1", "step_index": 1, "action": "click", "selector": "#btn", "status": "verified", "timestamp": "2026-11-06T10:00:00Z"}
    step_2 = {"run_id": "r1", "test_id": "t1", "step_index": 2, "action": "click", "selector": "#btn", "status": "verified", "timestamp": "2026-11-06T10:00:00Z"}

    edge.record_attempt(step_1)
    edge.record_attempt(step_2)

    assert edge.total_attempts == 2
    assert [h["step_index"] for h in edge.history] == [1, 2]


def test_14_scoped_attempt_ids_across_different_runs():
    """Scenario 14: Same attempt ID in different runs represents distinct events."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    attempt_run_1 = {"attempt_id": "step_0", "run_id": "run-A", "test_id": "tc-1", "status": "failed", "timestamp": "2026-11-06T10:00:00Z"}
    attempt_run_2 = {"attempt_id": "step_0", "run_id": "run-B", "test_id": "tc-1", "status": "verified", "timestamp": "2026-11-06T10:05:00Z"}

    edge.record_attempt(attempt_run_1)
    edge.record_attempt(attempt_run_2)

    assert edge.total_attempts == 2
    assert [h["run_id"] for h in edge.history] == ["run-A", "run-B"]


def test_15_missing_step_retry_and_timestamps_distinct_actions_preserved():
    """Scenario 15: Legacy records with different selectors are not silently collapsed."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    legacy_1 = {"run_id": "r1", "test_id": "t1", "action": "click", "selector": "#navAccount", "status": "verified"}
    legacy_2 = {"run_id": "r1", "test_id": "t1", "action": "click", "selector": "#navBasket", "status": "verified"}

    edge.record_attempt(legacy_1)
    edge.record_attempt(legacy_2)

    assert edge.total_attempts == 2
    assert [h["selector"] for h in edge.history] == ["#navAccount", "#navBasket"]


# ===========================================================================
# PART 3: History Determinism (Finding 3)
# ===========================================================================

def test_16_deterministic_history_reconstruction_input_order_invariant():
    """Scenario 16: Shuffling input record arrival order produces identical sorted history."""
    records = [
        {"attempt_id": "a1", "run_id": "r1", "test_id": "t1", "step_index": 1, "action": "click", "selector": "#b1", "status": "verified", "timestamp": "2026-11-06T10:00:00Z"},
        {"attempt_id": "a2", "run_id": "r1", "test_id": "t1", "step_index": 2, "action": "click", "selector": "#b2", "status": "failed", "timestamp": "2026-11-06T10:01:00Z"},
        {"attempt_id": "a3", "run_id": "r2", "test_id": "t2", "step_index": 1, "action": "click", "selector": "#b3", "status": "verified", "timestamp": "2026-11-06T10:02:00Z"},
        {"attempt_id": "a4", "run_id": "r2", "test_id": "t2", "step_index": 2, "action": "click", "selector": "#b4", "status": "inconclusive", "timestamp": "2026-11-06T10:03:00Z"},
    ]

    edge_standard = InteractionEdge(id="e1", source="s1", target="s2")
    for r in records:
        edge_standard.record_attempt(r)

    # Shuffle the input order multiple times
    for seed in (42, 123, 999):
        shuffled = list(records)
        random.Random(seed).shuffle(shuffled)

        edge_shuffled = InteractionEdge(id="e1", source="s1", target="s2")
        for r in shuffled:
            edge_shuffled.record_attempt(r)

        # Resulting history must be identical in order and content
        assert [h["attempt_id"] for h in edge_shuffled.history] == [h["attempt_id"] for h in edge_standard.history]
        assert [h["status"] for h in edge_shuffled.history] == [h["status"] for h in edge_standard.history]
        assert edge_shuffled.latest_outcome == edge_standard.latest_outcome
        assert edge_shuffled.success_rate == edge_standard.success_rate


def test_17_deterministic_ordering_for_identical_instants_via_stable_keys():
    """Scenario 17: Identical instants order deterministically via stable keys, not arrival order."""
    r1 = {"attempt_id": "att_B", "run_id": "r2", "test_id": "t2", "status": "verified", "timestamp": "2026-11-06T10:00:00Z"}
    r2 = {"attempt_id": "att_A", "run_id": "r1", "test_id": "t1", "status": "verified", "timestamp": "2026-11-06T10:00:00Z"}

    edge_1 = InteractionEdge(id="e1", source="s1", target="s2")
    edge_1.record_attempt(r1)
    edge_1.record_attempt(r2)

    edge_2 = InteractionEdge(id="e1", source="s1", target="s2")
    edge_2.record_attempt(r2)
    edge_2.record_attempt(r1)

    # Stable keys (run_id, test_id, attempt_id) guarantee edge_1 and edge_2 order identically
    assert [h["attempt_id"] for h in edge_1.history] == [h["attempt_id"] for h in edge_2.history]
    assert [h["run_id"] for h in edge_1.history] == ["r1", "r2"]


def test_18_success_rate_mathematical_accuracy_with_retries_and_updates():
    """Scenario 18: Success rate accurately computes verified attempts over total legitimate attempts."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    # Initial failed attempt
    edge.record_attempt({"attempt_id": "a1", "run_id": "r1", "test_id": "t1", "status": "failed", "timestamp": "2026-11-06T10:00:00Z"})
    assert edge.total_attempts == 1
    assert edge.success_rate == 0.0

    # Retry of that attempt (new attempt ID) succeeds
    edge.record_attempt({"attempt_id": "a1_retry", "run_id": "r1", "test_id": "t1", "status": "verified", "timestamp": "2026-11-06T10:00:05Z"})
    assert edge.total_attempts == 2
    assert edge.successful_attempts == 1
    assert edge.failed_attempts == 1
    assert edge.success_rate == 50.0

    # Status update to a1 (e.g. posthumous verification after log review) updates in place
    edge.record_attempt({"attempt_id": "a1", "run_id": "r1", "test_id": "t1", "status": "verified", "timestamp": "2026-11-06T10:00:00Z"})
    assert edge.total_attempts == 2
    assert edge.successful_attempts == 2
    assert edge.failed_attempts == 0
    assert edge.success_rate == 100.0

