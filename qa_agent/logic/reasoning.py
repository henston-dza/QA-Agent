"""LLM-assisted planning and bug triage with a deterministic offline fallback."""

from __future__ import annotations

import json
import re
from dataclasses import asdict
from typing import Protocol
from urllib.request import Request, urlopen

from qa_agent.core.env import read_ai_config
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
        match = re.search(r"\{.*\}|\[.*\]", text, re.S)
        if not match:
            return None
        try:
            return json.loads(match.group(0))
        except Exception:
            return None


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
        super().__init__(api_key, model)
        self.endpoint = f"https://generativelanguage.googleapis.com/v1beta2/models/{self.model}:generateText?key={self.api_key}"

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
        body = {"prompt": {"text": f"{instructions}\n\n{json.dumps(payload)}"}, "temperature": 0.2}
        result = self._request(body)
        if not isinstance(result, dict):
            return None
        candidates = result.get("candidates") or []
        if not candidates:
            return None
        return self._parse_json_text(str(candidates[0].get("text", "")))

    def _ask_text(self, instructions: str, payload: dict) -> str | None:
        if not self.available:
            return None
        body = {"prompt": {"text": f"{instructions}\n\n{json.dumps(payload)}"}, "temperature": 0.2}
        result = self._request(body)
        if not isinstance(result, dict):
            return None
        candidates = result.get("candidates") or []
        if not candidates:
            return None
        return str(candidates[0].get("text", "")).strip() or None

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
