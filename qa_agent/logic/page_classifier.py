"""Evidence-weighted page classification.

Each page type accumulates independent pieces of evidence; the winner must clear a minimum score
or the page stays ``unknown``. Structure (fields, tables, repeated items, ARIA) outweighs wording,
and the evidence is kept so a verdict can always be explained. The list of types is generic and
open-ended: nothing downstream requires a page to be recognised.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from qa_agent.core.site_models import PageClassification, PageType, PageUnderstanding
from qa_agent.logic.element_semantics import Purpose, classify_field

MIN_CONFIDENCE = 0.35

_PRICE = re.compile(r"(?:[$€£¥₹]\s?\d[\d.,]*|\d[\d.,]*\s?(?:USD|EUR|GBP|INR|€|£))")
_ERROR_TITLE = re.compile(r"\b(?:404|403|500|502|503)\b|not found|does ?n[o']t exist|something went wrong|server error|forbidden|access denied", re.I)


def _has(pattern: str, *texts: str) -> bool:
    return any(re.search(pattern, t or "", re.I) for t in texts)


def classify_page(page: PageUnderstanding, signals: dict[str, Any] | None = None) -> PageClassification:
    """Classify a page from what was observed on it."""
    signals = signals or {}
    parsed = urlparse(page.url)
    path = f"{parsed.path} {parsed.fragment}".lower()
    query = parse_qs(parsed.query or (parsed.fragment.split("?", 1)[1] if "?" in parsed.fragment else ""))
    h1 = " ".join(h["text"] for h in page.headings if h.get("level") == 1)
    heads = " ".join(h["text"] for h in page.headings[:12])
    title = page.title
    text = page.text_sample
    visible = page.visible_elements()
    fields = [e for e in visible if e.tag in ("input", "select", "textarea") and e.input_type not in ("submit", "button", "reset", "image")]
    kinds = [classify_field(f).kind for f in fields]
    purposes = [e.purpose for e in visible]
    form_purposes = [f.purpose for f in page.forms]
    tables = [c for c in page.collections if c.kind == "table" and c.count]
    lists = [c for c in page.collections if c.kind != "table" and c.count >= 3]
    names = " | ".join(e.name.lower() for e in visible if e.role in ("button", "link", "menuitem"))
    cart_buttons = len(re.findall(r"add to (?:cart|bag|basket)", names))
    paragraphs = int(signals.get("paragraph_count", 0))
    text_length = int(signals.get("text_length", len(text)))
    charts = int(signals.get("canvas", 0))

    scores: dict[str, float] = {}
    evidence: dict[str, list[str]] = {}

    def add(kind: PageType, weight: float, reason: str, condition: Any = True) -> None:
        if condition:
            scores[kind.value] = scores.get(kind.value, 0.0) + weight
            evidence.setdefault(kind.value, []).append(reason)

    # Error pages dominate: an HTTP failure is not evidence of any other purpose.
    add(PageType.ERROR, 0.75, f"HTTP {page.http_status}", (page.http_status or 200) >= 400)
    add(PageType.ERROR, 0.5, "error wording in heading or title", _ERROR_TITLE.search(h1) or (_ERROR_TITLE.search(title) and text_length < 900))

    add(PageType.LOGIN, 0.6, "a form that asks for one password", "login" in form_purposes)
    add(PageType.LOGIN, 0.6, "a form that asks who is signing in", "identifier" in form_purposes and "login" not in form_purposes)
    add(PageType.LOGIN, 0.2, "sign-in wording", _has(r"log ?in|sign ?in|authenticate", h1, title, path))
    add(PageType.LOGIN, 0.15, "current-password autocomplete", any("current-password" in f.autocomplete for f in fields))

    add(PageType.REGISTRATION, 0.6, "a form that creates credentials", "registration" in form_purposes)
    add(PageType.REGISTRATION, 0.25, "sign-up wording", _has(r"register|sign ?up|create (?:an |your )?account|join", h1, title, path))

    add(PageType.CHECKOUT, 0.6, "payment fields", "payment_card" in kinds or "payment" in form_purposes)
    add(PageType.CHECKOUT, 0.35, "checkout wording", _has(r"checkout|billing|shipping address|payment", h1, path))
    add(PageType.CART, 0.5, "cart wording", _has(r"\b(?:cart|basket|shopping bag)\b", h1, path))
    add(PageType.CART, 0.15, "checkout control present", Purpose.PAYMENT in purposes and _has(r"cart|basket|bag", h1, path))

    has_query = any(k in query for k in ("q", "query", "s", "search", "keyword", "term"))
    add(PageType.SEARCH, 0.4, "query parameter in URL", has_query)
    add(PageType.SEARCH, 0.25, "search wording", _has(r"search|results", h1, path))
    add(PageType.SEARCH, 0.15, "search field in content", any(e.purpose == Purpose.SEARCH_INPUT and e.landmark in ("main", "search", "") for e in visible))

    add(PageType.DATA_MANAGEMENT, 0.3, "data table", bool(tables))
    adjustable = [e for e in visible if (e.table_index >= 0 and e.purpose == Purpose.SORT) or e.purpose in (Purpose.FILTER, Purpose.LOAD_MORE)] or any(c.sortable_ids for c in tables)
    add(PageType.DATA_MANAGEMENT, 0.2, "table can be sorted, filtered or extended", tables and (adjustable or any(e.purpose == Purpose.SEARCH_INPUT for e in visible)))
    row_actions = sum(1 for e in visible if e.table_index >= 0 and e.purpose in (Purpose.EDIT, Purpose.DESTRUCTIVE, Purpose.VIEW, Purpose.MUTATE))
    add(PageType.DATA_MANAGEMENT, 0.3, "row-level actions", row_actions >= 1)
    add(PageType.DATA_MANAGEMENT, 0.2, "record creation control", (Purpose.CREATE in purposes or "create" in form_purposes) and (tables or lists))
    add(PageType.DATA_MANAGEMENT, 0.1, "management wording", _has(r"manage|admin|records?|inventory|users|orders|customers", h1, path) and (tables or row_actions))

    item_count = max([c.count for c in lists] or [0])
    linked = sum(1 for e in visible if e.list_index >= 0 and e.role == "link")
    add(PageType.LISTING, 0.35, f"{item_count} repeated items", item_count >= 4)
    add(PageType.LISTING, 0.15, "items link onward", linked >= 3)
    add(PageType.LISTING, 0.25, "a short list of linked items", linked >= 3 and item_count == 3)
    add(PageType.LISTING, 0.2, "pagination, sorting or filtering", any(p in purposes for p in (Purpose.PAGE_NEXT, Purpose.PAGE_NUMBER, Purpose.LOAD_MORE, Purpose.SORT, Purpose.FILTER)) or page.infinite_scroll)
    add(PageType.LISTING, 0.2, "many purchasable items", cart_buttons >= 3)

    single_buy = 1 <= cart_buttons <= 2
    add(PageType.PRODUCT, 0.45, "single add-to-cart control", single_buy)
    add(PageType.PRODUCT, 0.2, "price shown", _PRICE.search(text) and single_buy)
    add(PageType.PRODUCT, 0.1, "quantity field", "quantity" in kinds and single_buy)

    add(PageType.PROFILE, 0.5, "profile wording", _has(r"\b(?:profile|my account|account details)\b", h1, path))
    add(PageType.PROFILE, 0.15, "personal fields", {"email", "first_name", "full_name", "phone"} & set(kinds) and _has(r"profile|account", h1, path))
    add(PageType.SETTINGS, 0.5, "settings wording", _has(r"\b(?:settings|preferences|configuration)\b", h1, path))
    add(PageType.SETTINGS, 0.2, "switches or selects", sum(1 for e in visible if e.role in ("switch", "checkbox", "combobox")) >= 2 and _has(r"settings|preferences|config", h1, path))

    metric_cards = sum(1 for c in page.collections if c.kind == "grid" and sum(1 for t in c.sample_texts if len(t) < 60 and re.search(r"\d", t)) >= 2)
    add(PageType.DASHBOARD, 0.45, "dashboard wording", _has(r"dashboard|overview|control panel", h1, title, path))
    add(PageType.DASHBOARD, 0.3, "metric cards", metric_cards)
    add(PageType.DASHBOARD, 0.15, "charts", charts)
    add(PageType.DASHBOARD, 0.1, "signed-in controls", Purpose.LOGOUT in purposes)

    add(PageType.CONTACT, 0.45, "message form with contact details", "contact" in form_purposes)
    add(PageType.CONTACT, 0.3, "contact wording", _has(r"contact|get in touch|feedback", h1, path))

    questions = sum(1 for e in visible if e.name.strip().endswith("?")) + sum(1 for h in page.headings if h["text"].strip().endswith("?"))
    add(PageType.HELP, 0.4, "a series of questions", questions >= 2)
    add(PageType.HELP, 0.35, "help wording", _has(r"\b(?:help|faqs?|frequently asked|support|advice|hilfe|ayuda|aide)\b", h1, path))
    add(PageType.PRICING, 0.45, "pricing wording", _has(r"\b(?:pricing|prices|plans|preise|precios|tarifs?)\b", h1, path))
    add(PageType.PRICING, 0.2, "amounts or billing periods", _PRICE.search(text) or _has(r"per (?:month|year|user)|monthly|yearly|annual", text, names))

    work_forms = [f for f in page.forms if f.purpose in ("generic", "create", "settings", "filter", "password_change") and len(f.field_ids) >= 2]
    add(PageType.FORM, 0.5, "data entry form", work_forms)
    add(PageType.FORM, min(0.25, 0.05 * max((len(f.field_ids) for f in work_forms), default=0)), "field count", work_forms)

    add(PageType.ARTICLE, 0.3, "article element", signals.get("article") and item_count < 4)
    add(PageType.ARTICLE, 0.4, "long-form text", paragraphs >= 4 and text_length > 1200 and not fields)
    add(PageType.ARTICLE, 0.25, "explanatory text", paragraphs >= 3 and text_length > 450 and text_length <= 1200)
    add(PageType.ARTICLE, 0.1, "structured headings", len(page.headings) >= 3 and paragraphs >= 3 and not fields)
    add(PageType.ARTICLE, 0.15, "code samples", int(signals.get("code_blocks", 0)) >= 1 and paragraphs >= 2)

    add(PageType.DETAIL, 0.3, "parameterised route", "{id}" in page.route_template)
    add(PageType.DETAIL, 0.15, "single main heading", h1 and item_count < 4 and "{id}" in page.route_template)

    is_root = parsed.path in ("", "/", "/index.html") and not parsed.query and parsed.fragment.strip("#/") == ""
    add(PageType.LANDING, 0.3, "site entry point", is_root)
    add(PageType.LANDING, 0.15, "navigation to other sections", is_root and purposes.count(Purpose.NAVIGATE) >= 3)
    add(PageType.LANDING, 0.1, "introductory content", is_root and h1 and paragraphs >= 1)

    if not scores:
        return PageClassification()
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    best, score = ranked[0]
    rounded = {k: round(min(v, 1.0), 2) for k, v in ranked[:5]}
    if score < MIN_CONFIDENCE:
        return PageClassification(PageType.UNKNOWN.value, round(score, 2), rounded, evidence.get(best, []))
    return PageClassification(best, round(min(score, 0.98), 2), rounded, evidence.get(best, []))
