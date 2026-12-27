"""HINSHO on a free port with a data folder of its own, for tests through HTTP and through a browser."""
from __future__ import annotations

import json
import os
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import uvicorn

from qa_agent.browsering.functional_executor import FunctionalExecutor
from qa_agent.core.models import TestCase
from qa_agent.exports import server

DASHBOARD = Path(__file__).parent.parent / "frontend" / "dist" / "index.html"


class Api:
    def __init__(self, base: str, folder: Path) -> None:
        self.base, self.folder = base, folder

    def call(self, method: str, path: str, body: dict[str, Any] | None = None, key: str = "") -> tuple[int, Any]:
        headers = {"Content-Type": "application/json"} | ({"x-qa-api-key": key} if key else {})
        request = Request(self.base + path, json.dumps(body).encode() if body is not None else None, headers, method=method)
        try:
            with urlopen(request, timeout=20) as response:
                return response.status, json.loads(response.read())
        except HTTPError as error:
            return error.code, json.loads(error.read())

    def wait(self, run_id: str, seconds: float = 90) -> dict[str, Any]:
        """The progress of a run once it has ended."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            _, progress = self.call("GET", f"/api/runs/{run_id}/progress")
            if progress.get("finished"):
                return progress
            time.sleep(0.2)
        raise AssertionError(f"{run_id} did not finish: {progress}")


def _quick_test(self: FunctionalExecutor, case: TestCase, browser: Any) -> None:
    time.sleep(0.05)
    case.duration_ms = 50.0
    if sum(map(ord, case.id)) % 3:
        case.mark_passed("The page showed what was expected.")
    else:
        case.mark_failed("The control was not found.", "Nothing happened.")


def quick_functional_tests():
    """Leave out the browser actions of the functional tests in exploratory runs.

    On a website without a shop each of the 25 waits seconds for controls that do not exist. Exploration, audits,
    the order of the tests, progress and reports stay real, and ``test_functional_e2e`` covers the tests themselves.
    """
    return patch.object(FunctionalExecutor, "_execute_single_test", _quick_test)


@contextmanager
def run_dashboard(folder: Path, **settings: str) -> Iterator[Api]:
    """Start the application. ``settings`` are additional environment variables, such as ``QA_API_KEY``."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    environment = {"QA_OUTPUT_DIR": str(folder / "artifacts"), "QA_AGENT_DB_URL": f"sqlite:///{(folder / 'runs.sqlite').as_posix()}", "QA_API_KEY": "", **settings}
    # The limit of parallel runs belongs to the event loop of one server.
    with patch.dict(os.environ, environment), patch("qa_agent.core.database._DEFAULT_DB", folder / "runs.sqlite"), patch.object(server, "_RUN_SEMAPHORE", None):
        instance = uvicorn.Server(uvicorn.Config(server.app, host="127.0.0.1", port=port, log_level="error"))
        thread = threading.Thread(target=instance.run, daemon=True)
        thread.start()
        while not instance.started:
            time.sleep(0.05)
        try:
            yield Api(f"http://127.0.0.1:{port}", folder)
        finally:
            instance.should_exit = True
            thread.join(10)
