import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from qa_agent.core.database import _init, delete_run, get_run_findings, save_run
from qa_agent.core.models import Finding, RunRequest, RunResult, Severity
from qa_agent.exports.server import app, _validate_run_id, _recover_artifacts
from qa_agent.logic.safety import SafetyError, validate_scope


class SecurityAndApiTests(unittest.TestCase):
    def test_cloud_metadata_ssrf_blocked(self):
        """Verify that cloud metadata IP and hostnames are rejected by scope validation."""
        req_aws = RunRequest(url="http://169.254.169.254/latest/meta-data/")
        with self.assertRaises(SafetyError) as ctx:
            validate_scope(req_aws)
        self.assertIn("169.254.169.254", str(ctx.exception))

        req_gcp = RunRequest(url="http://metadata.google.internal/computeMetadata/v1/")
        with self.assertRaises(SafetyError) as ctx:
            validate_scope(req_gcp)
        self.assertIn("169.254.169.254", str(ctx.exception))

    def test_local_dev_target_allowed(self):
        """Verify local development URLs remain valid."""
        req_local = RunRequest(url="http://127.0.0.1:8000")
        validate_scope(req_local)  # Should not raise

        req_lh = RunRequest(url="http://localhost:3000")
        validate_scope(req_lh)  # Should not raise

    def test_run_id_validation_prevents_path_traversal(self):
        """Verify _validate_run_id rejects directory traversal payloads."""
        from fastapi import HTTPException
        for bad_id in ["../etc/passwd", "..\\boot.ini", "run/sub", "run\\sub", "", "bad id", "run;rm"]:
            with self.assertRaises(HTTPException) as ctx:
                _validate_run_id(bad_id)
            self.assertEqual(ctx.exception.status_code, 400)

        # Valid IDs
        self.assertEqual(_validate_run_id("abc123def456"), "abc123def456")
        self.assertEqual(_validate_run_id("run-123_test"), "run-123_test")

    def test_health_endpoints(self):
        """Verify /health and /api/health endpoints return status ok."""
        try:
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("fastapi.testclient not installed")

        client = TestClient(app)
        res1 = client.get("/health")
        self.assertEqual(res1.status_code, 200)
        self.assertEqual(res1.json().get("status"), "ok")

        res2 = client.get("/api/health")
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(res2.json().get("status"), "ok")

    def test_get_findings_returns_empty_list_for_zero_findings(self):
        """Verify a completed run with 0 findings returns 200 with [] instead of 404."""
        try:
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("fastapi.testclient not installed")

        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "runs.sqlite")
            req = RunRequest(url="https://clean.test", application_name="CleanApp")
            result = RunResult(request=req, run_id="clean-run-1", status="completed", output_dir=tmp)
            save_run(result, db_path)

            with patch("qa_agent.core.database._DEFAULT_DB", db_path):
                client = TestClient(app)
                res = client.get("/api/runs/clean-run-1/findings")
                self.assertEqual(res.status_code, 200)
                self.assertEqual(res.json(), [])

    def test_artifact_path_traversal_blocked(self):
        """Verify get_artifact rejects traversal attempts with HTTP 400."""
        import asyncio
        from fastapi import HTTPException
        from qa_agent.exports.server import get_artifact

        for bad_path in ["../../etc/passwd", "..\\boot.ini", "run/../../secret.txt"]:
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(get_artifact(bad_path, _=None))
            self.assertEqual(ctx.exception.status_code, 400)

    def test_post_api_runs_does_not_persist_request_credentials_or_leak_into_reports(self):
        """Verify POST /api/runs does not write qa_agent/request.json and redacts credentials in artifacts."""
        try:
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("fastapi.testclient not installed")

        from qa_agent.exports.reporting import write_reports

        pkg_request_file = Path(__file__).resolve().parent.parent / "qa_agent" / "request.json"
        before_mtime = pkg_request_file.stat().st_mtime_ns if pkg_request_file.exists() else None
        before_text = pkg_request_file.read_text(encoding="utf-8") if pkg_request_file.exists() else None

        fake_user = "qa_sensitive_user_test"
        fake_pass = "Sup3rS3cr3tFakePass!2026"
        fake_token = "Bearer fake_secret_header_token_987"

        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "runs.sqlite")

            def _fake_agent_run(req: RunRequest, output_dir: str = "artifacts", browser=None):
                res = RunResult(
                    request=req,
                    run_id="run_cred_check_1",
                    execution_id="exec_cred_check_1",
                    workflow_mode=req.workflow_mode,
                    status="completed",
                    output_dir=output_dir,
                )
                save_run(res, db_path)
                write_reports(res)
                return res

            with patch.dict(os.environ, {"QA_OUTPUT_DIR": tmp}, clear=False), \
                 patch("qa_agent.core.database._DEFAULT_DB", db_path), \
                 patch("qa_agent.orchestration.agent.run", side_effect=_fake_agent_run):
                client = TestClient(app)
                resp = client.post(
                    "/api/runs",
                    json={
                        "url": "http://127.0.0.1:8080/health",
                        "application_name": "Credential Hygiene Test",
                        "workflow_mode": "autonomous",
                        "credentials": {"username": fake_user, "password": fake_pass},
                        "api_headers": {"Authorization": fake_token},
                    },
                )
                self.assertEqual(resp.status_code, 200)

            # 1. Verify qa_agent/request.json was not written or modified with submitted request data
            if pkg_request_file.exists():
                after_text = pkg_request_file.read_text(encoding="utf-8")
                self.assertEqual(pkg_request_file.stat().st_mtime_ns, before_mtime)
                self.assertEqual(after_text, before_text)
                self.assertNotIn(fake_user, after_text)
                self.assertNotIn(fake_pass, after_text)
                self.assertNotIn(fake_token, after_text)

            # 2. Verify generated report artifacts do not contain raw credentials/tokens
            run_dir = Path(tmp) / "run_cred_check_1"
            self.assertTrue((run_dir / "report.json").exists())
            for artifact_file in run_dir.rglob("*"):
                if artifact_file.is_file() and artifact_file.suffix.lower() in {".json", ".html", ".csv", ".xml"}:
                    content = artifact_file.read_text(encoding="utf-8", errors="ignore")
                    self.assertNotIn(fake_user, content, f"Leaked username in {artifact_file.name}")
                    self.assertNotIn(fake_pass, content, f"Leaked password in {artifact_file.name}")
                    self.assertNotIn(fake_token, content, f"Leaked auth token in {artifact_file.name}")

    def test_api_runs_and_autonomous_consistently_reject_unsafe_targets(self):
        """Verify both /api/runs and /api/workflows/autonomous reject SSRF and destructive URLs with HTTP 400."""
        try:
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("fastapi.testclient not installed")

        unsafe_urls = [
            "http://169.254.169.254/latest/meta-data/",
            "http://[::ffff:169.254.169.254]/latest/meta-data/",
            "http://0251.0376.0251.0376/latest/meta-data/",
            "http://012.0.0.1/",
            "http://10.0.0.1/",
            "http://host.docker.internal:8080/",
            "http://127.0.0.1:8080/delete-account",
        ]

        with patch.dict(os.environ, {"QA_ALLOWED_HOST_TARGETS": ""}, clear=False), \
             patch("qa_agent.orchestration.agent.run") as mock_agent_run, \
             patch("qa_agent.logic.autonomous_service.execute_autonomous_run") as mock_auto_run:
            client = TestClient(app)
            for bad_url in unsafe_urls:
                r1 = client.post("/api/runs", json={"url": bad_url})
                r2 = client.post("/api/workflows/autonomous", json={"url": bad_url})
                self.assertEqual(r1.status_code, 400, f"/api/runs did not return 400 for {bad_url}: {r1.text}")
                self.assertEqual(r2.status_code, 400, f"/api/workflows/autonomous did not return 400 for {bad_url}: {r2.text}")

            mock_agent_run.assert_not_called()
            mock_auto_run.assert_not_called()

    def test_safety_gate_blocks_protocol_relative_paths_while_allowing_relative_routes(self):
        """Verify WorkflowRuntimeSafetyGate allows strict relative paths when base_url is empty, but blocks //host."""
        from qa_agent.core.models import FunctionalAction, SynthesizedWorkflowStep, WorkflowStepType
        from qa_agent.logic.workflow_execution_engine import WorkflowRuntimeSafetyGate

        gate = WorkflowRuntimeSafetyGate(base_url="")
        rel_step = SynthesizedWorkflowStep(
            step_id="s1",
            name="Nav relative",
            step_type=WorkflowStepType.NAVIGATION.value,
            action=FunctionalAction(action="navigate", selector="/catalog"),
        )
        ok_rel, _ = gate.evaluate_safety(rel_step)
        self.assertTrue(ok_rel)

        proto_rel_step = SynthesizedWorkflowStep(
            step_id="s2",
            name="Nav protocol-relative",
            step_type=WorkflowStepType.NAVIGATION.value,
            action=FunctionalAction(action="navigate", selector="//169.254.169.254/latest/meta-data/"),
        )
        ok_proto, _ = gate.evaluate_safety(proto_rel_step)
        self.assertFalse(ok_proto)


if __name__ == "__main__":
    unittest.main()
