"""Derive test scenarios from what was observed on a website.

Every rule starts from a discovered element, form, behaviour or page and turns the promise it
makes (a link has a destination, a field declares a rule, a control says it expands something)
into an expected result. Nothing is generated for functionality that was not seen, and scenarios
that would need permission are kept as *blocked* with the reason instead of being dropped.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from urllib.parse import urljoin, urlparse

from qa_agent.core.models import Credentials
from qa_agent.core.site_models import (
    ElementDescriptor,
    FormModel,
    PageType,
    PageUnderstanding,
    ScenarioPolarity,
    ScenarioRisk,
    SiteModel,
    TestScenario,
)
from qa_agent.core.wording import counted
from qa_agent.logic.element_semantics import NEVER_SUBMITTED, Purpose, Risk, classify_field, is_file_url
from qa_agent.logic.form_data import FormDataFactory
from qa_agent.logic.overlay_policy import select_dismissal
from qa_agent.logic.safety import same_origin
from qa_agent.logic.scenario_workflow import EPHEMERAL, LOCATION, MUTATION, QUERY, SETUP, WorkflowDraft, expect
from qa_agent.logic.workflow_consistency import find_inconsistencies

NEGATIVE = ScenarioPolarity.NEGATIVE.value
_STOP_WORDS = {"about", "after", "all", "and", "are", "for", "from", "have", "home", "into", "more", "name", "page", "that", "the", "this", "with", "your", "you", "item", "items", "results"}


_FOCUS_PRIORITY = 3
_FILLER_WORDS = {"test", "check", "with", "that", "should", "page", "from", "when", "user", "into", "this", "verify"}


MAX_ALIKE = 3  # controls with the same place and markup, such as the entries of an FAQ


class ScenarioGenerator:
    """Creates scenarios for one explored site."""

    def __init__(self, site: SiteModel, allow_mutations: bool = False, credentials: Credentials | None = None, max_scenarios: int = 40, data: FormDataFactory | None = None, focus: list[str] | None = None) -> None:
        self.site = site
        self.focus = [f.strip() for f in focus or [] if f.strip()]
        self.focus_matches: dict[str, int] = {}
        self.allow_mutations = allow_mutations
        self.credentials = credentials if credentials and credentials.username and credentials.password else None
        self.max_scenarios = max_scenarios
        self.data = data or FormDataFactory()
        self.scenarios: list[TestScenario] = []
        self.rejected: list[dict[str, str]] = []
        self.sampled = 0  # controls left out because several of exactly their kind are tested
        self.dropped: list[TestScenario] = []
        self._signatures: set[tuple] = set()
        self._counters: Counter[str] = Counter()

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------

    def generate(self) -> list[TestScenario]:
        healthy = [p for p in self.site.pages if (p.http_status or 200) < 400 and p.classification.page_type != PageType.ERROR.value]
        rules: list[Callable[[PageUnderstanding], None]] = [
            self._page_loads, self._navigation, self._authentication, self._forms, self._form_steps, self._live_search, self._disclosures, self._tabs, self._dialogs, self._view_buttons,
            self._pagination, self._sorting, self._toggles,
        ]
        for page in healthy:
            for rule in rules:
                rule(page)
        if healthy:
            self._history(healthy)
            self._unknown_address(healthy[0])
            self._protected_pages()
        self._apply_focus()
        self.scenarios.sort(key=lambda s: (s.priority, s.scenario_id))
        runnable = [s for s in self.scenarios if not s.blocked_reason]
        keep = self._balanced(runnable)
        self.dropped = [s for s in runnable if s not in keep]
        blocked = [s for s in self.scenarios if s.blocked_reason][:25]
        self.scenarios = sorted(keep + blocked, key=lambda s: (s.priority, s.scenario_id))
        self._trace()
        return self.scenarios

    def _balanced(self, scenarios: list[TestScenario]) -> list[TestScenario]:
        """Within the limit, cover every category before adding more of the same."""
        if len(scenarios) <= self.max_scenarios:
            return list(scenarios)
        groups: dict[str, list[TestScenario]] = {}
        for scenario in scenarios:
            groups.setdefault(scenario.category, []).append(scenario)
        keep: list[TestScenario] = [s for s in scenarios if s.priority <= _FOCUS_PRIORITY][: self.max_scenarios]
        groups = {name: [s for s in group if s not in keep] for name, group in groups.items()}
        while len(keep) < self.max_scenarios:
            for group in groups.values():
                if group and len(keep) < self.max_scenarios:
                    keep.append(group.pop(0))
        return keep

    def _apply_focus(self) -> None:
        """Move scenarios to the front that concern what the tester asked for."""
        for phrase in self.focus:
            words = {w.rstrip("s") for w in re.findall(r"[^\W\d_]{4,}", phrase.lower())} - _FILLER_WORDS
            matched = [s for s in self.scenarios if words and any(w in f"{s.name} {s.category} {s.objective} {s.page_type} {s.page_url}".lower().replace("_", " ") for w in words)]
            self.focus_matches[phrase] = len(matched)
            for scenario in matched:
                scenario.priority = min(scenario.priority, _FOCUS_PRIORITY)

    def _trace(self) -> None:
        """Link capabilities to the scenarios that exercise them."""
        for entry in self.site.capabilities.values():
            ids = set(entry.get("element_ids", []))
            entry["scenario_ids"] = [s.scenario_id for s in self.scenarios if ids & {f"{s.page_url}|{e}" for e in s.source_element_ids}][:20]

    # ------------------------------------------------------------------
    # Shared construction
    # ------------------------------------------------------------------

    def _draft(self, category: str, page: PageUnderstanding, name: str, objective: str) -> WorkflowDraft:
        self._counters[category] += 1
        code = re.sub(r"[^A-Z]", "", category.upper())[:6]
        return WorkflowDraft(f"SCN-{code}-{self._counters[category]:03d}", name, objective, category, page, page.requires_auth)

    def _new(self, *signature: object) -> bool:
        """Whether an equivalent scenario does not exist yet."""
        if signature in self._signatures:
            return False
        self._signatures.add(signature)
        return True

    def _finish(
        self,
        draft: WorkflowDraft,
        results: list[str],
        *,
        priority: int,
        evidence: str,
        polarity: str = ScenarioPolarity.POSITIVE.value,
        strength: str = "strong",
        blocked: str = "",
        needs_permission: bool = False,
        side_effect: str = "none",
        reason: str = "",
        sources: list[str] | None = None,
    ) -> TestScenario | None:
        workflow = draft.build()
        page = draft.page
        alternatives = {a for s in workflow.steps.values() for a in s.alternative_step_ids}  # only used when a step cannot be carried out
        scenario = TestScenario(
            scenario_id=workflow.workflow_id, name=workflow.name, objective=workflow.objective, category=workflow.category, polarity=polarity,
            page_url=page.url, page_type=page.classification.page_type,
            preconditions=[f"The browser can open {page.url}"] + (["A signed-in session exists"] if page.requires_auth else []),
            required_state={"authenticated": page.requires_auth, "start_url": page.url},
            steps=[s.name for s in workflow.steps.values() if s.action is not None and s.step_id not in alternatives], expected_results=results,
            validation_criteria=list(dict.fromkeys(_describe(c) for s in workflow.steps.values() for c in s.expected_postconditions)),
            risk=ScenarioRisk("medium" if needs_permission else "low", side_effect, needs_permission, reason or ("may store data on the site" if needs_permission else "observes or navigates only")),
            priority=priority, expectation_strength=strength, source_element_ids=list(dict.fromkeys(draft.elements + (sources or []))), source_evidence=evidence, workflow=workflow,
        )
        if needs_permission and not self.allow_mutations and not blocked:
            blocked = "needs permission to change data (allow_mutations)"
        scenario.blocked_reason = blocked
        if not blocked:
            elements = {e.element_id: e for e in page.elements}
            elements.update({s["id"]: elements[s["control"]] for s in page.form_steps if s["control"] in elements})
            known = frozenset(c["selector"] for d in page.dialogs for c in d.controls) | frozenset(
                c["selector"] for b in page.behaviours for c in (b.get("dialog") or {}).get("controls", []))
            problems = find_inconsistencies(workflow, elements, signed_in_possible=self.credentials is not None or not page.requires_auth, known_selectors=known)
            if problems:
                self.rejected.append({"scenario_id": scenario.scenario_id, "name": scenario.name, "reason": "; ".join(problems[:3])})
                return None
        self.scenarios.append(scenario)
        return scenario

    # ------------------------------------------------------------------
    # Pages and navigation
    # ------------------------------------------------------------------

    def _page_loads(self, page: PageUnderstanding) -> None:
        if not self._new("load", page.route_template, page.requires_auth):
            return
        title = page.title or urlparse(page.url).path
        draft = self._draft("navigation", page, f'Page "{title}" loads', f"Confirm that {page.url} renders usable content without script errors")
        draft.open()
        draft.steps[draft.last].expected_postconditions.append(expect("no_page_errors"))
        draft.steps[draft.last].target_capability = "subject"
        self._finish(draft, ["The page responds successfully", "Visible content is rendered", "No uncaught script errors occur"], priority=10, evidence="page discovered during exploration")

    def _navigation(self, page: PageUnderstanding) -> None:
        explored = {p.url for p in self.site.pages}
        for el in page.elements:
            if el.purpose != Purpose.NAVIGATE or not el.visible or el.risk != Risk.SAFE or not el.name or el.frame:
                continue
            target = el.href or next((b["url_after"] for b in page.behaviours if b.get("element_id") == el.element_id and b.get("effect") == "navigates"), "")
            if not target or is_file_url(target) or not same_origin(target, self.site.base_url) or target.split("#")[0] == page.url.split("#")[0] and "#/" not in target:
                continue
            in_menu = el.landmark in ("navigation", "banner")
            if not self._new("nav", target, page.requires_auth) or (not in_menu and self._counters["navigation"] > 30):
                continue
            broken = next((c for c in self.site.link_checks if c.url == target and not c.ok), None)
            if el.opens_new_tab or broken:
                continue  # new tabs leave the page under test; broken links are reported from direct evidence
            draft = self._draft("navigation", page, f'Link "{el.display_name}" opens its destination', f"Confirm that following \"{el.display_name}\" leads to {target}")
            draft.open()
            draft.reveal(el)
            draft.act("click", el, expected=[expect("destination_reached", target, timeout_ms=8000), expect("page_ok", timeout_ms=6000)], side_effect=LOCATION)
            self._finish(draft, [f"The browser arrives at {target}", "The destination shows content"], priority=20 if in_menu else 24 if target in explored else 28,
                         evidence=f"link in {el.landmark or 'page content'} pointing to {target}")

    def _history(self, pages: list[PageUnderstanding]) -> None:
        for page in pages:
            link = next((e for e in page.elements if e.purpose == Purpose.NAVIGATE and e.visible and not e.revealed_by and e.risk == Risk.SAFE and e.href and not e.opens_new_tab
                         and any(p.url == e.href and p.url != page.url and p in pages for p in self.site.pages)), None)
            if link is None:
                continue
            draft = self._draft("history", page, "Browser back and forward restore the right pages", "Confirm that the browser history works across pages")
            draft.open()
            draft.act("click", link, expected=[expect("destination_reached", link.href, timeout_ms=8000)], side_effect=LOCATION, role=SETUP)
            draft.browse("go_back", "Go back", [expect("destination_reached", page.url, timeout_ms=6000), expect("page_ok")])
            draft.browse("go_forward", "Go forward", [expect("destination_reached", link.href, timeout_ms=6000), expect("page_ok")])
            self._finish(draft, ["Back returns to the first page with its content", "Forward returns to the second page"], priority=50, evidence="two linked pages were discovered")
            return

    def _unknown_address(self, page: PageUnderstanding) -> None:
        hashed = "#/" in "".join(p.url for p in self.site.pages)
        url = urljoin(self.site.base_url, "#/qa-unknown-page" if hashed else "qa-unknown-page")
        draft = self._draft("error_handling", page, "Unknown address is handled", "Confirm that an address that does not exist is reported to the visitor")
        draft.open(url, healthy=False)
        draft.steps[draft.last].expected_postconditions = [expect("error_communicated", url, timeout_ms=3000)]
        draft.steps[draft.last].target_capability = "subject"
        self._finish(draft, ["The visitor is told that the page does not exist", "The server does not fail"], priority=48, polarity=NEGATIVE, strength="weak", evidence="every site has addresses that do not exist")

    # ------------------------------------------------------------------
    # Sign-in and sessions
    # ------------------------------------------------------------------

    def _login_form(self, page: PageUnderstanding) -> tuple[FormModel, ElementDescriptor | None, ElementDescriptor, ElementDescriptor] | None:
        """The sign-in form of a page. Without a user field, the name was asked for in a step before."""
        for form in page.forms:
            fields = [e for e in (page.element(i) for i in form.field_ids) if e and e.visible]
            password = next((f for f in fields if f.input_type == "password"), None)
            user = next((f for f in fields if f.input_type not in ("password", "checkbox", "radio") and f.tag == "input"), None)
            submit = page.element(form.submit_id)
            if form.purpose == "login" and password and submit and (user or page.form_step(password.revealed_by)):
                return form, user, password, submit
        return None

    def _authentication(self, page: PageUnderstanding) -> None:
        found = self._login_form(page)
        if not found and not page.requires_auth and any(f.purpose == "identifier" for f in page.forms) and self._new("login"):
            draft = self._draft("authentication", page, "Sign in with valid credentials", "Confirm that a known user can sign in")
            draft.open()
            self._finish(draft, ["The signed-in area is shown"], priority=1, evidence="form that asks who is signing in", blocked="the password is asked for in a second step, which " + ("did not appear" if self.credentials else "needs credentials to be reached"))
        if not found or page.requires_auth or not self._new("login"):
            return
        form, user, password, submit = found
        absent = "" if self.credentials else "no credentials were supplied"
        draft = self._draft("authentication", page, "Sign in with valid credentials", "Confirm that a known user can sign in")
        draft.open()
        draft.reveal(user or password)
        if user:
            draft.act("fill", user, "{{credential:username}}", role=SETUP)
        draft.act("fill", password, "{{credential:password}}", role=SETUP)
        marker = self.credentials.authenticated_selector if self.credentials else ""
        draft.act("click", submit, expected=[expect("signed_in", marker, timeout_ms=10000)], side_effect=QUERY)
        self._finish(draft, ["The sign-in form disappears", "The signed-in area is shown"], priority=1, evidence="sign-in form with one password field", blocked=absent, side_effect="creates a session", reason="signs in with credentials supplied for this purpose")

        if user is None:
            return  # an invented name may be refused in the first step, and the supplied account must not be locked
        draft = self._draft("authentication", page, "Sign in with unknown credentials is refused", "Confirm that invented credentials are rejected with an explanation")
        draft.open()
        draft.reveal(user)
        draft.act("fill", user, self.data.valid(user) or f"qa_{self.data.token}", role=SETUP)
        draft.act("fill", password, f"Wrong-{self.data.token}-9!", role=SETUP)
        draft.act("click", submit, expected=[expect("sign_in_rejected", form.selector, timeout_ms=8000)], side_effect=QUERY)
        self._finish(draft, ["Access is refused", "The visitor is told why"], priority=2, polarity=NEGATIVE, evidence="sign-in form with one password field", blocked=absent, side_effect="one failed sign-in attempt", reason="uses an invented account, never the supplied one")

    def _protected_pages(self) -> None:
        for page in self.site.pages:
            if page.requires_auth and page.classification.page_type != PageType.LOGIN.value:
                draft = self._draft("session", page, f'"{page.title or page.url}" requires a session', f"Confirm that {page.url} is not shown without signing in")
                draft.requires_auth = False
                draft.open(healthy=False)
                draft.steps[draft.last].expected_postconditions = [expect("access_denied", page.url, timeout_ms=5000)]
                draft.steps[draft.last].target_capability = "subject"
                scenario = self._finish(draft, ["The page is not shown", "The visitor is asked to sign in or refused"], priority=15, polarity=NEGATIVE, strength="weak", evidence="page was only found after signing in")
                if scenario:
                    scenario.required_state["authenticated"] = False
                    scenario.preconditions = ["No session exists"]
                draft = self._draft("session", page, "The session survives a reload", "Confirm that the user stays signed in after reloading")
                draft.open()
                draft.browse("reload", "Reload the page", [expect("destination_reached", page.url, timeout_ms=6000), expect("page_ok")])
                self._finish(draft, ["The same page is shown again without signing in"], priority=16, evidence="page was only found after signing in")
                return

    # ------------------------------------------------------------------
    # Forms and search
    # ------------------------------------------------------------------

    def _forms(self, page: PageUnderstanding) -> None:
        for form in page.forms:
            fields = [e for e in (page.element(i) for i in form.field_ids) if e and e.visible and not e.disabled and e.revealed_by == form.revealed_by]
            submit = page.element(form.submit_id)
            signature = (form.purpose, form.action, tuple(sorted(f.name_attr or f.name for f in fields)))
            if not fields or not self._new("form", signature, page.requires_auth):
                continue
            if form.purpose == "search":
                self._search_form(page, form, fields, submit)
                continue
            if form.purpose == "destructive":
                self._blocked_form(page, form, submit, NEVER_SUBMITTED["destructive"])
                continue
            if form.purpose == "filter" and submit:
                self._filter_form(page, form, fields, submit)
                continue
            self._fields_accept_input(page, form, fields)
            if submit is None:
                continue
            if form.purpose in NEVER_SUBMITTED or submit.risk == Risk.PROHIBITED:
                # Not even with an empty form: a script may react to the click before the browser refuses it.
                self._blocked_form(page, form, submit, NEVER_SUBMITTED.get(form.purpose, NEVER_SUBMITTED["destructive"]))
                continue
            self._invalid_submissions(page, form, fields, submit)
            if form.purpose not in ("login", "identifier"):
                self._valid_submission(page, form, fields, submit)

    def _form_steps(self, page: PageUnderstanding) -> None:
        """Forms that continue in place: a step must not be left incomplete, and must lead on when complete."""
        steps = [s for s in page.form_steps if (control := page.element(s["control"])) is not None and control.purpose == Purpose.STEP_NEXT]
        for number, step in enumerate(steps, 1):
            control = page.element(step["control"])
            form = next((f for f in page.forms if f.index == control.form_index), None)
            if form is None or not self._new("form step", form.selector, number, page.route_template):
                continue
            title = form.name or page.title or "form"
            required = [f for f in (page.element(i) for i in step["values"]) if f is not None and f.required]
            if required:
                draft = self._draft("form_validation", page, f'Step {number} of "{title}" cannot be left empty', "Confirm that the form asks for missing information before it continues")
                draft.open()
                if step["previous"]:
                    draft.follow(step["previous"])
                draft.act("click", control, expected=[expect("form_rejected", form.selector, timeout_ms=3500)])
                self._finish(draft, ["The form stays on the step", "The problem is reported to the visitor"], priority=30, polarity=NEGATIVE, evidence=f"{counted(len(required), 'field')} of the step marked as required")
            if step is steps[-1]:
                shown = next((e for e in page.elements if e.revealed_by == step["id"] and e.locators), None)
                if shown is None:
                    continue
                draft = self._draft("multi_step_form", page, f'"{title}" leads through its {len(steps) + 1} steps', "Confirm that complete information leads to the last step")
                draft.open()
                draft.follow(step["id"], expected=[expect("state_changed"), expect("element_visible", shown.primary_selector)])
                self._finish(draft, ["Every step opens the next one", "Nothing is submitted"], priority=33, evidence=f"\"{control.display_name}\" revealed further parts of the form during exploration")

    def _label(self, page: PageUnderstanding, form: FormModel, submit: ElementDescriptor | None) -> str:
        return (submit.name if submit else "") or form.name or page.title or "form"

    def _fill(self, draft: WorkflowDraft, fields: list[ElementDescriptor], override: dict[str, str] | None = None, only_required: bool = False) -> tuple[list[ElementDescriptor], list[str]]:
        """Add steps that fill the fields. Returns the filled fields and those that cannot be filled."""
        override = override or {}
        filled, impossible, radios = [], [], set()
        for field in fields:
            if field.element_id not in override and only_required and not field.required:
                continue
            if field.input_type == "radio":
                if field.name_attr in radios:
                    continue
                radios.add(field.name_attr)
            value = override.get(field.element_id, self.data.valid(field))
            if value is None:
                if field.required:
                    impossible.append(field.display_name)
                continue
            if not filled:
                draft.reveal(field)
            action = "check" if field.input_type in ("checkbox", "radio") else "select" if field.tag == "select" else "fill"
            draft.act(action, field, "" if action == "check" else value, role=SETUP)
            filled.append(field)
        return filled, impossible

    def _fields_accept_input(self, page: PageUnderstanding, form: FormModel, fields: list[ElementDescriptor]) -> None:
        typed = [f for f in fields if f.tag in ("input", "textarea") and f.input_type not in ("checkbox", "radio", "password", "file", "range", "color") and self.data.valid(f)][:6]
        if not typed:
            return
        draft = self._draft("form_input", page, f'Fields of "{self._label(page, form, page.element(form.submit_id))}" accept input', "Confirm that the fields can be filled and keep their values")
        draft.open()
        draft.reveal(typed[0])
        for field in typed:
            value = self.data.valid(field) or ""
            draft.act("fill", field, value, expected=[expect("input_holds", field.primary_selector, value, timeout_ms=1500)])
        self._finish(draft, ["Every field keeps the entered value"], priority=55, evidence=f"{len(typed)} text fields in a {form.purpose} form")

    def _invalid_submissions(self, page: PageUnderstanding, form: FormModel, fields: list[ElementDescriptor], submit: ElementDescriptor) -> None:
        label = self._label(page, form, submit)
        native = not form.novalidate
        required = [f for f in fields if f.required]
        if page.form_step(submit.revealed_by):
            return  # each step validates itself

        def attempt(name: str, why: str, override: dict[str, str] | None, source: ElementDescriptor, evidence: str) -> None:
            draft = self._draft("form_validation", page, name, f"Confirm that the form refuses input when {why}")
            draft.open()
            if override is None:
                draft.reveal(submit)
            else:
                others = [f for f in fields if f.element_id == source.element_id or f.required]
                _, impossible = self._fill(draft, others, override)
                if impossible:
                    self._finish(draft, ["The site reports what is wrong and does not accept the data"], priority=60, evidence=evidence, polarity=NEGATIVE, blocked=f"required fields expect real-world data: {', '.join(impossible[:3])}", sources=[submit.element_id])
                    return
            conditions = [expect("form_rejected", form.selector, timeout_ms=3500)]
            if native:
                # The browser refuses the submission itself, so nothing can reach the server.
                draft.act("click", submit, expected=conditions, required=[expect("browser_will_refuse", form.selector, timeout_ms=1500)], side_effect=QUERY)
            else:
                draft.act("click", submit, expected=conditions, side_effect=MUTATION)
            self._finish(draft, ["The form is not processed", "The problem is reported to the visitor"], priority=30, polarity=NEGATIVE, evidence=evidence, needs_permission=not native,
                         side_effect="none: the browser blocks the submission" if native else "the site's own script decides whether data is sent")

        if required and (not native or not form.natively_valid_when_empty):
            attempt(f'Empty "{label}" is refused', "required fields are empty", None, required[0], f"{counted(len(required), 'field', ('is', 'are'))} marked as required")
        tested = 0
        for field in fields:
            bad = self.data.invalid(field)
            if bad is None or tested >= 3:
                continue
            tested += 1
            attempt(f'Invalid "{field.display_name}" is refused', f'"{field.display_name}" is wrong: {bad[1]}', {field.element_id: bad[0]}, field, f'"{field.display_name}" declares a rule')

    def _valid_submission(self, page: PageUnderstanding, form: FormModel, fields: list[ElementDescriptor], submit: ElementDescriptor) -> None:
        label = self._label(page, form, submit)
        category = {"registration": "registration", "create": "data_creation"}.get(form.purpose, "form_submission")
        draft = self._draft(category, page, f'Valid "{label}" is accepted', "Confirm that valid data is processed and acknowledged")
        draft.open()
        impossible: list[str] = []
        if page.form_step(submit.revealed_by):
            draft.reveal(submit)
        else:
            _, impossible = self._fill(draft, fields)
        read_only = form.method == "get" and form.method_declared
        draft.act("click", submit, expected=[expect("form_accepted", form.selector, timeout_ms=8000)], side_effect=QUERY if read_only else MUTATION)
        blocked = f"required fields expect real-world data: {', '.join(impossible[:3])}" if impossible else ""
        if submit.risk == Risk.PROHIBITED:
            blocked = "the submit control performs a payment or destructive action"
        self._finish(draft, ["The data is accepted", "The visitor sees a confirmation or the next page"], priority=35, evidence=f"{form.purpose} form with {len(fields)} fields", needs_permission=not read_only, blocked=blocked, side_effect="sends synthetic data to the site")

    def _blocked_form(self, page: PageUnderstanding, form: FormModel, submit: ElementDescriptor | None, reason: str) -> None:
        if submit is None:
            return
        draft = self._draft("form_submission", page, f'Submit "{self._label(page, form, submit)}"', "Submitting this form is outside what the agent may do")
        draft.open()
        self._finish(draft, ["Nothing is submitted; this has to be tested by a person"], priority=90, evidence=f"{form.purpose} form", blocked=reason, sources=[submit.element_id])

    def _filter_form(self, page: PageUnderstanding, form: FormModel, fields: list[ElementDescriptor], submit: ElementDescriptor) -> None:
        select = next((f for f in fields if f.tag == "select" and len(f.options) >= 2), None)
        collection = max(page.collections, key=lambda c: c.count, default=None)
        if select is None or collection is None or submit.risk == Risk.PROHIBITED:
            return
        option = next((o for o in reversed(select.options) if o.get("value") and not o.get("selected")), None)
        if option is None:
            return
        sorts = select.purpose == Purpose.SORT
        draft = self._draft("sorting" if sorts else "filtering", page, f'"{select.display_name}" changes the list', f"Confirm that choosing \"{option['label']}\" changes the displayed items")
        draft.open()
        draft.act("select", select, option["value"], role=SETUP)
        draft.act("click", submit, expected=[expect("items_reordered", collection.item_selector, timeout_ms=6000), expect("page_ok")], side_effect=QUERY)
        self._finish(draft, ["The items change", "The page keeps working"], priority=42, strength="weak", evidence=f"option \"{option['label']}\" next to a list of {collection.count} items")

    def _search_terms(self, page: PageUnderstanding) -> str:
        """A word that is known to occur in the site's own content."""
        pool: list[str] = []
        for source in [page, *self.site.pages]:
            for collection in source.collections:
                pool += collection.sample_texts
            if pool:
                break
        pool += [h["text"] for p in self.site.pages for h in p.headings if h.get("level", 1) > 1 or p is not page]
        for text in pool:
            for word in re.findall(r"[^\W\d_]{4,}", text):
                if word.lower() not in _STOP_WORDS:
                    return word
        return ""

    def _search_form(self, page: PageUnderstanding, form: FormModel, fields: list[ElementDescriptor], submit: ElementDescriptor | None) -> None:
        box = next((f for f in fields if f.purpose == Purpose.SEARCH_INPUT), fields[0])
        reads = form.method == "get" or not form.method_declared
        term = self._search_terms(page)
        for query, polarity, condition, name, results in (
            (term, "positive", "results_for", f'Search for "{term}" finds content', ["Results mention the search term"]),
            (f"zq{self.data.token}xw", NEGATIVE, "no_match_handled", "Search without matches is handled", ["The site stays usable", "No server error occurs"]),
        ):
            if not query:
                continue
            draft = self._draft("search", page, name, f'Confirm how the search behaves for "{query}"')
            draft.open()
            draft.reveal(box)
            draft.act("fill", box, query, role=SETUP)
            expected = [expect(condition, value=query, timeout_ms=6000)]
            listed = max(page.collections, key=lambda c: c.count, default=None)
            if polarity == "positive" and listed is not None and not box.frame:
                expected.append(expect("query_applied", listed.item_selector, query, timeout_ms=3000))
            if submit:
                primary = draft.act("click", submit, expected=expected, side_effect=QUERY)
                draft.act("press", box, "Enter", expected=expected, side_effect=QUERY, alternative_to=primary, name="Press Enter in the search field")
            else:
                draft.act("press", box, "Enter", expected=expected, side_effect=QUERY)
            self._finish(draft, results, priority=25, polarity=polarity, strength="weak" if polarity == "positive" else "strong", evidence="search form", needs_permission=not reads)

    def _live_search(self, page: PageUnderstanding) -> None:
        """Search boxes outside a form usually filter what is already on the page."""
        box = next((e for e in page.elements if e.purpose == Purpose.SEARCH_INPUT and e.form_index < 0 and not e.frame and e.visible and e.input_type != "password" and not e.readonly), None)
        if box is None or not page.collections or not self._new("live", box.name, page.route_template):
            return
        # Best is the list that reacted during exploration, otherwise the one that follows the box.
        reacted = next((b["collection"] for b in page.behaviours if b.get("element_id") == box.element_id and b.get("effect") == "filters"), "")
        after = [c for c in page.collections if box.bbox and c.top >= box.bbox[1] - 5]
        collection = next((c for c in page.collections if c.item_selector == reacted), None) or min(after or page.collections, key=lambda c: c.top)
        if not reacted and collection.count < 2:
            return
        term = next((w for t in collection.sample_texts for w in re.findall(r"[^\W\d_]{4,}", t) if w.lower() not in _STOP_WORDS), "")
        if not term:
            return
        draft = self._draft("search", page, f'"{box.display_name}" narrows the list', f'Confirm that typing "{term}" keeps only matching items')
        draft.open()
        draft.act("fill", box, term, expected=[expect("items_filtered", collection.item_selector, term, timeout_ms=5000)])
        self._finish(draft, ["Only items containing the term remain"], priority=26, strength="weak", evidence=f"search field above {collection.count} items")

    # ------------------------------------------------------------------
    # Interface behaviour
    # ------------------------------------------------------------------

    def _behaviour(self, page: PageUnderstanding, el: ElementDescriptor) -> dict:
        return next((b for b in page.behaviours if b.get("element_id") == el.element_id), {})

    def _disclosures(self, page: PageUnderstanding) -> None:
        alike: Counter[str] = Counter()
        for el in page.elements:
            if el.purpose not in (Purpose.DISCLOSURE, Purpose.MENU) or el.risk != Risk.SAFE or not el.visible or el.revealed_by or el.frame:
                continue
            if self._behaviour(page, el).get("effect") in ("navigates", "not_clickable", "opens_dialog"):
                continue
            place = el.landmark if el.landmark in ("navigation", "banner", "contentinfo") else page.route_template
            if not self._new("disclosure", el.role, el.name, place):
                continue
            pattern = re.sub(r":nth-[\w-]+\(\d+\)|#[\w-]*\d[\w-]*", "", next((c.selector for c in el.locators if c.strategy == "css"), el.element_id))
            alike[pattern] += 1
            if alike[pattern] > MAX_ALIKE:
                self.sampled += 1
                continue
            stateful = el.expanded is not None
            closes = el.role == "summary" or (stateful and bool(self._behaviour(page, el).get("reversible")))
            attribute = "open" if el.role == "summary" else "aria-expanded"
            draft = self._draft("disclosure" if el.purpose == Purpose.DISCLOSURE else "menus", page, f'"{el.display_name}" opens' + (" and closes" if closes and el.purpose == Purpose.DISCLOSURE else ""), f'Confirm that "{el.display_name}" reveals its content')
            draft.open()
            opened = [expect("state_changed")] + ([expect("control_state", el.primary_selector, not el.expanded, attribute)] if stateful else [])
            draft.act("click", el, expected=opened)
            if closes and el.purpose == Purpose.DISCLOSURE:
                draft.act("click", el, expected=[expect("control_state", el.primary_selector, bool(el.expanded), attribute)], name=f'Click "{el.display_name}" again')
            self._finish(draft, ["Hidden content becomes visible", "The control reports its state"], priority=40, evidence="control that announces an expandable section" if stateful else "control that opens a menu", strength="strong" if stateful else "weak")

    def _tabs(self, page: PageUnderstanding) -> None:
        tabs = [e for e in page.elements if e.purpose == Purpose.TAB and e.visible and not e.disabled and not e.revealed_by and not e.frame]
        for el in [t for t in tabs if not t.selected][:3]:
            if not self._new("tab", el.name, page.route_template):
                continue
            draft = self._draft("tabs", page, f'Tab "{el.display_name}" shows its panel', f'Confirm that selecting "{el.display_name}" switches the view')
            draft.open()
            conditions = [expect("state_changed")] + ([expect("control_state", el.primary_selector, True, "aria-selected")] if el.selected is not None else [])
            draft.act("click", el, expected=conditions)
            self._finish(draft, ["The tab becomes selected", "The displayed content changes"], priority=40, evidence=f"one of {len(tabs)} tabs")

    def _dialogs(self, page: PageUnderstanding) -> None:
        for behaviour in page.behaviours:
            el = page.element(behaviour.get("element_id", ""))
            if behaviour.get("effect") != "opens_dialog" or el is None or not self._new("dialog", el.name, page.route_template):
                continue
            dialog = behaviour["dialog"]
            draft = self._draft("dialogs", page, f'"{el.display_name}" opens a dialog that can be closed', "Confirm that the dialog opens and that the visitor can leave it")
            draft.open()
            uncertain = el.risk != Risk.SAFE
            draft.act("click", el, expected=[expect("dialog_open", dialog["selector"])], side_effect=MUTATION if uncertain else EPHEMERAL)
            closed = [expect("dialog_open", dialog["selector"], False)]
            control = select_dismissal(dialog["controls"])
            if control:
                primary = draft.act("click", control["selector"], expected=closed, name=f"Close the dialog with \"{control.get('text') or control.get('aria_label')}\"")
                draft.act("press", "Escape", expected=closed, alternative_to=primary, name="Press Escape")
            else:
                draft.act("press", "Escape", expected=closed, name="Press Escape")
            self._finish(draft, ["The dialog appears", "The dialog closes and the page is usable again"], priority=40, evidence=f"\"{el.display_name}\" opened a dialog during exploration", needs_permission=uncertain, strength="strong" if control else "weak")

    def _view_buttons(self, page: PageUnderstanding) -> None:
        """Buttons that only show something, when no more specific scenario covers them."""
        for behaviour in page.behaviours:
            el = page.element(behaviour.get("element_id", ""))
            if el is None or el.purpose != Purpose.VIEW or el.risk != Risk.SAFE or el.frame or el.revealed_by or behaviour["effect"] not in ("none", "reveals", "changes_content"):
                continue
            if not self._new("view", el.name, page.route_template):
                continue
            changes = behaviour["effect"] != "none"
            draft = self._draft("controls", page, f'"{el.display_name}" works' if changes else f'"{el.display_name}" causes no script error', "Confirm that the button does its work without failing")
            draft.open()
            draft.act("click", el, expected=[expect("no_page_errors"), *([expect("state_changed")] if changes else [])])
            self._finish(draft, ["No script fails", *(["The page shows something else"] if changes else [])], priority=41, evidence="button that shows something" + ("" if changes else "; no visible effect was observed during exploration"))

    def _pagination(self, page: PageUnderstanding) -> None:
        collection = max(page.collections, key=lambda c: c.count, default=None)
        for el in page.elements:
            if el.purpose not in (Purpose.PAGE_NEXT, Purpose.LOAD_MORE) or not el.visible or el.disabled or el.frame or not self._new("paging", el.purpose, page.route_template.split("?")[0]):
                continue
            more = el.purpose == Purpose.LOAD_MORE
            draft = self._draft("pagination", page, f'"{el.display_name}" shows further items', "Confirm that more content can be reached")
            draft.open()
            if collection is not None:
                conditions = [expect("items_added" if more else "items_reordered", collection.item_selector, timeout_ms=6000)]
            else:
                conditions = [expect("state_changed", value=["content", "url"], timeout_ms=6000)]
            draft.act("click", el, expected=conditions + [expect("page_ok")], side_effect=LOCATION if el.href else EPHEMERAL)
            self._finish(draft, ["Additional items are shown"], priority=38, evidence="pagination control next to a list")
        if page.infinite_scroll and self._new("scroll", page.route_template):
            behaviour = next(b for b in page.behaviours if b.get("effect") == "loads_more")
            draft = self._draft("pagination", page, "Scrolling loads further items", "Confirm that the list grows when the visitor reaches its end")
            draft.open()
            draft.browse("scroll_to_end", "Scroll to the end of the page", [expect("items_added", behaviour["collection"], timeout_ms=6000)])
            self._finish(draft, ["More items appear"], priority=38, evidence=f"the list grew from {behaviour['before']} to {behaviour['after']} items during exploration")

    def _sorting(self, page: PageUnderstanding) -> None:
        for collection in page.collections:
            if collection.count < 2 or not collection.sortable_ids:
                continue
            el = page.element(collection.sortable_ids[-1])
            if el is None or el.risk == Risk.PROHIBITED or not self._new("sort", el.name, page.route_template):
                continue
            draft = self._draft("sorting", page, f'Sorting by "{el.display_name}" reorders the table', "Confirm that the column header changes the order of the rows")
            draft.open()
            # One click may keep an order that is already sorted; the second one must reverse it.
            draft.act("click", el, expected=[expect("page_ok")], role=SETUP)
            draft.act("click", el, expected=[expect("items_reordered", collection.item_selector)], name=f'Click "{el.display_name}" again')
            self._finish(draft, ["The rows change their order"], priority=42, evidence="column header with a sort control", strength="weak")

    def _toggles(self, page: PageUnderstanding) -> None:
        for el in page.elements:
            if el.purpose != Purpose.TOGGLE or el.input_type != "checkbox" or el.form_index >= 0 or not el.visible or el.disabled or el.checked is None or el.frame:
                continue
            if not self._new("toggle", el.name, page.route_template):
                continue
            draft = self._draft("controls", page, f'"{el.display_name}" can be switched and restored', "Confirm that the checkbox reacts and returns to its original state")
            draft.open()
            first, second = ("uncheck", "check") if el.checked else ("check", "uncheck")
            draft.act(first, el, expected=[expect("control_state", el.primary_selector, not el.checked, "checked")], name=f'Switch "{el.display_name}"')
            draft.act(second, el, expected=[expect("control_state", el.primary_selector, el.checked, "checked")], name=f'Restore "{el.display_name}"')
            self._finish(draft, ["The checkbox changes", "The original state is restored"], priority=52, evidence="checkbox outside a form")


_CONDITION_TEXT = {
    "destination_reached": "The address is {target}", "page_ok": "The page renders content and reports no error", "no_page_errors": "No uncaught script error occurs",
    "state_changed": "The page visibly changes", "control_state": "The control reports {note} = {value}", "error_communicated": "The missing page is reported",
    "signed_in": "The sign-in form is gone", "sign_in_rejected": "The form reports why access was refused", "access_denied": "The content is not shown",
    "form_rejected": "The form reports the problem and is not processed", "form_accepted": "The form confirms that the data was processed", "input_holds": "The field keeps its value",
    "items_reordered": "The listed items change", "items_added": "The number of items grows", "items_filtered": "Every remaining item matches", "results_for": "The results mention the term",
    "query_applied": "The list reflects the search", "element_visible": "The next part of the form is visible",
    "no_match_handled": "The page explains or survives an empty result",
}


def _describe(condition) -> str:
    if condition.condition_type == "dialog_open":
        return "A dialog is visible" if condition.expected_value else "No dialog is visible"
    text = _CONDITION_TEXT.get(condition.condition_type, condition.condition_type)
    return text.format(target=condition.target, note=condition.description, value=str(condition.expected_value).lower())


def sensitive_fields(page: PageUnderstanding) -> list[str]:
    """Fields that must never receive invented data."""
    return [e.display_name for e in page.elements if e.tag == "input" and classify_field(e).sensitive]
