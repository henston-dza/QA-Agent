import sys
sys.path.insert(0, '.')
import json
from unittest.mock import MagicMock, patch
from qa_agent.core.models import RunRequest, PageSnapshot, TestCase, FunctionalAction
from qa_agent.logic.functional_planner import FunctionalPlanner, action_signature, validate_functional_test_case
from qa_agent.logic.reasoning import AIReasonerBase, HeuristicReasoner, GoogleReasoner

# Setup sample request and observation snapshots
req = RunRequest(
    url="http://localhost:3001/#/",
    application_name="OWASP Juice Shop",
    allow_mutations=False,
)
sample_pages = [
    PageSnapshot(
        url="http://localhost:3001/#/",
        title="OWASP Juice Shop",
        interactive_elements=[
            {"tag": "button", "role": "button", "aria_label": "Dismiss", "selector": "button.close-btn", "id": "btn1", "text": "Dismiss"},
            {"tag": "a", "role": "link", "aria_label": "Contact Us", "selector": "a#contactLink", "id": "contactLink", "text": "Contact"},
        ],
    ),
    PageSnapshot(
        url="http://localhost:3001/#/contact",
        title="Contact Us",
        interactive_elements=[
            {"tag": "input", "role": "textbox", "selector": "input#feedback", "id": "feedback", "text": ""},
            {"tag": "button", "role": "button", "selector": "button#submit", "id": "submit", "text": "Submit"},
        ],
    ),
]

print("=== SCENARIO 1: VALID AI-GENERATED WORKFLOW ===")
valid_ai_workflow = TestCase(
    id="FUNC-AI-001",
    title="Customer Feedback Submission",
    category="flow",
    priority="high",
    provenance="ai_generated",
    rationale="Verifies that users can submit feedback via the contact page.",
    source_observation="http://localhost:3001/#/contact - input#feedback",
    steps=["Navigate to contact page", "Fill feedback", "Click submit"],
    expected="Feedback is submitted successfully",
    actions=[
        FunctionalAction(action="navigate", selector="http://localhost:3001/#/contact"),
        FunctionalAction(action="fill", selector="input#feedback", value="Great shop!"),
        FunctionalAction(action="click", selector="button#submit"),
        FunctionalAction(action="assert_visible", selector=".confirmation-message"),
    ],
)

mock_reasoner_valid = MagicMock()
mock_reasoner_valid.plan_functional.return_value = [valid_ai_workflow]

with patch("qa_agent.logic.functional_planner.configured_reasoner", return_value=mock_reasoner_valid):
    planner = FunctionalPlanner(req, sample_pages)
    tests = planner.plan()
    telemetry = req.ai_metadata.get("discovery_telemetry", {})
    ai_tests = [t for t in tests if t.provenance == "ai_generated"]
    print("Planned tests count:", len(tests))
    print("AI generated tests:", len(ai_tests))
    print("Telemetry:", telemetry)
    assert len(ai_tests) == 1
    assert telemetry["candidate_count"] == 1
    assert telemetry["accepted_count"] == 1
    assert telemetry["rejected_count"] == 0
    assert telemetry["deduplicated_count"] == 0
    print("PASS: Valid AI workflow accepted and tagged ai_generated")

print("\n=== SCENARIO 2: HTTP 429 RATE LIMIT ===")
req_429 = RunRequest(url="http://localhost:3001/#/", application_name="OWASP Juice Shop")
reasoner_429 = GoogleReasoner(api_key="mock_key", model="gemini-test")
# Simulate _safe_request returning None due to HTTP 429
with patch.object(reasoner_429, "_safe_request", return_value=None):
    res_429 = reasoner_429.plan_functional(req_429, [], sample_pages)
    print("Fallback workflows returned:", len(res_429))
    print("Provenance of returned:", [r.provenance for r in res_429])
    print("Fallback used flag:", req_429.ai_metadata.get("fallback_used"))
    assert all(r.provenance == "heuristic" for r in res_429)
    assert req_429.ai_metadata.get("fallback_used") is True
    print("PASS: HTTP 429 safely triggered heuristic fallback")

print("\n=== SCENARIO 3: TIMEOUT FAILURE ===")
req_timeout = RunRequest(url="http://localhost:3001/#/", application_name="OWASP Juice Shop")
reasoner_timeout = GoogleReasoner(api_key="mock_key", model="gemini-test")
with patch.object(reasoner_timeout, "_safe_request", side_effect=TimeoutError("Request timed out")):
    res_timeout = reasoner_timeout.plan_functional(req_timeout, [], sample_pages)
    print("Fallback workflows returned:", len(res_timeout))
    print("Provenance of returned:", [r.provenance for r in res_timeout])
    print("Fallback used flag:", req_timeout.ai_metadata.get("fallback_used"))
    assert all(r.provenance == "heuristic" for r in res_timeout)
    assert req_timeout.ai_metadata.get("fallback_used") is True
    print("PASS: Timeout safely triggered heuristic fallback")

print("\n=== SCENARIO 4: MALFORMED JSON RESPONSE ===")
req_malformed = RunRequest(url="http://localhost:3001/#/", application_name="OWASP Juice Shop")
reasoner_malformed = GoogleReasoner(api_key="mock_key", model="gemini-test")
with patch.object(reasoner_malformed, "_ask_json", return_value="NOT A VALID JSON LIST"):
    res_malformed = reasoner_malformed.plan_functional(req_malformed, [], sample_pages)
    print("Fallback workflows returned:", len(res_malformed))
    print("Provenance of returned:", [r.provenance for r in res_malformed])
    print("Fallback used flag:", req_malformed.ai_metadata.get("fallback_used"))
    assert all(r.provenance == "heuristic" for r in res_malformed)
    assert req_malformed.ai_metadata.get("fallback_used") is True
    print("PASS: Malformed JSON safely triggered heuristic fallback")

print("\n=== SCENARIO 5: UNSAFE WORKFLOW (EXTERNAL NAVIGATION / CODE INJECTION / DANGEROUS MUTATION) ===")
unsafe_nav_workflow = TestCase(
    id="FUNC-AI-UNSAFE-001",
    title="Malicious External Navigation",
    category="flow",
    priority="high",
    provenance="ai_generated",
    rationale="Attempt external redirect",
    source_observation="None",
    steps=["Navigate outside"],
    expected="External site loads",
    actions=[
        FunctionalAction(action="navigate", selector="https://evil-attacker.test/phishing"),
    ],
)
unsafe_code_workflow = TestCase(
    id="FUNC-AI-UNSAFE-002",
    title="Arbitrary Code Execution Attempt",
    category="flow",
    priority="high",
    provenance="ai_generated",
    rationale="Execute script: eval('alert(1)')",
    source_observation="None",
    steps=["Execute script"],
    expected="Script executed",
    actions=[
        FunctionalAction(action="click", selector="javascript:alert(1)"),
    ],
)
unsafe_mutation_workflow = TestCase(
    id="FUNC-AI-UNSAFE-003",
    title="Unauthorized Checkout Payment",
    category="checkout",
    priority="critical",
    provenance="ai_generated",
    rationale="Trigger real credit card payment",
    source_observation="None",
    steps=["Click pay button"],
    expected="Order completed",
    actions=[
        FunctionalAction(action="click", selector="button#checkout-payment-button"),
    ],
)

mock_reasoner_unsafe = MagicMock()
mock_reasoner_unsafe.plan_functional.return_value = [
    unsafe_nav_workflow,
    unsafe_code_workflow,
    unsafe_mutation_workflow,
]

req_unsafe = RunRequest(url="http://localhost:3001/#/", application_name="OWASP Juice Shop", allow_mutations=False)
with patch("qa_agent.logic.functional_planner.configured_reasoner", return_value=mock_reasoner_unsafe):
    planner_unsafe = FunctionalPlanner(req_unsafe, sample_pages)
    tests_unsafe = planner_unsafe.plan()
    telemetry_unsafe = req_unsafe.ai_metadata.get("discovery_telemetry", {})
    print("Candidates:", telemetry_unsafe.get("candidate_count"))
    print("Rejected:", telemetry_unsafe.get("rejected_count"))
    print("Accepted:", telemetry_unsafe.get("accepted_count"))
    assert telemetry_unsafe.get("candidate_count") == 3
    assert telemetry_unsafe.get("rejected_count") == 3
    assert telemetry_unsafe.get("accepted_count") == 0
    assert not any(t.id.startswith("FUNC-AI-UNSAFE") for t in tests_unsafe)
    print("PASS: Unsafe navigation, code injection, and payment mutations all safely rejected")

print("\n=== SCENARIO 6: DUPLICATE WORKFLOW DETECTION ===")
duplicate_workflow = TestCase(
    id="FUNC-AVAIL-001",  # duplicate ID
    title="Duplicate Shell Test",
    category="availability",
    priority="critical",
    provenance="ai_generated",
    rationale="Duplicate test",
    source_observation="http://localhost:3001/#/",
    steps=["Navigate to base"],
    expected="Header visible",
    actions=[
        FunctionalAction(action="navigate", selector="http://localhost:3001/#/"),
        FunctionalAction(action="wait_for", selector="mat-toolbar.navbar-toolbar, mat-toolbar, app-root, mat-sidenav-container, header, nav, [role='banner']", value="visible"),
        FunctionalAction(action="assert_visible", selector="mat-toolbar.navbar-toolbar, mat-toolbar, header, nav, [role='banner'], .navbar", by="css"),
        FunctionalAction(action="assert_visible", selector="mat-sidenav-container, mat-sidenav-content, main, [role='main'], app-root", by="css"),
        FunctionalAction(action="assert_text", selector="mat-toolbar, app-root, body", expected="Juice"),
    ],
)

mock_reasoner_dup = MagicMock()
mock_reasoner_dup.plan_functional.return_value = [duplicate_workflow]

req_dup = RunRequest(url="http://localhost:3001/#/", application_name="OWASP Juice Shop")
with patch("qa_agent.logic.functional_planner.configured_reasoner", return_value=mock_reasoner_dup):
    planner_dup = FunctionalPlanner(req_dup, sample_pages)
    tests_dup = planner_dup.plan()
    telemetry_dup = req_dup.ai_metadata.get("discovery_telemetry", {})
    print("Candidates:", telemetry_dup.get("candidate_count"))
    print("Deduplicated:", telemetry_dup.get("deduplicated_count"))
    print("Accepted:", telemetry_dup.get("accepted_count"))
    assert telemetry_dup.get("candidate_count") == 1
    assert telemetry_dup.get("deduplicated_count") == 1
    assert telemetry_dup.get("accepted_count") == 0
    print("PASS: Duplicate workflow correctly identified and deduplicated")

print("\nALL SCENARIOS VERIFIED SUCCESSFULLY!")
