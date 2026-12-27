"""Start, observe and cancel runs: in the background, while a caller waits, or on a schedule."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from qa_agent.core.models import RunRequest, RunResult
from qa_agent.core.redaction import redact_text, traceback_for_log
from qa_agent.logic.run_control import RunControl, registry

logger = logging.getLogger(__name__)

# Server-side locations are configured by the operator, never by a caller of the API.
_SERVER_FIELDS = ("db_url", "axe_script_path", "baseline_dir")
# Smallest and largest value a caller may ask for; pages and depth as in safety.validate_scope, which every run passes.
LIMITS = {"max_pages": (1, 100), "max_depth": (0, 5), "timeout_seconds": (30, 3600)}
# The same for values that the dashboard does not offer. A load test is meant to be small; see testing/load.py.
_FURTHER_LIMITS = {"session_idle_seconds": (1, 3600), "load_virtual_users": (1, 100), "load_duration_seconds": (1, 600)}
_BROWSERS = ("chromium", "firefox", "webkit")
_tasks: set[asyncio.Task[Any]] = set()


class TooManyRuns(Exception):
    """The queue of waiting runs is full."""


def build_request(body: dict[str, Any]) -> RunRequest:
    """Create a run request from an API body. Raises ``ValueError`` or ``TypeError`` for invalid input."""
    if not isinstance(body, dict):
        raise ValueError("A test request must be an object with fields such as 'url'.")
    payload = {k: v for k, v in body.items() if k not in _SERVER_FIELDS}
    payload["url"] = str(payload.pop("target_url", "") or payload.get("url") or "").strip()
    if not payload["url"]:
        raise ValueError("'url' field is required")
    request = RunRequest.from_input(payload)
    for name, (low, high) in {**LIMITS, **_FURTHER_LIMITS}.items():
        value = getattr(request, name)
        if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
            raise ValueError(f"'{name}' must be a whole number from {low} to {high}")
    if not request.browser_names or any(request.browser_names.count(name) > (name in _BROWSERS) for name in request.browser_names):
        raise ValueError(f"'browser_names' must be a list of {', '.join(_BROWSERS)}, each at most once")
    if not re.fullmatch(r"\w[\w.\-]{0,63}", request.baseline_version):  # it names a folder
        raise ValueError("'baseline_version' must be a simple name")
    allowed = {entry.strip() for entry in os.environ.get("QA_VERIFICATION_DATABASES", "").split(",") if entry.strip()}
    if any(check.connection_url and check.connection_url not in allowed for check in request.database_verifications):
        raise ValueError("'connection_url' names a database on this server. Its operator has to list it in QA_VERIFICATION_DATABASES first.")
    return request


def request_to_repeat(body: Any) -> dict[str, Any]:
    """Check a request that is to be stored with a schedule, and return what is stored of it."""
    request = build_request(body)
    # Each start is a run of its own.
    return {**{k: v for k, v in body.items() if k not in (*_SERVER_FIELDS, "run_id", "target_url")}, "url": request.url}


def max_queued_runs() -> int:
    return max(1, int(os.environ.get("QA_MAX_QUEUED_RUNS", "10") or "10"))


def max_concurrent_runs() -> int:
    return max(1, int(os.environ.get("QA_MAX_CONCURRENT_RUNS", "2") or "2"))


def free_places() -> int:
    return max_concurrent_runs() - len(registry.active())


def _register(request: RunRequest) -> RunControl:
    """Make the run known, so that it can be followed and stopped, and cannot be deleted while it writes its results."""
    limit = max_queued_runs()
    if len(registry.active()) >= limit:
        raise TooManyRuns(f"{limit} runs are already waiting or running")
    return registry.create(request.run_id, request.url, request.workflow_mode, request.application_name)


def start(request: RunRequest, output_dir: str, slots: asyncio.Semaphore) -> RunControl:
    """Queue the run and return at once. ``slots`` limits how many runs execute at the same time."""
    control = _register(request)
    task = asyncio.create_task(_execute(request, output_dir, slots, control))
    _tasks.add(task)  # the event loop itself only keeps weak references
    task.add_done_callback(_tasks.discard)
    return control


async def finish(request: RunRequest, output_dir: str, slots: asyncio.Semaphore) -> RunResult | None:
    """Carry out the run while the caller waits. ``None`` means that it was stopped before its turn came."""
    control = _register(request)
    try:
        return await _in_a_thread(request, output_dir, slots, control)
    except Exception as exc:
        control.finish("error", redact_text(str(exc)))
        raise
    finally:
        _close(control)


async def _execute(request: RunRequest, output_dir: str, slots: asyncio.Semaphore, control: RunControl) -> None:
    try:
        await _in_a_thread(request, output_dir, slots, control)
    except Exception as exc:
        _report_failure(request, control, exc)
    finally:
        _close(control)


async def _in_a_thread(request: RunRequest, output_dir: str, slots: asyncio.Semaphore, control: RunControl) -> RunResult | None:
    from qa_agent.orchestration.agent import run as agent_run

    async with slots:
        if control.is_finished:  # stopped while it was waiting
            return None
        with ThreadPoolExecutor(max_workers=1) as pool:
            # The run finds its control through its number.
            return await asyncio.get_running_loop().run_in_executor(pool, agent_run, request, output_dir)


def run_scheduled(payload: dict[str, Any], output_dir: str) -> None:
    """Carry out one start of a schedule. Runs in a thread of its own and never raises."""
    from qa_agent.orchestration.agent import run as agent_run

    try:
        request = build_request(payload)
        control = _register(request)
    except (TypeError, ValueError, TooManyRuns) as exc:
        logger.warning("A scheduled test was not started: %s", exc)
        return
    try:
        agent_run(request, output_dir)
    except Exception as exc:
        _report_failure(request, control, exc)
    finally:
        _close(control)


def _report_failure(request: RunRequest, control: RunControl, error: Exception) -> None:
    logger.error("Run %s failed:\n%s", request.run_id, traceback_for_log(error, request.secrets()))
    control.finish("error", redact_text(request.secrets().remove(str(error))))


def _close(control: RunControl) -> None:
    if not control.is_finished:
        control.finish("error", "The run ended without a result.")


def ask_all_to_stop() -> None:
    for control in registry.active():
        control.cancel()


async def stop_all(seconds: float = 8.0) -> None:
    """End the runs of a server that is shut down. Each finishes its current action and stores what it has found."""
    ask_all_to_stop()
    deadline = time.monotonic() + seconds
    while registry.active() and time.monotonic() < deadline:
        await asyncio.sleep(0.1)
