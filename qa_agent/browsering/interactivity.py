"""Whether a control is ready to react.

Server-rendered applications show their controls before the script that handles them has started.
A click in that moment does nothing, which looks exactly like a broken control. Instead of waiting
a fixed time, the browser is asked whether anything listens to the control yet.
"""
from __future__ import annotations

import logging
from typing import Any

from qa_agent.browsering.page_probe import PROBE_LIB

logger = logging.getLogger(__name__)

# A page that has been open for this long is considered started, whatever it listens to.
STARTUP_MS = 5000
_POLL_MS = 100
_REACTIVE = {"click", "mousedown", "mouseup", "pointerdown", "pointerup", "touchstart", "touchend", "keydown"}
_AUTOMATION_MARK = "__playwright"  # event types with this prefix identify the automation's own script
_CHAIN = "window[Symbol.for('qa.chain')]"

# Controls the browser itself operates are ready at once. For the others, the elements that could
# receive the event are remembered so that their listeners can be inspected.
_COLLECT_SCRIPT = "(el) => {\n" + PROBE_LIB + r"""
if (window.top !== window) return -1;
const native = closestDeep(el, (n) => (n.localName === 'a' && hasAttr(n, 'href')) || n.localName === 'summary' || n.localName === 'label' || n.localName === 'select' || n.localName === 'textarea' || (n.localName === 'input' && n.type !== 'button')
  || (n.localName === 'button' && ((n.form && n.type !== 'button') || hasAttr(n, 'popovertarget') || hasAttr(n, 'commandfor'))));
if (native) return 0;
const chain = [];
for (let n = el; n; n = parentOf(n)) chain.push(n);
chain.push(document, window);
window[Symbol.for('qa.chain')] = chain;
return chain.length;
}"""


def reacts_to_clicks(page: Any, locator: Any) -> bool | None:
    """Whether anything would handle a click; ``None`` when that cannot be determined."""
    session = None
    try:
        count = locator.evaluate(_COLLECT_SCRIPT, timeout=1000)
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            return None
        if count == 0:
            return True
        session = page.context.new_cdp_session(page)
        for index in range(count):
            target = session.send("Runtime.evaluate", {"expression": f"{_CHAIN}[{index}]"}).get("result", {}).get("objectId")
            if not target:
                continue
            listeners = session.send("DOMDebugger.getEventListeners", {"objectId": target}).get("listeners", [])
            automation = {entry.get("scriptId") for entry in listeners if str(entry.get("type")).startswith(_AUTOMATION_MARK)}
            if any(entry.get("type") in _REACTIVE and entry.get("scriptId") not in automation for entry in listeners):
                return True
        return False
    except Exception as exc:
        logger.debug("Listeners could not be inspected: %s", exc)
        return None
    finally:
        try:
            page.evaluate("() => { delete window[Symbol.for('qa.chain')]; }")
            if session is not None:
                session.detach()
        except Exception:
            pass


def page_age_ms(page: Any) -> float:
    """Milliseconds since the document was requested."""
    try:
        age = page.evaluate("() => performance.now()")
        return float(age) if isinstance(age, (int, float)) and not isinstance(age, bool) else STARTUP_MS
    except Exception:
        return STARTUP_MS


def wait_until_interactive(page: Any, locator: Any) -> bool | None:
    """Give a page that is still starting the time to attach its handlers.

    Returns whether the control reacts. The wait ends as soon as a handler exists and never extends
    beyond the start-up phase of the page, so a control that is really dead costs time only once.
    """
    while True:
        reacts = reacts_to_clicks(page, locator)
        if reacts is not False or page_age_ms(page) >= STARTUP_MS:
            return reacts
        try:
            page.wait_for_timeout(_POLL_MS)
        except Exception:
            return reacts


def wait_for_page_age(page: Any, minimum_ms: float) -> None:
    """Let a page reach a minimum age; used when a failure is repeated without any hurry."""
    remaining = minimum_ms - page_age_ms(page)
    if remaining > 0:
        try:
            page.wait_for_timeout(remaining)
        except Exception:
            pass
