"""Run storage: SQLite by default, optional PostgreSQL via db_url DSN."""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path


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
    AssertionResult,
    Evidence,
    FunctionalAction,
    PageSnapshot,
    PrioritizationScore,
    RunResult,
    StepResult,
    TestCase,
    TestExecutionAttempt,
)

_DEFAULT_DB = "qa_agent_runs.sqlite"


def _safe_json_load(val: object, default: object) -> object:
    if not val or not isinstance(val, str):
        return default
    try:
        parsed = json.loads(val)
        return parsed if isinstance(parsed, type(default)) else default
    except Exception:
        return default


def _open(db_url: str | None):
    """Return (connection, placeholder_char). SQLite unless a postgresql:// DSN is given."""
    if db_url and db_url.startswith("postgresql"):
        try:
            import psycopg2  # type: ignore
            return psycopg2.connect(db_url), "%s"
        except ImportError:
            pass
    path = db_url if (db_url and not db_url.startswith("postgresql")) else _DEFAULT_DB
    return sqlite3.connect(path), "?"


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

    try:
        c.execute("CREATE INDEX IF NOT EXISTS idx_tea_run_id ON test_execution_attempts(run_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_tea_app_sig ON test_execution_attempts(application_name, test_signature)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_tea_test_id ON test_execution_attempts(test_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_tph_run_id ON test_prioritization_history(run_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_tph_sig ON test_prioritization_history(test_signature)")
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
        json.dumps(getattr(tc, "preconditions", []) or []),
        json.dumps(getattr(tc, "steps", []) or []),
        json.dumps([a.to_dict() if hasattr(a, "to_dict") else a for a in (getattr(tc, "actions", []) or [])]),
        getattr(tc, "expected", "") or "",
        json.dumps([ar.to_dict() if hasattr(ar, "to_dict") else ar for ar in (getattr(tc, "assertion_results", []) or [])]),
        getattr(tc, "start_time", None) or "",
        float(getattr(tc, "duration_ms", 0.0) or 0.0),
        getattr(tc, "page_url", "") or "",
        getattr(tc, "failure_reason", "") or "",
        json.dumps([{"kind": getattr(e, "kind", ""), "path": getattr(e, "path", None), "detail": getattr(e, "detail", "")} for e in (getattr(tc, "evidence", []) or [])]),
        json.dumps(getattr(tc, "console_errors", []) or []),
        json.dumps(getattr(tc, "network_errors", []) or []),
        getattr(tc, "linked_finding_id", None),
        json.dumps([sr.to_dict() if hasattr(sr, "to_dict") else sr for sr in (getattr(tc, "step_results", []) or [])]),
        getattr(tc, "provenance", "predefined") or "predefined",
        getattr(tc, "cleanup_error", "") or "",
        getattr(tc, "failure_diagnosis", "") or "",
        getattr(tc, "rationale", "") or "",
        getattr(tc, "source_observation", "") or "",
    )


def save_run(result: RunResult, db_url: str | None = None) -> None:
    """Persist a completed run to the database."""
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        tc_cols = "run_id,id,title,category,priority,status,actual,description,preconditions_json,steps_json,actions_json,expected,assertion_results_json,start_time,duration_ms,page_url,failure_reason,evidence_json,console_errors_json,network_errors_json,linked_finding_id,step_results_json,provenance,cleanup_error,failure_diagnosis,rationale,source_observation"
        placeholders = ",".join([ph] * 27)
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
                 result.output_dir, json.dumps(result.metrics), json.dumps(result.regression),
                 json.dumps({"url": result.request.url, "application_name": result.request.application_name,
                             "environment": result.request.environment}),
                 json.dumps(getattr(result, "flow_graph", []) or []),
                 json.dumps(getattr(result, "healing_events", []) or []),
                 json.dumps(getattr(result, "decision_events", []) or []),
                 json.dumps(getattr(result, "ai_metadata", {}) or {}),
                 json.dumps(getattr(result, "risk_assessment", {}) or {}),
                 json.dumps(getattr(result, "coverage", {}) or {}),
                 json.dumps(getattr(result, "adaptive_telemetry", {}) or {})),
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
                    f"rationale=EXCLUDED.rationale, source_observation=EXCLUDED.source_observation",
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
                 result.output_dir, json.dumps(result.metrics), json.dumps(result.regression),
                 json.dumps({"url": result.request.url, "application_name": result.request.application_name,
                             "environment": result.request.environment}),
                 json.dumps(getattr(result, "flow_graph", []) or []),
                 json.dumps(getattr(result, "healing_events", []) or []),
                 json.dumps(getattr(result, "decision_events", []) or []),
                 json.dumps(getattr(result, "ai_metadata", {}) or {}),
                 json.dumps(getattr(result, "risk_assessment", {}) or {}),
                 json.dumps(getattr(result, "coverage", {}) or {}),
                 json.dumps(getattr(result, "adaptive_telemetry", {}) or {})),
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
                 json.dumps(p.metrics), p.screenshot, p.dark_screenshot,
                 p.accessibility_screenshot, json.dumps(p.interaction_screenshots)),
            )

        if getattr(result, "execution_attempts", None):
            attempts_ph = ",".join([ph] * 19)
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
                    f"provenance=EXCLUDED.provenance"
                )
            else:
                tea_sql = f"INSERT OR REPLACE INTO test_execution_attempts ({_TEA_COLS}) VALUES ({attempts_ph})"
            for att in result.execution_attempts:
                c.execute(tea_sql, _tea_values(att))

        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
    finally:
        conn.close()
        
def delete_all_runs(db_url: str | None = None) -> None:
    import shutil
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute("DELETE FROM runs")
        c.execute("DELETE FROM findings")
        c.execute("DELETE FROM pages")
        c.execute("DELETE FROM test_cases")
        c.execute("DELETE FROM test_execution_attempts")
        c.execute("DELETE FROM test_prioritization_history")
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
    finally:
        conn.close()
    
    # Also delete the artifacts folder
    import os
    try:
        if "QA_ARTIFACT_DIR" in os.environ:
            artifact_dir = Path(os.environ["QA_ARTIFACT_DIR"])
        else:
            artifact_dir = Path(os.getcwd()) / "artifacts"
        if artifact_dir.exists():
            for item in artifact_dir.iterdir():
                if item.is_dir():
                    shutil.rmtree(item)
    except Exception:
        pass

def delete_run(run_id: str, db_url: str | None = None) -> None:
    import shutil
    output_root = get_run_output_dir(run_id, db_url)
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(f"DELETE FROM runs WHERE run_id={ph}", (run_id,))
        c.execute(f"DELETE FROM findings WHERE run_id={ph}", (run_id,))
        c.execute(f"DELETE FROM pages WHERE run_id={ph}", (run_id,))
        c.execute(f"DELETE FROM test_cases WHERE run_id={ph}", (run_id,))
        c.execute(f"DELETE FROM test_execution_attempts WHERE run_id={ph}", (run_id,))
        c.execute(f"DELETE FROM test_prioritization_history WHERE run_id={ph}", (run_id,))
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
    finally:
        conn.close()
    
    # Also delete the artifact folder
    import os
    try:
        if not output_root:
            if "QA_OUTPUT_DIR" in os.environ:
                output_root = os.environ["QA_OUTPUT_DIR"]
            elif "QA_ARTIFACT_DIR" in os.environ:
                output_root = os.environ["QA_ARTIFACT_DIR"]
            else:
                output_root = str(Path(os.getcwd()) / "artifacts")
        run_dir = Path(output_root) / run_id
        if run_dir.is_dir():
            shutil.rmtree(run_dir)
    except Exception:
        pass

def list_runs(db_url: str | None = None, limit: int = 50) -> list[dict]:
    """Return summary rows for recent runs."""
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(
            "SELECT run_id,application_name,status,pages_count,findings_count,"
            "accessibility_score,created_at FROM runs ORDER BY created_at DESC LIMIT " + ph,
            (limit,),
        )
        cols = ["run_id", "application_name", "status", "pages_count",
                "findings_count", "accessibility_score", "created_at"]
        return [dict(zip(cols, row)) for row in c.fetchall()]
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
        c.execute(
            f"SELECT id, title, category, priority, status, actual, "
            f"description, preconditions_json, steps_json, actions_json, "
            f"expected, assertion_results_json, start_time, duration_ms, "
            f"page_url, failure_reason, evidence_json, console_errors_json, "
            f"network_errors_json, linked_finding_id, step_results_json, "
            f"provenance, cleanup_error, failure_diagnosis, "
            f"rationale, source_observation "
            f"FROM test_cases WHERE run_id={ph}",
            (run_id,),
        )
        test_cases: list[TestCase] = []

        def _safe_json_load(val: object, default: object) -> object:
            if not val or not isinstance(val, str):
                return default
            try:
                parsed = json.loads(val)
                return parsed if isinstance(parsed, type(default)) else default
            except Exception:
                return default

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
    "evidence_paths_json,provenance"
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
        json.dumps([sr.to_dict() if hasattr(sr, "to_dict") else sr for sr in (attempt.step_results or [])]),
        json.dumps([ar.to_dict() if hasattr(ar, "to_dict") else ar for ar in (attempt.assertion_results or [])]),
        str(attempt.failure_reason or ""),
        str(attempt.failure_diagnosis or ""),
        json.dumps(list(attempt.console_errors or [])),
        json.dumps(list(attempt.network_errors or [])),
        json.dumps(list(attempt.evidence_paths or [])),
        str(attempt.provenance or "predefined"),
    )


def _row_to_attempt(row: tuple) -> TestExecutionAttempt:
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
        created_at=row[19] if len(row) > 19 else None,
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
        placeholders = ",".join([ph] * 19)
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
                f"provenance=EXCLUDED.provenance"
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
