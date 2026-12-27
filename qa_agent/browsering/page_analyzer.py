"""Turn a live Playwright page into a structured :class:`PageUnderstanding`.

One read-only script pass collects DOM structure, computed accessibility semantics, geometry and
runtime state together, so relationships (field ↔ form ↔ submit control, control ↔ dialog) come
from the rendered page rather than from raw HTML guesses.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any
from urllib.parse import urlparse

from qa_agent.browsering.page_probe import ANALYZE_SCRIPT, FINGERPRINT_SCRIPT, FRAME_SCRIPT, SETTLE_SCRIPT
from qa_agent.core.site_models import (
    CollectionModel,
    DialogModel,
    ElementDescriptor,
    FormModel,
    LocatorCandidate,
    PageUnderstanding,
)
from qa_agent.logic.element_semantics import classify_element, classify_form, moves_between_steps
from qa_agent.logic.page_classifier import classify_page
from qa_agent.logic.safety import same_origin

logger = logging.getLogger("qa_agent.page_analyzer")

# Roles whose accessible name Playwright's role engine computes the same way we do.
_ROLE_ENGINE = {
    "button", "link", "tab", "menuitem", "menuitemcheckbox", "menuitemradio", "checkbox", "radio", "switch",
    "combobox", "textbox", "searchbox", "slider", "spinbutton", "listbox", "treeitem",
}
_LANDMARK_ROLES = {"navigation", "main", "complementary", "contentinfo", "banner", "search", "dialog", "tablist", "menu", "toolbar"}
# Joins the selector of a frame with a selector inside it; Playwright follows the pair like one selector.
FRAME_JOINT = " >> internal:control=enter-frame >> "
_MAX_FRAMES = 3
_REQUIRED_MARK = re.compile(r"^\s*\*|\*\s*:?\s*$")
_ID_SEGMENT = re.compile(r"^(?:\d+|[0-9a-f]{8,}|[0-9a-f-]{32,36}|.*\d{3,}.*)$", re.IGNORECASE)


def wait_until_settled(page: Any, max_ms: int = 4000, quiet_ms: int = 250, pending: Any = None) -> dict[str, Any]:
    """Wait for the page to stop changing, driven by DOM mutations rather than a fixed delay.

    ``pending`` is an optional callable returning the number of in-flight data requests; when it
    is positive the wait continues, because the response is likely to change the page again.
    """
    result: dict[str, Any] = {"settled": False, "loading": False, "elapsed": 0, "mutations": 0}
    budget = max_ms
    while budget > 0:
        try:
            outcome = page.evaluate(SETTLE_SCRIPT, {"quietMs": quiet_ms, "maxMs": budget})
        except Exception as exc:
            # A navigation destroys the execution context; wait for the new document instead.
            if "context" not in str(exc).lower() and "navigat" not in str(exc).lower():
                return result
            try:
                page.wait_for_load_state("domcontentloaded", timeout=max(500, budget))
            except Exception:
                return result
            budget -= 200
            continue
        if not isinstance(outcome, dict):
            return result
        result["elapsed"] += outcome.get("elapsed", 0)
        result["mutations"] += outcome.get("mutations", 0)
        result["loading"] = bool(outcome.get("loading"))
        result["settled"] = bool(outcome.get("settled"))
        budget -= max(outcome.get("elapsed", 0), 50)
        if not result["settled"] or pending is None or not pending():
            return result
    return result


def document_of(page: Any, selector: str) -> tuple[Any, str]:
    """The document that contains an element, and the element's selector within that document."""
    if FRAME_JOINT not in (selector or ""):
        return page, selector
    frame, inner = selector.rsplit(FRAME_JOINT, 1)
    return page.locator(frame).first.element_handle(timeout=2000).content_frame(), inner


def page_fingerprint(page: Any, selector: str = "") -> dict[str, Any]:
    """Cheap summary of user-perceivable state, for "did anything happen?" comparisons."""
    try:
        value = page.evaluate(FINGERPRINT_SCRIPT, selector or None)
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def fingerprint_changes(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """Name the aspects that differ between two fingerprints."""
    if not before or not after:
        return []
    names = {"url": "url", "text": "content", "state": "control state", "count": "visible controls", "value_state": "field values", "dialogs": "dialogs"}
    return [label for key, label in names.items() if before.get(key) != after.get(key)]


def route_template(url: str) -> str:
    """Collapse identifiers so ``/items/42`` and ``/items/43`` share one template."""
    parsed = urlparse(url)
    fragment = parsed.fragment if parsed.fragment.startswith(("/", "!/")) else ""
    path = (parsed.path or "/") + (f"#{fragment.split('?', 1)[0]}" if fragment else "")
    parts = ["{id}" if part and _ID_SEGMENT.match(re.sub(r"\.\w{2,4}$", "", part)) else part for part in path.split("/")]
    keys = sorted({p.split("=", 1)[0] for p in parsed.query.split("&") if p})
    return "/".join(parts) + ("?" + "&".join(keys) if keys else "")


def _quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _css_attr(name: str, value: str) -> str:
    return f'[{name}={_quote(value)}]'


def build_locators(raw: dict[str, Any]) -> list[LocatorCandidate]:
    """Rank ways to address an element: accessible semantics first, structure last."""
    out: list[LocatorCandidate] = []
    role, name, tag = raw.get("role", ""), raw.get("name", ""), raw.get("tag", "")
    if role in _ROLE_ENGINE and raw.get("semantic", True) and name and len(name) < 118:
        role_selector = f"role={role}[name={_quote(name)}]"
        if raw.get("role_name_count") == 1:
            out.append(LocatorCandidate("role", role_selector, True))
        elif raw.get("landmark") in _LANDMARK_ROLES and raw.get("landmark_role_name_count") == 1:
            out.append(LocatorCandidate("role", f"role={raw['landmark']} >> {role_selector}", True))
    if raw.get("test_id") and raw.get("test_id_count") == 1:
        value = _quote(raw["test_id"])
        attrs = ",".join(f"[{a}={value}]" for a in ("data-testid", "data-test-id", "data-test", "data-cy", "data-qa"))
        out.append(LocatorCandidate("test_id", f":is({attrs})", True))
    if raw.get("id_unique"):
        out.append(LocatorCandidate("id", f"#{raw['dom_id']}" if re.match(r"^[A-Za-z_][\w-]*$", raw["dom_id"]) else _css_attr("id", raw["dom_id"]), True))
    if raw.get("name_unique"):
        out.append(LocatorCandidate("name", f"{tag}{_css_attr('name', raw['name_attr'])}", True))
    if raw.get("placeholder") and raw.get("placeholder_count") == 1 and len(raw["placeholder"]) < 118:
        out.append(LocatorCandidate("placeholder", f"{tag}{_css_attr('placeholder', raw['placeholder'])}", True))
    if not raw.get("semantic", True) and raw.get("text") and len(raw["text"]) < 60:
        out.append(LocatorCandidate("text", f"text={_quote(raw['text'])}", False))
    if raw.get("css"):
        out.append(LocatorCandidate("css", raw["css"], True))
    if role in ("button", "link") and raw.get("text") and len(raw["text"]) < 60 and '"' not in raw["text"]:
        out.append(LocatorCandidate("xpath", f'xpath=//{tag}[normalize-space(.)="{raw["text"]}"]', False))
    return out


_DESCRIPTOR_FIELDS = set(ElementDescriptor.__dataclass_fields__) - {"locators", "element_id", "purpose", "risk", "revealed_by", "frame", "options"}


def descriptor_from_raw(raw: dict[str, Any], element_id: str) -> ElementDescriptor:
    el = ElementDescriptor(element_id=element_id, **{k: v for k, v in raw.items() if k in _DESCRIPTOR_FIELDS and v is not None})
    el.options = [o for o in raw.get("options") or [] if not o.get("disabled")]
    el.locators = build_locators(raw)
    if el.tag in ("input", "select", "textarea") and _REQUIRED_MARK.search(el.label):
        el.required = True  # announced to visitors, enforced by the site's own script
    return el


class PageAnalyzer:
    """Analyses rendered pages and reuses results for content that has not changed."""

    def __init__(self, base_url: str = "", max_elements: int = 260) -> None:
        self.base_url = base_url
        self.max_elements = max_elements
        self._cache: dict[tuple[str, str], PageUnderstanding] = {}
        self.reused = 0

    def analyze(self, page: Any, http_status: int | None = None, reuse: bool = True) -> PageUnderstanding:
        raw = page.evaluate(ANALYZE_SCRIPT, {"maxElements": self.max_elements})
        if not isinstance(raw, dict):
            raise RuntimeError("Page analysis returned no data.")
        frames = self._read_frames(page) if any(f.get("visible") for f in raw.get("frames") or []) else []
        key = (raw["url"], "|".join([raw["content_signature"], *(f["content_signature"] for _, f in frames)]))
        cached = self._cache.get(key)
        if reuse and cached is not None and cached.http_status == http_status:
            self.reused += 1
            return cached
        model = self._build(raw, http_status, frames)
        self._cache[key] = model
        return model

    def _read_frames(self, page: Any) -> list[tuple[str, dict[str, Any]]]:
        """Analyse visible frames that belong to the website itself; others stay untouched."""
        children = getattr(getattr(page, "main_frame", None), "child_frames", None)
        found: list[tuple[str, dict[str, Any]]] = []
        for frame in children if isinstance(children, list) else []:
            if len(found) >= _MAX_FRAMES or not (frame.url == "about:srcdoc" or same_origin(frame.url, self.base_url or page.url)):
                continue
            try:
                frame.wait_for_load_state("domcontentloaded", timeout=3000)
                place = frame.frame_element().evaluate(FRAME_SCRIPT)
                if place["visible"]:
                    found.append((place["selector"], frame.evaluate(ANALYZE_SCRIPT, {"maxElements": self.max_elements // 2})))
            except Exception as exc:
                logger.debug("Frame %s could not be analysed: %s", frame.url, exc)
        return found

    def _adopt_frame(self, page: PageUnderstanding, index: int, selector: str, raw: dict[str, Any]) -> None:
        """Add what a frame contains to the page that shows it."""
        inner = self._build(raw, None)
        prefix, offset = f"f{index}.", 1000 * index
        for el in inner.elements:
            el.element_id, el.frame = prefix + el.element_id, selector
            el.form_index = el.form_index + offset if el.form_index >= 0 else -1
            el.dialog_index = el.list_index = el.table_index = -1
            el.locators = [LocatorCandidate(c.strategy, selector + FRAME_JOINT + c.selector, c.unique) for c in el.locators]
        for form in inner.forms:
            form.index, form.selector, form.frame = form.index + offset, selector + FRAME_JOINT + form.selector, selector
            form.field_ids, form.required_field_ids = [prefix + i for i in form.field_ids], [prefix + i for i in form.required_field_ids]
            form.submit_id = prefix + form.submit_id if form.submit_id else ""
        page.elements += inner.elements
        page.forms += inner.forms
        for issue in inner.accessibility_issues:
            if not str(issue["rule"]).startswith("document-"):
                page.accessibility_issues.append({**issue, "selectors": [selector + FRAME_JOINT + s for s in issue["selectors"]]})
        for entry in page.frames:
            if entry.get("selector") == selector:
                entry["analysed"] = True

    def _build(self, raw: dict[str, Any], http_status: int | None, frames: list[tuple[str, dict[str, Any]]] | None = None) -> PageUnderstanding:
        base = self.base_url or raw["url"]
        template = route_template(raw["url"])
        page = PageUnderstanding(
            url=raw["url"], title=raw["title"], http_status=http_status, language=raw["language"],
            route_template=template, signature=raw["structure_signature"], headings=raw["headings"],
            landmarks=raw["landmarks"], alerts=raw["alerts"], images=raw["images"], frames=raw["frames"],
            loading=raw["loading"], frameworks=raw["frameworks"], accessibility_issues=raw["accessibility"] if raw["is_html"] else [],
            rendering_issues=raw["rendering"] if raw["is_html"] else [], text_sample=raw["text_sample"], truncated=raw["truncated"],
        )
        page.elements = [descriptor_from_raw(item, f"e{i}") for i, item in enumerate(raw["elements"])]
        page.dialogs = [
            DialogModel(i, d["selector"], d["title"], bool(d["modal"]), float(d["ratio"]), d["controls"])
            for i, d in enumerate(raw["dialogs"])
        ]
        css_to_id = {item["css"]: f"e{i}" for i, item in enumerate(raw["elements"])}
        page.collections = [
            CollectionModel(i, c["kind"], c["selector"], c["item_selector"], c["count"], c["headers"],
                            [css_to_id[s] for s in c["sortable"] if s in css_to_id], c["sample_texts"], c["top"])
            for i, c in enumerate(raw["collections"])
        ]
        context = " ".join([raw["title"], urlparse(raw["url"]).path.replace("/", " ").replace("-", " ")] + [h["text"] for h in raw["headings"][:3]])
        for f in raw["forms"]:
            page.forms.append(self._build_form(f, page, context))
        page.forms = [f for f in page.forms if f.field_ids]
        forms_by_index = {f.index: f for f in page.forms}
        for el in page.elements:
            is_local = not el.href or same_origin(el.href, base)
            el.purpose, el.risk = classify_element(el, forms_by_index.get(el.form_index), is_local)
        # Links whose fragment points at a missing target are broken in-page navigation.
        for i, item in enumerate(raw["elements"]):
            if item.get("fragment") and not item["fragment"].startswith(("/", "!")):
                page.elements[i].purpose = "in_page_anchor"
                if item.get("fragment_exists") is False and item["fragment"].lower() != "top":
                    page.elements[i].section = page.elements[i].section or ""
                    page.rendering_issues.append({
                        "rule": "missing-anchor", "selector": item["css"], "url": item["href"], "weak": "1",
                        "detail": f'In-page link "{item["name"] or item["fragment"]}" points to #{item["fragment"]}, which does not exist',
                    })
        for index, (selector, content) in enumerate(frames or [], 1):
            self._adopt_frame(page, index, selector, content)
        page.classification = classify_page(page, raw)
        return page

    @staticmethod
    def _build_form(raw: dict[str, Any], page: PageUnderstanding, context: str) -> FormModel:
        members = [page.elements[i] for i in raw["members"]]
        fields = [m for m in members if m.tag in ("input", "select", "textarea") and m.input_type not in ("submit", "button", "reset", "image")
                  or (m.role in ("textbox", "searchbox", "combobox", "checkbox", "switch", "radio") and m.tag not in ("input", "button"))]
        submits = [m for m in members if m.input_type in ("submit", "image") and m.role == "button" and m.visible]
        submit = submits[-1] if submits else next((m for m in members if m.role == "button" and m.visible and not moves_between_steps(m)), None)
        form = FormModel(
            index=raw["index"], name=raw["name"], method=raw["method"], method_declared=raw["method_declared"], action=raw["action"],
            novalidate=raw["novalidate"], selector=raw["selector"], field_ids=[f.element_id for f in fields],
            submit_id=submit.element_id if submit else "", required_field_ids=[f.element_id for f in fields if f.required],
            natively_valid_when_empty=raw["valid_when_empty"],
        )
        form.purpose = classify_form(form, fields, submit, raw["role"], context if len(page.elements) < 40 else "")
        return form
