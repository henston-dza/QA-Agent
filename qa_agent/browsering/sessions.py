"""The browser of a test run and its guarded sessions.

Every session is its own browser context, so cookies and storage of one scenario cannot leak into
the next, and every context carries the network guard before its first request.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from qa_agent.core.models import RunRequest
from qa_agent.logic.network_guard import CONTEXT_OPTIONS, WorkflowNetworkInterceptor
from qa_agent.logic.safety import SafetyError, is_host_gateway, is_workflow_mutation_authorized, leads_to_this_computer, permitted_addresses

logger = logging.getLogger("qa_agent.browser")
_sandbox = {"available": True}


def start_browser(browser_type: Any, url: str, headless: bool = True) -> Any:
    """Start the browser for the test of a website.

    Chromium runs in its own sandbox, so that a hostile website cannot get at the rest of this computer. Playwright
    leaves it off unless asked, because some systems offer none, such as most containers. There it starts without it.
    """
    if browser_type.name != "chromium":
        return browser_type.launch(headless=headless)
    options = {"headless": headless, "args": _own_web_sockets(url)}
    if _sandbox["available"]:
        try:
            return browser_type.launch(chromium_sandbox=True, **options)
        except Exception:
            browser = browser_type.launch(**options)  # fails as well if the sandbox was not the reason
            _sandbox["available"] = False
            logger.warning("This system offers no sandbox for Chromium, so tested websites run without one. Test websites you do not trust only in a container or on a separate computer.")
            return browser
    return browser_type.launch(**options)


def _own_web_sockets(url: str) -> list[str]:
    """The option with which a website on this computer can use its own WebSockets.

    Chromium does not know where a page comes from that the guard has handed to it, and keeps such a page away from this
    computer and its network. Only the tested address is exempt from that. Everything else stays out of reach, which
    matters most for workers, because the guard does not see their WebSockets.
    """
    if not (leads_to_this_computer(url) or is_host_gateway(url)):
        return []
    try:
        parsed = urlparse(url)
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        addresses = permitted_addresses(parsed.hostname or "", port)
    except (SafetyError, ValueError):
        return []
    hosts = [f"[{address}]" if ":" in address else address for address in addresses]
    return ["--ip-address-space-overrides=" + ",".join(f"{host}:{port}=public" for host in hosts)] if hosts else []


@dataclass
class BrowserSession:
    page: Any
    guard: WorkflowNetworkInterceptor
    context: Any = None
    signed_in: bool = False

    def close(self) -> None:
        for resource in (self.page, self.context):
            try:
                if resource is not None:
                    resource.close()
            except Exception:
                pass


def open_guarded(browser: Any, request: RunRequest, options: dict[str, Any] | None = None, allow_passive: bool = True, allowed_origins: Iterable[str] = ()) -> BrowserSession:
    """Open a session for one part of the exploratory mode, behind the same guard as in the autonomous mode.

    Requests that change data follow the rule for the exploratory checks themselves: free on local test systems,
    elsewhere only with permission.
    """
    options, allowed_origins = {**CONTEXT_OPTIONS, **(options or {})}, tuple(allowed_origins)
    may_change = all(is_workflow_mutation_authorized(request, address, "form") for address in (request.url, *allowed_origins))
    guard = WorkflowNetworkInterceptor(
        request.url, may_change, allow_passive_cross_origin=allow_passive, allowed_origins=allowed_origins,
        excluded_paths=request.excluded_paths, allow_loopback=leads_to_this_computer(request.url, request.run_id),
    )
    guard.certificates_count = not options.get("ignore_https_errors")
    context = browser.new_context(**options)
    guard.attach_context(context)
    page = context.new_page()
    guard.attach(page)
    return BrowserSession(page, guard, context)


class BrowserSessions:
    """Opens and closes the sessions of one run."""

    def __init__(self, base_url: str, allow_mutations: bool = False, browser: Any = None, page: Any = None, excluded_paths: Iterable[str] = (), allow_loopback: bool | None = None) -> None:
        self.base_url = base_url
        self.excluded_paths = tuple(excluded_paths)
        self.allow_loopback = allow_loopback
        self.allow_mutations = allow_mutations
        self._owned: list[BrowserSession] = []
        self.signed_in: BrowserSession | None = None
        if page is None and browser is not None and not hasattr(browser, "new_context"):
            page = browser.new_page()
            self._own_page = True
        else:
            self._own_page = False
        self._browser = browser if hasattr(browser, "new_context") else getattr(getattr(page, "context", None), "browser", None)
        if page is not None:
            guard = self._guard()
            guard.attach(page)
            self.main = BrowserSession(page, guard)
        else:
            self.main = self.open()

    def _guard(self) -> WorkflowNetworkInterceptor:
        return WorkflowNetworkInterceptor(self.base_url, self.allow_mutations, allow_passive_cross_origin=True, excluded_paths=self.excluded_paths, allow_loopback=self.allow_loopback)

    @property
    def isolated(self) -> bool:
        """Whether fresh sessions can be opened next to the main one."""
        return self._browser is not None

    def open(self) -> BrowserSession:
        """Open a session without cookies or storage."""
        if self._browser is None:
            return self.main
        context = self._browser.new_context(**CONTEXT_OPTIONS)
        guard = self._guard()
        guard.attach_context(context)
        page = context.new_page()
        guard.attach(page)
        session = BrowserSession(page, guard, context)
        self._owned.append(session)
        return session

    def release(self, session: BrowserSession) -> None:
        """Close a session that is no longer needed; the main session stays open."""
        if session in self._owned and session is not self.main and session is not self.signed_in:
            self._owned.remove(session)
            session.close()

    def close(self) -> None:
        for session in list(self._owned):
            session.close()
        self._owned.clear()
        if self._own_page:
            self.main.close()
