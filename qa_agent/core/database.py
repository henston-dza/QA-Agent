"""Run storage: SQLite by default, optional PostgreSQL via db_url DSN."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from qa_agent.core.models import RunResult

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
    # Migrate existing databases that lack the new columns (safe no-op if they exist)
    for col, default in [
        ("accessibility_screenshot", "NULL"),
        ("interaction_screenshots_json", "'[]'"),
    ]:
        try:
            c.execute(f"ALTER TABLE pages ADD COLUMN {col} TEXT DEFAULT {default}")
        except Exception:
            pass  # Column already exists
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
        c.execute(
            f"INSERT OR REPLACE INTO runs (run_id,application_name,status,pages_count,"
            f"findings_count,accessibility_score,output_dir,metrics_json,regression_json,request_json)"
            f" VALUES ({ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph})",
            (result.run_id, result.request.application_name, result.status,
             len(result.pages), len(result.findings), result.accessibility_score,
             result.output_dir, json.dumps(result.metrics), json.dumps(result.regression),
             json.dumps({"url": result.request.url, "application_name": result.request.application_name,
                         "environment": result.request.environment})),
        )
        for f in result.findings:
            c.execute(
                f"INSERT OR REPLACE INTO findings (id,run_id,title,severity,priority,module,"
                f"expected,actual,suggested_root_cause,suggested_fix) VALUES "
                f"({ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph})",
                (f.id, result.run_id, f.title, f.severity.value, f.priority, f.module,
                 f.expected, f.actual, f.suggested_root_cause, f.suggested_fix),
            )
        for p in result.pages:
            c.execute(
                f"INSERT INTO pages (run_id,url,title,status,browser,metrics_json,screenshot,dark_screenshot,"
                f"accessibility_screenshot,interaction_screenshots_json)"
                f" VALUES ({ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph})",
                (result.run_id, p.url, p.title, p.status, p.browser,
                 json.dumps(p.metrics), p.screenshot, p.dark_screenshot,
                 p.accessibility_screenshot, json.dumps(p.interaction_screenshots)),
            )
        for tc in result.test_cases:
            c.execute(
                f"INSERT OR REPLACE INTO test_cases (run_id,id,title,category,priority)"
                f" VALUES ({ph},{ph},{ph},{ph},{ph})",
                (result.run_id, tc.id, tc.title, tc.category, tc.priority),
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
            "SELECT run_id,application_name,status,accessibility_score,metrics_json,regression_json,request_json "
            f"FROM runs WHERE run_id={ph}", (run_id,),
        )
        row = c.fetchone()
        if not row:
            return None
        keys = ["run_id", "application_name", "status", "accessibility_score", "metrics_json", "regression_json", "request_json"]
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
            "SELECT id,title,severity,priority,module,expected,actual "
            f"FROM findings WHERE run_id={ph}",
            (run_id,),
        )
        cols = ["id", "title", "severity", "priority", "module", "expected", "actual"]
        return [dict(zip(cols, row)) for row in c.fetchall()]
    except Exception:
        return []
    finally:
        conn.close()
