"""Application State Intelligence and Authentication Hardening (Phase 7.1 / Phase 7.1.2).

Provides:
1. Application State representation and deterministic fingerprinting:
   - Canonical URL normalization preserving SPA routes (#/path).
   - State-aware graph node identity (format_node_id, extract_node_url).
   - Discrete auth statuses: 'anonymous', 'authenticated', 'session_expired', 'unknown'.
   - Invariance to dynamic prices, timestamps, random nonces, and raw secrets.
2. Hardened Authentication Resolution and Verification:
   - Resolves login controls from observed DOM snapshot metadata while respecting
     explicit user-configured overrides.
   - Evaluates multi-signal verification independently (selector, url, cookie, storage).
   - Detects signal contradictions and marks verification_status='conflicting'.
   - Distinguishes failed authentication ('invalid_credentials') from indeterminate
     authentication ('uncertain_authentication').
   - Fails closed on missing verification signals (never assumes authenticated).
3. Session Expiration Detection:
   - Detects mid-execution session expiration (redirect to login, expiration alerts,
     token invalidation).
   - Distinguishes intentional logout / login navigation from unexpected session expiration.
   - Prevents infinite retry loops and ensures deterministic failure diagnosis.
4. Minimal Evidence-Based DOM Context Flag Extraction:
   - Extracts dialog_open, banner_present, search_active, cart_non_empty.
"""
from __future__ import annotations

import inspect

import hashlib
import re
from typing import Any
from urllib.parse import urljoin, urlparse

from qa_agent.core.models import ApplicationState, Credentials


def canonical_state_url(url: str, base_url: str = "") -> str:
    """Normalize state URLs while preserving hash-based SPA routes (#/path)."""
    if not url:
        return ""
    url = url.strip()
    if "::auth=" in url:
        url = url.split("::auth=")[0]
    if base_url:
        base_url = base_url.strip()
        if "::auth=" in base_url:
            base_url = base_url.split("::auth=")[0]
    if base_url and (url.startswith("#") or url.startswith("/")):
        url = urljoin(base_url, url)

    parsed = urlparse(url)
    scheme = parsed.scheme.lower() if parsed.scheme else "http"
    netloc = parsed.netloc.lower()
    path = parsed.path or "/"

    # Normalize hash fragment for SPAs (e.g. #/login, #/search)
    fragment = parsed.fragment
    if fragment:
        if not fragment.startswith("/"):
            fragment = "/" + fragment
        if fragment.endswith("/") and len(fragment) > 2:
            fragment = fragment.rstrip("/")
        normalized_frag = f"#{fragment}"
    else:
        normalized_frag = ""

    if path.endswith("/") and len(path) > 1:
        path = path.rstrip("/")

    return f"{scheme}://{netloc}{path}{normalized_frag}"


class StateNodeId(str):
    """State-aware node identity string supporting exact state identity."""

    def rstrip(self, chars: str | None = None) -> StateNodeId:
        return StateNodeId(super().rstrip(chars))

    def strip(self, chars: str | None = None) -> StateNodeId:
        return StateNodeId(super().strip(chars))

    def lstrip(self, chars: str | None = None) -> StateNodeId:
        return StateNodeId(super().lstrip(chars))


class AmbiguousNodeLookupError(KeyError):
    """Raised when a legacy bare-URL lookup matches multiple distinct application states."""
    pass


VALID_AUTH_STATUSES = frozenset({"anonymous", "authenticated", "session_expired", "unknown"})


def format_node_id(
    url: str,
    auth_status: str = "unknown",
    state_fingerprint: str = "",
    base_url: str = "",
) -> str:
    """Compute canonical state-aware node identity."""
    norm_url = canonical_state_url(url, base_url)
    norm_auth = str(auth_status).strip().lower() if auth_status else "unknown"
    if norm_auth not in VALID_AUTH_STATUSES:
        norm_auth = "unknown"
    fp_part = f"::fp={state_fingerprint[:8]}" if state_fingerprint else ""
    return StateNodeId(f"{norm_url}::auth={norm_auth}{fp_part}")


def extract_node_url(node_or_id: str | Any) -> str:
    """Extract canonical URL from a state-aware ID or InteractionNode."""
    if not node_or_id:
        return ""
    if hasattr(node_or_id, "url") and getattr(node_or_id, "url", ""):
        raw = getattr(node_or_id, "url")
    elif hasattr(node_or_id, "id") and getattr(node_or_id, "id", ""):
        raw = getattr(node_or_id, "id")
    else:
        raw = str(node_or_id)
    if "::auth=" in raw:
        raw = raw.split("::auth=")[0]
    return canonical_state_url(raw)


def is_legacy_node_id(node_id: str) -> bool:
    """Check if node ID is a legacy bare URL rather than a state-aware ID."""
    return "::auth=" not in str(node_id)


class InteractionNodeDict(dict):
    """Mapping of interaction nodes supporting state IDs with unambiguous URL fallbacks.

    Allows multiple states for the same URL (e.g. anonymous and authenticated)
    to coexist without collapsing. Exact state-aware IDs perform exact dictionary
    lookups only. Legacy bare URL keys are resolved when unambiguous; if multiple
    states match, an explicit AmbiguousNodeLookupError is raised on __getitem__
    and None is returned on get().
    """

    def __getitem__(self, key: Any) -> Any:
        if super().__contains__(key):
            return super().__getitem__(key)
        if isinstance(key, str):
            if not is_legacy_node_id(key):
                # State-aware ID: exact lookup only, no fallback
                raise KeyError(key)
            norm = canonical_state_url(key)
            if super().__contains__(norm):
                return super().__getitem__(norm)
            matches = [
                n for n in self.values()
                if canonical_state_url(getattr(n, "url", "")) == norm
                or canonical_state_url(extract_node_url(getattr(n, "id", ""))) == norm
            ]
            if len(matches) == 1:
                return matches[0]
            elif len(matches) > 1:
                raise AmbiguousNodeLookupError(
                    f"Ambiguous node lookup for bare URL '{key}': found {len(matches)} matching states. "
                    f"Use exact state-aware ID, find_node(), or get_all_for_url()."
                )
        raise KeyError(key)

    def get(self, key: Any, default: Any = None) -> Any:
        try:
            return self[key]
        except KeyError:
            return default

    def __contains__(self, key: object) -> bool:
        if super().__contains__(key):
            return True
        if isinstance(key, str):
            if not is_legacy_node_id(key):
                # State-aware ID: exact membership only
                return False
            norm = canonical_state_url(key)
            if super().__contains__(norm):
                return True
            matches = [
                n for n in self.values()
                if canonical_state_url(getattr(n, "url", "")) == norm
                or canonical_state_url(extract_node_url(getattr(n, "id", ""))) == norm
            ]
            return len(matches) == 1
        return False

    def find_node(
        self,
        url: str,
        auth_status: str | None = None,
        state_fingerprint: str | None = None,
    ) -> Any | None:
        """Find a node matching URL and optional auth_status or fingerprint."""
        norm = canonical_state_url(url)
        candidates = [
            n for n in self.values()
            if canonical_state_url(getattr(n, "url", "")) == norm
            or canonical_state_url(extract_node_url(getattr(n, "id", ""))) == norm
        ]
        if not candidates:
            return None
        if auth_status:
            matching_auth = [n for n in candidates if getattr(n, "auth_status", "") == auth_status]
            if matching_auth:
                candidates = matching_auth
            else:
                return None
        if state_fingerprint:
            matching_fp = [
                n for n in candidates
                if getattr(n, "state_fingerprint", "").startswith(state_fingerprint[:8])
            ]
            if matching_fp:
                candidates = matching_fp
            else:
                return None
        return candidates[0]

    def get_all_for_url(self, url: str) -> list[Any]:
        """Return all nodes matching the canonical route regardless of state."""
        norm = canonical_state_url(url)
        return [
            n for n in self.values()
            if canonical_state_url(getattr(n, "url", "")) == norm
            or canonical_state_url(extract_node_url(getattr(n, "id", ""))) == norm
        ]


DEFAULT_USERNAME_SELECTOR = (
    'input[type="email"], input[name="username"], input[name="email"], '
    'input[autocomplete="username"]'
)
DEFAULT_PASSWORD_SELECTOR = 'input[type="password"]'
DEFAULT_SUBMIT_SELECTOR = 'button[type="submit"], input[type="submit"]'

AUTH_ERROR_SELECTORS = [
    ".error",
    "[role='alert']",
    ".mat-snack-bar-container",
    "mat-error",
    ".mat-simple-snack-bar-content",
    ".alert-danger",
    ".notification-error",
    ".error-message",
    "#error-message",
    ".toast-error",
    ".is-invalid",
    ".help-block-error",
]

AUTH_REJECTION_KEYWORDS = [
    "invalid",
    "incorrect",
    "failed",
    "unauthorized",
    "wrong",
    "error",
    "not found",
    "bad credentials",
    "rejected",
    "denied",
    "not recognized",
    "does not exist",
    "authentication failed",
    "cannot find user",
    "access denied",
    "forbidden",
]

SESSION_EXPIRATION_KEYWORDS = [
    "session expired",
    "session has expired",
    "session timed out",
    "jwt expired",
    "token expired",
    "please log in again",
    "401 unauthorized",
    "unauthorized access",
    "login required",
]

INVALID_CREDENTIALS_KEYWORDS = [
    "invalid email or password",
    "invalid credentials",
    "invalid",
    "incorrect",
    "wrong password",
    "user not found",
    "login error",
    "authentication failed",
    "bad credentials",
]

_GENERIC_AUTH_SELECTORS = frozenset({
    "body", "html", "div", "nav", "header", "footer", "main",
    "mat-toolbar", "mat-sidenav", "mat-sidenav-container", "mat-sidenav-content",
    "a", "button", "span", "section", "article", "aside", "form", "p",
    "ul", "li", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "label",
})


def is_generic_auth_selector(selector: str) -> bool:
    """Check if a selector is too generic to reliably prove authenticated state."""
    if not selector or not selector.strip():
        return True
    sel = selector.strip().lower()
    if sel in _GENERIC_AUTH_SELECTORS:
        return True
    if re.fullmatch(r"^[a-zA-Z0-9\-_]+$", sel) and sel in _GENERIC_AUTH_SELECTORS:
        return True
    parts = [p.strip() for p in re.split(r"[\s>+~]+", sel) if p.strip()]
    if parts and all(p in _GENERIC_AUTH_SELECTORS for p in parts):
        return True
    return False


def _is_valid_authenticated_url(auth_url: str, curr_url: str) -> tuple[bool, str]:
    """Validate whether current URL satisfies configured authenticated_url safely."""
    if not auth_url or not auth_url.strip():
        return False, "Empty authenticated_url configuration."
    if not curr_url or not curr_url.strip():
        return False, "Current page URL is empty."

    cleaned_auth = auth_url.strip()
    if cleaned_auth in {"/", "#/", "", "#", "*", "/*"}:
        return False, f"Configured authenticated_url '{auth_url}' is overly broad (cannot be root path or empty)."

    parsed_auth = urlparse(cleaned_auth)
    parsed_curr = urlparse(curr_url.strip())

    if parsed_auth.netloc and parsed_curr.netloc and parsed_auth.netloc.lower() != parsed_curr.netloc.lower():
        return False, f"Current domain '{parsed_curr.netloc}' does not match expected authenticated domain '{parsed_auth.netloc}'."

    auth_path = parsed_auth.path.rstrip("/")
    curr_path = parsed_curr.path.rstrip("/")
    auth_frag = parsed_auth.fragment.strip("/")
    curr_frag = parsed_curr.fragment.strip("/")

    if (not auth_path or auth_path == "") and not auth_frag:
        return False, f"Configured authenticated_url '{auth_url}' specifies only root domain without authenticated route path or SPA fragment."

    if auth_frag:
        if not curr_frag:
            return False, f"Current page has no SPA fragment; expected '#/{auth_frag}'."
        clean_af = auth_frag.lstrip("/")
        clean_cf = curr_frag.lstrip("/")
        if not (clean_cf == clean_af or clean_cf.startswith(clean_af + "/") or clean_cf.startswith(clean_af + "?")):
            return False, f"Current SPA fragment '#/{curr_frag}' does not match expected authenticated fragment '#/{auth_frag}'."

    if auth_path and auth_path != "":
        clean_ap = auth_path.lstrip("/")
        clean_cp = curr_path.lstrip("/")
        if not (clean_cp == clean_ap or clean_cp.startswith(clean_ap + "/") or clean_cp.startswith(clean_ap + "?")):
            return False, f"Current URL path '{curr_path}' does not match expected authenticated path '{auth_path}'."

    return True, ""


def compute_state_fingerprint(
    url: str,
    auth_status: str = "unknown",
    context_flags: list[str] | None = None,
    base_url: str = "",
) -> str:
    """Compute a deterministic, stable fingerprint representing an application state.
    
    Excludes dynamic prices, timestamps, random IDs, and secrets.
    """
    norm_url = canonical_state_url(url, base_url)
    norm_auth = str(auth_status).strip().lower()
    if norm_auth not in VALID_AUTH_STATUSES:
        norm_auth = "unknown"

    cleaned_flags: list[str] = []
    if context_flags:
        for f in context_flags:
            if not isinstance(f, str):
                continue
            f_clean = f.strip().lower()
            if not f_clean:
                continue
            # Exclude dynamic prices, numeric counters, timestamps, raw hashes
            if re.search(r"[\$€£¥]\s*\d+", f_clean) or re.search(r"\d+\.\d{2}\s*[\$€£¥]", f_clean):
                continue
            if re.search(r"\d{10,}", f_clean) or re.search(r"\d{4}-\d{2}-\d{2}", f_clean):
                continue
            if re.search(r"[0-9a-f]{24,}", f_clean):
                continue
            cleaned_flags.append(f_clean)

    unique_flags = sorted(set(cleaned_flags))
    raw = f"{norm_url}::auth={norm_auth}::flags={','.join(unique_flags)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def resolve_login_controls(
    elements: list[dict[str, Any]] | None = None,
    credentials: Credentials | Any | None = None,
) -> dict[str, str]:
    """Resolve login form control selectors (username, password, submit)."""
    custom_user = getattr(credentials, "username_selector", "") if credentials else ""
    custom_pass = getattr(credentials, "password_selector", "") if credentials else ""
    custom_submit = getattr(credentials, "submit_selector", "") if credentials else ""

    has_custom_user = bool(custom_user and custom_user.strip() != DEFAULT_USERNAME_SELECTOR.strip())
    has_custom_pass = bool(custom_pass and custom_pass.strip() != DEFAULT_PASSWORD_SELECTOR.strip())
    has_custom_submit = bool(custom_submit and custom_submit.strip() != DEFAULT_SUBMIT_SELECTOR.strip())

    resolved_user = custom_user if has_custom_user else ""
    resolved_pass = custom_pass if has_custom_pass else ""
    resolved_submit = custom_submit if has_custom_submit else ""

    els = elements or []

    for el in els:
        tag = (el.get("tag") or "").lower()
        el_id = (el.get("id") or "").lstrip("#")
        el_type = (el.get("type") or "").lower()
        name = (el.get("name") or "").lower()
        aria = (el.get("aria_label") or "").lower()
        text = (el.get("text") or "").lower()
        sel = el.get("selector") or ""

        # Resolve Password
        if not resolved_pass and tag == "input":
            if el_type == "password" or "password" in el_id or "password" in name:
                if el_id:
                    resolved_pass = f"#{el_id}"
                elif name:
                    resolved_pass = f"input[name='{name}']"
                elif sel:
                    resolved_pass = sel

        # Resolve Username / Email
        if not resolved_user and tag == "input":
            is_user_field = (
                el_type in ("email", "text")
                and any(k in name for k in ("email", "user", "login"))
                or any(k in el_id for k in ("email", "user", "login"))
                or any(k in aria for k in ("email", "username", "user"))
                or el_type == "email"
            )
            if is_user_field and el_type != "password" and "password" not in el_id and "password" not in name:
                if el_id:
                    resolved_user = f"#{el_id}"
                elif name:
                    resolved_user = f"input[name='{name}']"
                elif sel:
                    resolved_user = sel

        # Resolve Submit Button
        if not resolved_submit and tag in ("button", "input"):
            is_submit_btn = (
                el_type == "submit"
                or any(k in el_id for k in ("login", "submit", "signin", "log-in"))
                or any(k in text for k in ("log in", "login", "sign in", "signin"))
                or any(k in aria for k in ("log in", "login", "sign in"))
            )
            if is_submit_btn:
                if el_id:
                    resolved_submit = f"#{el_id}"
                elif sel:
                    resolved_submit = sel

    if not resolved_user:
        resolved_user = custom_user or DEFAULT_USERNAME_SELECTOR
    if not resolved_pass:
        resolved_pass = custom_pass or DEFAULT_PASSWORD_SELECTOR
    if not resolved_submit:
        resolved_submit = custom_submit or DEFAULT_SUBMIT_SELECTOR

    return {
        "username_selector": resolved_user,
        "password_selector": resolved_pass,
        "submit_selector": resolved_submit,
    }


def detect_session_expiration(
    page: Any,
    credentials: Credentials | Any | None = None,
    was_authenticated: bool = False,
    creds: Credentials | Any | None = None,
    current_action: Any | None = None,
    test_case: Any | None = None,
) -> tuple[bool, str]:
    """Detect whether an established authenticated session has expired mid-test.
    
    Returns (is_expired: bool, reason: str).
    Distinguishes intentional logout / navigation from unexpected session loss.
    """
    if not was_authenticated:
        return False, ""

    if credentials is None and creds is not None:
        credentials = creds

    # NOTE: Intentional termination is established strictly from current_action,
    # NEVER globally from test_case title, id, or category.
    if current_action:
        act_name = getattr(current_action, "action", "")
        sel = (getattr(current_action, "selector", "") or getattr(current_action, "value", "") or "").lower()
        desc = (getattr(current_action, "description", "") or "").lower()

        if act_name == "navigate" and any(k in sel or k in desc for k in ("/login", "/register", "/signup")):
            return False, "Intentional navigation to login/registration page"
        if act_name == "click" and any(k in sel or k in desc for k in ("logout", "signout", "sign out", "log out")):
            return False, "Intentional logout action triggered"

    # 1. Check if redirected to login page unexpectedly
    curr_url = ""
    try:
        raw_url = getattr(page, "url", "")
        if callable(raw_url):
            raw_url = raw_url()
        if isinstance(raw_url, str) and raw_url.strip():
            curr_url = raw_url.strip()
    except Exception:
        pass

    if curr_url:
        parsed = urlparse(curr_url)
        frag = parsed.fragment.lower()
        path = parsed.path.lower()
        if "/login" in frag or "/login" in path:
            return True, f"Session lost: unexpected redirect to login URL '{curr_url}'"

    # 2. Check for visible session expiration alerts / dialogs
    if hasattr(page, "locator"):
        for sel in AUTH_ERROR_SELECTORS:
            try:
                loc = page.locator(sel)
                vis = loc.first.is_visible(timeout=200)
                if vis is True:
                    raw_txt = loc.first.text_content(timeout=200)
                    if isinstance(raw_txt, str) and raw_txt.strip():
                        txt = raw_txt.strip().lower()
                        for kw in SESSION_EXPIRATION_KEYWORDS:
                            if kw in txt:
                                return True, f"Session expiration notice detected: '{txt[:100]}'"
            except Exception:
                pass

    # 3. Check if configured session storage or cookie vanished
    if credentials:
        token_key = getattr(credentials, "auth_token_key", "")
        if token_key and hasattr(page, "evaluate"):
            try:
                storage_val = page.evaluate("""(key) => {
                    try {
                        const ls = window.localStorage ? window.localStorage.getItem(key) : null;
                        const ss = window.sessionStorage ? window.sessionStorage.getItem(key) : null;
                        const val = ls || ss;
                        if (!val) return null;
                        const str = String(val).trim();
                        if (!str || str === 'null' || str === 'undefined' || str === '""') return null;
                        return str;
                    } catch (e) {
                        return null;
                    }
                }""", token_key)
                if storage_val is None:
                    return True, f"Session token '{token_key}' was evicted from Web Storage"
            except Exception:
                pass

    return False, ""


class AuthClassification(tuple):
    """Structured authentication classification result.
    
    Unpacks safely as a 4-tuple:
        (auth_status, evidence, confidence, failure_diagnosis)
    Provides rich attributes:
        .auth_status, .evidence, .confidence, .failure_diagnosis, .verification_status, .diagnosis
    """

    def __new__(
        cls,
        auth_status: Any,
        evidence: list[str] | None = None,
        confidence: float | None = None,
        failure_diagnosis: str = "",
        verification_status: str = "unverified",
    ):
        if isinstance(auth_status, tuple) and evidence is None:
            t = auth_status
            auth_status = str(t[0]) if len(t) > 0 else "unknown"
            evidence = list(t[1]) if len(t) > 1 and isinstance(t[1], (list, tuple)) else []
            confidence = float(t[2]) if len(t) > 2 else 0.0
            failure_diagnosis = str(t[3]) if len(t) > 3 else ""
            if len(t) > 4:
                verification_status = str(t[4])

        ev_list = list(evidence) if evidence is not None else []
        conf_float = float(confidence) if confidence is not None else 0.0

        obj = super().__new__(cls, (auth_status, ev_list, conf_float, failure_diagnosis))
        obj.auth_status = auth_status
        obj.evidence = ev_list
        obj.confidence = conf_float
        obj.failure_diagnosis = failure_diagnosis
        obj.verification_status = verification_status
        return obj

    def __reduce__(self):
        return (
            AuthClassification,
            (
                self.auth_status,
                self.evidence,
                self.confidence,
                self.failure_diagnosis,
                self.verification_status,
            ),
        )

    @property
    def diagnosis(self) -> str:
        return self.failure_diagnosis

    def __getitem__(self, idx: Any) -> Any:
        if idx == 4:
            return self.verification_status
        return super().__getitem__(idx)

    def as_5tuple(self) -> tuple[str, list[str], float, str, str]:
        return (
            self.auth_status,
            self.evidence,
            self.confidence,
            self.failure_diagnosis,
            self.verification_status,
        )


def classify_authentication_state(
    target: Any,
    current_url: str = "",
    credentials: Credentials | Any | None = None,
    context: Any | None = None,
    was_authenticated: bool = False,
    current_action: Any | None = None,
    test_case: Any | None = None,
) -> AuthClassification:
    """Classify application authentication status evaluating all configured signals independently.
    
    Returns:
        AuthClassification: (auth_status, evidence, confidence, failure_diagnosis)
        with .verification_status in {'verified', 'failed', 'conflicting', 'unverified'}
    """
    raw_pass = getattr(credentials, "password", "") if credentials else ""

    def _redact(text: str) -> str:
        res = str(text)
        if raw_pass and len(raw_pass) > 2 and raw_pass in res:
            res = res.replace(raw_pass, "[REDACTED]")
        return res

    # 1. Check session expiration first if test was previously authenticated
    if was_authenticated:
        is_expired, exp_reason = detect_session_expiration(
            target, credentials, was_authenticated=True,
            current_action=current_action, test_case=test_case
        )
        if is_expired:
            return AuthClassification(
                auth_status="session_expired",
                evidence=[_redact(exp_reason)],
                confidence=0.95,
                failure_diagnosis="session_expired",
                verification_status="failed",
            )

    # 2. Check for visible error banner indicating failed login attempt
    has_error_banner = False
    error_banner_text = ""
    if hasattr(target, "locator"):
        for sel in AUTH_ERROR_SELECTORS:
            try:
                loc = target.locator(sel)
                vis = loc.first.is_visible(timeout=300)
                if vis is True:
                    raw_txt = loc.first.text_content(timeout=300)
                    if isinstance(raw_txt, str) and raw_txt.strip():
                        txt = raw_txt.strip().lower()
                        if any(kw in txt for kw in INVALID_CREDENTIALS_KEYWORDS):
                            has_error_banner = True
                            error_banner_text = txt[:80]
                            break
            except Exception:
                pass

    # 3. Independent evaluation of all configured signals
    if credentials:
        auth_sel = getattr(credentials, "authenticated_selector", "")
        auth_url = getattr(credentials, "authenticated_url", "")
        session_cookie = getattr(credentials, "session_cookie_name", "")
        auth_token_key = getattr(credentials, "auth_token_key", "")

        evaluated_signals: list[dict[str, Any]] = []

        # Signal A: authenticated_selector
        if auth_sel:
            if is_generic_auth_selector(auth_sel):
                evaluated_signals.append({
                    "name": "selector",
                    "passed": False,
                    "is_generic": True,
                    "reason": f"Configured authenticated selector '{auth_sel}' is generic and cannot prove authentication",
                })
            elif hasattr(target, "locator"):
                try:
                    loc = target.locator(auth_sel)
                    vis = loc.first.is_visible(timeout=1000)
                    if vis is True:
                        evaluated_signals.append({
                            "name": "selector",
                            "passed": True,
                            "reason": f"Authenticated selector '{auth_sel}' is visible",
                        })
                    else:
                        evaluated_signals.append({
                            "name": "selector",
                            "passed": False,
                            "reason": f"Authenticated selector '{auth_sel}' not visible",
                        })
                except Exception as exc:
                    evaluated_signals.append({
                        "name": "selector",
                        "passed": False,
                        "reason": f"Selector check failed: {exc}",
                    })

        # Signal B: authenticated_url
        if auth_url:
            valid_route, r_err = _is_valid_authenticated_url(auth_url, current_url)
            if valid_route:
                evaluated_signals.append({
                    "name": "url",
                    "passed": True,
                    "reason": f"Authenticated route matched: {auth_url}",
                })
            else:
                evaluated_signals.append({
                    "name": "url",
                    "passed": False,
                    "reason": f"Route did not match: {r_err}",
                })

        # Signal C: session_cookie_name
        if session_cookie and context and hasattr(context, "cookies"):
            try:
                cookies = context.cookies()
                matching = [c for c in cookies if c.get("name") == session_cookie and c.get("value")]
                if matching:
                    evaluated_signals.append({
                        "name": "cookie",
                        "passed": True,
                        "reason": f"Session cookie '{session_cookie}' present",
                    })
                else:
                    evaluated_signals.append({
                        "name": "cookie",
                        "passed": False,
                        "reason": f"Session cookie '{session_cookie}' not found",
                    })
            except Exception as c_exc:
                evaluated_signals.append({
                    "name": "cookie",
                    "passed": False,
                    "reason": f"Cookie check error: {c_exc}",
                })

        # Signal D: auth_token_key
        if auth_token_key and hasattr(target, "evaluate"):
            try:
                storage_check = target.evaluate("""(key) => {
                    try {
                        const ls = window.localStorage ? window.localStorage.getItem(key) : null;
                        const ss = window.sessionStorage ? window.sessionStorage.getItem(key) : null;
                        const val = ls || ss;
                        if (!val) return false;
                        const str = String(val).trim();
                        return Boolean(str && str !== 'null' && str !== 'undefined' && str !== '""' && str !== '{}');
                    } catch (e) {
                        return false;
                    }
                }""", auth_token_key)
                if storage_check:
                    evaluated_signals.append({
                        "name": "storage",
                        "passed": True,
                        "reason": f"Web Storage token '{auth_token_key}' verified",
                    })
                else:
                    evaluated_signals.append({
                        "name": "storage",
                        "passed": False,
                        "reason": f"Web Storage token '{auth_token_key}' missing or empty",
                    })
            except Exception as st_exc:
                evaluated_signals.append({
                    "name": "storage",
                    "passed": False,
                    "reason": f"Token check error: {st_exc}",
                })

        # Process signal outcomes
        if evaluated_signals:
            passed = [s for s in evaluated_signals if s.get("passed") is True]
            failed = [s for s in evaluated_signals if s.get("passed") is False]

            # Contradiction Case 1: Positive evidence coexists with explicit error banner
            if has_error_banner and passed:
                banner_reason = f"Invalid credentials alert displayed: Login error banner displayed ({error_banner_text})"
                all_reasons = [banner_reason] + [_redact(s["reason"]) for s in passed] + [_redact(s["reason"]) for s in failed]
                return AuthClassification(
                    auth_status="unknown",
                    evidence=all_reasons,
                    confidence=0.3,
                    failure_diagnosis="uncertain_authentication",
                    verification_status="conflicting",
                )

            # Error Banner Case: Explicit failure without positive signals
            if has_error_banner and not passed:
                banner_reason = f"Invalid credentials alert displayed: Login error banner displayed ({error_banner_text})"
                reasons = [banner_reason] + [_redact(s["reason"]) for s in failed]
                return AuthClassification(
                    auth_status="anonymous",
                    evidence=reasons,
                    confidence=0.9,
                    failure_diagnosis="invalid_credentials",
                    verification_status="failed",
                )

            # Contradiction Case 2: Some signals passed, some failed
            if passed and failed:
                all_reasons = [_redact(s["reason"]) for s in passed] + [_redact(s["reason"]) for s in failed]
                return AuthClassification(
                    auth_status="unknown",
                    evidence=all_reasons,
                    confidence=0.4,
                    failure_diagnosis="uncertain_authentication",
                    verification_status="conflicting",
                )

            # All signals passed (and no error banner)
            if passed and not failed:
                reasons = [_redact(s["reason"]) for s in passed]
                conf = min(0.85 + 0.05 * len(passed), 0.99)
                return AuthClassification(
                    auth_status="authenticated",
                    evidence=reasons,
                    confidence=conf,
                    failure_diagnosis="",
                    verification_status="verified",
                )

            # All signals failed (and no error banner)
            if failed and not passed:
                reasons = [_redact(s["reason"]) for s in failed]
                # If only generic selector was provided
                if all(s.get("is_generic") for s in failed):
                    return AuthClassification(
                        auth_status="unknown",
                        evidence=reasons,
                        confidence=0.2,
                        failure_diagnosis="uncertain_authentication",
                        verification_status="unverified",
                    )
                return AuthClassification(
                    auth_status="unknown",
                    evidence=reasons,
                    confidence=0.5,
                    failure_diagnosis="uncertain_authentication",
                    verification_status="failed",
                )

        # If credentials provided with error banner visible even without other signals
        if has_error_banner:
            return AuthClassification(
                auth_status="anonymous",
                evidence=[f"Invalid credentials alert displayed: Login error banner displayed ({error_banner_text})"],
                confidence=0.9,
                failure_diagnosis="invalid_credentials",
                verification_status="failed",
            )

        # Credentials provided but no verification signal configured -> fail closed
        if getattr(credentials, "username", "") and getattr(credentials, "password", ""):
            return AuthClassification(
                auth_status="unknown",
                evidence=["No verification signals configured on credentials"],
                confidence=0.2,
                failure_diagnosis="uncertain_authentication",
                verification_status="unverified",
            )

    # If error banner visible in general
    if has_error_banner:
        return AuthClassification(
            auth_status="anonymous",
            evidence=[f"Invalid credentials alert displayed: Login error banner displayed ({error_banner_text})"],
            confidence=0.9,
            failure_diagnosis="invalid_credentials",
            verification_status="failed",
        )

    # Default anonymous state
    return AuthClassification(
        auth_status="anonymous",
        evidence=["Anonymous state; no credentials asserted"],
        confidence=0.8,
        failure_diagnosis="",
        verification_status="unverified",
    )


def extract_dom_context_flags(page_or_dom: Any) -> list[str]:
    """Extract minimal evidence-based DOM context flags.
    
    Flags:
    - 'dialog_open': modal or dialog container is visible
    - 'banner_present': cookie consent or notification banner is present
    - 'search_active': search input is focused or populated
    - 'cart_non_empty': shopping cart or badge contains >0 items
    """
    flags: set[str] = set()

    # 1. From dict (e.g. DOM snapshot or eval output)
    if isinstance(page_or_dom, dict):
        raw_flags = page_or_dom.get("contextFlags") or page_or_dom.get("context_flags")
        if isinstance(raw_flags, (list, set, tuple)):
            for f in raw_flags:
                if isinstance(f, str) and f.strip():
                    flags.add(f.strip().lower())

        for el in page_or_dom.get("interactive_elements") or page_or_dom.get("interactiveElements") or []:
            tag = (el.get("tag") or "").lower()
            role = (el.get("role") or "").lower()
            if role == "dialog" or tag == "mat-dialog-container":
                flags.add("dialog_open")

    # 2. From HTML string
    elif isinstance(page_or_dom, str):
        html_str = page_or_dom.lower()
        if re.search(r"<(?:mat-dialog-container|dialog\s+open)|role=[\"']dialog[\"']|class=[\"'][^\"']*(?:mat-dialog-container|modal[\s_-]show)", html_str):
            flags.add("dialog_open")
        if re.search(r"class=[\"'][^\"']*(?:cc-window|cookie-banner|mat-snack-bar-container)", html_str):
            flags.add("banner_present")
        if re.search(r"<(?:input|mat-search-bar)[^>]*(?:searchquery|type=[\"']search[\"']|placeholder=[\"'][^\"']*search)[^>]*value=[\"'][^\"']+", html_str):
            flags.add("search_active")
        if re.search(r"class=[\"'][^\"']*(?:warn-notification|cart-counter|mat-badge)[^\"']*[\"'][^>]*>\s*[1-9]\d*", html_str):
            flags.add("cart_non_empty")

    # 3. From Playwright Page object
    elif hasattr(page_or_dom, "evaluate"):
        if inspect.iscoroutinefunction(page_or_dom.evaluate):
            # Asynchronous evaluate method passed to synchronous extractor;
            # fall back to context_flags attribute if available to avoid unawaited coroutines
            if hasattr(page_or_dom, "context_flags"):
                for f in getattr(page_or_dom, "context_flags", []) or []:
                    if isinstance(f, str) and f.strip():
                        flags.add(f.strip().lower())
        else:
            try:
                eval_res = page_or_dom.evaluate("""() => {
                    const f = [];
                    try {
                        if (document.querySelector('mat-dialog-container, .mat-dialog-container, [role="dialog"], dialog[open], .modal.show, .modal-open')) {
                            f.push('dialog_open');
                        }
                        if (document.querySelector('.cc-window, .cookie-banner, .mat-snack-bar-container, [aria-label*="cookie" i]')) {
                            f.push('banner_present');
                        }
                        const searchEl = document.querySelector('input[type="search"], #searchQuery, mat-search-bar, input[placeholder*="search" i]');
                        if (searchEl && (searchEl.value || document.activeElement === searchEl)) {
                            f.push('search_active');
                        }
                        const cartBadge = document.querySelector('.warn-notification, [aria-label*="cart" i] .badge, .cart-counter, mat-badge');
                        if (cartBadge && cartBadge.innerText && cartBadge.innerText.trim() !== '0') {
                            f.push('cart_non_empty');
                        }
                    } catch(e) {}
                    return f;
                }""")
                if inspect.iscoroutine(eval_res):
                    eval_res.close()
                elif isinstance(eval_res, (list, tuple)):
                    for ef in eval_res:
                        if isinstance(ef, str) and ef.strip():
                            flags.add(ef.strip().lower())
            except Exception:
                pass

    # 4. From PageSnapshot dataclass
    elif hasattr(page_or_dom, "context_flags"):
        for f in getattr(page_or_dom, "context_flags", []) or []:
            if isinstance(f, str) and f.strip():
                flags.add(f.strip().lower())

    return sorted(flags)

async def async_extract_dom_context_flags(page_or_dom: Any) -> list[str]:
    """Asynchronously extract evidence-based DOM context flags from an async Playwright page or DOM object."""
    flags: set[str] = set()

    if isinstance(page_or_dom, dict):
        return extract_dom_context_flags(page_or_dom)
    elif isinstance(page_or_dom, str):
        return extract_dom_context_flags(page_or_dom)
    elif hasattr(page_or_dom, "evaluate"):
        try:
            js_script = """() => {
                const f = [];
                try {
                    if (document.querySelector('mat-dialog-container, .mat-dialog-container, [role="dialog"], dialog[open], .modal.show, .modal-open')) {
                        f.push('dialog_open');
                    }
                    if (document.querySelector('.cc-window, .cookie-banner, .mat-snack-bar-container, [aria-label*="cookie" i]')) {
                        f.push('banner_present');
                    }
                    const searchEl = document.querySelector('input[type="search"], #searchQuery, mat-search-bar, input[placeholder*="search" i]');
                    if (searchEl && (searchEl.value || document.activeElement === searchEl)) {
                        f.push('search_active');
                    }
                    const cartBadge = document.querySelector('.warn-notification, [aria-label*="cart" i] .badge, .cart-counter, mat-badge');
                    if (cartBadge && cartBadge.innerText && cartBadge.innerText.trim() !== '0') {
                        f.push('cart_non_empty');
                    }
                } catch(e) {}
                return f;
            }"""
            if inspect.iscoroutinefunction(page_or_dom.evaluate):
                eval_flags = await page_or_dom.evaluate(js_script)
            else:
                eval_flags = page_or_dom.evaluate(js_script)
                if inspect.iscoroutine(eval_flags):
                    eval_flags = await eval_flags
            if isinstance(eval_flags, (list, tuple)):
                for ef in eval_flags:
                    if isinstance(ef, str) and ef.strip():
                        flags.add(ef.strip().lower())
        except Exception:
            pass
    elif hasattr(page_or_dom, "context_flags"):
        for f in getattr(page_or_dom, "context_flags", []) or []:
            if isinstance(f, str) and f.strip():
                flags.add(f.strip().lower())

    return sorted(flags)


def evaluate_application_state(
    url: str,
    auth_status: str = "unknown",
    context_flags: list[str] | None = None,
    evidence: list[str] | None = None,
    confidence: float = 0.0,
    verification_status: str = "unverified",
    base_url: str = "",
) -> ApplicationState:
    """Construct an ApplicationState instance with computed deterministic fingerprint."""
    norm_url = canonical_state_url(url, base_url)
    fingerprint = compute_state_fingerprint(norm_url, auth_status, context_flags, base_url)
    return ApplicationState(
        url=norm_url,
        auth_status=auth_status if auth_status in VALID_AUTH_STATUSES else "unknown",
        context_flags=list(context_flags or []),
        state_fingerprint=fingerprint,
        evidence=list(evidence or []),
        confidence=confidence,
        verification_status=verification_status,
    )
