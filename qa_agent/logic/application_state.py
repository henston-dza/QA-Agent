"""One structured snapshot of what the application currently shows.

Taken before and after every scenario step in a single browser call, and compared to describe the
effect of the step: navigation, dialogs, messages, loading, field and form state.
"""
from __future__ import annotations

from typing import Any

from qa_agent.browsering.page_analyzer import page_fingerprint
from qa_agent.browsering.page_probe import PROBE_LIB
from qa_agent.core.redaction import redact_text
from qa_agent.core.wording import counted

_STATE_SCRIPT = "() => {\n" + PROBE_LIB + r"""
const seen = (sel, n) => [...document.querySelectorAll(sel)].filter(isRendered).slice(0, n);
const label = (e) => cut(e.getAttribute('aria-label') || (e.querySelector('h1,h2,h3,[role=heading]') || {}).innerText || '', 80) || 'untitled dialog';
const alerts = seen('[role=alert],[role=status],[aria-live=assertive],[class*="error" i],[class*="toast" i]', 12).map((e) => cut(innerTextOf(e), 140)).filter(Boolean);
const fields = seen('input:not([type=hidden]),select,textarea', 200);
return {
  title: cut(document.title, 120), ready: document.readyState, loading: isLoading(),
  heading: cut((seen('h1,h2,[role=heading]', 1)[0] || {}).innerText || '', 120),
  dialogs: seen('dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]', 5).map(label),
  alerts: [...new Set(alerts)].slice(0, 5),
  fields: fields.length, invalid_fields: fields.filter((f) => f.getAttribute('aria-invalid') === 'true').length,
  password_field: fields.some((f) => f.type === 'password'), focused: document.activeElement && document.activeElement !== document.body ? document.activeElement.localName : '',
};
}"""


def capture_application_state(page: Any) -> dict[str, Any]:
    """Return the snapshot; an unreadable page yields an empty one rather than an error."""
    prints = page_fingerprint(page)
    try:
        state = page.evaluate(_STATE_SCRIPT)
    except Exception:
        state = None
    if not isinstance(state, dict) or not prints:
        return {}
    state["alerts"] = [redact_text(a) for a in state["alerts"]]
    flags = (["dialog_open"] if state["dialogs"] else []) + (["loading"] if state["loading"] else [])
    return {
        **state, "url": prints["url"], "raw_url": prints["url"], "visible_controls": prints["count"], "context_flags": flags,
        "auth_status": "unknown", "state_fingerprint": f"{prints['text']}:{prints['state']}:{prints['value_state']}",
    }


def describe_change(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """What a person would say happened between two snapshots."""
    if not before or not after:
        return []
    changes = []
    if before["url"] != after["url"]:
        changes.append(f"navigated to {after['url']}")
    elif before["heading"] != after["heading"]:
        changes.append(f"heading changed to \"{after['heading']}\"")
    changes += [f"dialog \"{d}\" opened" for d in after["dialogs"] if d not in before["dialogs"]]
    changes += [f"dialog \"{d}\" closed" for d in before["dialogs"] if d not in after["dialogs"]]
    changes += [f"message \"{a}\" appeared" for a in after["alerts"] if a not in before["alerts"]]
    if after["invalid_fields"] != before["invalid_fields"]:
        changes.append(f"{counted(after['invalid_fields'], 'field')} marked invalid")
    difference = after["visible_controls"] - before["visible_controls"]
    if difference and before["url"] == after["url"]:
        changes.append(f"{counted(abs(difference), 'control')} {'appeared' if difference > 0 else 'disappeared'}")
    if not changes and before["state_fingerprint"] != after["state_fingerprint"]:
        changes.append("content or field values changed")
    return changes
