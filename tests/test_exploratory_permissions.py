"""Exploratory runs send no form without permission, unless the website is a local test system."""
from __future__ import annotations

import pytest
from controlled_sites import Manifest, Request, Response, RunningSite, Site, page

from qa_agent.core.models import PageSnapshot, RunRequest
from qa_agent.testing.functional import run_functional_tests

CHECKS = {"test_negative_inputs": True, "test_boundary_values": True, "test_button_functionality": True}
FORM = '<h1>Notes</h1><form method="post" action="/"><label>Note <input type="text" name="note" required></label><button type="submit">Save note</button></form>'


def _notes(request: Request, state: dict) -> Response:
    return page("Notes", FORM)


def _check(folder, **settings) -> tuple[dict[str, str], list[str]]:
    """Severity of each finding of the additional checks on a page with a form, and the requests that change data."""
    with RunningSite(Site("notes", _notes, Manifest("one form"))) as site:
        snapshot = PageSnapshot(site.url, "Notes", 200, inputs=[{"name": "note", "type": "text", "required": "true"}], forms_detail=[{"method": "post", "action": "/", "inputs": 1}])
        findings = run_functional_tests(RunRequest(url=site.url, **settings), [snapshot], folder)
        return {finding.id: finding.severity.value for finding in findings}, [method for method, path in site.requests if method not in ("GET", "HEAD")]


@pytest.mark.parametrize("settings", [{"environment": "Production", "allow_production": True}, {"environment": "production"}])
def test_nothing_is_sent_without_permission(tmp_path, settings) -> None:
    findings, changes = _check(tmp_path, **settings, **CHECKS)
    assert changes == [] and findings["FUNC-PERMISSION"] == "Informational"


def test_no_hint_when_none_of_these_checks_was_chosen(tmp_path) -> None:
    findings, changes = _check(tmp_path, environment="Production", allow_production=True)
    assert changes == [] and "FUNC-PERMISSION" not in findings


def test_a_local_test_system_is_checked_as_before(tmp_path) -> None:
    findings, changes = _check(tmp_path, environment="QA", **CHECKS)
    assert "POST" in changes and "FUNC-PERMISSION" not in findings
