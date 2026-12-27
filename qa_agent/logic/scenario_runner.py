"""Execute scenarios, recover where the evidence allows it, and judge what happened.

The verdict separates four questions that are easily confused: did the site do what it promised,
was the agent able to act, did the network cooperate, and did the agent's own safety rules get in
the way? Only the first can lead to a defect.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from qa_agent.browsering.element_resolver import ElementRegistry
from qa_agent.browsering.screenshots import count_evidence, take_screenshot
from qa_agent.browsering.sessions import BrowserSession, BrowserSessions
from qa_agent.core.models import AdaptiveExecutionReport, Credentials, SynthesizedWorkflow, SynthesizedWorkflowStep, WorkflowExecutionOutcome, WorkflowStepExecutionRecord, WorkflowStepOutcome
from qa_agent.core.redaction import Secrets, redact_text, traceback_for_log
from qa_agent.core.site_models import IssueClass, ScenarioOutcome, SiteModel, TestScenario
from qa_agent.logic.defect_classifier import DefectClassifier
from qa_agent.logic.live_recovery import live_strategy_registry
from qa_agent.logic.multi_strategy_orchestrator import MultiStrategyOrchestrator, StrategyId
from qa_agent.logic.network_guard import SIGN_IN
from qa_agent.logic.recovery_analysis import RecoveryAnalyzer
from qa_agent.logic.run_control import RunControl
from qa_agent.logic.scenario_workflow import SETUP
from qa_agent.logic.workflow_execution_engine import WorkflowExecutionEngine

logger = logging.getLogger(__name__)
_BLOCKING_TYPES = {"document", "xhr", "fetch"}


class ScenarioRunner:
    """Runs the scenarios of one site one after the other."""

    def __init__(
        self, site: SiteModel, sessions: BrowserSessions, classifier: DefectClassifier, control: RunControl, *, run_id: str, execution_id: str,
        db_url: str | None = None, credentials: Credentials | None = None, evidence_dir: Path | None = None, deadline: float | None = None,
    ) -> None:
        self.site = site
        self.sessions = sessions
        self.classifier = classifier
        self.control = control
        self.run_id = run_id
        self.execution_id = execution_id
        self.db_url = db_url
        self.credentials = credentials
        self.evidence_dir = evidence_dir
        self.deadline = deadline
        self.first_report: AdaptiveExecutionReport | None = None
        self.quarantined: list[str] = []
        self._executed = 0

    # ------------------------------------------------------------------

    def run(self, scenarios: list[TestScenario]) -> None:
        self.control.checkpoint(f"Running {len(scenarios)} scenarios", stage="executing", scenarios_total=len(scenarios))
        for index, scenario in enumerate(scenarios, 1):
            if scenario.outcome != ScenarioOutcome.NOT_RUN.value:
                pass  # already executed, for example to sign in
            elif scenario.blocked_reason:
                scenario.outcome, scenario.outcome_reason = ScenarioOutcome.BLOCKED.value, scenario.blocked_reason[0].upper() + scenario.blocked_reason[1:]
                scenario.issue_class = IssueClass.POLICY_LIMITATION.value
            elif self.deadline is not None and time.monotonic() >= self.deadline:
                scenario.outcome_reason = "The time budget of the run was used up."
            else:
                self.control.checkpoint(
                    f"Testing: {scenario.name}", current_scenario={"id": scenario.scenario_id, "name": scenario.name, "category": scenario.category, "number": index}, current_step=None, activity="",
                    current_page=scenario.page_url,
                )
                try:
                    self._run_one(scenario)
                except Exception as exc:  # one broken scenario must not end the run
                    secrets = Secrets([self.credentials.password] if self.credentials else ())
                    logger.error("Scenario %s could not be completed:\n%s", scenario.scenario_id, traceback_for_log(exc, secrets))
                    self._set(scenario, ScenarioOutcome.INCONCLUSIVE, IssueClass.TEST_EXECUTION_FAILURE, f"The scenario could not be completed: {str(exc).splitlines()[0][:200]}")
            self._report(scenarios, index)

    def sign_in(self, scenario: TestScenario) -> BrowserSession | None:
        """Run the sign-in scenario in its own session and keep that session when it succeeds."""
        started = time.perf_counter()
        session = self.sessions.open()
        failed = self._execute(scenario, self._next_execution_id(), session)
        scenario.duration_ms = round((time.perf_counter() - started) * 1000, 1)
        if scenario.outcome == ScenarioOutcome.PASSED.value:
            self.sessions.signed_in = session
            return session
        related = failed.pop("related", []) if failed else []
        if failed:
            self.classifier.observe_scenario(scenario, failed, related)
        self.sessions.release(session)
        return None

    def report_plan(self, scenarios: list[TestScenario]) -> None:
        """Tell the observer which scenarios there are and how far each one is."""
        self.control.update(scenarios_total=len(scenarios), scenarios=[{"id": s.scenario_id, "name": s.name, "category": s.category, "outcome": s.outcome} for s in scenarios])

    def _report(self, scenarios: list[TestScenario], done: int) -> None:
        outcomes: dict[str, int] = {}
        for scenario in scenarios[:done]:
            outcomes[scenario.outcome] = outcomes.get(scenario.outcome, 0) + 1
        self.control.update(
            scenarios_done=done, outcomes=outcomes, recoveries=sum(1 for s in scenarios if s.recovered), defects=len(self.classifier.defects()), evidence=count_evidence(self.evidence_dir), current_step=None,
        )
        self.report_plan(scenarios)

    def _next_execution_id(self) -> str:
        self._executed += 1
        return self.execution_id if self._executed == 1 else f"{self.execution_id}_s{self._executed:02d}"

    # ------------------------------------------------------------------

    def _run_one(self, scenario: TestScenario) -> None:
        started = time.perf_counter()
        execution_id = self._next_execution_id()
        failed = self._attempt(scenario, execution_id)
        related = failed.pop("related", []) if failed else []
        if scenario.outcome == ScenarioOutcome.FAILED.value and self._repeatable(scenario):
            related = self._reproduce(scenario, execution_id, related)
        if failed:
            self.classifier.observe_scenario(scenario, failed, related)
        for entry in scenario.recovery_attempts:
            if entry["strategy"] == StrategyId.ALTERNATIVE_STEP_FALLBACK and entry["outcome"] == "recovered" and entry["analysis"]["failure_kind"] == "no_effect":
                self.classifier.note_unresponsive_control(scenario, entry["analysis"]["what_failed"], entry["analysis"]["why"])
        scenario.duration_ms = round((time.perf_counter() - started) * 1000, 1)

    @staticmethod
    def _repeatable(scenario: TestScenario) -> bool:
        """Only scenarios that change nothing may run twice; failed sign-ins are not repeated either."""
        return scenario.workflow is not None and not scenario.risk.requires_mutation_authorization and scenario.category != "authentication"

    def _reproduce(self, scenario: TestScenario, execution_id: str, related: list[Any]) -> list[Any]:
        first = (scenario.outcome, scenario.outcome_reason, scenario.step_results, scenario.screenshot, scenario.recovery_attempts, scenario.recovered, scenario.issue_class)
        self.control.update(f"Repeating to confirm: {scenario.name}", activity="repeating", current_step=None)
        again = self._attempt(scenario, f"{execution_id}_r", fresh=True)
        second = scenario.outcome
        scenario.outcome, scenario.outcome_reason, scenario.step_results, scenario.screenshot, scenario.recovery_attempts, scenario.recovered, scenario.issue_class = first
        scenario.reproduced = second == ScenarioOutcome.FAILED.value
        if not scenario.reproduced:
            word = "passed" if second == ScenarioOutcome.PASSED.value else "could not be evaluated"
            self._set(scenario, ScenarioOutcome.INCONCLUSIVE, IssueClass.INCONCLUSIVE, f"Failed once and {word} when repeated. First result: {scenario.outcome_reason}")
        return related + [d for d in (again or {}).get("related", []) if d not in related]

    def _session_for(self, scenario: TestScenario, fresh: bool) -> BrowserSession | None:
        if scenario.required_state.get("authenticated"):
            return self.sessions.signed_in
        if fresh or scenario.category in ("authentication", "session"):
            return self.sessions.open()
        return self.sessions.main

    def _attempt(self, scenario: TestScenario, execution_id: str, fresh: bool = False) -> dict[str, Any] | None:
        """Run the scenario once and set its outcome. Returns the failed step, if any."""
        session = self._session_for(scenario, fresh)
        if session is None:
            self._set(scenario, ScenarioOutcome.BLOCKED, IssueClass.TEST_EXECUTION_FAILURE, "The scenario needs a signed-in session, but signing in did not succeed.")
            return None
        try:
            return self._execute(scenario, execution_id, session)
        finally:
            self.sessions.release(session)

    def _execute(self, scenario: TestScenario, execution_id: str, session: BrowserSession) -> dict[str, Any] | None:
        page, guard = session.page, session.guard
        elements = ElementRegistry()
        described = self.site.page(scenario.page_url)
        for element in described.elements if described else []:
            elements.register(element)
        engine = WorkflowExecutionEngine(base_url=self.site.base_url, db_url=self.db_url, allow_mutations=self.sessions.allow_mutations, element_registry=elements, interceptor=guard)
        engine.unhurried = execution_id.endswith("_r")
        engine.on_step = lambda step, number, total: self._report_step(scenario, step, number, total, page)
        analyzer = RecoveryAnalyzer(elements, guard, engine, self.site)
        analyzer.on_analysis = lambda step: self.control.update(f"Analysing why “{step.name}” did not succeed", activity="analysing")
        orchestrator = MultiStrategyOrchestrator(
            base_url=self.site.base_url, db_url=self.db_url, allow_mutations=self.sessions.allow_mutations, registry=live_strategy_registry(analyzer), engine=engine, recovery_analyzer=analyzer,
        )
        orchestrator.on_recovery = lambda entry: self.control.update(f"Attempting recovery: {entry['strategy'].replace('_', ' ')}", activity="recovering")
        try:  # end whatever the previous page still does, so its late errors are not blamed on this one
            page.goto("about:blank")
        except Exception as exc:
            logger.debug("The previous page could not be left: %s", exc)
        mark = guard.mark()
        workflow = SynthesizedWorkflow.from_dict(scenario.workflow.to_dict())

        def orchestrate() -> AdaptiveExecutionReport:
            return orchestrator.orchestrate(workflow, page=page, run_id=self.run_id, execution_id=execution_id, credentials=self.credentials if scenario.category == "authentication" else None)

        if scenario.category == "authentication":
            with guard.authorize_submissions(SIGN_IN, limit=2 + len(described.form_steps if described else [])):
                report = orchestrate()
        else:
            report = orchestrate()

        scenario.execution_id = scenario.execution_id or execution_id
        if self.first_report is None:
            self.first_report = report
        scenario.recovery_attempts = [e for e in orchestrator.recovery_log if e["strategy"] or e["outcome"] != "not_attempted"] or orchestrator.recovery_log[-1:]
        scenario.recovered = any(e["outcome"] == "recovered" for e in scenario.recovery_attempts)
        for entry in scenario.recovery_attempts:
            self.control.note_recovery(scenario.name, entry)
        final_workflow = report.revisions_applied[-1].revised_workflow if report.revisions_applied else workflow
        scenario.step_results = self._step_results(report, final_workflow, workflow)
        related = self.classifier.observe_events(guard.events_since(mark), f"scenario {scenario.scenario_id}{' (repeat)' if execution_id.endswith('_r') else ''}", scenario)
        if report.final_status == WorkflowExecutionOutcome.PASSED.value:
            self._set(scenario, ScenarioOutcome.PASSED, None, "Reached after recovery; the original expectations were met." if scenario.recovered else "All expected results were observed.")
            return None
        return self._judge(scenario, report, final_workflow, orchestrator, engine, execution_id, session, related)

    def _report_step(self, scenario: TestScenario, step: SynthesizedWorkflowStep, number: int, total: int, page: Any) -> None:
        address = getattr(page, "url", "")
        self.control.update(current_step={"name": step.name, "number": number, "total": total}, current_page=address if address.startswith("http") else scenario.page_url)

    # ------------------------------------------------------------------
    # Verdict
    # ------------------------------------------------------------------

    def _judge(
        self, scenario: TestScenario, report: AdaptiveExecutionReport, workflow: SynthesizedWorkflow, orchestrator: MultiStrategyOrchestrator, engine: WorkflowExecutionEngine,
        execution_id: str, session: BrowserSession, related: list[Any],
    ) -> dict[str, Any] | None:
        record = self._failed_record(report)
        scenario.screenshot = self._screenshot(scenario, session)
        if record is None:
            self._set(scenario, ScenarioOutcome.INCONCLUSIVE, IssueClass.TEST_EXECUTION_FAILURE, report.termination_reason)
            return None
        step = workflow.steps.get(record.step_id)
        action = record.action_result or {}
        dispatched = action.get("dispatched") is True or (step is not None and step.action is not None and step.action.action == "settle")
        unmet = next((c for c in record.postconditions_evaluated if not c["passed"]), {})
        reason = redact_text(unmet.get("evidence") or unmet.get("error") or record.error_message or report.termination_reason)
        analysis = orchestrator.recovery_log[-1]["analysis"] if orchestrator.recovery_log else {}
        kind = analysis.get("failure_kind", "")
        details = {"step_id": record.step_id, "name": step.name if step else record.step_id, "verdict": unmet.get("actual_value"), "condition": unmet.get("condition_type", ""), "url": getattr(session.page, "url", ""), "related": related}

        if record.safety_decision == "blocked":
            self._set(scenario, ScenarioOutcome.BLOCKED, IssueClass.POLICY_LIMITATION, f"Not carried out for safety: {record.safety_reason}")
        elif kind == "session_lost":
            self._set(scenario, ScenarioOutcome.INCONCLUSIVE, IssueClass.TEST_EXECUTION_FAILURE, "The session ended before the scenario was complete.")
        elif kind == "navigation_error":
            self._set(scenario, ScenarioOutcome.INCONCLUSIVE, IssueClass.ENVIRONMENT_ISSUE, f"The page could not be loaded: {analysis.get('why') or reason}")
        elif not dispatched:
            why = analysis.get("why") or reason
            self._set(scenario, ScenarioOutcome.INCONCLUSIVE, IssueClass.TEST_EXECUTION_FAILURE, f"\"{details['name']}\" could not be carried out: {why}")
        elif self._prevented_by_policy(engine, execution_id, record.step_id):
            self._set(scenario, ScenarioOutcome.BLOCKED, IssueClass.POLICY_LIMITATION, f"The site needed a request that the safety rules refused, so the result cannot be judged. Observed: {reason}")
        elif self._network_failed(engine, execution_id, record.step_id):
            self._set(scenario, ScenarioOutcome.INCONCLUSIVE, IssueClass.ENVIRONMENT_ISSUE, f"A request failed because of a network problem. Observed: {reason}")
        elif unmet.get("actual_value") == "no feedback" and (scenario.expectation_strength != "strong" or scenario.risk.requires_mutation_authorization):
            self._set(scenario, ScenarioOutcome.INCONCLUSIVE, IssueClass.INCONCLUSIVE, reason)
        elif step is not None and step.target_capability == SETUP and kind != "server_error":
            self._set(scenario, ScenarioOutcome.INCONCLUSIVE, IssueClass.TEST_EXECUTION_FAILURE, f"The state needed for the test was not reached at \"{details['name']}\": {reason}")
        else:
            self._set(scenario, ScenarioOutcome.FAILED, IssueClass.SUSPECTED_DEFECT, reason)
        if "quarantined" in report.termination_reason and scenario.outcome == ScenarioOutcome.INCONCLUSIVE.value:
            self.quarantined.append(scenario.scenario_id)  # nobody can say whether the action took effect
        return details

    @staticmethod
    def _failed_record(report: AdaptiveExecutionReport) -> WorkflowStepExecutionRecord | None:
        records = list(report.step_records.values())
        for status in (WorkflowStepOutcome.FAILED.value, WorkflowStepOutcome.UNSUPPORTED.value, WorkflowStepOutcome.INCONCLUSIVE.value, WorkflowStepOutcome.BLOCKED.value):
            found = next((r for r in records if r.status == status), None)
            if found is not None:
                return found
        return None

    @staticmethod
    def _events_of_step(engine: WorkflowExecutionEngine, execution_id: str, step_id: str) -> list[Any]:
        observation = engine.remembered_observation(execution_id, step_id)
        return observation.interceptor.events_since(observation.event_mark) if observation is not None and observation.interceptor is not None else []

    def _prevented_by_policy(self, engine: WorkflowExecutionEngine, execution_id: str, step_id: str) -> bool:
        return any(e.kind == "policy_block" and e.resource_type in _BLOCKING_TYPES for e in self._events_of_step(engine, execution_id, step_id))

    def _network_failed(self, engine: WorkflowExecutionEngine, execution_id: str, step_id: str) -> bool:
        return any(e.kind == "request_failed" and not e.policy_related and e.resource_type in _BLOCKING_TYPES for e in self._events_of_step(engine, execution_id, step_id))

    @staticmethod
    def _set(scenario: TestScenario, outcome: ScenarioOutcome, issue: IssueClass | None, reason: str) -> None:
        scenario.outcome, scenario.outcome_reason, scenario.issue_class = outcome.value, redact_text(reason)[:600], issue.value if issue else ""

    # ------------------------------------------------------------------
    # Evidence
    # ------------------------------------------------------------------

    @staticmethod
    def _step_results(report: AdaptiveExecutionReport, workflow: SynthesizedWorkflow, original: SynthesizedWorkflow) -> list[dict[str, Any]]:
        results = []
        for step_id, record in report.step_records.items():
            step = workflow.steps.get(step_id) or original.steps.get(step_id)
            checks = [c for c in record.postconditions_evaluated if c.get("evidence") or c.get("error")]
            unmet = [c for c in checks if not c["passed"]]
            message = (unmet or checks or [{}])[0]
            results.append({
                "step_id": step_id, "name": step.name if step else step_id, "action": record.action_type, "status": record.status, "duration_ms": record.duration_ms,
                "message": redact_text(record.error_message or message.get("evidence") or message.get("error") or ""), "recovery": step is not None and step.target_capability == "recovery",
                "checks": [{"condition": c["condition_type"], "passed": c["passed"], "evidence": c.get("evidence", "")} for c in checks],
                "located_by": (record.action_result or {}).get("resolution", {}).get("strategy", ""), "depends_on": list(step.prerequisites) if step else [],
            })
        return results

    def _screenshot(self, scenario: TestScenario, session: BrowserSession) -> str:
        if self.evidence_dir is None:
            return ""
        path = self.evidence_dir / f"{scenario.scenario_id}.png"
        try:
            # Fields may hold the credentials of a real user, so they are covered.
            mask = [session.page.locator("input, textarea")] if scenario.category == "authentication" else []
            take_screenshot(session.page, path, mask=mask, timeout=5000)
        except Exception:
            return ""
        return str(path)
