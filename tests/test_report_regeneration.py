import json
import sqlite3
import tempfile
from pathlib import Path
import unittest

from qa_agent.core.database import (
    _init,
    get_run_findings,
    get_run_output_dir,
    get_run_pages,
    get_run_record,
    get_run_test_cases,
    list_runs,
    save_run,
)
from qa_agent.core.models import (
    Finding,
    PageSnapshot,
    RunRequest,
    RunResult,
    Severity,
    TestCase as QATestCase,
)
from qa_agent.exports.server import _recover_artifacts


class ReportRegenerationTests(unittest.TestCase):
    def test_page_reconstruction(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "runs.sqlite")
            req = RunRequest(url="https://app.test", application_name="TestApp")
            result = RunResult(request=req, run_id="run-pages-1", status="completed", output_dir=tmp)
            
            page1 = PageSnapshot(
                url="https://app.test/home",
                title="Home Page",
                status=200,
                links=["https://app.test/about"],
                forms=1,
                buttons=2,
                inputs=[{"type": "text"}],
                images=[{"src": "logo.png"}],
                headings=["Welcome"],
                has_main_landmark=True,
                language="en",
                metrics={"load_ms": 1200, "lcp_ms": 1500, "tti_ms": 2100},
                screenshot="home.png",
                browser="chromium",
                dark_screenshot="home_dark.png",
                accessibility_screenshot="home_a11y.png",
                interaction_screenshots=["click1.png", "click2.png"],
            )
            page2 = PageSnapshot(
                url="https://app.test/login",
                title="Login",
                status=200,
                links=[],
                forms=1,
                buttons=1,
                inputs=[{"type": "text"}, {"type": "password"}],
                images=[],
                headings=["Login"],
                has_main_landmark=False,
                language="en",
                metrics={"load_ms": 800, "lcp_ms": 900, "tti_ms": 1100},
                screenshot="login.png",
                browser="firefox",
            )
            result.pages = [page1, page2]
            save_run(result, db_path)

            pages = get_run_pages("run-pages-1", db_path)
            self.assertEqual(len(pages), 2)
            
            p1 = next(p for p in pages if p.url == "https://app.test/home")
            self.assertEqual(p1.title, "Home Page")
            self.assertEqual(p1.status, 200)
            self.assertEqual(p1.browser, "chromium")
            self.assertEqual(p1.screenshot, "home.png")
            self.assertEqual(p1.dark_screenshot, "home_dark.png")
            self.assertEqual(p1.accessibility_screenshot, "home_a11y.png")
            self.assertEqual(p1.interaction_screenshots, ["click1.png", "click2.png"])
            self.assertEqual(p1.metrics.get("lcp_ms"), 1500)
            self.assertEqual(p1.metrics.get("tti_ms"), 2100)

            p2 = next(p for p in pages if p.url == "https://app.test/login")
            self.assertEqual(p2.title, "Login")
            self.assertEqual(p2.browser, "firefox")
            self.assertEqual(p2.metrics.get("lcp_ms"), 900)

    def test_test_case_reconstruction(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "runs.sqlite")
            req = RunRequest(url="https://app.test", application_name="TestApp")
            result = RunResult(request=req, run_id="run-tc-1", status="completed", output_dir=tmp)
            
            tc1 = QATestCase(id="AUTH-001", title="User Login", category="security", priority="High", steps=["Enter email"], expected="Logged in")
            tc2 = QATestCase(id="NAV-001", title="Navbar Links", category="functional", priority="Medium", steps=["Click Home"], expected="Page loads")
            result.test_cases = [tc1, tc2]
            save_run(result, db_path)

            tcs = get_run_test_cases("run-tc-1", db_path)
            self.assertEqual(len(tcs), 2)
            tc_map = {t.id: t for t in tcs}
            self.assertIn("AUTH-001", tc_map)
            self.assertEqual(tc_map["AUTH-001"].title, "User Login")
            self.assertEqual(tc_map["AUTH-001"].category, "security")
            self.assertEqual(tc_map["AUTH-001"].priority, "High")

            self.assertIn("NAV-001", tc_map)
            self.assertEqual(tc_map["NAV-001"].title, "Navbar Links")
            self.assertEqual(tc_map["NAV-001"].category, "functional")
            self.assertEqual(tc_map["NAV-001"].priority, "Medium")

    def test_persistence_and_recovery_of_new_json_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "runs.sqlite")
            req = RunRequest(url="https://app.test", application_name="TestApp")
            result = RunResult(request=req, run_id="run-fields-1", status="completed", output_dir=tmp)
            result.flow_graph = [["https://app.test/a", "https://app.test/b"]]
            result.healing_events = [{"original_locator": "#btn", "healed_locator": "#new-btn", "success": True, "confidence": 0.95}]
            result.decision_events = [{"action": "click", "reason": "explore nav", "confidence": 0.9}]
            result.ai_metadata = {"provider": "openai", "model": "gpt-4o", "reasoning_mode": "hybrid"}
            result.risk_assessment = {"score": 42, "level": "Medium", "security_risk": "low"}
            save_run(result, db_path)

            record = get_run_record("run-fields-1", db_path)
            self.assertIsNotNone(record)
            self.assertEqual(json.loads(record["flow_graph_json"]), [["https://app.test/a", "https://app.test/b"]])
            self.assertEqual(json.loads(record["healing_events_json"])[0]["original_locator"], "#btn")
            self.assertEqual(json.loads(record["decision_events_json"])[0]["action"], "click")
            self.assertEqual(json.loads(record["ai_metadata_json"])["model"], "gpt-4o")
            self.assertEqual(json.loads(record["risk_assessment_json"])["score"], 42)

    def test_report_regeneration_with_missing_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "qa_agent_runs.sqlite")
            req = RunRequest(url="https://app.test", application_name="E-Commerce Store")
            result = RunResult(request=req, run_id="run-regen-1", status="completed", output_dir=tmp)
            result.accessibility_score = 92.0
            result.metrics = {"average_load_ms": 1100.0, "run_duration_s": 14.5}
            
            page1 = PageSnapshot(
                url="https://app.test/products",
                title="Products Catalog",
                status=200,
                links=[],
                forms=0,
                buttons=3,
                inputs=[],
                images=[],
                headings=["All Products"],
                has_main_landmark=True,
                language="en",
                metrics={"load_ms": 1000, "lcp_ms": 1400, "tti_ms": 1800},
                browser="chromium",
            )
            result.pages = [page1]
            
            tc1 = QATestCase(id="SHOP-001", title="Browse Products", category="functional", priority="High", steps=["Go to /products"], expected="Products displayed")
            result.test_cases = [tc1]
            
            finding = Finding(
                id="FIND-001",
                title="Broken button styling",
                severity=Severity.MEDIUM,
                priority="Medium",
                module="visual",
                steps_to_reproduce=["Inspect button"],
                expected="Centered text",
                actual="Text aligned left",
                suggested_root_cause="Missing text-align center in CSS",
                suggested_fix="Add text-align: center",
            )
            result.findings = [finding]
            result.flow_graph = [["https://app.test", "https://app.test/products"]]
            result.ai_metadata = {"provider": "heuristic", "model": "rule-based"}
            result.risk_assessment = {"score": 15, "level": "Low"}
            
            # Save to database
            save_run(result, db_path)
            
            # Ensure artifact folder does not exist on disk
            run_dir = Path(tmp) / "run-regen-1"
            self.assertFalse(run_dir.exists())

            # Recover artifacts using default db path patched to our temporary db
            import os
            import unittest.mock as mock
            with mock.patch("qa_agent.core.database._DEFAULT_DB", db_path):
                with mock.patch.dict(os.environ, {"QA_OUTPUT_DIR": tmp}):
                    recovered_dir = _recover_artifacts("run-regen-1")
                    self.assertTrue(recovered_dir.exists())
                    
                    report_json_path = recovered_dir / "report.json"
                    report_html_path = recovered_dir / "report.html"
                    self.assertTrue(report_json_path.exists())
                    self.assertTrue(report_html_path.exists())

                    # Verify report.json accurately contains reconstructed data
                    report_data = json.loads(report_json_path.read_text(encoding="utf-8"))
                    self.assertEqual(len(report_data["pages"]), 1)
                    self.assertEqual(report_data["pages"][0]["url"], "https://app.test/products")
                    self.assertEqual(report_data["pages"][0]["metrics"]["lcp_ms"], 1400)
                    self.assertEqual(len(report_data["test_cases"]), 1)
                    self.assertEqual(report_data["test_cases"][0]["id"], "SHOP-001")
                    self.assertEqual(len(report_data["findings"]), 1)
                    self.assertEqual(report_data["findings"][0]["id"], "FIND-001")
                    self.assertEqual(report_data["findings"][0]["suggested_root_cause"], "Missing text-align center in CSS")

                    # Verify report.html contains non-zero pages, non-zero checks, avg LCP, avg TTI
                    html_content = report_html_path.read_text(encoding="utf-8")
                    self.assertIn("<span>Pages explored</span>", html_content)
                    self.assertIn("<strong>1</strong><span>Pages explored</span>", html_content)
                    self.assertIn("<strong>1</strong><span>Planned checks</span>", html_content)
                    self.assertIn("1400 ms</strong><span>Avg LCP</span>", html_content)
                    self.assertIn("1800 ms</strong><span>Avg TTI</span>", html_content)
                    self.assertIn("Products Catalog", html_content)

    def test_custom_output_directory_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "qa_agent_runs.sqlite")
            custom_dir = str(Path(tmp) / "custom_artifacts_root")
            
            req = RunRequest(url="https://app.test", application_name="CustomApp")
            result = RunResult(request=req, run_id="run-custom-dir-1", status="completed", output_dir=custom_dir)
            save_run(result, db_path)

            import os
            import unittest.mock as mock
            with mock.patch("qa_agent.core.database._DEFAULT_DB", db_path):
                with mock.patch.dict(os.environ, {"QA_OUTPUT_DIR": str(Path(tmp) / "default_artifacts")}):
                    recovered_path = _recover_artifacts("run-custom-dir-1")
                    # Should be in custom_dir, NOT default_artifacts
                    expected_dir = Path(custom_dir) / "run-custom-dir-1"
                    self.assertEqual(recovered_path.resolve(), expected_dir.resolve())
                    self.assertTrue((expected_dir / "report.json").exists())

    def test_missing_optional_historical_metadata(self):
        """Verify that older records with missing optional fields default cleanly without inventing fake data."""
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "qa_agent_runs.sqlite")
            conn = sqlite3.connect(db_path)
            c = conn.cursor()
            _init(conn, "?")
            # Insert a sparse historical row with NULLs in new metadata fields
            c.execute(
                "INSERT INTO runs (run_id, application_name, status, pages_count, findings_count, accessibility_score, output_dir, metrics_json, regression_json, request_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("old-run-123", "Old App", "completed", 0, 0, 75.0, tmp, "{}", "{}", json.dumps({"url": "https://old.test", "application_name": "Old App"})),
            )
            conn.commit()
            conn.close()

            record = get_run_record("old-run-123", db_path)
            self.assertIsNotNone(record)
            self.assertIsNone(record.get("flow_graph_json"))
            self.assertIsNone(record.get("healing_events_json"))
            self.assertIsNone(record.get("decision_events_json"))
            self.assertIsNone(record.get("ai_metadata_json"))
            self.assertIsNone(record.get("risk_assessment_json"))

            import unittest.mock as mock
            with mock.patch("qa_agent.core.database._DEFAULT_DB", db_path):
                recovered_dir = _recover_artifacts("old-run-123")
                self.assertTrue((recovered_dir / "report.json").exists())
                report = json.loads((recovered_dir / "report.json").read_text(encoding="utf-8"))
                
                # Must be empty defaults, NOT invented data
                self.assertEqual(report.get("flow_graph"), [])
                self.assertEqual(report.get("healing_events"), [])
                self.assertEqual(report.get("decision_events"), [])
                self.assertEqual(report.get("ai_metadata"), {})
                self.assertEqual(report.get("risk_assessment"), {})

    def test_existing_database_migration(self):
        """Verify that opening an existing database with older schema auto-migrates safely."""
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "legacy.sqlite")
            conn = sqlite3.connect(db_path)
            c = conn.cursor()
            # Create old schema table without the new columns
            c.execute("""CREATE TABLE runs (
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
            c.execute("""CREATE TABLE pages (
                run_id TEXT, url TEXT, title TEXT, status INTEGER, browser TEXT,
                metrics_json TEXT, screenshot TEXT, dark_screenshot TEXT
            )""")
            c.execute("""CREATE TABLE findings (
                id TEXT, run_id TEXT, title TEXT, severity TEXT, priority TEXT,
                module TEXT, expected TEXT, actual TEXT, suggested_root_cause TEXT,
                suggested_fix TEXT, PRIMARY KEY (id, run_id)
            )""")
            c.execute("""CREATE TABLE test_cases (
                run_id TEXT, id TEXT, title TEXT, category TEXT, priority TEXT,
                PRIMARY KEY (run_id, id)
            )""")
            # Insert a row into the legacy table
            c.execute(
                "INSERT INTO runs (run_id, application_name, status, pages_count, findings_count, accessibility_score, output_dir, metrics_json, regression_json, request_json) "
                "VALUES ('leg-1', 'Legacy App', 'completed', 1, 0, 80.0, ?, '{}', '{}', '{}')",
                (tmp,),
            )
            c.execute(
                "INSERT INTO pages (run_id, url, title, status, browser, metrics_json, screenshot, dark_screenshot) "
                "VALUES ('leg-1', 'https://legacy.test', 'Legacy Home', 200, 'chromium', '{\"lcp_ms\": 1200}', 'leg.png', NULL)"
            )
            conn.commit()
            conn.close()

            # Now save a new run using our current codebase on the legacy DB
            req = RunRequest(url="https://new.test", application_name="New App")
            new_res = RunResult(request=req, run_id="new-run-1", status="completed", output_dir=tmp)
            new_res.flow_graph = [["https://new.test", "https://new.test/dash"]]
            save_run(new_res, db_path)

            # Check that both legacy run and new run are readable
            leg_record = get_run_record("leg-1", db_path)
            self.assertIsNotNone(leg_record)
            self.assertEqual(leg_record["application_name"], "Legacy App")

            leg_pages = get_run_pages("leg-1", db_path)
            self.assertEqual(len(leg_pages), 1)
            self.assertEqual(leg_pages[0].url, "https://legacy.test")
            self.assertEqual(leg_pages[0].metrics.get("lcp_ms"), 1200)

            new_record = get_run_record("new-run-1", db_path)
            self.assertIsNotNone(new_record)
            self.assertEqual(json.loads(new_record["flow_graph_json"]), [["https://new.test", "https://new.test/dash"]])


if __name__ == "__main__":
    unittest.main()
