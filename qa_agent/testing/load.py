"""Opt-in load testing: k6 (primary) and Locust (optional) for explicitly authorized non-production targets."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from qa_agent.core.models import Evidence, Finding, RunRequest, Severity


def run_k6_smoke(request: RunRequest, output_dir: Path) -> tuple[list[Finding], list[str]]:
    """Run a k6 smoke test if authorized and k6 is installed."""
    if not request.load_test_authorized:
        return [], []
    executable = shutil.which("k6")
    if not executable:
        notes = ["Load test requested but k6 is not installed; no load traffic was generated."]
        if request.locust_authorized:
            return run_locust_smoke(request, output_dir)
        return [], notes

    script = output_dir / "k6-smoke.js"
    summary = output_dir / "k6-summary.json"
    script.write_text(
        "import http from 'k6/http'; import { check } from 'k6';"
        " export const options = { vus: __VUS__, duration: '__DUR__s',"
        " thresholds: { http_req_failed: ['rate<0.01'], http_req_duration: ['p(95)<2000'] } };"
        " export default function () { const r = http.get('__URL__');"
        " check(r, { 'status is below 400': x => x.status < 400 }); }"
        .replace("__VUS__", str(request.load_virtual_users))
        .replace("__DUR__", str(request.load_duration_seconds))
        .replace("__URL__", request.url),
        encoding="utf-8",
    )
    completed = subprocess.run(
        [executable, "run", "--summary-export", str(summary), str(script)],
        capture_output=True, text=True,
        timeout=max(60, request.load_duration_seconds + 30), check=False,
    )
    if completed.returncode == 0:
        return [], [f"k6 smoke: {request.load_virtual_users} VUs × {request.load_duration_seconds}s — PASSED."]
    detail = (completed.stderr or completed.stdout)[-1000:]
    return [Finding(
        "PERF-K6-001", "Authorized k6 smoke test failed",
        Severity.HIGH, "P1", "performance",
        [f"Run k6 against {request.url}"],
        "The authorized load test completes within its error and latency thresholds.",
        detail,
        "Target capacity, network conditions, or load-test configuration may be inadequate.",
        "Review k6 summary metrics and server telemetry; tune capacity or thresholds before the next run.",
        [Evidence("load-test", str(summary), "k6 summary")],
    )], []


def run_locust_smoke(request: RunRequest, output_dir: Path) -> tuple[list[Finding], list[str]]:
    """Run a Locust headless smoke test if authorized and locust is installed."""
    if not request.locust_authorized:
        return [], []
    executable = shutil.which("locust")
    if not executable:
        return [], ["Locust smoke test requested but locust is not installed (pip install locust)."]

    locustfile = output_dir / "locustfile.py"
    csv_prefix = str(output_dir / "locust")
    locustfile.write_text(
        f"from locust import HttpUser, task, between\n\n"
        f"class QAUser(HttpUser):\n"
        f"    wait_time = between(1, 2)\n"
        f"    host = {request.url!r}\n\n"
        f"    @task\n"
        f"    def index(self):\n"
        f"        self.client.get('/')\n",
        encoding="utf-8",
    )
    completed = subprocess.run(
        [
            executable, "--headless",
            "--users", str(request.load_virtual_users),
            "--spawn-rate", str(max(1, request.load_virtual_users // 5)),
            "-H", request.url,
            "-t", f"{request.load_duration_seconds}s",
            "--csv", csv_prefix,
            "-f", str(locustfile),
        ],
        capture_output=True, text=True,
        timeout=max(90, request.load_duration_seconds + 60), check=False,
    )
    if completed.returncode == 0:
        return [], [
            f"Locust smoke: {request.load_virtual_users} users × {request.load_duration_seconds}s — PASSED. "
            f"CSV results at {csv_prefix}_stats.csv"
        ]
    detail = (completed.stderr or completed.stdout)[-1000:]
    return [Finding(
        "PERF-LOCUST-001", "Authorized Locust smoke test failed",
        Severity.HIGH, "P1", "performance",
        [f"Run locust against {request.url}"],
        "The authorized Locust smoke test completes without failures.",
        detail,
        "Target capacity or network conditions may be inadequate.",
        "Review Locust CSV output; tune spawn rate and user count before the next run.",
        [Evidence("load-test", csv_prefix + "_stats.csv", "Locust summary CSV")],
    )], []
