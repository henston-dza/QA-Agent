"""Run storage: SQLite by default, optional PostgreSQL via db_url DSN."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from qa_agent.core.models import PageSnapshot, RunResult, TestCase

_DEFAULT_DB = "qa_agent_runs.sqlite"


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
    c.execute(f"""CREATE TABLE IF NOT EXISTS runs (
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
            ]:
                if col not in existing_runs_cols:
                    c.execute(f"ALTER TABLE runs ADD COLUMN {col} TEXT DEFAULT {default}")
        except Exception:
            pass

    c.execute(f"""CREATE TABLE IF NOT EXISTS test_cases (
        run_id TEXT, id TEXT, title TEXT, category TEXT, priority TEXT,
        PRIMARY KEY (run_id, id)
    )""")
    conn.commit()


def save_run(result: RunResult, db_url: str | None = None) -> None:
    """Persist a completed run to the database."""
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        if ph == "%s":
            c.execute(
                f"INSERT INTO runs (run_id,application_name,status,pages_count,"
                f"findings_count,accessibility_score,output_dir,metrics_json,regression_json,request_json,"
                f"flow_graph_json,healing_events_json,decision_events_json,ai_metadata_json,risk_assessment_json)"
                f" VALUES ({ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph})"
                f" ON CONFLICT (run_id) DO UPDATE SET "
                f"application_name=EXCLUDED.application_name, status=EXCLUDED.status, pages_count=EXCLUDED.pages_count,"
                f"findings_count=EXCLUDED.findings_count, accessibility_score=EXCLUDED.accessibility_score,"
                f"output_dir=EXCLUDED.output_dir, metrics_json=EXCLUDED.metrics_json, regression_json=EXCLUDED.regression_json,"
                f"request_json=EXCLUDED.request_json, flow_graph_json=EXCLUDED.flow_graph_json,"
                f"healing_events_json=EXCLUDED.healing_events_json, decision_events_json=EXCLUDED.decision_events_json,"
                f"ai_metadata_json=EXCLUDED.ai_metadata_json, risk_assessment_json=EXCLUDED.risk_assessment_json",
                (result.run_id, result.request.application_name, result.status,
                 len(result.pages), len(result.findings), result.accessibility_score,
                 result.output_dir, json.dumps(result.metrics), json.dumps(result.regression),
                 json.dumps({"url": result.request.url, "application_name": result.request.application_name,
                             "environment": result.request.environment}),
                 json.dumps(getattr(result, "flow_graph", []) or []),
                 json.dumps(getattr(result, "healing_events", []) or []),
                 json.dumps(getattr(result, "decision_events", []) or []),
                 json.dumps(getattr(result, "ai_metadata", {}) or {}),
                 json.dumps(getattr(result, "risk_assessment", {}) or {})),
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
                    f"INSERT INTO test_cases (run_id,id,title,category,priority)"
                    f" VALUES ({ph},{ph},{ph},{ph},{ph})"
                    f" ON CONFLICT (run_id, id) DO UPDATE SET "
                    f"title=EXCLUDED.title, category=EXCLUDED.category, priority=EXCLUDED.priority",
                    (result.run_id, tc.id, tc.title, tc.category, tc.priority),
                )
        else:
            c.execute(
                f"INSERT OR REPLACE INTO runs (run_id,application_name,status,pages_count,"
                f"findings_count,accessibility_score,output_dir,metrics_json,regression_json,request_json,"
                f"flow_graph_json,healing_events_json,decision_events_json,ai_metadata_json,risk_assessment_json)"
                f" VALUES ({ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph})",
                (result.run_id, result.request.application_name, result.status,
                 len(result.pages), len(result.findings), result.accessibility_score,
                 result.output_dir, json.dumps(result.metrics), json.dumps(result.regression),
                 json.dumps({"url": result.request.url, "application_name": result.request.application_name,
                             "environment": result.request.environment}),
                 json.dumps(getattr(result, "flow_graph", []) or []),
                 json.dumps(getattr(result, "healing_events", []) or []),
                 json.dumps(getattr(result, "decision_events", []) or []),
                 json.dumps(getattr(result, "ai_metadata", {}) or {}),
                 json.dumps(getattr(result, "risk_assessment", {}) or {})),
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
                    f"INSERT OR REPLACE INTO test_cases (run_id,id,title,category,priority)"
                    f" VALUES ({ph},{ph},{ph},{ph},{ph})",
                    (result.run_id, tc.id, tc.title, tc.category, tc.priority),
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
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        c = conn.cursor()
        c.execute(f"DELETE FROM runs WHERE run_id={ph}", (run_id,))
        c.execute(f"DELETE FROM findings WHERE run_id={ph}", (run_id,))
        c.execute(f"DELETE FROM pages WHERE run_id={ph}", (run_id,))
        c.execute(f"DELETE FROM test_cases WHERE run_id={ph}", (run_id,))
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
        if "QA_ARTIFACT_DIR" in os.environ:
            artifact_dir = Path(os.environ["QA_ARTIFACT_DIR"])
        else:
            artifact_dir = Path(os.getcwd()) / "artifacts"
        run_dir = artifact_dir / run_id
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
            f"decision_events_json,ai_metadata_json,risk_assessment_json "
            f"FROM runs WHERE run_id={ph}", (run_id,),
        )
        row = c.fetchone()
        if not row:
            return None
        keys = [
            "run_id", "application_name", "status", "accessibility_score", "output_dir",
            "metrics_json", "regression_json", "request_json", "flow_graph_json",
            "healing_events_json", "decision_events_json", "ai_metadata_json", "risk_assessment_json",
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
            f"SELECT id, title, category, priority FROM test_cases WHERE run_id={ph}",
            (run_id,),
        )
        test_cases: list[TestCase] = []
        for row in c.fetchall():
            tc_id, title, category, priority = row
            test_cases.append(
                TestCase(
                    id=tc_id or "",
                    title=title or "",
                    category=category or "functional",
                    priority=priority or "Medium",
                    steps=[],
                    expected="",
                    destructive=False,
                )
            )
        return test_cases
    except Exception:
        return []
    finally:
        conn.close()
