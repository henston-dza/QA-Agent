import json
import os
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import qa_agent
from qa_agent.browser import PlaywrightBrowser
from qa_agent.database import (
    get_run_execution_attempts,
    get_run_record,
    list_runs,
    save_run,
)
from qa_agent.models import (
    AdaptiveExecutionConfig,
    Credentials,
    RunRequest,
    RunResult,
)
from qa_agent.server import _recover_artifacts
from qa_agent.agent import AutonomousTestingAgent


def main():
    print("=== LIVE OWASP JUICE SHOP INTEGRATION RUN ===")
    req = RunRequest(
        url="http://localhost:3001/#/",
        application_name="OWASP Juice Shop",
        description="Live Playwright validation against local OWASP Juice Shop",
        environment="QA",
        max_pages=3,
        max_depth=1,
        headless=True,
        allow_mutations=True,
        adaptive_mode=True,
        adaptive_config=AdaptiveExecutionConfig(
            max_iterations=2,
            max_executed_tests=2,
            max_elapsed_seconds=45.0,
            max_browser_actions=20,
        ),
        credentials=Credentials(
            username="admin@juice-sh.op",
            password="admin123",
            username_selector="#email",
            password_selector="#password",
            submit_selector="#loginButton",
            authenticated_url="http://localhost:3001/#/search",
            session_cookie_name="token",
        ),
    )

    agent = AutonomousTestingAgent(PlaywrightBrowser())
    start = time.perf_counter()
    result = agent.run(req, "artifacts")
    elapsed = time.perf_counter() - start

    print(f"\n[OK] Run Completed in {elapsed:.2f}s")
    print(f"Run ID: {result.run_id}")
    print(f"Status: {result.status}")
    print(f"Pages Discovered: {len(result.pages)}")
    print(f"Test Cases Executed: {len(result.test_cases)}")
    print(f"Execution Attempts: {len(result.execution_attempts)}")
    print(f"Artifact Dir: {result.artifact_dir}")

    # Verify SQLite database persistence
    rec = get_run_record(result.run_id)
    assert rec is not None, "Run record missing from database"
    assert rec["application_name"] == "OWASP Juice Shop"
    assert "adaptive_telemetry_json" in rec
    print("[OK] Verified run record in SQLite database")

    attempts = get_run_execution_attempts(result.run_id)
    print(f"[OK] Verified {len(attempts)} execution attempts in SQLite database")

    # Verify report regeneration
    rep_path = result.artifact_dir / "report.json"
    assert rep_path.exists(), "report.json does not exist"
    rep_data = json.loads(rep_path.read_text(encoding="utf-8"))

    # Verify secrets redacted
    req_creds = rep_data.get("request", {}).get("credentials", {})
    assert req_creds.get("password") == "[REDACTED]", "Password was not redacted"
    print("[OK] Confirmed credentials redacted in report")

    # Re-run recovery
    recovered_dir = _recover_artifacts(result.run_id)
    assert (recovered_dir / "report.json").exists()
    rec_data = json.loads((recovered_dir / "report.json").read_text(encoding="utf-8"))
    assert rec_data.get("run_id") == result.run_id
    assert "adaptive_telemetry" in rec_data
    assert "execution_attempts" in rec_data
    print("[OK] Confirmed report regeneration preserves adaptive telemetry and execution attempts")


if __name__ == "__main__":
    main()
