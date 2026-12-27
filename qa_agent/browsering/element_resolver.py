"""Find the intended element on a live page, prove it is the right one, or find its equivalent.

A selector only says where an element *was*. The resolver keeps what the element *is* (role,
accessible name, field type, destination, surroundings) and uses that to

1. pick the first of several ranked locators that currently matches exactly the intended element;
2. refuse to act when a locator now points at something else;
3. score live candidates when every known locator is stale, accepting one only if it is clearly
   the same control and clearly better than the runner-up.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

from qa_agent.browsering.page_analyzer import descriptor_from_raw
from qa_agent.browsering.page_probe import DESCRIBE_SCRIPT
from qa_agent.core.site_models import ElementDescriptor
from qa_agent.logic.element_semantics import Risk, classify_element

IDENTITY_THRESHOLD = 0.55
EQUIVALENCE_THRESHOLD = 0.68
EQUIVALENCE_MARGIN = 0.08
_POLL_MS = 60
_SAME_WORDING = 0.4
_RISK_ORDER = {Risk.SAFE: 0, Risk.UNCERTAIN: 1, Risk.MUTATING: 2, Risk.PROHIBITED: 3}
_ENTRY_ROLES = {"textbox", "searchbox", "combobox", "spinbutton", "listbox", "checkbox", "radio", "slider"}


def _norm(text: str) -> str:
    return re.sub(r"[\W_]+", " ", (text or "").lower()).strip()


def text_similarity(a: str, b: str) -> float:
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ta, tb = set(a.split()), set(b.split())
    overlap = len(ta & tb) / len(ta | tb)
    contained = min(len(ta), len(tb)) >= 1 and (ta <= tb or tb <= ta)
    return max(overlap, SequenceMatcher(None, a, b).ratio() * 0.9, 0.75 if contained else 0.0)


def similarity(expected: ElementDescriptor, actual: dict[str, Any] | ElementDescriptor) -> float:
    """Weighted agreement between what was intended and what is there, from 0 to 1."""
    get = (lambda k: getattr(actual, k, "")) if isinstance(actual, ElementDescriptor) else (lambda k: actual.get(k, "") or "")
    total = score = 0.0

    def compare(weight: float, value: float | None) -> None:
        nonlocal total, score
        if value is not None:
            total += weight
            score += weight * value

    if (expected.role or get("role")) and (expected.semantic or get("role")):  # an inferred role is not in the markup
        same_role = expected.role == get("role")
        interchangeable = {expected.role, get("role")} in ({"button", "link"}, {"textbox", "searchbox"}, {"textbox", "combobox"}, {"checkbox", "switch"}, {"button", "tab"}, {"button", "menuitem"})
        compare(2.0, 1.0 if same_role else 0.6 if interchangeable else 0.0)
    if expected.name:
        compare(3.0, text_similarity(expected.name, get("name")))
    if expected.input_type and expected.tag == "input":
        compare(1.5, 1.0 if expected.input_type == get("input_type") else 0.0)
    if expected.href:
        compare(2.5, 1.0 if expected.href.rstrip("/") == str(get("href")).rstrip("/") else 0.0)
    for key, weight in (("name_attr", 1.5), ("test_id", 2.0), ("dom_id", 1.0), ("autocomplete", 1.0), ("placeholder", 1.0)):
        want = getattr(expected, key)
        if want:
            have = str(get(key))
            compare(weight if have else weight * 0.4, 1.0 if want == have else text_similarity(want, have) * 0.8)
    if expected.landmark:
        compare(0.7, 1.0 if expected.landmark == get("landmark") else 0.0)
    section = get("section")
    if expected.section and section:
        compare(0.7, text_similarity(expected.section, section))
    return round(score / total, 3) if total else 0.0


def meaning_change(expected: ElementDescriptor, found: ElementDescriptor) -> str:
    """Why ``found`` must not stand in for ``expected``, however similar its markup is.

    Pages reuse ids and positions. A control that is now called "Delete" is a different control even
    if it sits in the same place with the same id, so the wording has a veto.
    """
    if not expected.name or not found.name or _norm(expected.name) == _norm(found.name):
        return ""
    allowed = max(_RISK_ORDER.get(expected.risk, 0), _RISK_ORDER[classify_element(expected)[1]])
    if _RISK_ORDER[classify_element(found)[1]] > allowed:
        return f"'{found.name}' could do more than '{expected.name}'"
    if expected.role in _ENTRY_ROLES or (expected.href and expected.href == found.href) or (expected.controls and expected.controls == found.controls) or expected.pressed is not None:
        return ""
    return "" if text_similarity(expected.name, found.name) >= _SAME_WORDING else f"'{found.name}' does not mean '{expected.name}'"


@dataclass(slots=True)
class Resolution:
    locator: Any = None
    selector: str = ""
    strategy: str = ""
    identity: float = 0.0
    state: dict[str, Any] = field(default_factory=dict)
    problem: str = ""        # empty, absent, hidden, disabled, obscured, mismatch
    detail: str = ""
    waited_ms: float = 0.0
    tried: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.locator is not None and not self.problem


class ElementRegistry:
    """Remembers which described element each selector stands for."""

    def __init__(self) -> None:
        self._by_selector: dict[str, ElementDescriptor] = {}

    def register(self, element: ElementDescriptor) -> None:
        for candidate in element.locators:
            self._by_selector.setdefault(candidate.selector, element)

    def bind(self, selector: str, element: ElementDescriptor) -> None:
        self._by_selector[selector] = element

    def lookup(self, selector: str) -> ElementDescriptor | None:
        return self._by_selector.get(selector)

    def __len__(self) -> int:
        return len(self._by_selector)


class ElementResolver:
    """Resolve described elements against the current page."""

    def __init__(self, page: Any, registry: ElementRegistry) -> None:
        self.page = page
        self.registry = registry

    def resolve(self, selector: str, timeout_ms: int = 5000, for_input: bool = False, needs_visible: bool = True) -> Resolution | None:
        """Resolve a selector whose element is known; return ``None`` when it is not registered."""
        element = self.registry.lookup(selector)
        if element is None:
            return None
        ordered = [selector] + [c.selector for c in element.locators if c.selector != selector]
        started = time.perf_counter()
        deadline = started + timeout_ms / 1000.0
        last = Resolution(problem="absent", detail=f"No known locator for '{element.display_name}' matches the page.")
        while True:
            for candidate in ordered:
                attempt = self._try(candidate, element, needs_visible)
                attempt.tried = ordered
                if attempt.ok:
                    attempt.waited_ms = round((time.perf_counter() - started) * 1000, 1)
                    return attempt
                if attempt.problem != "absent":
                    last = attempt if last.problem in ("absent", "mismatch") or attempt.problem != "mismatch" else last
            if time.perf_counter() >= deadline:
                last.waited_ms = round((time.perf_counter() - started) * 1000, 1)
                last.tried = ordered
                return last
            self._pause()

    def _pause(self) -> None:
        # Condition polling, not a settling delay: each pass re-checks every known locator.
        try:
            self.page.wait_for_timeout(_POLL_MS)
        except Exception:
            time.sleep(_POLL_MS / 1000.0)

    def _try(self, selector: str, element: ElementDescriptor, needs_visible: bool) -> Resolution:
        try:
            matches = self.page.locator(selector)
            count = matches.count()
        except Exception as exc:
            return Resolution(problem="absent", detail=str(exc)[:160])
        if not count:
            return Resolution(problem="absent", detail=f"'{selector}' matches nothing.")
        best: Resolution | None = None
        for i in range(min(count, 4)):
            locator = matches.nth(i)
            try:
                state = locator.evaluate(DESCRIBE_SCRIPT, timeout=1000)
            except Exception:
                continue
            if not isinstance(state, dict):
                continue
            identity = similarity(element, state)
            current = Resolution(locator, selector, self._strategy(element, selector), identity, state)
            changed = meaning_change(element, descriptor_from_raw(state, element.element_id))
            if identity < IDENTITY_THRESHOLD or changed:
                current.problem = "mismatch"
                current.identity = min(identity, IDENTITY_THRESHOLD - 0.01)
                current.detail = f"Expected {element.role or element.tag} '{element.display_name}', found {state.get('role') or state.get('tag')} '{state.get('name', '')}'."
            elif needs_visible and not state.get("visible"):
                current.problem, current.detail = "hidden", f"'{element.display_name}' exists but is not visible."
            elif state.get("disabled"):
                current.problem, current.detail = "disabled", f"'{element.display_name}' is disabled."
            if current.ok:
                return current
            if best is None or current.identity > best.identity:
                best = current
        return best or Resolution(problem="absent", detail=f"'{selector}' could not be inspected.")

    @staticmethod
    def _strategy(element: ElementDescriptor, selector: str) -> str:
        return next((c.strategy for c in element.locators if c.selector == selector), "custom")


def rank_equivalents(expected: ElementDescriptor, candidates: list[ElementDescriptor]) -> list[dict[str, Any]]:
    """Score live elements as replacements for one that can no longer be found."""
    scored = []
    for candidate in candidates:
        if not candidate.visible or candidate.disabled or candidate.risk == Risk.PROHIBITED or meaning_change(expected, candidate):
            continue
        value = similarity(expected, candidate)
        if value >= EQUIVALENCE_THRESHOLD:
            scored.append((value, candidate))
    scored.sort(key=lambda item: -item[0])
    if len(scored) > 1 and scored[0][0] - scored[1][0] < EQUIVALENCE_MARGIN:
        same_target = expected.href and all(c.href == scored[0][1].href for _, c in scored[:2])
        if not same_target:
            return []  # two plausible answers means no answer
    return [
        {"selector": c.primary_selector, "score": v, "role": c.role, "name": c.name, "element": c,
         "alternatives": [loc.selector for loc in c.locators[1:3]]}
        for v, c in scored[:3]
    ]
