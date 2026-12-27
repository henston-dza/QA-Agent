"""Decide what a problem is: a defect of the site, or something else.

A failed browser action proves nothing about the site. A defect is only *confirmed* when the site
broke a promise it makes itself (a link has a target, a field is required, a script runs) and the
observation was repeated, or when the site stated the wrong result in so many words. Everything
else is reported as suspected, or as a problem of the test, the network, the agent's own safety
rules, or an unsupported feature.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urldefrag, urlparse

from qa_agent.browsering.page_analyzer import route_template
from qa_agent.core.models import Evidence, Finding, Severity
from qa_agent.core.site_models import DefectCategory, DefectRecord, IssueClass, LinkCheck, PageUnderstanding, RuntimeEvent, ScenarioOutcome, ScenarioPolarity, SiteModel, TestScenario
from qa_agent.core.wording import counted
from qa_agent.logic.safety import same_origin

CONFIRMED = IssueClass.CONFIRMED_DEFECT.value
SUSPECTED = IssueClass.SUSPECTED_DEFECT.value
_ORDER = {"high": 0, "medium": 1, "low": 2}
_SEVERITY = {"high": Severity.HIGH, "medium": Severity.MEDIUM, "low": Severity.LOW}
_SCENARIO_CATEGORY = {
    "navigation": DefectCategory.NAVIGATION, "history": DefectCategory.NAVIGATION, "form_validation": DefectCategory.FORM_VALIDATION, "error_handling": DefectCategory.UNEXPECTED_STATE,
    "session": DefectCategory.UNEXPECTED_STATE,
}
_RENDERING_SEVERITY = {"broken-image": "low", "missing-anchor": "low", "unrendered-data": "medium", "horizontal-overflow": "low", "covered-control": "medium"}
_FIXES = {
    DefectCategory.BROKEN_LINK.value: ("The link target was moved or removed.", "Correct or remove the link, or restore its target."),
    DefectCategory.NETWORK_FAILURE.value: ("The server failed to answer a request the page depends on.", "Inspect the server log for this address and handle the failure in the page."),
    DefectCategory.JAVASCRIPT_ERROR.value: ("A script threw an exception that nothing handles.", "Fix the failing statement; the message and source are in the evidence."),
    DefectCategory.CONSOLE_ERROR.value: ("A script reported an error.", "Check whether visitors are affected by the reported error."),
    DefectCategory.UI_RENDERING.value: ("A resource is missing or a component received incomplete data.", "Provide the missing resource or guard the component against missing data."),
    DefectCategory.ACCESSIBILITY.value: ("The markup gives assistive technology no usable information.", "Add the missing name, label or attribute."),
    DefectCategory.FORM_VALIDATION.value: ("The rule a field declares is not enforced.", "Validate the field before processing the form and tell the visitor what is wrong."),
    DefectCategory.NAVIGATION.value: ("The control does not lead where it says.", "Correct the target of the control."),
}


class DefectClassifier:
    """Collects evidence during a run and turns it into defects at the end."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self._defects: dict[tuple, DefectRecord] = {}
        self._visits: dict[tuple, set[str]] = {}
        self._shared: dict[tuple, tuple] = {}
        self._addresses: dict[tuple, list[str]] = {}
        self.other_issues: list[dict[str, str]] = []

    # ------------------------------------------------------------------
    # Evidence from the browser
    # ------------------------------------------------------------------

    def observe_events(self, events: Iterable[RuntimeEvent], observation: str, scenario: TestScenario | None = None) -> list[DefectRecord]:
        """Judge browser events. ``observation`` names the visit, so repeats can be counted.

        Several events of one kind during one visit are one observation, not several.
        """
        touched: list[DefectRecord] = []
        expected_refusal = scenario is not None and scenario.polarity == ScenarioPolarity.NEGATIVE.value
        for event in events:
            if event.policy_related or event.kind in ("policy_block", "js_dialog"):
                continue
            if event.kind == "http_error":
                if not event.first_party:
                    self._other(IssueClass.ENVIRONMENT_ISSUE, f"Third-party resource answered HTTP {event.status}", event.url)
                    continue
                defect = self._http_error(event, observation, expected_refusal)
            elif event.kind == "request_failed":
                self._other(IssueClass.ENVIRONMENT_ISSUE, f"Request failed: {event.message[:100]}", event.url)
                continue
            elif event.kind == "page_error":
                if not event.first_party:
                    self._other(IssueClass.ENVIRONMENT_ISSUE, f"Error in a third-party script: {event.message[:100]}", event.url)
                    continue
                defect = self._record(
                    ("page_error", _stable(event.message)), observation, title=f"Uncaught script error: {event.message[:90]}", description="A script stopped with an exception that nothing handles.",
                    category=DefectCategory.JAVASCRIPT_ERROR, severity="medium", url=event.page_url, steps=[f"Open {event.page_url}", "Watch the browser console"],
                    expected="Scripts run without uncaught exceptions", actual=event.message[:300], evidence={"type": "exception", "detail": event.message[:300], "source": event.url}, timestamp=event.timestamp,
                )
            elif event.kind == "console_error":
                if any(k[0] == "page_error" and k[1] in _stable(event.message) for k in self._defects):
                    continue
                defect = self._record(
                    ("console_error", _stable(event.message)), observation, title=f"Console error: {event.message[:90]}", description="The page logs an error. Logging alone does not prove that visitors are affected.",
                    category=DefectCategory.CONSOLE_ERROR, severity="low", url=event.page_url, steps=[f"Open {event.page_url}", "Watch the browser console"],
                    expected="The page logs no errors", actual=event.message[:300], evidence={"type": "console", "detail": event.message[:300], "source": event.url}, timestamp=event.timestamp, ceiling=SUSPECTED,
                )
            else:
                continue
            if defect is not None:
                touched.append(defect)
        return touched

    def _http_error(self, event: RuntimeEvent, observation: str, expected_refusal: bool) -> DefectRecord | None:
        path = urlparse(event.url).path
        evidence = {"type": "network", "detail": f"{event.method} {event.url} → HTTP {event.status}", "source": event.page_url}
        steps = [f"Open {event.page_url or event.url}", f"Observe the request {event.method} {event.url}"]
        if event.status >= 500:
            return self._record(
                ("server_error", event.method, route_template(event.url).split("?")[0]), observation, title=f"Server error {event.status} at {path}", description="The server fails while answering a request of the page.",
                category=DefectCategory.NETWORK_FAILURE, severity="high" if event.resource_type == "document" else "medium", url=event.page_url or event.url, steps=steps,
                expected="The request succeeds", actual=f"HTTP {event.status}", evidence=evidence, timestamp=event.timestamp,
            )
        if event.resource_type in ("script", "stylesheet", "image", "font", "media") and event.status in (404, 410):
            if event.resource_type == "image":
                return None  # judged by what the visitor sees, see observe_page
            return self._record(
                ("missing_resource", event.url), observation, title=f"Missing {event.resource_type}: {path.rsplit('/', 1)[-1]}", description=f"The page depends on a {event.resource_type} that does not exist.",
                category=DefectCategory.NETWORK_FAILURE, severity="medium", url=event.page_url, steps=steps, expected="The resource is delivered", actual=f"HTTP {event.status}", evidence=evidence, timestamp=event.timestamp,
            )
        if event.resource_type in ("xhr", "fetch") and event.status not in (401, 403) and not expected_refusal:
            return self._record(
                ("client_error", event.method, route_template(event.url).split("?")[0], event.status), observation, title=f"Data request refused with {event.status}: {path}",
                description="The page sends a request that the server refuses. This may be intended.", category=DefectCategory.NETWORK_FAILURE, severity="low", url=event.page_url, steps=steps,
                expected="The page only sends valid requests", actual=f"HTTP {event.status}", evidence=evidence, timestamp=event.timestamp, ceiling=SUSPECTED,
            )
        return None

    # ------------------------------------------------------------------
    # Evidence from pages and links
    # ------------------------------------------------------------------

    def observe_page(self, page: PageUnderstanding, observation: str, known_only: bool = False) -> None:
        """Judge facts that can be read from the rendered page itself.

        With ``known_only`` nothing new is reported; earlier observations are merely confirmed.
        """
        for issue in page.rendering_issues:
            rule = issue["rule"]
            category = DefectCategory.NAVIGATION if rule == "missing-anchor" else DefectCategory.UI_RENDERING
            certain = rule in ("broken-image", "missing-anchor") or not issue.get("weak")
            key = (rule, f"{page.route_template}|{_numberless(issue['url'])}" if issue.get("url") else f"{page.route_template}|{issue.get('selector', '')}")
            if known_only and key not in self._defects:
                continue
            self._record(
                key, observation, title=issue["detail"][:120], description=issue["detail"], category=category,
                severity=_RENDERING_SEVERITY.get(rule, "low"), url=page.url, steps=[f"Open {page.url}", f"Look at {issue.get('selector') or 'the page'}"],
                expected={"missing-anchor": "The in-page link leads to an existing section", "broken-image": "The image is displayed"}.get(rule, "The page is rendered completely"),
                actual=issue["detail"], evidence={"type": "dom", "detail": issue["detail"], "source": issue.get("selector", "")}, screenshot=page.screenshot, ceiling=CONFIRMED if certain else SUSPECTED,
            )
        for issue in page.accessibility_issues:
            selectors = issue.get("selectors") or [""]
            # A shared header or layout repeats the same fault on every page. That is one defect.
            by_page, by_element = (issue["rule"], page.route_template), (issue["rule"], *selectors)
            key = self._shared.get(by_page) or self._shared.get(by_element) or ("accessibility", *by_page)
            if known_only and key not in self._defects:
                continue
            self._shared.setdefault(by_page, key)
            self._shared.setdefault(by_element, key)
            defect = self._record(
                key, observation, title=f"{issue['detail'][:100]} on {page.title or page.url}", description=f"{issue['detail']} ({counted(issue.get('count', 1), 'element')}).",
                category=DefectCategory.ACCESSIBILITY, severity=str(issue.get("severity") or "low").lower(), url=page.url, steps=[f"Open {page.url}", f"Inspect {', '.join(selectors[:3])}"],
                expected="Assistive technology can identify the content", actual=issue["detail"], evidence={"type": "dom", "detail": issue["detail"], "source": ", ".join(selectors[:4])}, screenshot=page.screenshot,
            )
            if len(defect.affected_urls) > 1:
                defect.title = f"{issue['detail'][:100]} on {len(defect.affected_urls)} pages"

    def observe_links(self, checks: Iterable[LinkCheck], site: SiteModel) -> None:
        for check in checks:
            if check.ok or not check.checked:
                continue
            if check.status in (401, 403, 429) or (check.status == 0 and check.error):
                kind = IssueClass.INCONCLUSIVE if check.status else IssueClass.ENVIRONMENT_ISSUE
                self._other(kind, f"Link could not be verified: {check.error or f'HTTP {check.status}'}", check.url)
                continue
            if check.status == 0 or not same_origin(check.url, site.base_url):
                continue
            label = f'"{check.link_text}"' if check.link_text else check.url
            facts = dict(
                title=f"Broken link {label} (HTTP {check.status})", description=f"The link {label} leads to a page that does not exist.",
                category=DefectCategory.BROKEN_LINK, severity="medium", url=check.source_url or check.url, steps=[f"Open {check.source_url or site.base_url}", f"Follow the link {label}"],
                expected="The link leads to an existing page", actual=f"{check.url} answers HTTP {check.status}", evidence={"type": "network", "detail": f"GET {check.url} → HTTP {check.status}", "source": check.source_url},
            )
            # Numbered addresses behind the same words come from one template and are one defect.
            key = ("broken_link", check.link_text or check.url, _numberless(check.url))
            addresses = self._addresses.setdefault(key, [])
            if urldefrag(check.url)[0] not in addresses:
                addresses.append(urldefrag(check.url)[0])
            for attempt in range(max(1, check.attempts)):
                defect = self._record(key, f"link check {attempt + 1}", **facts)
            if len(addresses) > 1:
                defect.title = f"Broken link {label} (HTTP {check.status}, {len(addresses)} addresses)"

    # ------------------------------------------------------------------
    # Evidence from scenarios
    # ------------------------------------------------------------------

    def observe_scenario(self, scenario: TestScenario, step: dict[str, Any], related: list[DefectRecord]) -> DefectRecord | None:
        """Judge a scenario whose expected result did not occur."""
        if scenario.outcome != ScenarioOutcome.FAILED.value:
            return None
        cause = next((d for d in related if d.category in (DefectCategory.NETWORK_FAILURE.value, DefectCategory.JAVASCRIPT_ERROR.value)), None)
        steps = [f"Open {scenario.page_url}"] + [s for s in scenario.steps if not s.startswith("Open ")]
        if cause is not None:
            # The failed expectation is a consequence; report the cause once, with its effect.
            cause.steps_to_reproduce = steps
            cause.scenario_id = cause.scenario_id or scenario.scenario_id
            if cause.category == DefectCategory.NETWORK_FAILURE.value and _ORDER[cause.severity] > 0 and cause.title.startswith("Server error"):
                cause.severity = "high"
            cause.description = f"{cause.description} As a result: {scenario.outcome_reason}"
            cause.screenshot = cause.screenshot or scenario.screenshot
            scenario.defect_ids.append(cause.defect_id)
            scenario.issue_class = CONFIRMED if cause.classification == CONFIRMED else SUSPECTED
            return cause
        explicit = step.get("verdict") in ("accepted", "server error", "signed in") or (isinstance(step.get("verdict"), int) and step["verdict"] >= 500)
        strong = scenario.expectation_strength == "strong"
        confirmed = strong and (scenario.reproduced is True or explicit)
        category = _SCENARIO_CATEGORY.get(scenario.category, DefectCategory.FUNCTIONAL)
        severity = "high" if scenario.category in ("authentication", "session") else "medium" if strong else "low"
        reason = (
            "The site itself reported the wrong result." if confirmed and explicit and not scenario.reproduced
            else "The failure occurred again when the scenario was repeated." if confirmed
            else "The expectation is a common convention, not something the site promises." if not strong
            else "The failure was seen once and was not repeated."
        )
        defect = self._record(
            ("scenario", scenario.category, scenario.name, scenario.page_url), f"scenario {scenario.scenario_id}", title=f"{scenario.name}: not as expected", description=f"{scenario.objective}. {scenario.outcome_reason}", category=category,
            severity=severity, url=step.get("url") or scenario.page_url, steps=steps, expected="; ".join(scenario.expected_results) or scenario.objective, actual=scenario.outcome_reason,
            evidence={"type": "scenario", "detail": scenario.outcome_reason, "source": step.get("name", "")}, screenshot=scenario.screenshot, ceiling=CONFIRMED if confirmed else SUSPECTED,
        )
        defect.classification, defect.reason, defect.scenario_id = CONFIRMED if confirmed else SUSPECTED, reason, scenario.scenario_id
        defect.observations = 2 if scenario.reproduced else 1
        defect.confidence = 0.95 if confirmed and scenario.reproduced else 0.85 if confirmed else 0.5
        scenario.defect_ids.append(defect.defect_id)
        scenario.issue_class = defect.classification
        return defect

    def note_unresponsive_control(self, scenario: TestScenario, name: str, reason: str) -> None:
        """A step only succeeded through its alternative although the first way was carried out."""
        self._record(
            ("unresponsive", scenario.page_url, name), f"scenario {scenario.scenario_id}", title=f"{name}: no effect", description=f"The action had no effect; the same goal was reached another way. {reason}", category=DefectCategory.FUNCTIONAL,
            severity="low", url=scenario.page_url, steps=[f"Open {scenario.page_url}", name], expected="The control has the effect it announces", actual=reason, evidence={"type": "scenario", "detail": reason, "source": name}, ceiling=SUSPECTED,
        ).scenario_id = scenario.scenario_id

    # ------------------------------------------------------------------
    # Results
    # ------------------------------------------------------------------

    def _record(
        self, key: tuple, observation: str, *, title: str, description: str, category: DefectCategory, severity: str, url: str, steps: list[str], expected: str, actual: str,
        evidence: dict[str, str], screenshot: str = "", timestamp: str = "", ceiling: str = CONFIRMED,
    ) -> DefectRecord:
        visits = self._visits.setdefault(key, set())
        visits.add(observation)
        defect = self._defects.get(key)
        if defect is None:
            defect = self._defects[key] = DefectRecord(
                defect_id=f"BUG-{len(self._defects) + 1:03d}", title=title, description=description, category=category.value, severity=severity, classification=SUSPECTED, url=url, steps_to_reproduce=steps,
                expected=expected, actual=actual, evidence=[evidence], screenshot=screenshot, timestamp=timestamp or datetime.now(timezone.utc).isoformat(), affected_urls=[url] if url else [],
            )
        else:
            if url and url not in defect.affected_urls and len(defect.affected_urls) < 20:
                defect.affected_urls.append(url)
            if evidence not in defect.evidence and len(defect.evidence) < 6:
                defect.evidence.append(evidence)
            defect.screenshot = defect.screenshot or screenshot
        defect.observations = max(defect.observations, len(visits))
        repeated = defect.observations >= 2
        if ceiling == CONFIRMED and repeated:
            defect.classification, defect.confidence, defect.reason = CONFIRMED, 0.95, f"Observed {defect.observations} times independently."
        elif defect.classification != CONFIRMED:
            defect.confidence = 0.6 if repeated else 0.45
            defect.reason = "Observed repeatedly, but it does not prove an effect on visitors." if repeated else "Observed once."
        return defect

    def _other(self, kind: IssueClass, message: str, url: str) -> None:
        entry = {"class": kind.value, "message": message, "url": url}
        if entry not in self.other_issues and len(self.other_issues) < 100:
            self.other_issues.append(entry)

    def pages_to_recheck(self, site: SiteModel) -> list[PageUnderstanding]:
        """Pages with facts that were seen only once."""
        single = {d.url for k, d in self._defects.items() if k[0] in (*_RENDERING_SEVERITY, "accessibility", "page_error", "server_error", "missing_resource") and d.observations < 2}
        return [p for p in site.pages if p.url in single]

    def defects(self) -> list[DefectRecord]:
        return sorted(self._defects.values(), key=lambda d: (d.classification != CONFIRMED, _ORDER.get(d.severity, 3), d.defect_id))


def _numberless(url: str) -> str:
    return re.sub(r"\d+", "#", urldefrag(url)[0])


def _stable(message: str) -> str:
    """Drop the parts of a message that differ between occurrences."""
    return re.sub(r"\d+|0x[0-9a-f]+", "#", re.sub(r"https?://\S+", "", message.lower())).strip()[:160]


def to_finding(defect: DefectRecord) -> Finding:
    """Express a defect in the report's existing format."""
    cause, fix = _FIXES.get(defect.category, ("The implementation differs from what the interface promises.", "Compare the behaviour with the expected result and correct it."))
    confirmed = defect.classification == CONFIRMED
    evidence = [Evidence(kind=e["type"], detail=f"{e['detail']}{' (' + e['source'] + ')' if e.get('source') else ''}") for e in defect.evidence]
    if defect.screenshot:
        evidence.append(Evidence(kind="screenshot", path=defect.screenshot, detail="Page when the problem was observed"))
    return Finding(
        id=defect.defect_id, title=defect.title, severity=_SEVERITY[defect.severity], priority={"high": "P1", "medium": "P2", "low": "P3"}[defect.severity],
        module="site_navigation" if defect.category == DefectCategory.NAVIGATION.value else defect.category, steps_to_reproduce=defect.steps_to_reproduce, expected=defect.expected, actual=defect.actual,
        suggested_root_cause=cause, suggested_fix=fix, evidence=evidence, is_bug=confirmed, confidence=defect.confidence, category=defect.category, classification=defect.classification, reason=defect.reason,
    )
