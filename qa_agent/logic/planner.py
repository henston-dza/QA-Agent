from __future__ import annotations

from qa_agent.core.models import RunRequest, TestCase
from qa_agent.logic.reasoning import configured_reasoner


def _workflow_steps(workflow: str, request: RunRequest) -> list[str]:
    details = [workflow.strip()] if workflow.strip() else []
    if request.description.strip():
        details.append(request.description.strip())
    normalized = " ".join(details).strip()
    return [
        f"Locate and exercise the {normalized or 'requested workflow'} flow",
        f"Verify the visible controls and navigation for {normalized or 'the workflow'}",
        "Perform only non-mutating checks unless mutation is authorized",
    ]


def _workflow_expected(workflow: str) -> str:
    workflow_text = workflow.strip() or "the requested workflow"
    return f"{workflow_text} is reachable, observable, and follows the stated business flow."


def _rule_steps(rule: str) -> list[str]:
    rule_text = rule.strip() or "the requested business rule"
    return [
        f"Locate the feature related to {rule_text}",
        f"Verify the user-visible enforcement of {rule_text}",
        "Record whether the application blocks or warns as expected",
    ]


def _rule_expected(rule: str) -> str:
    rule_text = rule.strip() or "the requested business rule"
    return f"{rule_text} is enforced and observable to the user."


def create_test_plan(request: RunRequest) -> list[TestCase]:
    tests = [
        TestCase("AUTH-001", "Validate login experience", "functional", "high", ["Open the application", "Inspect sign-in controls"], "Login controls are present and usable."),
        TestCase("NAV-001", "Discover and validate navigation", "functional", "high", ["Open each discovered same-origin page", "Record response and title"], "Navigation pages load without client or server errors."),
        TestCase("A11Y-001", "Audit baseline accessibility", "accessibility", "medium", ["Inspect semantic elements and interactive controls"], "Images, inputs, document language, and page landmarks meet baseline requirements."),
        TestCase("PERF-001", "Measure browser performance", "performance", "medium", ["Load each discovered page", "Collect browser timing metrics"], "Core pages meet configured performance expectations."),
        TestCase("VIS-001", "Capture visual evidence", "visual", "medium", ["Capture each discovered page"], "Pages render without obvious browser-level failures."),
    ]
    for index, workflow in enumerate(request.expected_workflows, start=1):
        tests.append(TestCase(
            f"FLOW-{index:03}",
            f"Validate workflow: {workflow}",
            "workflow",
            "high",
            _workflow_steps(workflow, request),
            _workflow_expected(workflow),
            destructive=not request.allow_mutations,
        ))
    for index, rule in enumerate(request.business_rules, start=1):
        tests.append(TestCase(
            f"RULE-{index:03}",
            f"Verify business rule: {rule}",
            "business-rule",
            "high",
            _rule_steps(rule),
            _rule_expected(rule),
            destructive=not request.allow_mutations,
        ))
    if request.security_authorized:
        tests.append(TestCase("SEC-001", "Check security response headers", "security", "medium", ["Inspect HTTP response headers"], "Security headers are present where applicable."))
    return configured_reasoner(request).plan(request, tests)


# Alias so agent.py works with either name
def generate_test_cases(pages, request: RunRequest) -> list[TestCase]:
    """Alias for create_test_plan; pages argument is accepted but not used."""
    return create_test_plan(request)
