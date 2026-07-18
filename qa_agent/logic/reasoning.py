"""LLM-assisted planning and bug triage with a deterministic offline fallback."""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict
from typing import Protocol
from urllib.request import Request, urlopen

from qa_agent.core.models import Finding, RunRequest, TestCase


class Reasoner(Protocol):
    def plan(self, request: RunRequest, seed_cases: list[TestCase]) -> list[TestCase]: ...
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


class OpenAIResponsesReasoner(HeuristicReasoner):
    """Uses the Responses API only when OPENAI_API_KEY is configured.

    The agent remains operational without a key and never sends credentials to the model.
    """

    endpoint = "https://api.openai.com/v1/responses"

    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        self.api_key = api_key or os.getenv("OPENAI_API_KEY", "")
        self.model = model or os.getenv("OPENAI_MODEL", "gpt-5.5")

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def _ask_json(self, instructions: str, payload: dict) -> object | None:
        if not self.available:
            return None
        request = Request(self.endpoint, data=json.dumps({"model": self.model, "instructions": instructions, "input": json.dumps(payload), "reasoning": {"effort": "medium"}}).encode("utf-8"), headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}, method="POST")
        try:
            with urlopen(request, timeout=30) as response:
                body = json.loads(response.read().decode("utf-8"))
            text = body.get("output_text", "")
            match = re.search(r"\{.*\}|\[.*\]", text, re.S)
            return json.loads(match.group(0)) if match else None
        except Exception:
            return None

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
        try:
            with urlopen(request, timeout=30) as response:
                body = json.loads(response.read().decode("utf-8"))
            return str(body.get("output_text", "")).strip() or None
        except Exception:
            return None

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


def configured_reasoner(request: RunRequest) -> Reasoner:
    provider = OpenAIResponsesReasoner(model=request.openai_model)
    return provider if provider.available else HeuristicReasoner()
