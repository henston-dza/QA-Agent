"""Expected results expressed as observations, evaluated against the live page.

``StepConditionEvaluator`` delegates to this module for every condition type it does not know.
Conditions that mean "something changed" are compared with a baseline captured immediately before
the action, so a state that already existed is never mistaken for the effect of the action.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable
from urllib.parse import urldefrag, urlparse

from qa_agent.browsering.page_analyzer import document_of, fingerprint_changes, page_fingerprint, wait_until_settled
from qa_agent.browsering.page_probe import PROBE_LIB
from qa_agent.core.models import StepCondition
from qa_agent.core.wording import counted

_SUCCESS = re.compile(
    r"\b(?:thank(?:s| you)|success\w*|received|sent|saved|created|added|updated|subscribed|confirmed|submitted|completed|welcome|registered|gracias|merci|danke|vielen dank|erfolgreich|enviado|envoy[eé])\b", re.I)
_FAILURE = re.compile(
    r"\b(?:error|invalid|required|must|please|missing|incorrect|wrong|failed|cannot|can't|not valid|not match|too (?:short|long)|enter an?|choose|select an?|already|unknown|denied|fehler|ung[uü]ltig|erforderlich|pflichtfeld\w*|bitte|falsch|incorrect[ao]|inv[aá]lid[ao]|obligatori[ao]|erreur|invalide|obligatoire|veuillez)\b", re.I)
_NOT_FOUND = re.compile(r"\b(?:404|not found|does ?n[o']t exist|no longer (?:exists|available)|nothing (?:here|at this)|can(?:no|')t (?:be found|find)|no such page|page (?:is )?missing|unknown page|nicht gefunden|existiert nicht|no encontrad[ao]|no existe|introuvable|n'existe pas|non trovat[ao])\b", re.I)
_NO_RESULTS = re.compile(r"\b(?:no|0|zero)\s+(?:\w+\s+){0,3}(?:results?|matches|items?|products?|entries|records|found)\b|nothing (?:found|matched)|did not match|\bno\b.{0,40}\bfound\b|keine (?:\w+ ){0,2}(?:ergebnisse|treffer|gefunden)|sin resultados|no se encontr\w+|aucun r[eé]sultat|nessun risultato", re.I)

FORM_STATE_SCRIPT = "(sel) => {\n" + PROBE_LIB + r"""
const form = sel ? document.querySelector(sel) : null;
const messages = [];
const push = (el) => { if (el && isRendered(el)) { const t = cut(innerTextOf(el), 200); if (t && !messages.includes(t)) messages.push(t); } };
for (const el of document.querySelectorAll('[role=alert],[role=status],[aria-live]:not([aria-live=off])')) push(el);
for (const el of document.querySelectorAll('[class*="error" i],[class*="invalid" i],[class*="success" i],[class*="alert" i],[class*="message" i],[class*="helper-text" i],[class*="toast" i]')) if (messages.length < 14 && !el.querySelector('input,select,textarea,form')) push(el);
const fields = form ? [...form.querySelectorAll('input,select,textarea')].filter((f) => f.type !== 'hidden') : [];
for (const f of fields) for (const id of (f.getAttribute('aria-describedby') || '').split(' ')) if (id) push(document.getElementById(id));
return {
  url: location.href, present: !!form, visible: !!form && isRendered(form), novalidate: !!form && form.hasAttribute('novalidate'),
  native_invalid: fields.filter((f) => f.willValidate && !f.validity.valid).length,
  aria_invalid: fields.filter((f) => f.getAttribute('aria-invalid') === 'true').length,
  filled: fields.filter((f) => f.type !== 'checkbox' && f.type !== 'radio' && f.value).length,
  messages: messages.slice(0, 14),
};
}"""

PAGE_HEALTH_SCRIPT = "() => {\n" + PROBE_LIB + r"""
const h = [...document.querySelectorAll('h1,h2,[role=heading]')].filter(isRendered).slice(0, 4).map((e) => cut(e.innerText, 120)).join(' | ');
const text = clean((document.body && document.body.innerText) || '');
return { title: cut(document.title, 120), headings: h, length: text.length, text: text.slice(0, 1500), loading: isLoading(),
  media: document.querySelectorAll('img,canvas,video,svg,iframe').length, controls: document.querySelectorAll('button,input,a[href]').length };
}"""

DIALOG_SCRIPT = "(sel) => {\n" + PROBE_LIB + r"""
const seen = [...document.querySelectorAll('dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]')].filter(isRendered);
if (sel) { const own = document.querySelector(sel); if (own && isRendered(own) && !seen.includes(own)) seen.push(own); }
return seen.length;
}"""

ITEMS_SCRIPT = "(sel) => {\n" + PROBE_LIB + r"""
const items = [...document.querySelectorAll(sel)].filter(isRendered);
return { count: items.length, texts: items.slice(0, 60).map((e) => cut(textOf(e), 80)) };
}"""


@dataclass
class ObservationContext:
    """What a condition may look at."""

    page: Any
    interceptor: Any = None
    registry: Any = None
    baseline: dict[str, Any] = field(default_factory=dict)
    event_mark: int = 0


Verdict = tuple[bool, Any, str]
_CONDITIONS: dict[str, Callable[[StepCondition, ObservationContext], Verdict]] = {}


def _condition(name: str) -> Callable[[Callable[[StepCondition, ObservationContext], Verdict]], Callable[[StepCondition, ObservationContext], Verdict]]:
    def register(func: Callable[[StepCondition, ObservationContext], Verdict]) -> Callable[[StepCondition, ObservationContext], Verdict]:
        _CONDITIONS[name] = func
        return func
    return register


def supports(condition_type: str) -> bool:
    return condition_type in _CONDITIONS


def condition_types() -> frozenset[str]:
    return frozenset(_CONDITIONS)


def evaluate(condition: StepCondition, context: ObservationContext) -> Verdict:
    return _CONDITIONS[condition.condition_type](condition, context)


# ---------------------------------------------------------------------------
# Baselines
# ---------------------------------------------------------------------------

def _form_state(page: Any, selector: str) -> dict[str, Any]:
    document, inner = document_of(page, selector)
    return document.evaluate(FORM_STATE_SCRIPT, inner or None)


def capture_baseline(page: Any, conditions: Iterable[StepCondition]) -> dict[str, Any]:
    """Record the state that "change" conditions will be compared with."""
    baseline: dict[str, Any] = {}
    for condition in conditions:
        kind = condition.condition_type
        try:
            if kind == "state_changed":
                baseline.setdefault("page", page_fingerprint(page))
            elif kind in ("form_rejected", "form_accepted", "sign_in_rejected"):
                baseline[f"form:{condition.target}"] = _form_state(page, condition.target)
            elif kind in ("items_added", "items_reordered", "items_filtered", "query_applied"):
                baseline[f"items:{condition.target}"] = page.evaluate(ITEMS_SCRIPT, condition.target)
        except Exception:
            continue
    return baseline


# ---------------------------------------------------------------------------
# Location and page health
# ---------------------------------------------------------------------------

def _same_place(a: str, b: str) -> bool:
    def norm(url: str) -> tuple[str, ...]:
        parsed = urlparse(url)
        fragment = parsed.fragment if parsed.fragment.startswith(("/", "!/")) else ""
        return parsed.netloc.lower(), parsed.path.rstrip("/") or "/", parsed.query, fragment.rstrip("/")
    return norm(a) == norm(b)


@_condition("destination_reached")
def _destination(c: StepCondition, ctx: ObservationContext) -> Verdict:
    actual = ctx.page.url
    if _same_place(actual, c.target):
        return True, actual, f"Arrived at {actual}."
    chain = getattr(ctx.interceptor, "document_redirects", None) or {}
    hop, seen = c.target, set()
    while hop not in seen:
        seen.add(hop)
        following = next((to for source, to in chain.items() if _same_place(source, hop)), "")
        if not following:
            break
        if _same_place(following, actual):
            return True, actual, f"{c.target} redirects to {actual}."
        hop = following
    return False, actual, f"Expected {c.target}, but the browser is at {actual}."


@_condition("page_ok")
def _page_ok(c: StepCondition, ctx: ObservationContext) -> Verdict:
    status = _document_status(ctx)
    if status and status >= 400:
        return False, status, f"The server answered HTTP {status} for {ctx.page.url}."
    health = ctx.page.evaluate(PAGE_HEALTH_SCRIPT)
    if health["loading"] and health["length"] < 40:
        return False, "loading", "The page is still loading."
    if health["length"] < 3 and not health["media"] and not health["controls"]:
        return False, "blank", "The page rendered no visible content."
    if _NOT_FOUND.search(health["headings"]) or re.match(r"^(?:404|500|error)\b", health["title"], re.I):
        return False, "error page", f"The page shows an error: \"{(health['headings'] or health['title'])[:120]}\"."
    return True, status or "rendered", f"Page rendered with {health['length']} characters of text" + (f" (HTTP {status})." if status else ".")


def _document_status(ctx: ObservationContext) -> int | None:
    statuses = getattr(ctx.interceptor, "document_status", None)
    if not statuses:
        return None
    current = urldefrag(ctx.page.url)[0]
    return statuses.get(ctx.page.url) or statuses.get(current)


@_condition("error_communicated")
def _error_communicated(c: StepCondition, ctx: ObservationContext) -> Verdict:
    status = _document_status(ctx)
    health = ctx.page.evaluate(PAGE_HEALTH_SCRIPT)
    if status and status >= 500:
        return False, status, f"An unknown address caused HTTP {status} instead of a not-found response."
    if status in (404, 410):
        return (True, status, f"The server answered HTTP {status}.") if health["length"] > 0 else (False, status, f"HTTP {status} with an empty page.")
    text = f"{health['headings']} {health['title']} {health['text'][:600]}"
    if _NOT_FOUND.search(text):
        return True, "message", "The page says that the address does not exist."
    if not _same_place(ctx.page.url, c.target):
        return True, ctx.page.url, f"The unknown address redirects to {ctx.page.url}."
    return False, status or "no message", "The page gives no sign that the address does not exist."


# ---------------------------------------------------------------------------
# Change
# ---------------------------------------------------------------------------

@_condition("state_changed")
def _state_changed(c: StepCondition, ctx: ObservationContext) -> Verdict:
    before = ctx.baseline.get("page")
    if not before:
        return False, None, "No baseline was recorded, so a change cannot be established."
    changes = fingerprint_changes(before, page_fingerprint(ctx.page))
    wanted = [w for w in (c.expected_value if isinstance(c.expected_value, (list, tuple)) else []) if w]
    relevant = [ch for ch in changes if not wanted or ch in wanted]
    return bool(relevant), changes, f"Observed changes: {', '.join(changes)}." if changes else "Nothing observable changed."


@_condition("control_state")
def _control_state(c: StepCondition, ctx: ObservationContext) -> Verdict:
    """An ARIA state on a control, even if the control was re-rendered or relabelled meanwhile."""
    attribute = c.description
    expected = str(c.expected_value).lower()
    element = ctx.registry.lookup(c.target) if ctx.registry is not None else None
    selectors = [c.target] + ([x.selector for x in reversed(element.locators) if x.selector != c.target] if element else [])
    observed = None
    for selector in selectors:
        try:
            locator = ctx.page.locator(selector)
            if not locator.count():
                continue
            value = locator.first.evaluate(
                "(el, a) => a === 'checked' && el.checked !== undefined ? String(el.checked) : a === 'open' ? String((el.closest('details') || el).open === true) : el.getAttribute(a)", attribute, timeout=1000)
        except Exception:
            continue
        if value is not None and observed is None:
            observed = value
        if value is not None and str(value).lower() == expected:
            return True, value, f"'{attribute}' is {value}."
    return False, observed, f"'{attribute}' is {observed}, expected {expected}."


@_condition("dialog_open")
def _dialog_open(c: StepCondition, ctx: ObservationContext) -> Verdict:
    count = ctx.page.evaluate(DIALOG_SCRIPT, c.target or None)
    want = bool(c.expected_value)
    return (count > 0) == want, count, f"{counted(count, 'dialog', ('is', 'are'))} visible."


@_condition("input_holds")
def _input_holds(c: StepCondition, ctx: ObservationContext) -> Verdict:
    actual = ctx.page.locator(c.target).first.input_value(timeout=1500)
    expected = str(c.expected_value)
    same = actual == expected or re.sub(r"\W", "", actual) == re.sub(r"\W", "", expected)
    return same, "matches" if same else "differs", "The field kept the entered value." if same else f"The field holds {len(actual)} characters instead of the entered value."


# ---------------------------------------------------------------------------
# Collections and search
# ---------------------------------------------------------------------------

def _items(c: StepCondition, ctx: ObservationContext) -> tuple[dict[str, Any], dict[str, Any]]:
    now = ctx.page.evaluate(ITEMS_SCRIPT, c.target)
    return ctx.baseline.get(f"items:{c.target}") or {"count": 0, "texts": []}, now


@_condition("items_added")
def _items_added(c: StepCondition, ctx: ObservationContext) -> Verdict:
    before, now = _items(c, ctx)
    return now["count"] > before["count"], now["count"], f"Items: {before['count']} before, {now['count']} after."


@_condition("items_reordered")
def _items_reordered(c: StepCondition, ctx: ObservationContext) -> Verdict:
    before, now = _items(c, ctx)
    changed = now["texts"] != before["texts"] and bool(now["texts"])
    return changed, now["texts"][:3], "The order or selection of items changed." if changed else "The items are unchanged."


@_condition("items_filtered")
def _items_filtered(c: StepCondition, ctx: ObservationContext) -> Verdict:
    """After filtering, what remains must match the term."""
    before, now = _items(c, ctx)
    term = str(c.expected_value).lower()
    matching = [t for t in now["texts"] if term in t.lower()]
    ok = bool(now["count"]) and len(matching) == len(now["texts"]) and now["count"] <= max(before["count"], 1)
    return ok, now["count"], f"{len(matching)} of {now['count']} remaining items contain the search term ({before['count']} before)."


@_condition("query_applied")
def _query_applied(c: StepCondition, ctx: ObservationContext) -> Verdict:
    """A list that stays complete although most of it does not match shows that the query was ignored."""
    before, now = _items(c, ctx)
    term = str(c.expected_value).lower()
    matching = sum(term in t.lower() for t in now["texts"])
    ignored = now["count"] >= 3 and now["texts"] == before["texts"] and matching < now["count"]
    return not ignored, "ignored" if ignored else "applied", (
        f"The list is the same as before the search: {now['count']} items, of which only {matching} contain \"{c.expected_value}\"." if ignored else "The list reflects the search.")


@_condition("results_for")
def _results_for(c: StepCondition, ctx: ObservationContext) -> Verdict:
    health = ctx.page.evaluate(PAGE_HEALTH_SCRIPT)
    status = _document_status(ctx)
    if status and status >= 400:
        return False, status, f"Searching produced HTTP {status}."
    term = str(c.expected_value)
    body = ctx.page.locator("body").inner_text(timeout=2000)
    if _NO_RESULTS.search(body):
        return False, "no results", f"Searching for \"{term}\", which appears on the site, returned no results."
    found = term.lower() in body.lower()
    return found, health["length"], f"The page {'mentions' if found else 'does not mention'} \"{term}\"."


@_condition("no_match_handled")
def _no_match_handled(c: StepCondition, ctx: ObservationContext) -> Verdict:
    status = _document_status(ctx)
    if status and status >= 500:
        return False, status, f"A search without matches caused HTTP {status}."
    body = ctx.page.locator("body").inner_text(timeout=2000)
    if len(body.strip()) < 3:
        return False, "blank", "A search without matches produced a blank page."
    return True, status or "rendered", "The page says that nothing matched." if _NO_RESULTS.search(body) else "The page stayed usable without matches."


# ---------------------------------------------------------------------------
# Forms
# ---------------------------------------------------------------------------

def _form(c: StepCondition, ctx: ObservationContext) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    now = _form_state(ctx.page, c.target)
    before = ctx.baseline.get(f"form:{c.target}") or {"messages": [], "url": now["url"], "aria_invalid": 0, "visible": True}
    return before, now, [m for m in now["messages"] if m not in before["messages"]]


@_condition("browser_will_refuse")
def _browser_will_refuse(c: StepCondition, ctx: ObservationContext) -> Verdict:
    """Precondition for submitting on purpose with invalid data: the browser itself must stop it."""
    now = _form_state(ctx.page, c.target)
    holds = now["present"] and not now["novalidate"] and now["native_invalid"] > 0
    return holds, now["native_invalid"], f"The browser finds {counted(now['native_invalid'], 'invalid field')}" + (", but its validation is switched off." if now["novalidate"] else ".")


@_condition("form_rejected")
def _form_rejected(c: StepCondition, ctx: ObservationContext) -> Verdict:
    """Invalid input must be refused. The verdict separates "accepted" from "no feedback"."""
    before, now, fresh = _form(c, ctx)
    failures = [m for m in fresh if _FAILURE.search(m) and not (_SUCCESS.search(m) and not re.search(r"error|invalid|required", m, re.I))]
    moved = now["url"] != before["url"]
    if now["visible"] and not moved:
        if now["native_invalid"] and not now["novalidate"]:
            return True, "rejected", f"The browser blocked submission: {counted(now['native_invalid'], 'field', ('is', 'are'))} invalid."
        if now["aria_invalid"] > before.get("aria_invalid", 0) or failures:
            return True, "rejected", f"The form reports a problem: \"{(failures or fresh or ['field marked invalid'])[0][:140]}\"."
    elif failures:
        return True, "rejected", f"The site reports a problem: \"{failures[0][:140]}\"."
    status = _document_status(ctx)
    if moved and status and status >= 400:
        return (True, "rejected", f"The server refused the data with HTTP {status}.") if status < 500 else (False, "server error", f"Invalid input caused HTTP {status}.")
    success = [m for m in fresh if _SUCCESS.search(m)]
    if success:
        return False, "accepted", f"Invalid input was accepted: \"{success[0][:140]}\"."
    if not now["visible"] or moved:
        return False, "accepted", "Invalid input was accepted: the form was processed without reporting a problem."
    return False, "no feedback", "Nothing indicates whether the invalid input was refused."


@_condition("form_accepted")
def _form_accepted(c: StepCondition, ctx: ObservationContext) -> Verdict:
    before, now, fresh = _form(c, ctx)
    status = _document_status(ctx)
    if status and status >= 400:
        return False, "refused", f"Submitting valid data returned HTTP {status}."
    errors = [e for e in (ctx.interceptor.events_since(ctx.event_mark) if ctx.interceptor is not None else []) if e.kind == "http_error" and e.first_party and e.status >= 500]
    if errors:
        return False, "server error", f"Submitting valid data caused HTTP {errors[0].status} at {errors[0].url}."
    if now["visible"] and (now["aria_invalid"] > before.get("aria_invalid", 0) or (now["native_invalid"] and not now["novalidate"])):
        return False, "refused", "The form still marks fields as invalid: " + (fresh[0][:140] if fresh else "no message shown") + "."
    success = [m for m in fresh if _SUCCESS.search(m)]
    if success:
        return True, "accepted", f"The site confirms: \"{success[0][:140]}\"."
    failures = [m for m in fresh if _FAILURE.search(m)]
    if failures:
        return False, "refused", f"The site reports: \"{failures[0][:140]}\"."
    if now["url"] != before["url"]:
        return True, "moved on", f"The site continued to {now['url']}."
    if not now["visible"]:
        return True, "form closed", "The form closed after submission."
    if before.get("filled") and not now["filled"]:
        return True, "form reset", "The form was cleared after submission."
    return False, "no feedback", "Nothing indicates that the data was accepted."


@_condition("signed_in")
def _signed_in(c: StepCondition, ctx: ObservationContext) -> Verdict:
    """Positive evidence of a session: the password form is gone and the site moved on."""
    now = ctx.page.evaluate(FORM_STATE_SCRIPT, None)
    password = ctx.page.locator("input[type=password]:visible").count()
    status = _document_status(ctx)
    if status and status >= 400:
        return False, status, f"The page after signing in returned HTTP {status}."
    if c.target:
        visible = ctx.page.locator(c.target).first.is_visible()
        return visible, visible, f"The signed-in marker is {'visible' if visible else 'not visible'}."
    failures = [m for m in now["messages"] if _FAILURE.search(m)]
    if password:
        return False, "sign-in form visible", f"The sign-in form is still shown{': ' + failures[0][:120] if failures else ''}."
    return True, ctx.page.url, f"The sign-in form is gone and the site shows {ctx.page.url}."


@_condition("sign_in_rejected")
def _sign_in_rejected(c: StepCondition, ctx: ObservationContext) -> Verdict:
    _, now, fresh = _form(c, ctx)
    password = ctx.page.locator("input[type=password]:visible").count()
    failures = [m for m in fresh if _FAILURE.search(m)]
    if not password:
        return False, "signed in", "Unknown credentials were accepted: the sign-in form is gone."
    if failures:
        return True, "rejected", f"The site refused the credentials: \"{failures[0][:140]}\"."
    return False, "no feedback", "The sign-in form is shown again without explaining why."


@_condition("access_denied")
def _access_denied(c: StepCondition, ctx: ObservationContext) -> Verdict:
    status = _document_status(ctx)
    if status in (401, 403, 404):
        return True, status, f"Without a session the server answers HTTP {status}."
    if ctx.page.locator("input[type=password]:visible").count():
        return True, "sign-in", "Without a session the site asks for sign-in."
    if not _same_place(ctx.page.url, c.target):
        return True, ctx.page.url, f"Without a session the site redirects to {ctx.page.url}."
    return False, "accessible", "The protected page is shown without a session."


# ---------------------------------------------------------------------------
# Runtime health
# ---------------------------------------------------------------------------

@_condition("no_page_errors")
def _no_page_errors(c: StepCondition, ctx: ObservationContext) -> Verdict:
    if ctx.interceptor is None or not hasattr(ctx.interceptor, "events_since"):
        return True, 0, "Runtime events are not monitored."
    wait_until_settled(ctx.page, 1500, 400)  # scripts also fail shortly after the page has appeared
    errors = [e for e in ctx.interceptor.events_since(ctx.event_mark) if e.kind == "page_error" and e.first_party and not e.policy_related]
    return not errors, len(errors), f"Uncaught script error: {errors[0].message[:160]}" if errors else "No uncaught script errors."
