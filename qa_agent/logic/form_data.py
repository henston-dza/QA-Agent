"""Synthetic values for form fields, derived from each field's own declared rules.

Nothing here is real personal data. Addresses use the reserved ``example.test`` domain, and fields
that expect payment, identity or one-time codes are never given a value.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from uuid import uuid4

from qa_agent.core.site_models import ElementDescriptor
from qa_agent.logic.element_semantics import classify_field

_BASE = {
    "email": "qa.{t}@example.test", "username": "qa_{t}", "password": "Qa-{t}-Test9!", "first_name": "Quinn", "last_name": "Tester", "full_name": "Quinn Tester",
    "phone": "+15550100", "url": "https://example.test/", "company": "Example Test Ltd", "postal_code": "10001", "city": "Exampleton", "country": "Exampleland",
    "address": "1 Example Street", "message": "Automated test message {t}.", "subject": "Automated test {t}", "text": "Automated test {t}", "search": "test", "quantity": "2", "number": "2",
    "time": "10:30", "month": "2030-06", "week": "2030-W24", "color": "#336699",
}


class FormDataFactory:
    """Creates values that satisfy, or deliberately violate, a field's declared constraints."""

    def __init__(self, token: str = "") -> None:
        self.token = token or uuid4().hex[:6]

    def valid(self, el: ElementDescriptor) -> str | None:
        """A value the field should accept, or ``None`` when none can be offered safely."""
        kind = classify_field(el)
        if kind.sensitive or kind.kind == "file" or el.disabled or el.readonly:
            return None
        if kind.kind in ("checkbox", "radio"):
            return "on"
        if el.options:
            usable = [o for o in el.options if o.get("value")]
            return usable[0]["value"] if usable else None
        if kind.kind == "date" or el.input_type in ("date", "datetime-local"):
            return self._date(el) + ("T10:30" if el.input_type == "datetime-local" else "")
        if el.input_type in ("number", "range"):
            return self._number(el)
        if el.role == "combobox" and el.tag not in ("input", "select"):
            return None
        value = _BASE.get(kind.kind, _BASE["text"]).format(t=self.token)
        if el.pattern:
            matching = value if self._matches(el.pattern, value) else from_pattern(el.pattern)
            if matching is None:
                return None
            value = matching
        if el.min_length > len(value):
            value = (value + "x" * el.min_length)[: el.min_length]
        if 0 < el.max_length < len(value):
            value = value[: el.max_length]
        return value

    def invalid(self, el: ElementDescriptor) -> tuple[str, str] | None:
        """``(value, why it is invalid)`` for a rule the field itself declares."""
        if el.input_type == "email":
            return "not-an-email", "it is not an email address"
        if el.input_type == "url":
            return "not a url", "it is not a web address"
        if el.input_type == "number":
            if el.maximum:
                return _plain(float(el.maximum) + 1), f"it is above the maximum of {el.maximum}"
            if el.minimum:
                return _plain(float(el.minimum) - 1), f"it is below the minimum of {el.minimum}"
            return None
        if el.pattern:
            for value in ("!!", "0", "zz zz"):
                if not self._matches(el.pattern, value):
                    return value, f"it does not match the required format{' (' + el.title + ')' if el.title else ''}"
        if el.min_length > 1:
            return "a", f"it is shorter than {el.min_length} characters"
        return None

    @staticmethod
    def _matches(pattern: str, value: str) -> bool:
        try:
            return re.fullmatch(pattern, value) is not None
        except re.error:
            return False

    @staticmethod
    def _number(el: ElementDescriptor) -> str:
        low = _number_or(el.minimum, None)
        high = _number_or(el.maximum, None)
        value = 2.0 if low is None else low + (1 if high is None or low + 1 <= high else 0)
        return _plain(min(value, high) if high is not None else value)

    @staticmethod
    def _date(el: ElementDescriptor) -> str:
        candidate = date.today() + timedelta(days=30)
        for bound, step, late in ((el.minimum, 1, False), (el.maximum, -1, True)):
            try:
                limit = date.fromisoformat(bound[:10])
            except (ValueError, TypeError):
                continue
            if (candidate > limit) if late else (candidate < limit):
                candidate = limit + timedelta(days=step)
        return candidate.isoformat()


def _number_or(text: str, default: float | None) -> float | None:
    try:
        return float(text)
    except (TypeError, ValueError):
        return default


def _plain(value: float) -> str:
    return str(int(value)) if value == int(value) else str(value)


def from_pattern(pattern: str) -> str | None:
    """Build a string for a simple HTML ``pattern``; ``None`` when the pattern is too complex."""
    out, i, n = [], 0, len(pattern)
    while i < n:
        ch = pattern[i]
        if ch in "^$":
            i += 1
            continue
        if ch == "[":
            end = pattern.find("]", i + 2)
            if end < 0 or pattern[i + 1] == "^":
                return None
            sample, i = _from_class(pattern[i + 1:end]), end + 1
        elif ch == "\\" and i + 1 < n:
            sample, i = {"d": "1", "w": "a", "s": " "}.get(pattern[i + 1], pattern[i + 1]), i + 2
        elif ch in "(|)?*+{":
            return None
        else:
            sample, i = ("a" if ch == "." else ch), i + 1
        if i < n and pattern[i] == "{":
            end = pattern.find("}", i)
            if end < 0:
                return None
            low = pattern[i + 1:end].split(",")[0]
            count, i = int(low) if low.isdigit() else 1, end + 1
        elif i < n and pattern[i] in "+*?":
            count, i = (1 if pattern[i] == "+" else 0), i + 1
        else:
            count = 1
        out.append(sample * count)
    value = "".join(out)
    try:
        return value if re.fullmatch(pattern, value) else None
    except re.error:
        return None


def _from_class(body: str) -> str:
    if re.search(r"a-z", body):
        return "a"
    if re.search(r"A-Z", body):
        return "A"
    if re.search(r"0-9|\\d", body):
        return "1"
    return body[1] if body.startswith("\\") and len(body) > 1 else body[0]
