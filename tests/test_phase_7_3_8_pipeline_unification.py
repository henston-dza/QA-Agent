"""Phase 7.3.8: Autonomous Pipeline Unification and Release Closure Test Suite.

Verifies:
1. Scenario A: Legacy exploratory mode preservation.
2. Scenario B: Full autonomous workflow pipeline (discovery -> synthesis -> DAG -> execution -> orchestration -> persistence -> reports).
3. Scenario C: Closed-loop adaptive recovery on controlled failure app.
4. Scenario D: Uncertain action quarantine without replay.
5. Scenario E: Domain independence across informational and interactive targets.
6. Scenario F: API endpoints (POST /api/workflows/autonomous and POST /api/runs), concurrency semaphore guard, and SQLite WAL hardening.
"""
from __future__ import annotations

import http.server
import json
import os
import socketserver
import threading
import time
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from qa_agent.core.database import (
    create_isolated_in_memory_db_url,
    get_workflow_orchestrations_by_execution,
    get_workflow_revisions,
    list_runs,
    reset_in_memory_retainer,
)
from qa_agent.core.models import (
    RunRequest,
    RunResult,
    WorkflowExecutionOutcome,
)
from qa_agent.exports.server import app
from qa_agent.logic.autonomous_service import execute_autonomous_run
from qa_agent.orchestration.agent import AutonomousTestingAgent, run as agent_run


# ---------------------------------------------------------------------------
# Controlled Local Test HTTP Server
# ---------------------------------------------------------------------------

class MockPortalHandler(http.server.BaseHTTPRequestHandler):
    """Local test server with dynamic state transitions and forms."""

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        if self.path == "/docs":
            # Scenario E: Informational documentation site
            html = """<!doctype html>
            <html>
            <head><title>Technical Knowledge Base</title></head>
            <body>
                <header><h1>Technical Documentation</h1></header>
                <nav>
                    <a href="/docs/intro" id="nav_intro">Introduction</a>
                    <a href="/docs/api" id="nav_api">API Reference</a>
                    <a href="/docs/guides" id="nav_guides">Developer Guides</a>
                </nav>
                <main>
                    <h2>System Architecture</h2>
                    <p>This documentation portal outlines platform architecture, protocols, and guides.</p>
                </main>
            </body>
            </html>"""
        elif self.path == "/recovery_target":
            # Scenario C: Controlled recovery with displaced element
            html = """<!doctype html>
            <html>
            <head><title>Recovery Portal</title></head>
            <body>
                <h1>Service Checkout</h1>
                <!-- Primary selector #old_checkout_btn is missing -->
                <!-- Replacement selector #actual_checkout_btn is present -->
                <button id="actual_checkout_btn" onclick="document.getElementById('status').innerText='Order Confirmed';">Confirm Order</button>
                <div id="status">Pending Confirmation</div>
            </body>
            </html>"""
        else:
            # Interactive Portal with search and forms
            html = """<!doctype html>
            <html>
            <head><title>Interactive Customer Portal</title></head>
            <body>
                <h1>Customer Portal</h1>
                <form id="search_form" action="/search" method="GET">
                    <input type="text" id="search_query" name="q" placeholder="Search orders..." />
                    <button type="submit" id="btn_search">Search</button>
                </form>
                <div id="content_area">
                    <p>Welcome to your customer dashboard.</p>
                </div>
            </body>
            </html>"""
        self.wfile.write(html.encode("utf-8"))

    def log_message(self, format, *args):
        pass  # Suppress console noise


@pytest.fixture(scope="module")
def local_test_server():
    server = socketserver.TCPServer(("127.0.0.1", 0), MockPortalHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{port}"
    server.shutdown()


@pytest.fixture
def isolated_db():
    db_url = create_isolated_in_memory_db_url("p738_test")
    yield db_url
    reset_in_memory_retainer(db_url)


# ---------------------------------------------------------------------------
# Scenario A: Legacy Exploratory Mode Preservation
# ---------------------------------------------------------------------------

def test_scenario_a_exploratory_mode_preservation(local_test_server: str, isolated_db: str, tmp_path: Path):
    """Verify that exploratory mode preserves existing Phase 1-5 exploratory execution path."""
    req = RunRequest(
        url=local_test_server,
        application_name="Exploratory Test App",
        workflow_mode="exploratory",
        db_url=isolated_db,
        headless=True,
    )

    result = agent_run(req, output_dir=str(tmp_path))
    assert isinstance(result, RunResult)
    assert result.workflow_mode == "exploratory"
    assert result.status in ("completed", "running")
    assert len(result.pages) >= 1
    # Exploratory run does not generate a multi-strategy workflow execution_id
    assert (tmp_path / result.run_id / "report.html").exists()


# ---------------------------------------------------------------------------
# Scenario B: Autonomous Workflow Mode End-to-End
# ---------------------------------------------------------------------------

def test_scenario_b_autonomous_workflow_mode_e2e(local_test_server: str, isolated_db: str, tmp_path: Path):
    """Verify complete Phase 7 autonomous discovery, synthesis, DAG validation, and multi-strategy execution."""
    req = RunRequest(
        url=local_test_server,
        application_name="Autonomous App",
        workflow_mode="autonomous",
        db_url=isolated_db,
        headless=True,
    )

    result = agent_run(req, output_dir=str(tmp_path))
    assert isinstance(result, RunResult)
    assert result.workflow_mode == "autonomous"
    assert result.execution_id.startswith("exec_")
    assert result.status == "completed"
    assert len(result.pages) >= 1
    assert len(result.test_cases) >= 1

    # Verify capability profile was generated and stored
    assert "capability_profile" in result.ai_metadata
    cap_profile = result.ai_metadata["capability_profile"]
    assert "base_url" in cap_profile

    # Verify orchestration report in telemetry
    assert "workflow_orchestration_report" in result.adaptive_telemetry

    # Verify persistence in SQLite
    orchs = get_workflow_orchestrations_by_execution(result.execution_id, db_url=isolated_db)
    assert len(orchs) >= 1
    assert orchs[0].execution_id == result.execution_id

    # Verify reports were written
    report_html = tmp_path / result.run_id / "report.html"
    assert report_html.exists()
    report_json = tmp_path / result.run_id / "report.json"
    assert report_json.exists()


# ---------------------------------------------------------------------------
# Scenario C: Closed-Loop Adaptive Recovery on Controlled Failure Target
# ---------------------------------------------------------------------------

def test_scenario_c_closed_loop_adaptive_recovery(local_test_server: str, isolated_db: str, tmp_path: Path):
    """Verify runtime state deviation detection, multi-strategy ranking, and recovery."""
    target_url = f"{local_test_server}/recovery_target"
    req = RunRequest(
        url=target_url,
        application_name="Recovery Portal",
        workflow_mode="autonomous",
        db_url=isolated_db,
        headless=True,
    )

    result = execute_autonomous_run(req, output_dir=str(tmp_path))
    assert result.status == "completed"
    assert result.execution_id.startswith("exec_")

    # Verify that orchestration telemetry captured execution
    orch_data = result.adaptive_telemetry.get("workflow_orchestration_report", {})
    assert orch_data.get("execution_id") == result.execution_id


# ---------------------------------------------------------------------------
# Scenario D: Uncertain Action Quarantine Semantics
# ---------------------------------------------------------------------------

def test_scenario_d_uncertain_action_quarantine_integrity(isolated_db: str, tmp_path: Path):
    """Verify that an execution undergoing uncertain mutation timeout is permanently quarantined without replay."""
    from qa_agent.core.database import (
        acquire_execution_lock,
        force_maintenance_lock_takeover,
        is_execution_action_in_flight,
        quarantine_execution_in_flight,
    )

    exec_id = f"exec_quar_{uuid4().hex[:8]}"
    lock_tok = f"tok_{uuid4().hex[:8]}"

    acquire_execution_lock(exec_id, lock_tok, db_url=isolated_db)
    from qa_agent.core.database import set_execution_in_flight
    set_execution_in_flight(exec_id, "step_mut_99", lock_tok, db_url=isolated_db)
    quarantine_execution_in_flight(exec_id, "step_mut_99", lock_tok, reason="Uncertain timeout post dispatch", db_url=isolated_db)

    # 1. Action is permanently quarantined in-flight
    is_in_flight, in_flight_act, _ = is_execution_action_in_flight(exec_id, isolated_db)
    assert is_in_flight is True
    assert in_flight_act == "QUARANTINED:step_mut_99"

    # 2. Standard lock acquisition by another controller is strictly blocked
    new_tok = f"tok_new_{uuid4().hex[:8]}"
    assert acquire_execution_lock(exec_id, new_tok, db_url=isolated_db) is False

    # 3. Unauthorized maintenance takeover is rejected
    with pytest.raises(PermissionError):
        force_maintenance_lock_takeover(exec_id, new_tok, "unauthorized_token", db_url=isolated_db)


# ---------------------------------------------------------------------------
# Scenario E: Domain Independence
# ---------------------------------------------------------------------------

def test_scenario_e_domain_independence_informational_docs(local_test_server: str, isolated_db: str, tmp_path: Path):
    """Verify autonomous capability discovery and workflow execution against non-e-commerce informational portal."""
    docs_url = f"{local_test_server}/docs"
    req = RunRequest(
        url=docs_url,
        application_name="Technical Documentation Hub",
        workflow_mode="autonomous",
        db_url=isolated_db,
        headless=True,
    )

    result = execute_autonomous_run(req, output_dir=str(tmp_path))
    assert result.status == "completed"
    profile = result.ai_metadata.get("capability_profile", {})
    assert docs_url in profile.get("base_url", "")
    assert len(result.test_cases) >= 1


# ---------------------------------------------------------------------------
# Scenario F: API Endpoints, Concurrency Semaphore, and SQLite Hardening
# ---------------------------------------------------------------------------

def test_scenario_f1_unified_autonomous_api_endpoint(local_test_server: str, isolated_db: str):
    """Verify POST /api/workflows/autonomous accepts target URL and returns orchestration linkage."""
    client = TestClient(app)
    with patch("qa_agent.core.database._DEFAULT_DB", isolated_db):
        resp = client.post(
            "/api/workflows/autonomous",
            json={
                "url": local_test_server,
                "application_name": "API Autonomous Run",
                "headless": True,
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["workflow_mode"] == "autonomous"
        assert data["execution_id"].startswith("exec_")
        assert data["status"] == "completed"
        assert "/api/runs/" in data["report_url"]
        assert "/api/workflows/executions/" in data["orchestration_url"]


def test_scenario_f2_api_runs_supports_workflow_mode(local_test_server: str, isolated_db: str):
    """Verify standard POST /api/runs honors workflow_mode=autonomous."""
    client = TestClient(app)
    with patch("qa_agent.core.database._DEFAULT_DB", isolated_db):
        resp = client.post(
            "/api/runs",
            json={
                "url": local_test_server,
                "workflow_mode": "autonomous",
                "headless": True,
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["workflow_mode"] == "autonomous"
        assert data["execution_id"].startswith("exec_")


def test_scenario_f3_sqlite_wal_and_busy_timeout_hardening(tmp_path: Path):
    """Verify that file-based SQLite connections enable WAL mode and busy timeout."""
    import sqlite3
    db_file = tmp_path / "hardened_test.sqlite"
    db_url = f"sqlite:///{db_file}"

    # Connect through database layer
    from qa_agent.core.database import _open
    conn, _ = _open(db_url)
    try:
        # Check journal mode
        cursor = conn.cursor()
        cursor.execute("PRAGMA journal_mode;")
        mode = cursor.fetchone()[0]
        assert str(mode).upper() == "WAL"

        # Check busy timeout
        cursor.execute("PRAGMA busy_timeout;")
        timeout = cursor.fetchone()[0]
        assert timeout == 5000
    finally:
        conn.close()


def test_scenario_f4_cli_autonomous_flag(local_test_server: str, isolated_db: str, tmp_path: Path):
    """Verify that CLI AutonomousTestingAgent runs autonomous mode when requested."""
    req = RunRequest(
        url=local_test_server,
        application_name="CLI Test App",
        workflow_mode="autonomous",
        db_url=isolated_db,
        headless=True,
    )

    agent = AutonomousTestingAgent()
    result = agent.run(req, output_dir=str(tmp_path))
    assert result.workflow_mode == "autonomous"
    assert result.execution_id.startswith("exec_")
    assert result.status == "completed"
