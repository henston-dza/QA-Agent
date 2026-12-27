"""Which buttons and forms the checks of the exploratory mode may use.

These checks press buttons and send forms on websites they do not know. What a control does is judged with the same
understanding of the page as in the autonomous mode: nothing is used that pays, deletes, changes credentials or ends
the session, nothing in a form or dialog that does so, and nothing that does not say what it is. The judgement rests
on the page, so a misleading label can get past it; the network guard stops the request then, if its address tells.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from qa_agent.browsering.page_analyzer import PageAnalyzer
from qa_agent.core.site_models import ElementDescriptor, FormModel, PageUnderstanding
from qa_agent.logic.element_semantics import NEVER_SUBMITTED, Purpose, Risk, classify_field, prohibited_reason

TEXT, SEARCH, EMAIL, PHONE = "text", "search", "email", "tel"
_ADDS_A_RECORD = re.compile(r"\W*(add|create|new)\b", re.IGNORECASE)

# The button or link with this name that belongs to the record showing a text, or null in every doubtful case. A record
# is a row, a list entry, one of several equal boxes with such a control, or a page that has the text as its heading.
_CONTROL_OF_RECORD = r"""([marker, names]) => {
  const wanted = new RegExp(names, 'i');
  const nameOf = (e) => (e.getAttribute('aria-label') || e.innerText || e.value || e.title || '').trim();
  const shown = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const controls = (box) => [...box.querySelectorAll('button, a[href], input[type=submit], input[type=button], [role=button]')].filter((e) => shown(e) && wanted.test(nameOf(e)));
  const isEntry = (e) => /^(li|tr|article)$/.test(e.localName) || /^(row|listitem|article)$/.test(e.getAttribute('role') || '');
  const isCell = (e) => /^(td|th)$/.test(e.localName) || /^(grid)?cell$|^rowheader$/.test(e.getAttribute('role') || '');
  const recordAround = (place) => {
    for (let box = place; box && box !== document.body; box = box.parentElement) {
      if (isEntry(box)) return box;
      const equals = isCell(box) ? [] : [...box.parentElement.children].filter((s) => s !== box && s.localName === box.localName && s.className === box.className);
      if (equals.length && controls(box).length) return box;
      if (equals.some((s) => controls(s).length)) return null;  // the neighbour has such a control and this box has none
    }
    return null;
  };
  const places = [...document.querySelectorAll('body *')].filter((e) => !/^(script|style|textarea|option|title)$/.test(e.localName)
    && [...e.childNodes].some((n) => n.nodeType === 3 && n.nodeValue.includes(marker)) && shown(e));
  for (const place of places) {
    const record = recordAround(place), found = record ? controls(record) : [];
    if (found.length === 1) return found[0];
  }
  const headings = [...document.querySelectorAll('h1')].filter(shown);
  if (headings.length !== 1 || !headings[0].innerText.includes(marker)) return null;
  const found = controls(document.body).filter((e) => !e.closest('nav, header, footer, aside, li, tr, article, [role=row], [role=listitem]'));
  return found.length === 1 ? found[0] : null;
}"""


@dataclass(slots=True)
class Buttons:
    permitted: list[tuple[str, Any]] = field(default_factory=list)  # name and locator, in the order of the page
    left_out: list[tuple[str, str]] = field(default_factory=list)  # name and why it is not pressed


@dataclass(slots=True)
class PermittedForm:
    model: FormModel
    submit: Any
    _fields: list[ElementDescriptor]
    _page: Any

    def text_field(self, *types: str) -> Any | None:
        """The first field for free text of one of these types; none that asks for a card, an identity or a code."""
        for element in self._fields:
            kind = "text" if element.tag == "textarea" and TEXT in types else element.input_type
            if element.tag in ("input", "textarea") and kind in types and not classify_field(element).sensitive:
                return self._page.locator(element.primary_selector).first
        return None

    def field_showing(self, value: str) -> Any | None:
        """The text field that already contains exactly this value."""
        for element in self._fields:
            if element.tag == "textarea" or (element.tag == "input" and element.input_type in (TEXT, SEARCH, PHONE)):
                locator = self._page.locator(element.primary_selector).first
                if locator.input_value(timeout=1000) == value:
                    return locator
        return None


class PermittedControls:
    """Finds controls that a check may use; pages with the same content are analysed once."""

    def __init__(self, base_url: str) -> None:
        self._analyzer = PageAnalyzer(base_url)

    @staticmethod
    def _objection(page: PageUnderstanding, element: ElementDescriptor) -> str:
        """Why a control is not used, or an empty string."""
        if element.risk == Risk.PROHIBITED:
            return prohibited_reason(f"{element.name} {element.title}") or "leads to an address that ends or deletes something"
        if not element.name.strip():
            return "does not say what it does"
        form = next((f for f in page.forms if f.index == element.form_index), None)
        if form is not None and form.purpose in NEVER_SUBMITTED:
            return NEVER_SUBMITTED[form.purpose]
        dialog = next((d for d in page.dialogs if d.index == element.dialog_index), None)
        reason = prohibited_reason(dialog.title) if dialog is not None else ""
        return f"belongs to a dialog about something {reason}" if reason else ""

    def buttons(self, page: Any, submits: bool = True) -> Buttons:
        """Buttons of the page itself, without frames. ``submits=False`` leaves out those that send a form or close something."""
        found, understood = Buttons(), self._analyzer.analyze(page)
        for element in understood.elements:
            is_button = element.tag == "button" or (element.role == "button" and element.tag != "input")
            if not is_button or not element.visible or element.disabled or element.frame or not element.primary_selector:
                continue
            if not submits and ((element.form_index >= 0 and element.input_type == "submit") or element.purpose == Purpose.DISMISS):
                continue
            objection = self._objection(understood, element)
            if objection:
                found.left_out.append((element.display_name, objection))
            else:
                found.permitted.append((element.display_name, page.locator(element.primary_selector).first))
        return found

    def forms(self, page: Any, methods: Iterable[str] = (), without: Iterable[str] = ()) -> Iterator[PermittedForm]:
        """Forms that may be sent, in the order of the page. ``without`` names purposes that make no sense for a check."""
        methods, without, understood = tuple(methods), tuple(without), self._analyzer.analyze(page)
        for form in understood.forms:
            submit = understood.element(form.submit_id)
            if submit is None or not submit.visible or submit.disabled or form.frame or form.purpose in without:
                continue
            if (methods and form.method not in methods) or self._objection(understood, submit):
                continue
            fields = [e for e in (understood.element(i) for i in form.field_ids) if e is not None and e.visible and not e.disabled and not e.readonly]
            yield PermittedForm(form, page.locator(submit.primary_selector).first, fields, page)

    def creator(self, page: Any) -> Any | None:
        """The button or link that leads to a form for a new record."""
        understood = self._analyzer.analyze(page)
        for element in understood.elements:
            if element.role not in ("button", "link") or element.form_index >= 0 or not element.visible or element.disabled or element.frame:
                continue
            if _ADDS_A_RECORD.match(element.name) and not self._objection(understood, element):
                return page.locator(element.primary_selector).first
        return None

    @staticmethod
    def of_record(page: Any, marker: str, names: str) -> Any | None:
        """The control of the one record that shows the marker, so that nobody else's record is touched."""
        return page.evaluate_handle(_CONTROL_OF_RECORD, [marker, names]).as_element()
