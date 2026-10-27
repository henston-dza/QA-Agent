"""Command-line interface for the Autonomous QA Agent."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from qa_agent.core.env import load_environment

load_environment()

from qa_agent.core.models import RunRequest
from qa_agent.exports.server import serve
from qa_agent.orchestration.agent import AutonomousTestingAgent


def main() -> None:
    parser = argparse.ArgumentParser(prog="qa-agent", description="Autonomous AI Software Testing Agent")
    commands = parser.add_subparsers(dest="command", required=True)

    # ── run ──────────────────────────────────────────────────────────────────
    run_cmd = commands.add_parser("run", help="Execute a QA run from a JSON request file")
    run_cmd.add_argument("request", help="Path to a RunRequest JSON file")
    run_cmd.add_argument("--output", default="artifacts", help="Output directory (default: artifacts)")
    # Override flags for quick CLI usage without editing the JSON
    run_cmd.add_argument("--test-logout",        action="store_true", help="Enable logout detection")
    run_cmd.add_argument("--test-session-timeout", action="store_true", help="Enable session timeout probe")
    run_cmd.add_argument("--dark-mode",          action="store_true", help="Enable dark-mode rendering pass")
    run_cmd.add_argument("--parallel",           action="store_true", help="Run configured browsers in parallel")
    run_cmd.add_argument("--csrf-check",         action="store_true", help="Check forms for CSRF tokens")
    run_cmd.add_argument("--rate-limit-check",   action="store_true", help="Probe API endpoints for rate limiting")
    run_cmd.add_argument("--file-upload-check",  action="store_true", help="Check file upload inputs for type restrictions")
    run_cmd.add_argument("--detect-overlaps",    action="store_true", help="Detect overlapping interactive elements")
    run_cmd.add_argument("--test-data-persistence", action="store_true", help="Test data persistence after form submit")
    run_cmd.add_argument("--locust",             action="store_true", help="Enable Locust smoke test")
    run_cmd.add_argument("--keyboard-nav",       action="store_true", help="Enable keyboard navigation probe (Tab + arrow keys)")
    run_cmd.add_argument("--adaptive",           action="store_true", help="Enable adaptive test execution")
    run_cmd.add_argument("--db-url",             default=None, help="Database URL (default: SQLite qa_agent_runs.sqlite)")

    # ── serve ────────────────────────────────────────────────────────────────
    host_cmd = commands.add_parser("serve", help="Start the local API + optional React dashboard")
    host_cmd.add_argument("--port",   type=int, default=8080, help="Port (default: 8080)")
    host_cmd.add_argument("--host",   default="127.0.0.1",     help="Bind address (default: 127.0.0.1)")
    host_cmd.add_argument("--output", default="artifacts",    help="Artifacts directory")

    # ── chat ─────────────────────────────────────────────────────────────────
    chat_cmd = commands.add_parser("chat", help="Ask questions about a specific QA run")
    chat_cmd.add_argument("--run-id", required=True, help="Run ID to query")
    chat_cmd.add_argument("query",                   help="Question to ask the AI")
    chat_cmd.add_argument("--output", default="artifacts")

    args = parser.parse_args()

    # ── Dispatch ─────────────────────────────────────────────────────────────
    if args.command == "serve":
        serve(host=args.host, port=args.port, output_dir=args.output)
        return

    if args.command == "chat":
        from qa_agent.exports.chat import ask_chat
        print(ask_chat(args.run_id, args.query, args.output))
        return

    # "run" command
    data = json.loads(Path(args.request).read_text(encoding="utf-8"))

    # CLI flags override JSON values
    if args.test_logout:        data["test_logout"] = True
    if args.test_session_timeout: data["test_session_timeout"] = True
    if args.dark_mode:          data["dark_mode_testing"] = True
    if args.parallel:           data["parallel_browsers"] = True
    if args.csrf_check:         data["csrf_check"] = True
    if args.rate_limit_check:   data["rate_limit_check"] = True
    if args.file_upload_check:  data["file_upload_check"] = True
    if args.detect_overlaps:    data["detect_overlaps"] = True
    if args.test_data_persistence: data["test_data_persistence"] = True
    if args.locust:             data["locust_authorized"] = True
    if args.keyboard_nav:       data["test_keyboard_navigation"] = True
    if args.adaptive:           data["adaptive_mode"] = True
    if args.db_url:             data["db_url"] = args.db_url

    try:
        request = RunRequest.from_dict(data)
    except ValueError as exc:
        raise SystemExit(f"Invalid run request: {exc}") from exc
    result = AutonomousTestingAgent().run(request, args.output)
    print(json.dumps({
        "run_id": result.run_id,
        "status": result.status,
        "pages": len(result.pages),
        "findings": len(result.findings),
        "accessibility_score": result.accessibility_score,
        "report": str(result.artifact_dir / "report.html"),
    }, indent=2))


if __name__ == "__main__":
    main()
