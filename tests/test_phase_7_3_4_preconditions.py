"""Unit tests for Phase 7.3.4 StepConditionEvaluator.

Verifies all 10 condition types:
1. url_matches
2. element_visible
3. element_hidden
4. text_present
5. element_count
6. attribute_equals
7. natural_image_dimensions
8. no_console_errors
9. no_failed_requests
10. auth_state
"""
from __future__ import annotations

from unittest.mock import MagicMock
import pytest

from qa_agent.core.models import StepCondition
from qa_agent.logic.workflow_execution_engine import StepConditionEvaluator


class MockLocator:
    def __init__(self, is_vis=True, text="Sample Text", count_val=1, attrs=None):
        self._is_vis = is_vis
        self._text = text
        self._count = count_val
        self._attrs = attrs or {}
        self.first = self

    def is_visible(self, timeout=None):
        return self._is_vis

    def inner_text(self):
        return self._text

    def count(self):
        return self._count

    def get_attribute(self, name):
        return self._attrs.get(name)


class MockPage:
    def __init__(self, url="https://example.com/dashboard", locators=None, evaluate_result=True):
        self.url = url
        self._locators = locators or {}
        self._default_locator = MockLocator()
        self._evaluate_result = evaluate_result

    def locator(self, selector):
        return self._locators.get(selector, self._default_locator)

    def evaluate(self, script, arg=None):
        if callable(self._evaluate_result):
            return self._evaluate_result(script, arg)
        return self._evaluate_result


def test_url_matches():
    page = MockPage(url="https://example.com/catalog/items?sort=asc")
    evaluator = StepConditionEvaluator(page)

    cond_exact = StepCondition(condition_type="url_matches", target="https://example.com/catalog/items?sort=asc")
    res = evaluator.evaluate_condition(cond_exact)
    assert res["passed"]
    assert res["actual_value"] == page.url

    cond_relative = StepCondition(condition_type="url_matches", target="/catalog/items?sort=asc")
    assert evaluator.evaluate_condition(cond_relative)["passed"]

    cond_pattern = StepCondition(condition_type="url_matches", target="catalog/items")
    assert evaluator.evaluate_condition(cond_pattern)["passed"]

    cond_mismatch = StepCondition(condition_type="url_matches", target="https://example.com/login")
    res_mis = evaluator.evaluate_condition(cond_mismatch)
    assert not res_mis["passed"]


def test_element_visible():
    loc = MockLocator(is_vis=True)
    page = MockPage(locators={"#header": loc})
    evaluator = StepConditionEvaluator(page)

    cond = StepCondition(condition_type="element_visible", target="#header", expected_value=True)
    res = evaluator.evaluate_condition(cond)
    assert res["passed"]
    assert res["actual_value"] is True

    loc_hidden = MockLocator(is_vis=False)
    page_hidden = MockPage(locators={"#popup": loc_hidden})
    evaluator_hidden = StepConditionEvaluator(page_hidden)
    cond_hidden = StepCondition(condition_type="element_visible", target="#popup", expected_value=True)
    assert not evaluator_hidden.evaluate_condition(cond_hidden)["passed"]


def test_element_hidden():
    loc_hidden = MockLocator(is_vis=False)
    page = MockPage(locators={"#spinner": loc_hidden})
    evaluator = StepConditionEvaluator(page)

    cond = StepCondition(condition_type="element_hidden", target="#spinner", expected_value=True)
    res = evaluator.evaluate_condition(cond)
    assert res["passed"]
    assert res["actual_value"] is True


def test_text_present():
    loc = MockLocator(is_vis=True, text="Welcome back, Administrator!")
    page = MockPage(locators={"h1": loc, "body": loc})
    evaluator = StepConditionEvaluator(page)

    cond = StepCondition(condition_type="text_present", target="h1", expected_value="Welcome back")
    res = evaluator.evaluate_condition(cond)
    assert res["passed"]

    cond_fail = StepCondition(condition_type="text_present", target="h1", expected_value="Goodbye")
    assert not evaluator.evaluate_condition(cond_fail)["passed"]


def test_element_count():
    loc = MockLocator(count_val=5)
    page = MockPage(locators={".table-row": loc})
    evaluator = StepConditionEvaluator(page)

    cond = StepCondition(condition_type="element_count", target=".table-row", expected_value=3)
    res = evaluator.evaluate_condition(cond)
    assert res["passed"]
    assert res["actual_value"] == 5

    cond_fail = StepCondition(condition_type="element_count", target=".table-row", expected_value=10)
    assert not evaluator.evaluate_condition(cond_fail)["passed"]


def test_attribute_equals():
    loc = MockLocator(attrs={"href": "/docs/getting-started", "data-state": "active"})
    page = MockPage(locators={"a.doc-link": loc})
    evaluator = StepConditionEvaluator(page)

    cond = StepCondition(condition_type="attribute_equals", target="a.doc-link", expected_value="/docs/getting-started", description="href")
    res = evaluator.evaluate_condition(cond)
    assert res["passed"]
    assert res["actual_value"] == "/docs/getting-started"

    cond_attr2 = StepCondition(condition_type="attribute_equals", target="a.doc-link", expected_value="active", description="data-state")
    assert evaluator.evaluate_condition(cond_attr2)["passed"]


def test_natural_image_dimensions():
    page_ok = MockPage(evaluate_result=True)
    evaluator_ok = StepConditionEvaluator(page_ok)
    cond = StepCondition(condition_type="natural_image_dimensions", target="img.hero")
    res = evaluator_ok.evaluate_condition(cond)
    assert res["passed"]
    assert res["actual_value"] is True

    page_fail = MockPage(evaluate_result=False)
    evaluator_fail = StepConditionEvaluator(page_fail)
    assert not evaluator_fail.evaluate_condition(cond)["passed"]


def test_no_console_errors():
    evaluator_clean = StepConditionEvaluator(page=MockPage(), console_errors=[])
    cond = StepCondition(condition_type="no_console_errors")
    res = evaluator_clean.evaluate_condition(cond)
    assert res["passed"]
    assert res["actual_value"] == 0

    evaluator_dirty = StepConditionEvaluator(page=MockPage(), console_errors=["Uncaught TypeError: null"])
    res_dirty = evaluator_dirty.evaluate_condition(cond)
    assert not res_dirty["passed"]
    assert res_dirty["actual_value"] == 1


def test_no_failed_requests():
    evaluator_clean = StepConditionEvaluator(page=MockPage(), failed_requests=[])
    cond = StepCondition(condition_type="no_failed_requests")
    res = evaluator_clean.evaluate_condition(cond)
    assert res["passed"]
    assert res["actual_value"] == 0

    evaluator_failed = StepConditionEvaluator(page=MockPage(), failed_requests=["500: https://example.com/api/data"])
    res_failed = evaluator_failed.evaluate_condition(cond)
    assert not res_failed["passed"]
    assert res_failed["actual_value"] == 1


def test_auth_state(monkeypatch):
    page = MockPage(url="https://example.com/dashboard")
    monkeypatch.setattr(
        "qa_agent.logic.workflow_execution_engine.classify_authentication_state",
        lambda url, pg: ("unauthenticated", 0.9, ["login button present"]),
    )
    evaluator = StepConditionEvaluator(page)
    cond = StepCondition(condition_type="auth_state", expected_value="unauthenticated")
    res = evaluator.evaluate_condition(cond)
    assert res["passed"]
    assert res["actual_value"] == "unauthenticated"

