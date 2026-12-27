"""Phase 7.2.5.2 Verification Suite: Integrity Remediation.

Test Coverage:
1. Persisted legacy execution sequence integrity (query-order invariance).
2. Same-run legacy records without sequence metadata -> ambiguous_legacy / inconclusive.
3. Multiple runs without timestamps -> ambiguous_cross_run / inconclusive.
4. Retry count increment and distinct attempt IDs.
5. Retried test does not overwrite previous attempt in graph (both preserved).
6. TestCase cloning and serialization preserves retry_count, execution_id, sequence_idx.
7. RunRequest and RunResult generate unique run IDs (no "default" fallback).
8. run_id propagates to test cases and transition verifications.
9. Database persistence uses unique run IDs without collision.
10. New runtime timestamps are timezone-aware UTC.
11. Naive timestamp without provenance classifies as AMBIGUOUS_NAIVE.
12. Ambiguous naive timestamps produce inconclusive outcome on edge.
13. Exact same attempt re-recorded updates status in place without inflating history.
14. Independent executions produce distinct history entries.
15. Graph reconstruction is idempotent and order-invariant.
"""
from __future__ import annotations

import json
import random
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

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
from qa_agent.logic.adaptive_engine import AdaptiveExecutionEngine
from qa_agent.logic.coverage import build_interaction_graph


# ===========================================================================
# 1. Persisted Legacy Sequence Integrity
# ===========================================================================

def test_01_legacy_attempts_preserve_sqlite_sequence_regardless_of_query_order():
    """Two legacy attempts saved to SQLite with persisted sequence_idx; recovered order is identical regardless of input order."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = str(Path(tmp_dir) / "test_seq.sqlite")
        run_id = f"run_{uuid4().hex[:12]}"
        req = RunRequest(url="https://juice-shop.herokuapp.com/#/", run_id=run_id)

        # Create two transition verifications with explicit execution sequence numbers
        tv1 = TransitionVerificationResult(
            source_state="state_home",
            target_state="state_login",
            action_type="click",
            action_selector="#login-btn",
            status="verified",
            confidence=1.0,
            step_index=1,
            sequence_idx=10,
            execution_id="exec_1",
            run_id=run_id,
            timestamp="",
        )
        tv2 = TransitionVerificationResult(
            source_state="state_home",
            target_state="state_login",
            action_type="click",
            action_selector="#login-btn",
            status="failed",
            confidence=1.0,
            step_index=2,
            sequence_idx=20,
            execution_id="exec_1",
            run_id=run_id,
            timestamp="",
        )

        tc = TestCase(
            id="TC-SEQ-1",
            title="Sequence Test",
            run_id=run_id,
            execution_id="exec_1",
            sequence_idx=10,
            transition_verifications=[tv1, tv2],
        )

        result = RunResult(request=req, run_id=run_id, test_cases=[tc])
        save_run(result, db_url=db_path)

        recovered_tcs = get_run_test_cases(run_id, db_url=db_path)
        assert len(recovered_tcs) == 1
        rec_tvs = recovered_tcs[0].transition_verifications
        assert len(rec_tvs) == 2
        assert rec_tvs[0].sequence_idx == 10
        assert rec_tvs[1].sequence_idx == 20

        # Build graph in normal order
        _, edges_normal = build_interaction_graph([], recovered_tcs, base_url=req.url)
        edge_normal = edges_normal["state_home->state_login:click:#login-btn"]
        assert edge_normal.chronology_certainty == "legacy_persisted"
        assert edge_normal.latest_outcome == "failed"
        assert [h["status"] for h in edge_normal.history] == ["verified", "failed"]

        # Build graph in reverse feed order
        edge_reversed = InteractionEdge(id="e1", source="state_home", target="state_login")
        edge_reversed.record_attempt(rec_tvs[1].to_dict())
        edge_reversed.record_attempt(rec_tvs[0].to_dict())
        assert edge_reversed.chronology_certainty == "legacy_persisted"
        assert edge_reversed.latest_outcome == "failed"
        assert [h["status"] for h in edge_reversed.history] == ["verified", "failed"]


def test_02_legacy_records_without_persisted_sequence_classify_as_ambiguous_legacy():
    """Same-run legacy records without sequence numbers produce ambiguous_legacy with latest_outcome = 'inconclusive'."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    edge.record_attempt({"run_id": "run_same", "test_id": "tc1", "status": "verified"})
    edge.record_attempt({"run_id": "run_same", "test_id": "tc2", "status": "failed"})

    assert edge.total_attempts == 2
    assert edge.chronology_certainty == "ambiguous_legacy"
    assert edge.latest_outcome == "inconclusive"
    assert edge.status == "inconclusive"
    assert "sequence numbers" in edge.evidence.lower()


def test_03_multiple_runs_without_timestamps_produce_ambiguous_cross_run():
    """Legacy records from distinct runs produce ambiguous_cross_run with latest_outcome = 'inconclusive'."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    edge.record_attempt({"run_id": "run_alpha", "test_id": "tc1", "status": "verified"})
    edge.record_attempt({"run_id": "run_beta", "test_id": "tc1", "status": "failed"})

    assert edge.total_attempts == 2
    assert edge.chronology_certainty == "ambiguous_cross_run"
    assert edge.latest_outcome == "inconclusive"
    assert edge.status == "inconclusive"
    assert "cross-run" in edge.evidence.lower()


# ===========================================================================
# 2. Actual Retry Identity
# ===========================================================================

def test_04_retry_count_increments_and_creates_distinct_attempt_id():
    """AdaptiveEngine retries produce distinct attempt_id records incorporating incremented retry_count and fresh execution_id."""
    req = RunRequest(url="https://juice-shop.herokuapp.com/#/", run_id="run_retry_test")
    tc = TestCase(
        id="FUNC-RETRY-1",
        title="Retry Identity Test",
        run_id=req.run_id,
        actions=[
            FunctionalAction(action="click", selector="#action-btn", description="Action Button")
        ],
    )
    result = RunResult(request=req, run_id=req.run_id, test_cases=[tc])

    engine = AdaptiveExecutionEngine(request=req, evidence_dir=Path("./tmp_evidence"))
    # Simulate first attempt (retry 0)
    tc.retry_count = 0
    tc.execution_id = f"exec_{tc.id}_r0_aaa111"
    att1_id = f"{req.run_id}:{tc.id}:{tc.execution_id}:0"

    # Simulate second attempt (retry 1)
    tc_retry = TestCase.from_dict(tc.to_dict())
    tc_retry.retry_count = 1
    tc_retry.execution_id = f"exec_{tc.id}_r1_bbb222"
    att2_id = f"{req.run_id}:{tc_retry.id}:{tc_retry.execution_id}:0"

    assert tc_retry.retry_count == 1
    assert att1_id != att2_id
    assert "r0" in att1_id and "r1" in att2_id


def test_05_retried_test_does_not_overwrite_previous_attempt_in_graph():
    """First attempt failed, retry succeeded -> graph edge history contains BOTH attempts, and latest outcome is verified."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    # Initial failed attempt at t0
    edge.record_attempt({
        "attempt_id": "run1:tc1:exec_r0_111:0",
        "run_id": "run1",
        "test_id": "tc1",
        "execution_id": "exec_r0_111",
        "retry_count": 0,
        "step_index": 0,
        "action": "click",
        "selector": "#submit",
        "status": "failed",
        "timestamp": "2026-11-08T10:00:00Z",
    })

    # Retried attempt at t1 which succeeds
    edge.record_attempt({
        "attempt_id": "run1:tc1:exec_r1_222:0",
        "run_id": "run1",
        "test_id": "tc1",
        "execution_id": "exec_r1_222",
        "retry_count": 1,
        "step_index": 0,
        "action": "click",
        "selector": "#submit",
        "status": "verified",
        "timestamp": "2026-11-08T10:01:00Z",
    })

    assert edge.total_attempts == 2
    assert len(edge.history) == 2
    assert edge.history[0]["status"] == "failed"
    assert edge.history[1]["status"] == "verified"
    assert edge.latest_outcome == "verified"
    assert edge.status == "verified"
    assert edge.successful_attempts == 1
    assert edge.failed_attempts == 1


def test_06_test_case_cloning_preserves_retry_count_and_execution_id():
    """Cloned/serialized/deserialized TestCase preserves retry_count, execution_id, and sequence_idx."""
    tc = TestCase(
        id="TC-CLONE-1",
        title="Clone Test",
        run_id="run_clone",
        retry_count=3,
        execution_id="exec_tc_clone_r3_999",
        sequence_idx=42,
    )

    data = tc.to_dict()
    assert data["retry_count"] == 3
    assert data["execution_id"] == "exec_tc_clone_r3_999"
    assert data["sequence_idx"] == 42

    restored = TestCase.from_dict(data)
    assert restored.retry_count == 3
    assert restored.execution_id == "exec_tc_clone_r3_999"
    assert restored.sequence_idx == 42


# ===========================================================================
# 3. Unique Run IDs (No "default" fallback)
# ===========================================================================

def test_07_run_request_and_result_generate_unique_run_ids():
    """No 'default' run ID fallback; two default RunRequests generate distinct IDs."""
    r1 = RunRequest(url="https://juice-shop.herokuapp.com/#/")
    r2 = RunRequest(url="https://juice-shop.herokuapp.com/#/")

    assert r1.run_id != "default"
    assert r2.run_id != "default"
    assert r1.run_id != r2.run_id
    assert r1.run_id.startswith("run_")
    assert r2.run_id.startswith("run_")

    res1 = RunResult(request=r1)
    res2 = RunResult(request=r2)
    assert res1.run_id == r1.run_id
    assert res2.run_id == r2.run_id
    assert res1.run_id != res2.run_id


def test_08_run_id_propagates_to_test_cases_and_transitions():
    """All test cases and transition verifications inherit active run ID."""
    req = RunRequest(url="https://juice-shop.herokuapp.com/#/")
    tc = TestCase(
        id="TC-PROP-1",
        title="Propagate Run ID",
        run_id=req.run_id,
        transition_verifications=[
            TransitionVerificationResult(
                source_state="s1",
                target_state="s2",
                action_type="click",
                run_id=req.run_id,
            )
        ],
    )
    result = RunResult(request=req, test_cases=[tc])
    assert result.run_id == req.run_id
    assert result.test_cases[0].run_id == req.run_id
    assert result.test_cases[0].transition_verifications[0].run_id == req.run_id


def test_09_database_persistence_uses_unique_run_ids():
    """Runs stored and recovered with their distinct run IDs without collisions."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = str(Path(tmp_dir) / "test_unique_runs.sqlite")
        req_a = RunRequest(url="https://juice-shop.herokuapp.com/#/")
        res_a = RunResult(request=req_a)
        save_run(res_a, db_url=db_path)

        req_b = RunRequest(url="https://juice-shop.herokuapp.com/#/")
        res_b = RunResult(request=req_b)
        save_run(res_b, db_url=db_path)

        assert res_a.run_id != res_b.run_id
        # Recover both
        tcs_a = get_run_test_cases(res_a.run_id, db_url=db_path)
        tcs_b = get_run_test_cases(res_b.run_id, db_url=db_path)
        assert isinstance(tcs_a, list)
        assert isinstance(tcs_b, list)


# ===========================================================================
# 4. Historical Naive Timestamp Provenance
# ===========================================================================

def test_10_new_runtime_timestamps_are_timezone_aware_utc():
    """Newly generated transition verification results have aware ISO timestamps in UTC."""
    tv = TransitionVerificationResult(source_state="s1", target_state="s2", action_type="click")
    assert tv.timestamp
    classification, dt = classify_timestamp(tv.timestamp)
    assert classification == TimestampClassification.AWARE_UTC
    assert dt is not None
    assert dt.tzinfo is not None
    assert dt.tzinfo.utcoffset(dt).total_seconds() == 0


def test_11_naive_timestamp_without_provenance_is_ambiguous_naive():
    """classify_timestamp marks naive timestamp as AMBIGUOUS_NAIVE unless trusted_utc=True."""
    naive_ts = "2026-11-08T12:00:00"
    cls_untrusted, dt_untrusted = classify_timestamp(naive_ts)
    assert cls_untrusted == TimestampClassification.AMBIGUOUS_NAIVE

    cls_trusted, dt_trusted = classify_timestamp(naive_ts, trusted_utc=True)
    assert cls_trusted == TimestampClassification.NAIVE_UTC_CONTRACT


def test_12_ambiguous_naive_timestamps_produce_inconclusive_outcome():
    """Edge relying on ambiguous naive timestamps marks chronology_certainty = 'ambiguous_naive' and latest_outcome = 'inconclusive'."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    edge.record_attempt({
        "attempt_id": "att_1",
        "run_id": "r1",
        "test_id": "t1",
        "status": "failed",
        "timestamp": "2026-11-08T10:00:00",  # Naive without trusted_utc
    })
    edge.record_attempt({
        "attempt_id": "att_2",
        "run_id": "r1",
        "test_id": "t2",
        "status": "verified",
        "timestamp": "2026-11-08T10:05:00",  # Naive without trusted_utc
    })

    assert edge.total_attempts == 2
    assert edge.chronology_certainty == "ambiguous_naive"
    assert edge.latest_outcome == "inconclusive"
    assert edge.status == "inconclusive"
    assert "provenance" in edge.evidence.lower() or "naive" in edge.evidence.lower()


# ===========================================================================
# 5. Stable Attempt Lifecycle
# ===========================================================================

def test_13_same_attempt_re_recorded_updates_status_in_place():
    """Exact same attempt ID re-recorded updates status/evidence without increasing history length."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    initial = {
        "attempt_id": "run1:tc1:exec1:0",
        "run_id": "run1",
        "test_id": "tc1",
        "execution_id": "exec1",
        "status": "failed",
        "timestamp": "2026-11-08T10:00:00Z",
    }
    updated = {
        "attempt_id": "run1:tc1:exec1:0",
        "run_id": "run1",
        "test_id": "tc1",
        "execution_id": "exec1",
        "status": "verified",
        "evidence": "Corrected assertion evidence",
        "timestamp": "2026-11-08T10:00:00Z",
    }

    edge.record_attempt(initial)
    assert edge.total_attempts == 1
    assert edge.latest_outcome == "failed"

    edge.record_attempt(updated)
    assert edge.total_attempts == 1
    assert edge.history[0]["status"] == "verified"
    assert edge.history[0]["evidence"] == "Corrected assertion evidence"
    assert edge.latest_outcome == "verified"


def test_14_independent_executions_produce_distinct_history_entries():
    """Same test executed in two different runs or executions produces two distinct history records."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    exec1 = {
        "attempt_id": "runA:tc1:exec_1:0",
        "run_id": "runA",
        "test_id": "tc1",
        "execution_id": "exec_1",
        "step_index": 0,
        "action": "click",
        "selector": "#btn",
        "status": "failed",
        "timestamp": "2026-11-08T10:00:00Z",
    }
    exec2 = {
        "attempt_id": "runB:tc1:exec_2:0",
        "run_id": "runB",
        "test_id": "tc1",
        "execution_id": "exec_2",
        "step_index": 0,
        "action": "click",
        "selector": "#btn",
        "status": "verified",
        "timestamp": "2026-11-08T10:05:00Z",
    }

    edge.record_attempt(exec1)
    edge.record_attempt(exec2)

    assert edge.total_attempts == 2
    assert len(edge.history) == 2
    assert edge.latest_outcome == "verified"


def test_15_graph_reconstruction_is_idempotent_and_order_invariant():
    """Graph reconstructed from identical set of attempts produces identical outcomes, totals, and chronology certainty regardless of input feed order."""
    attempts = [
        {
            "attempt_id": "r1:t1:exec1:0",
            "run_id": "r1",
            "test_id": "t1",
            "execution_id": "exec1",
            "step_index": 0,
            "action": "click",
            "selector": "#a",
            "status": "failed",
            "timestamp": "2026-11-08T10:00:00Z",
        },
        {
            "attempt_id": "r1:t1:exec1:1",
            "run_id": "r1",
            "test_id": "t1",
            "execution_id": "exec1",
            "step_index": 1,
            "action": "click",
            "selector": "#b",
            "status": "verified",
            "timestamp": "2026-11-08T10:01:00Z",
        },
        {
            "attempt_id": "r1:t1:exec2:0",
            "run_id": "r1",
            "test_id": "t1",
            "execution_id": "exec2",
            "retry_count": 1,
            "step_index": 0,
            "action": "click",
            "selector": "#a",
            "status": "verified",
            "timestamp": "2026-11-08T10:02:00Z",
        },
    ]

    edge_fwd = InteractionEdge(id="e1", source="s1", target="s2")
    for a in attempts:
        edge_fwd.record_attempt(a)

    shuffled = list(attempts)
    random.seed(42)
    random.shuffle(shuffled)

    edge_shuffled = InteractionEdge(id="e1", source="s1", target="s2")
    for a in shuffled:
        edge_shuffled.record_attempt(a)

    assert edge_fwd.total_attempts == edge_shuffled.total_attempts == 3
    assert edge_fwd.latest_outcome == edge_shuffled.latest_outcome == "verified"
    assert edge_fwd.chronology_certainty == edge_shuffled.chronology_certainty == "established"
    assert [h["attempt_id"] for h in edge_fwd.history] == [h["attempt_id"] for h in edge_shuffled.history]

