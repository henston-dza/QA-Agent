"""Only facts with sufficient evidence become defects; everything else is named for what it is."""
from __future__ import annotations

from dataclasses import replace

import pytest
from site_exploration import explored

from qa_agent.core.site_models import IssueClass, LinkCheck, PageClassification, PageUnderstanding, RuntimeEvent, ScenarioOutcome, SiteModel, TestScenario
from qa_agent.logic.defect_classifier import DefectClassifier, to_finding

BASE = "http://127.0.0.1:9/"
CONFIRMED, SUSPECTED = IssueClass.CONFIRMED_DEFECT.value, IssueClass.SUSPECTED_DEFECT.value


@pytest.fixture
def classifier() -> DefectClassifier:
    return DefectClassifier(BASE)


def failure(**kwargs) -> RuntimeEvent:
    return RuntimeEvent(**{"kind": "http_error", "message": "HTTP 500", "url": BASE + "api/rows", "page_url": BASE, "method": "GET", "status": 500, "resource_type": "fetch"} | kwargs)


def scenario(**kwargs) -> TestScenario:
    return TestScenario(**{"scenario_id": "SCN-1", "name": "Menu opens", "objective": "x", "category": "menus", "page_url": BASE, "outcome": ScenarioOutcome.FAILED.value, "outcome_reason": "The menu stayed closed."} | kwargs)


def test_one_observation_is_a_suspicion_and_an_independent_second_one_confirms_it(classifier: DefectClassifier) -> None:
    classifier.observe_events([failure(), failure()], "first visit")
    assert [d.classification for d in classifier.defects()] == [SUSPECTED]
    classifier.observe_events([failure()], "second visit")
    assert [(d.classification, d.observations) for d in classifier.defects()] == [(CONFIRMED, 2)]


@pytest.mark.parametrize("event", [
    failure(kind="policy_block", policy_related=True, status=0),
    failure(first_party=False, url="https://ads.example/x"),
    failure(status=401), failure(status=403),
])
def test_our_own_blocking_third_parties_and_access_control_are_not_site_defects(classifier: DefectClassifier, event: RuntimeEvent) -> None:
    for visit in ("a", "b"):
        classifier.observe_events([event], visit)
    assert classifier.defects() == []


def test_a_logged_error_alone_is_never_confirmed(classifier: DefectClassifier) -> None:
    for visit in ("a", "b", "c"):
        classifier.observe_events([RuntimeEvent("console_error", "legacy api used", page_url=BASE)], visit)
    assert [d.classification for d in classifier.defects()] == [SUSPECTED]


def test_unreachable_links_are_an_environment_problem_and_missing_pages_a_defect(classifier: DefectClassifier) -> None:
    site = SiteModel(BASE)
    classifier.observe_links([
        LinkCheck(BASE + "gone", 404, ok=False, source_url=BASE, link_text="Careers", attempts=2),
        LinkCheck(BASE + "slow", 0, ok=False, error="timeout", source_url=BASE), LinkCheck(BASE + "private", 403, ok=False), LinkCheck(BASE + "skipped", checked=False, ok=False),
    ], site)
    assert [(d.category, d.classification) for d in classifier.defects()] == [("broken_link", CONFIRMED)]
    assert {o["class"] for o in classifier.other_issues} == {IssueClass.ENVIRONMENT_ISSUE.value, IssueClass.INCONCLUSIVE.value}


def test_a_failed_action_of_the_test_is_not_a_defect(classifier: DefectClassifier) -> None:
    assert classifier.observe_scenario(scenario(outcome=ScenarioOutcome.INCONCLUSIVE.value), {}, []) is None
    assert classifier.observe_scenario(scenario(outcome=ScenarioOutcome.BLOCKED.value), {}, []) is None
    assert classifier.defects() == []


def test_a_broken_promise_is_confirmed_only_when_it_can_be_reproduced(classifier: DefectClassifier) -> None:
    once = classifier.observe_scenario(scenario(reproduced=None), {}, [])
    assert once.classification == SUSPECTED
    again = DefectClassifier(BASE).observe_scenario(scenario(reproduced=True), {}, [])
    assert again.classification == CONFIRMED
    weak = DefectClassifier(BASE).observe_scenario(scenario(reproduced=True, expectation_strength="weak"), {}, [])
    assert weak.classification == SUSPECTED


def test_cause_and_consequence_are_one_defect(classifier: DefectClassifier) -> None:
    failed = scenario()
    related = classifier.observe_events([failure()], "scenario", failed)
    classifier.observe_scenario(failed, {}, related)
    assert len(classifier.defects()) == 1
    assert "The menu stayed closed." in classifier.defects()[0].description


def test_a_fault_of_the_shared_layout_is_reported_once_with_all_pages(classifier: DefectClassifier) -> None:
    issue = {"rule": "button-name", "detail": "A button has no accessible name", "selectors": ["header > button"], "count": 1, "severity": "medium"}
    for path in ("", "about", "contact"):
        classifier.observe_page(PageUnderstanding(BASE + path, title=path or "home", route_template="/" + path, classification=PageClassification(), accessibility_issues=[issue]), "exploration")
    other = replace_issue(issue, ["main > button"])
    classifier.observe_page(PageUnderstanding(BASE + "form", title="form", route_template="/form", classification=PageClassification(), accessibility_issues=[other]), "exploration")
    shared, single = sorted(classifier.defects(), key=lambda d: -len(d.affected_urls))
    assert len(shared.affected_urls) == 3 and "3 pages" in shared.title
    assert single.affected_urls == [BASE + "form"]


def replace_issue(issue: dict, selectors: list[str]) -> dict:
    return {**issue, "selectors": selectors}


def test_every_defect_can_be_acted_on() -> None:
    defects = explored("brochure_broken").defects
    assert defects
    for d in defects:
        assert d.title and d.description and d.severity in ("high", "medium", "low") and d.category and d.steps_to_reproduce and d.expected and d.actual and d.url and d.evidence and d.timestamp and d.reason
        finding = to_finding(d)
        assert finding.is_bug == (d.classification == CONFIRMED)
        assert finding.evidence and finding.steps_to_reproduce == d.steps_to_reproduce


@pytest.mark.parametrize("name", ["brochure_clean", "react_app", "widgets", "portal", "unstable"])
def test_healthy_sites_get_no_defects_from_exploration(name: str) -> None:
    assert [d.title for d in explored(name).defects] == []


def test_records_are_values() -> None:
    assert replace(failure(), status=404).status == 404
