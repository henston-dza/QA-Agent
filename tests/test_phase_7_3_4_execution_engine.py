"""Integration and End-to-End Execution tests for Phase 7.3.4 WorkflowExecutionEngine.

Verifies:
- Deterministic DAG execution with mocked page and state verification.
- Live Playwright execution against an ephemeral local test HTTP server.
- Pure read-only observational steps execute with no side effects and confirmed read-only assurance.
- Execution reports and step records are durably persisted in SQLite.
"""
from __future__ import annotations

import http.server
import socket
import threading
import time
from pathlib import Path
import pytest

from qa_agent.core.database import (
    get_workflow_execution,
    get_workflow_step_executions,
)
from qa_agent.core.models import (
    ApplicationState,
    FunctionalAction,
    ReadOnlyAssurance,
    SideEffectClassification,
    StepCondition,
    SynthesizedWorkflow,
    SynthesizedWorkflowStep,
    WorkflowExecutionOutcome,
    WorkflowStepOutcome,
    WorkflowStepType,
)
from qa_agent.logic.workflow_execution_engine import (
    DAGScheduler,
    WorkflowExecutionEngine,
)


# ---------------------------------------------------------------------------
# Ephemeral Local HTTP Server for Live Playwright Testing
# ---------------------------------------------------------------------------

HTML_CONTENT = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <title>Autonomous QA Local Test Application</title>
</head>
<body>
    <header>
        <h1 id="title">Autonomous QA Platform</h1>
        <nav>
            <a id="nav-about" href="/about">About Us</a>
            <a id="nav-docs" href="/docs">Documentation</a>
        </nav>
    </header>
    <main>
        <p id="description">Production-ready autonomous AI software testing agent.</p>
        <div id="content-block">
            <span class="badge">Active</span>
        </div>
        <form id="search-form" action="/search" method="GET">
            <input id="search-input" name="q" type="text" placeholder="Search..." />
            <button id="search-submit" type="submit">Search</button>
        </form>
    </main>
    <footer>
        <p>&copy; 2026 Autonomous QA</p>
    </footer>
</body>
</html>
"""

ABOUT_HTML = """<!DOCTYPE html>
<html lang="en">
<head><title>About Us</title></head>
<body>
    <h1>About Autonomous QA</h1>
    <p>Engineered for high-integrity test synthesis and execution.</p>
    <a id="back-home" href="/">Back Home</a>
</body>
</html>
"""


class LocalTestHandler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/index.html"):
            body = HTML_CONTENT.encode("utf-8")
        elif self.path.startswith("/about"):
            body = ABOUT_HTML.encode("utf-8")
        else:
            body = HTML_CONTENT.encode("utf-8")

        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass  # Suppress console log spam during tests


@pytest.fixture(scope="module")
def local_server():
    """Start an ephemeral local HTTP server on a random free port."""
    # Find a free port
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    server = http.server.HTTPServer(("127.0.0.1", port), LocalTestHandler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    time.sleep(0.1)

    base_url = f"http://127.0.0.1:{port}"
    yield base_url
    server.shutdown()


@pytest.fixture
def temp_db(tmp_path: Path) -> str:
    db_file = tmp_path / "engine_test.db"
    return f"sqlite:///{db_file}"


# ---------------------------------------------------------------------------
# Unit / Mock Execution Tests
# ---------------------------------------------------------------------------

def test_engine_dag_validation_failure(temp_db: str):
    """Verify that a cycle in the workflow steps halts execution immediately with BLOCKED status."""
    s1 = SynthesizedWorkflowStep(
        step_id="s1",
        name="Step 1",
        step_type=WorkflowStepType.ACTION.value,
        action=FunctionalAction("navigate", value="http://127.0.0.1/"),
        prerequisites=["s2"],
    )
    s2 = SynthesizedWorkflowStep(
        step_id="s2",
        name="Step 2",
        step_type=WorkflowStepType.ACTION.value,
        action=FunctionalAction("navigate", value="http://127.0.0.1/"),
        prerequisites=["s1"],
    )
    wf = SynthesizedWorkflow(
        workflow_id="wf_cycle",
        name="Cycle Workflow",
        description="Invalid cycle",
        objective="Test cycle detection",
        category="testing",
        steps={"s1": s1, "s2": s2},
    )

    engine = WorkflowExecutionEngine(base_url="http://127.0.0.1", db_url=temp_db)
    report = engine.execute_workflow(wf, page=None)

    assert report.status == WorkflowExecutionOutcome.BLOCKED.value
    assert any("dag validation failed" in n.lower() for n in report.notes)

    # Durable persistence check
    saved = get_workflow_execution(report.execution_id, db_url=temp_db)
    assert saved is not None
    assert saved["status"] == WorkflowExecutionOutcome.BLOCKED.value


def test_engine_safety_gate_blocks_step(temp_db: str):
    """Verify that an unsafe step is blocked and recorded in DB, halting downstream prerequisites."""
    unsafe_step = SynthesizedWorkflowStep(
        step_id="step_logout",
        name="Trigger Logout",
        step_type=WorkflowStepType.ACTION.value,
        action=FunctionalAction("navigate", value="http://127.0.0.1/logout"),
        side_effect=SideEffectClassification.PERSISTENT_MUTATION.value,
    )
    downstream_step = SynthesizedWorkflowStep(
        step_id="step_after",
        name="After Logout",
        step_type=WorkflowStepType.OBSERVATION.value,
        action=FunctionalAction("assert_visible", selector="body"),
        prerequisites=["step_logout"],
    )
    wf = SynthesizedWorkflow(
        workflow_id="wf_unsafe",
        name="Unsafe Workflow",
        description="Workflow with logout",
        objective="Test safety blocking",
        category="testing",
        steps={"step_logout": unsafe_step, "step_after": downstream_step},
    )

    engine = WorkflowExecutionEngine(base_url="http://127.0.0.1", db_url=temp_db)
    report = engine.execute_workflow(wf, page=None)

    assert report.status == WorkflowExecutionOutcome.BLOCKED.value
    assert report.blocked_steps >= 1

    steps = get_workflow_step_executions(report.execution_id, db_url=temp_db)
    assert len(steps) >= 1
    step_dict = {s["step_id"]: s for s in steps}
    assert step_dict["step_logout"]["safety_decision"] == "blocked"
    assert "destructive" in step_dict["step_logout"]["safety_reason"].lower() or "blocked" in step_dict["step_logout"]["safety_reason"].lower()


# ---------------------------------------------------------------------------
# Live Playwright Integration Tests
# ---------------------------------------------------------------------------

def test_live_playwright_workflow_execution(local_server: str, temp_db: str):
    """Run a multi-step synthesized workflow against a live local test server with Playwright."""
    step1 = SynthesizedWorkflowStep(
        step_id="step_1_nav",
        name="Navigate Home",
        step_type=WorkflowStepType.NAVIGATION.value,
        action=FunctionalAction("navigate", value=local_server),
        prerequisites=[],
        side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
        expected_postconditions=[
            StepCondition("url_matches", target=local_server),
            StepCondition("element_visible", target="h1#title"),
        ],
    )

    step2 = SynthesizedWorkflowStep(
        step_id="step_2_observe",
        name="Observe Title and Links",
        step_type=WorkflowStepType.OBSERVATION.value,
        action=FunctionalAction("assert_visible", selector="h1#title"),
        prerequisites=["step_1_nav"],
        side_effect=SideEffectClassification.NO_INTERACTION.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
        expected_postconditions=[
            StepCondition("text_present", target="h1#title", expected_value="Autonomous QA Platform"),
            StepCondition("element_count", target="nav a", expected_value=2),
            StepCondition("attribute_equals", target="a#nav-about", expected_value="/about", description="href"),
        ],
    )

    step3 = SynthesizedWorkflowStep(
        step_id="step_3_nav_about",
        name="Navigate to About",
        step_type=WorkflowStepType.ACTION.value,
        action=FunctionalAction("click", selector="a#nav-about"),
        target="/about",
        prerequisites=["step_2_observe"],
        requires_state_transition=True,
        side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
        expected_postconditions=[
            StepCondition("text_present", target="body", expected_value="About Autonomous QA"),
        ],
    )

    wf = SynthesizedWorkflow(
        workflow_id="wf_live_local",
        name="Live Local Multi-Step Workflow",
        description="Navigates and observes elements on local HTTP fixture",
        objective="Verify live Playwright execution of multi-step workflow DAG",
        category="informational",
        steps={"step_1_nav": step1, "step_2_observe": step2, "step_3_nav_about": step3},
    )

    engine = WorkflowExecutionEngine(
        base_url=local_server,
        db_url=temp_db,
        allow_mutations=False,
        default_step_timeout_ms=5000,
    )

    report = engine.execute_with_browser(
        workflow=wf,
        target_url=local_server,
        run_id="run_live_test",
        execution_id="exec_live_test",
        headless=True,
    )

    assert report.status == WorkflowExecutionOutcome.PASSED.value
    assert report.total_steps == 3
    assert report.passed_steps == 3
    assert report.failed_steps == 0
    assert report.blocked_steps == 0
    assert report.execution_order == ["step_1_nav", "step_2_observe", "step_3_nav_about"]

    # Verify durability in database
    db_report = get_workflow_execution("exec_live_test", db_url=temp_db)
    assert db_report is not None
    assert db_report["status"] == "passed"
    assert db_report["passed_steps"] == 3

    db_steps = get_workflow_step_executions("exec_live_test", db_url=temp_db)
    assert len(db_steps) == 3
    for s in db_steps:
        assert s["status"] == "passed"
        assert s["safety_decision"] == "approved"
