"""Summarise what a website can do, from the elements and behaviour that were observed on it.

The result feeds scenario generation, the report and the dashboard. It also enriches the existing
``ApplicationCapabilityProfile`` so components written against that profile see the whole site
instead of the first page.
"""
from __future__ import annotations

from typing import Any

from qa_agent.core.models import ApplicationCapabilityProfile, CapabilityType, DiscoveredCapability
from qa_agent.core.site_models import ElementDescriptor, FormModel, PageUnderstanding, SiteModel
from qa_agent.logic.element_semantics import Purpose

_BY_PURPOSE = {
    Purpose.NAVIGATE: "navigation", Purpose.IN_PAGE_ANCHOR: "in_page_navigation", Purpose.NAVIGATE_EXTERNAL: "external_links",
    Purpose.SEARCH_INPUT: "search", Purpose.TAB: "tabs", Purpose.DISCLOSURE: "disclosure", Purpose.MENU: "menus", Purpose.DIALOG_OPEN: "dialogs",
    Purpose.PAGE_NEXT: "pagination", Purpose.PAGE_PREVIOUS: "pagination", Purpose.PAGE_NUMBER: "pagination", Purpose.LOAD_MORE: "pagination",
    Purpose.SORT: "sorting", Purpose.FILTER: "filtering", Purpose.LOGOUT: "authentication", Purpose.DESTRUCTIVE: "destructive_actions",
    Purpose.PAYMENT: "payment", Purpose.DOWNLOAD: "downloads", Purpose.UPLOAD: "file_upload", Purpose.CREATE: "data_creation", Purpose.EDIT: "data_editing",
}
_BY_FORM = {
    "login": "authentication", "identifier": "authentication", "registration": "registration", "search": "search", "create": "data_creation", "contact": "contact",
    "newsletter": "newsletter", "payment": "payment", "filter": "filtering", "settings": "settings", "password_change": "authentication",
}
_BY_COLLECTION = {"table": "data_tables", "list": "collections", "grid": "collections"}


def summarise_capabilities(site: SiteModel) -> dict[str, dict[str, Any]]:
    """Fill and return ``site.capabilities``: name → where it was seen and on what evidence."""
    found: dict[str, dict[str, Any]] = {}

    def add(name: str, page: PageUnderstanding, example: str, element_id: str = "", selector: str = "") -> None:
        entry = found.setdefault(name, {"count": 0, "pages": [], "examples": [], "element_ids": [], "selectors": [], "scenario_ids": [], "requires_auth": True})
        entry["count"] += 1
        entry["requires_auth"] = entry["requires_auth"] and page.requires_auth
        for key, value, limit in (("pages", page.url, 20), ("examples", example, 8), ("element_ids", f"{page.url}|{element_id}" if element_id else "", 200), ("selectors", selector, 12)):
            if value and value not in entry[key] and len(entry[key]) < limit:
                entry[key].append(value)

    for page in site.pages:
        for el in page.elements:
            if not el.visible:
                continue
            name = _BY_PURPOSE.get(el.purpose)
            if name:
                add(name, page, el.display_name[:60], el.element_id, el.primary_selector)
        for form in page.forms:
            label = f"{form.purpose} form on {page.title or page.url}"
            add("forms", page, label, form.submit_id, form.selector)
            if has_validation(page, form):
                add("form_validation", page, label, form.submit_id, form.selector)
            if form.purpose in _BY_FORM:
                add(_BY_FORM[form.purpose], page, label, form.submit_id, form.selector)
        for collection in page.collections:
            add(_BY_COLLECTION[collection.kind], page, f"{collection.count} items", "", collection.item_selector)
            if collection.sortable_ids:
                add("sorting", page, "sortable table columns", collection.sortable_ids[0])
        for step in page.form_steps:
            control = page.element(step["control"])
            if control is not None and control.purpose == Purpose.STEP_NEXT:
                add("multi_step_forms", page, f"{len(step['values'])} fields before \"{control.display_name}\"", control.element_id, control.primary_selector)
        for behaviour in page.behaviours:
            if behaviour.get("effect") == "opens_dialog":
                add("dialogs", page, behaviour["trigger"][:60], behaviour["element_id"])
            elif behaviour.get("effect") == "loads_more":
                add("pagination", page, "infinite scrolling")
    site.capabilities = dict(sorted(found.items()))
    return site.capabilities


def has_validation(page: PageUnderstanding, form: FormModel) -> bool:
    """Whether the form declares any rule that can be violated."""
    if form.required_field_ids:
        return True
    return any(_has_rule(page.element(i)) for i in form.field_ids)


def _has_rule(el: ElementDescriptor | None) -> bool:
    return bool(el and (el.input_type in ("email", "url") or el.pattern or el.minimum or el.maximum or el.min_length > 0))


def enrich_profile(profile: ApplicationCapabilityProfile, site: SiteModel) -> ApplicationCapabilityProfile:
    """Add site-wide evidence to the single-page capability profile."""
    mapping = {
        "navigation": CapabilityType.INTERNAL_LINKS, "external_links": CapabilityType.EXTERNAL_LINKS, "forms": CapabilityType.INPUT_FORMS,
        "search": CapabilityType.SEARCH_ENGINE, "authentication": CapabilityType.AUTHENTICATION, "data_tables": CapabilityType.DATA_TABLES,
        "disclosure": CapabilityType.INTERACTIVE_WIDGETS, "dialogs": CapabilityType.INTERACTIVE_WIDGETS, "tabs": CapabilityType.INTERACTIVE_WIDGETS,
        "menus": CapabilityType.INTERACTIVE_WIDGETS,
    }
    for name, entry in site.capabilities.items():
        kind = mapping.get(name)
        if kind is None:
            continue
        profile.update_capability(DiscoveredCapability(
            capability_type=kind.value, confidence=0.9, evidence_sources=[f"site exploration: {entry['count']} × {name}"],
            discovered_at_url=entry["pages"][0] if entry["pages"] else site.base_url, requires_auth=entry["requires_auth"],
        ))
    routes = list(dict.fromkeys(profile.discovered_routes + [p.url for p in site.pages]))
    profile.discovered_routes = routes[:200]
    profile.is_spa = profile.is_spa or site.is_spa
    profile.total_interactive_elements = max(profile.total_interactive_elements, sum(len(p.visible_elements()) for p in site.pages))
    return profile
