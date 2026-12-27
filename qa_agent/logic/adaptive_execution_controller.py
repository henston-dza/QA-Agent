"""Deterministic Adaptive Execution Controller (Phase 7.3.5.4).

Orchestrates the adaptive workflow execution lifecycle:
User -> Workflow -> Execution -> State Assessment -> Adaptive Planning
     -> Candidate Validation -> Revised Sub-DAG Execution -> Final Report.

Enforces:
- Deterministic sequential execution (no concurrency, SQLite locking).
- Browser context preservation and sub-DAG execution (Option A).
- Prevention of full-workflow replays and non-repeatable action repetition.
- Durable atomic SQLite persistence for revisions, decisions, and state.
- Coordinated planning and execution budgets (fail-closed).
"""
from __future__ import annotations

import copy
import logging
import time
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from qa_agent.core.database import (
    acquire_execution_lock,
    get_adaptive_execution_state,
    release_execution_lock,
    renew_execution_lock,
    save_adaptive_execution_state,
    save_revision_and_decision,
    save_workflow_replanning_decision,
    save_workflow_revision,
    verify_execution_lock,
)
from qa_agent.core.models import (
    AdaptiveExecutionBudget,
    AdaptiveExecutionReport,
    AdaptiveExecutionState,
    AdaptivePlanningBudget,
    ApplicationCapabilityProfile,
    Credentials,
    DeviationType,
    ReadOnlyAssurance,
    ReplanningStrategy,
    SideEffectClassification,
    StateDeviationReport,
    SynthesizedWorkflow,
    SynthesizedWorkflowStep,
    WorkflowExecutionOutcome,
    WorkflowReplanningDecision,
    WorkflowRevision,
    WorkflowStepOutcome,
    WorkflowStepExecutionRecord,
    WorkflowStepType,
)
from qa_agent.logic.adaptive_workflow_planner import AdaptiveWorkflowPlanner
from qa_agent.logic.runtime_state_assessment import RuntimeStateAssessment
from qa_agent.logic.safety import is_workflow_mutation_authorized
from qa_agent.logic.workflow_execution_engine import (
    DAGScheduler,
    WorkflowExecutionEngine,
    WorkflowRuntimeSafetyGate,
)

logger = logging.getLogger(__name__)


class AdaptiveExecutionController:
    """Orchestrates deterministic adaptive workflow execution, state assessment, and recovery."""

    def __init__(
        self,
        base_url: str = "",
        db_url: str | None = None,
        allow_mutations: bool = False,
        engine: WorkflowExecutionEngine | None = None,
        assessment_engine: RuntimeStateAssessment | None = None,
        planner: AdaptiveWorkflowPlanner | None = None,
        planning_budget: AdaptivePlanningBudget | None = None,
        execution_budget: AdaptiveExecutionBudget | None = None,
    ) -> None:
        self.base_url = base_url
        if db_url == ":memory:":
            self.db_url = f"file:ctrl_mem_{uuid4().hex[:12]}?mode=memory&cache=shared"
        else:
            self.db_url = db_url
        self.allow_mutations = allow_mutations
        self.engine = engine or WorkflowExecutionEngine(
            base_url=base_url, db_url=self.db_url, allow_mutations=allow_mutations
        )
        self.assessment_engine = assessment_engine or RuntimeStateAssessment(base_url=base_url)
        self.planner = planner or AdaptiveWorkflowPlanner(
            base_url=base_url, allow_mutations=allow_mutations
        )
        self.planning_budget = planning_budget or AdaptivePlanningBudget()
        self.execution_budget = execution_budget or AdaptiveExecutionBudget()
        self.safety_gate = WorkflowRuntimeSafetyGate(base_url=base_url, allow_mutations=allow_mutations)

    def execute(
        self,
        workflow: SynthesizedWorkflow,
        capability_profile: ApplicationCapabilityProfile | None = None,
        page: Any = None,
        run_id: str = "",
        execution_id: str = "",
        credentials: Credentials | None = None,
    ) -> AdaptiveExecutionReport:
        """Execute workflow deterministically with runtime assessment and adaptive sub-DAG recovery."""
        run_id = run_id or f"run_{uuid4().hex[:10]}"
        execution_id = execution_id or f"exec_{uuid4().hex[:12]}"
        lock_token = f"lock_{uuid4().hex[:12]}"
        t0 = time.perf_counter()

        # -------------------------------------------------------------------
        # 1. Concurrency Control: Acquire Exclusive Execution Lock
        # -------------------------------------------------------------------
        acquired = acquire_execution_lock(execution_id, lock_token, self.db_url)
        if not acquired:
            msg = f"Execution '{execution_id}' is locked by another controller process; parallel execution prohibited."
            logger.error(msg)
            return AdaptiveExecutionReport(
                execution_id=execution_id,
                workflow_id=workflow.workflow_id,
                run_id=run_id,
                final_status=WorkflowExecutionOutcome.BLOCKED.value,
                termination_reason=msg,
                total_duration_ms=0.0,
                planning_budget=self.planning_budget.to_dict(),
                execution_budget=self.execution_budget.to_dict(),
            )

        try:
            return self._execute_lifecycle(
                workflow=workflow,
                capability_profile=capability_profile,
                page=page,
                run_id=run_id,
                execution_id=execution_id,
                credentials=credentials,
                lock_token=lock_token,
                t0=t0,
            )
        finally:
            release_execution_lock(execution_id, lock_token, self.db_url)

    def _execute_lifecycle(
        self,
        workflow: SynthesizedWorkflow,
        capability_profile: ApplicationCapabilityProfile | None,
        page: Any,
        run_id: str,
        execution_id: str,
        credentials: Credentials | None,
        lock_token: str,
        t0: float,
    ) -> AdaptiveExecutionReport:
        """Internal deterministic execution lifecycle loop."""
        # -------------------------------------------------------------------
        # 2. Stage A: Workflow DAG and Safety Validation
        # -------------------------------------------------------------------
        scheduler = DAGScheduler(workflow)
        valid_dag, dag_err = scheduler.validate()
        if not valid_dag:
            return self._finalize_report(
                execution_id=execution_id,
                workflow_id=workflow.workflow_id,
                run_id=run_id,
                status=WorkflowExecutionOutcome.BLOCKED.value,
                reason=f"Initial DAG validation failed: {dag_err}",
                t0=t0,
            )

        if not self.allow_mutations and not workflow.read_only:
            return self._finalize_report(
                execution_id=execution_id,
                workflow_id=workflow.workflow_id,
                run_id=run_id,
                status=WorkflowExecutionOutcome.BLOCKED.value,
                reason="Workflow contains mutating actions but allow_mutations=False.",
                t0=t0,
            )

        # Initialize Durable Adaptive State
        adaptive_state = AdaptiveExecutionState(
            execution_id=execution_id,
            run_id=run_id,
            workflow_id=workflow.workflow_id,
            original_workflow_snapshot=workflow.to_dict(),
            lock_token=lock_token,
            locked_at=datetime.now(timezone.utc).isoformat(),
        )
        save_adaptive_execution_state(adaptive_state, self.db_url)

        current_workflow = workflow
        completed_step_ids: dict[str, str] = {}
        all_step_records: dict[str, WorkflowStepExecutionRecord] = {}
        invalidated_step_ids: list[str] = []
        applied_revisions: list[WorkflowRevision] = []
        replanning_decisions: list[WorkflowReplanningDecision] = []
        evaluated_fingerprints: set[str] = set()

        # -------------------------------------------------------------------
        # 3. Main Adaptive Execution Loop
        # -------------------------------------------------------------------
        while True:
            # Fencing check: verify lock ownership before continuing execution
            if not verify_execution_lock(execution_id, lock_token, self.db_url):
                msg = f"Execution lock fenced: controller '{lock_token}' lost ownership of execution '{execution_id}'."
                logger.error(msg)
                return self._finalize_report(
                    execution_id=execution_id,
                    workflow_id=current_workflow.workflow_id,
                    run_id=run_id,
                    status=WorkflowExecutionOutcome.BLOCKED.value,
                    reason=msg,
                    t0=t0,
                    revisions=applied_revisions,
                    decisions=replanning_decisions,
                    completed=list(completed_step_ids.keys()),
                    invalidated=invalidated_step_ids,
                    records=all_step_records,
                )

            # Heartbeat lease renewal
            renew_execution_lock(execution_id, lock_token, self.db_url)

            # Check execution budget before running DAG / sub-DAG
            can_cycle, cycle_reason = self.execution_budget.can_continue_adaptive_cycle()
            if not can_cycle:
                return self._finalize_report(
                    execution_id=execution_id,
                    workflow_id=current_workflow.workflow_id,
                    run_id=run_id,
                    status=WorkflowExecutionOutcome.BLOCKED.value,
                    reason=cycle_reason,
                    t0=t0,
                    revisions=applied_revisions,
                    decisions=replanning_decisions,
                    completed=list(completed_step_ids.keys()),
                    invalidated=invalidated_step_ids,
                    records=all_step_records,
                )

            self.execution_budget.record_adaptive_cycle()

            # Deep-isolated snapshot of completed state and records for sub-DAG execution
            isolated_completed_steps = dict(completed_step_ids)
            isolated_step_records = copy.deepcopy(all_step_records)

            # Execute DAG or Sub-DAG
            exec_report = self.engine.execute_workflow(
                workflow=current_workflow,
                page=page,
                run_id=run_id,
                execution_id=execution_id,
                credentials=credentials,
                initial_completed_steps=isolated_completed_steps,
                initial_step_records=isolated_step_records,
                execution_budget=self.execution_budget,
                lock_token=lock_token,
            )

            # Update accumulated records and completed steps with deep isolation
            for sid, rec in exec_report.step_records.items():
                all_step_records[sid] = copy.deepcopy(rec)
            for sid, rec in exec_report.step_records.items():
                if rec.status == WorkflowStepOutcome.PASSED.value:
                    completed_step_ids[sid] = WorkflowStepOutcome.PASSED.value
                elif rec.status == WorkflowStepOutcome.SKIPPED.value:
                    completed_step_ids[sid] = WorkflowStepOutcome.SKIPPED.value
                elif rec.status in (
                    WorkflowStepOutcome.FAILED.value,
                    WorkflowStepOutcome.BLOCKED.value,
                    WorkflowStepOutcome.INCONCLUSIVE.value,
                ):
                    completed_step_ids[sid] = rec.status

            # Check if workflow successfully completed
            if exec_report.status == WorkflowExecutionOutcome.PASSED.value:
                adaptive_state.final_execution_status = "passed"
                adaptive_state.completed_step_ids = list(completed_step_ids.keys())
                adaptive_state.actual_actions_attempted = self.execution_budget.actions_attempted
                adaptive_state.total_duration_ms = self.execution_budget.duration_ms
                save_adaptive_execution_state(adaptive_state, self.db_url)

                return self._finalize_report(
                    execution_id=execution_id,
                    workflow_id=current_workflow.workflow_id,
                    run_id=run_id,
                    status=WorkflowExecutionOutcome.PASSED.value,
                    reason="All workflow steps passed successfully.",
                    t0=t0,
                    revisions=applied_revisions,
                    decisions=replanning_decisions,
                    completed=list(completed_step_ids.keys()),
                    invalidated=invalidated_step_ids,
                    records=all_step_records,
                )

            # ---------------------------------------------------------------
            # 4. Stage B: Identify Failure and Perform Runtime State Assessment
            # ---------------------------------------------------------------
            failed_sid: str | None = None
            failed_rec: WorkflowStepExecutionRecord | None = None

            # Deterministic scan of execution order for first non-passed step
            for sid in exec_report.execution_order:
                r = all_step_records.get(sid)
                if r and r.status in (
                    WorkflowStepOutcome.FAILED.value,
                    WorkflowStepOutcome.BLOCKED.value,
                    WorkflowStepOutcome.INCONCLUSIVE.value,
                ):
                    failed_sid = sid
                    failed_rec = r
                    break

            if not failed_sid or not failed_rec:
                # No specific failure located; finalize with engine outcome
                return self._finalize_report(
                    execution_id=execution_id,
                    workflow_id=current_workflow.workflow_id,
                    run_id=run_id,
                    status=exec_report.status,
                    reason="Workflow execution terminated without recoverable deviation.",
                    t0=t0,
                    revisions=applied_revisions,
                    decisions=replanning_decisions,
                    completed=list(completed_step_ids.keys()),
                    invalidated=invalidated_step_ids,
                    records=all_step_records,
                )

            failed_step = current_workflow.steps.get(failed_sid)
            if not failed_step:
                return self._finalize_report(
                    execution_id=execution_id,
                    workflow_id=current_workflow.workflow_id,
                    run_id=run_id,
                    status=WorkflowExecutionOutcome.FAILED.value,
                    reason=f"Failed step '{failed_sid}' missing from workflow definition.",
                    t0=t0,
                    revisions=applied_revisions,
                    decisions=replanning_decisions,
                    completed=list(completed_step_ids.keys()),
                    invalidated=invalidated_step_ids,
                    records=all_step_records,
                )

            # Stage B Assessment
            deviation_report = self._assess_runtime_deviation(
                failed_rec=failed_rec,
                failed_step=failed_step,
                capability_profile=capability_profile,
            )

            # ---------------------------------------------------------------
            # 5. Stage C: Replanning Eligibility Verification
            # ---------------------------------------------------------------
            is_eligible, ineligibility_reason = self._verify_replanning_eligibility(
                deviation_report=deviation_report,
                failed_step=failed_step,
                failed_rec=failed_rec,
            )

            if not is_eligible:
                decision = WorkflowReplanningDecision(
                    decision_id=f"dec_{execution_id}_{len(replanning_decisions)+1}",
                    execution_id=execution_id,
                    failed_step_id=failed_sid,
                    deviation_type=deviation_report.deviation_type,
                    strategy_chosen=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                    chosen_revision_id=None,
                    rationale=ineligibility_reason,
                    budget_consumed={
                        "planning_cycles": self.planning_budget.consumed_cycles,
                        "execution_actions": self.execution_budget.actions_attempted,
                    },
                )
                save_workflow_replanning_decision(decision, self.db_url)
                replanning_decisions.append(decision)

                return self._finalize_report(
                    execution_id=execution_id,
                    workflow_id=current_workflow.workflow_id,
                    run_id=run_id,
                    status=WorkflowExecutionOutcome.FAILED.value,
                    reason=f"Replanning ineligible: {ineligibility_reason}",
                    t0=t0,
                    revisions=applied_revisions,
                    decisions=replanning_decisions,
                    completed=list(completed_step_ids.keys()),
                    invalidated=invalidated_step_ids,
                    records=all_step_records,
                )

            # ---------------------------------------------------------------
            # 6. Stage D: Candidate Generation & Pre-Adoption Validation
            # ---------------------------------------------------------------
            candidate = self.planner.propose_revision(
                original_workflow=current_workflow,
                deviation_report=deviation_report,
                capability_profile=capability_profile,
                execution_evidence=list(all_step_records.values()),
                budget=self.planning_budget,
                previously_evaluated_fingerprints=evaluated_fingerprints,
                revision_history=applied_revisions,
            )

            if candidate.candidate_fingerprint:
                evaluated_fingerprints.add(candidate.candidate_fingerprint)

            # Review Candidate Validity
            is_candidate_valid, rej_reasons = self._validate_candidate_pre_adoption(
                candidate=candidate,
                original_workflow=current_workflow,
            )

            if not is_candidate_valid or candidate.validation_status != "valid" or candidate.revised_workflow is None:
                reasons = rej_reasons or candidate.rejection_reasons or ["Candidate failed pre-adoption validation."]
                decision = WorkflowReplanningDecision(
                    decision_id=f"dec_{execution_id}_{len(replanning_decisions)+1}",
                    execution_id=execution_id,
                    failed_step_id=failed_sid,
                    deviation_type=deviation_report.deviation_type,
                    strategy_chosen=candidate.strategy_applied,
                    chosen_revision_id=None,
                    rejected_revisions=[candidate.to_dict()],
                    rationale="; ".join(reasons),
                    budget_consumed={
                        "planning_cycles": self.planning_budget.consumed_cycles,
                        "execution_actions": self.execution_budget.actions_attempted,
                    },
                )
                save_workflow_replanning_decision(decision, self.db_url)
                replanning_decisions.append(decision)

                return self._finalize_report(
                    execution_id=execution_id,
                    workflow_id=current_workflow.workflow_id,
                    run_id=run_id,
                    status=WorkflowExecutionOutcome.FAILED.value,
                    reason=f"Proposed revision rejected: {'; '.join(reasons)}",
                    t0=t0,
                    revisions=applied_revisions,
                    decisions=replanning_decisions,
                    completed=list(completed_step_ids.keys()),
                    invalidated=invalidated_step_ids,
                    records=all_step_records,
                )

            # ---------------------------------------------------------------
            # 7. Stage E: Candidate Adoption & Atomic Persistence
            # ---------------------------------------------------------------
            revised_workflow = candidate.revised_workflow
            decision = WorkflowReplanningDecision(
                decision_id=f"dec_{execution_id}_{len(replanning_decisions)+1}",
                execution_id=execution_id,
                failed_step_id=failed_sid,
                deviation_type=deviation_report.deviation_type,
                strategy_chosen=candidate.strategy_applied,
                chosen_revision_id=candidate.revision_id,
                rejected_revisions=[],
                rationale=candidate.rationale,
                budget_consumed={
                    "planning_cycles": self.planning_budget.consumed_cycles,
                    "execution_actions": self.execution_budget.actions_attempted,
                },
            )

            # Fencing check before candidate revision persistence
            if not verify_execution_lock(execution_id, lock_token, self.db_url):
                msg = f"Execution lock fenced: controller '{lock_token}' lost ownership before revision persistence."
                logger.error(msg)
                return self._finalize_report(
                    execution_id=execution_id,
                    workflow_id=current_workflow.workflow_id,
                    run_id=run_id,
                    status=WorkflowExecutionOutcome.BLOCKED.value,
                    reason=msg,
                    t0=t0,
                    revisions=applied_revisions,
                    decisions=replanning_decisions,
                    completed=list(completed_step_ids.keys()),
                    invalidated=invalidated_step_ids,
                    records=all_step_records,
                )

            # Atomic Persistence Check: Fail adoption if persistence fails
            try:
                save_revision_and_decision(candidate, decision, execution_id, self.db_url)
            except Exception as exc:
                msg = f"Persistence failure prevented revision adoption: {exc}"
                logger.error(msg)
                return self._finalize_report(
                    execution_id=execution_id,
                    workflow_id=current_workflow.workflow_id,
                    run_id=run_id,
                    status=WorkflowExecutionOutcome.BLOCKED.value,
                    reason=msg,
                    t0=t0,
                    revisions=applied_revisions,
                    decisions=replanning_decisions,
                    completed=list(completed_step_ids.keys()),
                    invalidated=invalidated_step_ids,
                    records=all_step_records,
                )

            applied_revisions.append(candidate)
            replanning_decisions.append(decision)

            # ---------------------------------------------------------------
            # 8. Stage F: Sub-DAG Preparation (Restricted Option A)
            # ---------------------------------------------------------------
            # Invalidate affected steps and all downstream descendants in current and revised workflows
            affected_sids = set(candidate.modified_step_ids + candidate.inserted_step_ids)
            descendants_curr = self._collect_downstream_descendants(current_workflow, affected_sids)
            descendants_rev = self._collect_downstream_descendants(revised_workflow, affected_sids)
            invalidated_in_this_cycle = affected_sids.union(descendants_curr).union(descendants_rev)

            for inv_sid in invalidated_in_this_cycle:
                if inv_sid in completed_step_ids:
                    del completed_step_ids[inv_sid]
                if inv_sid not in invalidated_step_ids:
                    invalidated_step_ids.append(inv_sid)

            current_workflow = revised_workflow
            adaptive_state.current_revision_id = candidate.revision_id
            adaptive_state.completed_step_ids = list(completed_step_ids.keys())
            adaptive_state.invalidated_step_ids = list(invalidated_step_ids)
            adaptive_state.replanning_cycles_consumed = self.planning_budget.consumed_cycles
            adaptive_state.step_retry_counts = dict(self.planning_budget.step_retry_counts)
            adaptive_state.alternative_attempts = dict(self.planning_budget.alternative_attempt_counts)
            adaptive_state.modal_proposal_counts = self.planning_budget.modal_dismissal_proposals
            adaptive_state.actual_actions_attempted = self.execution_budget.actions_attempted
            adaptive_state.total_duration_ms = self.execution_budget.duration_ms
            save_adaptive_execution_state(adaptive_state, self.db_url)

    # =======================================================================
    # Helper Validation & Assessment Methods
    # =======================================================================

    def _assess_runtime_deviation(
        self,
        failed_rec: WorkflowStepExecutionRecord,
        failed_step: SynthesizedWorkflowStep,
        capability_profile: ApplicationCapabilityProfile | None,
    ) -> StateDeviationReport:
        """Call RuntimeStateAssessment with step record evidence."""
        return self.assessment_engine.assess(
            step_id=failed_rec.step_id,
            expected_state=failed_rec.pre_state,
            actual_state=failed_rec.post_state,
            step=failed_step,
            transition_verification=failed_rec.transition_verification,
            action_result=failed_rec.action_result,
            capability_profile=capability_profile,
            safety_decision=failed_rec.safety_decision or "approved",
            safety_reason=failed_rec.safety_reason or "",
        )

    def _verify_replanning_eligibility(
        self,
        deviation_report: StateDeviationReport,
        failed_step: SynthesizedWorkflowStep,
        failed_rec: WorkflowStepExecutionRecord,
    ) -> tuple[bool, str]:
        """Check all fail-closed eligibility conditions before requesting revisions."""
        # 1. Evidence sufficiency
        if not deviation_report.has_sufficient_evidence:
            return False, "Evidence in deviation report is insufficient to formulate safe replanning."

        # 2. Meaningful deviation
        if not deviation_report.is_meaningful:
            return False, "Deviation is benign or non-functional DOM variation."

        # 3. Potentially recoverable
        if not deviation_report.is_potentially_recoverable:
            return False, "Deviation is flagged unrecoverable by state assessment."

        # 4. Mandatory assertion invariant
        if failed_step.step_type == WorkflowStepType.ASSERTION.value:
            return False, "Mandatory assertion step failed; assertions cannot be skipped, removed, or weakened."

        # 5. Safety gate permanent block
        if deviation_report.deviation_type == DeviationType.SAFETY_GATE_REJECTION.value:
            return False, "Safety gate rejection is permanent; cannot replan past policy block."

        # 6. Authentication boundary
        if deviation_report.deviation_type == DeviationType.AUTHENTICATION_LOST.value:
            return False, "Authentication session lost; automatic credential re-submission is prohibited."

        # 7. Budgets
        can_replan, plan_msg = self.planning_budget.can_replan()
        if not can_replan:
            return False, f"Planning budget exhausted: {plan_msg}"

        can_cycle, cycle_msg = self.execution_budget.can_continue_adaptive_cycle()
        if not can_cycle:
            return False, f"Execution budget exhausted: {cycle_msg}"

        return True, "Eligible for adaptive replanning."

    def _validate_candidate_pre_adoption(
        self,
        candidate: WorkflowRevision,
        original_workflow: SynthesizedWorkflow,
    ) -> tuple[bool, list[str]]:
        """Perform comprehensive pre-adoption safety, DAG, and contract verification."""
        errors: list[str] = []
        rev_wf = candidate.revised_workflow
        if not rev_wf:
            return False, ["Candidate lacks revised workflow object."]

        # 1. Mutation & Read-Only Invariants (Check pre-reconciliation metadata)
        init_read_only = rev_wf.read_only
        init_assurance = rev_wf.read_only_assurance
        if not self.allow_mutations:
            if not init_read_only:
                errors.append("Read-only violation: candidate converted read-only workflow into mutating workflow.")
            if init_assurance in (
                ReadOnlyAssurance.CONSEQUENTIAL_OPERATION.value,
                ReadOnlyAssurance.PERSISTENT_MUTATION.value,
                ReadOnlyAssurance.UNCERTAIN_INTERACTION.value,
            ):
                errors.append(f"Read-only assurance violation: assurance downgraded to '{init_assurance}'.")

        # 2. DAG Validity & Semantic Reconciliation
        valid_dag, dag_err = rev_wf.validate_dag()
        if not valid_dag:
            errors.append(f"Revised workflow DAG is invalid: {dag_err}")

        # Post-reconciliation Mutation Check
        if not self.allow_mutations:
            if not rev_wf.read_only and not any("Read-only violation" in e for e in errors):
                errors.append("Read-only violation: candidate converted read-only workflow into mutating workflow.")
            if rev_wf.read_only_assurance in (
                ReadOnlyAssurance.CONSEQUENTIAL_OPERATION.value,
                ReadOnlyAssurance.PERSISTENT_MUTATION.value,
                ReadOnlyAssurance.UNCERTAIN_INTERACTION.value,
            ) and not any("Read-only assurance violation" in e for e in errors):
                errors.append(f"Read-only assurance violation: assurance downgraded to '{rev_wf.read_only_assurance}'.")

        # 3. Safety Gate Verification on all steps in revised workflow
        eval_base_url = self.base_url or rev_wf.app_identity or original_workflow.app_identity
        for sid, step in rev_wf.steps.items():
            safe, reason = self.safety_gate.evaluate_safety(step, current_url=eval_base_url)
            if not safe:
                errors.append(f"Revised workflow step '{sid}' rejected by safety gate: {reason}")

            # Replay restrictions: Never repeat consequential or mutating actions
            if sid in candidate.modified_step_ids:
                orig_step = original_workflow.steps.get(sid)
                if orig_step and orig_step.side_effect in (
                    SideEffectClassification.CONSEQUENTIAL.value,
                    SideEffectClassification.PERSISTENT_MUTATION.value,
                ):
                    if step.action and orig_step.action and step.action.action == orig_step.action.action and step.action.selector == orig_step.action.selector:
                        errors.append(f"Replay violation: Consequential/mutating step '{sid}' cannot be automatically repeated.")

        # 4. Mandatory assertion preservation
        for sid, step in original_workflow.steps.items():
            if step.step_type == WorkflowStepType.ASSERTION.value:
                rev_step = rev_wf.steps.get(sid)
                if not rev_step:
                    errors.append(f"Assertion invariant: Mandatory assertion step '{sid}' was deleted.")
                elif rev_step.step_type != WorkflowStepType.ASSERTION.value:
                    errors.append(f"Assertion invariant: Mandatory assertion step '{sid}' type was altered.")

        return len(errors) == 0, errors

    def _collect_downstream_descendants(
        self,
        workflow: SynthesizedWorkflow,
        root_sids: set[str],
    ) -> set[str]:
        """Collect all transitive downstream steps that depend on root_sids."""
        descendants: set[str] = set()
        queue = list(root_sids)
        while queue:
            curr = queue.pop(0)
            for sid, step in workflow.steps.items():
                if curr in step.prerequisites and sid not in descendants and sid not in root_sids:
                    descendants.add(sid)
                    queue.append(sid)
        return descendants

    def _finalize_report(
        self,
        execution_id: str,
        workflow_id: str,
        run_id: str,
        status: str,
        reason: str,
        t0: float,
        revisions: list[WorkflowRevision] | None = None,
        decisions: list[WorkflowReplanningDecision] | None = None,
        completed: list[str] | None = None,
        invalidated: list[str] | None = None,
        records: dict[str, WorkflowStepExecutionRecord] | None = None,
    ) -> AdaptiveExecutionReport:
        """Construct the final execution report with total duration and metrics."""
        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return AdaptiveExecutionReport(
            execution_id=execution_id,
            workflow_id=workflow_id,
            run_id=run_id,
            final_status=status,
            termination_reason=reason,
            revisions_applied=list(revisions or []),
            replanning_decisions=list(decisions or []),
            completed_steps=list(completed or []),
            invalidated_steps=list(invalidated or []),
            total_actions_dispatched=self.execution_budget.actions_attempted,
            total_duration_ms=duration_ms,
            planning_budget=self.planning_budget.to_dict(),
            execution_budget=self.execution_budget.to_dict(),
            step_records=dict(records or {}),
        )

