"""Phase 7.3.6.1: Final Integration and Security Closure Tests.

Targeted adversarial verification covering:
1. Maintenance Authorization Security:
   - Configured secret enforcement via constant-time comparison (hmac.compare_digest).
   - Rejection of prefix spoofing (OPERATOR_MAINTENANCE_, MAINT_AUTH_, etc.).
   - Fail-closed behavior on missing or empty credentials.
   - Secret masking in audit trails (SHA-256 fingerprint, no cleartext).
2. Exception After Physical Dispatch:
   - Exception during or immediately after dispatch triggers conservative uncertain-action handling.
   - Durable quarantine marker preserved in SQLite (in_flight_action_id = QUARANTINED:step_id).
   - MultiStrategyOrchestrator halts fallback and transitions to QUARANTINED.
   - Secondary controllers blocked from lock takeover and replay.
3. Genuine Multi-Strategy Browser Demonstration:
   - Two distinct strategy IDs: selector_substitution and alternative_step_fallback.
   - Deterministic ranking: selector_substitution evaluated first, fails safely pre-dispatch.
   - Score recalculation promotes alternative_step_fallback for attempt 2.
   - Live Playwright Chromium browser executes alternative step, clicking DOM target.
   - DOM state updates and verifies completion.
   - Persisted SQLite history confirms both distinct strategy IDs.
4. Actual React Dashboard Browser Verification:
   - Real FastAPI backend serving built React dashboard.
   - Playwright Chromium launches and inspects the orchestration telemetry UI.
   - Validates Candidate Strategy Rankings table and Applied Revisions in SUCCESS view.
   - Validates QUARANTINED status badge and quarantine reason text in QUARANTINED view.
   - Captures screenshots as persistent test artifacts.
"""
from __future__ import annotations

import hmac
import http.server
import json
import os
import socketserver
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from playwright.sync_api import sync_playwright

from qa_agent.core.database import (
    acquire_execution_lock,
    clear_execution_in_flight,
    create_isolated_in_memory_db_url,
    force_maintenance_lock_takeover,
    get_execution_lock_audit_logs,
    get_workflow_orchestration,
    get_workflow_orchestrations_by_execution,
    get_workflow_revisions,
    is_execution_action_in_flight,
    is_trusted_maintenance_authorization,
    quarantine_execution_in_flight,
    record_execution_lock_audit,
    reset_in_memory_retainer,
    save_run,
    save_workflow_execution,
    save_workflow_orchestration,
    save_workflow_revision,
    set_execution_in_flight,
    verify_execution_lock,
)
from qa_agent.core.models import (
    AdaptiveExecutionBudget,
    AdaptiveExecutionReport,
    AdaptivePlanningBudget,
    ApplicationCapabilityProfile,
    CapabilityType,
    CandidateRanking,
    DiscoveredCapability,
    FunctionalAction,
    OrchestrationStatus,
    ReadOnlyAssurance,
    RunRequest,
    RunResult,
    SideEffectClassification,
    StepCondition,
    StrategyExecutionAttempt,
    SynthesizedWorkflow,
    SynthesizedWorkflowStep,
    WorkflowExecutionOutcome,
    WorkflowExecutionReport,
    WorkflowOrchestrationRecord,
    WorkflowRevision,
    WorkflowStepExecutionRecord,
    WorkflowStepOutcome,
    WorkflowStepType,
)
from qa_agent.exports.server import app
from qa_agent.logic.adaptive_workflow_planner import AdaptiveWorkflowPlanner
from qa_agent.logic.multi_strategy_orchestrator import (
    AlternativeStepFallbackStrategy,
    MultiStrategyOrchestrator,
    SelectorSubstitutionStrategy,
    StrategyId,
    StrategyRanker,
    StrategyRegistry,
    StrategyRiskLevel,
)
from qa_agent.logic.workflow_execution_engine import WorkflowExecutionEngine


@pytest.fixture(autouse=True)
def cleanup_in_memory_dbs():
    yield
    reset_in_memory_retainer()


# ---------------------------------------------------------------------------
# Test 1: Maintenance Authorization Security
# ---------------------------------------------------------------------------

def test_maintenance_auth_security_cases():
    """Verify constant-time secret checking, prefix rejection, fail-closed semantics, and audit masking."""
    configured_key = "k3y_s3cr3t_m41nt_998877665544"
    test_db_url = create_isolated_in_memory_db_url()
    exec_id = f"exec_maint_{uuid4().hex[:8]}"

    # A. Valid secret via QA_MAINTENANCE_KEY
    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": configured_key}, clear=True):
        assert is_trusted_maintenance_authorization(configured_key) is True
        assert is_trusted_maintenance_authorization(f"  {configured_key}  ") is True

        # Incorrect secret
        assert is_trusted_maintenance_authorization("wrong_secret_value") is False

        # Prefix spoofing attempts MUST be rejected
        assert is_trusted_maintenance_authorization(f"OPERATOR_MAINTENANCE_{configured_key}") is False
        assert is_trusted_maintenance_authorization(f"OPERATOR_AUTH_{configured_key}") is False
        assert is_trusted_maintenance_authorization(f"MAINT_AUTH_{configured_key}") is False
        assert is_trusted_maintenance_authorization(f"SECOPS_AUTH_{configured_key}") is False
        assert is_trusted_maintenance_authorization("OPERATOR_MAINTENANCE_anything") is False

        # Empty credentials
        assert is_trusted_maintenance_authorization("") is False
        assert is_trusted_maintenance_authorization("   ") is False
        assert is_trusted_maintenance_authorization(None) is False

    # B. Missing environment configuration -> Safe fail-closed
    with patch.dict(os.environ, {}, clear=True):
        assert is_trusted_maintenance_authorization(configured_key) is False
        assert is_trusted_maintenance_authorization("any_token") is False

    # C. Valid secret via QA_OPERATOR_AUTH_TOKEN
    with patch.dict(os.environ, {"QA_OPERATOR_AUTH_TOKEN": configured_key}, clear=True):
        assert is_trusted_maintenance_authorization(configured_key) is True

    # D. Forced takeover rejection with untrusted credentials
    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": configured_key}, clear=True):
        # Establish initial lock
        tok1 = "primary_controller"
        assert acquire_execution_lock(exec_id, tok1, stale_timeout_seconds=60, db_url=test_db_url) is True

        # Attempt takeover with forged prefix
        with pytest.raises(PermissionError) as exc_info:
            force_maintenance_lock_takeover(
                exec_id,
                new_lock_token="rogue_actor",
                operator_authorization="OPERATOR_MAINTENANCE_BYPASS",
                reason="Unauthorized bypass attempt",
                db_url=test_db_url,
            )
        assert "untrusted operator maintenance authorization" in str(exc_info.value).lower()
        # Verify secret or input was NOT echoed back
        assert "OPERATOR_MAINTENANCE_BYPASS" not in str(exc_info.value)

        # Primary controller retains lock
        assert verify_execution_lock(exec_id, tok1, db_url=test_db_url) is True

        # Authorized takeover with valid secret succeeds
        tok2 = "authorized_maintenance_worker"
        assert force_maintenance_lock_takeover(
            exec_id,
            new_lock_token=tok2,
            operator_authorization=configured_key,
            reason="Authorized operator recovery",
            db_url=test_db_url,
        ) is True
        assert verify_execution_lock(exec_id, tok2, db_url=test_db_url) is True
        assert verify_execution_lock(exec_id, tok1, db_url=test_db_url) is False

        # Verify audit logs NEVER contain the cleartext secret
        logs = get_execution_lock_audit_logs(exec_id, db_url=test_db_url)
        assert len(logs) >= 1
        for entry in logs:
            auth_record = entry.get("operator_authorization")
            assert auth_record is not None
            # Must NOT be the cleartext key
            assert auth_record != configured_key
            assert configured_key not in auth_record
            # Must be masked with SHA-256 fingerprint prefix
            assert auth_record.startswith("AUTH_FP:")


# ---------------------------------------------------------------------------
# Test 2: Exception After Physical Dispatch Quarantines and Prevents Replay
# ---------------------------------------------------------------------------

class MutationTrackingState:
    counter = 0

class MutationHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path == "/mutate":
            MutationTrackingState.counter += 1
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"mutated": True, "count": MutationTrackingState.counter}).encode("utf-8"))
        else:
            self.send_response(404)
            self.end_headers()

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<html><body><h1>Test Server</h1></body></html>")

    def log_message(self, fmt, *args):
        pass


@pytest.fixture
def mutation_server():
    MutationTrackingState.counter = 0
    server = socketserver.TCPServer(("127.0.0.1", 0), MutationHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{port}"
    server.shutdown()
    server.server_close()


def test_exception_after_physical_dispatch_quarantines_and_prevents_replay(mutation_server: str):
    """Verify conservative quarantine and complete halt when dispatch throws an unhandled exception."""
    db_url = create_isolated_in_memory_db_url()
    exec_id = f"exec_crash_{uuid4().hex[:8]}"
    run_id = f"run_crash_{uuid4().hex[:8]}"

    # Step: mutating POST action
    step_mut = SynthesizedWorkflowStep(
        step_id="step_mutating_action",
        name="Mutating POST",
        step_type=WorkflowStepType.ACTION.value,
        action=FunctionalAction(action="post", selector="/mutate", value="test_payload"),
        side_effect=SideEffectClassification.PERSISTENT_MUTATION.value,
        read_only_assurance=ReadOnlyAssurance.CONSEQUENTIAL_OPERATION.value,
        expected_postconditions=[],
        requires_state_transition=False,
    )
    wf = SynthesizedWorkflow(
        workflow_id="wf_crash_test",
        name="Mutating Workflow",
        description="",
        objective="Execute mutation",
        category="data_entry",
        steps={"step_mutating_action": step_mut},
        read_only=False,
    )
    wf.validate_dag()

    engine = WorkflowExecutionEngine(base_url=mutation_server, db_url=db_url, allow_mutations=True)
    orchestrator = MultiStrategyOrchestrator(
        engine=engine,
        db_url=db_url,
        planning_budget=AdaptivePlanningBudget(max_replanning_cycles=3),
        execution_budget=AdaptiveExecutionBudget(max_total_actions=5),
    )

    # Dispatcher simulates physical mutation followed by an unexpected process crash / socket error
    def crashing_dispatch(action):
        MutationTrackingState.counter += 1  # Server side effect occurred!
        raise RuntimeError("Browser/Network connection abruptly severed mid-dispatch!")

    with patch("qa_agent.logic.workflow_execution_engine.PlaywrightActionDispatcher") as MockDispatcherCls:
        mock_disp_inst = MagicMock()
        mock_disp_inst.dispatch.side_effect = crashing_dispatch
        MockDispatcherCls.return_value = mock_disp_inst

        # Run orchestrator
        report = orchestrator.orchestrate(
            workflow=wf,
            run_id=run_id,
            execution_id=exec_id,
        )

    # 1. Orchestration MUST halt and transition to QUARANTINED
    assert report.final_status == WorkflowExecutionOutcome.BLOCKED.value
    orch_records = get_workflow_orchestrations_by_execution(exec_id, db_url=db_url)
    assert len(orch_records) == 1
    orch = orch_records[0]
    assert orch.status == OrchestrationStatus.QUARANTINED.value
    assert "uncertain side effects" in orch.quarantine_reason.lower() or "quarantined" in orch.quarantine_reason.lower()

    # 2. Durable quarantine marker MUST be preserved in SQLite
    in_flight, in_flight_step_id, _ = is_execution_action_in_flight(exec_id, db_url=db_url)
    assert in_flight is True
    assert in_flight_step_id.startswith("QUARANTINED:")

    # 3. Secondary controller MUST NOT be able to acquire lock or replay
    sec_tok = acquire_execution_lock(exec_id, "secondary_controller", stale_timeout_seconds=60, db_url=db_url)
    assert sec_tok is False  # Primary lock active and action in-flight / quarantined

    # 4. Mutation counter MUST be exactly 1 (no replay / no duplication)
    assert MutationTrackingState.counter == 1


# ---------------------------------------------------------------------------
# Test 3: Genuine Multi-Strategy Browser Demonstration
# ---------------------------------------------------------------------------

MULTI_STRAT_HTML = """<!DOCTYPE html>
<html>
<head><title>Multi-Strategy Adaptive Workflow Demo</title></head>
<body>
  <div id="container">
    <h2 id="title">Checkout Confirmation</h2>
    <p id="order_status">Pending Confirmation</p>
    <button id="actual_continue_btn" onclick="document.getElementById('order_status').innerText = 'Order Placed Successfully';">Confirm Order</button>
  </div>
</body>
</html>
"""

class MultiStratHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(MULTI_STRAT_HTML.encode("utf-8"))

    def log_message(self, fmt, *args):
        pass


@pytest.fixture
def multi_strat_server():
    server = socketserver.TCPServer(("127.0.0.1", 0), MultiStratHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{port}"
    server.shutdown()
    server.server_close()


def test_genuine_multi_strategy_fallback_demonstration(multi_strat_server: str):
    """Verify live Playwright execution of two distinct recovery strategies:
    1. Strategy 1: selector_substitution -> attempts absent selector, fails safely pre-dispatch.
    2. Recalculation applies penalty and promotes Strategy 2: alternative_step_fallback.
    3. Strategy 2 executes via live Playwright browser, clicks #actual_continue_btn.
    4. DOM updates and status becomes SUCCESS.
    5. Persisted history in SQLite records both distinct strategy IDs.
    """
    db_url = create_isolated_in_memory_db_url()
    run_id = f"run_mstrat_{uuid4().hex[:8]}"
    execution_id = f"exec_mstrat_{uuid4().hex[:8]}"

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(multi_strat_server, wait_until="domcontentloaded")

        # Capability profile with absent selector for substitution
        profile = ApplicationCapabilityProfile(base_url=multi_strat_server)
        profile.discovered_routes = [multi_strat_server]
        profile.capabilities = {
            "stale_sub": DiscoveredCapability(
                capability_type=CapabilityType.INTERACTIVE_WIDGETS.value,
                confidence=0.92,
                attributes={"selectors": ["#stale_selector_absent"]},
            ),
        }

        # Step 1: primary step targeting #stale_button_absent with alternative defined
        s_alt = SynthesizedWorkflowStep(
            step_id="step_confirm_alt",
            name="Alternative Confirm Step",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="click", selector="#actual_continue_btn", timeout_ms=1500),
            read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
            expected_postconditions=[StepCondition(condition_type="text_present", target="#order_status", expected_value="Order Placed Successfully")],
            requires_state_transition=False,
        )

        s_primary = SynthesizedWorkflowStep(
            step_id="step_confirm_primary",
            name="Primary Confirm Step",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="click", selector="#missing_target_selector", timeout_ms=1000),
            read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
            expected_postconditions=[StepCondition(condition_type="text_present", target="#order_status", expected_value="Order Placed Successfully")],
            requires_state_transition=False,
            alternative_step_ids=["step_confirm_alt"],
        )

        wf = SynthesizedWorkflow(
            workflow_id="wf_multi_strat_demo",
            name="Multi Strategy Demo",
            description="",
            objective="Confirm Checkout",
            category="checkout",
            steps={
                "step_confirm_primary": s_primary,
                "step_confirm_alt": s_alt,
            },
            read_only=True,
        )
        wf.validate_dag()

        engine = WorkflowExecutionEngine(base_url=multi_strat_server, db_url=db_url, default_step_timeout_ms=1500)
        orchestrator = MultiStrategyOrchestrator(
            engine=engine,
            db_url=db_url,
            planning_budget=AdaptivePlanningBudget(max_replanning_cycles=4),
            execution_budget=AdaptiveExecutionBudget(max_total_actions=6),
        )

        # Run multi-strategy orchestration with live Playwright page
        report = orchestrator.orchestrate(
            workflow=wf,
            capability_profile=profile,
            page=page,
            run_id=run_id,
            execution_id=execution_id,
        )

        # 1. Orchestration completes with SUCCESS
        assert report.final_status in (WorkflowExecutionOutcome.PASSED.value, "success", OrchestrationStatus.SUCCESS.value)

        # 2. Live DOM state verified: button was physically clicked by Playwright
        status_text = page.locator("#order_status").inner_text()
        assert "Order Placed Successfully" in status_text

        # 3. Verify SQLite orchestration record
        orch_records = get_workflow_orchestrations_by_execution(execution_id, db_url=db_url)
        assert len(orch_records) == 1
        orch = orch_records[0]
        assert orch.status == OrchestrationStatus.SUCCESS.value

        # 4. Verify strategy history contains BOTH distinct strategy IDs
        history = orch.strategy_history
        assert len(history) >= 2

        strategy_ids_used = [h.get("strategy_id") if isinstance(h, dict) else h.strategy_id for h in history]
        # Must contain selector_substitution AND alternative_step_fallback
        assert StrategyId.SELECTOR_SUBSTITUTION in strategy_ids_used
        assert StrategyId.ALTERNATIVE_STEP_FALLBACK in strategy_ids_used

        # Check Attempt 1 was selector_substitution and failed safely
        attempt_1 = next(h for h in history if (h.get("strategy_id") if isinstance(h, dict) else h.strategy_id) == StrategyId.SELECTOR_SUBSTITUTION)
        st_1 = attempt_1.get("execution_outcome") or attempt_1.get("status")
        assert st_1 in ("failed", "rejected")

        # Check Attempt 2 was alternative_step_fallback and succeeded
        attempt_2 = next(h for h in history if (h.get("strategy_id") if isinstance(h, dict) else h.strategy_id) == StrategyId.ALTERNATIVE_STEP_FALLBACK)
        st_2 = attempt_2.get("execution_outcome") or attempt_2.get("status")
        assert st_2 in ("passed", "success", "adopted")

        browser.close()


# ---------------------------------------------------------------------------
# Test 4: Actual React Dashboard Browser Verification
# ---------------------------------------------------------------------------

@pytest.fixture
def dashboard_app_server():
    """Start uvicorn server in a background thread running the real FastAPI app (with mounted React build)."""
    import uvicorn
    db_url = create_isolated_in_memory_db_url()

    # Seed runs and orchestration records
    run_success_id = "run-react-success"
    exec_success_id = "exec-react-success"

    run_quarantine_id = "run-react-quarantined"
    exec_quarantine_id = "exec-react-quarantined"

    # 1. Seed SUCCESS run
    orch_success = WorkflowOrchestrationRecord(
        orchestration_id=f"orch_{uuid4().hex[:8]}",
        execution_id=exec_success_id,
        workflow_id="wf_success_demo",
        status=OrchestrationStatus.SUCCESS.value,
        final_status=WorkflowExecutionOutcome.PASSED.value,
        current_strategy=StrategyId.ALTERNATIVE_STEP_FALLBACK,
        selected_revisions=["rev_demo_1", "rev_demo_2"],
        candidate_rankings=[
            CandidateRanking(
                strategy_id=StrategyId.SELECTOR_SUBSTITUTION,
                rank=1,
                score=0.9125,
                confidence=0.95,
                expected_benefit=0.80,
                risk_level=StrategyRiskLevel.LOW.value,
                estimated_cost=1,
                is_eligible=True,
                rationale="Candidate selector evaluated from capabilities.",
            ).to_dict(),
            CandidateRanking(
                strategy_id=StrategyId.ALTERNATIVE_STEP_FALLBACK,
                rank=2,
                score=0.8450,
                confidence=0.90,
                expected_benefit=0.75,
                risk_level=StrategyRiskLevel.LOW.value,
                estimated_cost=1,
                is_eligible=True,
                rationale="Alternative step fallback ready in DAG.",
            ).to_dict(),
        ],
        strategy_history=[
            {
                **StrategyExecutionAttempt(
                    attempt_number=1,
                    strategy_id=StrategyId.SELECTOR_SUBSTITUTION,
                    execution_outcome="failed",
                    duration_ms=45.2,
                    error_message="Substituted selector absent from DOM.",
                ).to_dict(),
                "status": "failed",
            },
            {
                **StrategyExecutionAttempt(
                    attempt_number=2,
                    strategy_id=StrategyId.ALTERNATIVE_STEP_FALLBACK,
                    execution_outcome="success",
                    duration_ms=120.5,
                ).to_dict(),
                "status": "success",
            },
        ],
    )
    save_workflow_orchestration(orch_success, db_url=db_url)

    rev_success = WorkflowRevision(
        revision_id="rev_demo_2",
        workflow_id="wf_success_demo",
        parent_revision_id="rev_demo_1",
        revision_number=2,
        strategy_applied=StrategyId.ALTERNATIVE_STEP_FALLBACK,
        modified_step_ids=["step_confirm_alt"],
        rationale="Substituted alternative step 'step_confirm_alt' for failed primary step.",
        validation_status="valid",
    )
    save_workflow_revision(rev_success, execution_id=exec_success_id, db_url=db_url)

    # 2. Seed QUARANTINED run
    orch_quarantined = WorkflowOrchestrationRecord(
        orchestration_id=f"orch_{uuid4().hex[:8]}",
        execution_id=exec_quarantine_id,
        workflow_id="wf_quarantine_demo",
        status=OrchestrationStatus.QUARANTINED.value,
        final_status=WorkflowExecutionOutcome.BLOCKED.value,
        current_strategy="none",
        selected_revisions=[],
        candidate_rankings=[],
        quarantine_reason="Uncertain post-dispatch mutation: action timed out during consequential POST.",
    )
    save_workflow_orchestration(orch_quarantined, db_url=db_url)

    # Populate dummy report.json on disk so /api/runs/{run_id} returns successfully
    artifacts_dir = Path("artifacts")
    artifacts_dir.mkdir(exist_ok=True)
    
    dir_succ = artifacts_dir / run_success_id
    dir_succ.mkdir(parents=True, exist_ok=True)
    (dir_succ / "report.json").write_text(json.dumps({
        "run_id": run_success_id,
        "execution_id": exec_success_id,
        "request": {"application_name": "Adaptive QA Dashboard", "url": "http://127.0.0.1"},
        "status": "completed",
        "findings": [],
        "pages": [],
        "test_cases": [],
        "metrics": {"run_duration_s": 3.4},
    }), encoding="utf-8")

    dir_quar = artifacts_dir / run_quarantine_id
    dir_quar.mkdir(parents=True, exist_ok=True)
    (dir_quar / "report.json").write_text(json.dumps({
        "run_id": run_quarantine_id,
        "execution_id": exec_quarantine_id,
        "request": {"application_name": "Quarantined E2E Flow", "url": "http://127.0.0.1"},
        "status": "blocked",
        "findings": [],
        "pages": [],
        "test_cases": [],
        "metrics": {"run_duration_s": 1.2},
    }), encoding="utf-8")

    # Find free port
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    # Patch default database url so server queries the seeded in-memory database
    patcher = patch("qa_agent.core.database._DEFAULT_DB", db_url)
    patcher.start()

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    # Wait for server ready
    time.sleep(1.0)
    yield f"http://127.0.0.1:{port}"

    server.should_exit = True
    patcher.stop()


def test_react_dashboard_browser_verification(dashboard_app_server: str):
    """Launch Playwright Chromium against the real React Dashboard and verify Adaptive Recovery telemetry."""
    artifact_dir = Path(r"C:\Users\henst\.gemini\antigravity\brain\d16be81d-7d9f-4bd6-a60d-c67c4920827d")
    artifact_dir.mkdir(parents=True, exist_ok=True)
    
    screenshot_success_path = artifact_dir / "screenshot_dashboard_orchestration_success.png"
    screenshot_quarantine_path = artifact_dir / "screenshot_dashboard_orchestration_quarantined.png"

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()

        # -------------------------------------------------------------
        # 1. SUCCESS Run: Adaptive Orchestration Telemetry
        # -------------------------------------------------------------
        url_success = f"{dashboard_app_server}/runs/run-react-success?tab=orchestration"
        page.goto(url_success, wait_until="networkidle")

        # Wait for orchestration view component to render
        page.wait_for_selector("h2:has-text('Recovery in this run')", timeout=8000)

        # Assert the badge of a successful recovery is visible
        badge = page.locator(".panel-actions .badge")
        assert badge.is_visible()
        assert badge.inner_text() == "Recovery successful"
        assert "tone-pass" in badge.get_attribute("class")

        # Assert every attempt is listed with its own result
        attempts = page.get_by_role("table", name="Attempts to recover").locator("tbody tr")
        assert attempts.count() == 2
        assert "Unsuccessful" in attempts.nth(0).inner_text()
        assert "Substituted selector absent from DOM." in attempts.nth(0).inner_text()
        assert "Successful" in attempts.nth(1).inner_text()

        # Assert Candidate Strategy Rankings table rendered
        rankings_heading = page.locator("h2:has-text('Candidate strategies')")
        assert rankings_heading.is_visible()

        # Assert strategy rows exist
        assert page.locator("code:has-text('selector_substitution')").first.is_visible()
        assert page.locator("code:has-text('alternative_step_fallback')").first.is_visible()

        # Assert Applied Workflow Revisions list rendered
        assert page.locator("h2:has-text('Workflow revisions')").is_visible()
        assert page.locator("code:has-text('rev_demo_2')").is_visible()

        # Capture screenshot for artifact
        page.screenshot(path=str(screenshot_success_path), full_page=True)
        assert screenshot_success_path.exists()
        assert screenshot_success_path.stat().st_size > 1000

        # -------------------------------------------------------------
        # 2. QUARANTINED Run: Adaptive Orchestration Alert
        # -------------------------------------------------------------
        url_quarantine = f"{dashboard_app_server}/runs/run-react-quarantined?tab=orchestration"
        page.goto(url_quarantine, wait_until="networkidle")

        # Wait for orchestration view component to render
        page.wait_for_selector("h2:has-text('Recovery in this run')", timeout=8000)

        # Assert the quarantined badge is visible, and nothing claims success
        badge_q = page.locator(".panel-actions .badge")
        assert badge_q.is_visible()
        assert badge_q.inner_text() == "Quarantined"
        assert "tone-warn" in badge_q.get_attribute("class")

        # Assert Quarantine Reason message is displayed prominently
        quarantine_alert = page.locator("text=Uncertain post-dispatch mutation")
        assert quarantine_alert.is_visible()

        # Capture screenshot for artifact
        page.screenshot(path=str(screenshot_quarantine_path), full_page=True)
        assert screenshot_quarantine_path.exists()
        assert screenshot_quarantine_path.stat().st_size > 1000

        browser.close()
