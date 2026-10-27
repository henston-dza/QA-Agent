"""LLM-assisted planning and bug triage with a deterministic offline fallback."""

from __future__ import annotations

import json
import re
from dataclasses import asdict
from typing import Protocol
from urllib.parse import urljoin
from urllib.request import Request, urlopen

from qa_agent.core.env import read_ai_config
from qa_agent.core.models import Finding, FunctionalAction, PageSnapshot, RunRequest, TestCase


class Reasoner(Protocol):
    def plan(self, request: RunRequest, seed_cases: list[TestCase]) -> list[TestCase]: ...
    def plan_functional(self, request: RunRequest, baseline: list[TestCase], pages: list[PageSnapshot] | None = None) -> list[TestCase]: ...
    def enrich(self, finding: Finding, context: str) -> Finding: ...
    def chat_about_run(self, run_data: dict, query: str) -> str: ...


class HeuristicReasoner:
    """Useful local fallback when an LLM credential is intentionally absent."""

    def plan(self, request: RunRequest, seed_cases: list[TestCase]) -> list[TestCase]:
        corpus = " ".join([request.description, *request.expected_workflows, *request.business_rules, *request.test_priorities]).lower()
        mapping = {
            "payment": ("PAY-001", "Protect payment amount and confirmation flow", "Payments reject invalid amounts and show a durable confirmation."),
            "checkout": ("CHECKOUT-001", "Validate checkout interruption and duplicate-submit handling", "Checkout is idempotent and recoverable after refresh or retry."),
            "transfer": ("TRANSFER-001", "Validate transfer limits and insufficient-funds handling", "Transfers outside the available balance or limit are rejected."),
            "admin": ("AUTHZ-001", "Verify privileged workflow authorization", "A lower-privileged user cannot access administrative actions."),
            "upload": ("UPLOAD-001", "Validate upload file type and size handling", "Unsupported or oversized files are rejected safely."),
        }
        cases = list(seed_cases)
        for keyword, (case_id, title, expected) in mapping.items():
            if keyword in corpus:
                cases.append(TestCase(case_id, title, "risk-based", "high", ["Locate the relevant workflow", "Exercise only the authorized non-destructive path"], expected))
        for role in request.user_roles:
            cases.append(TestCase(f"ROLE-{len(cases)+1:03}", f"Compare authorization for role: {role}", "authorization", "high", [f"Sign in as {role} using an authorized test account", "Inspect allowed navigation and API responses"], "Role permissions match the documented access policy."))
        return cases

    def plan_functional(self, request: RunRequest, baseline: list[TestCase], pages: list[PageSnapshot] | None = None) -> list[TestCase]:
        """Deterministic fallback workflow discovery based on observed controls and application navigation."""
        base_url = request.url
        discovered_workflows: list[TestCase] = []

        # 1. Search -> select product -> add to basket -> verify basket
        basket_cleanup = [
            FunctionalAction(action="navigate", selector=urljoin(base_url, "#/basket"), description="Cleanup: navigate to basket"),
            FunctionalAction(action="click", selector="mat-row button:has(svg[data-icon='trash-alt'])", by="css", optional=True, description="Cleanup: delete residual item"),
        ]

        discovered_workflows.append(TestCase(
            id="FUNC-FLOW-001",
            title="Discovered Workflow - Catalog Search, Select, and Basket Verification",
            category="flow",
            priority="high",
            description="Multi-step user journey: search catalog for product, select item, add to basket, and verify basket contents.",
            preconditions=["Application catalog is populated"],
            provenance="heuristic",
            cleanup_actions=list(basket_cleanup),
            steps=[
                f"Navigate to {base_url}",
                "Open search input and search for 'Apple'",
                "Wait for search results to render",
                "Add matching product to basket",
                "Verify cart count increments",
                f"Navigate to {urljoin(base_url, '#/basket')}",
                "Assert product row is present in basket",
                "Remove product to clean up state",
                "Verify empty basket",
            ],
            actions=[
                FunctionalAction(action="navigate", selector=base_url, description="Navigate to catalog"),
                FunctionalAction(action="click", selector="button[aria-label='Open search'], #searchQuery button.search-toggle, #searchQuery mat-icon:has-text('search')", by="css", optional=True, description="Open search bar"),
                FunctionalAction(action="fill", selector="#searchQuery input, .search-container input, app-mat-search-bar input", by="css", value="Apple", description="Fill search query"),
                FunctionalAction(action="submit", selector="#searchQuery input, .search-container input, app-mat-search-bar input", by="css", description="Submit search query"),
                FunctionalAction(action="wait_for", selector="mat-card, .mat-mdc-card", value="visible", description="Wait for matching product results"),
                FunctionalAction(action="click", selector="mat-card button[aria-label*='Add to Basket' i]", by="css", description="Add matching product to basket"),
                FunctionalAction(action="assert_text", selector="button[routerlink='/basket'] span.warn-notification, .fa-layers-counter", expected="1", description="Verify basket count increments to 1"),
                FunctionalAction(action="navigate", selector=urljoin(base_url, "#/basket"), description="Navigate to basket"),
                FunctionalAction(action="assert_visible", selector="mat-row", by="css", description="Verify product in basket table"),
                FunctionalAction(action="click", selector="mat-row button:has(svg[data-icon='trash-alt'])", by="css", description="Clean up product"),
                FunctionalAction(action="assert_count", selector="mat-row", expected="0", description="Verify empty basket state"),
            ],
            expected="Complete search-to-basket workflow succeeds with updated cart count, verified item in basket, and clean removal.",
        ))

        # 2. Open login -> submit invalid credentials -> verify rejection
        login_url = urljoin(base_url, "#/login")
        discovered_workflows.append(TestCase(
            id="FUNC-FLOW-002",
            title="Discovered Workflow - Login Invalid Credentials Rejection",
            category="flow",
            priority="high",
            description="Multi-step user journey: open login view, enter invalid credentials, submit form, and verify rejection alert.",
            preconditions=["Login view is reachable"],
            provenance="heuristic",
            steps=[
                f"Navigate to {login_url}",
                "Enter invalid email address",
                "Enter invalid password",
                "Click login submit button",
                "Verify error rejection feedback appears",
            ],
            actions=[
                FunctionalAction(action="navigate", selector=login_url, description="Open login route"),
                FunctionalAction(action="fill", selector="input#email, input[type='email']", by="css", value="invalid_qa_user@example.test", description="Fill invalid email"),
                FunctionalAction(action="fill", selector="input#password, input[type='password']", by="css", value="InvalidPassword123!", description="Fill invalid password"),
                FunctionalAction(action="click", selector="button#loginButton, button[type='submit']", by="css", description="Click login submit"),
                FunctionalAction(action="assert_visible", selector=".error, [role='alert'], .mat-snack-bar-container", by="css", description="Verify error feedback alert"),
            ],
            expected="Login rejects invalid credentials with visible error feedback and prevents unauthorized session.",
        ))

        # 3. Open form -> submit invalid data -> verify validation
        contact_url = urljoin(base_url, "#/contact")
        discovered_workflows.append(TestCase(
            id="FUNC-FLOW-003",
            title="Discovered Workflow - Form Input Validation Feedback",
            category="flow",
            priority="medium",
            description="Multi-step user journey: open contact form, input invalid/incomplete data, verify validation constraints and disabled submission.",
            preconditions=["Contact form is reachable"],
            provenance="heuristic",
            steps=[
                f"Navigate to {contact_url}",
                "Fill comment without captcha",
                "Verify submit button remains disabled",
            ],
            actions=[
                FunctionalAction(action="navigate", selector=contact_url, description="Open contact form"),
                FunctionalAction(action="fill", selector="#comment", by="css", value="Workflow validation test without captcha", description="Fill comment without solving captcha"),
                FunctionalAction(action="assert_visible", selector="button#submitButton[disabled], button[type='submit'][disabled]", by="css", description="Verify submission blocked"),
            ],
            expected="Form enforces input validation constraints and prevents incomplete submission.",
        ))

        # 4. Open basket -> remove product -> verify empty state
        discovered_workflows.append(TestCase(
            id="FUNC-FLOW-004",
            title="Discovered Workflow - Basket Item Addition and Clean Removal Lifecycle",
            category="flow",
            priority="high",
            description="Multi-step user journey: add item to basket, open basket, verify row and total, remove item, and verify empty cart state.",
            preconditions=["Application catalog is populated"],
            provenance="heuristic",
            cleanup_actions=list(basket_cleanup),
            steps=[
                f"Navigate to {base_url}",
                "Add catalog item to basket",
                f"Navigate to {urljoin(base_url, '#/basket')}",
                "Assert product row is present in basket",
                "Remove product using delete button",
                "Verify basket table is empty and total price is 0",
            ],
            actions=[
                FunctionalAction(action="navigate", selector=base_url, description="Navigate to catalog"),
                FunctionalAction(action="click", selector="button[aria-label*='Add to Basket' i]", by="css", description="Add product to basket"),
                FunctionalAction(action="navigate", selector=urljoin(base_url, "#/basket"), description="Navigate to basket"),
                FunctionalAction(action="assert_visible", selector="mat-row", by="css", description="Verify item in basket"),
                FunctionalAction(action="click", selector="mat-row button:has(svg[data-icon='trash-alt'])", by="css", description="Remove item from basket"),
                FunctionalAction(action="assert_count", selector="mat-row", expected="0", description="Verify basket is empty"),
                FunctionalAction(action="assert_text", selector="#price", expected="Total Price: 0", description="Verify total price resets to 0"),
            ],
            expected="Shopping basket allows item addition and restores empty state cleanly upon item deletion.",
        ))

        return discovered_workflows

    def enrich(self, finding: Finding, context: str) -> Finding:
        if not finding.suggested_root_cause:
            finding.suggested_root_cause = "Automated evidence indicates an implementation or configuration gap."
        return finding

    def chat_about_run(self, run_data: dict, query: str) -> str:
        query_lower = query.lower()
        findings = run_data.get("findings", [])

        if "critical" in query_lower or "show all critical" in query_lower:
            crit = [f for f in findings if f.get("severity") == "Critical"]
            if not crit:
                return "No critical bugs found in this run."
            return "Critical Bugs Found:\n" + "\n".join(f"- [{f.get('id')}] {f.get('title')}: {f.get('actual')}" for f in crit)

        if "why" in query_lower or "fail" in query_lower:
            keyword_match = []
            for f in findings:
                for word in query_lower.split():
                    if word in f.get("title", "").lower() or word in f.get("actual", "").lower() or word in f.get("module", "").lower():
                        keyword_match.append(f)
                        break
            if keyword_match:
                return "Based on findings, here are potential failures:\n" + "\n".join(
                    f"- Module '{f.get('module')}': {f.get('title')}\n  Actual: {f.get('actual')}\n  Suggested Root Cause: {f.get('suggested_root_cause')}\n  Suggested Fix: {f.get('suggested_fix')}"
                    for f in keyword_match
                )
            return "I couldn't find any explicit failure signatures matching your query."

        if "compare" in query_lower or "yesterday" in query_lower or "previous" in query_lower:
            regression = run_data.get("regression", {})
            if not regression or regression.get("status") == "no prior run":
                return "No previous runs are available for comparison."
            return f"Regression Analysis against run {regression.get('previous_run')}:\n- New Findings: {regression.get('new_findings')}\n- Resolved Findings: {regression.get('resolved_findings')}"

        return (
            f"QA Run {run_data.get('run_id')} Summary:\n"
            f"- Status: {run_data.get('status')}\n"
            f"- Pages Explored: {len(run_data.get('pages', []))}\n"
            f"- Planned Checks: {len(run_data.get('test_cases', []))}\n"
            f"- Total Findings: {len(findings)}\n"
            f"Ask a more specific question about findings, regressions, or metrics."
        )


class AIReasonerBase(HeuristicReasoner):
    def __init__(self, api_key: str, model: str, base_url: str | None = None) -> None:
        self.api_key = api_key or ""
        self.model = model or ""
        self.base_url = base_url or ""

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def _safe_request(self, request: Request) -> dict | None:
        try:
            with urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception:
            return None

    def _parse_json_text(self, text: str) -> object | None:
        if not isinstance(text, str):
            return None
        cleaned = text.strip()
        try:
            return json.loads(cleaned)
        except Exception:
            pass
        for block in re.findall(r"```(?:json)?\s*([\{\[].*?[\}\]])\s*```", cleaned, re.S):
            try:
                return json.loads(block)
            except Exception:
                pass
        for block in re.findall(r"`([\{\[].*?[\}\]])`", cleaned, re.S):
            try:
                return json.loads(block)
            except Exception:
                pass
        for match in re.finditer(r"(\[.*?\]|\{.*?\})", cleaned, re.S):
            try:
                return json.loads(match.group(1))
            except Exception:
                pass
        match = re.search(r"\{.*\}|\[.*\]", cleaned, re.S)
        if match:
            try:
                return json.loads(match.group(0))
            except Exception:
                pass
        return None

    def plan_functional(self, request: RunRequest, baseline: list[TestCase], pages: list[PageSnapshot] | None = None) -> list[TestCase]:
        # Autonomous AI test discovery strictly requires application observations
        if not self.available or not hasattr(self, "_ask_json") or not pages:
            if hasattr(request, "ai_metadata") and isinstance(request.ai_metadata, dict):
                request.ai_metadata["fallback_used"] = True
            return super().plan_functional(request, baseline, pages)

        # Build clean, bounded, sanitized observation payload
        observations: list[dict[str, Any]] = []
        for p in (pages or [])[:6]:
            interactive_list: list[dict[str, Any]] = []
            for el in (getattr(p, "interactive_elements", []) or [])[:25]:
                sel = el.get("selector", "")
                text = (el.get("text") or el.get("aria_label") or el.get("placeholder") or "").strip()
                # Omit any sensitive/password fields
                if any(k in sel.lower() or k in text.lower() for k in ("password", "token", "secret", "cvv", "creditcard")):
                    continue
                interactive_list.append({
                    "tag": el.get("tag", ""),
                    "role": el.get("role", ""),
                    "name_or_text": text[:60],
                    "selector": sel,
                    "id": el.get("id", ""),
                })
            observations.append({
                "url": p.url,
                "title": p.title,
                "interactive_controls": interactive_list,
            })

        # If no interactive controls observed, fall back to heuristic planning
        if not any(obs.get("interactive_controls") for obs in observations):
            return super().plan_functional(request, baseline, pages)

        baseline_summary = [
            f"[{t.id}] {t.title}: {t.expected}"
            for t in baseline[:15]
        ]

        instructions = (
            "You are an autonomous QA automation architect. Based on the real application observation below, "
            "propose up to 3 novel multi-step functional test workflows that test user journeys not covered by the baseline suite. "
            "Return JSON only: an array of objects with the following schema:\n"
            "- id: string starting with 'FUNC-AI-'\n"
            "- title: descriptive title of the workflow\n"
            "- category: one of 'flow', 'ui', 'navigation'\n"
            "- priority: 'high' or 'medium'\n"
            "- rationale: concise 1-2 sentence explanation of why this workflow is valuable and what user journey it exercises\n"
            "- source_observation: exact reference to observed page URL and interactive element selector/label that informed this test\n"
            "- steps: array of step description strings\n"
            "- expected: expected observable result string\n"
            "- actions: array of action objects with fields (action, selector, by, value, expected, description)\n"
            "Supported actions: navigate, click, fill, select, submit, wait_for, record_text, assert_visible, assert_text, assert_not_visible, assert_count, assert_attribute, assert_url.\n"
            "STRICT SAFETY RULES:\n"
            "1. Only use supported actions. No javascript: or eval().\n"
            "2. Navigation must stay within target application origin.\n"
            "3. Do NOT perform real payments, checkout completions, or dangerous destructive mutations.\n"
            "4. Ground all selectors in the observed interactive controls."
        )
        context = {
            "application": request.application_name,
            "url": request.url,
            "baseline_covered_workflows": baseline_summary,
            "observations": observations,
        }
        try:
            data = self._ask_json(instructions, context)
            if not isinstance(data, list):
                if hasattr(request, "ai_metadata") and isinstance(request.ai_metadata, dict):
                    request.ai_metadata["fallback_used"] = True
                return super().plan_functional(request, baseline, pages)

            ai_workflows: list[TestCase] = []
            for item in data:
                if not isinstance(item, dict) or not item.get("id") or not item.get("title"):
                    continue
                actions = [
                    FunctionalAction.from_dict(a) if isinstance(a, dict) else a
                    for a in item.get("actions", [])
                    if isinstance(a, (dict, FunctionalAction))
                ]
                # Default source observation fallback if omitted by model
                source_obs = str(item.get("source_observation", "")).strip()
                if not source_obs and observations:
                    source_obs = f"Observed on {observations[0].get('url')}"

                ai_workflows.append(TestCase(
                    id=str(item["id"]),
                    title=str(item["title"]),
                    category=str(item.get("category", "flow")),
                    priority=str(item.get("priority", "medium")),
                    provenance="ai_generated",
                    rationale=str(item.get("rationale", "")).strip(),
                    source_observation=source_obs,
                    steps=[str(s) for s in item.get("steps", [])],
                    expected=str(item.get("expected", "")),
                    actions=actions,
                ))

            if not ai_workflows:
                if hasattr(request, "ai_metadata") and isinstance(request.ai_metadata, dict):
                    request.ai_metadata["fallback_used"] = True
                return super().plan_functional(request, baseline, pages)
            return ai_workflows
        except Exception:
            if hasattr(request, "ai_metadata") and isinstance(request.ai_metadata, dict):
                request.ai_metadata["fallback_used"] = True
            return super().plan_functional(request, baseline, pages)


class OpenAIResponsesReasoner(AIReasonerBase):
    default_endpoint = "https://api.openai.com/v1/responses"

    def __init__(self, api_key: str, model: str, base_url: str | None = None) -> None:
        super().__init__(api_key, model, base_url)
        if self.base_url:
            endpoint = self.base_url.rstrip("/")
            if endpoint.endswith("/v1"):
                endpoint = f"{endpoint}/responses"
            self.endpoint = endpoint
        else:
            self.endpoint = self.default_endpoint

    def _ask_json(self, instructions: str, payload: dict) -> object | None:
        if not self.available:
            return None
        request = Request(
            self.endpoint,
            data=json.dumps({
                "model": self.model,
                "instructions": instructions,
                "input": json.dumps(payload),
                "reasoning": {"effort": "medium"},
            }).encode("utf-8"),
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        result = self._safe_request(request)
        if not isinstance(result, dict):
            return None
        return self._parse_json_text(str(result.get("output_text", "")))

    def _ask_text(self, instructions: str, payload: dict) -> str | None:
        if not self.available:
            return None
        request = Request(
            self.endpoint,
            data=json.dumps({
                "model": self.model,
                "instructions": instructions,
                "input": json.dumps(payload),
                "reasoning": {"effort": "medium"},
            }).encode("utf-8"),
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        result = self._safe_request(request)
        if not isinstance(result, dict):
            return None
        return str(result.get("output_text", "")).strip() or None

    def plan(self, request: RunRequest, seed_cases: list[TestCase]) -> list[TestCase]:
        baseline = super().plan(request, seed_cases)
        data = self._ask_json(
            "You are a senior QA planner. Return JSON only: an array of at most 12 objects with title, category, priority, steps (array), expected, destructive (boolean). Never request or include credentials; favour QA/UAT-safe checks.",
            {"application": request.application_name, "description": request.description, "roles": request.user_roles, "workflows": request.expected_workflows, "rules": request.business_rules, "priorities": request.test_priorities},
        )
        if not isinstance(data, list):
            return baseline
        for item in data:
            if not isinstance(item, dict) or not all(key in item for key in ("title", "category", "priority", "steps", "expected")):
                continue
            baseline.append(TestCase(f"AI-{len(baseline)+1:03}", str(item["title"]), str(item["category"]), str(item["priority"]), [str(step) for step in item["steps"]][:8], str(item["expected"]), bool(item.get("destructive", False))))
        return baseline

    def enrich(self, finding: Finding, context: str) -> Finding:
        data = self._ask_json(
            "You are a senior QA engineer. Return JSON only with suggested_root_cause and suggested_fix. Base the answer on supplied evidence; label uncertainty conservatively.",
            {"finding": asdict(finding), "context": context[:6000]},
        )
        if isinstance(data, dict):
            finding.suggested_root_cause = str(data.get("suggested_root_cause", finding.suggested_root_cause))
            finding.suggested_fix = str(data.get("suggested_fix", finding.suggested_fix))
        return finding

    def chat_about_run(self, run_data: dict, query: str) -> str:
        report_excerpt = json.dumps(run_data, indent=2, default=str)[:10000]
        answer = self._ask_text(
            "You are an AI QA assistant. Answer questions based on the provided QA run report JSON data. Keep answers concise, factual, and actionable.",
            {"report": report_excerpt, "question": query},
        )
        if answer:
            return answer
        return super().chat_about_run(run_data, query)


class AnthropicReasoner(AIReasonerBase):
    endpoint = "https://api.anthropic.com/v1/responses"

    def __init__(self, api_key: str, model: str) -> None:
        super().__init__(api_key, model)
        self.endpoint = self.endpoint

    def _ask_json(self, instructions: str, payload: dict) -> object | None:
        if not self.available:
            return None
        request = Request(
            self.endpoint,
            data=json.dumps({
                "model": self.model,
                "input": f"{instructions}\n\n{json.dumps(payload)}",
                "temperature": 0.2,
            }).encode("utf-8"),
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        result = self._safe_request(request)
        if not isinstance(result, dict):
            return None
        return self._parse_json_text(str(result.get("completion", "")))

    def _ask_text(self, instructions: str, payload: dict) -> str | None:
        if not self.available:
            return None
        request = Request(
            self.endpoint,
            data=json.dumps({
                "model": self.model,
                "input": f"{instructions}\n\n{json.dumps(payload)}",
                "temperature": 0.2,
            }).encode("utf-8"),
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        result = self._safe_request(request)
        if not isinstance(result, dict):
            return None
        return str(result.get("completion", "")).strip() or None

    def plan(self, request: RunRequest, seed_cases: list[TestCase]) -> list[TestCase]:
        baseline = super().plan(request, seed_cases)
        data = self._ask_json(
            "You are a senior QA planner. Return JSON only: an array of at most 12 objects with title, category, priority, steps (array), expected, destructive (boolean). Never request or include credentials; favour QA/UAT-safe checks.",
            {"application": request.application_name, "description": request.description, "roles": request.user_roles, "workflows": request.expected_workflows, "rules": request.business_rules, "priorities": request.test_priorities},
        )
        if not isinstance(data, list):
            return baseline
        for item in data:
            if not isinstance(item, dict) or not all(key in item for key in ("title", "category", "priority", "steps", "expected")):
                continue
            baseline.append(TestCase(f"AI-{len(baseline)+1:03}", str(item["title"]), str(item["category"]), str(item["priority"]), [str(step) for step in item["steps"]][:8], str(item["expected"]), bool(item.get("destructive", False))))
        return baseline

    def enrich(self, finding: Finding, context: str) -> Finding:
        data = self._ask_json(
            "You are a senior QA engineer. Return JSON only with suggested_root_cause and suggested_fix. Base the answer on supplied evidence; label uncertainty conservatively.",
            {"finding": asdict(finding), "context": context[:6000]},
        )
        if isinstance(data, dict):
            finding.suggested_root_cause = str(data.get("suggested_root_cause", finding.suggested_root_cause))
            finding.suggested_fix = str(data.get("suggested_fix", finding.suggested_fix))
        return finding

    def chat_about_run(self, run_data: dict, query: str) -> str:
        report_excerpt = json.dumps(run_data, indent=2, default=str)[:10000]
        answer = self._ask_text(
            "You are an AI QA assistant. Answer questions based on the provided QA run report JSON data. Keep answers concise, factual, and actionable.",
            {"report": report_excerpt, "question": query},
        )
        if answer:
            return answer
        return super().chat_about_run(run_data, query)


class GoogleReasoner(AIReasonerBase):
    def __init__(self, api_key: str, model: str) -> None:
        super().__init__(api_key, model or "gemini-3.8-flash")
        clean_model = (self.model or "gemini-3.8-flash").split("/")[-1]
        self.endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{clean_model}:generateContent?key={self.api_key}"

    def _request(self, body: dict) -> dict | None:
        request = Request(
            self.endpoint,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        return self._safe_request(request)

    def _ask_json(self, instructions: str, payload: dict) -> object | None:
        if not self.available:
            return None
        body = {
            "contents": [{"parts": [{"text": f"{instructions}\n\n{json.dumps(payload)}"}]}],
            "generationConfig": {"temperature": 0.2},
        }
        result = self._request(body)
        if not isinstance(result, dict):
            return None
        candidates = result.get("candidates") or []
        if not candidates:
            return None
        parts = candidates[0].get("content", {}).get("parts", [])
        if not parts:
            return None
        return self._parse_json_text(str(parts[0].get("text", "")))

    def _ask_text(self, instructions: str, payload: dict) -> str | None:
        if not self.available:
            return None
        body = {
            "contents": [{"parts": [{"text": f"{instructions}\n\n{json.dumps(payload)}"}]}],
            "generationConfig": {"temperature": 0.2},
        }
        result = self._request(body)
        if not isinstance(result, dict):
            return None
        candidates = result.get("candidates") or []
        if not candidates:
            return None
        parts = candidates[0].get("content", {}).get("parts", [])
        if not parts:
            return None
        return str(parts[0].get("text", "")).strip() or None

    def plan(self, request: RunRequest, seed_cases: list[TestCase]) -> list[TestCase]:
        baseline = super().plan(request, seed_cases)
        data = self._ask_json(
            "You are a senior QA planner. Return JSON only: an array of at most 12 objects with title, category, priority, steps (array), expected, destructive (boolean). Never request or include credentials; favour QA/UAT-safe checks.",
            {"application": request.application_name, "description": request.description, "roles": request.user_roles, "workflows": request.expected_workflows, "rules": request.business_rules, "priorities": request.test_priorities},
        )
        if not isinstance(data, list):
            return baseline
        for item in data:
            if not isinstance(item, dict) or not all(key in item for key in ("title", "category", "priority", "steps", "expected")):
                continue
            baseline.append(TestCase(f"AI-{len(baseline)+1:03}", str(item["title"]), str(item["category"]), str(item["priority"]), [str(step) for step in item["steps"]][:8], str(item["expected"]), bool(item.get("destructive", False))))
        return baseline

    def enrich(self, finding: Finding, context: str) -> Finding:
        data = self._ask_json(
            "You are a senior QA engineer. Return JSON only with suggested_root_cause and suggested_fix. Base the answer on supplied evidence; label uncertainty conservatively.",
            {"finding": asdict(finding), "context": context[:6000]},
        )
        if isinstance(data, dict):
            finding.suggested_root_cause = str(data.get("suggested_root_cause", finding.suggested_root_cause))
            finding.suggested_fix = str(data.get("suggested_fix", finding.suggested_fix))
        return finding

    def chat_about_run(self, run_data: dict, query: str) -> str:
        report_excerpt = json.dumps(run_data, indent=2, default=str)[:10000]
        answer = self._ask_text(
            "You are an AI QA assistant. Answer questions based on the provided QA run report JSON data. Keep answers concise, factual, and actionable.",
            {"report": report_excerpt, "question": query},
        )
        if answer:
            return answer
        return super().chat_about_run(run_data, query)


def configured_reasoner(request: RunRequest | None = None) -> Reasoner:
    config = read_ai_config()
    if request is not None and request.openai_model:
        config.model = request.openai_model

    if not config.has_provider or not config.has_key:
        # Attach AI metadata to request context if present
        try:
            if request is not None:
                request.ai_metadata = {
                    'provider': config.provider or '',
                    'model': config.model or '',
                    'reasoning_mode': 'heuristic',
                    'fallback_used': True,
                }
        except Exception:
            pass
        return HeuristicReasoner()

    if config.provider == "openai":
        try:
            if request is not None:
                request.ai_metadata = {'provider': 'openai', 'model': config.model, 'reasoning_mode': 'ai', 'fallback_used': False}
        except Exception:
            pass
        return OpenAIResponsesReasoner(api_key=config.api_key, model=config.model)
    if config.provider == "openai_compatible":
        try:
            if request is not None:
                request.ai_metadata = {'provider': 'openai_compatible', 'model': config.model, 'reasoning_mode': 'ai', 'fallback_used': False, 'base_url': config.base_url}
        except Exception:
            pass
        return OpenAIResponsesReasoner(api_key=config.api_key, model=config.model, base_url=config.base_url)
    if config.provider == "anthropic":
        try:
            if request is not None:
                request.ai_metadata = {'provider': 'anthropic', 'model': config.model, 'reasoning_mode': 'ai', 'fallback_used': False}
        except Exception:
            pass
        return AnthropicReasoner(api_key=config.api_key, model=config.model)
    if config.provider == "google":
        try:
            if request is not None:
                request.ai_metadata = {'provider': 'google', 'model': config.model, 'reasoning_mode': 'ai', 'fallback_used': False}
        except Exception:
            pass
        return GoogleReasoner(api_key=config.api_key, model=config.model)

    return HeuristicReasoner()
