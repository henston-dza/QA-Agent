"""Screenshots in the HTML report open from the folder and through the API, wherever a run was stored."""
from __future__ import annotations

import os
import re
from unittest.mock import patch

import pytest
from controlled_sites import run_site
from fastapi.testclient import TestClient

from qa_agent.browsering.screenshots import take_screenshot
from qa_agent.core.models import RunRequest
from qa_agent.exports.server import app
from qa_agent.logic.autonomous_service import execute_autonomous_run

_SOURCES = re.compile(r"<img src='([^']+)'")


@pytest.fixture(scope="module")
def stored(tmp_path_factory):
    folder = tmp_path_factory.mktemp("report")
    database = f"sqlite:///{(folder / 'runs.sqlite').as_posix()}"
    with run_site("brochure_clean") as site:
        result = execute_autonomous_run(RunRequest(url=site.url, max_pages=1, db_url=database), output_dir=str(folder / "own_folder"))
    environment = {"QA_OUTPUT_DIR": str(folder / "default_folder"), "QA_AGENT_DB_URL": database, "QA_API_KEY": ""}
    with patch.dict(os.environ, environment), patch("qa_agent.core.database._DEFAULT_DB", folder / "runs.sqlite"):
        yield result, TestClient(app)


class _Page:
    def __init__(self, *errors: str) -> None:
        self.errors, self.taken, self.paused = list(errors), 0, 0

    def screenshot(self, **options) -> None:
        self.taken += 1
        if self.errors:
            raise RuntimeError(self.errors.pop(0))

    def wait_for_timeout(self, milliseconds: int) -> None:
        self.paused += 1


def test_a_failed_capture_is_repeated_once_and_only_once(tmp_path) -> None:
    busy = "Page.screenshot: Protocol error (Page.captureScreenshot): Unable to capture screenshot"
    page = _Page(busy)
    take_screenshot(page, tmp_path / "a.png", full_page=True)
    assert (page.taken, page.paused) == (2, 1)
    page = _Page(busy, busy, busy)
    with pytest.raises(RuntimeError):
        take_screenshot(page, tmp_path / "a.png")
    assert page.taken == 2
    page = _Page("Timeout 5000ms exceeded")
    with pytest.raises(RuntimeError):
        take_screenshot(page, tmp_path / "a.png")
    assert page.taken == 1


def test_the_report_file_refers_to_its_own_folder(stored) -> None:
    result, _ = stored
    sources = _SOURCES.findall((result.artifact_dir / "report.html").read_text(encoding="utf-8"))
    assert sources
    for source in sources:
        assert not re.match(r"[A-Za-z]:|/|file:", source), source
        assert (result.artifact_dir / source).is_file(), source


def test_every_screenshot_opens_through_the_api(stored) -> None:
    result, client = stored
    page = client.get(f"/api/runs/{result.run_id}/report")
    sources = _SOURCES.findall(page.text)
    assert page.status_code == 200 and sources
    for source in sources:
        answer = client.get(source)
        assert answer.status_code == 200 and answer.headers["content-type"] == "image/png", source


@pytest.mark.parametrize("path", ["{run}/../../runs.sqlite", "{run}/%2e%2e/%2e%2e/runs.sqlite", "..%2f..%2fruns.sqlite", "{run}/missing.png", "no such run/x.png", "missing.png"])
def test_only_artifacts_of_the_run_can_be_read(stored, path: str) -> None:
    result, client = stored
    assert client.get("/api/artifacts/" + path.format(run=result.run_id)).status_code in (400, 404)
