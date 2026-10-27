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


if __name__ == "__main__":
    unittest.main()
