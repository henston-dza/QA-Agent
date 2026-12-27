"""HTTP server: FastAPI (preferred) or stdlib http.server (fallback).

Install FastAPI: pip install -e '.[server]'
"""
from __future__ import annotations

import hmac
import json
import os
import re
import threading
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from qa_agent.core.brand import FULL_NAME, PRODUCT_NAME
from qa_agent.core.env import load_environment

load_environment()

from qa_agent.exports.http_protection import Protection, protective_headers, refusal, trusted_origins

_ID = re.compile(r"[a-zA-Z0-9_\-]{1,128}")


def _is_valid_key(given: str | None) -> bool:
    """Whether a request may use the API. As bytes, because text outside ASCII cannot be compared in constant time."""
    configured = os.environ.get("QA_API_KEY", "")
    return not configured or hmac.compare_digest((given or "").encode("utf-8"), configured.encode("utf-8"))


def _interface_folder() -> Path | None:
    """Where the built dashboard is: beside the package, as configured, or in the current folder."""
    configured = os.environ.get("QA_FRONTEND_DIST", "")
    folders = (Path(__file__).parent.parent.parent / "frontend" / "dist", Path(configured) if configured else None, Path.cwd() / "frontend" / "dist")
    return next((folder for folder in folders if folder is not None and folder.exists()), None)


def _warn_if_open(host: str) -> None:
    if not os.environ.get("QA_API_KEY") and host not in ("127.0.0.1", "localhost", "::1"):
        print(f"[{PRODUCT_NAME}] No access key is set: everyone who can reach this server can start tests and read their results. Set QA_API_KEY to require one.")


# ---------------------------------------------------------------------------
# FastAPI implementation (preferred)
# ---------------------------------------------------------------------------

try:
    from fastapi import Depends, FastAPI, HTTPException, Header, Query
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
    from fastapi.staticfiles import StaticFiles
    from starlette.concurrency import run_in_threadpool
    import uvicorn  # type: ignore

    _HAS_FASTAPI = True
except ImportError:
    _HAS_FASTAPI = False


if _HAS_FASTAPI:
    @asynccontextmanager
    async def _lifespan(_app):
        yield
        from qa_agent.exports.background_runs import stop_all
        await stop_all()

    app = FastAPI(title=f"{PRODUCT_NAME} API", summary=FULL_NAME, version="0.3.0", lifespan=_lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=trusted_origins(),
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Total-Count"],
    )
    app.add_middleware(Protection)  # added last, so it is asked first

    def _find_output_dir() -> Path:
        return Path(os.environ.get("QA_OUTPUT_DIR", "artifacts"))

    _RUN_SEMAPHORE = None

    def _get_run_semaphore():
        global _RUN_SEMAPHORE
        import asyncio
        from qa_agent.exports.background_runs import max_concurrent_runs
        if _RUN_SEMAPHORE is None:
            _RUN_SEMAPHORE = asyncio.Semaphore(max_concurrent_runs())
        return _RUN_SEMAPHORE

    def _authorize(x_qa_api_key: str | None = Header(default=None)) -> None:
        if not _is_valid_key(x_qa_api_key):
            raise HTTPException(status_code=401, detail="Invalid QA API key")

    def _scheduler():
        from qa_agent.exports.scheduler import RunScheduler
        return RunScheduler(str(_find_output_dir() / "schedules.json"))

    def _validate_run_id(run_id: str) -> str:
        if not _ID.fullmatch(run_id or ""):
            raise HTTPException(status_code=400, detail="Invalid run_id")
        return run_id

    def _refuse_while_running(run_id: str = "") -> None:
        """A running test would store its results again after they were deleted, without the evidence it had collected."""
        from qa_agent.logic.run_control import registry
        active = [control for control in registry.active() if run_id in ("", control.run_id)]
        if active:
            what = "This test is" if run_id else "A test is" if len(active) == 1 else f"{len(active)} tests are"
            raise HTTPException(status_code=409, detail=f"{what} still waiting or running. Stop {'them' if len(active) > 1 else 'it'} first.")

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

        recovered_exec_id = str(request_data.get("execution_id", "") or record.get("execution_id", ""))
        recovered_mode = str(request_data.get("workflow_mode", "exploratory"))

        result = RunResult(
            request=RunRequest.from_dict(request_data),
            run_id=run_id,
            execution_id=recovered_exec_id,
            workflow_mode=recovered_mode,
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
                zip_file.writestr(prefix + "executor.json", json.dumps({"name": PRODUCT_NAME, "buildOrder": run_id}))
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

    @app.get("/api/system", summary="Get the setup of this server, without secrets")
    def get_system(_: None = Depends(_authorize)):
        from qa_agent.exports.system_info import system_info
        return system_info(app.version)

    def _history(query, **values):
        """Read or change the stored runs; a database that does not answer is an error, not an empty history."""
        from qa_agent.core.database import DatabaseQueryError
        try:
            return query(**values)
        except DatabaseQueryError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.get("/api/insights", summary="Get totals and trends over all runs")
    def get_insights(days: int = Query(default=0, ge=0, le=3650), _: None = Depends(_authorize)):
        """``days`` limits the period; 0 covers the whole history. Values that no run recorded are ``null``."""
        from qa_agent.core import run_queries
        return _history(run_queries.overview, days=days)

    @app.get("/api/defects", summary="Search the defects of all runs")
    def get_defects(
        limit: int = Query(default=25, ge=1, le=200), offset: int = Query(default=0, ge=0), q: str = "", classification: str = "", severity: str = "", site: str = "", state: str = "",
        sort: str = "severity", _: None = Depends(_authorize),
    ):
        """The same problem is listed once, with the number of runs it was seen in and whether the latest run still has it."""
        from qa_agent.core import run_queries
        return _history(run_queries.list_defects, limit=limit, offset=offset, q=q, classification=classification, severity=severity, site=site, state=state, sort=sort)

    @app.get("/api/runs", summary="List runs")
    async def list_runs(
        response: Response, limit: int | None = Query(default=None, ge=1, le=200), offset: int = Query(default=0, ge=0), q: str = "", status: str = "", mode: str = "", site: str = "",
        sort: str = "created_at", order: str = "desc", _: None = Depends(_authorize),
    ):
        """The latest 50 runs. With ``limit``: one page of the matching runs with more detail, and their total number in ``X-Total-Count``."""
        if limit is not None:
            from qa_agent.core import run_queries
            runs, total = await run_in_threadpool(_history, run_queries.list_run_summaries, limit=limit, offset=offset, q=q, status=status, mode=mode, site=site, sort=sort, order=order)
            response.headers["X-Total-Count"] = str(total)
            return runs
        from qa_agent.core.database import list_runs as db_list
        runs = db_list()
        for run in runs:
            # Historical records can outlive the temporary folder that originally
            # held their files. Mark them so the UI never selects a dead run for
            # report downloads.
            run["report_available"] = (_recover_artifacts(run["run_id"]) / "report.json").is_file()
        return runs

    @app.delete("/api/runs", summary="Delete all runs")
    def delete_all_runs(_: None = Depends(_authorize)):
        from qa_agent.core.database import delete_all_runs as db_delete_all
        _refuse_while_running()
        _history(db_delete_all)
        return {"deleted": True}

    @app.delete("/api/runs/{run_id}", summary="Delete a specific run")
    def delete_run(run_id: str, _: None = Depends(_authorize)):
        _validate_run_id(run_id)  # it names a folder
        from qa_agent.core.database import delete_run as db_delete
        _refuse_while_running(run_id)
        _history(db_delete, run_id=run_id)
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
        # Evidence is addressed relative to the report file; over HTTP it is served by the artifact endpoint.
        content = re.sub(r"(\b(?:src|href)=['\"])evidence/", rf"\g<1>/api/artifacts/{run_id}/evidence/", html_file.read_text(encoding="utf-8"))
        return HTMLResponse(content=content)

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
        if format == "html":
            return HTMLResponse(content=_html_in_one_file(artifact), headers={"Content-Disposition": f'attachment; filename="{download_name}"'})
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
        """A file of one run. Whatever else lies in the output folder, such as the schedules or the database, is not served."""
        from qa_agent.core.database import is_run_folder
        run_id, _, inner = file_path.replace("\\", "/").partition("/")
        if ".." in (run_id, *inner.split("/")) or "\0" in file_path:
            raise HTTPException(status_code=400, detail="Invalid artifact path")
        if not _ID.fullmatch(run_id) or not inner:
            raise HTTPException(status_code=404, detail="Artifact not found")
        # The run may have been stored in an output folder of its own.
        for folder in ((_find_output_dir() / run_id).resolve(), _run_directory(run_id).resolve()):
            target = (folder / inner).resolve()
            if target.is_relative_to(folder) and target.is_file() and is_run_folder(folder):
                return FileResponse(str(target))
        raise HTTPException(status_code=404, detail="Artifact not found")

    @app.get("/api/runs/{run_id}/comparison", summary="Compare a run with the previous one of the same website")
    def get_comparison(run_id: str, _: None = Depends(_authorize)):
        _validate_run_id(run_id)
        from qa_agent.core import run_queries
        comparison = _history(run_queries.compare_with_earlier, run_id=run_id)
        if comparison is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return comparison

    @app.get("/api/runs/{run_id}/findings", summary="Get findings for a run")
    async def get_findings(run_id: str, _: None = Depends(_authorize)):
        _validate_run_id(run_id)
        from qa_agent.core.database import get_run_findings, get_run_record
        record = get_run_record(run_id)
        if not record:
            raise HTTPException(status_code=404, detail="Run not found")
        return get_run_findings(run_id)

    def _checked_request(body: dict):
        """The one way in which a caller of the API describes a run, whatever way it is started."""
        from qa_agent.core.database import get_run_record
        from qa_agent.exports.background_runs import build_request
        try:
            req = build_request(body)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _validate_run_id(req.run_id)  # it names a folder
        _validate_target_url(req.url)
        if get_run_record(req.run_id):
            raise HTTPException(status_code=409, detail=f"Run '{req.run_id}' already exists")
        return req

    async def _finished_run(body: dict):
        """Carry out a run while the caller waits. It takes one of the places, and can be followed and stopped like any other."""
        from qa_agent.exports import background_runs
        from qa_agent.logic.run_control import RunInProgress
        req = _checked_request(body)
        try:
            result = await background_runs.finish(req, str(_find_output_dir()), _get_run_semaphore())
        except background_runs.TooManyRuns as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        except RunInProgress as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if result is None:
            raise HTTPException(status_code=409, detail="The run was stopped before it started")
        return result

    @app.post("/api/runs", summary="Start a new QA run")
    async def start_run(body: dict, _: None = Depends(_authorize)):
        result = await _finished_run(body)
        return {
            "run_id": result.run_id,
            "execution_id": getattr(result, "execution_id", ""),
            "status": result.status,
            "workflow_mode": getattr(result, "workflow_mode", "exploratory"),
            "findings": len(result.findings),
        }

    @app.post("/api/runs/start", status_code=202, summary="Start a QA run in the background")
    async def start_background_run(body: dict, _: None = Depends(_authorize)):
        """Return immediately. Follow the run at ``progress_url``; the report exists once it has finished."""
        from qa_agent.exports import background_runs
        from qa_agent.logic.run_control import RunInProgress
        req = _checked_request(body)
        try:
            control = background_runs.start(req, str(_find_output_dir()), _get_run_semaphore())
        except background_runs.TooManyRuns as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        except RunInProgress as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"run_id": control.run_id, "status": "queued", "workflow_mode": req.workflow_mode, "progress_url": f"/api/runs/{control.run_id}/progress"}

    @app.get("/api/active-runs", summary="List runs that are waiting or in progress")
    async def active_runs(_: None = Depends(_authorize)):
        from qa_agent.logic.run_control import registry
        return [control.snapshot(events=1, details=False) for control in registry.active()]

    @app.get("/api/runs/{run_id}/progress", summary="Get the progress of a run")
    async def run_progress(run_id: str, _: None = Depends(_authorize)):
        _validate_run_id(run_id)
        from qa_agent.core.database import get_run_record
        from qa_agent.logic.run_control import registry
        control = registry.get(run_id)
        if control is not None:
            return control.snapshot()
        record = get_run_record(run_id)
        if not record:
            raise HTTPException(status_code=404, detail="Run not found")
        return {"run_id": run_id, "status": record.get("status"), "stage": "finished", "finished": True, "message": "Finished", "events": []}

    @app.post("/api/runs/{run_id}/cancel", summary="Stop a run after its current action")
    async def cancel_run(run_id: str, _: None = Depends(_authorize)):
        _validate_run_id(run_id)
        from qa_agent.logic.run_control import registry
        control = registry.get(run_id)
        if control is None:
            raise HTTPException(status_code=404, detail="Run not found among those of this server")
        if not control.cancel():
            raise HTTPException(status_code=409, detail="The run has already finished")
        return control.snapshot(events=1, details=False)

    def _schedules(change):
        """Read or change the stored schedules; a file that cannot be used is an error, not an empty list."""
        from qa_agent.exports.scheduler import SchedulesUnavailable
        try:
            return change(_scheduler())
        except SchedulesUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    def _shown(schedule: dict) -> dict:
        """A schedule keeps the sign-in data of its test, but shows it to nobody."""
        from qa_agent.core.models import public_request
        request = schedule.get("request")
        return {**schedule, "request": public_request(request) if isinstance(request, dict) else {}}

    @app.get("/api/schedules", summary="List persistent QA schedules")
    def list_schedules(_: None = Depends(_authorize)):
        return [_shown(schedule) for schedule in _schedules(lambda scheduler: scheduler.list())]

    @app.post("/api/schedules", summary="Create an approved interval QA schedule")
    def create_schedule(body: dict, _: None = Depends(_authorize)):
        from qa_agent.exports.background_runs import request_to_repeat
        try:
            request, minutes = request_to_repeat(body.get("request")), int(body.get("every_minutes") or 0)
            _validate_target_url(request["url"])
            return _shown(_schedules(lambda scheduler: scheduler.add(request, minutes, str(body.get("name") or "Scheduled QA"))))
        except (OverflowError, TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/schedules/{schedule_id}", summary="Remove a QA schedule")
    def delete_schedule(schedule_id: str, _: None = Depends(_authorize)):
        if not _schedules(lambda scheduler: scheduler.remove(schedule_id)):
            raise HTTPException(status_code=404, detail="Schedule not found")
        return {"deleted": schedule_id}

    @app.post("/api/runs/{run_id}/chat", summary="Chat with AI about a run")
    async def chat(run_id: str, body: dict, _: None = Depends(_authorize)):
        _validate_run_id(run_id)
        artifact_dir = _recover_artifacts(run_id)
        result_file = artifact_dir / "report.json"
        if not result_file.exists():
            raise HTTPException(status_code=404, detail="Run not found")
        question = body.get("question")
        question = question.strip() if isinstance(question, str) else ""
        if not question or len(question) > 4000:
            raise HTTPException(status_code=400, detail="'question' field is required, with at most 4000 characters")
        from qa_agent.exports.chat import ask_chat
        # A model may take a while to answer. Nobody else has to wait for it.
        answer = await run_in_threadpool(ask_chat, run_id, question, output_dir=str(artifact_dir.parent))
        return {"run_id": run_id, "question": question, "answer": answer}

    def _validate_execution_id(execution_id: str) -> str:
        if not _ID.fullmatch(execution_id or ""):
            raise HTTPException(status_code=400, detail="Invalid execution_id")
        return execution_id

    def _validate_target_url(url: str) -> str:
        if not url:
            return ""
        from urllib.parse import urlparse
        from qa_agent.logic.network_guard import is_dangerous_route
        from qa_agent.logic.safety import validate_network_target_safety
        ok_net, net_reason = validate_network_target_safety(url)
        if not ok_net:
            raise HTTPException(status_code=400, detail=net_reason)
        path = urlparse(url.strip()).path
        if is_dangerous_route(path):
            raise HTTPException(status_code=400, detail=f"Target URL contains destructive route path '{path}'")
        return url

    @app.post("/api/workflows/execute", summary="Execute a synthesized workflow")
    async def execute_workflow_api(body: dict, _: None = Depends(_authorize)):
        from qa_agent.core.models import SynthesizedWorkflow
        from qa_agent.logic.workflow_execution_engine import WorkflowExecutionEngine
        import asyncio, concurrent.futures

        workflow_data = body.get("workflow")
        if not workflow_data or not isinstance(workflow_data, dict):
            raise HTTPException(status_code=400, detail="'workflow' dictionary is required")

        try:
            workflow = SynthesizedWorkflow.from_dict(workflow_data)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid workflow structure: {exc}")

        valid, dag_err = workflow.validate_dag()
        if not valid:
            raise HTTPException(status_code=400, detail=f"Invalid workflow DAG: {dag_err}")

        target_url = str(body.get("target_url") or body.get("url") or "")
        if target_url:
            _validate_target_url(target_url)

        run_id = str(body.get("run_id") or "")
        if run_id:
            _validate_run_id(run_id)
        execution_id = str(body.get("execution_id") or "")
        if execution_id:
            _validate_execution_id(execution_id)

        allow_mutations, headless, timeout_ms = body.get("allow_mutations", False), body.get("headless", True), body.get("timeout_ms", 5000)
        if not isinstance(allow_mutations, bool) or not isinstance(headless, bool):  # the text "false" would count as a permission
            raise HTTPException(status_code=400, detail="'allow_mutations' and 'headless' must be true or false")
        if not isinstance(timeout_ms, int) or isinstance(timeout_ms, bool) or not 100 <= timeout_ms <= 60000:
            raise HTTPException(status_code=400, detail="'timeout_ms' must be a whole number from 100 to 60000")

        # Where results are stored is configured by the operator, never by a caller.
        engine = WorkflowExecutionEngine(
            base_url=target_url,
            allow_mutations=allow_mutations,
            default_step_timeout_ms=timeout_ms,
        )

        loop = asyncio.get_event_loop()
        sem = _get_run_semaphore()
        async with sem:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                report = await loop.run_in_executor(
                    pool,
                    engine.execute_with_browser,
                    workflow,
                    target_url,
                    run_id,
                    execution_id,
                    None,
                    headless,
                )

        return report.to_dict()

    @app.post("/api/workflows/autonomous", summary="Execute autonomous website capability discovery and workflow orchestration")
    async def execute_autonomous_workflow_api(body: dict, _: None = Depends(_authorize)):
        if not (body.get("target_url") or body.get("url")):
            raise HTTPException(status_code=400, detail="'url' or 'target_url' field is required")
        result = await _finished_run({**body, "workflow_mode": "autonomous"})
        return {
            "run_id": result.run_id,
            "execution_id": result.execution_id,
            "status": result.status,
            "workflow_mode": result.workflow_mode,
            "pages_explored": len(result.pages),
            "test_cases": len(result.test_cases),
            "findings": len(result.findings),
            "report_url": f"/api/runs/{result.run_id}/report",
            "orchestration_url": f"/api/workflows/executions/{result.execution_id}/orchestration",
        }

    @app.get("/api/workflows/executions/{execution_id}", summary="Get workflow execution record")
    async def get_workflow_execution_api(execution_id: str, _: None = Depends(_authorize)):
        _validate_execution_id(execution_id)
        from qa_agent.core.database import get_workflow_execution
        rec = get_workflow_execution(execution_id)
        if not rec:
            raise HTTPException(status_code=404, detail="Workflow execution not found")
        return rec

    @app.get("/api/workflows/executions/{execution_id}/steps", summary="Get workflow step executions")
    async def get_workflow_step_executions_api(execution_id: str, _: None = Depends(_authorize)):
        _validate_execution_id(execution_id)
        from qa_agent.core.database import get_workflow_execution, get_workflow_step_executions
        rec = get_workflow_execution(execution_id)
        if not rec:
            raise HTTPException(status_code=404, detail="Workflow execution not found")
        return get_workflow_step_executions(execution_id)

    @app.get("/api/workflows/executions/{execution_id}/report", summary="Get full workflow execution report")
    async def get_workflow_execution_report_api(execution_id: str, _: None = Depends(_authorize)):
        _validate_execution_id(execution_id)
        from qa_agent.core.database import get_workflow_execution, get_workflow_step_executions
        rec = get_workflow_execution(execution_id)
        if not rec:
            raise HTTPException(status_code=404, detail="Workflow execution not found")
        steps = get_workflow_step_executions(execution_id)
        full_report = dict(rec)
        full_report["steps"] = steps
        return full_report

    @app.get("/api/workflows/orchestrations/{orchestration_id}", summary="Get workflow orchestration record")
    async def get_workflow_orchestration_api(orchestration_id: str, _: None = Depends(_authorize)):
        _validate_execution_id(orchestration_id)
        from qa_agent.core.database import get_workflow_orchestration
        rec = get_workflow_orchestration(orchestration_id)
        if not rec:
            raise HTTPException(status_code=404, detail="Workflow orchestration not found")
        return rec.to_dict()

    @app.get("/api/workflows/executions/{execution_id}/orchestration", summary="Get orchestration history for an execution")
    async def get_execution_orchestrations_api(execution_id: str, _: None = Depends(_authorize)):
        _validate_execution_id(execution_id)
        from qa_agent.core.database import get_workflow_orchestrations_by_execution
        records = get_workflow_orchestrations_by_execution(execution_id)
        return [r.to_dict() for r in records]

    @app.get("/api/runs/{run_id}/orchestration", summary="Get orchestration history for a run")
    async def get_run_orchestration_api(run_id: str, _: None = Depends(_authorize)):
        _validate_execution_id(run_id)
        from qa_agent.core.database import get_workflow_orchestrations_by_execution
        records = get_workflow_orchestrations_by_execution(run_id)
        return [r.to_dict() for r in records]

    @app.get("/api/workflows/executions/{execution_id}/revisions", summary="Get revisions generated for an execution")
    async def get_execution_revisions_api(execution_id: str, _: None = Depends(_authorize)):
        _validate_execution_id(execution_id)
        from qa_agent.core.database import get_workflow_revisions
        revs = get_workflow_revisions(execution_id=execution_id)
        return [r.to_dict() for r in revs]

    @app.get("/api/workflows/executions/{execution_id}/decisions", summary="Get replanning decisions for an execution")
    async def get_execution_decisions_api(execution_id: str, _: None = Depends(_authorize)):
        _validate_execution_id(execution_id)
        from qa_agent.core.database import get_workflow_replanning_decisions
        decs = get_workflow_replanning_decisions(execution_id=execution_id)
        return [d.to_dict() for d in decs]

    # Serve React build if it exists
    _frontend_dist = _interface_folder()
    if _frontend_dist is not None:
        from starlette.exceptions import HTTPException as StarletteHTTPException

        @app.exception_handler(StarletteHTTPException)
        async def _spa_404_handler(request, exc):
            if exc.status_code == 404 and _frontend_dist.exists() and not request.url.path.startswith("/api/"):
                return FileResponse(str(_frontend_dist / "index.html"))
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

        app.mount("/", StaticFiles(directory=str(_frontend_dist), html=True), name="frontend")

    class _Server(uvicorn.Server):
        """Asks running tests to stop as soon as it is told to end, instead of waiting until they are through."""

        def handle_exit(self, sig, frame) -> None:
            from qa_agent.exports.background_runs import ask_all_to_stop
            # In a thread of its own: the signal may have interrupted the very code that holds the lock of a run.
            threading.Thread(target=ask_all_to_stop, daemon=True).start()
            super().handle_exit(sig, frame)

    def serve(host: str = "127.0.0.1", port: int = 8080, output_dir: str = "artifacts") -> None:
        os.environ["QA_OUTPUT_DIR"] = output_dir
        from qa_agent.exports import background_runs
        _warn_if_open(host)
        _scheduler().start(lambda payload: background_runs.run_scheduled(payload, output_dir), background_runs.free_places)
        server = _Server(uvicorn.Config(app, host=host, port=port))
        try:
            server.run()
        except KeyboardInterrupt:
            pass
        if not server.started:
            raise SystemExit(3)


# ---------------------------------------------------------------------------
# stdlib http.server fallback
# ---------------------------------------------------------------------------

else:
    def serve(host: str = "127.0.0.1", port: int = 8080, output_dir: str = "artifacts") -> None:  # type: ignore[misc]
        import http.server
        from urllib.parse import parse_qs, urlparse

        output, interface = Path(output_dir), _interface_folder()

        class Handler(http.server.SimpleHTTPRequestHandler):
            """Answers under the same conditions as the full server. Besides results, only the built dashboard is served."""

            _kind = ""

            def __init__(self, *args, **kwargs):
                # Without a folder of its own it would offer the one in which the server was started, with all it contains.
                super().__init__(*args, directory=str(interface or output / "no-dashboard"), **kwargs)

            def send_header(self, keyword, value):
                if keyword.lower() == "content-type":
                    self._kind = value
                super().send_header(keyword, value)

            def end_headers(self):
                for name, value in protective_headers(urlparse(getattr(self, "path", "")).path, self._kind).items():
                    super().send_header(name, value)
                super().end_headers()

            def do_GET(self):
                parsed = urlparse(self.path)
                route, reason = parsed.path, refusal("GET", parsed.path, self.headers)
                rid = route.split("/")[3] if route.startswith("/api/runs/") else ""
                if reason:
                    self._json({"detail": reason}, 403)
                elif route in ("/health", "/api/health"):
                    self._json({"status": "ok", "version": "0.3.0"})
                elif route.startswith("/api/") and not _is_valid_key(self.headers.get("x-qa-api-key")):
                    self._json({"detail": "Invalid QA API key"}, 401)
                elif rid and not _ID.fullmatch(rid):
                    self._json({"detail": "Invalid run_id"}, 400)
                elif route == "/api/runs":
                    self._json(_list_runs_stdlib(output))
                elif route.startswith("/api/runs/") and route.endswith("/report"):
                    f = output / rid / "report.html"
                    self._file(f, "text/html; charset=utf-8", f"{rid}-report.html")
                elif route.startswith("/api/runs/") and route.endswith("/report/download"):
                    fmt = parse_qs(parsed.query).get("format", ["html"])[0]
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
                        elif fmt == "html" and target.is_file():
                            self._bytes(_html_in_one_file(target).encode("utf-8"), content_type, download)
                        else:
                            self._file(target, content_type, download)
                    else:
                        self._json({"error": "unsupported report format"}, 400)
                elif route.startswith("/api/runs/"):
                    f = output / rid / "report.json"
                    self._json(json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"error": "not found"},
                               200 if f.exists() else 404)
                else:
                    super().do_GET()

            def _json(self, obj, status: int = 200):
                body = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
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

        _warn_if_open(host)
        httpd = http.server.HTTPServer((host, port), Handler)
        print(f"[{PRODUCT_NAME}] Server running at http://{host}:{port}  (stdlib fallback)")
        print(f"[{PRODUCT_NAME}] Install FastAPI for full API support: pip install -e '.[server]'")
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
    from qa_agent.exports.reporting import plain_pdf

    data = json.loads(report_path.read_text(encoding="utf-8"))
    return plain_pdf([
        f"{PRODUCT_NAME} test report: {data.get('request', {}).get('application_name', 'Web Application')}",
        f"Run: {data.get('run_id', '')} ({data.get('status', '')})",
        f"Pages: {len(data.get('pages', []))}  Findings: {len(data.get('findings', []))}",
        *(f"{item.get('id', '')} [{item.get('severity', '')}] {item.get('title', '')}" for item in data.get("findings", [])[:30]),
    ])


def _html_in_one_file(report_path: Path) -> str:
    """The downloaded report shows its screenshots without the folder of the run beside it."""
    from qa_agent.exports.report_page import in_one_file

    return in_one_file(report_path.read_text(encoding="utf-8"), report_path.parent)
