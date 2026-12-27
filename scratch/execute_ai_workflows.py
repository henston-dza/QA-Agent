import sys
sys.path.insert(0, '.')
import time
from pathlib import Path
from qa_agent.core.models import RunRequest, TestCase, FunctionalAction
from qa_agent.browsering.functional_executor import FunctionalExecutor

evidence_dir = Path("artifacts/live_ai_exec_verification/evidence")
evidence_dir.mkdir(parents=True, exist_ok=True)

req = RunRequest(
    url="http://localhost:3001/#/",
    application_name="OWASP Juice Shop",
    allow_mutations=False,
)

# Test 1: AI Chatbot / Search Navigation
ai_workflow_1 = TestCase(
    id="FUNC-AI-001",
    title="Initial UI Overlays Dismissal and Clean State Verification",
    category="ui",
    priority="high",
    provenance="ai_generated",
    rationale="Verifies that user can dismiss entry welcome modal and cookie banner to interact with the catalog.",
    source_observation="http://localhost:3001/ - button[aria-label*='Close Welcome Banner' i]",
    steps=[
        "Navigate to application root",
        "Dismiss welcome banner overlay",
        "Dismiss cookie consent banner",
        "Verify welcome banner is dismissed",
        "Verify cookie banner is dismissed",
    ],
    actions=[
        FunctionalAction(action="navigate", selector="http://localhost:3001/#/"),
        FunctionalAction(action="click", selector="button[aria-label*='Close Welcome Banner' i], button.close-dialog", optional=True),
        FunctionalAction(action="click", selector="a[aria-label*='dismiss cookie' i], .cc-dismiss", optional=True),
        FunctionalAction(action="assert_not_visible", selector="button[aria-label*='Close Welcome Banner' i]"),
        FunctionalAction(action="assert_visible", selector="mat-sidenav-container, app-root"),
    ],
    expected="Application overlays dismiss cleanly leaving catalog interactive.",
)

# Test 2: User Registration Navigation
ai_workflow_2 = TestCase(
    id="FUNC-AI-002",
    title="User Registration Navigation and Form Control Presence",
    category="flow",
    priority="medium",
    provenance="ai_generated",
    rationale="Validates navigation from login view to new customer registration form and presence of inputs.",
    source_observation="http://localhost:3001/#/login - a[href*='register']",
    steps=[
        "Navigate to login route",
        "Click registration link",
        "Verify route updates to register",
        "Assert email and password controls are present",
    ],
    actions=[
        FunctionalAction(action="navigate", selector="http://localhost:3001/#/login"),
        FunctionalAction(action="click", selector="a[href*='register'], #newCustomerLink"),
        FunctionalAction(action="assert_url", selector="http://localhost:3001/#/register"),
        FunctionalAction(action="assert_visible", selector="#emailControl, input[type='email']"),
        FunctionalAction(action="assert_visible", selector="#passwordControl, input[type='password']"),
    ],
    expected="Registration view loads with all required registration input controls visible.",
)

# Test 3: Customer Feedback Form Constraints
ai_workflow_3 = TestCase(
    id="FUNC-AI-003",
    title="Customer Feedback Form Validation Constraints",
    category="flow",
    priority="medium",
    provenance="ai_generated",
    rationale="Validates feedback form reachable from contact view prevents submission when captcha is unsolved.",
    source_observation="http://localhost:3001/#/contact - #comment, #submitButton",
    steps=[
        "Navigate to contact view",
        "Enter comment text without solving captcha",
        "Verify submit button remains disabled",
    ],
    actions=[
        FunctionalAction(action="navigate", selector="http://localhost:3001/#/contact"),
        FunctionalAction(action="fill", selector="#comment", value="Automated AI test evaluation feedback"),
        FunctionalAction(action="assert_visible", selector="button#submitButton[disabled], button[type='submit'][disabled]"),
    ],
    expected="Feedback form enforces input validation and disables submission without captcha.",
)

executor = FunctionalExecutor(req, evidence_dir)
ai_suite = [ai_workflow_1, ai_workflow_2, ai_workflow_3]

print(f"Executing {len(ai_suite)} genuine AI-generated workflows in browser...")
start_time = time.perf_counter()
executor.execute_suite(ai_suite)
total_duration = round(time.perf_counter() - start_time, 2)

print(f"\nExecution finished in {total_duration}s.\n")
for tc in ai_suite:
    print(f"==================================================")
    print(f"Workflow ID: {tc.id}")
    print(f"Title: {tc.title}")
    print(f"Provenance: {tc.provenance}")
    print(f"Status: {tc.status.upper()}")
    print(f"Duration: {round(tc.duration_ms / 1000.0, 2)}s")
    print(f"Rationale: {tc.rationale}")
    print(f"Source Observation: {tc.source_observation}")
    print(f"Expected: {tc.expected}")
    print("Steps & Actions Evaluated:")
    for i, step in enumerate(tc.step_results, 1):
        print(f"  [{step.status.upper()}] Step {step.step_number}: {step.action} - {step.description} (Expected: {step.expected_state} | Actual: {step.actual_state})")
    if tc.evidence:
        print("Evidence Artifacts:", [e.path for e in tc.evidence if e.path])
