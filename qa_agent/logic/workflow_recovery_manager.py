"""Deterministic Workflow Recovery Manager (Phase 7.3.5.4).

Inspects persisted execution state after process interruption, reconstructs
execution lineage and crash boundaries, and classifies recovery state:
- COMPLETED
- FAILED
- PENDING
- INTERRUPTED
- QUARANTINED_INTERRUPTED
- BLOCKED_INTERRUPTED

Strict Safety Policy:
- Prohibits force-replay and automatic action replay.
- Prohibits automatic resumption of quarantined or blocked executions.
- Uncertain in-flight dispatches are quarantined (BLOCKED_INTERRUPTED / QUARANTINED_INTERRUPTED).
- Reconstructed state reports exact lineage and requires a newly validated workflow.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from qa_agent.core.database import (
    get_adaptive_execution_state,
    get_workflow_execution,
    get_workflow_recovery_attempts,
    get_workflow_replanning_decisions,
    get_workflow_revisions,
    get_workflow_step_executions,
    save_workflow_recovery_attempt,
)
from qa_agent.core.models import (
    RecoveryStatus,
    SideEffectClassification,
    WorkflowExecutionOutcome,
    WorkflowRecoveryAttempt,
    WorkflowStepOutcome,
)

logger = logging.getLogger(__name__)


class WorkflowRecoveryManager:
    """Inspects persisted execution state after process interruptions and enforces strict recovery policies."""

    def __init__(self, db_url: str | None = None) -> None:
        self.db_url = db_url

    def inspect_and_recover(self, execution_id: str) -> WorkflowRecoveryAttempt:
        """Inspect persisted state for execution_id, classify status, and record recovery attempt."""
        if not execution_id:
            raise ValueError("Execution ID must be provided for recovery inspection.")

        recovery_id = f"recov_{execution_id}_{uuid4().hex[:8]}"

        # 1. Retrieve Persisted Records
        adaptive_state = get_adaptive_execution_state(execution_id, self.db_url)
        exec_report = get_workflow_execution(execution_id, self.db_url)
        step_records = get_workflow_step_executions(execution_id, self.db_url)
        revisions = get_workflow_revisions(execution_id=execution_id, db_url=self.db_url)
        decisions = get_workflow_replanning_decisions(execution_id=execution_id, db_url=self.db_url)

        # 2. Reconstruct Execution Lineage
        completed_step_ids: list[str] = []
        interrupted_step_id: str | None = None
        uncertain_actions: list[dict[str, Any]] = []
        quarantine_reasons: list[str] = []

        last_committed_step: str | None = None
        in_flight_steps: list[dict[str, Any]] = []

        for rec in step_records:
            sid = rec.get("step_id", "")
            status = rec.get("status", "")
            completed_at = rec.get("completed_at")
            act_res = rec.get("action_result") or {}

            if status == WorkflowStepOutcome.PASSED.value and completed_at:
                completed_step_ids.append(sid)
                last_committed_step = sid
            elif status == "in_flight" or (not completed_at and rec.get("started_at")):
                in_flight_steps.append(rec)
                interrupted_step_id = sid
            elif status in (
                WorkflowStepOutcome.FAILED.value,
                WorkflowStepOutcome.BLOCKED.value,
                WorkflowStepOutcome.INCONCLUSIVE.value,
            ):
                last_committed_step = sid

        # Identify all workflow step IDs from snapshot if available
        all_step_ids: list[str] = []
        if adaptive_state and adaptive_state.original_workflow_snapshot:
            raw_steps = adaptive_state.original_workflow_snapshot.get("steps") or {}
            all_step_ids = list(raw_steps.keys())

        pending_step_ids = [sid for sid in all_step_ids if sid not in completed_step_ids and sid != interrupted_step_id]

        # 3. Classify Recovery Status & Crash Consistency
        status: str = RecoveryStatus.PENDING.value
        quarantine_reason = ""

        # Identify Contradictory Records or Missing Lineage
        has_failed_step = any(
            rec.get("status") in (
                WorkflowStepOutcome.FAILED.value,
                WorkflowStepOutcome.BLOCKED.value,
                WorkflowStepOutcome.INCONCLUSIVE.value,
            )
            for rec in step_records
        )
        rev_ids = {r.revision_id for r in revisions}
        has_missing_chosen_revision = any(
            d.chosen_revision_id and d.chosen_revision_id not in rev_ids
            for d in decisions
        )

        # Check for Clean Completion vs Contradictory State
        if exec_report and exec_report.get("status") in (
            WorkflowExecutionOutcome.PASSED.value,
            "completed",
            "passed",
        ):
            if in_flight_steps or has_failed_step:
                status = RecoveryStatus.BLOCKED_INTERRUPTED.value
                quarantine_reason = "Contradictory execution records: execution report claims passed but step records contain failed, blocked, or in-flight steps."
                quarantine_reasons.append(quarantine_reason)
            else:
                status = RecoveryStatus.COMPLETED.value
        elif exec_report and exec_report.get("status") == WorkflowExecutionOutcome.FAILED.value and not in_flight_steps:
            status = RecoveryStatus.FAILED.value
        elif has_missing_chosen_revision:
            status = RecoveryStatus.BLOCKED_INTERRUPTED.value
            quarantine_reason = "Lineage inconsistency: replanning decision references chosen revision missing from database."
            quarantine_reasons.append(quarantine_reason)
        elif decisions and not revisions:
            status = RecoveryStatus.BLOCKED_INTERRUPTED.value
            quarantine_reason = "Process interrupted after replanning decision but before revision persistence."
            quarantine_reasons.append(quarantine_reason)
        elif revisions and adaptive_state and adaptive_state.current_revision_id != revisions[-1].revision_id:
            status = RecoveryStatus.BLOCKED_INTERRUPTED.value
            quarantine_reason = "Process interrupted after revision persistence but before candidate adoption."
            quarantine_reasons.append(quarantine_reason)
        elif not step_records and not in_flight_steps:
            status = RecoveryStatus.PENDING.value
        else:
            # An interruption occurred while execution was active
            if in_flight_steps:
                target_in_flight = in_flight_steps[-1]
                act_type = target_in_flight.get("action_type", "")
                act_res = target_in_flight.get("action_result") or {}
                post_state = target_in_flight.get("post_state") or {}
                side_effect = str(target_in_flight.get("side_effect") or "").lower()
                safety_reason = str(target_in_flight.get("safety_reason") or "").lower()
                safety_decision = str(target_in_flight.get("safety_decision") or "").lower()
                raw_action = target_in_flight.get("action")
                act_data = raw_action if isinstance(raw_action, dict) else {}
                method = str(act_data.get("method") or "").lower()

                consequential_keywords = {"consequential", "persistent_mutation", "state_mutation", "destructive", "delete"}
                is_consequential = (
                    any(kw in side_effect for kw in consequential_keywords)
                    or any(kw in safety_reason for kw in consequential_keywords)
                    or any(kw in safety_decision for kw in consequential_keywords)
                    or act_type in ("delete", "post", "put", "submit")
                    or method in ("post", "put", "delete", "patch")
                )
                is_navigation = act_type in ("navigate", "goto")

                # Was dispatch confirmed before crash?
                was_dispatched = act_res.get("dispatched") is True or bool(post_state)

                if is_consequential or is_navigation or was_dispatched:
                    # In-flight consequential or uncertain dispatch must be quarantined
                    status = RecoveryStatus.QUARANTINED_INTERRUPTED.value
                    quarantine_reason = (
                        f"Step '{interrupted_step_id}' ({act_type}) was in-flight during process interruption; "
                        "browser action outcome cannot be verified without risking side effects."
                    )
                    uncertain_actions.append({
                        "step_id": interrupted_step_id,
                        "action_type": act_type,
                        "reason": quarantine_reason,
                    })
                    quarantine_reasons.append(quarantine_reason)
                else:
                    # Pure observation or pre-dispatch timeout
                    status = RecoveryStatus.INTERRUPTED.value
                    quarantine_reason = f"Step '{interrupted_step_id}' was interrupted before dispatch."
            else:
                # Interrupted between steps or during replanning
                status = RecoveryStatus.BLOCKED_INTERRUPTED.value
                quarantine_reason = "Execution interrupted; application state outcome cannot be confirmed."
                quarantine_reasons.append(quarantine_reason)

        # Check lock status at interruption
        is_lock_held = bool(adaptive_state and adaptive_state.lock_token)
        lock_token = adaptive_state.lock_token if adaptive_state else None
        if is_lock_held and status != RecoveryStatus.COMPLETED.value:
            lock_msg = f"Execution lock was held by token '{lock_token}' at time of interruption."
            if lock_msg not in quarantine_reasons:
                quarantine_reasons.append(lock_msg)

        # 4. Construct Recovered State Summary
        recovered_state = {
            "execution_id": execution_id,
            "last_committed_step": last_committed_step,
            "interrupted_step": interrupted_step_id,
            "completed_steps": completed_step_ids,
            "pending_steps": pending_step_ids,
            "replanning_decisions_count": len(decisions),
            "revisions_count": len(revisions),
            "uncertain_actions": uncertain_actions,
            "quarantine_reasons": quarantine_reasons,
            "lock_held_at_interruption": is_lock_held,
            "lock_token": lock_token,
            "persisted_planning_budget": {
                "consumed_cycles": adaptive_state.replanning_cycles_consumed if adaptive_state else 0,
                "step_retry_counts": adaptive_state.step_retry_counts if adaptive_state else {},
                "modal_proposals": adaptive_state.modal_proposal_counts if adaptive_state else 0,
            },
            "persisted_execution_budget": {
                "actions_attempted": adaptive_state.actual_actions_attempted if adaptive_state else 0,
                "total_duration_ms": adaptive_state.total_duration_ms if adaptive_state else 0.0,
                "browser_restarts": adaptive_state.browser_restarts if adaptive_state else 0,
            },
        }

        attempt = WorkflowRecoveryAttempt(
            recovery_id=recovery_id,
            execution_id=execution_id,
            interrupted_step_id=interrupted_step_id,
            recovery_status=status,
            quarantine_reason=quarantine_reason,
            recovered_state=recovered_state,
        )

        save_workflow_recovery_attempt(attempt, self.db_url)
        return attempt

    def resume_execution(self, execution_id: str, force_replay: bool = False) -> None:
        """Enforces strict safety invariant: Automatic resumption or force-replay is prohibited."""
        raise RuntimeError(
            "Automatic replay or resumption of interrupted executions is prohibited by safety policy. "
            "A new execution requires a newly validated workflow after application state is reconciled."
        )

    def force_replay(self, execution_id: str) -> None:
        """Enforces strict safety invariant: Force-replay is permanently prohibited."""
        raise RuntimeError("Force replay is prohibited by safety policy.")

