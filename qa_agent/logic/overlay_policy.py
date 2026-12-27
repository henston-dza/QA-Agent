"""One policy for deciding which control may close an unexpected overlay.

Used while exploring and while recovering, so both obey the same rule: an overlay may only be
closed by a control whose sole meaning is "close this". Consent is never granted on the user's
behalf; declining it is allowed because that is the privacy-preserving choice.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from qa_agent.logic.element_semantics import is_prohibited_url, prohibited_reason

_CLOSE = re.compile(r"\b(?:close|dismiss|hide|cerrar|fermer|schlie(?:ß|ss)en|fechar|chiudi)\b|^x$|^[×✕✖✗✘]$", re.IGNORECASE)
_DECLINE = re.compile(
    r"\b(?:decline|reject|refuse|deny|no,? thanks|not now|maybe later|skip|only (?:necessary|essential)|(?:necessary|essential) only|continue without)\b",
    re.IGNORECASE,
)
_CONSENT = re.compile(r"\b(?:accept|agree|allow|subscribe|consent|opt[- ]?in|permission|enable|join|i understand|confirm|yes)\b", re.IGNORECASE)


def dismissal_rank(control: dict[str, Any]) -> int:
    """0 = must not be used; higher = clearer dismissal."""
    text = f"{control.get('text', '')} {control.get('aria_label', '')}".strip()
    if control.get("role") == "submit" or control.get("prohibited_consent"):
        return 0
    if _CONSENT.search(text) and not _DECLINE.search(text):
        return 0
    if prohibited_reason(text):
        return 0
    href = control.get("href", "")
    if href and (is_prohibited_url(href) or not href.startswith(("#", "javascript:"))):
        return 0  # following a link leaves the page instead of closing the overlay
    if _CLOSE.search(control.get("aria_label", "")) or _CLOSE.search(control.get("text", "")):
        return 3
    if _DECLINE.search(text):
        return 2
    if control.get("dismiss_attr"):
        return 1
    return 0


def select_dismissal(controls: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    """Pick the clearest safe dismissal control, or ``None`` when every option is ambiguous."""
    ranked = [(dismissal_rank(c), -i, c) for i, c in enumerate(controls)]
    ranked = [r for r in ranked if r[0] > 0]
    return max(ranked, key=lambda r: (r[0], r[1]))[2] if ranked else None
