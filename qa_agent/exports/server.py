"""HTTP server: FastAPI (preferred) or stdlib http.server (fallback).

Install FastAPI: pip install -e '.[server]'
"""
from __future__ import annotations

import json
import os
import re
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from qa_agent.core.env import load_environment

load_environment()

# ---------------------------------------------------------------------------
# FastAPI implementation (preferred)
# ---------------------------------------------------------------------------

try:
    from fastapi import Depends, FastAPI, HTTPException, Header
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
    from fastapi.staticfiles import StaticFiles
    import uvicorn  # type: ignore

    _HAS_FASTAPI = True
except ImportError:
    _HAS_FASTAPI = False


if _HAS_FASTAPI:
    app = FastAPI(title="Autonomous QA Agent API", version="0.3.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[origin for origin in os.environ.get("QA_CORS_ORIGINS", "http://localhost:8080").split(",") if origin],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def _find_output_dir() -> Path:
        return Path(os.environ.get("QA_OUTPUT_DIR", "artifacts"))

    def _authorize(x_qa_api_key: str | None = Header(default=None)) -> None:
        configured = os.environ.get("QA_API_KEY", "")
        if configured and x_qa_api_key != configured:
            raise HTTPException(status_code=401, detail="Invalid QA API key")

    def _request_json_path() -> Path:
        return Path(__file__).resolve().parent.parent / "request.json"

    def _scheduler():
        from qa_agent.exports.scheduler import RunScheduler
        return RunScheduler(str(_find_output_dir() / "schedules.json"))

    def _validate_run_id(run_id: str) -> str:
        if not run_id or not re.match(r"^[a-zA-Z0-9_\-]+$", run_id):
            raise HTTPException(status_code=400, detail="Invalid run_id")
        return run_id

    def _run_directory(run_id: str) -> Path:
        """Resolve a run's artifact directory, including custom output roots."""
        _validate_run_id(run_id)
        from qa_agent.core.database import get_run_output_dir
        output_root = get_run_output_dir(run_id) or str(_find_output_dir())
        return Path(output_root) / run_id

    def _recover_artifacts(run_id: str) -> Path:
        """Recreate every export from the persisted run summary when needed."""
        _validate_run_id(run_id)
        current = _run_directory(run_id)
        if (current / "report.json").is_file():
            return current
        from qa_agent.core.database import (
            get_run_execution_attempts,
            get_run_findings,
            get_run_pages,
            get_run_record,
            get_run_test_cases,
        )
        from qa_agent.core.models import Finding, RunRequest, RunResult, Severity
        from qa_agent.exports.reporting import write_reports
        record = get_run_record(run_id)
        if not record:
            return current

        def _safe_json(val: object, default: object) -> object:
            if not val or not isinstance(val, str):
                return default
            try:
                parsed = json.loads(val)
                return parsed if isinstance(parsed, type(default)) else default
            except Exception:
                return default

        request_data = _safe_json(record.get("request_json"), {})
        request_data.setdefault("application_name", record.get("application_name") or "Web Application")
        request_data.setdefault("url", "")

        recorded_output_dir = record.get("output_dir")
        target_output_dir = recorded_output_dir if recorded_output_dir else str(_find_output_dir())

        result = RunResult(
            request=RunRequest.from_dict(request_data),
            run_id=run_id,
            status=record.get("status") or "completed",
            output_dir=target_output_dir,
            accessibility_score=float(record["accessibility_score"]) if record.get("accessibility_score") is not None else None,
            metrics=_safe_json(record.get("metrics_json"), {}),
            regression=_safe_json(record.get("regression_json"), {}),
            pages=get_run_pages(run_id),
            test_cases=get_run_test_cases(run_id),
            flow_graph=_safe_json(record.get("flow_graph_json"), []),
            healing_events=_safe_json(record.get("healing_events_json"), []),
            decision_events=_safe_json(record.get("decision_events_json"), []),
            ai_metadata=_safe_json(record.get("ai_metadata_json"), {}),
            risk_assessment=_safe_json(record.get("risk_assessment_json"), {}),
            coverage=_safe_json(record.get("coverage_json"), {}),
            adaptive_telemetry=_safe_json(record.get("adaptive_telemetry_json"), {}),
            execution_attempts=get_run_execution_attempts(run_id),
            notes=["Report regenerated from the persisted run record."],
        )
        for row in get_run_findings(run_id):
            try:
                severity = Severity(row["severity"])
            except ValueError:
                severity = Severity.INFORMATIONAL
            result.findings.append(Finding(
                row["id"],
                row["title"],
                severity,
                row["priority"],
                row["module"],
                [],
                row["expected"],
                row["actual"],
                row.get("suggested_root_cause") or "Recovered from persisted run data.",
                row.get("suggested_fix") or "Review the finding details.",
            ))
        write_reports(result)
        return result.artifact_dir

    def _allure_archive(artifact_dir: Path, run_id: str) -> bytes:
        """Return generated Allure files, rebuilding a compatible bundle if needed."""
        archive = BytesIO()
        allure_dir = artifact_dir / "allure-results"
        with ZipFile(archive, "w", ZIP_DEFLATED) as zip_file:
            if allure_dir.is_dir():
                for file_path in allure_dir.rglob("*"):
                    if file_path.is_file():
                        zip_file.write(file_path, file_path.relative_to(artifact_dir))
            else:
                report_file = artifact_dir / "report.json"
                if not report_file.exists():
                    raise HTTPException(status_code=404, detail="Allure results not found")
                report = json.loads(report_file.read_text(encoding="utf-8"))
                prefix = "allure-results/"
                zip_file.writestr(prefix + "executor.json", json.dumps({"name": "Autonomous QA Agent", "buildOrder": run_id}))
                for finding in report.get("findings", []):
                    finding_id = str(finding.get("id", "finding"))
                    zip_file.writestr(prefix + f"{finding_id}-result.json", json.dumps({
                        "uuid": finding_id, "name": finding.get("title", finding_id), "status": "failed",
                        "statusDetails": {"message": finding.get("actual", "")},
                        "labels": [{"name": "severity", "value": finding.get("severity", "Unknown")}, {"name": "feature", "value": finding.get("module", "general")}],
                    }))
        return archive.getvalue()

    @app.get("/health", summary="Health check")
    @app.get("/api/health", summary="Health check")
    async def health_check():
        return {"status": "ok", "version": "0.3.0"}

    @app.get("/api/runs", summary="List all runs")
    async def list_runs(_: None = Depends(_authorize)):
        from qa_agent.core.database import list_runs as db_list
        runs = db_list()
        for run in runs:
            # Historical records can outlive the temporary folder that originally
            # held their files. Mark them so the UI never selects a dead run for
            # report downloads.
            run["report_available"] = (_recover_artifacts(run["run_id"]) / "report.json").is_file()
        return runs

    @app.delete("/api/runs", summary="Delete all runs")
    async def delete_all_runs(_: None = Depends(_authorize)):
        from qa_agent.core.database import delete_all_runs as db_delete_all
        db_delete_all()
        return {"deleted": True}

    @app.delete("/api/runs/{run_id}", summary="Delete a specific run")
    async def delete_run(run_id: str, _: None = Depends(_authorize)):
        from qa_agent.core.database import delete_run as db_delete
        db_delete(run_id)
        return {"deleted": run_id}

    @app.get("/api/runs/{run_id}", summary="Get run summary")
    async def get_run(run_id: str, _: None = Depends(_authorize)):
        result_file = _recover_artifacts(run_id) / "report.json"
        if not result_file.exists():
            raise HTTPException(status_code=404, detail="Run not found")
        return JSONResponse(content=json.loads(result_file.read_text(encoding="utf-8")))

    @app.get("/api/runs/{run_id}/report", response_class=HTMLResponse, summary="Get HTML report")
    async def get_report(run_id: str, _: None = Depends(_authorize)):
        html_file = _recover_artifacts(run_id) / "report.html"
        if not html_file.exists():
            raise HTTPException(status_code=404, detail="Report not found")
        return HTMLResponse(content=html_file.read_text(encoding="utf-8"))

    @app.get("/api/runs/{run_id}/report/download", summary="Download a report artifact")
    async def download_report(run_id: str, format: str = "html", _: None = Depends(_authorize)):
        """Download one of the generated report formats for a completed run."""
        artifact_dir = _recover_artifacts(run_id)
        formats = {
            "html": ("report.html", "text/html", f"{run_id}-report.html"),
            "pdf": ("report.pdf", "application/pdf", f"{run_id}-report.pdf"),
            "excel": ("findings.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", f"{run_id}-findings.xlsx"),
            "json": ("report.json", "application/json", f"{run_id}-report.json"),
            "junit": ("junit.xml", "application/xml", f"{run_id}-junit.xml"),
            "csv": ("findings.csv", "text/csv", f"{run_id}-findings.csv"),
            "test_cases_csv": ("test_cases.csv", "text/csv", f"{run_id}-test_cases.csv"),
            "functional_csv": ("functional_tests.csv", "text/csv", f"{run_id}-functional_tests.csv"),
        }
        if format == "allure":
            return Response(
                content=_allure_archive(artifact_dir, run_id),
                media_type="application/zip",
                headers={"Content-Disposition": f'attachment; filename="{run_id}-allure-results.zip"'},
            )
        if format not in formats:
            raise HTTPException(status_code=400, detail="Unsupported report format")
        file_name, media_type, download_name = formats[format]
        artifact = artifact_dir / file_name
        if not artifact.exists():
            if format == "pdf" and (artifact_dir / "report.json").exists():
                return Response(content=_fallback_pdf(artifact_dir / "report.json"), media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{download_name}"'})
            raise HTTPException(status_code=404, detail="Report artifact not found")
        return FileResponse(str(artifact), media_type=media_type, filename=download_name)

    @app.get("/api/runs/{run_id}/severity-breakdown", summary="Get finding counts by severity")
    async def severity_breakdown(run_id: str, _: None = Depends(_authorize)):
        result_file = _run_directory(run_id) / "report.json"
        counts = {"Low": 0, "Medium": 0, "High": 0, "Critical": 0}
        if result_file.exists():
            findings = json.loads(result_file.read_text(encoding="utf-8")).get("findings", [])
        else:
            # Older runs may reference a cleaned-up temporary artifact folder.
            # Their persisted finding rows still provide a useful chart fallback.
            from qa_agent.core.database import get_run_findings
            findings = get_run_findings(run_id)
        for finding in findings:
            severity = finding.get("severity")
            if severity in counts:
                counts[severity] += 1
        return counts

    @app.get("/api/artifacts/{file_path:path}", summary="Get artifact file")
    async def get_artifact(file_path: str, _: None = Depends(_authorize)):
        output_dir = _find_output_dir().resolve()
        target = (output_dir / file_path).resolve()
        try:
            target.relative_to(output_dir)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid artifact path")
        if not target.exists() or not target.is_file():
            raise HTTPException(status_code=404, detail="Artifact not found")
        return FileResponse(str(target))

    @app.get("/api/runs/{run_id}/findings", summary="Get findings for a run")
    async def get_findings(run_id: str, _: None = Depends(_authorize)):
        _validate_run_id(run_id)
        from qa_agent.core.database import get_run_findings, get_run_record
        record = get_run_record(run_id)
        if not record:
            raise HTTPException(status_code=404, detail="Run not found")
        return get_run_findings(run_id)

    @app.post("/api/runs", summary="Start a new QA run")
    async def start_run(body: dict, _: None = Depends(_authorize)):
        from qa_agent.core.models import RunRequest
        from qa_agent.orchestration.agent import run as agent_run
        import asyncio, concurrent.futures
        try:
            req = RunRequest.from_dict(body)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            request_file = _request_json_path()
            request_file.write_text(json.dumps(body, indent=2), encoding="utf-8")
        except Exception:
            pass
        loop = asyncio.get_event_loop()
        with concurrent.futures.ThreadPoolExecutor() as pool:
            result = await loop.run_in_executor(pool, agent_run, req, str(_find_output_dir()))
        return {"run_id": result.run_id, "status": result.status, "findings": len(result.findings)}

    @app.get("/api/schedules", summary="List persistent QA schedules")
    async def list_schedules(_: None = Depends(_authorize)):
        return _scheduler().list()

    @app.post("/api/schedules", summary="Create an approved interval QA schedule")
    async def create_schedule(body: dict, _: None = Depends(_authorize)):
        try:
            return _scheduler().add(body["request"], int(body["every_minutes"]), str(body.get("name", "Scheduled QA")))
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/schedules/{schedule_id}", summary="Remove a QA schedule")
    async def delete_schedule(schedule_id: str, _: None = Depends(_authorize)):
        if not _scheduler().remove(schedule_id):
            raise HTTPException(status_code=404, detail="Schedule not found")
        return {"deleted": schedule_id}

    @app.post("/api/runs/{run_id}/chat", summary="Chat with AI about a run")
    async def chat(run_id: str, body: dict, _: None = Depends(_authorize)):
        _validate_run_id(run_id)
        artifact_dir = _recover_artifacts(run_id)
        result_file = artifact_dir / "report.json"
        if not result_file.exists():
            raise HTTPException(status_code=404, detail="Run not found")
        question = body.get("question", "").strip()
        if not question:
            raise HTTPException(status_code=400, detail="'question' field is required")
        from qa_agent.exports.chat import ask_chat
        answer = ask_chat(run_id, question, output_dir=str(artifact_dir.parent))
        return {"run_id": run_id, "question": question, "answer": answer}

    # Serve React build if it exists
    _frontend_dist = Path(__file__).parent.parent.parent / "frontend" / "dist"
    if _frontend_dist.exists():
        app.mount("/", StaticFiles(directory=str(_frontend_dist), html=True), name="frontend")

    def serve(host: str = "127.0.0.1", port: int = 8080, output_dir: str = "artifacts") -> None:
        os.environ["QA_OUTPUT_DIR"] = output_dir
        from qa_agent.orchestration.agent import run as agent_run
        _scheduler().start(lambda payload: agent_run(__import__('qa_agent.models', fromlist=['RunRequest']).RunRequest.from_dict(payload), output_dir))
        uvicorn.run(app, host=host, port=port)


# ---------------------------------------------------------------------------
# stdlib http.server fallback
# ---------------------------------------------------------------------------

else:
    def serve(host: str = "0.0.0.0", port: int = 8080, output_dir: str = "artifacts") -> None:  # type: ignore[misc]
        import http.server
        import threading
        from urllib.parse import parse_qs, urlparse

        output = Path(output_dir)

        class Handler(http.server.SimpleHTTPRequestHandler):
            def do_GET(self):
                parsed = urlparse(self.path)
                route = parsed.path
                if route in ("/health", "/api/health"):
                    self._json({"status": "ok", "version": "0.3.0"})
                elif route == "/api/runs":
                    self._json(_list_runs_stdlib(output))
                elif route.startswith("/api/runs/") and route.endswith("/report"):
                    rid = route.split("/")[3]
                    f = output / rid / "report.html"
                    self._file(f, "text/html; charset=utf-8", f"{rid}-report.html")
                elif route.startswith("/api/runs/") and route.endswith("/report/download"):
                    rid = route.split("/")[3]; fmt = parse_qs(parsed.query).get("format", ["html"])[0]
                    artifact = output / rid
                    formats = {
                        "html": ("report.html", "text/html", f"{rid}-report.html"),
                        "pdf": ("report.pdf", "application/pdf", f"{rid}-report.pdf"),
                        "excel": ("findings.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", f"{rid}-findings.xlsx"),
                        "json": ("report.json", "application/json", f"{rid}-report.json"),
                        "junit": ("junit.xml", "application/xml", f"{rid}-junit.xml"),
                    }
                    if fmt == "allure":
                        import io
                        archive = io.BytesIO()
                        with ZipFile(archive, "w", ZIP_DEFLATED) as bundle:
                            allure = artifact / "allure-results"
                            if allure.is_dir():
                                for item in allure.rglob("*"):
                                    if item.is_file(): bundle.write(item, item.relative_to(artifact))
                            else:
                                bundle.writestr("README.txt", "No Allure findings were recorded for this run.\n")
                        self._bytes(archive.getvalue(), "application/zip", f"{rid}-allure-results.zip")
                    elif fmt in formats:
                        name, content_type, download = formats[fmt]
                        target = artifact / name
                        if fmt == "pdf" and not target.exists():
                            report = artifact / "report.json"
                            if report.exists():
                                self._bytes(_fallback_pdf(report), content_type, download)
                            else:
                                self._json({"error": "report not found"}, 404)
                        else:
                            self._file(target, content_type, download)
                    else:
                        self._json({"error": "unsupported report format"}, 400)
                elif route.startswith("/api/runs/"):
                    rid = route.split("/")[3]
                    f = output / rid / "report.json"
                    self._json(json.loads(f.read_text()) if f.exists() else {"error": "not found"},
                               200 if f.exists() else 404)
                else:
                    super().do_GET()

            def _json(self, obj, status: int = 200):
                body = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(body)

            def _bytes(self, content, content_type, download=None):
                self.send_response(200); self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(content)))
                if download: self.send_header("Content-Disposition", f'attachment; filename="{download}"')
                self.end_headers(); self.wfile.write(content)

            def _file(self, path, content_type, download=None):
                if not path.exists() or not path.is_file(): self._json({"error": "artifact not found"}, 404); return
                self._bytes(path.read_bytes(), content_type, download)

            def log_message(self, fmt, *args):
                pass  # suppress access logs

        httpd = http.server.HTTPServer((host, port), Handler)
        print(f"[QA Agent] Server running at http://{host}:{port}  (stdlib fallback)")
        print("[QA Agent] Install FastAPI for full API support: pip install -e '.[server]'")
        httpd.serve_forever()


def _list_runs_stdlib(output: Path) -> list[dict]:
    runs = []
    if output.exists():
        for run_dir in sorted(output.iterdir(), reverse=True)[:50]:
            f = run_dir / "report.json"
            if f.exists():
                try:
                    data = json.loads(f.read_text(encoding="utf-8"))
                    runs.append({
                        "run_id": data.get("run_id"),
                        "application_name": data.get("request", {}).get("application_name"),
                        "status": data.get("status"),
                        "findings_count": len(data.get("findings", [])),
                        "accessibility_score": data.get("accessibility_score", 0),
                    })
                except Exception:
                    pass
    return runs


def _fallback_pdf(report_path: Path) -> bytes:
    """Return a valid one-page PDF even when optional PDF libraries were unavailable."""
    data = json.loads(report_path.read_text(encoding="utf-8"))
    lines = [f"QA Report: {data.get('request', {}).get('application_name', 'Web Application')}",
             f"Run: {data.get('run_id', '')} ({data.get('status', '')})",
             f"Pages: {len(data.get('pages', []))}  Findings: {len(data.get('findings', []))}"]
    lines.extend(f"{item.get('id', '')} [{item.get('severity', '')}] {item.get('title', '')}" for item in data.get('findings', [])[:30])
    safe = [str(line).encode('ascii', 'replace').decode().replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)') for line in lines]
    content = "BT /F1 11 Tf 50 760 Td " + " ".join(f"({line}) Tj 0 -18 Td" for line in safe) + " ET"
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>", "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>", f"<< /Length {len(content.encode())} >>\nstream\n{content}\nendstream", "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    pdf = b"%PDF-1.4\n"; offsets = [0]
    for index, obj in enumerate(objects, 1): offsets.append(len(pdf)); pdf += f"{index} 0 obj\n{obj}\nendobj\n".encode()
    start = len(pdf); pdf += f"xref\n0 {len(objects)+1}\n0000000000 65535 f \n".encode() + b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets[1:]) + f"trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode()
    return pdf
