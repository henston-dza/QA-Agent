"""Unit tests for Phase 7.3.4 DAGScheduler.

Verifies:
- Linear DAG topological scheduling.
- Branching DAG (parallel independent branches converging).
- Multiple roots scheduling.
- Cycle detection and invalid prerequisite validation.
- Deterministic topological ordering.
- Alternative-step semantics:
  - Primary succeeds -> alternatives marked SKIPPED.
  - Primary fails/blocked -> alternative activated as fallback.
  - Alternative succeeds -> satisfies downstream prerequisites.
  - Both primary and alternative fail -> downstream permanently BLOCKED.
"""
from __future__ import annotations

import pytest

from qa_agent.core.models import (
    FunctionalAction,
    ReadOnlyAssurance,
    SideEffectClassification,
    SynthesizedWorkflow,
    SynthesizedWorkflowStep,
    WorkflowStepOutcome,
    WorkflowStepType,
)
from qa_agent.logic.workflow_execution_engine import DAGScheduler


def _make_step(
    step_id: str,
    prerequisites: list[str] | None = None,
    alternatives: list[str] | None = None,
    step_type: WorkflowStepType = WorkflowStepType.OBSERVATION,
) -> SynthesizedWorkflowStep:
    return SynthesizedWorkflowStep(
        step_id=step_id,
        name=f"Step {step_id}",
        step_type=step_type.value if isinstance(step_type, WorkflowStepType) else step_type,
        action=FunctionalAction(action="navigate", value="http://127.0.0.1/test"),
        prerequisites=prerequisites or [],
        alternative_step_ids=alternatives or [],
        side_effect=SideEffectClassification.NO_INTERACTION.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )


def _make_workflow(workflow_id: str, name: str, steps: dict[str, SynthesizedWorkflowStep]) -> SynthesizedWorkflow:
    return SynthesizedWorkflow(
        workflow_id=workflow_id,
        name=name,
        description=f"Test workflow {name}",
        objective=f"Test objective {name}",
        category="testing",
        steps=steps,
    )


def test_linear_dag_scheduling():
    """Verify linear sequence S1 -> S2 -> S3 schedules in exact order."""
    s1 = _make_step("s1", prerequisites=[])
    s2 = _make_step("s2", prerequisites=["s1"])
    s3 = _make_step("s3", prerequisites=["s2"])

    wf = _make_workflow("wf_linear", "Linear", steps={"s1": s1, "s2": s2, "s3": s3})
    scheduler = DAGScheduler(wf)

    valid, err = scheduler.validate()
    assert valid, err
    assert scheduler.roots == ["s1"]

    completed: dict[str, str] = {}
    ready = scheduler.get_ready_steps(completed)
    assert ready == ["s1"]

    completed["s1"] = WorkflowStepOutcome.PASSED.value
    ready = scheduler.get_ready_steps(completed)
    assert ready == ["s2"]

    completed["s2"] = WorkflowStepOutcome.PASSED.value
    ready = scheduler.get_ready_steps(completed)
    assert ready == ["s3"]

    completed["s3"] = WorkflowStepOutcome.PASSED.value
    ready = scheduler.get_ready_steps(completed)
    assert ready == []


def test_branching_dag_scheduling():
    """Verify branching DAG where root branches to S2 and S3, which converge to S4."""
    s1 = _make_step("s1", prerequisites=[])
    s2 = _make_step("s2", prerequisites=["s1"])
    s3 = _make_step("s3", prerequisites=["s1"])
    s4 = _make_step("s4", prerequisites=["s2", "s3"])

    wf = _make_workflow("wf_branch", "Branching", steps={"s1": s1, "s2": s2, "s3": s3, "s4": s4})
    scheduler = DAGScheduler(wf)
    valid, err = scheduler.validate()
    assert valid, err

    completed: dict[str, str] = {}
    assert scheduler.get_ready_steps(completed) == ["s1"]

    completed["s1"] = WorkflowStepOutcome.PASSED.value
    # S2 and S3 are both ready; alphabetical sorting ensures deterministic order ['s2', 's3']
    ready = scheduler.get_ready_steps(completed)
    assert ready == ["s2", "s3"]

    completed["s2"] = WorkflowStepOutcome.PASSED.value
    # S3 is still ready, S4 cannot run yet because S3 is pending
    assert scheduler.get_ready_steps(completed) == ["s3"]

    completed["s3"] = WorkflowStepOutcome.PASSED.value
    # Now both S2 and S3 passed, S4 is ready
    assert scheduler.get_ready_steps(completed) == ["s4"]


def test_multiple_roots_scheduling():
    """Verify DAG with multiple independent root steps."""
    r1 = _make_step("r1", prerequisites=[])
    r2 = _make_step("r2", prerequisites=[])
    d1 = _make_step("d1", prerequisites=["r1", "r2"])

    wf = _make_workflow("wf_multi_root", "Multi Root", steps={"r1": r1, "r2": r2, "d1": d1})
    scheduler = DAGScheduler(wf)
    valid, err = scheduler.validate()
    assert valid, err
    assert sorted(scheduler.roots) == ["r1", "r2"]

    completed: dict[str, str] = {}
    assert scheduler.get_ready_steps(completed) == ["r1", "r2"]


def test_missing_prerequisite_validation():
    """Verify validate() detects non-existent prerequisites."""
    s1 = _make_step("s1", prerequisites=["non_existent_step"])
    wf = _make_workflow("wf_invalid", "Invalid", steps={"s1": s1})
    scheduler = DAGScheduler(wf)
    valid, err = scheduler.validate()
    assert not valid
    assert "non-existent prerequisite" in err.lower() or "unknown" in err.lower()


def test_cycle_detection():
    """Verify validate() catches cycles (A -> B -> A)."""
    s1 = _make_step("s1", prerequisites=["s2"])
    s2 = _make_step("s2", prerequisites=["s1"])
    wf = _make_workflow("wf_cycle", "Cycle", steps={"s1": s1, "s2": s2})
    scheduler = DAGScheduler(wf)
    valid, err = scheduler.validate()
    assert not valid
    assert "cycle" in err.lower() or "root" in err.lower()


def test_alternative_step_skipped_when_primary_passes():
    """Verify alternative steps are skipped and not scheduled when primary step succeeds."""
    s1 = _make_step("s1", prerequisites=[], alternatives=["s1_alt"])
    s1_alt = _make_step("s1_alt", prerequisites=[])
    s2 = _make_step("s2", prerequisites=["s1"])

    wf = _make_workflow("wf_alt_success", "Alt", steps={"s1": s1, "s1_alt": s1_alt, "s2": s2})
    scheduler = DAGScheduler(wf)
    valid, err = scheduler.validate()
    assert valid, err

    completed: dict[str, str] = {}
    # s1_alt is an alternative for s1, so it shouldn't run upfront
    ready = scheduler.get_ready_steps(completed)
    assert ready == ["s1"]

    # When s1 passes, mark s1_alt skipped
    completed["s1"] = WorkflowStepOutcome.PASSED.value
    completed["s1_alt"] = WorkflowStepOutcome.SKIPPED.value

    ready = scheduler.get_ready_steps(completed)
    assert ready == ["s2"]


def test_alternative_step_fallback_when_primary_fails():
    """Verify alternative step is activated when primary step fails, unblocking downstream."""
    s1 = _make_step("s1", prerequisites=[], alternatives=["s1_alt"])
    s1_alt = _make_step("s1_alt", prerequisites=[])
    s2 = _make_step("s2", prerequisites=["s1"])

    wf = _make_workflow("wf_alt_fail", "Alt Fail", steps={"s1": s1, "s1_alt": s1_alt, "s2": s2})
    scheduler = DAGScheduler(wf)
    valid, err = scheduler.validate()
    assert valid, err

    completed: dict[str, str] = {}
    active_fallbacks: set[str] = set()

    # Primary step s1 runs and fails
    completed["s1"] = WorkflowStepOutcome.FAILED.value
    active_fallbacks.add("s1_alt")

    # Now s1_alt should be in ready steps
    ready = scheduler.get_ready_steps(completed, active_fallbacks)
    assert ready == ["s1_alt"]

    # When s1_alt succeeds, s2 prerequisite (s1) is satisfied via s1_alt fallback!
    completed["s1_alt"] = WorkflowStepOutcome.PASSED.value
    ready = scheduler.get_ready_steps(completed, active_fallbacks)
    assert ready == ["s2"]


def test_permanently_blocked_when_primary_and_alternative_fail():
    """Verify downstream steps are blocked when primary and alternative both fail."""
    s1 = _make_step("s1", prerequisites=[], alternatives=["s1_alt"])
    s1_alt = _make_step("s1_alt", prerequisites=[])
    s2 = _make_step("s2", prerequisites=["s1"])

    wf = _make_workflow("wf_alt_both_fail", "Alt Both Fail", steps={"s1": s1, "s1_alt": s1_alt, "s2": s2})
    scheduler = DAGScheduler(wf)

    completed: dict[str, str] = {
        "s1": WorkflowStepOutcome.FAILED.value,
        "s1_alt": WorkflowStepOutcome.FAILED.value,
    }

    ready = scheduler.get_ready_steps(completed)
    assert ready == []

    blocked = scheduler.identify_blocked_steps(completed)
    assert "s2" in blocked
    assert "Prerequisite" in blocked["s2"]
