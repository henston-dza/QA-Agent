"""The stages of an autonomous test: explore, sign in, generate, execute, verify.

Each stage works on what the previous one observed. The pipeline keeps its state on the instance, so
a run that is cancelled or runs out of time still reports everything it had learned until then.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from qa_agent.browsering.screenshots import count_evidence
from qa_agent.browsering.sessions import BrowserSession, BrowserSessions
from qa_agent.browsering.site_explorer import SiteExplorer
from qa_agent.core.models import RunRequest
from qa_agent.core.site_models import ScenarioOutcome, SiteModel, TestScenario
from qa_agent.core.wording import counted
from qa_agent.logic.defect_classifier import DefectClassifier
from qa_agent.logic.form_data import FormDataFactory
from qa_agent.logic.network_guard import SIGN_IN
from qa_agent.logic.run_control import RunControl
from qa_agent.logic.safety import same_origin
from qa_agent.logic.scenario_generator import ScenarioGenerator
from qa_agent.logic.scenario_runner import ScenarioRunner
from qa_agent.logic.site_capabilities import summarise_capabilities

logger = logging.getLogger(__name__)

# Exploration may use this share of the time budget, so that scenarios always get their turn.
_EXPLORATION_SHARE = 0.4
_MAX_RECHECKED_PAGES = 6


class SiteTestPipeline:
    """One autonomous test of one website."""

    def __init__(self, request: RunRequest, sessions: BrowserSessions, control: RunControl, *, run_id: str, execution_id: str, evidence_dir: Path | None = None) -> None:
        self.request = request
        self.sessions = sessions
        self.control = control
        self.site = SiteModel(base_url=request.url)
        self.classifier = DefectClassifier(request.url)
        self.scenarios: list[TestScenario] = []
        self.rejected_scenarios: list[dict[str, str]] = []
        self.dropped_scenarios = 0
        self.start_html = ""
        self.sign_in_status = "not_requested"
        self.notes: list[str] = []
        self.timings: dict[str, float] = {}
        self._data = FormDataFactory()
        self._evidence_dir = evidence_dir
        self._pages_reported = 0
        budget = max(30, int(request.timeout_seconds or 300))
        now = time.monotonic()
        self._explore_until = now + budget * _EXPLORATION_SHARE
        self._deadline = now + budget
        credentials = request.credentials
        self._credentials = credentials if credentials and credentials.username and credentials.password else None
        self.runner = ScenarioRunner(
            self.site, sessions, self.classifier, control, run_id=run_id, execution_id=execution_id, db_url=request.db_url, credentials=self._credentials, evidence_dir=evidence_dir, deadline=self._deadline,
        )

    @property
    def start_status(self) -> int | None:
        return self.site.pages[0].http_status if self.site.pages else None

    @property
    def unavailable_reason(self) -> str:
        """Why the target could not be tested; empty when there is at least one usable page."""
        if not self.site.pages:
            checks = [c.error for c in self.site.link_checks if c.error]
            return checks[0] if checks else "; ".join(e["reason"] for e in self.site.not_explored[:1]) or "The target did not deliver a page."
        if all((p.http_status or 200) >= 400 for p in self.site.pages):
            return f"The start page answered HTTP {self.start_status}."
        return ""

    def run(self) -> None:
        self._timed("exploration", self.explore)
        if self.unavailable_reason:
            return
        self._timed("sign_in", self.sign_in)
        self._timed("generation", self.generate)
        self._timed("execution", lambda: self.runner.run(self.scenarios))
        self._timed("verification", self.verify)

    def _timed(self, name: str, stage) -> None:
        started = time.perf_counter()
        try:
            stage()
        finally:
            self.timings[f"{name}_s"] = round(time.perf_counter() - started, 2)

    # ------------------------------------------------------------------
    # Stages
    # ------------------------------------------------------------------

    def _explorer(self, session: BrowserSession) -> SiteExplorer:
        def checkpoint(message: str, **facts: Any) -> None:
            self._report_findings()
            self.control.checkpoint(message, **facts)

        return SiteExplorer(
            session.page, self.request.url, session.guard, max_pages=self.request.max_pages, max_depth=self.request.max_depth, deadline=self._explore_until, evidence_dir=self._evidence_dir,
            allow_mutations=self.request.allow_mutations, checkpoint=checkpoint, excluded_paths=tuple(self.request.excluded_paths), data=self._data,
        )

    def _report_findings(self) -> None:
        """Pass on what exploration has found so far. Only new pages can change it."""
        if len(self.site.pages) == self._pages_reported:
            return
        self._pages_reported = len(self.site.pages)
        summarise_capabilities(self.site)
        self.control.update(pages_explored=self._pages_reported, capabilities={n: e["count"] for n, e in self.site.capabilities.items()}, evidence=count_evidence(self._evidence_dir))

    def explore(self) -> None:
        self.control.checkpoint(f"Opening {self.request.url}", stage="exploring", current_page=self.request.url)
        session = self.sessions.main
        explorer = self._explorer(session)
        try:
            explorer.explore(self.request.url, self.site)
            self._report_findings()
            if not self.unavailable_reason:
                self.control.checkpoint("Checking links", current_page="")
                explorer.verify_links(self.site)
                explorer.recheck_links(self.site)
        finally:
            self.start_html = explorer.start_html
            self._observe(session, 0, "exploration", 0)
            self.classifier.observe_links(self.site.link_checks, self.site)
            summarise_capabilities(self.site)
        self.control.update(defects=len(self.classifier.defects()))

    def _observe(self, session: BrowserSession, mark: int, label: str, first_page: int) -> None:
        self.classifier.observe_events(session.guard.events_since(mark), label)
        for page in self.site.pages[first_page:]:
            self.classifier.observe_page(page, label)

    def sign_in(self) -> None:
        """Sign in with the supplied account and explore what is only visible afterwards.

        The sign-in is the regular scenario, so it is tested and used in one go.
        """
        if self._credentials is None:
            return
        self._reach_password_step()
        scenario = next((s for s in self._generator().generate() if s.category == "authentication" and s.polarity == "positive"), None)
        if scenario is None or scenario.blocked_reason:
            self.sign_in_status = "no_form_found"
            self.notes.append("Credentials were supplied, but no usable sign-in form was found. Only public pages were tested.")
            return
        if not self.sessions.isolated:
            self.sign_in_status = "not_possible"
            self.notes.append("Signing in needs a separate browser session, which the supplied page does not allow. Only public pages were tested.")
            return
        self.control.checkpoint("Signing in with the supplied account")
        session = self.runner.sign_in(scenario)
        self.scenarios.append(scenario)  # also when it failed: repeating it could lock the account
        if session is None:
            self.sign_in_status = "failed"
            self.notes.append(f"Signing in did not succeed; check the supplied credentials. {scenario.outcome_reason} Only public pages were tested.")
            return
        self.sign_in_status = "succeeded"
        landing = session.page.url if same_origin(session.page.url, self.request.url) else self.request.url
        gated = [e["url"] for e in self.site.not_explored if e.get("reason") == "requires sign-in"]
        first, mark = len(self.site.pages), session.guard.mark()
        # The protected area gets its own share of the budget; public pages may have used up theirs.
        self._explore_until = max(self._explore_until, min(self._deadline, time.monotonic() + (self._deadline - time.monotonic()) * _EXPLORATION_SHARE))
        try:
            self._explorer(session).explore(landing, self.site, extra_urls=gated, authenticated=True)
        finally:
            self._observe(session, mark, "signed-in exploration", first)
            reached = {p.url for p in self.site.pages}
            self.site.not_explored = [e for e in self.site.not_explored if e["url"] not in reached]
            self._report_findings()
            summarise_capabilities(self.site)

    def _reach_password_step(self) -> None:
        """Some sites ask for the name first and show the password field only afterwards."""
        if self._credentials is None or not self.sessions.isolated or any(f.purpose == "login" for p in self.site.pages for f in p.forms):
            return
        page, form = next(((p, f) for p in self.site.pages for f in p.forms if f.purpose == "identifier" and not f.frame), (None, None))
        if page is None or form is None:
            return
        self.control.checkpoint("Looking for the password step of the sign-in")
        session = self.sessions.open()
        try:
            with session.guard.authorize_submissions(SIGN_IN, limit=1):
                self._explorer(session).reach_password(page, form, self._credentials.username)
        finally:
            self.sessions.release(session)
            summarise_capabilities(self.site)

    def _generator(self) -> ScenarioGenerator:
        return ScenarioGenerator(self.site, self.request.allow_mutations, self._credentials, data=self._data, focus=[*self.request.test_priorities, *self.request.expected_workflows])

    def generate(self) -> None:
        self.control.checkpoint("Deriving scenarios from what was found", stage="generating")
        generator = self._generator()
        executed = {(s.category, s.name): s for s in self.scenarios}
        self.scenarios = [executed.get((s.category, s.name), s) for s in generator.generate()]
        self.rejected_scenarios, self.dropped_scenarios = generator.rejected, len(generator.dropped) + generator.sampled
        for phrase, matches in generator.focus_matches.items():
            found = f"{counted(matches, 'scenario', ('was', 'were'))} moved to the front." if matches else "nothing on the website matched, so no scenario could be derived for it."
            self.notes.append(f'Focus "{phrase}": {found}')
        self.runner.report_plan(self.scenarios)

    def verify(self) -> None:
        """Look a second time at everything that was seen only once."""
        pages = self.classifier.pages_to_recheck(self.site)[:_MAX_RECHECKED_PAGES]
        if not pages:
            return
        self.control.checkpoint(f"Confirming observations on {len(pages)} pages", stage="verifying")
        for page in pages:
            if time.monotonic() >= self._deadline:
                self.notes.append("Some observations could not be confirmed because the time budget was used up; they are reported as suspected.")
                return
            session = self.sessions.signed_in if page.requires_auth else self.sessions.open()
            if session is None:
                continue
            try:
                self.control.checkpoint(f"Confirming observations on {page.url}", current_page=page.url)
                mark = session.guard.mark()
                again = self._explorer(session).reopen(page.url)
                self.classifier.observe_events(session.guard.events_since(mark), "confirmation visit")
                if again is not None:
                    self.classifier.observe_page(again, "confirmation visit", known_only=True)
            finally:
                self.sessions.release(session)

    # ------------------------------------------------------------------
    # Facts for the report
    # ------------------------------------------------------------------

    def outcome_counts(self) -> dict[str, int]:
        counts = {o.value: 0 for o in ScenarioOutcome}
        for scenario in self.scenarios:
            counts[scenario.outcome] += 1
        return counts
