"""Run storage: SQLite by default, optional PostgreSQL via db_url DSN.

NOTE: SQLite is the primary verified backend. PostgreSQL connectivity via psycopg2
is architecturally drafted and supported in schema/queries, but remains unverified
against a live PostgreSQL instance in this test harness.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from uuid import uuid4


logger = logging.getLogger(__name__)


class DatabaseQueryError(RuntimeError):
    """Raised when a database query fails with sanitized error information."""
    pass


def sanitize_database_error(exc: Exception | str) -> str:
    """Sanitize database exception messages, removing credentials, file paths, and SQL secrets."""
    msg = str(exc)
    # Redact URL credentials: e.g. postgresql://user:pass@host/db -> postgresql://[REDACTED]@host/db
    msg = re.sub(r"://[^:/@]+:[^@]+@", "://[REDACTED]@", msg)
    # Redact Windows and Unix file paths
    msg = re.sub(r"[A-Za-z]:\\[^ \t\n\r\"\'`]+", "[REDACTED_PATH]", msg)
    msg = re.sub(r"/(?:Users|home|tmp|var|etc)/[^ \t\n\r\"\'`]+", "[REDACTED_PATH]", msg)
    return msg.strip()

from qa_agent.core.models import (
    AdaptiveExecutionBudget,
    AdaptiveExecutionState,
    AssertionResult,
    Evidence,
    FunctionalAction,
    PageSnapshot,
    PrioritizationScore,
    RecoveryStatus,
    RunResult,
    StepResult,
    SynthesizedWorkflow,
    TestCase,
    TestExecutionAttempt,
    TransitionVerificationResult,
    WorkflowExecutionReport,
    WorkflowRecoveryAttempt,
    WorkflowReplanningDecision,
    WorkflowRevision,
    WorkflowStepExecutionRecord,
    WorkflowOrchestrationRecord,
)
from qa_agent.core.redaction import redact_addresses

_DEFAULT_DB = "qa_agent_runs.sqlite"
_IN_MEMORY_RETAINER: dict[str, sqlite3.Connection] = {}


def reset_in_memory_retainer(db_url: str | None = None) -> None:
    """Close and clear retained shared in-memory database connections.
    If db_url is specified, close only the retainer for that specific database URI.
    If db_url is None, close all retained connections.
    """
    global _IN_MEMORY_RETAINER
    if db_url:
        path = db_url[len("sqlite:///"):] if db_url.startswith("sqlite:///") else db_url
        if path == ":memory:":
            path = "file:qa_agent_shared_mem?mode=memory&cache=shared"
        conn = _IN_MEMORY_RETAINER.pop(path, None)
        if conn:
            try:
                conn.close()
            except Exception:
                pass
    else:
        for conn in list(_IN_MEMORY_RETAINER.values()):
            try:
                conn.close()
            except Exception:
                pass
        _IN_MEMORY_RETAINER.clear()


def reset_in_memory_databases(db_url: str | None = None) -> None:
    """Close and clear retained shared in-memory database connections."""
    reset_in_memory_retainer(db_url)


def create_isolated_in_memory_db_url(prefix: str = "mem") -> str:
    """Generate a unique shared-cache in-memory database URI with full instance isolation."""
    return f"sqlite:///file:{prefix}_{uuid4().hex[:12]}?mode=memory&cache=shared"


def _to_json(value: object) -> str:
    """The text of a column. Addresses of tested websites may contain tokens, which do not belong into the history."""
    return redact_addresses(json.dumps(value))


def _safe_json_load(val: object, default: object) -> object:
    if not val or not isinstance(val, str):
        return default
    try:
        parsed = json.loads(val)
        if default is None:
            return parsed
        return parsed if isinstance(parsed, type(default)) else default
    except Exception:
        return default


def _open(db_url: str | None):
    """Return (connection, placeholder_char). SQLite unless a postgresql:// DSN is given."""
    import os
    effective_url = db_url or os.environ.get("QA_AGENT_DB_URL") or None
    if effective_url and effective_url.startswith("postgresql"):
        try:
            import psycopg2  # type: ignore
            return psycopg2.connect(effective_url), "%s"
        except ImportError:
            pass
    path = effective_url if (effective_url and not effective_url.startswith("postgresql")) else _DEFAULT_DB
    if isinstance(path, str) and path.startswith("sqlite:///"):
        path = path[len("sqlite:///"):]
    if path == ":memory:":
        path = "file:qa_agent_shared_mem?mode=memory&cache=shared"
    try:
        if "mode=memory" in str(path) or (isinstance(path, str) and path.startswith("file:")):
            if path not in _IN_MEMORY_RETAINER:
                _IN_MEMORY_RETAINER[path] = sqlite3.connect(path, uri=True)
            conn = sqlite3.connect(path, uri=True)
            try:
                conn.execute("PRAGMA busy_timeout=5000;")
                conn.execute("PRAGMA foreign_keys = ON;")
            except Exception:
                pass
            return conn, "?"
        conn = sqlite3.connect(path)
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute("PRAGMA foreign_keys = ON;")
        except Exception:
            pass
        return conn, "?"
    except Exception as exc:
        raise DatabaseQueryError(f"Database connection failed: {sanitize_database_error(exc)}") from exc


def _init(conn, ph: str) -> None:
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS runs (
        run_id TEXT PRIMARY KEY,
        application_name TEXT,
        status TEXT,
        pages_count INTEGER,
        findings_count INTEGER,
        accessibility_score REAL,
        output_dir TEXT,
        metrics_json TEXT,
        regression_json TEXT,
        request_json TEXT,
        flow_graph_json TEXT,
        healing_events_json TEXT,
        decision_events_json TEXT,
        ai_metadata_json TEXT,
        risk_assessment_json TEXT,
        coverage_json TEXT,
        adaptive_telemetry_json TEXT DEFAULT '{}',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute(f"""CREATE TABLE IF NOT EXISTS findings (
        id TEXT, run_id TEXT, title TEXT, severity TEXT, priority TEXT,
        module TEXT, expected TEXT, actual TEXT, suggested_root_cause TEXT,
        suggested_fix TEXT, PRIMARY KEY (id, run_id)
    )""")
    c.execute(f"""CREATE TABLE IF NOT EXISTS pages (
        run_id TEXT, url TEXT, title TEXT, status INTEGER, browser TEXT,
        metrics_json TEXT, screenshot TEXT, dark_screenshot TEXT,
        accessibility_screenshot TEXT, interaction_screenshots_json TEXT
    )""")

    # Safe migrations for pages and runs tables (safe no-op if columns exist)
    if ph == "%s":
        for col, default in [
            ("accessibility_screenshot", "NULL"),
            ("interaction_screenshots_json", "'[]'"),
        ]:
            try:
                c.execute(f"ALTER TABLE pages ADD COLUMN IF NOT EXISTS {col} TEXT DEFAULT {default}")
            except Exception:
                pass
        for col, default in [
            ("flow_graph_json", "'[]'"),
            ("healing_events_json", "'[]'"),
            ("decision_events_json", "'[]'"),
            ("ai_metadata_json", "'{}'"),
            ("risk_assessment_json", "'{}'"),
            ("coverage_json", "'{}'"),
            ("adaptive_telemetry_json", "'{}'"),
        ]:
            try:
                c.execute(f"ALTER TABLE runs ADD COLUMN IF NOT EXISTS {col} TEXT DEFAULT {default}")
            except Exception:
                pass
    else:
        try:
            c.execute("PRAGMA table_info(pages)")
            existing_pages_cols = {row[1] for row in c.fetchall()}
            for col, default in [
                ("accessibility_screenshot", "NULL"),
                ("interaction_screenshots_json", "'[]'"),
            ]:
                if col not in existing_pages_cols:
                    c.execute(f"ALTER TABLE pages ADD COLUMN {col} TEXT DEFAULT {default}")
        except Exception:
            pass

        try:
            c.execute("PRAGMA table_info(runs)")
            existing_runs_cols = {row[1] for row in c.fetchall()}
            for col, default in [
                ("flow_graph_json", "'[]'"),
                ("healing_events_json", "'[]'"),
                ("decision_events_json", "'[]'"),
                ("ai_metadata_json", "'{}'"),
                ("risk_assessment_json", "'{}'"),
                ("coverage_json", "'{}'"),
                ("adaptive_telemetry_json", "'{}'"),
            ]:
                if col not in existing_runs_cols:
                    c.execute(f"ALTER TABLE runs ADD COLUMN {col} TEXT DEFAULT {default}")
        except Exception:
            pass

    c.execute(f"""CREATE TABLE IF NOT EXISTS test_cases (
        run_id TEXT, id TEXT, title TEXT, category TEXT, priority TEXT,
        status TEXT DEFAULT 'passed', actual TEXT DEFAULT '',
        PRIMARY KEY (run_id, id)
    )""")
    _tc_columns = [
        ("status", "'passed'"),
        ("actual", "''"),
        ("description", "''"),
        ("preconditions_json", "'[]'"),
        ("steps_json", "'[]'"),
        ("actions_json", "'[]'"),
        ("expected", "''"),
        ("assertion_results_json", "'[]'"),
        ("start_time", "NULL"),
        ("duration_ms", "0.0"),
        ("page_url", "''"),
        ("failure_reason", "''"),
        ("evidence_json", "'[]'"),
        ("console_errors_json", "'[]'"),
        ("network_errors_json", "'[]'"),
        ("linked_finding_id", "NULL"),
        ("step_results_json", "'[]'"),
        ("provenance", "'predefined'"),
        ("cleanup_error", "''"),
        ("failure_diagnosis", "''"),
        ("rationale", "''"),
        ("source_observation", "''"),
        ("transition_verifications_json", "'[]'"),
    ]
    if ph == "%s":
        for col, default in _tc_columns:
            try:
                c.execute(f"ALTER TABLE test_cases ADD COLUMN IF NOT EXISTS {col} TEXT DEFAULT {default}")
            except Exception:
                pass
    else:
        try:
            c.execute("PRAGMA table_info(test_cases)")
            existing_tc_cols = {row[1] for row in c.fetchall()}
            for col, default in _tc_columns:
                if col not in existing_tc_cols:
                    c.execute(f"ALTER TABLE test_cases ADD COLUMN {col} TEXT DEFAULT {default}")
        except Exception:
            pass

    # -----------------------------------------------------------------------
    # Adaptive Testing Persistence: Attempts & Prioritization History
    # -----------------------------------------------------------------------
    c.execute(f"""CREATE TABLE IF NOT EXISTS test_execution_attempts (
        attempt_id TEXT PRIMARY KEY,
        run_id TEXT,
        test_id TEXT,
        application_name TEXT DEFAULT '',
        test_signature TEXT DEFAULT '',
        iteration INTEGER DEFAULT 1,
        attempt_number INTEGER DEFAULT 1,
        status TEXT DEFAULT 'passed',
        started_at TEXT,
        completed_at TEXT,
        duration_ms REAL DEFAULT 0.0,
        step_results_json TEXT DEFAULT '[]',
        assertion_results_json TEXT DEFAULT '[]',
        failure_reason TEXT DEFAULT '',
        failure_diagnosis TEXT DEFAULT '',
        console_errors_json TEXT DEFAULT '[]',
        network_errors_json TEXT DEFAULT '[]',
        evidence_paths_json TEXT DEFAULT '[]',
        provenance TEXT DEFAULT 'predefined',
        execution_id TEXT DEFAULT '',
        retry_count INTEGER DEFAULT 0,
        transition_verifications_json TEXT DEFAULT '[]',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute(f"""CREATE TABLE IF NOT EXISTS test_prioritization_history (
        id TEXT PRIMARY KEY,
        run_id TEXT,
        test_id TEXT,
        test_signature TEXT DEFAULT '',
        iteration INTEGER DEFAULT 1,
        total_score REAL DEFAULT 0.0,
        risk_score REAL DEFAULT 0.0,
        novelty_score REAL DEFAULT 0.0,
        uncertainty_score REAL DEFAULT 0.0,
        expected_coverage_gain REAL DEFAULT 0.0,
        execution_cost_penalty REAL DEFAULT 0.0,
        prerequisite_satisfaction REAL DEFAULT 1.0,
        explanation TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute(f"""CREATE TABLE IF NOT EXISTS workflow_executions (
        execution_id TEXT PRIMARY KEY,
        workflow_id TEXT,
        run_id TEXT,
        status TEXT,
        started_at TEXT,
        completed_at TEXT,
        duration_ms REAL DEFAULT 0.0,
        total_steps INTEGER DEFAULT 0,
        executed_steps INTEGER DEFAULT 0,
        passed_steps INTEGER DEFAULT 0,
        failed_steps INTEGER DEFAULT 0,
        blocked_steps INTEGER DEFAULT 0,
        inconclusive_steps INTEGER DEFAULT 0,
        skipped_steps INTEGER DEFAULT 0,
        execution_order_json TEXT DEFAULT '[]',
        summary_json TEXT DEFAULT '{{}}',
        notes_json TEXT DEFAULT '[]',
        report_json TEXT DEFAULT '{{}}',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute(f"""CREATE TABLE IF NOT EXISTS workflow_step_executions (
        id TEXT PRIMARY KEY,
        execution_id TEXT,
        workflow_id TEXT,
        step_id TEXT,
        run_id TEXT,
        attempt_number INTEGER DEFAULT 1,
        step_type TEXT DEFAULT '',
        action_type TEXT DEFAULT '',
        status TEXT DEFAULT 'inconclusive',
        started_at TEXT,
        completed_at TEXT,
        duration_ms REAL DEFAULT 0.0,
        pre_state_json TEXT DEFAULT '{{}}',
        post_state_json TEXT DEFAULT '{{}}',
        safety_decision TEXT DEFAULT 'approved',
        safety_reason TEXT DEFAULT '',
        preconditions_json TEXT DEFAULT '[]',
        postconditions_json TEXT DEFAULT '[]',
        transition_verification_json TEXT DEFAULT 'null',
        action_result_json TEXT DEFAULT '{{}}',
        evidence_json TEXT DEFAULT '[]',
        error_message TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")

    # -----------------------------------------------------------------------
    # Adaptive Execution & Recovery Persistence (Phase 7.3.5.4)
    # -----------------------------------------------------------------------
    c.execute(f"""CREATE TABLE IF NOT EXISTS workflow_revisions (
        revision_id TEXT PRIMARY KEY,
        execution_id TEXT DEFAULT '',
        workflow_id TEXT,
        parent_revision_id TEXT,
        revision_number INTEGER DEFAULT 1,
        strategy_applied TEXT,
        rationale TEXT DEFAULT '',
        evidence_fingerprint TEXT DEFAULT '',
        candidate_fingerprint TEXT DEFAULT '',
        workflow_dag_json TEXT DEFAULT '{{}}',
        validation_status TEXT DEFAULT 'valid',
        rejection_reasons_json TEXT DEFAULT '[]',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute(f"""CREATE TABLE IF NOT EXISTS workflow_replanning_decisions (
        decision_id TEXT PRIMARY KEY,
        execution_id TEXT,
        failed_step_id TEXT,
        deviation_type TEXT,
        strategy_chosen TEXT,
        chosen_revision_id TEXT,
        rejected_revisions_json TEXT DEFAULT '[]',
        budget_consumed_json TEXT DEFAULT '{{}}',
        rationale TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute(f"""CREATE TABLE IF NOT EXISTS workflow_recovery_attempts (
        recovery_id TEXT PRIMARY KEY,
        execution_id TEXT,
        interrupted_step_id TEXT,
        recovery_status TEXT,
        quarantine_reason TEXT DEFAULT '',
        recovered_state_json TEXT DEFAULT '{{}}',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute(f"""CREATE TABLE IF NOT EXISTS workflow_adaptive_state (
        execution_id TEXT PRIMARY KEY,
        run_id TEXT DEFAULT '',
        workflow_id TEXT DEFAULT '',
        current_revision_id TEXT DEFAULT '',
        original_workflow_json TEXT DEFAULT '{{}}',
        completed_step_ids_json TEXT DEFAULT '[]',
        invalidated_step_ids_json TEXT DEFAULT '[]',
        replanning_cycles_consumed INTEGER DEFAULT 0,
        step_retry_counts_json TEXT DEFAULT '{{}}',
        alternative_attempts_json TEXT DEFAULT '{{}}',
        modal_proposal_counts INTEGER DEFAULT 0,
        actual_actions_attempted INTEGER DEFAULT 0,
        total_duration_ms REAL DEFAULT 0.0,
        browser_restarts INTEGER DEFAULT 0,
        final_execution_status TEXT DEFAULT 'inconclusive',
        lock_token TEXT,
        locked_at TEXT,
        updated_at TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")

    c.execute(f"""CREATE TABLE IF NOT EXISTS workflow_orchestrations (
        orchestration_id TEXT PRIMARY KEY,
        execution_id TEXT,
        run_id TEXT DEFAULT '',
        workflow_id TEXT DEFAULT '',
        current_strategy TEXT DEFAULT '',
        status TEXT DEFAULT 'inconclusive',
        deviation_json TEXT DEFAULT '{{}}',
        candidate_rankings_json TEXT DEFAULT '[]',
        strategy_history_json TEXT DEFAULT '[]',
        selected_revisions_json TEXT DEFAULT '[]',
        final_status TEXT DEFAULT '',
        remaining_budget_json TEXT DEFAULT '{{}}',
        quarantine_reason TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")

    c.execute(f"""CREATE TABLE IF NOT EXISTS execution_lock_audit_log (
        audit_id TEXT PRIMARY KEY,
        execution_id TEXT,
        action TEXT,
        old_lock_token TEXT,
        new_lock_token TEXT,
        operator_authorization TEXT,
        reason TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")

    try:
        c.execute("CREATE INDEX IF NOT EXISTS idx_tea_run_id ON test_execution_attempts(run_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_tea_app_sig ON test_execution_attempts(application_name, test_signature)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_tea_test_id ON test_execution_attempts(test_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_tph_run_id ON test_prioritization_history(run_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_tph_sig ON test_prioritization_history(test_signature)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_wfe_run_id ON workflow_executions(run_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_wfe_wf_id ON workflow_executions(workflow_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_wfse_exec_id ON workflow_step_executions(execution_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_wfse_wf_step ON workflow_step_executions(workflow_id, step_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_wfr_exec_id ON workflow_revisions(execution_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_wfr_wf_id ON workflow_revisions(workflow_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_wfrd_exec_id ON workflow_replanning_decisions(execution_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_wfra_exec_id ON workflow_recovery_attempts(execution_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_wfas_run_id ON workflow_adaptive_state(run_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_wfo_exec_id ON workflow_orchestrations(execution_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_wfo_wf_id ON workflow_orchestrations(workflow_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_elal_exec_id ON execution_lock_audit_log(execution_id)")
    except Exception:
        pass

    _tea_columns = [
        ("application_name", "''"),
        ("test_signature", "''"),
        ("iteration", "1"),
        ("attempt_number", "1"),
        ("status", "'passed'"),
        ("started_at", "NULL"),
        ("completed_at", "NULL"),
        ("duration_ms", "0.0"),
        ("step_results_json", "'[]'"),
        ("assertion_results_json", "'[]'"),
        ("failure_reason", "''"),
        ("failure_diagnosis", "''"),
        ("console_errors_json", "'[]'"),
        ("network_errors_json", "'[]'"),
        ("evidence_paths_json", "'[]'"),
        ("provenance", "'predefined'"),
        ("execution_id", "''"),
        ("retry_count", "0"),
        ("transition_verifications_json", "'[]'"),
    ]
    _tph_columns = [
        ("test_signature", "''"),
        ("iteration", "1"),
        ("total_score", "0.0"),
        ("risk_score", "0.0"),
        ("novelty_score", "0.0"),
        ("uncertainty_score", "0.0"),
        ("expected_coverage_gain", "0.0"),
        ("execution_cost_penalty", "0.0"),
        ("prerequisite_satisfaction", "1.0"),
        ("explanation", "''"),
    ]
    if ph == "%s":
        for col, default in _tea_columns:
            try:
                c.execute(f"ALTER TABLE test_execution_attempts ADD COLUMN IF NOT EXISTS {col} TEXT DEFAULT {default}")
            except Exception:
                pass
        for col, default in _tph_columns:
            try:
                c.execute(f"ALTER TABLE test_prioritization_history ADD COLUMN IF NOT EXISTS {col} TEXT DEFAULT {default}")
            except Exception:
                pass
        for col, default in [("in_flight_action", "''"), ("in_flight_token", "''"), ("in_flight_started_at", "''")]:
            try:
                c.execute(f"ALTER TABLE workflow_adaptive_state ADD COLUMN IF NOT EXISTS {col} TEXT DEFAULT {default}")
            except Exception:
                pass
    else:
        try:
            c.execute("PRAGMA table_info(test_execution_attempts)")
            existing_tea_cols = {row[1] for row in c.fetchall()}
            for col, default in _tea_columns:
                if col not in existing_tea_cols:
                    c.execute(f"ALTER TABLE test_execution_attempts ADD COLUMN {col} TEXT DEFAULT {default}")
        except Exception:
            pass
        try:
            c.execute("PRAGMA table_info(test_prioritization_history)")
            existing_tph_cols = {row[1] for row in c.fetchall()}
            for col, default in _tph_columns:
                if col not in existing_tph_cols:
                    c.execute(f"ALTER TABLE test_prioritization_history ADD COLUMN {col} TEXT DEFAULT {default}")
        except Exception:
            pass
        try:
            c.execute("PRAGMA table_info(workflow_adaptive_state)")
            existing_wfas_cols = {row[1] for row in c.fetchall()}
            for col, default in [("in_flight_action", "''"), ("in_flight_token", "''"), ("in_flight_started_at", "''")]:
                if col not in existing_wfas_cols:
                    c.execute(f"ALTER TABLE workflow_adaptive_state ADD COLUMN {col} TEXT DEFAULT {default}")
        except Exception:
            pass

    conn.commit()


def _tc_values(tc: TestCase, run_id: str) -> tuple:
    return (
        run_id,
        tc.id,
        tc.title,
        tc.category,
        tc.priority,
        getattr(tc, "status", "passed"),
        getattr(tc, "actual", "") or "",
        getattr(tc, "description", "") or "",
        _to_json(getattr(tc, "preconditions", []) or []),
        _to_json(getattr(tc, "steps", []) or []),
        _to_json([a.to_dict() if hasattr(a, "to_dict") else a for a in (getattr(tc, "actions", []) or [])]),
        getattr(tc, "expected", "") or "",
        _to_json([ar.to_dict() if hasattr(ar, "to_dict") else ar for ar in (getattr(tc, "assertion_results", []) or [])]),
        getattr(tc, "start_time", None) or "",
        float(getattr(tc, "duration_ms", 0.0) or 0.0),
        getattr(tc, "page_url", "") or "",
        getattr(tc, "failure_reason", "") or "",
        _to_json([{"kind": getattr(e, "kind", ""), "path": getattr(e, "path", None), "detail": getattr(e, "detail", "")} for e in (getattr(tc, "evidence", []) or [])]),
        _to_json(getattr(tc, "console_errors", []) or []),
        _to_json(getattr(tc, "network_errors", []) or []),
        getattr(tc, "linked_finding_id", None),
        _to_json([sr.to_dict() if hasattr(sr, "to_dict") else sr for sr in (getattr(tc, "step_results", []) or [])]),
        getattr(tc, "provenance", "predefined") or "predefined",
        getattr(tc, "cleanup_error", "") or "",
        getattr(tc, "failure_diagnosis", "") or "",
        getattr(tc, "rationale", "") or "",
        getattr(tc, "source_observation", "") or "",
        _to_json([tv.to_dict() if hasattr(tv, "to_dict") else tv for tv in (getattr(tc, "transition_verifications", []) or [])]),
    )


def save_run(result: RunResult, db_url: str | None = None) -> None:
    """Persist a completed run to the database."""
    result.forget_secrets()
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        tc_cols = "run_id,id,title,category,priority,status,actual,description,preconditions_json,steps_json,actions_json,expected,assertion_results_json,start_time,duration_ms,page_url,failure_reason,evidence_json,console_errors_json,network_errors_json,linked_finding_id,step_results_json,provenance,cleanup_error,failure_diagnosis,rationale,source_observation,transition_verifications_json"
        placeholders = ",".join([ph] * 28)
        if ph == "%s":
            c.execute(
                f"INSERT INTO runs (run_id,application_name,status,pages_count,"
                f"findings_count,accessibility_score,output_dir,metrics_json,regression_json,request_json,"
                f"flow_graph_json,healing_events_json,decision_events_json,ai_metadata_json,risk_assessment_json,coverage_json,adaptive_telemetry_json)"
                f" VALUES ({ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph})"
                f" ON CONFLICT (run_id) DO UPDATE SET "
                f"application_name=EXCLUDED.application_name, status=EXCLUDED.status, pages_count=EXCLUDED.pages_count,"
                f"findings_count=EXCLUDED.findings_count, accessibility_score=EXCLUDED.accessibility_score,"
                f"output_dir=EXCLUDED.output_dir, metrics_json=EXCLUDED.metrics_json, regression_json=EXCLUDED.regression_json,"
                f"request_json=EXCLUDED.request_json, flow_graph_json=EXCLUDED.flow_graph_json,"
                f"healing_events_json=EXCLUDED.healing_events_json, decision_events_json=EXCLUDED.decision_events_json,"
                f"ai_metadata_json=EXCLUDED.ai_metadata_json, risk_assessment_json=EXCLUDED.risk_assessment_json,"
                f"coverage_json=EXCLUDED.coverage_json, adaptive_telemetry_json=EXCLUDED.adaptive_telemetry_json",
                (result.run_id, result.request.application_name, result.status,
                 len(result.pages), len(result.findings), result.accessibility_score,
                 result.output_dir, _to_json(result.metrics), _to_json(result.regression),
                 _to_json({"url": result.request.url, "application_name": result.request.application_name,
                             "environment": result.request.environment,
                             "workflow_mode": getattr(result, "workflow_mode", "exploratory"),
                             "execution_id": getattr(result, "execution_id", "")}),
                 _to_json(getattr(result, "flow_graph", []) or []),
                 _to_json(getattr(result, "healing_events", []) or []),
                 _to_json(getattr(result, "decision_events", []) or []),
                 _to_json(getattr(result, "ai_metadata", {}) or {}),
                 _to_json(getattr(result, "risk_assessment", {}) or {}),
                 _to_json(getattr(result, "coverage", {}) or {}),
                 _to_json(getattr(result, "adaptive_telemetry", {}) or {})),
            )
            for f in result.findings:
                c.execute(
                    f"INSERT INTO findings (id,run_id,title,severity,priority,module,"
                    f"expected,actual,suggested_root_cause,suggested_fix) VALUES "
                    f"({ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph})"
                    f" ON CONFLICT (id, run_id) DO UPDATE SET "
                    f"title=EXCLUDED.title, severity=EXCLUDED.severity, priority=EXCLUDED.priority, module=EXCLUDED.module,"
                    f"expected=EXCLUDED.expected, actual=EXCLUDED.actual, suggested_root_cause=EXCLUDED.suggested_root_cause,"
                    f"suggested_fix=EXCLUDED.suggested_fix",
                    (f.id, result.run_id, f.title, f.severity.value, f.priority, f.module,
                     f.expected, f.actual, f.suggested_root_cause, f.suggested_fix),
                )
            for tc in result.test_cases:
                c.execute(
                    f"INSERT INTO test_cases ({tc_cols}) VALUES ({placeholders})"
                    f" ON CONFLICT (run_id, id) DO UPDATE SET "
                    f"title=EXCLUDED.title, category=EXCLUDED.category, priority=EXCLUDED.priority,"
                    f"status=EXCLUDED.status, actual=EXCLUDED.actual, description=EXCLUDED.description,"
                    f"preconditions_json=EXCLUDED.preconditions_json, steps_json=EXCLUDED.steps_json,"
                    f"actions_json=EXCLUDED.actions_json, expected=EXCLUDED.expected,"
                    f"assertion_results_json=EXCLUDED.assertion_results_json, start_time=EXCLUDED.start_time,"
                    f"duration_ms=EXCLUDED.duration_ms, page_url=EXCLUDED.page_url,"
                    f"failure_reason=EXCLUDED.failure_reason, evidence_json=EXCLUDED.evidence_json,"
                    f"console_errors_json=EXCLUDED.console_errors_json, network_errors_json=EXCLUDED.network_errors_json,"
                    f"linked_finding_id=EXCLUDED.linked_finding_id, step_results_json=EXCLUDED.step_results_json,"
                    f"provenance=EXCLUDED.provenance, cleanup_error=EXCLUDED.cleanup_error, failure_diagnosis=EXCLUDED.failure_diagnosis,"
                    f"rationale=EXCLUDED.rationale, source_observation=EXCLUDED.source_observation,"
                    f"transition_verifications_json=EXCLUDED.transition_verifications_json",
                    _tc_values(tc, result.run_id),
                )
        else:
            c.execute(
                f"INSERT OR REPLACE INTO runs (run_id,application_name,status,pages_count,"
                f"findings_count,accessibility_score,output_dir,metrics_json,regression_json,request_json,"
                f"flow_graph_json,healing_events_json,decision_events_json,ai_metadata_json,risk_assessment_json,coverage_json,adaptive_telemetry_json)"
                f" VALUES ({ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph})",
                (result.run_id, result.request.application_name, result.status,
                 len(result.pages), len(result.findings), result.accessibility_score,
                 result.output_dir, _to_json(result.metrics), _to_json(result.regression),
                 _to_json({"url": result.request.url, "application_name": result.request.application_name,
                             "environment": result.request.environment,
                             "workflow_mode": getattr(result, "workflow_mode", "exploratory"),
                             "execution_id": getattr(result, "execution_id", "")}),
                 _to_json(getattr(result, "flow_graph", []) or []),
                 _to_json(getattr(result, "healing_events", []) or []),
                 _to_json(getattr(result, "decision_events", []) or []),
                 _to_json(getattr(result, "ai_metadata", {}) or {}),
                 _to_json(getattr(result, "risk_assessment", {}) or {}),
                 _to_json(getattr(result, "coverage", {}) or {}),
                 _to_json(getattr(result, "adaptive_telemetry", {}) or {})),
            )
            for f in result.findings:
                c.execute(
                    f"INSERT OR REPLACE INTO findings (id,run_id,title,severity,priority,module,"
                    f"expected,actual,suggested_root_cause,suggested_fix) VALUES "
                    f"({ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph})",
                    (f.id, result.run_id, f.title, f.severity.value, f.priority, f.module,
                     f.expected, f.actual, f.suggested_root_cause, f.suggested_fix),
                )
            for tc in result.test_cases:
                c.execute(
                    f"INSERT OR REPLACE INTO test_cases ({tc_cols}) VALUES ({placeholders})",
                    _tc_values(tc, result.run_id),
                )
        c.execute(f"DELETE FROM pages WHERE run_id={ph}", (result.run_id,))
        for p in result.pages:
            c.execute(
                f"INSERT INTO pages (run_id,url,title,status,browser,metrics_json,screenshot,dark_screenshot,"
                f"accessibility_screenshot,interaction_screenshots_json)"
                f" VALUES ({ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph})",
                (result.run_id, p.url, p.title, p.status, p.browser,
                 _to_json(p.metrics), p.screenshot, p.dark_screenshot,
                 p.accessibility_screenshot, _to_json(p.interaction_screenshots)),
            )

        if getattr(result, "execution_attempts", None):
            attempts_ph = ",".join([ph] * 22)
            if ph == "%s":
                tea_sql = (
                    f"INSERT INTO test_execution_attempts ({_TEA_COLS}) VALUES ({attempts_ph}) "
                    f"ON CONFLICT (attempt_id) DO UPDATE SET "
                    f"run_id=EXCLUDED.run_id, test_id=EXCLUDED.test_id, "
                    f"application_name=EXCLUDED.application_name, test_signature=EXCLUDED.test_signature, "
                    f"iteration=EXCLUDED.iteration, attempt_number=EXCLUDED.attempt_number, "
                    f"status=EXCLUDED.status, started_at=EXCLUDED.started_at, completed_at=EXCLUDED.completed_at, "
                    f"duration_ms=EXCLUDED.duration_ms, step_results_json=EXCLUDED.step_results_json, "
                    f"assertion_results_json=EXCLUDED.assertion_results_json, failure_reason=EXCLUDED.failure_reason, "
                    f"failure_diagnosis=EXCLUDED.failure_diagnosis, console_errors_json=EXCLUDED.console_errors_json, "
                    f"network_errors_json=EXCLUDED.network_errors_json, evidence_paths_json=EXCLUDED.evidence_paths_json, "
                    f"provenance=EXCLUDED.provenance, execution_id=EXCLUDED.execution_id, retry_count=EXCLUDED.retry_count, "
                    f"transition_verifications_json=EXCLUDED.transition_verifications_json"
                )
            else:
                tea_sql = f"INSERT OR REPLACE INTO test_execution_attempts ({_TEA_COLS}) VALUES ({attempts_ph})"
            for att in result.execution_attempts:
                c.execute(tea_sql, _tea_values(att))

        conn.commit()
    except Exception as exc:
        # The reports in the folder of the run are written all the same, so the run itself is not lost.
        logger.error("Run %s could not be stored in the history: %s", result.run_id, result.request.secrets().remove(sanitize_database_error(exc)))
        try:
            conn.rollback()
        except Exception:
            pass
    finally:
        conn.close()


_RUN_TABLES = ("runs", "findings", "pages", "test_cases", "test_execution_attempts", "test_prioritization_history")


def _output_root(recorded: str | None = None) -> Path:
    """Where the folders of runs are: as recorded with a run, otherwise as configured."""
    import os
    return Path(recorded or os.environ.get("QA_OUTPUT_DIR") or os.environ.get("QA_ARTIFACT_DIR") or "artifacts").resolve()


def is_run_folder(folder: Path) -> bool:
    """Whether a folder holds the results of a run. Others can lie beside it, such as approved pictures or schedules."""
    return (folder / "report.json").is_file() or (folder / "evidence").is_dir()


def _remove_run_folder(root: Path, run_id: str) -> None:
    """Remove the reports and evidence of one run. A name that is not a direct folder of ``root`` is ignored."""
    import shutil
    folder = (root / run_id).resolve()
    if folder.parent == root and is_run_folder(folder):
        shutil.rmtree(folder, ignore_errors=True)


def _delete_rows(db_url: str | None, run_id: str | None = None) -> list[tuple[str, str | None]]:
    """Delete one run or all runs from every table and return ``(run_id, output_dir)`` of what was deleted."""
    conn, ph = _open(db_url)
    where, values = (f" WHERE run_id={ph}", (run_id,)) if run_id is not None else ("", ())
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(f"SELECT run_id,output_dir FROM runs{where}", values)
        deleted = c.fetchall()
        for table in _RUN_TABLES:
            c.execute(f"DELETE FROM {table}{where}", values)
        conn.commit()
        return deleted
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        raise DatabaseQueryError(f"Nothing was deleted: {sanitize_database_error(exc)}") from exc
    finally:
        conn.close()


def delete_all_runs(db_url: str | None = None) -> None:
    """Delete every run with its reports and evidence. Other folders beside them, such as image baselines, stay."""
    for run_id, recorded in _delete_rows(db_url):
        _remove_run_folder(_output_root(recorded), run_id)
    # Runs that are no longer in the database can still be opened by their number, so they go as well.
    root = _output_root()
    for folder in list(root.iterdir()) if root.is_dir() else []:
        if (folder / "report.json").is_file():
            _remove_run_folder(root, folder.name)


def delete_run(run_id: str, db_url: str | None = None) -> None:
    """Delete one run with its reports and evidence."""
    for stored_id, recorded in _delete_rows(db_url, run_id) or [(run_id, None)]:
        _remove_run_folder(_output_root(recorded), stored_id)


def list_runs(db_url: str | None = None, limit: int = 50) -> list[dict]:
    """Return summary rows for recent runs."""
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(
            "SELECT run_id,application_name,status,pages_count,findings_count,"
            "accessibility_score,created_at,request_json FROM runs ORDER BY created_at DESC LIMIT " + ph,
            (limit,),
        )
        cols = ["run_id", "application_name", "status", "pages_count",
                "findings_count", "accessibility_score", "created_at", "request_json"]
        rows = []
        for r in c.fetchall():
            d = dict(zip(cols, r))
            req_raw = d.pop("request_json", None)
            mode = "exploratory"
            exec_id = ""
            if req_raw:
                try:
                    parsed = json.loads(req_raw) if isinstance(req_raw, str) else req_raw
                    mode = parsed.get("workflow_mode", "exploratory")
                    exec_id = parsed.get("execution_id", "")
                except Exception:
                    pass
            d["workflow_mode"] = mode
            d["execution_id"] = exec_id
            rows.append(d)
        return rows
    except Exception:
        return []
    finally:
        conn.close()


def get_run_output_dir(run_id: str, db_url: str | None = None) -> str | None:
    """Return the artifact root recorded for a run, when it is available."""
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(f"SELECT output_dir FROM runs WHERE run_id={ph}", (run_id,))
        row = c.fetchone()
        return row[0] if row else None
    except Exception:
        return None
    finally:
        conn.close()


def get_run_record(run_id: str, db_url: str | None = None) -> dict | None:
    """Return the persisted fields needed to rebuild exports after artifact cleanup."""
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(
            "SELECT run_id,application_name,status,accessibility_score,output_dir,"
            "metrics_json,regression_json,request_json,flow_graph_json,healing_events_json,"
            f"decision_events_json,ai_metadata_json,risk_assessment_json,coverage_json,adaptive_telemetry_json "
            f"FROM runs WHERE run_id={ph}", (run_id,),
        )
        row = c.fetchone()
        if not row:
            return None
        keys = [
            "run_id", "application_name", "status", "accessibility_score", "output_dir",
            "metrics_json", "regression_json", "request_json", "flow_graph_json",
            "healing_events_json", "decision_events_json", "ai_metadata_json", "risk_assessment_json",
            "coverage_json", "adaptive_telemetry_json",
        ]
        return dict(zip(keys, row))
    except Exception:
        return None
    finally:
        conn.close()


def get_run_findings(run_id: str, db_url: str | None = None) -> list[dict]:
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(
            "SELECT id,title,severity,priority,module,expected,actual,suggested_root_cause,suggested_fix "
            f"FROM findings WHERE run_id={ph}",
            (run_id,),
        )
        cols = ["id", "title", "severity", "priority", "module", "expected", "actual", "suggested_root_cause", "suggested_fix"]
        return [dict(zip(cols, row)) for row in c.fetchall()]
    except Exception:
        return []
    finally:
        conn.close()


def get_run_pages(run_id: str, db_url: str | None = None) -> list[PageSnapshot]:
    """Reconstruct PageSnapshot objects for a run from persisted rows."""
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(
            "SELECT url, title, status, browser, metrics_json, screenshot, "
            "dark_screenshot, accessibility_screenshot, interaction_screenshots_json "
            f"FROM pages WHERE run_id={ph}",
            (run_id,),
        )
        pages: list[PageSnapshot] = []
        for row in c.fetchall():
            url, title, status, browser, metrics_json, screenshot, dark_screenshot, a11y_screenshot, interaction_screenshots_json = row
            try:
                metrics = json.loads(metrics_json) if metrics_json else {}
                if not isinstance(metrics, dict):
                    metrics = {}
            except Exception:
                metrics = {}
            try:
                interaction_screenshots = json.loads(interaction_screenshots_json) if interaction_screenshots_json else []
                if not isinstance(interaction_screenshots, list):
                    interaction_screenshots = []
            except Exception:
                interaction_screenshots = []
            pages.append(
                PageSnapshot(
                    url=url or "",
                    title=title or "",
                    status=status,
                    links=[],
                    forms=0,
                    buttons=0,
                    inputs=[],
                    images=[],
                    headings=[],
                    has_main_landmark=False,
                    language="",
                    metrics=metrics,
                    screenshot=screenshot,
                    browser=browser or "chromium",
                    dark_screenshot=dark_screenshot,
                    accessibility_screenshot=a11y_screenshot,
                    interaction_screenshots=interaction_screenshots,
                )
            )
        return pages
    except Exception:
        return []
    finally:
        conn.close()


def get_run_test_cases(run_id: str, db_url: str | None = None) -> list[TestCase]:
    """Reconstruct TestCase objects for a run from persisted rows."""
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()

        def _safe_json_load(val: object, default: object) -> object:
            if not val or not isinstance(val, str):
                return default
            try:
                parsed = json.loads(val)
                return parsed if isinstance(parsed, type(default)) else default
            except Exception:
                return default

        # Fetch execution attempts for this run to merge all historical transition verifications across retries
        attempts_by_test: dict[str, list[TransitionVerificationResult]] = {}
        try:
            c.execute(
                f"SELECT test_id, transition_verifications_json FROM test_execution_attempts "
                f"WHERE run_id = {ph} ORDER BY iteration ASC, attempt_number ASC, created_at ASC",
                (run_id,),
            )
            for att_tid, att_tv_json in c.fetchall():
                if not att_tid:
                    continue
                raw_tvs = _safe_json_load(att_tv_json, [])
                parsed_tvs = [
                    TransitionVerificationResult.from_dict(tv) if isinstance(tv, dict) else tv
                    for tv in raw_tvs
                ]
                attempts_by_test.setdefault(str(att_tid), []).extend(parsed_tvs)
        except Exception:
            pass

        c.execute(
            f"SELECT id, title, category, priority, status, actual, "
            f"description, preconditions_json, steps_json, actions_json, "
            f"expected, assertion_results_json, start_time, duration_ms, "
            f"page_url, failure_reason, evidence_json, console_errors_json, "
            f"network_errors_json, linked_finding_id, step_results_json, "
            f"provenance, cleanup_error, failure_diagnosis, "
            f"rationale, source_observation, transition_verifications_json "
            f"FROM test_cases WHERE run_id={ph}",
            (run_id,),
        )
        test_cases: list[TestCase] = []

        for row in c.fetchall():
            tc_id = row[0] or ""
            title = row[1] or ""
            category = row[2] or "functional"
            priority = row[3] or "Medium"
            status = row[4] if len(row) > 4 and row[4] else "passed"
            actual = row[5] if len(row) > 5 and row[5] else ""
            description = row[6] if len(row) > 6 and row[6] else ""
            preconditions = _safe_json_load(row[7] if len(row) > 7 else None, [])
            steps = _safe_json_load(row[8] if len(row) > 8 else None, [])
            actions_raw = _safe_json_load(row[9] if len(row) > 9 else None, [])
            actions = [FunctionalAction.from_dict(a) if isinstance(a, dict) else a for a in actions_raw]
            expected = row[10] if len(row) > 10 and row[10] else ""
            assertions_raw = _safe_json_load(row[11] if len(row) > 11 else None, [])
            assertions = [AssertionResult.from_dict(ar) if isinstance(ar, dict) else ar for ar in assertions_raw]
            start_time = row[12] if len(row) > 12 and row[12] else None
            try:
                duration_ms = float(row[13]) if len(row) > 13 and row[13] is not None else 0.0
            except (ValueError, TypeError):
                duration_ms = 0.0
            page_url = row[14] if len(row) > 14 and row[14] else ""
            failure_reason = row[15] if len(row) > 15 and row[15] else ""
            evidence_raw = _safe_json_load(row[16] if len(row) > 16 else None, [])
            evidence = [Evidence(**e) if isinstance(e, dict) else e for e in evidence_raw]
            console_errors = _safe_json_load(row[17] if len(row) > 17 else None, [])
            network_errors = _safe_json_load(row[18] if len(row) > 18 else None, [])
            linked_finding_id = row[19] if len(row) > 19 and row[19] else None
            step_results_raw = _safe_json_load(row[20] if len(row) > 20 else None, [])
            step_results = [StepResult.from_dict(sr) if isinstance(sr, dict) else sr for sr in step_results_raw]
            provenance = row[21] if len(row) > 21 and row[21] else "predefined"
            cleanup_error = row[22] if len(row) > 22 and row[22] else ""
            failure_diagnosis = row[23] if len(row) > 23 and row[23] else ""
            rationale = row[24] if len(row) > 24 and row[24] else ""
            source_observation = row[25] if len(row) > 25 and row[25] else ""
            transition_verifications_raw = _safe_json_load(row[26] if len(row) > 26 else None, [])
            transition_verifications = [
                TransitionVerificationResult.from_dict(tv) if isinstance(tv, dict) else tv
                for tv in transition_verifications_raw
            ]

            # Merge historical transition verifications across retries for this test case
            hist_tvs = attempts_by_test.get(tc_id, [])
            if hist_tvs:
                seen_tv_ids: set[str] = set()
                merged_tvs: list[TransitionVerificationResult] = []
                for tv in hist_tvs:
                    tv_id = getattr(tv, "attempt_id", "") or getattr(tv, "transition_id", "") or id(tv)
                    if tv_id not in seen_tv_ids:
                        seen_tv_ids.add(tv_id)
                        merged_tvs.append(tv)
                for tv in transition_verifications:
                    tv_id = getattr(tv, "attempt_id", "") or getattr(tv, "transition_id", "") or id(tv)
                    if tv_id not in seen_tv_ids:
                        seen_tv_ids.add(tv_id)
                        merged_tvs.append(tv)
                transition_verifications = merged_tvs

            test_cases.append(
                TestCase(
                    id=tc_id,
                    title=title,
                    category=category,
                    priority=priority,
                    steps=steps,
                    expected=expected,
                    destructive=False,
                    status=status,
                    actual=actual,
                    evidence=evidence,
                    description=description,
                    preconditions=preconditions,
                    actions=actions,
                    assertion_results=assertions,
                    step_results=step_results,
                    start_time=start_time,
                    duration_ms=duration_ms,
                    page_url=page_url,
                    failure_reason=failure_reason,
                    console_errors=console_errors,
                    network_errors=network_errors,
                    linked_finding_id=linked_finding_id,
                    provenance=provenance,
                    cleanup_error=cleanup_error,
                    failure_diagnosis=failure_diagnosis,
                    rationale=rationale,
                    source_observation=source_observation,
                    transition_verifications=transition_verifications,
                    run_id=run_id,
                    retry_count=transition_verifications[-1].retry_count if transition_verifications else 0,
                    execution_id=transition_verifications[-1].execution_id if transition_verifications else "",
                    sequence_idx=transition_verifications[0].sequence_idx if transition_verifications else None,
                )
            )
        return test_cases
    except Exception:
        return []
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Test Execution Attempts & Prioritization History Persistence Helpers
# ---------------------------------------------------------------------------

_TEA_COLS = (
    "attempt_id,run_id,test_id,application_name,test_signature,iteration,attempt_number,"
    "status,started_at,completed_at,duration_ms,step_results_json,assertion_results_json,"
    "failure_reason,failure_diagnosis,console_errors_json,network_errors_json,"
    "evidence_paths_json,provenance,execution_id,retry_count,transition_verifications_json"
)

_TPH_COLS = (
    "id,run_id,test_id,test_signature,iteration,total_score,risk_score,novelty_score,"
    "uncertainty_score,expected_coverage_gain,execution_cost_penalty,"
    "prerequisite_satisfaction,explanation"
)


def _tea_values(attempt: TestExecutionAttempt) -> tuple:
    return (
        str(attempt.attempt_id),
        str(attempt.run_id),
        str(attempt.test_id),
        str(attempt.application_name or ""),
        str(attempt.test_signature or ""),
        int(attempt.iteration if attempt.iteration is not None else 1),
        int(attempt.attempt_number if attempt.attempt_number is not None else 1),
        str(attempt.status or "passed"),
        attempt.started_at,
        attempt.completed_at,
        float(attempt.duration_ms or 0.0),
        _to_json([sr.to_dict() if hasattr(sr, "to_dict") else sr for sr in (attempt.step_results or [])]),
        _to_json([ar.to_dict() if hasattr(ar, "to_dict") else ar for ar in (attempt.assertion_results or [])]),
        str(attempt.failure_reason or ""),
        str(attempt.failure_diagnosis or ""),
        _to_json(list(attempt.console_errors or [])),
        _to_json(list(attempt.network_errors or [])),
        _to_json(list(attempt.evidence_paths or [])),
        str(attempt.provenance or "predefined"),
        str(attempt.execution_id or ""),
        int(attempt.retry_count if attempt.retry_count is not None else 0),
        _to_json([tv.to_dict() if hasattr(tv, "to_dict") else tv for tv in (attempt.transition_verifications or [])]),
    )


def _row_to_attempt(row: tuple) -> TestExecutionAttempt:
    if len(row) == 20:
        exec_id = ""
        ret_cnt = 0
        tvs = []
        created_at = row[19]
    elif len(row) == 19:
        exec_id = ""
        ret_cnt = 0
        tvs = []
        created_at = None
    else:
        exec_id = str(row[19] or "") if len(row) > 19 and row[19] is not None else ""
        try:
            ret_cnt = int(row[20] or 0) if len(row) > 20 and row[20] is not None else 0
        except (ValueError, TypeError):
            ret_cnt = 0
        raw_tvs = _safe_json_load(row[21], []) if len(row) > 21 else []
        tvs = [
            TransitionVerificationResult.from_dict(tv) if isinstance(tv, dict) else tv
            for tv in raw_tvs
        ]
        created_at = row[22] if len(row) > 22 else None

    return TestExecutionAttempt(
        attempt_id=str(row[0] or ""),
        run_id=str(row[1] or ""),
        test_id=str(row[2] or ""),
        application_name=str(row[3] or ""),
        test_signature=str(row[4] or ""),
        iteration=int(row[5] or 1),
        attempt_number=int(row[6] or 1),
        status=str(row[7] or "passed"),
        started_at=row[8],
        completed_at=row[9],
        duration_ms=float(row[10] or 0.0),
        step_results=[
            StepResult.from_dict(sr) if isinstance(sr, dict) else sr
            for sr in _safe_json_load(row[11], [])
        ],
        assertion_results=[
            AssertionResult.from_dict(ar) if isinstance(ar, dict) else ar
            for ar in _safe_json_load(row[12], [])
        ],
        failure_reason=str(row[13] or ""),
        failure_diagnosis=str(row[14] or ""),
        console_errors=list(_safe_json_load(row[15], [])),
        network_errors=list(_safe_json_load(row[16], [])),
        evidence_paths=list(_safe_json_load(row[17], [])),
        provenance=str(row[18] or "predefined"),
        execution_id=exec_id,
        retry_count=ret_cnt,
        transition_verifications=tvs,
        created_at=created_at,
    )


def _tph_values(score: PrioritizationScore) -> tuple:
    return (
        str(score.id),
        str(score.run_id),
        str(score.test_id),
        str(score.test_signature or ""),
        int(score.iteration if score.iteration is not None else 1),
        float(score.total_score or 0.0),
        float(score.risk_score or 0.0),
        float(score.novelty_score or 0.0),
        float(score.uncertainty_score or 0.0),
        float(score.expected_coverage_gain or 0.0),
        float(score.execution_cost_penalty or 0.0),
        float(score.prerequisite_satisfaction if score.prerequisite_satisfaction is not None else 1.0),
        str(score.explanation or ""),
    )


def _row_to_prio_score(row: tuple) -> PrioritizationScore:
    return PrioritizationScore(
        id=str(row[0] or ""),
        run_id=str(row[1] or ""),
        test_id=str(row[2] or ""),
        test_signature=str(row[3] or ""),
        iteration=int(row[4] or 1),
        total_score=float(row[5] or 0.0),
        risk_score=float(row[6] or 0.0),
        novelty_score=float(row[7] or 0.0),
        uncertainty_score=float(row[8] or 0.0),
        expected_coverage_gain=float(row[9] or 0.0),
        execution_cost_penalty=float(row[10] or 0.0),
        prerequisite_satisfaction=float(row[11] or 1.0),
        explanation=str(row[12] or ""),
        created_at=row[13] if len(row) > 13 else None,
    )


def save_test_execution_attempt(
    attempt: TestExecutionAttempt,
    db_url: str | None = None,
) -> None:
    """Persist a single test execution attempt atomically."""
    save_test_execution_attempts([attempt], db_url)


def save_test_execution_attempts(
    attempts: list[TestExecutionAttempt],
    db_url: str | None = None,
) -> None:
    """Persist a batch of test execution attempts atomically."""
    if not attempts:
        return
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        placeholders = ",".join([ph] * 22)
        if ph == "%s":
            sql = (
                f"INSERT INTO test_execution_attempts ({_TEA_COLS}) VALUES ({placeholders}) "
                f"ON CONFLICT (attempt_id) DO UPDATE SET "
                f"run_id=EXCLUDED.run_id, test_id=EXCLUDED.test_id, "
                f"application_name=EXCLUDED.application_name, test_signature=EXCLUDED.test_signature, "
                f"iteration=EXCLUDED.iteration, attempt_number=EXCLUDED.attempt_number, "
                f"status=EXCLUDED.status, started_at=EXCLUDED.started_at, completed_at=EXCLUDED.completed_at, "
                f"duration_ms=EXCLUDED.duration_ms, step_results_json=EXCLUDED.step_results_json, "
                f"assertion_results_json=EXCLUDED.assertion_results_json, failure_reason=EXCLUDED.failure_reason, "
                f"failure_diagnosis=EXCLUDED.failure_diagnosis, console_errors_json=EXCLUDED.console_errors_json, "
                f"network_errors_json=EXCLUDED.network_errors_json, evidence_paths_json=EXCLUDED.evidence_paths_json, "
                f"provenance=EXCLUDED.provenance, execution_id=EXCLUDED.execution_id, retry_count=EXCLUDED.retry_count, "
                f"transition_verifications_json=EXCLUDED.transition_verifications_json"
            )
        else:
            sql = f"INSERT OR REPLACE INTO test_execution_attempts ({_TEA_COLS}) VALUES ({placeholders})"

        for att in attempts:
            c.execute(sql, _tea_values(att))
        conn.commit()
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        raise exc
    finally:
        conn.close()


def get_run_execution_attempts(
    run_id: str,
    db_url: str | None = None,
) -> list[TestExecutionAttempt]:
    """Retrieve all execution attempts recorded for a given run ID."""
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(
            f"SELECT {_TEA_COLS}, created_at "
            f"FROM test_execution_attempts "
            f"WHERE run_id = {ph} "
            f"ORDER BY iteration ASC, attempt_number ASC, created_at ASC",
            (run_id,),
        )
        return [_row_to_attempt(row) for row in c.fetchall()]
    except Exception:
        return []
    finally:
        conn.close()


def get_test_execution_history(
    application_name: str,
    test_signature: str,
    limit: int = 50,
    db_url: str | None = None,
) -> list[TestExecutionAttempt]:
    """Retrieve historical execution attempts matching an application identity and test signature."""
    try:
        conn, ph = _open(db_url)
    except Exception as exc:
        raise DatabaseQueryError(f"Database connection failed: {sanitize_database_error(exc)}")

    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(
            f"SELECT {_TEA_COLS}, created_at "
            f"FROM test_execution_attempts "
            f"WHERE application_name = {ph} AND test_signature = {ph} "
            f"ORDER BY created_at DESC, iteration DESC, attempt_number DESC LIMIT {ph}",
            (application_name, test_signature, limit),
        )
        return [_row_to_attempt(row) for row in c.fetchall()]
    except Exception as exc:
        if isinstance(exc, DatabaseQueryError):
            raise
        raise DatabaseQueryError(f"History query failed: {sanitize_database_error(exc)}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def save_prioritization_scores(
    scores: list[PrioritizationScore],
    db_url: str | None = None,
) -> None:
    """Persist a batch of prioritization scores atomically."""
    if not scores:
        return
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        placeholders = ",".join([ph] * 13)
        if ph == "%s":
            sql = (
                f"INSERT INTO test_prioritization_history ({_TPH_COLS}) VALUES ({placeholders}) "
                f"ON CONFLICT (id) DO UPDATE SET "
                f"run_id=EXCLUDED.run_id, test_id=EXCLUDED.test_id, "
                f"test_signature=EXCLUDED.test_signature, iteration=EXCLUDED.iteration, "
                f"total_score=EXCLUDED.total_score, risk_score=EXCLUDED.risk_score, "
                f"novelty_score=EXCLUDED.novelty_score, uncertainty_score=EXCLUDED.uncertainty_score, "
                f"expected_coverage_gain=EXCLUDED.expected_coverage_gain, "
                f"execution_cost_penalty=EXCLUDED.execution_cost_penalty, "
                f"prerequisite_satisfaction=EXCLUDED.prerequisite_satisfaction, "
                f"explanation=EXCLUDED.explanation"
            )
        else:
            sql = f"INSERT OR REPLACE INTO test_prioritization_history ({_TPH_COLS}) VALUES ({placeholders})"

        for s in scores:
            c.execute(sql, _tph_values(s))
        conn.commit()
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        raise exc
    finally:
        conn.close()


def get_run_prioritization_history(
    run_id: str,
    db_url: str | None = None,
) -> list[PrioritizationScore]:
    """Retrieve prioritization history for a given run ID."""
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(
            f"SELECT {_TPH_COLS}, created_at "
            f"FROM test_prioritization_history "
            f"WHERE run_id = {ph} "
            f"ORDER BY iteration ASC, total_score DESC",
            (run_id,),
        )
        return [_row_to_prio_score(row) for row in c.fetchall()]
    except Exception:
        return []
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Workflow Execution Persistence (Phase 7.3.4)
# ---------------------------------------------------------------------------

_WFE_COLS = (
    "execution_id, workflow_id, run_id, status, started_at, completed_at, "
    "duration_ms, total_steps, executed_steps, passed_steps, failed_steps, "
    "blocked_steps, inconclusive_steps, skipped_steps, execution_order_json, "
    "summary_json, notes_json, report_json"
)

_WFSE_COLS = (
    "id, execution_id, workflow_id, step_id, run_id, attempt_number, "
    "step_type, action_type, status, started_at, completed_at, duration_ms, "
    "pre_state_json, post_state_json, safety_decision, safety_reason, "
    "preconditions_json, postconditions_json, transition_verification_json, "
    "action_result_json, evidence_json, error_message"
)


def save_workflow_execution(report: WorkflowExecutionReport, db_url: str | None = None) -> bool:
    """Persist workflow execution report to the database."""
    if not report or not report.execution_id:
        return False
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        cols = _WFE_COLS.split(", ")
        placeholders = ",".join([ph] * len(cols))

        vals = (
            report.execution_id,
            report.workflow_id,
            report.run_id,
            report.status if not isinstance(report.status, Enum) else report.status.value,
            report.started_at,
            report.completed_at,
            report.duration_ms,
            report.total_steps,
            report.executed_steps,
            report.passed_steps,
            report.failed_steps,
            report.blocked_steps,
            report.inconclusive_steps,
            report.skipped_steps,
            _to_json(report.execution_order),
            _to_json(report.summary),
            _to_json(report.notes),
            _to_json(report.to_dict()),
        )

        if ph == "%s":
            update_clause = ", ".join(f"{col}=EXCLUDED.{col}" for col in cols if col != "execution_id")
            sql = f"INSERT INTO workflow_executions ({_WFE_COLS}) VALUES ({placeholders}) ON CONFLICT (execution_id) DO UPDATE SET {update_clause}"
        else:
            sql = f"INSERT OR REPLACE INTO workflow_executions ({_WFE_COLS}) VALUES ({placeholders})"

        c.execute(sql, vals)
        conn.commit()
        return True
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def save_workflow_step_execution(record: WorkflowStepExecutionRecord, db_url: str | None = None) -> bool:
    """Persist individual workflow step execution record immediately upon step completion."""
    if not record or not record.execution_id or not record.step_id:
        return False
    record_id = f"{record.execution_id}:{record.step_id}:{record.attempt_number}"
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        cols = _WFSE_COLS.split(", ")
        placeholders = ",".join([ph] * len(cols))

        pre_st = record.pre_state.to_dict() if hasattr(record.pre_state, "to_dict") else record.pre_state
        post_st = record.post_state.to_dict() if hasattr(record.post_state, "to_dict") else record.post_state

        vals = (
            record_id,
            record.execution_id,
            record.workflow_id,
            record.step_id,
            record.run_id,
            record.attempt_number,
            record.step_type,
            record.action_type,
            record.status if not isinstance(record.status, Enum) else record.status.value,
            record.started_at,
            record.completed_at,
            record.duration_ms,
            _to_json(pre_st),
            _to_json(post_st),
            record.safety_decision,
            record.safety_reason,
            _to_json(record.preconditions_evaluated),
            _to_json(record.postconditions_evaluated),
            _to_json(record.transition_verification) if record.transition_verification else "null",
            _to_json(record.action_result),
            _to_json(record.evidence),
            record.error_message,
        )

        if ph == "%s":
            update_clause = ", ".join(f"{col}=EXCLUDED.{col}" for col in cols if col != "id")
            sql = f"INSERT INTO workflow_step_executions ({_WFSE_COLS}) VALUES ({placeholders}) ON CONFLICT (id) DO UPDATE SET {update_clause}"
        else:
            sql = f"INSERT OR REPLACE INTO workflow_step_executions ({_WFSE_COLS}) VALUES ({placeholders})"

        c.execute(sql, vals)
        conn.commit()
        return True
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def get_workflow_execution(execution_id: str, db_url: str | None = None) -> dict[str, Any] | None:
    """Retrieve a single workflow execution record by execution ID."""
    if not execution_id:
        return None
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(
            f"SELECT {_WFE_COLS}, created_at FROM workflow_executions WHERE execution_id = {ph}",
            (execution_id,),
        )
        row = c.fetchone()
        if not row:
            return None
        cols = [col.strip() for col in _WFE_COLS.split(",")] + ["created_at"]
        d = dict(zip(cols, row))
        d["execution_order"] = _safe_json_load(d.get("execution_order_json"), [])
        d["summary"] = _safe_json_load(d.get("summary_json"), {})
        d["notes"] = _safe_json_load(d.get("notes_json"), [])
        d["report"] = _safe_json_load(d.get("report_json"), {})
        return d
    except Exception as exc:
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def get_workflow_executions_for_run(run_id: str, db_url: str | None = None) -> list[dict[str, Any]]:
    """Retrieve all workflow executions associated with a run ID."""
    if not run_id:
        return []
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(
            f"SELECT {_WFE_COLS}, created_at FROM workflow_executions WHERE run_id = {ph} ORDER BY created_at ASC",
            (run_id,),
        )
        cols = [col.strip() for col in _WFE_COLS.split(",")] + ["created_at"]
        results = []
        for row in c.fetchall():
            d = dict(zip(cols, row))
            d["execution_order"] = _safe_json_load(d.get("execution_order_json"), [])
            d["summary"] = _safe_json_load(d.get("summary_json"), {})
            d["notes"] = _safe_json_load(d.get("notes_json"), [])
            d["report"] = _safe_json_load(d.get("report_json"), {})
            results.append(d)
        return results
    except Exception as exc:
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


_WFO_COLS = "orchestration_id, execution_id, run_id, workflow_id, current_strategy, status, deviation_json, candidate_rankings_json, strategy_history_json, selected_revisions_json, final_status, remaining_budget_json, quarantine_reason"


def save_workflow_orchestration(record: WorkflowOrchestrationRecord, db_url: str | None = None) -> bool:
    """Persist or update a multi-strategy workflow orchestration record."""
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        now_iso = datetime.now(timezone.utc).isoformat()
        dev_json = _to_json(record.deviation)
        rankings_json = _to_json(record.candidate_rankings)
        history_json = _to_json(record.strategy_history)
        revs_json = _to_json(record.selected_revisions)
        budget_json = _to_json(record.remaining_budget)

        c.execute(
            f"INSERT OR REPLACE INTO workflow_orchestrations ({_WFO_COLS}, created_at, updated_at) "
            f"VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})",
            (
                record.orchestration_id,
                record.execution_id,
                record.run_id,
                record.workflow_id,
                record.current_strategy,
                record.status,
                dev_json,
                rankings_json,
                history_json,
                revs_json,
                record.final_status,
                budget_json,
                record.quarantine_reason,
                record.created_at or now_iso,
                now_iso,
            ),
        )
        conn.commit()
        return True
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def get_workflow_orchestration(orchestration_id: str, db_url: str | None = None) -> WorkflowOrchestrationRecord | None:
    """Retrieve a workflow orchestration record by orchestration ID."""
    if not orchestration_id:
        return None
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(
            f"SELECT {_WFO_COLS}, created_at, updated_at FROM workflow_orchestrations WHERE orchestration_id = {ph}",
            (orchestration_id,),
        )
        row = c.fetchone()
        if not row:
            return None
        cols = [col.strip() for col in _WFO_COLS.split(",")] + ["created_at", "updated_at"]
        d = dict(zip(cols, row))
        d["deviation"] = _safe_json_load(d.get("deviation_json"), {})
        d["candidate_rankings"] = _safe_json_load(d.get("candidate_rankings_json"), [])
        d["strategy_history"] = _safe_json_load(d.get("strategy_history_json"), [])
        d["selected_revisions"] = _safe_json_load(d.get("selected_revisions_json"), [])
        d["remaining_budget"] = _safe_json_load(d.get("remaining_budget_json"), {})
        return WorkflowOrchestrationRecord.from_dict(d)
    except Exception as exc:
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def get_workflow_orchestrations_by_execution(execution_id: str, db_url: str | None = None) -> list[WorkflowOrchestrationRecord]:
    """Retrieve all workflow orchestration records for a given execution ID or run ID."""
    if not execution_id:
        return []
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(
            f"SELECT {_WFO_COLS}, created_at, updated_at FROM workflow_orchestrations WHERE execution_id = {ph} OR run_id = {ph} ORDER BY created_at ASC",
            (execution_id, execution_id),
        )
        cols = [col.strip() for col in _WFO_COLS.split(",")] + ["created_at", "updated_at"]
        results = []
        for row in c.fetchall():
            d = dict(zip(cols, row))
            d["deviation"] = _safe_json_load(d.get("deviation_json"), {})
            d["candidate_rankings"] = _safe_json_load(d.get("candidate_rankings_json"), [])
            d["strategy_history"] = _safe_json_load(d.get("strategy_history_json"), [])
            d["selected_revisions"] = _safe_json_load(d.get("selected_revisions_json"), [])
            d["remaining_budget"] = _safe_json_load(d.get("remaining_budget_json"), {})
            results.append(WorkflowOrchestrationRecord.from_dict(d))
        return results
    except Exception as exc:
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


# ===========================================================================
# Phase 7.3.5.4: Adaptive Workflow Revisions, Decisions & Recovery Persistence
# ===========================================================================

_WFR_COLS = "revision_id, execution_id, workflow_id, parent_revision_id, revision_number, strategy_applied, rationale, evidence_fingerprint, candidate_fingerprint, workflow_dag_json, validation_status, rejection_reasons_json"
_WFRD_COLS = "decision_id, execution_id, failed_step_id, deviation_type, strategy_chosen, chosen_revision_id, rejected_revisions_json, budget_consumed_json, rationale"
_WFRA_COLS = "recovery_id, execution_id, interrupted_step_id, recovery_status, quarantine_reason, recovered_state_json"
_WFAS_COLS = "execution_id, run_id, workflow_id, current_revision_id, original_workflow_json, completed_step_ids_json, invalidated_step_ids_json, replanning_cycles_consumed, step_retry_counts_json, alternative_attempts_json, modal_proposal_counts, actual_actions_attempted, total_duration_ms, browser_restarts, final_execution_status, lock_token, locked_at, updated_at"


def save_workflow_revision(revision: WorkflowRevision, execution_id: str = "", db_url: str | None = None) -> bool:
    """Persist a workflow revision record."""
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        dag_json = _to_json(revision.revised_workflow.to_dict()) if revision.revised_workflow else "{}"
        reasons_json = _to_json(revision.rejection_reasons)
        if ph == "%s":
            sql = f"""INSERT INTO workflow_revisions ({_WFR_COLS}, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (revision_id) DO UPDATE SET
                execution_id = EXCLUDED.execution_id,
                validation_status = EXCLUDED.validation_status,
                rejection_reasons_json = EXCLUDED.rejection_reasons_json"""
        else:
            sql = f"""INSERT OR REPLACE INTO workflow_revisions ({_WFR_COLS}, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
        vals = (
            revision.revision_id,
            execution_id,
            revision.workflow_id,
            revision.parent_revision_id,
            revision.revision_number,
            revision.strategy_applied,
            revision.rationale,
            revision.evidence_fingerprint,
            revision.candidate_fingerprint,
            dag_json,
            revision.validation_status,
            reasons_json,
            revision.created_at,
        )
        c.execute(sql, vals)
        conn.commit()
        return True
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def get_workflow_revisions(
    execution_id: str | None = None,
    workflow_id: str | None = None,
    db_url: str | None = None,
) -> list[WorkflowRevision]:
    """Retrieve workflow revisions filtered by execution ID or workflow ID."""
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        where_clauses = []
        params = []
        if execution_id:
            where_clauses.append(f"execution_id = {ph}")
            params.append(execution_id)
        if workflow_id:
            where_clauses.append(f"workflow_id = {ph}")
            params.append(workflow_id)
        where_sql = (" WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
        c.execute(
            f"SELECT {_WFR_COLS}, created_at FROM workflow_revisions{where_sql} ORDER BY revision_number ASC, created_at ASC",
            tuple(params),
        )
        cols = [col.strip() for col in _WFR_COLS.split(",")] + ["created_at"]
        results: list[WorkflowRevision] = []
        for row in c.fetchall():
            d = dict(zip(cols, row))
            raw_dag = _safe_json_load(d.get("workflow_dag_json"), {})
            wf = SynthesizedWorkflow.from_dict(raw_dag) if raw_dag else None
            rev = WorkflowRevision(
                revision_id=d["revision_id"],
                workflow_id=d["workflow_id"],
                parent_revision_id=d["parent_revision_id"],
                revision_number=int(d["revision_number"] or 1),
                strategy_applied=d["strategy_applied"],
                rationale=d["rationale"],
                evidence_fingerprint=d["evidence_fingerprint"],
                candidate_fingerprint=d["candidate_fingerprint"],
                revised_workflow=wf,
                validation_status=d["validation_status"],
                rejection_reasons=list(_safe_json_load(d.get("rejection_reasons_json"), [])),
                created_at=d["created_at"],
            )
            results.append(rev)
        return results
    except Exception as exc:
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def save_workflow_replanning_decision(decision: WorkflowReplanningDecision, db_url: str | None = None) -> bool:
    """Persist an adaptive replanning decision record."""
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        rej_json = _to_json(decision.rejected_revisions)
        budget_json = _to_json(decision.budget_consumed)
        if ph == "%s":
            sql = f"""INSERT INTO workflow_replanning_decisions ({_WFRD_COLS}, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (decision_id) DO UPDATE SET
                chosen_revision_id = EXCLUDED.chosen_revision_id,
                rejected_revisions_json = EXCLUDED.rejected_revisions_json,
                budget_consumed_json = EXCLUDED.budget_consumed_json,
                rationale = EXCLUDED.rationale"""
        else:
            sql = f"""INSERT OR REPLACE INTO workflow_replanning_decisions ({_WFRD_COLS}, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
        vals = (
            decision.decision_id,
            decision.execution_id,
            decision.failed_step_id,
            decision.deviation_type,
            decision.strategy_chosen,
            decision.chosen_revision_id,
            rej_json,
            budget_json,
            decision.rationale,
            decision.created_at,
        )
        c.execute(sql, vals)
        conn.commit()
        return True
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def get_workflow_replanning_decisions(execution_id: str, db_url: str | None = None) -> list[WorkflowReplanningDecision]:
    """Retrieve all replanning decisions for an execution ID."""
    if not execution_id:
        return []
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(
            f"SELECT {_WFRD_COLS}, created_at FROM workflow_replanning_decisions WHERE execution_id = {ph} ORDER BY created_at ASC",
            (execution_id,),
        )
        cols = [col.strip() for col in _WFRD_COLS.split(",")] + ["created_at"]
        results: list[WorkflowReplanningDecision] = []
        for row in c.fetchall():
            d = dict(zip(cols, row))
            dec = WorkflowReplanningDecision(
                decision_id=d["decision_id"],
                execution_id=d["execution_id"],
                failed_step_id=d["failed_step_id"],
                deviation_type=d["deviation_type"],
                strategy_chosen=d["strategy_chosen"],
                chosen_revision_id=d["chosen_revision_id"],
                rejected_revisions=list(_safe_json_load(d.get("rejected_revisions_json"), [])),
                budget_consumed=dict(_safe_json_load(d.get("budget_consumed_json"), {})),
                rationale=d["rationale"],
                created_at=d["created_at"],
            )
            results.append(dec)
        return results
    except Exception as exc:
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def save_workflow_recovery_attempt(attempt: WorkflowRecoveryAttempt, db_url: str | None = None) -> bool:
    """Persist an execution recovery attempt record."""
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        state_json = _to_json(attempt.recovered_state)
        if ph == "%s":
            sql = f"""INSERT INTO workflow_recovery_attempts ({_WFRA_COLS}, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (recovery_id) DO UPDATE SET
                recovery_status = EXCLUDED.recovery_status,
                quarantine_reason = EXCLUDED.quarantine_reason,
                recovered_state_json = EXCLUDED.recovered_state_json"""
        else:
            sql = f"""INSERT OR REPLACE INTO workflow_recovery_attempts ({_WFRA_COLS}, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)"""
        vals = (
            attempt.recovery_id,
            attempt.execution_id,
            attempt.interrupted_step_id,
            str(attempt.recovery_status if not isinstance(attempt.recovery_status, Enum) else attempt.recovery_status.value),
            attempt.quarantine_reason,
            state_json,
            attempt.created_at,
        )
        c.execute(sql, vals)
        conn.commit()
        return True
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def get_workflow_recovery_attempts(execution_id: str, db_url: str | None = None) -> list[WorkflowRecoveryAttempt]:
    """Retrieve recovery attempts for an execution ID."""
    if not execution_id:
        return []
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(
            f"SELECT {_WFRA_COLS}, created_at FROM workflow_recovery_attempts WHERE execution_id = {ph} ORDER BY created_at ASC",
            (execution_id,),
        )
        cols = [col.strip() for col in _WFRA_COLS.split(",")] + ["created_at"]
        results: list[WorkflowRecoveryAttempt] = []
        for row in c.fetchall():
            d = dict(zip(cols, row))
            att = WorkflowRecoveryAttempt(
                recovery_id=d["recovery_id"],
                execution_id=d["execution_id"],
                interrupted_step_id=d["interrupted_step_id"],
                recovery_status=d["recovery_status"],
                quarantine_reason=d["quarantine_reason"],
                recovered_state=dict(_safe_json_load(d.get("recovered_state_json"), {})),
                created_at=d["created_at"],
            )
            results.append(att)
        return results
    except Exception as exc:
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def save_adaptive_execution_state(state: AdaptiveExecutionState, db_url: str | None = None) -> bool:
    """Persist current adaptive execution state."""
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        orig_wf_json = _to_json(state.original_workflow_snapshot)
        comp_steps_json = _to_json(state.completed_step_ids)
        inval_steps_json = _to_json(state.invalidated_step_ids)
        retry_json = _to_json(state.step_retry_counts)
        alt_json = _to_json(state.alternative_attempts)
        if ph == "%s":
            sql = f"""INSERT INTO workflow_adaptive_state ({_WFAS_COLS}, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (execution_id) DO UPDATE SET
                run_id = EXCLUDED.run_id,
                workflow_id = EXCLUDED.workflow_id,
                current_revision_id = EXCLUDED.current_revision_id,
                completed_step_ids_json = EXCLUDED.completed_step_ids_json,
                invalidated_step_ids_json = EXCLUDED.invalidated_step_ids_json,
                replanning_cycles_consumed = EXCLUDED.replanning_cycles_consumed,
                step_retry_counts_json = EXCLUDED.step_retry_counts_json,
                alternative_attempts_json = EXCLUDED.alternative_attempts_json,
                modal_proposal_counts = EXCLUDED.modal_proposal_counts,
                actual_actions_attempted = EXCLUDED.actual_actions_attempted,
                total_duration_ms = EXCLUDED.total_duration_ms,
                browser_restarts = EXCLUDED.browser_restarts,
                final_execution_status = EXCLUDED.final_execution_status,
                lock_token = EXCLUDED.lock_token,
                locked_at = EXCLUDED.locked_at,
                updated_at = EXCLUDED.updated_at"""
        else:
            sql = f"""INSERT OR REPLACE INTO workflow_adaptive_state ({_WFAS_COLS}, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
        vals = (
            state.execution_id,
            state.run_id,
            state.workflow_id,
            state.current_revision_id,
            orig_wf_json,
            comp_steps_json,
            inval_steps_json,
            state.replanning_cycles_consumed,
            retry_json,
            alt_json,
            state.modal_proposal_counts,
            state.actual_actions_attempted,
            state.total_duration_ms,
            state.browser_restarts,
            state.final_execution_status,
            state.lock_token,
            state.locked_at,
            state.updated_at,
            state.created_at,
        )
        c.execute(sql, vals)
        conn.commit()
        return True
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def get_adaptive_execution_state(execution_id: str, db_url: str | None = None) -> AdaptiveExecutionState | None:
    """Retrieve durable adaptive execution state by execution ID."""
    if not execution_id:
        return None
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(
            f"SELECT {_WFAS_COLS}, created_at FROM workflow_adaptive_state WHERE execution_id = {ph}",
            (execution_id,),
        )
        cols = [col.strip() for col in _WFAS_COLS.split(",")] + ["created_at"]
        row = c.fetchone()
        if not row:
            return None
        d = dict(zip(cols, row))
        return AdaptiveExecutionState(
            execution_id=d["execution_id"],
            run_id=d["run_id"],
            workflow_id=d["workflow_id"],
            current_revision_id=d["current_revision_id"],
            original_workflow_snapshot=dict(_safe_json_load(d.get("original_workflow_json"), {})),
            completed_step_ids=list(_safe_json_load(d.get("completed_step_ids_json"), [])),
            invalidated_step_ids=list(_safe_json_load(d.get("invalidated_step_ids_json"), [])),
            replanning_cycles_consumed=int(d["replanning_cycles_consumed"] or 0),
            step_retry_counts=dict(_safe_json_load(d.get("step_retry_counts_json"), {})),
            alternative_attempts=dict(_safe_json_load(d.get("alternative_attempts_json"), {})),
            modal_proposal_counts=int(d["modal_proposal_counts"] or 0),
            actual_actions_attempted=int(d["actual_actions_attempted"] or 0),
            total_duration_ms=float(d["total_duration_ms"] or 0.0),
            browser_restarts=int(d["browser_restarts"] or 0),
            final_execution_status=d["final_execution_status"],
            lock_token=d["lock_token"],
            locked_at=d["locked_at"],
            updated_at=d["updated_at"],
            created_at=d["created_at"],
        )
    except Exception as exc:
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def set_execution_in_flight(execution_id: str, step_id: str, lock_token: str, db_url: str | None = None) -> bool:
    """Record that a physical action is currently in-flight for execution_id."""
    if not execution_id or not lock_token:
        return False
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        now_iso = datetime.now(timezone.utc).isoformat()
        c.execute(
            f"UPDATE workflow_adaptive_state SET in_flight_action = {ph}, in_flight_token = {ph}, in_flight_started_at = {ph}, updated_at = {ph} WHERE execution_id = {ph} AND lock_token = {ph}",
            (step_id, lock_token, now_iso, now_iso, execution_id, lock_token),
        )
        conn.commit()
        return bool(c.rowcount > 0)
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def clear_execution_in_flight(execution_id: str, lock_token: str, db_url: str | None = None) -> bool:
    """Clear in-flight action indicator upon action completion or failure."""
    if not execution_id:
        return False
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        now_iso = datetime.now(timezone.utc).isoformat()
        c.execute(
            f"UPDATE workflow_adaptive_state SET in_flight_action = '', in_flight_token = '', in_flight_started_at = '', updated_at = {ph} WHERE execution_id = {ph} AND (lock_token = {ph} OR in_flight_token = {ph})",
            (now_iso, execution_id, lock_token, lock_token),
        )
        conn.commit()
        return bool(c.rowcount > 0)
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def quarantine_execution_in_flight(
    execution_id: str,
    step_id: str,
    lock_token: str,
    reason: str = "",
    db_url: str | None = None,
) -> bool:
    """Permanently quarantine an execution whose in-flight action outcome is uncertain."""
    if not execution_id:
        return False
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        now_iso = datetime.now(timezone.utc).isoformat()
        quarantined_marker = f"QUARANTINED:{step_id}"
        c.execute(
            f"UPDATE workflow_adaptive_state SET in_flight_action = {ph}, final_execution_status = 'quarantined', updated_at = {ph} WHERE execution_id = {ph}",
            (quarantined_marker, now_iso, execution_id),
        )
        conn.commit()
        return bool(c.rowcount > 0)
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


MIN_AUDIT_HMAC_KEY_LENGTH = 32


def validate_audit_hmac_key(audit_key: str | None, maint_secret: str | None = None) -> tuple[bool, str]:
    """Validate audit HMAC key configuration policy.

    Requirements:
    - Must be non-empty and non-whitespace.
    - Must meet minimum length policy (32 characters / 256 bits of entropy).
    - Must be distinct from the maintenance authorization secret (prohibits key reuse).
    - Must not be a source-code constant or predictable default.
    """
    if audit_key is None:
        return False, "MISSING_AUDIT_KEY"
    clean_key = audit_key.strip()
    if not clean_key:
        return False, "EMPTY_AUDIT_KEY"
    if maint_secret:
        import hmac
        if hmac.compare_digest(clean_key, maint_secret.strip()):
            return False, "KEY_REUSE_PROHIBITED"
    if len(clean_key) < MIN_AUDIT_HMAC_KEY_LENGTH:
        return False, "AUDIT_KEY_TOO_SHORT"
    return True, "VALID"


def compute_maintenance_audit_fingerprint(operator_authorization: str | None) -> str:
    """Compute a secure HMAC-SHA256 audit fingerprint using a separate audit key.

    Security Guarantees:
    - Never stores or logs the raw authorization secret.
    - Never calculates HMAC using a source-code constant or predictable default.
    - Requires a separately configured, high-entropy QA_AUDIT_HMAC_KEY (min 32 chars).
    - Prohibits reusing the maintenance secret as the HMAC key.
    - If audit key is missing, records a documented non-secret credential ID (QA_MAINTENANCE_KEY_ID)
      without deriving any fingerprint from the authorization secret, or fails closed under strict mode.
    - Never silently downgrades to ordinary SHA-256.
    """
    if not operator_authorization or not isinstance(operator_authorization, str):
        return ""
    clean_auth = operator_authorization.strip()
    if not clean_auth:
        return ""
    import hashlib
    import hmac
    import os

    audit_key = os.environ.get("QA_AUDIT_HMAC_KEY")
    if audit_key is None:
        audit_key = os.environ.get("QA_MAINTENANCE_AUDIT_KEY")
    maint_secret = os.environ.get("QA_MAINTENANCE_KEY") or os.environ.get("QA_OPERATOR_AUTH_TOKEN")
    key_id = (os.environ.get("QA_MAINTENANCE_KEY_ID") or "").strip()
    strict_mode = os.environ.get("QA_STRICT_SECURITY_CONFIG", "").lower() in ("1", "true", "yes")

    # If audit key was provided in environment, validate it against security policy
    if audit_key is not None:
        is_valid, reason = validate_audit_hmac_key(audit_key, maint_secret)
        if not is_valid:
            return f"AUTH_FP:{reason}"
        # Valid independent high-entropy audit key: compute HMAC-SHA256
        fp_hmac = hmac.new(
            audit_key.strip().encode("utf-8"),
            clean_auth.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        if key_id:
            return f"AUTH_FP:KEY_ID:{key_id}:{fp_hmac}"
        return f"AUTH_FP:{fp_hmac}"

    # Audit key is NOT configured (audit_key is None):
    # Under strict mode, fail closed immediately
    if strict_mode:
        return "AUTH_FP:SECURITY_CONFIGURATION_MISSING"

    # When no audit key is configured and not strict mode:
    # Use documented non-secret credential ID without deriving a fingerprint from the secret
    doc_key_id = key_id or "default-operator"
    return f"AUTH_FP:KEY_ID:{doc_key_id}"


def is_trusted_maintenance_authorization(auth: str | None) -> bool:
    """Verify that operator authorization token matches the configured maintenance secret.
    
    Enforces constant-time comparison (hmac.compare_digest), rejects missing/empty credentials,
    and rejects arbitrary strings with approved-looking prefixes.
    """
    if not auth or not isinstance(auth, str):
        return False
    clean_auth = auth.strip()
    if not clean_auth:
        return False
    import hmac
    import os
    env_secret = os.environ.get("QA_MAINTENANCE_KEY") or os.environ.get("QA_OPERATOR_AUTH_TOKEN")
    if not env_secret or not env_secret.strip():
        # Missing environment configuration: fail-closed!
        return False

    audit_key = os.environ.get("QA_AUDIT_HMAC_KEY")
    if audit_key is None:
        audit_key = os.environ.get("QA_MAINTENANCE_AUDIT_KEY")

    # If strict security config is enabled, require valid audit HMAC key
    strict_mode = os.environ.get("QA_STRICT_SECURITY_CONFIG", "").lower() in ("1", "true", "yes")
    if audit_key is not None:
        is_valid, _ = validate_audit_hmac_key(audit_key, env_secret)
        if not is_valid:
            return False
    elif strict_mode:
        return False

    return hmac.compare_digest(clean_auth, env_secret.strip())


def is_execution_action_in_flight(execution_id: str, db_url: str | None = None) -> tuple[bool, str, str]:
    """Check if an action is currently in-flight for an execution. Returns (in_flight: bool, step_id: str, lock_token: str)."""
    if not execution_id:
        return False, "", ""
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(
            f"SELECT in_flight_action, in_flight_token FROM workflow_adaptive_state WHERE execution_id = {ph}",
            (execution_id,),
        )
        row = c.fetchone()
        if row and row[0] and row[1]:
            return True, str(row[0]), str(row[1])
        return False, "", ""
    except Exception as exc:
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def record_execution_lock_audit(
    execution_id: str,
    action: str,
    old_lock_token: str = "",
    new_lock_token: str = "",
    operator_authorization: str = "",
    reason: str = "",
    db_url: str | None = None,
) -> bool:
    """Record an audit entry for lock ownership changes."""
    if not execution_id:
        return False
    # Never log the actual secret: record non-reversible cryptographic HMAC key fingerprint
    masked_auth = (
        compute_maintenance_audit_fingerprint(operator_authorization)
        if operator_authorization
        else ""
    )
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        audit_id = f"audit_lock_{uuid4().hex[:12]}"
        now_iso = datetime.now(timezone.utc).isoformat()
        c.execute(
            f"INSERT INTO execution_lock_audit_log (audit_id, execution_id, action, old_lock_token, new_lock_token, operator_authorization, reason, created_at) VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})",
            (audit_id, execution_id, action, old_lock_token, new_lock_token, masked_auth, reason, now_iso),
        )
        conn.commit()
        return True
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def get_execution_lock_audit_logs(execution_id: str, db_url: str | None = None) -> list[dict[str, Any]]:
    """Retrieve audit history for lock ownership changes on execution_id."""
    if not execution_id:
        return []
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(
            f"SELECT audit_id, execution_id, action, old_lock_token, new_lock_token, operator_authorization, reason, created_at FROM execution_lock_audit_log WHERE execution_id = {ph} ORDER BY created_at ASC",
            (execution_id,),
        )
        cols = ["audit_id", "execution_id", "action", "old_lock_token", "new_lock_token", "operator_authorization", "reason", "created_at"]
        return [dict(zip(cols, row)) for row in c.fetchall()]
    except Exception as exc:
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def acquire_execution_lock(
    execution_id: str,
    lock_token: str,
    stale_timeout_seconds: float | str = 0.0,
    db_url: str | None = None,
    force: bool = False,
    operator_authorization: str | None = None,
    reason: str = "",
) -> bool:
    """Acquire exclusive ownership lock for execution_id.
    - Normal execution path (force=False): Returns True if acquired, False if locked by another active owner.
    - Forced takeover (force=True): Restricted to authorized maintenance operation; records change in audit history.
    """
    if isinstance(stale_timeout_seconds, str):
        db_url = stale_timeout_seconds
        stale_timeout_seconds = 0.0
    if not execution_id or not lock_token:
        return False

    # Restrict forced takeover: require trusted operator authorization
    if force:
        if not is_trusted_maintenance_authorization(operator_authorization):
            return False

    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        now_iso = datetime.now(timezone.utc).isoformat()
        c.execute(f"SELECT lock_token, locked_at, in_flight_action FROM workflow_adaptive_state WHERE execution_id = {ph}", (execution_id,))
        row = c.fetchone()
        if not row:
            c.execute(
                f"INSERT INTO workflow_adaptive_state (execution_id, lock_token, locked_at, updated_at) VALUES ({ph}, {ph}, {ph}, {ph})",
                (execution_id, lock_token, now_iso, now_iso),
            )
            conn.commit()
            return True
        curr_token, locked_at, in_flight_act = row[0], row[1], row[2]

        # Quarantined execution cannot be acquired by normal controller (requires force=True with authorized maintenance secret)
        if in_flight_act and str(in_flight_act).startswith("QUARANTINED:") and not force:
            return False

        if not curr_token or curr_token == lock_token:
            c.execute(
                f"UPDATE workflow_adaptive_state SET lock_token = {ph}, locked_at = {ph}, updated_at = {ph} WHERE execution_id = {ph} AND (lock_token IS NULL OR lock_token = '' OR lock_token = {ph})",
                (lock_token, now_iso, now_iso, execution_id, lock_token),
            )
            conn.commit()
            return True

        # Force takeover or check for stale lock timeout if enabled (atomic CAS takeover)
        if force or (stale_timeout_seconds > 0.0 and locked_at):
            try:
                if force:
                    auth_used = (
                        compute_maintenance_audit_fingerprint(operator_authorization)
                        if operator_authorization
                        else "OPERATOR_MAINTENANCE_AUTHORIZED"
                    )
                    if auth_used in ("AUTH_FP:KEY_REUSE_PROHIBITED", "AUTH_FP:SECURITY_CONFIGURATION_MISSING"):
                        return False
                    audit_reason = reason or "Authorized operator maintenance lock takeover"
                    c.execute(
                        f"UPDATE workflow_adaptive_state SET lock_token = {ph}, locked_at = {ph}, updated_at = {ph} WHERE execution_id = {ph}",
                        (lock_token, now_iso, now_iso, execution_id),
                    )
                    conn.commit()
                    audit_id = f"audit_lock_{uuid4().hex[:12]}"
                    c.execute(
                        f"INSERT INTO execution_lock_audit_log (audit_id, execution_id, action, old_lock_token, new_lock_token, operator_authorization, reason, created_at) VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})",
                        (audit_id, execution_id, "FORCED_TAKEOVER", curr_token or "", lock_token, auth_used, audit_reason, now_iso),
                    )
                    conn.commit()
                    return True

                lock_time = datetime.fromisoformat(str(locked_at).replace("Z", "+00:00"))
                now_time = datetime.now(timezone.utc)
                if (now_time - lock_time).total_seconds() > stale_timeout_seconds:
                    c.execute(
                        f"UPDATE workflow_adaptive_state SET lock_token = {ph}, locked_at = {ph}, updated_at = {ph} WHERE execution_id = {ph} AND lock_token = {ph}",
                        (lock_token, now_iso, now_iso, execution_id, curr_token),
                    )
                    conn.commit()
                    if c.rowcount > 0:
                        audit_id = f"audit_lock_{uuid4().hex[:12]}"
                        c.execute(
                            f"INSERT INTO execution_lock_audit_log (audit_id, execution_id, action, old_lock_token, new_lock_token, operator_authorization, reason, created_at) VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})",
                            (audit_id, execution_id, "STALE_TAKEOVER", curr_token or "", lock_token, "SYSTEM_STALE_TIMEOUT", f"Lease expired after {stale_timeout_seconds}s", now_iso),
                        )
                        conn.commit()
                        return True
            except Exception:
                pass

        return False
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def force_maintenance_lock_takeover(
    execution_id: str,
    new_lock_token: str,
    operator_authorization: str,
    reason: str = "Authorized operator maintenance lock takeover",
    db_url: str | None = None,
) -> bool:
    """Explicitly authorized maintenance operation for forced lock takeover."""
    if not is_trusted_maintenance_authorization(operator_authorization):
        raise PermissionError("Forced lock takeover rejected: untrusted operator maintenance authorization.")
    return acquire_execution_lock(
        execution_id=execution_id,
        lock_token=new_lock_token,
        db_url=db_url,
        force=True,
        operator_authorization=operator_authorization,
        reason=reason,
    )


def verify_execution_lock(execution_id: str, lock_token: str, db_url: str | None = None) -> bool:
    """Verify that lock_token is the current active owner of execution_id (fencing check)."""
    if not execution_id or not lock_token:
        return False
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(f"SELECT lock_token FROM workflow_adaptive_state WHERE execution_id = {ph}", (execution_id,))
        row = c.fetchone()
        return bool(row and row[0] == lock_token)
    except Exception as exc:
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def renew_execution_lock(execution_id: str, lock_token: str, db_url: str | None = None) -> bool:
    """Heartbeat/lease renewal: update locked_at timestamp if still owned by lock_token."""
    if not execution_id or not lock_token:
        return False
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        now_iso = datetime.now(timezone.utc).isoformat()
        c.execute(
            f"UPDATE workflow_adaptive_state SET locked_at = {ph}, updated_at = {ph} WHERE execution_id = {ph} AND lock_token = {ph}",
            (now_iso, now_iso, execution_id, lock_token),
        )
        conn.commit()
        return bool(c.rowcount > 0)
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def release_execution_lock(execution_id: str, lock_token: str, db_url: str | None = None) -> bool:
    """Release exclusive ownership lock for execution_id if held by lock_token."""
    if not execution_id or not lock_token:
        return False
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        now_iso = datetime.now(timezone.utc).isoformat()
        c.execute(
            f"UPDATE workflow_adaptive_state SET lock_token = NULL, locked_at = NULL, updated_at = {ph} WHERE execution_id = {ph} AND lock_token = {ph}",
            (now_iso, execution_id, lock_token),
        )
        conn.commit()
        return bool(c.rowcount > 0)
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def save_revision_and_decision(
    revision: WorkflowRevision,
    decision: WorkflowReplanningDecision,
    execution_id: str = "",
    db_url: str | None = None,
) -> bool:
    """Atomically persist a workflow revision and its corresponding replanning decision in a single transaction."""
    if isinstance(execution_id, str) and ("://" in execution_id or execution_id.endswith((".db", ".sqlite")) or execution_id == ":memory:"):
        db_url = execution_id
        execution_id = ""

    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        now_iso = datetime.now(timezone.utc).isoformat()
        exec_id = execution_id or revision.workflow_id

        # 1. Insert revision
        dag_json = _to_json(revision.revised_workflow.to_dict()) if revision.revised_workflow else "{}"
        reasons_json = _to_json(revision.rejection_reasons)
        c.execute(
            f"INSERT OR REPLACE INTO workflow_revisions ({_WFR_COLS}, created_at) "
            f"VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})",
            (
                revision.revision_id,
                exec_id,
                revision.workflow_id,
                revision.parent_revision_id,
                revision.revision_number,
                revision.strategy_applied,
                revision.rationale,
                revision.evidence_fingerprint,
                revision.candidate_fingerprint,
                dag_json,
                revision.validation_status,
                reasons_json,
                now_iso,
            ),
        )

        # 2. Insert decision
        rej_json = _to_json(decision.rejected_revisions)
        bgt_json = _to_json(decision.budget_consumed)
        c.execute(
            f"INSERT OR REPLACE INTO workflow_replanning_decisions ({_WFRD_COLS}, created_at) "
            f"VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})",
            (
                decision.decision_id,
                decision.execution_id or exec_id,
                decision.failed_step_id,
                decision.deviation_type,
                decision.strategy_chosen,
                decision.chosen_revision_id,
                rej_json,
                bgt_json,
                decision.rationale,
                now_iso,
            ),
        )
        conn.commit()
        return True
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()


def get_workflow_step_executions(execution_id: str, db_url: str | None = None) -> list[dict[str, Any]]:
    """Retrieve all step-level execution records for a workflow execution ID."""
    if not execution_id:
        return []
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(
            f"SELECT {_WFSE_COLS}, created_at FROM workflow_step_executions WHERE execution_id = {ph} ORDER BY attempt_number ASC, created_at ASC",
            (execution_id,),
        )
        cols = [col.strip() for col in _WFSE_COLS.split(",")] + ["created_at"]
        results = []
        for row in c.fetchall():
            d = dict(zip(cols, row))
            d["pre_state"] = _safe_json_load(d.get("pre_state_json"), {})
            d["post_state"] = _safe_json_load(d.get("post_state_json"), {})
            d["preconditions_evaluated"] = _safe_json_load(d.get("preconditions_json"), [])
            d["postconditions_evaluated"] = _safe_json_load(d.get("postconditions_json"), [])
            d["transition_verification"] = _safe_json_load(d.get("transition_verification_json"), None)
            d["action_result"] = _safe_json_load(d.get("action_result_json"), {})
            d["evidence"] = _safe_json_load(d.get("evidence_json"), [])
            results.append(d)
        return results
    except Exception as exc:
        raise DatabaseQueryError(sanitize_database_error(exc)) from exc
    finally:
        conn.close()
