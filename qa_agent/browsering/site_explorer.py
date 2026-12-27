"""Bounded, side-effect-free exploration of a website from a single URL.

The explorer builds a :class:`SiteModel`: which pages exist, what is on them, how they connect,
and what only becomes visible after interaction. It only performs actions whose nature is evident
from the interface (following links, opening menus, tabs, disclosures and dialogs), always under
the network guard, and always within page, depth, time and interaction limits.
"""
from __future__ import annotations

import hashlib
import logging
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urldefrag, urlparse

from qa_agent.browsering.interactivity import wait_until_interactive
from qa_agent.browsering.page_analyzer import (
    PageAnalyzer,
    fingerprint_changes,
    page_fingerprint,
    route_template,
    wait_until_settled,
)
from qa_agent.browsering.screenshots import take_screenshot
from qa_agent.core.site_models import (
    ElementDescriptor,
    FormModel,
    LinkCheck,
    PageType,
    PageUnderstanding,
    SiteModel,
)
from qa_agent.logic.element_semantics import Purpose, Risk, is_file_url, is_prohibited_url
from qa_agent.logic.form_data import FormDataFactory
from qa_agent.logic.overlay_policy import select_dismissal
from qa_agent.logic.safety import canonical_url, is_excluded_path, resolve_url, same_origin, validate_network_target_safety

logger = logging.getLogger("qa_agent.site_explorer")

MAX_PAGES_PER_TEMPLATE = 2
MAX_PROBES_PER_PAGE = 10
MAX_PROBES_PER_SITE = 45
MAX_LINK_CHECKS = 80
MAX_FORM_STEPS = 6
_REVEALING = {Purpose.DISCLOSURE, Purpose.MENU, Purpose.DIALOG_OPEN, Purpose.TAB, Purpose.VIEW}


class SiteExplorer:
    """Explores one website and records what it finds."""

    def __init__(
        self,
        page: Any,
        base_url: str,
        guard: Any,
        analyzer: PageAnalyzer | None = None,
        *,
        max_pages: int = 15,
        max_depth: int = 2,
        deadline: float | None = None,
        evidence_dir: Path | None = None,
        allow_mutations: bool = False,
        navigation_timeout_ms: int = 20000,
        checkpoint: Callable[..., None] | None = None,
        excluded_paths: tuple[str, ...] = (),
        data: FormDataFactory | None = None,
    ) -> None:
        self.page = page
        self.base_url = base_url
        self.guard = guard
        self.analyzer = analyzer or PageAnalyzer(base_url)
        self.max_pages = max_pages
        self.max_depth = max_depth
        self.deadline = deadline
        self.evidence_dir = evidence_dir
        self.allow_mutations = allow_mutations
        self.navigation_timeout_ms = navigation_timeout_ms
        self.checkpoint = checkpoint or (lambda message, **facts: None)
        self.excluded_paths = excluded_paths
        self.data = data or FormDataFactory()
        self.start_html = ""
        self._probed: set[tuple[str, str, str]] = set()
        self._probe_count = 0
        self._shots = 0

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------

    def explore(self, start_url: str, site: SiteModel | None = None, extra_urls: list[str] | None = None, authenticated: bool = False) -> SiteModel:
        started = time.perf_counter()
        site = site or SiteModel(base_url=self.base_url)
        known = {canonical_url(p.url) for p in site.pages if not authenticated or p.requires_auth}
        queue: list[tuple[int, int, str, str]] = []
        order = 0
        seen: set[str] = set()

        def enqueue(url: str, depth: int, via: str, weight: int = 5) -> None:
            nonlocal order
            key = canonical_url(url)
            if key in seen or key in known:
                return
            seen.add(key)
            order += 1
            queue.append((depth * 100 + weight, order, url, via))

        enqueue(start_url, 0, "", 0)
        for url in extra_urls or []:
            enqueue(url, 1, "previously required sign-in", 1)
        templates: Counter[str] = Counter(p.route_template for p in site.pages if p.requires_auth == authenticated)
        limit = len(site.pages) + self.max_pages
        site.stop_reason = "all reachable pages within limits were explored"

        while queue:
            if len(site.pages) >= limit:
                site.stop_reason = f"page limit reached ({self.max_pages})"
                break
            if self._out_of_time():
                site.stop_reason = "exploration time budget used"
                break
            queue.sort()
            priority, _, url, via = queue.pop(0)
            depth = priority // 100
            template = route_template(url)
            if templates[template] >= MAX_PAGES_PER_TEMPLATE and depth > 0:
                self._skip(site, url, f"same page template as {template}, already sampled {MAX_PAGES_PER_TEMPLATE} times")
                continue
            self.checkpoint(f"Exploring page {len(site.pages) + 1}: {url}", current_page=url)
            understanding = self.visit(url, site, depth, via)
            if understanding is None:
                continue
            final = canonical_url(understanding.url)
            if any(canonical_url(p.url) == final and p.requires_auth == authenticated for p in site.pages):
                continue
            understanding.requires_auth = authenticated and not any(
                canonical_url(p.url) == final and p.signature == understanding.signature for p in site.pages
            )
            known.add(final)
            templates[understanding.route_template] += 1
            site.pages.append(understanding)
            if via:
                self._edge(site, via, understanding.url)
            if understanding.classification.page_type == PageType.LOGIN.value and final != canonical_url(url) and not authenticated:
                self._skip(site, url, "requires sign-in")
            for target, weight in self._outgoing(understanding, site):
                if depth + 1 > self.max_depth:
                    if canonical_url(target) not in seen | known:
                        self._skip(site, target, f"beyond maximum depth ({self.max_depth})")
                    continue
                enqueue(target, depth + 1, understanding.url, weight)

        for _, _, url, _ in sorted(queue):
            self._skip(site, url, site.stop_reason)
        self._finish(site)
        site.duration_ms = round(site.duration_ms + (time.perf_counter() - started) * 1000, 1)
        return site

    # ------------------------------------------------------------------
    # Visiting a page
    # ------------------------------------------------------------------

    def visit(self, url: str, site: SiteModel, depth: int = 0, via: str = "") -> PageUnderstanding | None:
        started = time.perf_counter()
        status = self._goto(url)
        if status == -1:
            self._skip(site, url, "navigation failed")
            site.link_checks.append(LinkCheck(url, 0, False, self._last_error, via, checked=True))
            return None
        load_ms = round((time.perf_counter() - started) * 1000, 1)
        settled = wait_until_settled(self.page, 6000, pending=self.guard.pending_data_requests)
        if not same_origin(self.page.url, self.base_url):
            self._skip(site, url, "left the authorized origin")
            return None
        if not site.pages:
            self.start_html = self._html()
        model = self.analyzer.analyze(self.page, status)
        if model.dialogs:
            model = self._clear_initial_overlay(model, site, status)
        for el in model.elements:
            if el.href and is_excluded_path(el.href, self.excluded_paths) and same_origin(el.href, self.base_url):
                el.risk = Risk.PROHIBITED
        model.depth, model.reached_via, model.load_ms, model.settled = depth, via, load_ms, settled["settled"]
        model.screenshot = model.screenshot or self._screenshot(f"page_{len(site.pages) + 1:02d}")
        site.link_checks.append(LinkCheck(url, status or 200, (status or 200) < 400, source_url=via))
        if (status or 200) < 400:
            self._probe_infinite_scroll(model)
            self._probe_hidden_functionality(model, site)
            self._probe_form_steps(model, site)
            self._probe_live_search(model)
        return model

    def _goto(self, url: str) -> int | None:
        """Navigate; return the HTTP status, ``None`` for in-document routes, or -1 on failure."""
        self._last_error = ""
        self.guard.last_document_status = None
        for attempt in range(2):
            try:
                response = self.page.goto(url, wait_until="domcontentloaded", timeout=self.navigation_timeout_ms)
                return response.status if response is not None else self.guard.last_document_status
            except Exception as exc:
                self._last_error = str(exc).splitlines()[0][:200]
                if "interrupted by another navigation" in self._last_error and attempt == 0:
                    try:
                        self.page.wait_for_load_state("domcontentloaded", timeout=5000)
                    except Exception:
                        pass
                    continue
                break
        return -1

    def _clear_initial_overlay(self, model: PageUnderstanding, site: SiteModel, status: int | None) -> PageUnderstanding:
        """Close cookie notices and pop-ups that cover the page, using only unambiguous controls."""
        for _ in range(2):
            blocking = [d for d in model.dialogs if d.modal or d.viewport_ratio >= 0.04]
            if not blocking:
                return model
            dialog = blocking[0]
            control = select_dismissal(dialog.controls)
            try:
                if control:
                    way_out = self.page.locator(control["selector"]).first
                    wait_until_interactive(self.page, way_out)
                    way_out.click(timeout=1500)
                    how = control.get("text") or control.get("aria_label") or "close control"
                elif dialog.modal:
                    self.page.keyboard.press("Escape")
                    how = "Escape key"
                else:
                    return model
            except Exception:
                return model
            wait_until_settled(self.page, 1500, 120)
            after = self.analyzer.analyze(self.page, status)
            if len(after.dialogs) >= len(model.dialogs) and any(d.selector == dialog.selector for d in after.dialogs):
                site.not_explored.append({"url": model.url, "reason": f"overlay '{dialog.title[:60]}' has no safe dismissal control"})
                return model
            site.dismissed_overlays.append({"url": model.url, "title": dialog.title, "control": how})
            model = after
        return model

    def reopen(self, url: str) -> PageUnderstanding | None:
        """Load a page again and analyse it from scratch, to confirm what was seen before."""
        status = self._goto(url)
        if status == -1:
            return None
        wait_until_settled(self.page, 6000, pending=self.guard.pending_data_requests)
        model = self.analyzer.analyze(self.page, status, reuse=False)
        model.screenshot = self._screenshot(f"recheck_{hashlib.sha1(url.encode()).hexdigest()[:10]}")
        return model

    def recheck_links(self, site: SiteModel) -> None:
        """Request links again that failed once, so a passing hiccup is not reported as broken."""
        api = getattr(getattr(self.page, "context", None), "request", None)
        for check in site.link_checks:
            if check.ok or not check.checked or check.attempts > 1 or api is None or check.status in (401, 403, 429):
                continue
            again = self._request_status(api, urldefrag(check.url)[0])
            check.attempts += 1
            check.ok, check.status, check.error = again.ok, again.status or check.status, again.error

    # ------------------------------------------------------------------
    # Hidden functionality
    # ------------------------------------------------------------------

    def _probe_hidden_functionality(self, model: PageUnderstanding, site: SiteModel) -> None:
        origin = self.page.url
        for el in self._probe_candidates(model):
            if self._out_of_time() or self._probe_count >= MAX_PROBES_PER_SITE:
                return
            self.checkpoint(f"Checking what '{el.display_name[:40]}' reveals")
            self._probe_count += 1
            behaviour = self._probe(el, model)
            if behaviour:
                model.behaviours.append(behaviour)
            if not self._restore(origin, model, el, behaviour):
                return

    def _probe_candidates(self, model: PageUnderstanding) -> list[ElementDescriptor]:
        chosen = []
        for el in model.elements:
            if not el.visible or el.disabled or el.occluded or el.frame or not el.locators:
                continue
            is_view = el.purpose in _REVEALING and el.risk == Risk.SAFE and el.role != "link"
            is_nav_button = el.purpose == Purpose.NAVIGATE and el.risk == Risk.SAFE and not el.href
            is_authorized_opener = self.allow_mutations and el.purpose in (Purpose.CREATE, Purpose.EDIT) and el.risk == Risk.UNCERTAIN and el.form_index < 0
            if not (is_view or is_nav_button or is_authorized_opener):
                continue
            if el.purpose == Purpose.TAB and el.selected:
                continue
            if el.purpose == Purpose.DISCLOSURE and el.expanded:
                continue
            shared = el.landmark in ("navigation", "banner", "contentinfo")
            key = (el.role, el.name, el.landmark if shared else f"{model.route_template}|{'item' if el.list_index >= 0 or el.table_index >= 0 else el.element_id}")
            if key in self._probed:
                continue
            self._probed.add(key)
            chosen.append(el)
            if len(chosen) >= MAX_PROBES_PER_PAGE:
                break
        return chosen

    def _probe(self, el: ElementDescriptor, model: PageUnderstanding) -> dict[str, Any] | None:
        target = self.page.locator(el.primary_selector).first
        reacts = wait_until_interactive(self.page, target)
        before = page_fingerprint(self.page)
        mark = self.guard.mark()
        try:
            target.click(timeout=1500)
        except Exception as exc:
            return {"element_id": el.element_id, "trigger": el.display_name, "effect": "not_clickable", "detail": str(exc).splitlines()[0][:160]}
        wait_until_settled(self.page, 2000, 150, pending=self.guard.pending_data_requests)
        changes = fingerprint_changes(before, page_fingerprint(self.page))
        behaviour: dict[str, Any] = {
            "element_id": el.element_id, "trigger": el.display_name, "purpose": el.purpose, "changes": changes,
            "url_after": self.page.url, "handled": reacts, "revealed_elements": 0, "revealed_forms": 0, "effect": "none",
            "blocked_requests": sum(1 for e in self.guard.events_since(mark) if e.kind == "policy_block"),
        }
        if self.page.url != model.url and same_origin(self.page.url, self.base_url):
            behaviour["effect"] = "navigates"
            return behaviour
        if not changes:
            return behaviour
        after = self.analyzer.analyze(self.page, model.http_status)
        new_dialogs = after.dialogs if len(after.dialogs) > len(model.dialogs) else []
        added = self._merge_revealed(model, after, el)
        behaviour["revealed_elements"], behaviour["revealed_forms"] = added
        if new_dialogs:
            dialog = new_dialogs[0]
            behaviour.update(effect="opens_dialog", dialog=dialog.to_dict(), dismissal=(select_dismissal(dialog.controls) or {}).get("selector", ""))
        elif added[0]:
            behaviour["effect"] = "reveals"
        else:
            behaviour["effect"] = "changes_content"
        if el.expanded is not None and not new_dialogs:
            behaviour["reversible"] = self._closes_again(el)
        return behaviour

    # ------------------------------------------------------------------
    # Forms that continue in place
    # ------------------------------------------------------------------

    def _probe_form_steps(self, model: PageUnderstanding, site: SiteModel) -> None:
        """Walk through multi-step forms with synthetic data, without submitting them."""
        origin = self.page.url
        for form in list(model.forms):
            control = next((e for e in model.elements if e.purpose == Purpose.STEP_NEXT and e.form_index == form.index and e.visible and not e.disabled and not e.revealed_by and not e.frame), None)
            if control is None or form.purpose in ("login", "identifier", "registration", "payment", "destructive", "password_change", "search") or self._out_of_time():
                continue
            self.checkpoint(f"Following the steps of '{form.name[:40] or model.title[:40]}'")
            previous = ""
            for _ in range(MAX_FORM_STEPS):
                values = self._values_for(model, form, previous)
                if values is None:
                    self._skip(site, model.url, f"later steps of the form need real-world data before \"{control.display_name}\"")
                    break
                step = self.advance_form(model, control, values, previous)
                if step is None:
                    break
                previous = step["id"]
            self._restore(origin, model, control, {"effect": "changed"})

    def _values_for(self, model: PageUnderstanding, form: FormModel, revealed_by: str) -> dict[str, str] | None:
        """Synthetic values for the fields of one step; ``None`` when a required one cannot be invented."""
        values: dict[str, str] = {}
        groups: set[str] = set()
        for field in (model.element(i) for i in form.field_ids):
            if field is None or not field.visible or field.disabled or field.revealed_by != revealed_by:
                continue
            if field.input_type == "radio" and field.name_attr in groups:
                continue
            groups.add(field.name_attr if field.input_type == "radio" else "")
            value = self.data.valid(field)
            if value is not None:
                values[field.element_id] = value
            elif field.required:
                return None
        return values

    def advance_form(self, model: PageUnderstanding, control: ElementDescriptor, values: dict[str, str], previous: str = "", secrets: dict[str, str] | None = None) -> dict[str, Any] | None:
        """Fill the visible step, continue, and add what appears to the page model.

        ``secrets`` maps placeholders to real values, so that the recorded step never contains them.
        """
        try:
            for element_id, value in values.items():
                field = model.element(element_id)
                target = self.page.locator(field.primary_selector).first
                if field.input_type in ("checkbox", "radio"):
                    target.check(timeout=1500)
                elif field.tag == "select":
                    target.select_option(value, timeout=1500)
                else:
                    target.fill((secrets or {}).get(value, value), timeout=1500)
            button = self.page.locator(control.primary_selector).first
            wait_until_interactive(self.page, button)
            button.click(timeout=1500)
        except Exception as exc:
            logger.debug("Form step could not be completed: %s", str(exc).splitlines()[0])
            return None
        wait_until_settled(self.page, 4000, 150, pending=self.guard.pending_data_requests)
        if not same_origin(self.page.url, self.base_url):
            return None
        step = {"id": f"step:{len(model.form_steps) + 1}", "control": control.element_id, "values": dict(values), "previous": previous}
        step["revealed"], _ = self._merge_revealed(model, self.analyzer.analyze(self.page, model.http_status), ElementDescriptor(step["id"]))
        if not step["revealed"]:
            return None
        model.form_steps.append(step)
        return step

    def reach_password(self, model: PageUnderstanding, form: FormModel, username: str) -> bool:
        """Complete the first half of a two-step sign-in, so that the password field becomes known."""
        control = model.element(form.submit_id)
        field = next((f for f in (model.element(i) for i in form.field_ids) if f is not None and f.input_type not in ("checkbox", "radio")), None)
        if control is None or field is None or self._goto(model.url) == -1:
            return False
        wait_until_settled(self.page, 6000, pending=self.guard.pending_data_requests)
        placeholder = "{{credential:username}}"
        step = self.advance_form(model, control, {field.element_id: placeholder}, secrets={placeholder: username})
        return step is not None and any(e.input_type == "password" and e.revealed_by == step["id"] for e in model.elements)

    def _closes_again(self, el: ElementDescriptor) -> bool:
        """Whether an expandable control also collapses. Not every one does, so it is observed."""
        locator = self.page.locator(el.primary_selector).first
        read = "(e) => e.localName === 'summary' ? String(!!(e.closest('details') || {}).open) : e.getAttribute('aria-expanded')"
        try:
            opened = locator.evaluate(read, timeout=800)
            locator.click(timeout=1200)
            wait_until_settled(self.page, 1200, 120)
            return opened is not None and locator.evaluate(read, timeout=800) != opened
        except Exception:
            return False

    @staticmethod
    def _merge_revealed(model: PageUnderstanding, after: PageUnderstanding, trigger: ElementDescriptor) -> tuple[int, int]:
        """Add newly visible elements and forms to the page model, remembering how to reach them."""
        known = {(e.primary_selector, e.role, e.name) for e in model.elements if e.visible}
        hidden = {(e.primary_selector, e.role, e.name): e for e in model.elements if not e.visible}
        id_map: dict[str, str] = {}
        added = 0
        for el in after.elements:
            key = (el.primary_selector, el.role, el.name)
            if not el.visible or key in known:
                continue
            original_id = el.element_id
            if key in hidden:
                target = hidden[key]
                target.visible, target.revealed_by, target.occluded = True, trigger.element_id, False
                target.locators, target.risk, target.purpose = el.locators, el.risk, el.purpose
                target.dialog_index = el.dialog_index
                id_map[original_id] = target.element_id
            else:
                el.element_id = f"{trigger.element_id}.{original_id}"
                el.revealed_by = trigger.element_id
                model.elements.append(el)
                id_map[original_id] = el.element_id
            known.add(key)
            added += 1
        forms = 0
        existing = {f.selector for f in model.forms if any((model.element(i) and model.element(i).visible and not model.element(i).revealed_by) for i in f.field_ids)}
        for form in after.forms:
            current = next((f for f in model.forms if f.selector == form.selector), None)
            if current is not None and form.selector in existing:  # a later step of a form that is already known
                current.field_ids += [id_map[i] for i in form.field_ids if i in id_map and id_map[i] not in current.field_ids]
                current.required_field_ids += [id_map[i] for i in form.required_field_ids if i in id_map and id_map[i] not in current.required_field_ids]
                current.submit_id = current.submit_id or id_map.get(form.submit_id, "")
            if form.selector in existing or not any(i in id_map for i in form.field_ids):
                continue
            form.field_ids = [id_map.get(i, i) for i in form.field_ids if i in id_map]
            form.required_field_ids = [id_map[i] for i in form.required_field_ids if i in id_map]
            form.submit_id = id_map.get(form.submit_id, "")
            form.revealed_by = trigger.element_id
            model.forms = [f for f in model.forms if f.selector != form.selector] + [form]
            forms += 1
        return added, forms

    def _restore(self, origin: str, model: PageUnderstanding, el: ElementDescriptor, behaviour: dict[str, Any] | None) -> bool:
        """Return the page to its initial state so the next probe starts clean."""
        effect = (behaviour or {}).get("effect", "none")
        if effect in ("none", "not_clickable") and self.page.url == origin:
            return True
        status = self._goto(origin)
        if status == -1:
            return False
        if urldefrag(origin)[1]:
            try:  # hash routes do not reload on goto
                self.page.reload(wait_until="domcontentloaded", timeout=self.navigation_timeout_ms)
            except Exception:
                return False
        wait_until_settled(self.page, 4000, 150, pending=self.guard.pending_data_requests)
        probe = self.analyzer.analyze(self.page, status)
        if probe.dialogs and any(d.modal for d in probe.dialogs) and not any(d.modal for d in model.dialogs):
            self._clear_initial_overlay(probe, SiteModel(self.base_url), status)
        return True

    def _probe_live_search(self, model: PageUnderstanding) -> None:
        """Learn which list a search box outside a form belongs to, by looking for a word that cannot match."""
        box = next((e for e in model.elements if e.purpose == Purpose.SEARCH_INPUT and e.form_index < 0 and e.visible and not (e.frame or e.readonly or e.disabled or e.revealed_by)), None)
        if box is None or not model.collections or self._out_of_time() or ("search", box.name, model.route_template) in self._probed:
            return
        self._probed.add(("search", box.name, model.route_template))
        origin = self.page.url
        try:
            field = self.page.locator(box.primary_selector).first
            before = [self.page.locator(c.item_selector).count() for c in model.collections]
            wait_until_interactive(self.page, field)
            field.fill("zqxjvk", timeout=1500)
            wait_until_settled(self.page, 2500, 350, pending=self.guard.pending_data_requests)
            visible = [self.page.locator(f"{c.item_selector} >> visible=true").count() for c in model.collections]
            field.fill("", timeout=1500)
            wait_until_settled(self.page, 2500, 200, pending=self.guard.pending_data_requests)
        except Exception as exc:
            logger.debug("Search box could not be tried: %s", str(exc).splitlines()[0])
            self._restore(origin, model, box, {"effect": "changed"})
            return
        reduced = [(b - v, c) for c, b, v in zip(model.collections, before, visible) if v < b]
        if reduced:
            _, collection = max(reduced, key=lambda pair: pair[0])
            model.behaviours.append({"element_id": box.element_id, "trigger": box.display_name, "effect": "filters", "collection": collection.item_selector})
        if self.page.url != origin:
            self._restore(origin, model, box, {"effect": "changed"})

    def _probe_infinite_scroll(self, model: PageUnderstanding) -> None:
        candidates = [c for c in model.collections if c.kind != "table" and c.count >= 4]
        if not candidates or any(e.purpose in (Purpose.PAGE_NEXT, Purpose.LOAD_MORE) for e in model.elements):
            return
        target = max(candidates, key=lambda c: c.count)
        try:
            before = self.page.locator(target.item_selector).count()
            self.page.evaluate("() => window.scrollTo(0, document.documentElement.scrollHeight)")
            wait_until_settled(self.page, 2000, 300, pending=self.guard.pending_data_requests)
            after = self.page.locator(target.item_selector).count()
            self.page.evaluate("() => window.scrollTo(0, 0)")
        except Exception:
            return
        if after > before:
            model.infinite_scroll = True
            model.behaviours.append({"element_id": "", "trigger": "scroll to bottom", "effect": "loads_more", "collection": target.item_selector, "before": before, "after": after})

    # ------------------------------------------------------------------
    # Links
    # ------------------------------------------------------------------

    def _outgoing(self, model: PageUnderstanding, site: SiteModel) -> list[tuple[str, int]]:
        targets: dict[str, int] = {}
        for el in model.elements:
            if el.role != "link" or not el.href.startswith(("http://", "https://")):
                continue
            url = self._normalize(el.href)
            if not same_origin(url, self.base_url):
                self._skip(site, url, "external origin, not contacted")
                continue
            if is_excluded_path(url, self.excluded_paths):
                self._skip(site, url, "excluded by the tester")
                continue
            if is_prohibited_url(url) or el.risk == Risk.PROHIBITED:
                self._skip(site, url, "would end the session or change data")
                continue
            if el.download:
                self._skip(site, url, "file download")
                continue
            if el.purpose == Purpose.IN_PAGE_ANCHOR or canonical_url(url) == canonical_url(model.url):
                continue
            if is_file_url(url):
                continue  # its address is still checked together with the other links
            weight = 1 if el.landmark in ("navigation", "banner") else 3 if el.landmark in ("main", "") else 6
            if el.purpose in (Purpose.PAGE_NEXT, Purpose.PAGE_PREVIOUS, Purpose.PAGE_NUMBER):
                weight = 8
            targets[url] = min(weight, targets.get(url, 99))
        for behaviour in model.behaviours:
            if behaviour.get("effect") == "navigates":
                targets.setdefault(behaviour["url_after"], 2)
        for url in targets:
            self._edge(site, model.url, url)
        return list(targets.items())

    @staticmethod
    def _normalize(url: str) -> str:
        base, fragment = urldefrag(url)
        return f"{base}#{fragment}" if fragment.startswith(("/", "!/")) else base

    @staticmethod
    def _edge(site: SiteModel, source: str, target: str) -> None:
        edge = [source, target]
        if source != target and edge not in site.navigation_graph and len(site.navigation_graph) < 400:
            site.navigation_graph.append(edge)

    def verify_links(self, site: SiteModel, limit: int = MAX_LINK_CHECKS) -> None:
        """Request internal links that were not visited, to find broken ones without rendering them."""
        done = {canonical_url(c.url) for c in site.link_checks}
        sources: dict[str, tuple[str, str]] = {}
        for page in site.pages:
            for el in page.elements:
                if el.role == "link" and el.href.startswith(("http://", "https://")) and el.risk != Risk.PROHIBITED:
                    url = self._normalize(el.href)
                    if same_origin(url, self.base_url) and not is_prohibited_url(url) and el.purpose != Purpose.IN_PAGE_ANCHOR:
                        sources.setdefault(url, (page.url, el.display_name))
        for check in site.link_checks:
            if not check.link_text and check.url in sources:
                check.source_url = check.source_url or sources[check.url][0]
                check.link_text = sources[check.url][1]
        api = getattr(getattr(self.page, "context", None), "request", None)
        checked = 0
        for url, (source, text) in sources.items():
            if canonical_url(url) in done or urlparse(url).fragment:
                continue
            if api is None or checked >= limit or self._out_of_time():
                site.link_checks.append(LinkCheck(url, source_url=source, link_text=text, checked=False, error="not checked: limit reached"))
                continue
            checked += 1
            if checked % 10 == 1:
                self.checkpoint(f"Checking internal links ({checked})", current_page="")
            result = self._request_status(api, url)
            if not result.ok and result.status not in (401, 403):
                again = self._request_status(api, url)
                result.attempts = 2
                if again.ok:
                    result = again
            result.source_url, result.link_text = source, text
            site.link_checks.append(result)

    def _request_status(self, api: Any, url: str) -> LinkCheck:
        """GET a URL, validating every redirect hop because API requests bypass page routing."""
        current = url
        try:
            for _ in range(8):
                allowed, reason = validate_network_target_safety(current, self.guard.allow_loopback)
                if not allowed or not same_origin(current, self.base_url) or is_prohibited_url(current) or is_excluded_path(current, self.excluded_paths):
                    return LinkCheck(url, 0, True, "redirects outside the authorized scope" if allowed else reason, checked=False)
                response = api.get(current, max_redirects=0, timeout=8000)
                status = response.status
                location = response.headers.get("location", "")
                response.dispose()
                if 300 <= status < 400 and location:
                    current = resolve_url(current, location)
                    continue
                return LinkCheck(url, status, status < 400)
            return LinkCheck(url, 0, False, "redirect loop")
        except Exception as exc:
            return LinkCheck(url, 0, False, str(exc).splitlines()[0][:160])

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _finish(self, site: SiteModel) -> None:
        site.analyses_reused = self.analyzer.reused
        site.frameworks = sorted({f for p in site.pages for f in p.frameworks})
        documents = {urldefrag(p.url)[0] for p in site.pages}
        hash_routes = {p.url for p in site.pages if urlparse(p.url).fragment.startswith(("/", "!/"))}
        client_routes = any(b.get("effect") == "navigates" for p in site.pages for b in p.behaviours)
        site.is_spa = bool(hash_routes) or (bool({"react", "vue", "angular", "next", "nuxt", "svelte"} & set(site.frameworks)) and (client_routes or len(documents) > 1))
        for page in site.pages:
            for frame in page.frames:
                if frame.get("visible") and not frame.get("analysed"):
                    self._skip(site, frame.get("src") or page.url, "embedded frame of another website is not analysed")
            if page.truncated:
                self._skip(site, page.url, "page exceeds the analysis size limit; only the first elements were considered")

    @staticmethod
    def _skip(site: SiteModel, url: str, reason: str) -> None:
        entry = {"url": url, "reason": reason}
        if entry not in site.not_explored and len(site.not_explored) < 150:
            site.not_explored.append(entry)

    def _out_of_time(self) -> bool:
        return self.deadline is not None and time.monotonic() >= self.deadline

    def _html(self) -> str:
        try:
            return self.page.content()
        except Exception:
            return ""

    def _screenshot(self, name: str) -> str:
        if self.evidence_dir is None or self._shots >= 60:
            return ""
        path = self.evidence_dir / f"{name}.png"
        try:
            take_screenshot(self.page, path)
        except Exception:
            return ""
        self._shots += 1
        return str(path)
