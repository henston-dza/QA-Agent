"""Scenarios are derived from what was discovered, complete, consistent and safe by default."""
from __future__ import annotations

import pytest
from controlled_sites import SITES
from site_exploration import explored

from qa_agent.core.models import Credentials, StepCondition
from qa_agent.core.site_models import ElementDescriptor, PageClassification, PageUnderstanding, SiteModel
from qa_agent.logic.form_data import FormDataFactory, from_pattern
from qa_agent.logic.scenario_generator import ScenarioGenerator
from qa_agent.logic.scenario_workflow import WorkflowDraft, expect
from qa_agent.logic.workflow_consistency import contradictions, find_inconsistencies

NAMES = [n for n, s in SITES.items() if s.available()]


def generated(name: str, **options):
    result = explored(name)
    generator = ScenarioGenerator(result.site, credentials=result.credentials, **options)
    return generator, generator.generate()


@pytest.mark.parametrize("name", NAMES)
def test_every_scenario_is_complete_and_its_workflow_is_valid(name: str) -> None:
    result = explored(name)
    generator, scenarios = generated(name)
    urls = {p.url for p in result.site.pages}
    elements = {e.element_id for p in result.site.pages for e in p.elements}
    assert scenarios
    assert not generator.rejected
    for s in scenarios:
        assert s.name and s.objective and s.preconditions and s.steps and s.expected_results and s.source_evidence, s.scenario_id
        assert s.validation_criteria or s.blocked_reason, s.name
        assert s.risk.level in ("low", "medium") and s.risk.reason
        assert s.page_url in urls
        assert set(s.source_element_ids) <= elements, s.name
        assert s.workflow.validate_dag()[0], s.name
    signatures = [(s.category, s.name, s.page_url) for s in scenarios]
    assert len(signatures) == len(set(signatures))


def test_positive_and_negative_cases_exist_for_what_can_be_misused() -> None:
    by_category: dict[str, set[str]] = {}
    for name in ("shop", "portal", "forms"):
        for s in generated(name)[1]:
            by_category.setdefault(s.category, set()).add(s.polarity)
    assert by_category["search"] == {"positive", "negative"}
    assert by_category["authentication"] == {"positive", "negative"}
    assert "negative" in by_category["form_validation"]


def test_nothing_is_tested_that_was_not_discovered() -> None:
    assert not {s.category for s in generated("brochure_clean")[1]} & {"search", "authentication", "pagination", "sorting", "dialogs", "tabs"}
    empty = SiteModel("http://127.0.0.1/")
    assert ScenarioGenerator(empty).generate() == []


@pytest.mark.parametrize("name", NAMES)
def test_changing_data_needs_permission(name: str) -> None:
    for s in generated(name)[1]:
        if s.risk.requires_mutation_authorization:
            assert s.blocked_reason, s.name
    if SITES[name].manifest.mutable:
        assert not any("permission" in s.blocked_reason for s in generated(name, allow_mutations=True)[1])


def test_payment_and_deletion_stay_blocked_even_with_permission() -> None:
    for name in ("shop", "portal"):
        for s in generated(name, allow_mutations=True)[1]:
            if s.blocked_reason:
                continue
            for step in s.workflow.steps.values():
                assert step.action is None or "/delete" not in f"{step.action.selector}{step.action.value}"
            assert not any(word in " ".join(s.steps).lower() for word in ("pay now", "delete", "log out"))


def test_the_testers_focus_comes_first() -> None:
    generator, scenarios = generated("shop", focus=["Search", "warehouse robots"])
    assert next(s for s in scenarios if not s.blocked_reason).category == "search"
    assert generator.focus_matches["Search"] >= 2
    assert generator.focus_matches["warehouse robots"] == 0


def test_the_limit_keeps_every_kind_of_scenario() -> None:
    everything = {s.category for s in generated("shop")[1] if not s.blocked_reason}
    generator, limited = generated("shop", max_scenarios=len(everything))
    assert {s.category for s in limited if not s.blocked_reason} == everything
    assert generator.dropped


# ---------------------------------------------------------------------------
# Workflow consistency
# ---------------------------------------------------------------------------

def _draft() -> tuple[WorkflowDraft, ElementDescriptor]:
    model = PageUnderstanding("http://127.0.0.1/", classification=PageClassification("landing", 0.9))
    button = ElementDescriptor("b", tag="button", role="button", name="Show details")
    return WorkflowDraft("SCN-1", "Example", "Example", "disclosure", model), button


def test_contradicting_expectations_are_detected() -> None:
    both = [StepCondition("form_accepted", "#f"), StepCondition("form_rejected", "#f")]
    assert contradictions(both)
    assert contradictions([StepCondition("element_visible", "#a"), StepCondition("element_hidden", "#a")])
    assert not contradictions([StepCondition("element_visible", "#a"), StepCondition("element_hidden", "#b")])


def test_acting_on_something_unknown_or_disabled_is_impossible() -> None:
    site = explored("widgets").site
    scenario = next(s for s in ScenarioGenerator(site).generate() if s.category == "disclosure")
    known = {e.element_id: e for p in site.pages if p.url == scenario.page_url for e in p.elements}
    assert not find_inconsistencies(scenario.workflow, known)
    acting = next(s for s in scenario.workflow.steps.values() if s.action and s.action.action == "click")
    original, acting.action.selector = acting.action.selector, "#never-seen"
    try:
        assert find_inconsistencies(scenario.workflow, known)
    finally:
        acting.action.selector = original


# ---------------------------------------------------------------------------
# Test data
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(("attributes", "check"), [
    ({"input_type": "email", "name": "Email"}, lambda v: "@" in v and v.endswith((".test", ".example", ".invalid"))),
    ({"input_type": "number", "name": "Guests", "minimum": "3", "maximum": "5"}, lambda v: 3 <= float(v) <= 5),
    ({"input_type": "text", "name": "Code", "pattern": "[A-Z]{3}-[0-9]{4}"}, lambda v: len(v) == 8 and v[:3].isupper() and v[4:].isdigit()),
])
def test_valid_values_respect_the_declared_rules(attributes: dict[str, str], check) -> None:
    assert check(FormDataFactory().valid(ElementDescriptor("f", tag="input", role="textbox", **attributes)))


@pytest.mark.parametrize("label", ["Card number", "Security code", "CVV", "Social security number", "One-time code", "PIN", "Kreditkartennummer"])
def test_no_values_are_invented_for_sensitive_fields(label: str) -> None:
    assert FormDataFactory().valid(ElementDescriptor("f", tag="input", role="textbox", input_type="text", name=label)) is None


def test_values_can_be_built_from_a_pattern() -> None:
    assert from_pattern(r"\d{5}").isdigit()
    assert from_pattern(r"(?<=x)unsupported") is None


def test_expectations_wait_for_a_condition_with_a_limit() -> None:
    assert expect("page_ok").timeout_ms > 0
    assert Credentials().password == ""
