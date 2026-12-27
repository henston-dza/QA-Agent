"""State-Aware Transition Verification (Phase 7.2).

Determines whether browser actions produce their expected application-state changes.
Distinguishes:
1. Action execution success.
2. Expected state transition success.
3. Postcondition verification success.
4. Unexpected state transition.
5. No observable state change.
6. Inconclusive transition due to insufficient evidence.

A successful Playwright click or fill operation NEVER automatically implies
that the intended application transition succeeded.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import re
import time
from typing import Any
from urllib.parse import urlparse

from qa_agent.core.models import (
    Credentials,
    FunctionalAction,
    StepResult,
    TransitionVerificationResult,
)
from qa_agent.logic.safety import same_origin
from qa_agent.logic.state_intelligence import (
    AUTH_ERROR_SELECTORS,
    AUTH_REJECTION_KEYWORDS,
    canonical_state_url,
    classify_authentication_state,
    compute_state_fingerprint,
    detect_session_expiration,
    extract_dom_context_flags,
    extract_node_url,
    format_node_id,
)


class TransitionStatus:
    """Standardized transition verification statuses."""
    VERIFIED = "verified"
    FAILED = "failed"
    BLOCKED = "blocked"
    INCONCLUSIVE = "inconclusive"
    UNEXPECTED_TRANSITION = "unexpected_transition"
    UNTESTED = "untested"


class TransitionVerifier:
    """Evaluates whether an executed browser action produced expected state changes."""

    def __init__(self, base_url: str = "", default_timeout_ms: int = 3000):
        self.base_url = base_url
        self.default_timeout_ms = default_timeout_ms

    def capture_state(
        self,
        page: Any,
        credentials: Credentials | None = None,
        was_authenticated: bool = False,
        context: Any = None,
        base_url: str = "",
        current_action: FunctionalAction | None = None,
    ) -> dict[str, Any]:
        """Capture the current application state (URL, auth, flags, fingerprint, node_id)."""
        b_url = base_url or self.base_url
        raw_url = getattr(page, "url", "") if hasattr(page, "url") else (page.get("url", "") if isinstance(page, dict) else "")
        curr_url = canonical_state_url(raw_url or b_url, b_url)

        # Context flags
        flags = extract_dom_context_flags(page)

        # Authentication classification
        auth_class = classify_authentication_state(
            target=page,
            current_url=curr_url,
            credentials=credentials,
            context=context,
            was_authenticated=was_authenticated,
            current_action=current_action,
        )
        auth_status = auth_class.auth_status

        fp = compute_state_fingerprint(curr_url, auth_status, flags, b_url)
        node_id = format_node_id(curr_url, auth_status, fp, b_url)

        # Baseline rejection evidence on page
        rejection_indicators = self.extract_rejection_indicators(page)

        return {
            "url": curr_url,
            "raw_url": raw_url,
            "auth_status": auth_status,
            "auth_classification": auth_class,
            "context_flags": list(flags),
            "state_fingerprint": fp,
            "node_id": node_id,
            "rejection_indicators": rejection_indicators,
        }

    def verify_transition(
        self,
        source_state: dict[str, Any] | str,
        action: FunctionalAction,
        page: Any,
        step_result: StepResult | None = None,
        expected_target_url: str = "",
        expected_postconditions: list[str] | dict[str, Any] | None = None,
        credentials: Credentials | None = None,
        was_authenticated: bool = False,
        context: Any = None,
        base_url: str = "",
        candidate_target_nodes: list[str] | None = None,
    ) -> TransitionVerificationResult:
        """Verify whether an executed action produced its expected application-state transition."""
        b_url = base_url or self.base_url
        raw_pass = getattr(credentials, "password", "") if credentials else ""

        def _redact(text: str) -> str:
            res = str(text)
            if raw_pass and len(raw_pass) > 2 and raw_pass in res:
                res = res.replace(raw_pass, "[REDACTED]")
            return res

        # 1. Normalize source state
        if isinstance(source_state, dict):
            src_node_id = source_state.get("node_id", "")
            src_url = source_state.get("url", "")
            src_auth = source_state.get("auth_status", "unknown")
            src_flags = source_state.get("context_flags", [])
            src_fp = source_state.get("state_fingerprint", "")
        else:
            src_node_id = str(source_state)
            src_url = extract_node_url(src_node_id)
            src_auth = "unknown"
            if "::auth=" in src_node_id:
                src_auth = src_node_id.split("::auth=")[1].split("::")[0]
            src_flags = []
            src_fp = ""

        act_type = getattr(action, "action", "")
        act_sel = getattr(action, "selector", "") or getattr(action, "value", "") or ""
        safe_sel = _redact(act_sel)

        evidence: list[str] = []
        observed_postconditions: list[str] = []
        parsed_expected = self._parse_expected_postconditions(
            action=action,
            expected_target_url=expected_target_url,
            explicit_postconditions=expected_postconditions,
            base_url=b_url,
        )

        # 2. Check for action-level blockage
        if step_result and getattr(step_result, "status", "") == "blocked":
            blocked_reason = step_result.actual_state or "Action was blocked by safety policy"
            return TransitionVerificationResult(
                source_state=src_node_id,
                action_type=act_type,
                action_selector=safe_sel,
                target_state="",
                status=TransitionStatus.BLOCKED,
                confidence=0.0,
                expected_postconditions=parsed_expected,
                observed_postconditions=[],
                evidence=[_redact(blocked_reason)],
                reason=_redact(blocked_reason),
            )

        # 3. Check for action-level execution failure/error
        if step_result and getattr(step_result, "status", "") in ("failed", "error"):
            fail_reason = step_result.actual_state or "Action execution failed"
            return TransitionVerificationResult(
                source_state=src_node_id,
                action_type=act_type,
                action_selector=safe_sel,
                target_state="",
                status=TransitionStatus.FAILED,
                confidence=0.0,
                expected_postconditions=parsed_expected,
                observed_postconditions=[],
                evidence=[_redact(fail_reason)],
                reason=_redact(fail_reason),
            )

        # 4. Check for unexpected mid-action session expiration
        if was_authenticated:
            is_expired, exp_reason = detect_session_expiration(
                page,
                credentials=credentials,
                was_authenticated=True,
                current_action=action,
            )
            if is_expired:
                # Unexpected session loss during action execution
                return TransitionVerificationResult(
                    source_state=src_node_id,
                    action_type=act_type,
                    action_selector=safe_sel,
                    target_state=format_node_id(canonical_state_url(getattr(page, "url", ""), b_url), "session_expired", base_url=b_url),
                    status=TransitionStatus.FAILED,
                    confidence=0.95,
                    expected_postconditions=parsed_expected,
                    observed_postconditions=["session_expired"],
                    evidence=[f"Session lost during action: {_redact(exp_reason)}"],
                    reason=f"Session expired unexpectedly: {_redact(exp_reason)}",
                )

        # 5. Capture post-action application state
        post_state = self.capture_state(
            page,
            credentials=credentials,
            was_authenticated=was_authenticated,
            context=context,
            base_url=b_url,
            current_action=action,
        )
        post_url = post_state["url"]
        post_auth = post_state["auth_status"]
        post_flags = post_state["context_flags"]
        post_fp = post_state["state_fingerprint"]
        post_node_id = post_state["node_id"]
        auth_class = post_state["auth_classification"]

        evidence.append(f"Source state: {src_node_id}")
        evidence.append(f"Resulting state: {post_node_id}")

        # Check for conflicting authentication evidence
        if auth_class.verification_status == "conflicting":
            evidence.extend(auth_class.evidence)
            return TransitionVerificationResult(
                source_state=src_node_id,
                action_type=act_type,
                action_selector=safe_sel,
                target_state=post_node_id,
                status=TransitionStatus.INCONCLUSIVE,
                confidence=0.25,
                expected_postconditions=parsed_expected,
                observed_postconditions=observed_postconditions,
                evidence=evidence,
                reason="Conflicting authentication signals observed (positive token coexists with on-screen error banner)",
            )

        # 6. Evaluate Ambiguous Target States
        if candidate_target_nodes and len(candidate_target_nodes) > 1:
            # Check if candidates cannot be disambiguated
            matching_for_url = [n for n in candidate_target_nodes if extract_node_url(n) == post_url]
            if len(matching_for_url) > 1:
                # Check if post_auth can disambiguate
                exact_auth_match = [n for n in matching_for_url if f"::auth={post_auth}" in n]
                if len(exact_auth_match) != 1:
                    evidence.append(f"Ambiguous target state: {len(matching_for_url)} candidate states match URL '{post_url}'")
                    return TransitionVerificationResult(
                        source_state=src_node_id,
                        action_type=act_type,
                        action_selector=safe_sel,
                        target_state=post_node_id,
                        status=TransitionStatus.INCONCLUSIVE,
                        confidence=0.3,
                        expected_postconditions=parsed_expected,
                        observed_postconditions=observed_postconditions,
                        evidence=evidence,
                        reason=f"Ambiguous target state: multiple candidate states match URL '{post_url}' without distinguishing evidence",
                    )

        # 7. Evaluate Explicit Postconditions
        all_postconditions_met = True
        postcondition_failure_reason = ""

        # Route/URL evaluation
        exp_url = self._extract_expected_url(action, expected_target_url, parsed_expected, b_url)
        if exp_url:
            canonical_exp = canonical_state_url(exp_url, b_url)
            if post_url == canonical_exp:
                observed_postconditions.append(f"url:{canonical_exp}")
                evidence.append(f"Target URL matched expected: {canonical_exp}")
            else:
                all_postconditions_met = False
                postcondition_failure_reason = f"Expected URL '{canonical_exp}' but landed on '{post_url}'"
                evidence.append(postcondition_failure_reason)

                # Check if it was an unexpected redirect (e.g. redirected to login or error)
                if any(err_path in post_url.lower() for err_path in ("/login", "/error", "/404", "/unauthorized")):
                    return TransitionVerificationResult(
                        source_state=src_node_id,
                        action_type=act_type,
                        action_selector=safe_sel,
                        target_state=post_node_id,
                        status=TransitionStatus.UNEXPECTED_TRANSITION,
                        confidence=0.85,
                        expected_postconditions=parsed_expected,
                        observed_postconditions=observed_postconditions,
                        evidence=evidence,
                        reason=f"Unexpected redirection to '{post_url}' during transition",
                    )

        # DOM Postconditions (elements visible/hidden, text visible/not visible)
        for cond in parsed_expected:
            if cond.startswith("element_visible:"):
                sel = cond.split(":", 1)[1].strip()
                vis = self._check_element_visible(page, sel)
                if vis:
                    observed_postconditions.append(cond)
                    evidence.append(f"Expected element '{sel}' became visible")
                else:
                    all_postconditions_met = False
                    postcondition_failure_reason = f"Expected element '{sel}' was not visible"
                    evidence.append(postcondition_failure_reason)

            elif cond.startswith("element_hidden:") or cond.startswith("element_disappeared:"):
                sel = cond.split(":", 1)[1].strip()
                hidden = self._check_element_hidden(page, sel)
                if hidden:
                    observed_postconditions.append(cond)
                    evidence.append(f"Expected element '{sel}' disappeared/hidden")
                else:
                    all_postconditions_met = False
                    postcondition_failure_reason = f"Expected element '{sel}' remained visible"
                    evidence.append(postcondition_failure_reason)

            elif cond.startswith("text_visible:"):
                txt = cond.split(":", 1)[1].strip()
                found = self._check_text_visible(page, txt)
                if found:
                    observed_postconditions.append(cond)
                    evidence.append(f"Expected text '{txt[:40]}' became visible")
                else:
                    all_postconditions_met = False
                    postcondition_failure_reason = f"Expected text '{txt[:40]}' was not visible"
                    evidence.append(postcondition_failure_reason)

            elif cond.startswith("auth_status:"):
                req_auth = cond.split(":", 1)[1].strip().lower()
                if post_auth == req_auth:
                    observed_postconditions.append(cond)
                    evidence.append(f"Authentication status matched expected '{req_auth}'")
                else:
                    all_postconditions_met = False
                    postcondition_failure_reason = f"Expected auth_status '{req_auth}' but observed '{post_auth}'"
                    evidence.append(postcondition_failure_reason)

            elif cond in ("login_rejected", "auth_rejected", "rejection_observed"):
                # Finding 1 (Phase 7.2.4): Rejection requires fresh evidence and anonymous auth state without contradictory signals
                pre_indicators = source_state.get("rejection_indicators", []) if isinstance(source_state, dict) else []
                if post_auth != "anonymous":
                    all_postconditions_met = False
                    postcondition_failure_reason = f"Login rejection requires anonymous state, but observed '{post_auth}'"
                    evidence.append(postcondition_failure_reason)
                elif auth_class.verification_status == "conflicting":
                    all_postconditions_met = False
                    postcondition_failure_reason = "Conflicting authentication signals observed during login rejection"
                    evidence.append(postcondition_failure_reason)
                else:
                    rejection_detected, rej_reason = self._check_login_rejection(page, pre_indicators)
                    if rejection_detected:
                        observed_postconditions.append(cond)
                        evidence.append(f"Login rejection verified: {rej_reason}")
                    else:
                        all_postconditions_met = False
                        postcondition_failure_reason = rej_reason
                        evidence.append(postcondition_failure_reason)

            elif cond in ("dialog_open", "dialog_closed", "banner_present", "banner_closed", "cart_non_empty", "cart_empty", "search_active"):
                is_met = self._check_context_flag_condition(cond, post_flags)
                if is_met:
                    observed_postconditions.append(cond)
                    evidence.append(f"Context condition '{cond}' satisfied")
                else:
                    all_postconditions_met = False
                    postcondition_failure_reason = f"Context condition '{cond}' not satisfied"
                    evidence.append(postcondition_failure_reason)

        if not all_postconditions_met:
            return TransitionVerificationResult(
                source_state=src_node_id,
                action_type=act_type,
                action_selector=safe_sel,
                target_state=post_node_id,
                status=TransitionStatus.FAILED,
                confidence=0.85,
                expected_postconditions=parsed_expected,
                observed_postconditions=observed_postconditions,
                evidence=evidence,
                reason=postcondition_failure_reason,
            )

        # 8. Detect "No Observable State Change" vs Verified Transition
        url_changed = (src_url != post_url) if (src_url and post_url) else False
        flags_changed = set(src_flags) != set(post_flags)
        auth_changed = (src_auth != post_auth) and (src_auth != "unknown")

        if auth_changed and auth_class.verification_status != "conflicting":
            evidence.append(f"Observable application state delta: auth changed ({src_auth} -> {post_auth})")
            return TransitionVerificationResult(
                source_state=src_node_id,
                action_type=act_type,
                action_selector=safe_sel,
                target_state=post_node_id,
                status=TransitionStatus.VERIFIED,
                confidence=0.90 if observed_postconditions else 0.85,
                expected_postconditions=parsed_expected,
                observed_postconditions=observed_postconditions,
                evidence=evidence,
                reason=f"Application state delta observed: auth changed ({src_auth} -> {post_auth})",
            )

        # Finding 1: URL changes must not automatically prove intended navigation
        # Check if destination was explicitly expected or reliably action-derived
        action_derived_target = self._extract_action_derived_target(action, b_url, page, source_state)
        has_expected_destination = bool(exp_url or action_derived_target)

        if url_changed:
            if has_expected_destination:
                # Check if it was an unexpected redirect (e.g. redirected to error or 404)
                if any(err_path in post_url.lower() for err_path in ("/error", "/404", "/500")):
                    evidence.append(f"Unexpected redirection to error route: {src_url} -> {post_url}")
                    return TransitionVerificationResult(
                        source_state=src_node_id,
                        action_type=act_type,
                        action_selector=safe_sel,
                        target_state=post_node_id,
                        status=TransitionStatus.UNEXPECTED_TRANSITION,
                        confidence=0.85,
                        expected_postconditions=parsed_expected,
                        observed_postconditions=observed_postconditions,
                        evidence=evidence,
                        reason=f"Unexpected redirection to error route '{post_url}'",
                    )
                evidence.append(f"URL transition observed: {src_url} -> {post_url}")
                return TransitionVerificationResult(
                    source_state=src_node_id,
                    action_type=act_type,
                    action_selector=safe_sel,
                    target_state=post_node_id,
                    status=TransitionStatus.VERIFIED,
                    confidence=0.95 if observed_postconditions else 0.85,
                    expected_postconditions=parsed_expected,
                    observed_postconditions=observed_postconditions,
                    evidence=evidence,
                    reason="Route transition verified with positive execution evidence",
                )
            else:
                # Unexplained URL change: no explicit expected destination and no reliable action-derived destination
                # Check for unexpected error redirect
                if any(err_path in post_url.lower() for err_path in ("/error", "/404", "/500", "/unauthorized")):
                    evidence.append(f"Unexpected redirection to '{post_url}' without planned destination")
                    return TransitionVerificationResult(
                        source_state=src_node_id,
                        action_type=act_type,
                        action_selector=safe_sel,
                        target_state=post_node_id,
                        status=TransitionStatus.UNEXPECTED_TRANSITION,
                        confidence=0.85,
                        expected_postconditions=parsed_expected,
                        observed_postconditions=observed_postconditions,
                        evidence=evidence,
                        reason=f"Unexpected redirection to '{post_url}' during transition",
                    )
                evidence.append(f"Unexplained URL change observed: {src_url} -> {post_url} without expected route or action-derived target")
                return TransitionVerificationResult(
                    source_state=src_node_id,
                    action_type=act_type,
                    action_selector=safe_sel,
                    target_state=post_node_id,
                    status=TransitionStatus.INCONCLUSIVE,
                    confidence=0.40,
                    expected_postconditions=parsed_expected,
                    observed_postconditions=observed_postconditions,
                    evidence=evidence,
                    reason=f"Unexplained URL transition ({src_url} -> {post_url}) without explicit or action-derived destination target",
                )

        if observed_postconditions:
            evidence.append(f"Same-URL state change verified via observed postconditions: {observed_postconditions}")
            return TransitionVerificationResult(
                source_state=src_node_id,
                action_type=act_type,
                action_selector=safe_sel,
                target_state=post_node_id,
                status=TransitionStatus.VERIFIED,
                confidence=0.90,
                expected_postconditions=parsed_expected,
                observed_postconditions=observed_postconditions,
                evidence=evidence,
                reason="Expected postconditions verified on resulting application state",
            )

        # Check if action intent matches the context flag changes
        action_desc = (getattr(action, "description", "") or "").lower()
        action_val = (getattr(action, "value", "") or "").lower()
        sel_lower = safe_sel.lower()

        # Intent associations for context flags
        dialog_intent = any(w in sel_lower or w in action_desc or w in action_val for w in ("dialog", "modal", "popup", "close", "dismiss", "overlay"))
        banner_intent = any(w in sel_lower or w in action_desc or w in action_val for w in ("banner", "cookie", "notice", "toast", "snack", "dismiss", "close"))
        search_intent = any(w in sel_lower or w in action_desc or w in action_val for w in ("search", "find", "query")) or act_type in ("search", "submit")
        cart_intent = any(w in sel_lower or w in action_desc or w in action_val for w in ("basket", "cart", "checkout", "buy", "purchase", "add-to-basket", "add-to-cart"))

        flags_related = False
        if flags_changed:
            flag_deltas = set(src_flags).symmetric_difference(set(post_flags))
            if any("dialog" in f for f in flag_deltas) and dialog_intent:
                flags_related = True
            elif any("banner" in f for f in flag_deltas) and banner_intent:
                flags_related = True
            elif any("search" in f for f in flag_deltas) and search_intent:
                flags_related = True
            elif any("cart" in f for f in flag_deltas) and cart_intent:
                flags_related = True

        if auth_changed and auth_class.verification_status != "conflicting":
            evidence.append(f"Observable application state delta: auth changed ({src_auth} -> {post_auth})")
            return TransitionVerificationResult(
                source_state=src_node_id,
                action_type=act_type,
                action_selector=safe_sel,
                target_state=post_node_id,
                status=TransitionStatus.VERIFIED,
                confidence=0.85,
                expected_postconditions=parsed_expected,
                observed_postconditions=observed_postconditions,
                evidence=evidence,
                reason=f"Application state delta observed: auth changed ({src_auth} -> {post_auth})",
            )

        if flags_changed:
            delta_desc = [f"context flags changed ({src_flags} -> {post_flags})"]
            if flags_related:
                evidence.append(f"Intended application context state change observed: {', '.join(delta_desc)}")
                return TransitionVerificationResult(
                    source_state=src_node_id,
                    action_type=act_type,
                    action_selector=safe_sel,
                    target_state=post_node_id,
                    status=TransitionStatus.VERIFIED,
                    confidence=0.80,
                    expected_postconditions=parsed_expected,
                    observed_postconditions=observed_postconditions,
                    evidence=evidence,
                    reason=f"Application state delta observed: {', '.join(delta_desc)}",
                )
            else:
                evidence.append(f"Context mutation observed without verified intent or explicit postcondition: {', '.join(delta_desc)}")
                return TransitionVerificationResult(
                    source_state=src_node_id,
                    action_type=act_type,
                    action_selector=safe_sel,
                    target_state=post_node_id,
                    status=TransitionStatus.INCONCLUSIVE,
                    confidence=0.35,
                    expected_postconditions=parsed_expected,
                    observed_postconditions=observed_postconditions,
                    evidence=evidence,
                    reason=f"Unrelated context mutation observed ({', '.join(delta_desc)}) without matching action intent or asserted postconditions",
                )

        # No URL change, no postconditions given, no flags changed, no auth changed
        # Action execution succeeded, but produced NO observable state change
        evidence.append("No observable application state delta (URL, DOM context flags, and authentication status remained identical)")
        return TransitionVerificationResult(
            source_state=src_node_id,
            action_type=act_type,
            action_selector=safe_sel,
            target_state=post_node_id,
            status=TransitionStatus.INCONCLUSIVE,
            confidence=0.20,
            expected_postconditions=parsed_expected,
            observed_postconditions=[],
            evidence=evidence,
            reason="Action executed successfully but produced no observable application-state change or asserted postcondition",
        )

    # -----------------------------------------------------------------------
    # Helper Inspection & Readiness Methods
    # -----------------------------------------------------------------------

    def _parse_expected_postconditions(
        self,
        action: FunctionalAction,
        expected_target_url: str = "",
        explicit_postconditions: list[str] | dict[str, Any] | None = None,
        base_url: str = "",
    ) -> list[str]:
        """Normalize all explicit and inferred expected postconditions."""
        expected: list[str] = []

        if explicit_postconditions:
            if isinstance(explicit_postconditions, dict):
                for k, v in explicit_postconditions.items():
                    if k in ("element_visible", "element_present", "visible") and v:
                        expected.append(f"element_visible:{v}")
                    elif k in ("element_hidden", "hidden", "element_disappeared") and v:
                        expected.append(f"element_hidden:{v}")
                    elif k in ("text_visible", "text") and v:
                        expected.append(f"text_visible:{v}")
                    elif k in ("url", "expected_url") and v:
                        expected.append(f"url:{canonical_state_url(v, base_url)}")
                    elif k in ("auth_status", "auth") and v:
                        expected.append(f"auth_status:{v}")
                    elif v is True and k in ("dialog_open", "dialog_closed", "banner_present", "banner_closed", "cart_non_empty", "cart_empty", "search_active"):
                        expected.append(k)
            elif isinstance(explicit_postconditions, (list, tuple, set)):
                for item in explicit_postconditions:
                    if isinstance(item, str) and item.strip():
                        expected.append(item.strip())
                    elif isinstance(item, dict):
                        ctype = item.get("condition_type", "")
                        tgt = item.get("target", "")
                        exp = item.get("expected_value", "")
                        if ctype in ("text_present", "text_visible"):
                            val = exp if (isinstance(exp, str) and exp) else tgt
                            if val:
                                expected.append(f"text_visible:{val}")
                        elif ctype in ("element_visible", "element_present"):
                            if tgt:
                                expected.append(f"element_visible:{tgt}")
                        elif ctype in ("element_hidden", "hidden"):
                            if tgt:
                                expected.append(f"element_hidden:{tgt}")
                        elif ctype in ("url_matches", "url"):
                            if tgt:
                                expected.append(f"url:{canonical_state_url(tgt, base_url)}")

        act_type = getattr(action, "action", "")
        act_sel = getattr(action, "selector", "") or ""
        act_val = getattr(action, "value", "") or ""
        act_exp = getattr(action, "expected", "") or ""

        if expected_target_url:
            c_url = f"url:{canonical_state_url(expected_target_url, base_url)}"
            if c_url not in expected:
                expected.append(c_url)

        if act_type == "navigate" and (act_sel or act_val):
            target = act_sel or act_val
            c_url = f"url:{canonical_state_url(target, base_url)}"
            if c_url not in expected:
                expected.append(c_url)

        if act_type == "assert_visible" and act_sel:
            c_vis = f"element_visible:{act_sel}"
            if c_vis not in expected:
                expected.append(c_vis)

        if act_type == "assert_element" and act_sel:
            c_vis = f"element_visible:{act_sel}"
            if c_vis not in expected:
                expected.append(c_vis)

        if act_type == "assert_text" and act_exp:
            c_txt = f"text_visible:{act_exp}"
            if c_txt not in expected:
                expected.append(c_txt)

        if act_exp:
            if "," in act_exp:
                for part in act_exp.split(","):
                    part_s = part.strip()
                    if part_s and part_s not in expected:
                        expected.append(part_s)
            elif act_exp.startswith(("element_visible:", "element_hidden:", "text_visible:", "url:", "auth_status:", "login_rejected", "auth_rejected", "rejection_observed")) or act_exp in ("login_rejected", "auth_rejected", "rejection_observed"):
                if act_exp not in expected:
                    expected.append(act_exp)

        # F-03: Inferred Authentication Postconditions based on action intent
        act_desc = (getattr(action, "description", "") or "").lower()
        sel_lower = act_sel.lower()

        # Inferred login intent -> expected auth_status:authenticated
        if ("login" in sel_lower or "signin" in sel_lower or "submit" in sel_lower) and act_type in ("click", "submit"):
            if any(w in act_desc for w in ("valid login", "submit credentials", "sign in with", "successful login")):
                if not any(e.startswith("auth_status:") for e in expected):
                    expected.append("auth_status:authenticated")

        # Inferred logout intent -> expected auth_status:anonymous
        if ("logout" in sel_lower or "signout" in sel_lower) and act_type in ("click", "navigate"):
            if not any(e.startswith("auth_status:") for e in expected):
                expected.append("auth_status:anonymous")

        # Inferred invalid login intent -> expected auth_status:anonymous
        if any(w in act_desc for w in ("invalid", "reject", "bad credentials", "empty form")):
            if not any(e.startswith("auth_status:") for e in expected):
                expected.append("auth_status:anonymous")

        return expected

    def _extract_expected_url(
        self,
        action: FunctionalAction,
        expected_target_url: str,
        parsed_expected: list[str],
        base_url: str,
    ) -> str:
        for p in parsed_expected:
            if p.startswith("url:"):
                return p.split(":", 1)[1].strip()

        if expected_target_url:
            return canonical_state_url(expected_target_url, base_url)

        act_type = getattr(action, "action", "")
        if act_type == "navigate":
            target = getattr(action, "selector", "") or getattr(action, "value", "")
            if target:
                return canonical_state_url(target, base_url)

        return ""

    def _check_element_visible(self, page: Any, selector: str) -> bool:
        """Check if element is visible with readiness waiting."""
        if hasattr(page, "locator"):
            try:
                loc = page.locator(selector)
                cnt = loc.count()
                if cnt == 0:
                    return False
                return bool(loc.first.is_visible(timeout=min(1500, self.default_timeout_ms)))
            except Exception:
                return False
        if isinstance(page, dict):
            # Inspect interactive elements
            els = page.get("interactive_elements") or page.get("interactiveElements") or []
            return any(
                (el.get("selector") == selector or el.get("id") == selector.lstrip("#") or selector in (el.get("selector") or ""))
                for el in els
            )
        return False

    def _check_element_hidden(self, page: Any, selector: str) -> bool:
        """Check if element is hidden or detached."""
        if hasattr(page, "locator"):
            try:
                loc = page.locator(selector)
                cnt = loc.count()
                if cnt == 0:
                    return True
                return not bool(loc.first.is_visible(timeout=min(1000, self.default_timeout_ms)))
            except Exception:
                return True
        if isinstance(page, dict):
            els = page.get("interactive_elements") or page.get("interactiveElements") or []
            return not any(
                (el.get("selector") == selector or el.get("id") == selector.lstrip("#"))
                for el in els
            )
        return True

    def _check_text_visible(self, page: Any, text: str) -> bool:
        """Check if text is visible in DOM."""
        if hasattr(page, "locator"):
            try:
                loc = page.locator(f"text={text}")
                cnt = loc.count()
                if cnt > 0:
                    return bool(loc.first.is_visible(timeout=min(1500, self.default_timeout_ms)))
                # Fallback to body text evaluation
                body_txt = page.inner_text("body", timeout=1000)
                return text.lower() in body_txt.lower()
            except Exception:
                return False
        if isinstance(page, dict):
            els = page.get("interactive_elements") or []
            return any(text.lower() in (el.get("text") or "").lower() for el in els)
        return False

    def _check_context_flag_condition(self, condition: str, flags: list[str]) -> bool:
        """Check context flags against condition."""
        flag_set = set(flags)
        if condition == "dialog_open":
            return "dialog_open" in flag_set
        elif condition == "dialog_closed":
            return "dialog_open" not in flag_set
        elif condition == "banner_present":
            return "banner_present" in flag_set
        elif condition == "banner_closed":
            return "banner_present" not in flag_set
        elif condition == "cart_non_empty":
            return "cart_non_empty" in flag_set
        elif condition == "cart_empty":
            return "cart_non_empty" not in flag_set
        elif condition == "search_active":
            return "search_active" in flag_set
        return False

    def _extract_action_derived_target(
        self,
        action: FunctionalAction,
        base_url: str,
        page: Any,
        source_state: dict[str, Any] | None = None,
    ) -> str:
        """Derive meaningful target URL from action attributes or element metadata."""
        act_type = getattr(action, "action", "")
        act_sel = getattr(action, "selector", "") or ""
        act_val = getattr(action, "value", "") or ""

        # 1. Direct navigate action
        if act_type == "navigate":
            target = act_sel or act_val
            if target:
                return canonical_state_url(target, base_url)

        # 2. Inspect element attributes (href, form action, router-link)
        if hasattr(page, "locator") and act_sel:
            try:
                loc = page.locator(act_sel).first
                if loc.count() > 0:
                    href = loc.get_attribute("href", timeout=500)
                    if href and not href.startswith("javascript:"):
                        c_href = canonical_state_url(href, base_url)
                        if same_origin(c_href, base_url):
                            return c_href
                    rlink = loc.get_attribute("routerlink", timeout=500) or loc.get_attribute("ng-reflect-router-link", timeout=500)
                    if rlink:
                        c_rlink = canonical_state_url(rlink, base_url)
                        if same_origin(c_rlink, base_url):
                            return c_rlink
            except Exception:
                pass

        if isinstance(source_state, dict):
            els = source_state.get("interactive_elements") or []
            for el in els:
                if (el.get("selector") == act_sel or el.get("id") == act_sel.lstrip("#")):
                    href = el.get("href") or el.get("router_link") or el.get("routerlink")
                    if href and not href.startswith("javascript:"):
                        c_href = canonical_state_url(href, base_url)
                        if same_origin(c_href, base_url):
                            return c_href

        return ""

    def extract_rejection_indicators(self, page: Any) -> list[str]:
        """Extract visible authentication error indicators from page with rejection semantics."""
        indicators: list[str] = []
        if not page:
            return indicators

        if hasattr(page, "locator"):
            for sel in AUTH_ERROR_SELECTORS:
                try:
                    loc = page.locator(sel)
                    cnt = loc.count() if callable(getattr(loc, "count", None)) else 0
                    if cnt > 0:
                        try:
                            first_el = loc.first
                            if first_el.is_visible(timeout=min(200, self.default_timeout_ms)):
                                txt = (first_el.text_content(timeout=200) or "").strip().lower()
                                if txt and any(kw in txt for kw in AUTH_REJECTION_KEYWORDS):
                                    if txt not in indicators:
                                        indicators.append(txt)
                        except Exception:
                            pass
                except Exception:
                    pass

            # Fallback: check text on page with role='alert'
            try:
                alert_loc = page.locator("[role='alert']")
                cnt = alert_loc.count() if callable(getattr(alert_loc, "count", None)) else 0
                if cnt > 0 and alert_loc.first.is_visible(timeout=200):
                    txt = (alert_loc.first.text_content(timeout=200) or "").strip().lower()
                    if txt and any(kw in txt for kw in AUTH_REJECTION_KEYWORDS):
                        if txt not in indicators:
                            indicators.append(txt)
            except Exception:
                pass

        elif isinstance(page, dict):
            els = page.get("interactive_elements") or page.get("elements") or []
            for el in els:
                txt = (el.get("text") or el.get("value") or "").strip().lower()
                sel = (el.get("selector") or el.get("role") or "").lower()
                cls = (el.get("class") or "").lower()
                is_err_el = any(s.strip("[]'\"#.") in sel or s.strip("[]'\"#.") in cls for s in AUTH_ERROR_SELECTORS)
                if is_err_el and txt and any(kw in txt for kw in AUTH_REJECTION_KEYWORDS):
                    if txt not in indicators:
                        indicators.append(txt)
            if "rejection_indicators" in page and isinstance(page["rejection_indicators"], list):
                for ind in page["rejection_indicators"]:
                    ind_s = str(ind).strip().lower()
                    if ind_s and any(kw in ind_s for kw in AUTH_REJECTION_KEYWORDS):
                        if ind_s not in indicators:
                            indicators.append(ind_s)

        return indicators

    def _check_login_rejection(self, page: Any, pre_indicators: list[str] | None = None) -> tuple[bool, str]:
        """Detect visible authentication rejection evidence and establish freshness.
        
        Requires that either:
        1. No previous rejection existed, and new rejection evidence appeared.
        2. Previous rejection existed, and new or meaningfully changed rejection evidence appeared.
        Rejection indicators matching existing pre-action indicators without change are rejected as stale.
        """
        post_indicators = self.extract_rejection_indicators(page)
        if not post_indicators:
            return False, "Expected login rejection condition but no error feedback was observed"

        pre_list = [str(x).strip().lower() for x in (pre_indicators or [])]
        post_list = [str(x).strip().lower() for x in post_indicators]

        if pre_list:
            new_indicators = [ind for ind in post_list if ind not in pre_list]
            if not new_indicators and set(post_list) == set(pre_list):
                return False, "Authentication rejection evidence is stale; existing error remained unchanged without new rejection observed"
            if new_indicators:
                return True, f"New authentication rejection displayed: '{new_indicators[0][:60]}'"
            return True, f"Fresh authentication rejection displayed (previous rejection changed): '{post_list[0][:60]}'"

        return True, f"Authentication rejection displayed: '{post_list[0][:60]}'"

