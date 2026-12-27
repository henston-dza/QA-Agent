"""Phase 7.2.5.1 Final Targeted Integrity Test Suite.

Covers:
Finding 1: Legacy Sequence Certainty
- Preservation of persisted sequence order within single legacy runs (legacy_persisted).
- Rejection of lexicographical run_id sorting across legacy runs (ambiguous_cross_run / inconclusive).
- Rejection of malformed-only timestamp chronology (all_malformed / inconclusive).
- Non-interference of structural keys on legacy arrival sequence.

Finding 2: Repeated Identical Action Deduplication
- Multiple identical actions (e.g. toggle button in steps 1 and 2) preserved as distinct attempts.
- Legitimate retries preserved distinctly via retry_count and scoped attempt_id.
- Graph reconstruction idempotency (repeated reconstruction does not inflate attempts).
- Preservation of unidentifiable bare legacy attempts without synthetic collapsing.

Finding 3: Serialization and Recovery Contracts
- TransitionVerificationResult attempt_id, step_index, retry_count, run_id serialization.
- SQLite persistence round-trip and graph reconstruction preservation.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
import random
import tempfile
import pytest

from qa_agent.core.database import get_run_test_cases, save_run
from qa_agent.core.models import (
    FunctionalAction,
    InteractionEdge,
    InteractionNode,
    RunRequest,
    RunResult,
    TestCase,
    TimestampClassification,
    TransitionVerificationResult,
    classify_timestamp,
)
from qa_agent.logic.coverage import build_interaction_graph


# ===========================================================================
# FINDING 1: Legacy Sequence Certainty
# ===========================================================================

def test_01_single_run_legacy_records_preserve_persisted_arrival_order():
    """Within a single legacy run, arrival/persisted order is preserved as legacy_persisted."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    # Step 1 was verified, Step 2 failed
    edge.record_attempt({"run_id": "legacy_run_1", "test_id": "tc_z", "step_index": 1, "status": "verified", "sequence_idx": 1})
    edge.record_attempt({"run_id": "legacy_run_1", "test_id": "tc_a", "step_index": 2, "status": "failed", "sequence_idx": 2})

    assert edge.total_attempts == 2
    assert edge.chronology_certainty == "legacy_persisted"
    # Even though tc_a < tc_z alphabetically, persisted arrival order must be preserved
    assert [h["status"] for h in edge.history] == ["verified", "failed"]
    assert edge.latest_outcome == "failed"
    assert edge.status == "failed"


def test_02_multiple_legacy_runs_without_timestamps_are_ambiguous_cross_run():
    """Multiple legacy runs without timestamps must not sort by run_id lexicographically."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    # Run B arrived first, Run A arrived second
    edge.record_attempt({"run_id": "run_B", "test_id": "tc_1", "status": "verified"})
    edge.record_attempt({"run_id": "run_A", "test_id": "tc_1", "status": "failed"})

    assert edge.total_attempts == 2
    # Cannot infer whether run_A or run_B ran first
    assert edge.chronology_certainty == "ambiguous_cross_run"
    assert edge.latest_outcome == "inconclusive"
    assert edge.status == "inconclusive"
    assert "cross-run temporal ambiguity" in edge.evidence.lower()


def test_03_all_malformed_timestamps_expose_all_malformed_certainty():
    """When all timestamps are unparseable malformed strings, chronology certainty is all_malformed."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    edge.record_attempt({"run_id": "r1", "test_id": "t1", "timestamp": "corrupted_timestamp_1", "status": "verified"})
    edge.record_attempt({"run_id": "r1", "test_id": "t2", "timestamp": "invalid_date_format_2", "status": "failed"})

    assert edge.total_attempts == 2
    assert edge.chronology_certainty == "all_malformed"
    assert edge.latest_outcome == "inconclusive"
    assert edge.status == "inconclusive"
    assert "malformed" in edge.evidence.lower()


def test_04_structural_keys_do_not_reorder_single_run_legacy_attempts():
    """Structural keys (test_id, action, selector) do not override legacy sequence."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    # Three legacy attempts in run_1 with persisted sequence indices
    edge.record_attempt({"run_id": "run_1", "test_id": "zebra_test", "action": "click", "selector": "#z", "status": "verified", "sequence_idx": 1})
    edge.record_attempt({"run_id": "run_1", "test_id": "alpha_test", "action": "click", "selector": "#a", "status": "failed", "sequence_idx": 2})
    edge.record_attempt({"run_id": "run_1", "test_id": "beta_test", "action": "click", "selector": "#b", "status": "verified", "sequence_idx": 3})

    assert edge.total_attempts == 3
    assert edge.chronology_certainty == "legacy_persisted"
    assert [h["test_id"] for h in edge.history] == ["zebra_test", "alpha_test", "beta_test"]
    assert edge.latest_outcome == "verified"


# ===========================================================================
# FINDING 2: Repeated Identical Action Deduplication
# ===========================================================================

def test_05_repeated_identical_action_in_same_test_preserved():
    """Executing the exact same action in steps 1 and 2 of the same test preserves both attempts."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    # Step 1: click toggle button
    edge.record_attempt({
        "attempt_id": "run1_test1_step_1",
        "run_id": "run1",
        "test_id": "test1",
        "step_index": 1,
        "action": "click",
        "selector": "button#toggle",
        "status": "verified",
        "timestamp": "2026-11-06T10:00:00Z",
    })

    # Step 2: click same toggle button in same test
    edge.record_attempt({
        "attempt_id": "run1_test1_step_2",
        "run_id": "run1",
        "test_id": "test1",
        "step_index": 2,
        "action": "click",
        "selector": "button#toggle",
        "status": "verified",
        "timestamp": "2026-11-06T10:00:00Z",
    })

    assert edge.total_attempts == 2
    assert len(edge.history) == 2
    assert [h["step_index"] for h in edge.history] == [1, 2]
    assert [h["attempt_id"] for h in edge.history] == ["run1_test1_step_1", "run1_test1_step_2"]


def test_06_repeated_identical_action_without_timestamps_preserved():
    """Identical actions in different steps without timestamps are preserved."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    edge.record_attempt({
        "run_id": "run1",
        "test_id": "test1",
        "step_index": 1,
        "action": "click",
        "selector": "button#toggle",
        "status": "verified",
        "sequence_idx": 1,
    })
    edge.record_attempt({
        "run_id": "run1",
        "test_id": "test1",
        "step_index": 2,
        "action": "click",
        "selector": "button#toggle",
        "status": "failed",
        "sequence_idx": 2,
    })

    assert edge.total_attempts == 2
    assert [h["step_index"] for h in edge.history] == [1, 2]
    assert edge.latest_outcome == "failed"


def test_07_test_retries_remain_distinct_attempts():
    """Retrying the same step of a test creates distinct attempts via retry_count."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    # Initial attempt (retry 0)
    edge.record_attempt({
        "attempt_id": "run1_test1_step_1",
        "run_id": "run1",
        "test_id": "test1",
        "step_index": 1,
        "retry_count": 0,
        "action": "click",
        "selector": "button#submit",
        "status": "failed",
        "timestamp": "2026-11-06T10:00:00Z",
    })

    # Retry attempt (retry 1)
    edge.record_attempt({
        "attempt_id": "run1_test1_retry_1_step_1",
        "run_id": "run1",
        "test_id": "test1",
        "step_index": 1,
        "retry_count": 1,
        "action": "click",
        "selector": "button#submit",
        "status": "verified",
        "timestamp": "2026-11-06T10:00:05Z",
    })

    assert edge.total_attempts == 2
    assert [h["retry_count"] for h in edge.history] == [0, 1]
    assert edge.latest_outcome == "verified"
    assert edge.success_rate == 50.0


def test_08_reconstructing_graph_multiple_times_is_idempotent():
    """Reconstructing the interaction graph repeatedly from test cases does not duplicate attempts."""
    tc = TestCase(
        id="tc_login",
        title="Login flow",
        run_id="run_100",
        transition_verifications=[
            TransitionVerificationResult(
                source_state="state_login",
                target_state="state_home",
                action_type="click",
                action_selector="button#login",
                status="verified",
                step_index=1,
                attempt_id="run_100_tc_login_step_1",
                retry_count=0,
                run_id="run_100",
                timestamp="2026-11-06T10:00:00Z",
            ),
            TransitionVerificationResult(
                source_state="state_home",
                target_state="state_profile",
                action_type="click",
                action_selector="a#profile",
                status="verified",
                step_index=2,
                attempt_id="run_100_tc_login_step_2",
                retry_count=0,
                run_id="run_100",
                timestamp="2026-11-06T10:00:05Z",
            ),
        ],
    )

    # First reconstruction
    graph_1 = build_interaction_graph([], [tc], base_url="http://localhost:3001")
    edge_id = "state_login->state_home:click:button#login"
    assert edge_id in graph_1.edges
    assert graph_1.edges[edge_id].total_attempts == 1

    # Second reconstruction with same test cases
    graph_2 = build_interaction_graph([], [tc], base_url="http://localhost:3001")
    assert graph_2.edges[edge_id].total_attempts == 1

    # Recording into the existing edge again doesn't duplicate
    graph_1.edges[edge_id].record_attempt({
        "attempt_id": "run_100_tc_login_step_1",
        "run_id": "run_100",
        "test_id": "tc_login",
        "step_index": 1,
        "action": "click",
        "selector": "button#login",
        "status": "verified",
        "timestamp": "2026-11-06T10:00:00Z",
    })
    assert graph_1.edges[edge_id].total_attempts == 1


def test_09_bare_legacy_records_without_metadata_preserved_without_collapsing():
    """Legacy records with no attempt ID, timestamp, step index, or retry count are preserved."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    edge.record_attempt({"status": "verified"})
    edge.record_attempt({"status": "failed"})
    edge.record_attempt({"status": "inconclusive"})

    assert edge.total_attempts == 3
    assert len(edge.history) == 3
    assert [h["status"] for h in edge.history] == ["verified", "failed", "inconclusive"]
    assert edge.chronology_certainty == "ambiguous_legacy"
    assert edge.latest_outcome == "inconclusive"


# ===========================================================================
# FINDING 3: Serialization & Persistence Integrity
# ===========================================================================

def test_10_transition_verification_result_serialization_round_trip():
    """TransitionVerificationResult to_dict and from_dict preserve attempt_id, retry_count, and run_id."""
    tv = TransitionVerificationResult(
        source_state="s_src",
        target_state="s_tgt",
        action_type="click",
        action_selector="#btn",
        status="verified",
        confidence=0.95,
        expected_postconditions=["auth_status:authenticated"],
        observed_postconditions=["auth_status:authenticated"],
        evidence=["Token present"],
        reason="",
        step_index=3,
        transition_id="runA_tc1_step_3",
        attempt_id="runA_tc1_step_3",
        retry_count=1,
        run_id="runA",
        timestamp="2026-11-06T11:00:00Z",
    )

    data = tv.to_dict()
    assert data["attempt_id"] == "runA_tc1_step_3"
    assert data["retry_count"] == 1
    assert data["run_id"] == "runA"
    assert data["step_index"] == 3

    restored = TransitionVerificationResult.from_dict(data)
    assert restored.source_state == "s_src"
    assert restored.target_state == "s_tgt"
    assert restored.attempt_id == "runA_tc1_step_3"
    assert restored.transition_id == "runA_tc1_step_3"
    assert restored.retry_count == 1
    assert restored.run_id == "runA"
    assert restored.step_index == 3
    assert restored.timestamp == "2026-11-06T11:00:00Z"


def test_11_sqlite_persistence_round_trip_preserves_test_and_transition_metadata():
    """SQLite round-trip preserves TestCase run_id and TransitionVerificationResult metadata."""
    with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tf:
        db_path = tf.name

    db_url = f"sqlite:///{db_path}"
    run_id = "run_integrity_7251"

    tv = TransitionVerificationResult(
        source_state="state_A",
        target_state="state_B",
        action_type="click",
        action_selector="#nav",
        status="verified",
        confidence=1.0,
        step_index=0,
        transition_id=f"{run_id}_tc_main_step_0",
        attempt_id=f"{run_id}_tc_main_step_0",
        retry_count=0,
        run_id=run_id,
        timestamp="2026-11-06T12:00:00Z",
    )

    tc = TestCase(
        id="tc_main",
        title="Main Navigation",
        run_id=run_id,
        transition_verifications=[tv],
    )

    req = RunRequest(url="http://localhost:3001", application_name="Juice Shop")
    res = RunResult(
        request=req,
        run_id=run_id,
        status="completed",
        test_cases=[tc],
    )

    save_run(res, db_url=db_url)
    loaded_tcs = get_run_test_cases(run_id, db_url=db_url)

    assert len(loaded_tcs) == 1
    loaded_tc = loaded_tcs[0]
    assert loaded_tc.id == "tc_main"
    assert loaded_tc.run_id == run_id
    assert len(loaded_tc.transition_verifications) == 1

    loaded_tv = loaded_tc.transition_verifications[0]
    assert loaded_tv.attempt_id == f"{run_id}_tc_main_step_0"
    assert loaded_tv.step_index == 0
    assert loaded_tv.run_id == run_id
    assert loaded_tv.status == "verified"


def test_12_mixed_malformed_and_missing_timestamps_remain_inconclusive():
    """Attempts with mixed malformed and missing timestamps do not invent chronological certainty."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    edge.record_attempt({"run_id": "r1", "test_id": "t1", "status": "verified", "timestamp": "invalid_date_abc"})
    edge.record_attempt({"run_id": "r1", "test_id": "t2", "status": "failed", "timestamp": ""})

    assert edge.total_attempts == 2
    # None of the records have valid timestamps; one is malformed and one missing, lacking sequence_idx
    assert edge.latest_outcome == "inconclusive"
    assert edge.chronology_certainty == "ambiguous_legacy"


def test_13_repeated_identical_actions_across_different_tests():
    """Identical actions across different tests in the same run remain distinct attempts."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    # Test 1 clicks toggle button in step 0
    edge.record_attempt({
        "attempt_id": "r1_tc1_step_0",
        "run_id": "r1",
        "test_id": "tc1",
        "step_index": 0,
        "action": "click",
        "selector": "button#toggle",
        "status": "verified",
        "timestamp": "2026-11-06T10:00:00Z",
    })

    # Test 2 clicks same toggle button in step 0
    edge.record_attempt({
        "attempt_id": "r1_tc2_step_0",
        "run_id": "r1",
        "test_id": "tc2",
        "step_index": 0,
        "action": "click",
        "selector": "button#toggle",
        "status": "failed",
        "timestamp": "2026-11-06T10:05:00Z",
    })

    assert edge.total_attempts == 2
    assert [h["test_id"] for h in edge.history] == ["tc1", "tc2"]
    assert edge.latest_outcome == "failed"
    assert edge.chronology_certainty == "established"


def test_14_status_update_in_place_with_matching_attempt_id():
    """An execution attempt updated in place matches on scoped attempt_id and does not create a duplicate."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    # Initial execution failed
    edge.record_attempt({
        "attempt_id": "r1_tc1_step_1",
        "run_id": "r1",
        "test_id": "tc1",
        "step_index": 1,
        "action": "click",
        "selector": "button#submit",
        "status": "failed",
        "timestamp": "2026-11-06T10:00:00Z",
    })
    assert edge.total_attempts == 1
    assert edge.latest_outcome == "failed"

    # Status updated to verified
    edge.record_attempt({
        "attempt_id": "r1_tc1_step_1",
        "run_id": "r1",
        "test_id": "tc1",
        "step_index": 1,
        "action": "click",
        "selector": "button#submit",
        "status": "verified",
        "timestamp": "2026-11-06T10:00:00Z",
    })
    assert edge.total_attempts == 1
    assert edge.latest_outcome == "verified"
    assert edge.history[0]["status"] == "verified"

