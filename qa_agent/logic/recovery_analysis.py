"""Look at the live page after a failure, before anything is attempted to recover from it.

The analysis answers: what failed, why, what state the page is in, whether the application changed
since, whether the element is still available, whether repeating the action is safe, and whether
something else on the page would meet the same objective. It only observes. The one exception is
time: it lets a page that is still working finish first, because most "failures" are just early.
"""
from __future__ import annotations

from typing import Any, Callable

from qa_agent.browsering.element_resolver import ElementRegistry, ElementResolver, rank_equivalents
from qa_agent.browsering.page_analyzer import PageAnalyzer, fingerprint_changes, page_fingerprint, wait_until_settled
from qa_agent.core.models import SynthesizedWorkflowStep, WorkflowStepExecutionRecord
from qa_agent.core.site_models import DialogModel, ElementDescriptor, PageType, PageUnderstanding, RecoveryAnalysis, SiteModel
from qa_agent.logic import observable_conditions
from qa_agent.logic.element_semantics import Purpose

_INSIDE_SCRIPT = "(el, sel) => { try { return !!el.closest(sel); } catch (e) { return false; } }"
_REPEATABLE = {"navigate", "reload", "go_back", "go_forward"}
_NETWORK_ERRORS = ("net::err", "timeout", "navigation failed", "ns_error")


class RecoveryAnalyzer:
    """Produces a :class:`RecoveryAnalysis` for the step that just failed."""

    # Called with the failed step before it is analysed, for example to show progress.
    on_analysis: Callable[[SynthesizedWorkflowStep], None] | None = None

    def __init__(self, registry: ElementRegistry, interceptor: Any = None, engine: Any = None, site: SiteModel | None = None, settle_ms: int = 4000) -> None:
        self.registry = registry
        self.interceptor = interceptor
        self.engine = engine
        self.site = site
        self.settle_ms = settle_ms
        self.last: RecoveryAnalysis | None = None
        self.overlay: DialogModel | None = None
        self.server_errors: list[dict[str, Any]] = []

    def analyze(self, page: Any, step: SynthesizedWorkflowStep, record: WorkflowStepExecutionRecord) -> RecoveryAnalysis:
        if self.on_analysis is not None:
            self.on_analysis(step)
        action = record.action_result or {}
        dispatched = action.get("dispatched") is True
        selector = step.action.selector if step.action else ""
        element = self.registry.lookup(selector) if selector else None
        result = RecoveryAnalysis(what_failed=step.name)
        self.last, self.overlay, self.server_errors = result, None, []

        before = page_fingerprint(page)
        pending = self.interceptor.pending_data_requests if self.interceptor is not None else None
        settled = wait_until_settled(page, self.settle_ms, 250, pending=pending)
        changes = fingerprint_changes(before, page_fingerprint(page))
        busy = not settled["settled"] or settled["loading"]
        result.application_changed = bool(changes)
        result.change_summary = f"After the failure the page still changed: {', '.join(changes)}." if changes else "The page did not change after the failure."

        try:
            model = PageAnalyzer(self.site.base_url if self.site else "").analyze(page, reuse=False)
        except Exception as exc:
            result.failure_kind, result.why = "page_unavailable", f"The page cannot be inspected: {str(exc).splitlines()[0][:140]}"
            result.dom_observations = {"page_ready": False, "dom_inspected": False}
            return result
        result.page_state = {
            "url": model.url, "title": model.title, "page_type": model.classification.page_type, "settled": bool(settled["settled"]), "loading": bool(settled["loading"]),
            "dialogs": [d.title or "untitled dialog" for d in model.dialogs], "alerts": [str(a)[:140] for a in model.alerts[:3]],
        }
        observations: dict[str, Any] = {"page_ready": not busy, "dom_inspected": True}

        if step.requires_auth and (model.classification.page_type == PageType.LOGIN.value or any(f.purpose == "login" for f in model.forms)):
            result.failure_kind, result.why = "session_lost", "The site asks for sign-in although a session is required."
        elif dispatched:
            self._after_dispatch(step, record, result)
        else:
            self._before_dispatch(page, selector, element, model, action, busy, result, observations)
        self._judge_retry(step, action, dispatched, result)
        result.dom_observations = observations
        return result

    # ------------------------------------------------------------------

    def _after_dispatch(self, step: SynthesizedWorkflowStep, record: WorkflowStepExecutionRecord, result: RecoveryAnalysis) -> None:
        """The action happened. Only its result can still be observed; it must not be repeated."""
        observation = self.engine.remembered_observation(record.execution_id, step.step_id) if self.engine is not None else None
        if observation is not None:
            if observation.interceptor is not None:
                self.server_errors = [
                    {"url": e.url, "status": e.status} for e in observation.interceptor.events_since(observation.event_mark)
                    if e.kind == "http_error" and e.first_party and e.status >= 500
                ]
            unmet = []
            for condition in step.expected_postconditions:
                if not observable_conditions.supports(condition.condition_type):
                    continue
                try:
                    passed, _, evidence = observable_conditions.evaluate(condition, observation)
                except Exception as exc:
                    passed, evidence = False, str(exc).splitlines()[0][:140]
                if not passed:
                    unmet.append(evidence)
            result.objective_already_met = bool(step.expected_postconditions) and not unmet and not record.action_result.get("error")
            if result.objective_already_met:
                result.failure_kind, result.why = "slow_response", "The expected result appeared after the time allowed for it."
                return
            result.why = unmet[0] if unmet else record.error_message
        error = str((record.action_result or {}).get("error") or "").lower()
        if step.action and step.action.action in _REPEATABLE and any(e in error for e in _NETWORK_ERRORS):
            result.failure_kind, result.why = "navigation_error", (record.error_message or error).splitlines()[0][:200]
        elif self.server_errors:
            result.failure_kind = "server_error"
            result.why = f"The server answered HTTP {self.server_errors[0]['status']} at {self.server_errors[0]['url']}."
        else:
            result.failure_kind = "no_effect"
            result.why = result.why or record.error_message or "The action had no observable effect."

    def _before_dispatch(
        self, page: Any, selector: str, element: ElementDescriptor | None, model: PageUnderstanding, action: dict[str, Any], busy: bool,
        result: RecoveryAnalysis, observations: dict[str, Any],
    ) -> None:
        """The action never happened, so the question is whether its target can be reached."""
        if element is None:
            result.failure_kind = "precondition" if not action else "unknown"
            result.why = str(action.get("error") or "The state required for this step was not reached.").splitlines()[0][:200]
            return
        found = ElementResolver(page, self.registry).resolve(selector, 0)
        state = found.problem or "ready"
        if state == "ready" and found.state.get("occluded"):
            state = "obscured"
        if state == "mismatch":
            state = "absent"  # something else took its place; the intended element is gone
        result.element_state = state
        result.element_available = state == "ready"
        observations.update(selector_exists=state != "absent", selector_visible=state in ("ready", "obscured"), selector_disabled=state == "disabled", selector_obscured=state == "obscured")
        self.overlay = self._covering_overlay(found.locator, model) if state in ("obscured", "ready", "absent") else None
        name = element.display_name
        if state == "obscured" or (state == "ready" and action.get("failure_kind") == "obscured"):
            result.failure_kind = "obscured"
            covered_by = (self.overlay.title or "an overlay") if self.overlay else found.state.get("occluded_by") or "another element"
            result.why = f"\"{name}\" is covered by {covered_by}."
            if self.overlay is not None:
                observations["detected_modals"] = [{"dialog_selector": self.overlay.selector, "title": self.overlay.title, "controls": self.overlay.controls, "blocks_interaction": True}]
        elif state == "ready":
            result.failure_kind, result.why = "late_element", f"\"{name}\" became available after the time allowed for it."
        elif state == "absent":
            result.failure_kind = "element_missing"
            result.why = f"\"{name}\" is not on the page" + (", which is still loading." if busy else ".")
            result.equivalent_elements = rank_equivalents(element, [e for e in model.elements if e.visible])
            if element.href:
                result.equivalent_routes.append({"kind": "direct", "url": element.href})
        else:
            result.failure_kind, result.why = f"element_{state}", f"\"{name}\" is {state}."

    @staticmethod
    def _covering_overlay(locator: Any, model: PageUnderstanding) -> DialogModel | None:
        for dialog in model.dialogs:
            if not (dialog.modal or dialog.viewport_ratio >= 0.02):
                continue
            try:
                if locator is not None and locator.evaluate(_INSIDE_SCRIPT, dialog.selector, timeout=800):
                    continue  # the element belongs to this dialog
            except Exception:
                pass
            return dialog
        return None

    def _judge_retry(self, step: SynthesizedWorkflowStep, action: dict[str, Any], dispatched: bool, result: RecoveryAnalysis) -> None:
        kind = step.action.action if step.action else ""
        if not dispatched:
            result.safe_to_retry, result.retry_reason = True, "The action was never carried out, so nothing would be repeated."
        elif kind in _REPEATABLE:
            result.safe_to_retry, result.retry_reason = True, "Loading a page again has no side effect."
            result.equivalent_routes += self.routes_to(step.action.selector or step.action.value)
        else:
            result.safe_to_retry, result.retry_reason = False, "The action was carried out; repeating it could apply its effect twice."

    def routes_to(self, url: str) -> list[dict[str, Any]]:
        """Pages that were seen to link to the destination."""
        if self.site is None or not url:
            return []
        routes = []
        for page in self.site.pages:
            link = next((e for e in page.elements if e.purpose == Purpose.NAVIGATE and e.href == url and e.visible and not e.revealed_by), None)
            if link is not None and page.url.split("#")[0].rstrip("/") + page.url.partition("#")[2] != url.split("#")[0].rstrip("/") + url.partition("#")[2]:
                routes.append({"kind": "link", "url": page.url, "selector": link.primary_selector, "name": link.display_name})
        return routes[:3]


def describe_analysis(analysis: RecoveryAnalysis) -> dict[str, Any]:
    """JSON-safe form for reports and storage."""
    data = analysis.to_dict() if not analysis.equivalent_elements else None
    if data is None:
        equivalents = [{k: v for k, v in item.items() if k != "element"} for item in analysis.equivalent_elements]
        original, analysis.equivalent_elements = analysis.equivalent_elements, []
        try:
            data = analysis.to_dict()
        finally:
            analysis.equivalent_elements = original
        data["equivalent_elements"] = equivalents
    data.pop("dom_observations", None)
    return data
