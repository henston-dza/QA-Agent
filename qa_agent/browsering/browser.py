"""Bounded browser discovery with telemetry, dark-mode, parallel execution, and locator fallbacks."""
from __future__ import annotations

import random
import re
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
import time
from typing import Protocol
from urllib.parse import urldefrag, urljoin

from qa_agent.core.models import PageSnapshot, RunRequest
from qa_agent.logic.safety import canonical_url, same_origin
from qa_agent.logic.self_healing import LocatorHealer, LocatorHint
from qa_agent.testing.performance import (
    extract_resource_metrics,
    finish_cpu_measurement,
    get_cls,
    get_tti,
    start_cpu_measurement,
)


class BrowserUnavailable(RuntimeError):
    pass


class Browser(Protocol):
    def explore(self, request: RunRequest, evidence_dir: Path) -> list[PageSnapshot]: ...


# ---------------------------------------------------------------------------
# Injected init script — LCP, TTI (long-task), CLS observers
# ---------------------------------------------------------------------------
_INIT_SCRIPT = (
    "new PerformanceObserver(list=>{" 
    "const e=list.getEntries();window.__qa_lcp=e[e.length-1]?.startTime||window.__qa_lcp||0;"
    "}).observe({type:'largest-contentful-paint',buffered:true});"
    "window.__qa_tti=0;window.__qa_cls=0;"
    "try{new PerformanceObserver(list=>{" 
    "list.getEntries().forEach(entry=>{" 
    "const end=entry.startTime+entry.duration;"
    "if(end>window.__qa_tti)window.__qa_tti=end;"
    "});}).observe({type:'longtask',buffered:true});}catch(e){}"
    "try{new PerformanceObserver(list=>{" 
    "list.getEntries().forEach(entry=>{" 
    "if(!entry.hadRecentInput)window.__qa_cls=(window.__qa_cls||0)+entry.value;"
    "});}).observe({type:'layout-shift',buffered:true});}catch(e){}"
)

# ---------------------------------------------------------------------------
# DOM evaluation expression — returns one large object per page visit
# ---------------------------------------------------------------------------
_DOM_EVAL = r"""() => {
    const _escape = id => { try { return CSS.escape(id); } catch(e){ return id; } };
    return {
        title: document.title,
        links: [...document.links].map(a => a.href).filter(Boolean),
        forms: document.forms.length,
        buttons: document.querySelectorAll('button, input[type=submit], [role=button]').length,
        inputs: [...document.querySelectorAll('input, textarea, select')].map(e => ({
            name: e.name||'', id: e.id||'', type: e.type||e.tagName.toLowerCase(),
            label: (document.querySelector('label[for="'+_escape(e.id)+'"]')?.innerText||'').trim(),
            required: e.required ? 'true' : 'false'
        })),
        images: [...document.images].map(i => ({src: i.currentSrc||i.src||'', alt: i.alt||''})),
        headings: [...document.querySelectorAll('h1,h2,h3')].map(h => h.innerText.trim()).filter(Boolean),
        main: Boolean(document.querySelector('main,[role=main]')),
        language: document.documentElement.lang || '',
        metrics: (performance.getEntriesByType('navigation')[0] ? {
            load: performance.getEntriesByType('navigation')[0].loadEventEnd,
            dom:  performance.getEntriesByType('navigation')[0].domContentLoadedEventEnd,
            response: performance.getEntriesByType('navigation')[0].responseEnd
        } : {}),
        paints: performance.getEntriesByType('paint').map(x => ({name:x.name, start:x.startTime})),
        lcp: window.__qa_lcp || 0,
        resources: performance.getEntriesByType('resource').map(x => x.name),
        memory: performance.memory ? performance.memory.usedJSHeapSize : 0,
        invalid: [...document.querySelectorAll('input,textarea,select')]
                  .filter(e => typeof e.checkValidity === 'function' && !e.checkValidity()).map(e => e.name||e.id||e.type),
        navLinks: [...document.querySelectorAll(
            'nav a,[role=navigation] a,header nav a,.navbar a,.nav-menu a'
        )].map(a => a.href).filter(Boolean),
        fileInputs: [...document.querySelectorAll('input[type="file"]')].map(f => ({
            name: f.name||f.id||'', accept: f.accept||'',
            multiple: f.multiple ? 'true' : 'false'
        })),
        formsDetail: [...document.forms].map(f => ({
            action: f.action||'', method: (f.method||'get').toLowerCase(),
            has_csrf_token: [...f.querySelectorAll('input[type="hidden"]')].some(i =>
                ['csrf','_token','authenticity_token','_csrf_token','token','nonce']
                    .some(t => i.name.toLowerCase().includes(t)||(i.id&&i.id.toLowerCase().includes(t)))
            ),
            input_count: f.querySelectorAll('input:not([type="hidden"]),textarea,select').length,
            has_submit: Boolean(f.querySelector('button[type="submit"],input[type="submit"]'))
        })),
        overlaps: (function() {
            const els = [...document.querySelectorAll(
                'button,a,input,select,textarea,[role="button"],[role="link"]'
            )].filter(el => {
                const s = window.getComputedStyle(el);
                return s.display!=='none' && s.visibility!=='hidden' && el.offsetParent!==null;
            });
            const rects = els.map(el => ({
                tag: el.tagName + (el.id ? '#'+el.id : ''),
                r: el.getBoundingClientRect()
            }));
            const overlaps = [];
            for (let i=0; i<rects.length && overlaps.length<8; i++) {
                for (let j=i+1; j<rects.length && overlaps.length<8; j++) {
                    const a=rects[i].r, b=rects[j].r;
                    if (a.right>b.left&&a.left<b.right&&a.bottom>b.top&&a.top<b.bottom
                        &&a.width>0&&a.height>0&&b.width>0&&b.height>0) {
                        overlaps.push({a: rects[i].tag, b: rects[j].tag});
                    }
                }
            }
            return overlaps;
        })(),
        interactiveElements: (function() {
            const items = [];
            const seen = new Set();
            const elements = [...document.querySelectorAll('button, a[href], input:not([type="hidden"]), textarea, select, [role="button"], [role="link"], mat-card, .mat-card')];
            for (const el of elements) {
                if (items.length >= 100) break;
                const type = (el.getAttribute('type') || '').toLowerCase();
                if (type === 'password') continue;
                const tag = el.tagName.toLowerCase();
                const id = el.id ? '#' + el.id : '';
                const cleanId = el.id || '';
                const name = el.getAttribute('name') || '';
                const ariaLabel = (el.getAttribute('aria-label') || '').trim();
                const placeholder = (el.getAttribute('placeholder') || '').trim();
                const role = el.getAttribute('role') || '';
                const text = (el.innerText || el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 60);
                const routerLink = el.getAttribute('routerlink') || el.getAttribute('ng-reflect-router-link') || '';
                const href = (el.getAttribute('href') || '').trim();
                const testId = el.getAttribute('data-testid') || el.getAttribute('data-test') || el.getAttribute('data-cy') || el.getAttribute('data-qa') || '';
                const dataIcon = el.getAttribute('data-icon') || '';

                const attributes = {};
                if (routerLink) { attributes['routerlink'] = routerLink; attributes['router_link'] = routerLink; }
                if (testId) { attributes['data-testid'] = testId; attributes['data_testid'] = testId; }
                if (ariaLabel) { attributes['aria-label'] = ariaLabel; attributes['aria_label'] = ariaLabel; }
                if (role) { attributes['role'] = role; }
                if (name) { attributes['name'] = name; }
                if (cleanId) { attributes['id'] = cleanId; }
                if (type) { attributes['type'] = type; }
                if (href) { attributes['href'] = href; }
                if (placeholder) { attributes['placeholder'] = placeholder; }
                if (dataIcon) { attributes['data-icon'] = dataIcon; }

                let sel = '';
                if (cleanId) {
                    sel = '#' + cleanId;
                } else if (testId) {
                    sel = `${tag}[data-testid='${testId}']`;
                } else if (name) {
                    sel = `${tag}[name='${name}']`;
                } else if (routerLink) {
                    sel = `${tag}[routerlink='${routerLink}']`;
                } else if (ariaLabel) {
                    sel = `${tag}[aria-label*='${ariaLabel.slice(0, 25)}' i]`;
                } else if (href && (href.startsWith('#') || href.startsWith('/'))) {
                    sel = `${tag}[href='${href}']`;
                } else if (role && text && text.length > 2 && text.length < 25) {
                    sel = `${tag}[role='${role}']`;
                }

                const key = `${tag}|${cleanId}|${name}|${ariaLabel}|${routerLink}|${testId}|${text.slice(0, 30)}`;
                if (seen.has(key)) continue;
                seen.add(key);
                items.push({
                    tag,
                    selector: sel,
                    id: cleanId,
                    name,
                    role,
                    aria_label: ariaLabel,
                    placeholder,
                    text: text.slice(0, 40),
                    router_link: routerLink,
                    routerlink: routerLink,
                    data_testid: testId,
                    attributes,
                    href: href.startsWith('#') || href.startsWith('/') ? href : '',
                    disabled: el.hasAttribute('disabled') || el.getAttribute('aria-disabled') === 'true'
                });
            }
            return items;
        })()
    };
}"""


def _wait_for_page_readiness(page: Any, max_wait_ms: int = 1500) -> None:
    """Bounded, configurable DOM-readiness strategy.

    - Waits for document load state with a short bounded timeout.
    - Safely dismisses non-consequential overlays and welcome modals (e.g. Juice Shop dialogs).
    - Checks for dynamic SPA DOM stabilization without requiring networkidle unconditionally.
    - Gracefully handles pages with 0 interactive elements.
    """
    try:
        page.wait_for_load_state("load", timeout=min(800, max_wait_ms))
    except Exception:
        pass

    # Safe overlay dismissal: strictly limited to non-consequential informational modals and cookie notices
    safe_dismiss_selectors = [
        "button[aria-label='Close Welcome Banner']",
        "button[aria-label*='Close Welcome Banner' i]",
        "app-welcome-banner button[aria-label*='Close' i]",
        "button.close-dialog",
        "a[aria-label='dismiss cookie message']",
        "button[aria-label='dismiss cookie message']",
        "a.cc-btn.cc-dismiss",
        "button.cc-btn",
        "button:has-text('Me want it!')",
        "button:has-text('Got it')",
    ]

    dismissed = False
    for sel in safe_dismiss_selectors:
        try:
            loc = page.locator(sel)
            if loc.count() > 0:
                vis = loc.locator("visible=true")
                target = vis.first if vis.count() > 0 else loc.first
                if target.is_visible(timeout=100):
                    target.click(timeout=500)
                    dismissed = True
        except Exception:
            pass

    if dismissed:
        try:
            page.wait_for_timeout(250)
        except Exception:
            pass

    # Stability polling: wait up to max_wait_ms for interactive elements to appear and stabilize
    start_t = time.perf_counter()
    last_count = -1
    while (time.perf_counter() - start_t) * 1000 < max_wait_ms:
        try:
            count = page.evaluate("""() => {
                return document.querySelectorAll('button, a[href], input:not([type="hidden"]), textarea, select, [role="button"], [role="link"], mat-card, .mat-card').length;
            }""")
            if count > 0 and count == last_count:
                break
            last_count = count
            page.wait_for_timeout(100)
        except Exception:
            break


class PlaywrightBrowser:
    """Bounded browser discovery with telemetry, recording, and locator fallbacks."""

    def explore(self, request: RunRequest, evidence_dir: Path) -> list[PageSnapshot]:
        try:
            try:
                from playwright.sync_api import sync_playwright as _check  # noqa: F401
            except ImportError as exc:
                raise BrowserUnavailable(
                    "Playwright not installed. Run: python -m pip install -e '.[browser]' "
                    "and python -m playwright install chromium"
                ) from exc

            evidence_dir.mkdir(parents=True, exist_ok=True)
            self.flow_graph: list[list[str]] = []
            snapshots: list[PageSnapshot] = []

            if request.parallel_browsers and len(request.browser_names) > 1:
                merged_fg: list[list[str]] = []
                with ThreadPoolExecutor(max_workers=len(request.browser_names)) as pool:
                    futures = {
                        pool.submit(self._run_browser, name, request, evidence_dir): name
                        for name in request.browser_names
                    }
                    for fut in as_completed(futures):
                        try:
                            snaps, fg = fut.result()
                            snapshots.extend(snaps)
                            merged_fg.extend(fg)
                        except Exception:
                            pass
                self.flow_graph = merged_fg
            else:
                for browser_name in request.browser_names:
                    snaps, fg = self._run_browser(browser_name, request, evidence_dir)
                    snapshots.extend(snaps)
                    self.flow_graph.extend(fg)

            if not snapshots:
                raise BrowserUnavailable(
                    "No requested Playwright browser was available or the target URL could not be reached. "
                    "Use chromium, firefox, or webkit."
                )
            return snapshots
        except BrowserUnavailable:
            raise
        except Exception as exc:
            raise BrowserUnavailable(str(exc)) from exc

    # ------------------------------------------------------------------
    # Per-browser runner (thread-safe: each call creates its own sync_playwright)
    # ------------------------------------------------------------------

    def _run_browser(
        self,
        browser_name: str,
        request: RunRequest,
        evidence_dir: Path,
    ) -> tuple[list[PageSnapshot], list[list[str]]]:
        try:
            from playwright.sync_api import TimeoutError as PwTimeout, sync_playwright
        except ImportError:
            return [], []

        with sync_playwright() as playwright:
            browser_type = getattr(playwright, browser_name, None)
            if browser_type is None:
                return [], []
            try:
                browser = browser_type.launch(headless=request.headless)
            except Exception:
                return [], []
            ctx_opts: dict = {}
            if request.mobile_emulation:
                ctx_opts.update(
                    {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True}
                )
            else:
                ctx_opts["viewport"] = {"width": 1440, "height": 900}
            if request.capture_har:
                ctx_opts["record_har_path"] = str(evidence_dir / f"{browser_name}.har")
            if request.capture_video:
                ctx_opts["record_video_dir"] = str(evidence_dir / "videos")

            ctx = browser.new_context(**ctx_opts)
            page = ctx.new_page()
            page.on("dialog", lambda d: d.dismiss())

            console_errors: list[str] = []
            failed_requests: list[str] = []
            observed_apis: set[str] = set()
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("requestfailed", lambda r: failed_requests.append(f"{r.url}: {r.failure or 'failed'}"))
            page.on(
                "response",
                lambda r: observed_apis.add(r.url)
                if self._looks_like_api(r.url, r.headers.get("content-type", ""))
                else None,
            )
            page.add_init_script(_INIT_SCRIPT)

            try:
                self._login_if_requested(page, request, PwTimeout)
                snaps, fg = self._crawl(
                    page, request, evidence_dir, browser_name,
                    console_errors, failed_requests, observed_apis,
                )
            except BrowserUnavailable:
                return [], []
            except Exception as e:
                import traceback
                print(f"Exception in _run_browser: {e}")
                traceback.print_exc()
                return [], []
            finally:
                ctx.close()
                # Playwright finalises recordings when the context closes. Capture the
                # persisted path after close so reports never point at incomplete video.
                if request.capture_video:
                    for snap in snaps if 'snaps' in locals() else []:
                        try:
                            if snap.video_path is None and page.video:
                                snap.video_path = str(page.video.path())
                        except Exception:
                            continue
                browser.close()

            # Optional dark-mode pass (separate context)
            if request.dark_mode_testing and snaps:
                self._add_dark_screenshots(playwright, browser_name, request, evidence_dir, snaps)

            return snaps, fg

    # ------------------------------------------------------------------
    # Dark-mode screenshot pass
    # ------------------------------------------------------------------

    @staticmethod
    def _add_dark_screenshots(
        playwright,
        browser_name: str,
        request: RunRequest,
        evidence_dir: Path,
        snaps: list[PageSnapshot],
    ) -> None:
        try:
            bt = getattr(playwright, browser_name, None)
            if bt is None:
                return
            browser = bt.launch(headless=request.headless)
            dark_ctx = browser.new_context(
                viewport={"width": 1440, "height": 900},
                color_scheme="dark",
            )
            dark_page = dark_ctx.new_page()
            for idx, snap in enumerate(snaps, start=1):
                try:
                    dark_page.goto(snap.url, wait_until="domcontentloaded", timeout=10000)
                    dark_page.wait_for_timeout(200)
                    dark_ss = str(evidence_dir / f"{browser_name}-dark-{idx}.png")
                    dark_page.screenshot(path=dark_ss, full_page=True)
                    snap.dark_screenshot = dark_ss
                except Exception:
                    pass
            dark_ctx.close()
            browser.close()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Login
    # ------------------------------------------------------------------

    def _login_if_requested(self, page, request: RunRequest, timeout_error) -> None:
        if not (request.credentials.username and request.credentials.password):
            return
        try:
            page.goto(request.url, wait_until="domcontentloaded")
            self._fill_with_fallback(
                page, request.credentials.username_selector, request.credentials.username,
                [
                    'input[type="email"]', 'input[name*="user" i]', 'input[name*="email" i]',
                    'input[autocomplete="username"]', 'input[id*="user" i]', 'input[id*="email" i]',
                    'input[placeholder*="email" i]', 'input[placeholder*="user" i]',
                ],
            )
            password_locator = self._fill_with_fallback(
                page, request.credentials.password_selector, request.credentials.password,
                ['input[type="password"]'],
            )
            self._submit_login_form(page, password_locator, request.credentials.submit_selector)
            try:
                page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                pass
            page.wait_for_load_state("domcontentloaded", timeout=10000)
        except Exception:
            # A site may have a multi-step or SSO login that cannot be inferred safely.
            # Continue the permitted crawl rather than labelling valid credentials as a browser failure.
            return

    @staticmethod
    def _fill_with_fallback(page, selector: str, value: str, fallbacks: list[str]):
        hint = LocatorHint(
            selector,
            name="username" if "user" in selector or "email" in selector else "password",
        )
        # Ensure a healing events list exists on the page so callers can collect them
        try:
            if not hasattr(page, "_healing_events"):
                page._healing_events = []
        except Exception:
            pass

        def _on_heal(evt: dict) -> None:
            try:
                evt.setdefault("page", getattr(page, "url", ""))
                page._healing_events.append(evt)
            except Exception:
                pass

        locator = LocatorHealer().locate(page, hint, on_heal=_on_heal)
        if locator:
            locator.fill(value)
            return locator
        for candidate in fallbacks:
            loc = page.locator(candidate).first
            if loc.count():
                loc.fill(value)
                return loc
        raise BrowserUnavailable(
            f"Could not locate login control using selector or fallbacks: {selector}"
        )

    @staticmethod
    def _submit_login_form(page, password_locator, configured_selector: str) -> None:
        """Submit the form that owns the password field before using page-wide fallbacks."""
        form = password_locator.locator("xpath=ancestor::form[1]")
        submit_candidates = [
            f"{configured_selector}",
            'button[type="submit"]', 'input[type="submit"]',
            'button:not([type])', 'button[type="button"]',
        ]
        for scope in (form, page):
            try:
                if scope is form and not form.count():
                    continue
                for selector in submit_candidates:
                    button = scope.locator(selector).first
                    if button.count() and button.is_visible():
                        button.click(timeout=5000)
                        return
            except Exception:
                continue
        for label in (re.compile(r"sign\s*in", re.I), re.compile(r"log\s*in", re.I), re.compile(r"login", re.I)):
            button = page.get_by_role("button", name=label).first
            if button.count() and button.is_visible():
                button.click(timeout=5000)
                return
        password_locator.press("Enter")

    # ------------------------------------------------------------------
    # BFS crawl
    # ------------------------------------------------------------------

    def _crawl(
        self,
        page,
        request: RunRequest,
        evidence_dir: Path,
        browser_name: str,
        console_errors: list[str],
        failed_requests: list[str],
        observed_apis: set[str],
    ) -> tuple[list[PageSnapshot], list[list[str]]]:
        visited: set[str] = set()
        flow_graph: list[list[str]] = []
        queue: deque[tuple[str, str | None, int]] = deque([(request.url, None, 0)])
        if (
            request.security_authorized
            and request.allow_active_security_probes
            and request.security_probe_paths
        ):
            for path in request.security_probe_paths:
                queue.append((urljoin(request.url, path), request.url, 0))
        snapshots: list[PageSnapshot] = []

        while queue and len(snapshots) < request.max_pages:
            url, parent_url, depth = queue.popleft()
            url = canonical_url(url)
            if url in visited or not same_origin(url, request.url):
                continue
            visited.add(url)
            if parent_url:
                parent_url = canonical_url(parent_url)
                if parent_url != url:
                    flow_graph.append([parent_url, url])

            cpu_proc = start_cpu_measurement()
            try:
                response = page.goto(url, wait_until="domcontentloaded")
                _wait_for_page_readiness(page)
            except Exception as nav_err:
                finish_cpu_measurement(cpu_proc)
                if not snapshots:
                    snapshots.append(PageSnapshot(
                        url=url,
                        title=f"Navigation Error: {nav_err}",
                        status=0,
                        browser=browser_name,
                        metrics={},
                    ))
                    break
                continue
            cpu_pct = finish_cpu_measurement(cpu_proc)

            # Security: directory listing / sensitive file probe
            is_probe = (
                any(url.endswith(p.lstrip("/")) for p in request.security_probe_paths)
                if request.security_probe_paths
                else False
            )
            if is_probe and response and response.status == 200:
                content = page.content().lower()
                if "index of /" in content or "parent directory" in content:
                    console_errors.append(
                        f"SECURITY_VULN_DIR_LISTING: Directory listing on probed path: {url}"
                    )
                elif any(k in url.lower() for k in [".env", ".git", "config"]):
                    console_errors.append(
                        f"SECURITY_VULN_DIR_LISTING: Sensitive file exposed: {url}"
                    )

            # Collect DOM data
            dom = page.evaluate(_DOM_EVAL)
            tti_val = get_tti(page)
            cls_val = get_cls(page)
            _slow_resources, slow_count = extract_resource_metrics(page)

            metrics: dict[str, float] = {
                "load_ms": float(dom["metrics"].get("load", 0)),
                "dom_content_loaded_ms": float(dom["metrics"].get("dom", 0)),
                "response_ms": float(dom["metrics"].get("response", 0)),
                "lcp_ms": float(dom["lcp"] or 0),
                "js_heap_bytes": float(dom["memory"] or 0),
                "resource_count": float(len(dom["resources"])),
                "tti_ms": tti_val,
                "cls_score": cls_val,
                "cpu_percent": cpu_pct,
                "slow_resource_count": slow_count,
            }
            for paint in dom["paints"]:
                if paint["name"] == "first-contentful-paint":
                    metrics["fcp_ms"] = float(paint["start"])

            page_idx = len(snapshots) + 1
            screenshot = evidence_dir / f"{browser_name}-page-{page_idx}.png"
            page.screenshot(path=str(screenshot), full_page=True)

            # ── Accessibility-highlighted screenshot ──────────────────────────
            # Outline unlabelled inputs and missing-alt images with a visible
            # red border so auditors can see the exact offending elements.
            a11y_screenshot: str | None = None
            try:
                highlighted = page.evaluate("""
                    () => {
                        const markers = [];
                        // Highlight inputs with no label / name / id
                        document.querySelectorAll('input,textarea,select').forEach(el => {
                            const id = el.id || '';
                            const hasLabel = id
                                ? Boolean(document.querySelector('label[for="' + CSS.escape(id) + '"]'))
                                : false;
                            if (!hasLabel && !el.name && !el.id &&
                                    !['hidden','submit','button'].includes(el.type)) {
                                el.style.outline = '3px solid red';
                                el.style.outlineOffset = '2px';
                                markers.push('input');
                            }
                        });
                        // Highlight images with no alt text
                        document.querySelectorAll('img').forEach(img => {
                            if (!img.alt || !img.alt.trim()) {
                                img.style.outline = '3px solid red';
                                img.style.outlineOffset = '2px';
                                markers.push('img');
                            }
                        });
                        return markers.length;
                    }
                """)
                if highlighted:
                    a11y_ss_path = evidence_dir / f"{browser_name}-a11y-{page_idx}.png"
                    page.screenshot(path=str(a11y_ss_path), full_page=True)
                    a11y_screenshot = str(a11y_ss_path)
                    # Remove highlights so they don't affect subsequent logic
                    page.evaluate("""
                        () => {
                            document.querySelectorAll('input,textarea,select,img').forEach(el => {
                                el.style.outline = '';
                                el.style.outlineOffset = '';
                            });
                        }
                    """)
            except Exception:
                pass

            axe = self._axe(page, request.axe_script_path)
            resource_apis = [
                item for item in dom["resources"] if self._looks_like_api(item, "")
            ]
            video_path: str | None = None
            if request.capture_video:
                try:
                    video_path = page.video.path()
                except Exception:
                    pass

            snap = PageSnapshot(
                url,
                dom["title"],
                response.status if response else None,
                dom["links"],
                dom["forms"],
                dom["buttons"],
                dom["inputs"],
                dom["images"],
                dom["headings"],
                dom["main"],
                dom["language"],
                metrics,
                str(screenshot),
                dict(response.headers) if response else {},
                browser_name,
                sorted(observed_apis.union(resource_apis)),
                list(console_errors),
                list(failed_requests),
                axe,
                video_path,
                str(evidence_dir / f"{browser_name}.har") if request.capture_har else None,
                None,  # dark_screenshot – filled in _add_dark_screenshots
                dom.get("navLinks", []),
                dom.get("overlaps", []) if request.detect_overlaps else [],
                dom.get("fileInputs", []),
                dom.get("formsDetail", []),
                a11y_screenshot,  # accessibility_screenshot
            )
            if not hasattr(page, "_healing_events"):
                page._healing_events = []
            if not hasattr(page, "_action_history"):
                page._action_history = []
            snap.healing_events = list(getattr(page, "_healing_events", []) or [])
            snap.action_history = list(getattr(page, "_action_history", []) or [])
            snap.interactive_elements = list(dom.get("interactiveElements", []) or [])
            snapshots.append(snap)

            old_err = len(console_errors)
            old_fail = len(failed_requests)

            # Determine if this is the login page
            is_login_page = url == canonical_url(request.url)

            # Prevent active security probing and crawling on off-origin pages (e.g. external redirects)
            is_off_origin = not same_origin(page.url, request.url)
            if is_off_origin:
                continue

            should_skip = self._should_skip_page(
                page,
                url,
                bool(request.credentials.username and request.credentials.password),
            )
            if should_skip:
                continue

            # Active security probes (SQLi, XSS)
            if request.security_authorized and request.allow_active_security_probes and not is_login_page:
                probe_shots = self._active_security_probe(
                    page, url, console_errors, evidence_dir, browser_name, page_idx
                )
                if probe_shots:
                    snap.interaction_screenshots.extend(probe_shots)

            # Exploratory: negative / boundary inputs
            if request.allow_mutations and not is_login_page:
                try:
                    if not hasattr(page, "_action_history"):
                        page._action_history = []

                    def _neg_decision(evt: dict):
                        try:
                            page._action_history.append(evt)
                            snap.action_history.append(evt)
                        except Exception:
                            pass

                    self._negative_input_test(page, on_decision=_neg_decision)
                except Exception:
                    pass

            # Exploratory: mutation (button clicks)
            if request.allow_mutations and not is_login_page:
                try:
                    if not hasattr(page, "_action_history"):
                        page._action_history = []

                    def _mut_decision(evt: dict):
                        try:
                            page._action_history.append(evt)
                            snap.action_history.append(evt)
                        except Exception:
                            pass

                    self._mutation_test(page, on_decision=_mut_decision)
                except Exception:
                    pass

            # Exploratory: back/forward, reload, new tab
            if random.random() < 0.25:
                try:
                    page.go_back(wait_until="domcontentloaded")
                    page.wait_for_timeout(100)
                    page.go_forward(wait_until="domcontentloaded")
                    page.wait_for_timeout(100)
                except Exception:
                    pass
            if random.random() < 0.20:
                try:
                    page.reload(wait_until="domcontentloaded")
                    page.wait_for_timeout(100)
                except Exception:
                    pass
            if random.random() < 0.15:
                try:
                    tab = page.context.new_page()
                    tab.goto(url, wait_until="domcontentloaded")
                    tab.wait_for_timeout(100)
                    tab.close()
                except Exception:
                    pass

            new_console = console_errors[old_err:]
            new_failed = failed_requests[old_fail:]
            if new_console:
                snap.console_errors.extend(new_console)
            if new_failed:
                snap.failed_requests.extend(new_failed)

            # ── Post-interaction screenshot ───────────────────────────────────
            # If any new errors were captured during probes / mutations, take a
            # screenshot of the page in its post-interaction state as evidence.
            if new_console or new_failed:
                try:
                    post_ss_path = evidence_dir / f"{browser_name}-post-{page_idx}.png"
                    page.screenshot(path=str(post_ss_path), full_page=True)
                    snap.interaction_screenshots.append(str(post_ss_path))
                except Exception:
                    pass

            if depth < request.max_depth:
                queue.extend(
                    (urljoin(url, link), url, depth + 1)
                    for link in dom["links"]
                    if same_origin(urljoin(url, link), request.url)
                )
        return snapshots, flow_graph

    # ------------------------------------------------------------------
    # Security probes
    # ------------------------------------------------------------------

    @staticmethod
    def _looks_like_login_page(page, url: str, has_credentials: bool) -> bool:
        if has_credentials:
            return False
        try:
            content = page.content().lower()
        except Exception:
            return False
        if not content:
            return False

        auth_terms = ("sign in", "log in", "login", "forgot password", "remember me", "username", "email", "password")
        if not any(term in content for term in auth_terms):
            return False

        has_password_input = 'type="password"' in content or "type='password'" in content or 'name="password"' in content
        has_login_signal = any(term in content for term in ("sign in", "log in", "login", "forgot password"))
        has_identity_field = (
            'type="email"' in content
            or 'name="username"' in content
            or 'name="email"' in content
            or 'autocomplete="username"' in content
        )
        url_is_auth = any(token in url.lower() for token in ("/login", "/signin", "/sign-in", "/auth", "/account/login"))
        return (has_password_input and (has_login_signal or has_identity_field)) or url_is_auth

    @staticmethod
    def _should_skip_page(page, url: str, has_credentials: bool) -> bool:
        if has_credentials:
            return False
        try:
            content = page.content().lower()
        except Exception:
            return False
        if not content:
            return False

        has_password_input = 'type="password"' in content or "type='password'" in content or 'name="password"' in content
        has_login_signal = any(term in content for term in ("sign in", "log in", "login", "forgot password"))
        has_identity_field = (
            'type="email"' in content
            or 'name="username"' in content
            or 'name="email"' in content
            or 'autocomplete="username"' in content
        )
        url_is_auth = any(token in url.lower() for token in ("/login", "/signin", "/sign-in", "/auth", "/account/login"))
        return (has_password_input and has_identity_field) or (has_login_signal and has_password_input) or url_is_auth

    @staticmethod
    def _active_security_probe(
        page,
        url: str,
        console_errors: list[str],
        evidence_dir: Path | None = None,
        browser_name: str = "chromium",
        page_idx: int = 0,
    ) -> list[str]:
        """Run SQLi / XSS probes and capture a targeted screenshot on every hit.

        Returns a list of absolute paths to screenshots taken during probing.
        """
        captured: list[str] = []
        try:
            inputs = page.locator('input:not([type="hidden"]), textarea')
            count = inputs.count()
            for i in range(min(count, 5)):
                inp = inputs.nth(i)
                if not (inp.is_visible() and inp.is_enabled()):
                    continue

                # ── SQL Injection ────────────────────────────────────────────
                baseline_content = page.content().lower()
                sqli = "' OR '1'='1"
                inp.fill(sqli)
                page.wait_for_timeout(150)
                content = page.content().lower()
                matched_sig = None
                for sig in [
                    "you have an error in your sql syntax",
                    "mysql_fetch",
                    "syntax error at or near",
                    "sqlite3.operationalerror",
                    "unclosed quotation mark",
                    "ora-00933",
                    "microsoft sql native client error",
                    "postgresql query failed",
                    "pg_query",
                    "unrecognized token:",
                ]:
                    if sig in content and sig not in baseline_content:
                        matched_sig = sig
                        break
                if matched_sig:
                    console_errors.append(
                        f"SECURITY_VULN_SQLI: SQL Injection on input with payload "
                        f"'{sqli}'. Matched DB error signature: {matched_sig}"
                    )
                    # Highlight the vulnerable input and screenshot it
                    if evidence_dir:
                        try:
                            page.evaluate(
                                "el => { el.style.outline='4px solid red';"
                                " el.style.boxShadow='0 0 8px red'; }",
                                inp.element_handle(),
                            )
                            ss_path = str(
                                evidence_dir
                                / f"{browser_name}-sqli-input{i}-page{page_idx}.png"
                            )
                            page.screenshot(path=ss_path, full_page=True)
                            captured.append(ss_path)
                            # record decision event for probe hit
                            try:
                                if hasattr(page, "_healing_events") and page._healing_events is not None:
                                    page._healing_events.append({
                                        "action": "security_probe_sqli",
                                        "page": url,
                                        "target": inp.get_attribute("name") if hasattr(inp, 'get_attribute') else '',
                                        "reason": "Active SQLi probe matched DB error signature",
                                        "confidence": 0.8,
                                        "risk": "high",
                                        "result": matched_sig,
                                        "timestamp": datetime.now(timezone.utc).isoformat(),
                                    })
                            except Exception:
                                pass
                            # Remove highlight
                            page.evaluate(
                                "el => { el.style.outline=''; el.style.boxShadow=''; }",
                                inp.element_handle(),
                            )
                        except Exception:
                            pass
                    break

                # ── XSS ─────────────────────────────────────────────────────
                xss = "<script>console.warn('QA_XSS')</script>"
                inp.fill(xss)
                page.wait_for_timeout(150)
                if xss in page.content():
                    console_errors.append(
                        f"SECURITY_VULN_XSS: Reflected XSS with payload '{xss}'"
                    )
                    # Highlight the vulnerable input and screenshot it
                    if evidence_dir:
                        try:
                            page.evaluate(
                                "el => { el.style.outline='4px solid orange';"
                                " el.style.boxShadow='0 0 8px orange'; }",
                                inp.element_handle(),
                            )
                            ss_path = str(
                                evidence_dir
                                / f"{browser_name}-xss-input{i}-page{page_idx}.png"
                            )
                            page.screenshot(path=ss_path, full_page=True)
                            captured.append(ss_path)
                            # record decision event for probe hit
                            try:
                                if hasattr(page, "_healing_events") and page._healing_events is not None:
                                    page._healing_events.append({
                                        "action": "security_probe_xss",
                                        "page": url,
                                        "target": inp.get_attribute("name") if hasattr(inp, 'get_attribute') else '',
                                        "reason": "Active XSS probe reflected payload",
                                        "confidence": 0.8,
                                        "risk": "high",
                                        "result": "reflected",
                                        "timestamp": datetime.now(timezone.utc).isoformat(),
                                    })
                            except Exception:
                                pass
                            page.evaluate(
                                "el => { el.style.outline=''; el.style.boxShadow=''; }",
                                inp.element_handle(),
                            )
                        except Exception:
                            pass
        except Exception:
            pass
        return captured



    @staticmethod
    def _negative_input_test(page, on_decision=None) -> None:
        try:
            inputs = page.locator('input:not([type="hidden"]), textarea, select')
            for i in range(min(inputs.count(), 5)):
                inp = inputs.nth(i)
                if not (inp.is_visible() and inp.is_enabled()):
                    continue
                t = inp.get_attribute("type") or "text"
                val = None
                if t in ("number", "range"):
                    val = "-99999"
                    inp.fill(val)
                elif t == "email":
                    val = "invalid-email-address"
                    inp.fill(val)
                else:
                    val = "A" * 1000
                    inp.fill(val)
                try:
                    if on_decision:
                        if not hasattr(page, "_action_history"):
                            page._action_history = []
                        evt = {
                            "action": "negative_input",
                            "page": getattr(page, 'url', ''),
                            "target": inp.get_attribute('name') if hasattr(inp, 'get_attribute') else '',
                            "reason": "boundary/negative input test",
                            "confidence": 0.6,
                            "risk": "medium",
                            "result": val,
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                        }
                        page._action_history.append(evt)
                        on_decision(evt)
                except Exception:
                    pass
        except Exception:
            pass



    @staticmethod
    def _mutation_test(page, on_decision=None) -> None:
        try:
            buttons = page.locator('button, [role="button"]')
            for b in range(min(buttons.count(), 3)):
                btn = buttons.nth(b)
                if btn.is_visible() and btn.is_enabled():
                    try:
                        btn.click(timeout=1000)
                        page.wait_for_timeout(100)
                        if on_decision:
                            if not hasattr(page, "_action_history"):
                                page._action_history = []
                            evt = {
                                "action": "click",
                                "page": getattr(page, 'url', ''),
                                "target": f"button_index_{b}",
                                "reason": "exploratory click",
                                "confidence": 0.7,
                                "risk": "low",
                                "result": "clicked",
                                "timestamp": datetime.now(timezone.utc).isoformat(),
                            }
                            page._action_history.append(evt)
                            on_decision(evt)
                    except Exception:
                        if on_decision:
                            try:
                                if not hasattr(page, "_action_history"):
                                    page._action_history = []
                                evt = {
                                    "action": "click",
                                    "page": getattr(page, 'url', ''),
                                    "target": f"button_index_{b}",
                                    "reason": "exploratory click",
                                    "confidence": 0.2,
                                    "risk": "low",
                                    "result": "failed",
                                    "timestamp": datetime.now(timezone.utc).isoformat(),
                                }
                                page._action_history.append(evt)
                                on_decision(evt)
                            except Exception:
                                pass
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Utilities
    # ------------------------------------------------------------------

    @staticmethod
    def _looks_like_api(url: str, content_type: str) -> bool:
        text = f"{url} {content_type}".lower()
        return any(token in text for token in ("/api/", "graphql", "application/json", ".json"))

    @staticmethod
    def _axe(page, script_path: str | None) -> list[dict[str, str]]:
        if not script_path or not Path(script_path).exists():
            return []
        try:
            page.add_script_tag(path=script_path)
            results = page.evaluate(
                "async () => { const r = await axe.run(); "
                "return r.violations.map(v => ({id:v.id, impact:v.impact||'unknown', help:v.help})); }"
            )
            return [{str(k): str(v) for k, v in item.items()} for item in results]
        except Exception:
            return []
