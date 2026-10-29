"""Application Coverage Intelligence & Integrity (Phase 5 & 5.1).

Provides mathematically consistent, evidence-backed coverage tracking:
1. Application Interaction Graph:
   - Structured representation of observed states (nodes) and transitions (edges).
   - Mutually exclusive terminal statuses: 'untested', 'verified', 'failed', 'blocked'.
   - Lifecycle derived status: 'attempted' (verified + failed).
   - Strict verification requiring positive execution evidence (step result and destination reach).
   - Support for hash-based SPA routing without inventing unobserved routes.
2. Coverage Tracking:
   - Discovered and visited pages with explicit denominators.
   - Observed and exercised interactive elements with stable IDs and test attribution.
   - Mutually exclusive transition accounting satisfying:
     total_discovered == verified + failed + blocked + untested.
   - Distinct assertion metrics: executed, passed, failed, skipped, blocked, infrastructure errors.
     Zero executed assertions report 0.0% (never falsely 100%).
3. Coverage-Gap Analysis:
   - Explainable ranking of untested pages, elements, and transitions.
   - Weighted by journey importance, untested transitions, forms, and observed errors.
   - Explicit disclaimer that untested paths are not assumed defective.
4. Incremental Coverage Gain:
   - Tracks incremental coverage attributable to each executed or recommended test.
   - Reports newly verified transitions, newly exercised elements, additional assertions,
     duplicate detection, and credit summaries.
5. Risk-Based Test Generation:
   - Generates novel, safety-checked, deduplicated test proposals targeting top gaps.
   - AI provider integration with deterministic heuristic fallback.
"""
from __future__ import annotations

from dataclasses import asdict, is_dataclass
import re
from typing import Any
from urllib.parse import urljoin, urlparse

from qa_agent.core.models import (
    CoverageGap,
    CoverageReport,
    FunctionalAction,
    InteractionEdge,
    InteractionNode,
    PageSnapshot,
    RunRequest,
    RunResult,
    TestCase,
)
from qa_agent.logic.functional_planner import (
    action_signature,
    validate_functional_test_case,
)
from qa_agent.logic.safety import is_workflow_mutation_authorized, same_origin


# ---------------------------------------------------------------------------
# Status Precedence
# ---------------------------------------------------------------------------

STATUS_PRECEDENCE: dict[str, int] = {
    "verified": 4,
    "failed": 3,
    "blocked": 2,
    "untested": 1,
    "observed": 1,
}


# ---------------------------------------------------------------------------
# URL and Route Normalization
# ---------------------------------------------------------------------------

def canonical_state_url(url: str, base_url: str = "") -> str:
    """Normalize state URLs while preserving hash-based SPA routes (#/path)."""
    if not url:
        return ""
    url = url.strip()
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


def extract_stable_element_id(el: dict[str, Any], url: str) -> str:
    """Compute a stable, unique identifier for an interactive element."""
    tag = (el.get("tag") or "").lower()
    el_id = (el.get("id") or "").lstrip("#")
    name = el.get("name") or ""
    testid = (el.get("data_testid") or el.get("data-testid") or "").strip()
    rlink = (el.get("router_link") or el.get("routerlink") or "").strip()
    aria = (el.get("aria_label") or "").strip()
    role = el.get("role") or ""
    text = (el.get("text") or "").strip()
    selector = el.get("selector") or ""

    if el_id:
        return f"{url}::{tag}#{el_id}"
    if testid:
        return f"{url}::{tag}[data-testid='{testid}']"
    if name:
        return f"{url}::{tag}[name='{name}']"
    if rlink:
        return f"{url}::{tag}[routerlink='{rlink}']"
    if aria:
        return f"{url}::{tag}[aria-label='{aria[:30]}']"
    if role and text:
        return f"{url}::{role}('{text[:20]}')"
    if selector:
        return f"{url}::{selector}"
    if text:
        return f"{url}::{tag}('{text[:20]}')"
    return f"{url}::{tag}"


# ---------------------------------------------------------------------------
# Robust Selector Normalization & Matching
# ---------------------------------------------------------------------------

def normalize_attr_value(val: str) -> str:
    """Normalize attribute values: strip quotes, trim, normalize SPA routing slashes."""
    if not val:
        return ""
    val = val.strip().strip("'\"")
    if val.startswith("#/"):
        val = "/" + val[2:]
    return val.lower()


def split_selector_list(selector: str) -> list[str]:
    """Split comma-separated selector lists, respecting quotes and parentheses."""
    raw_parts = []
    current = []
    in_quote = False
    quote_char = ""
    paren_depth = 0
    for char in selector:
        if char in ('"', "'"):
            if not in_quote:
                in_quote = True
                quote_char = char
            elif char == quote_char:
                in_quote = False
                quote_char = ""
        elif char == '(' and not in_quote:
            paren_depth += 1
        elif char == ')' and not in_quote:
            paren_depth = max(0, paren_depth - 1)
        elif char == ',' and not in_quote and paren_depth == 0:
            raw_parts.append("".join(current).strip())
            current = []
            continue
        current.append(char)
    if current:
        raw_parts.append("".join(current).strip())
    return [p for p in raw_parts if p]


def extract_selector_components(selector: str) -> list[dict[str, Any]]:
    """Parse a CSS selector into components (target tag, parent tag, id, attributes, raw)."""
    sub_selectors = split_selector_list(selector)
    components = []

    for part in sub_selectors:
        cleaned_part = re.sub(r"\s*>>\s*nth=\d+", "", part).strip()
        tokens = cleaned_part.split()
        target_token = tokens[-1] if tokens else cleaned_part
        parent_token = tokens[-2] if len(tokens) >= 2 else None

        target_tag_match = re.search(r"^([a-zA-Z0-9_-]+)", target_token)
        target_tag = target_tag_match.group(1).lower() if target_tag_match else ""

        parent_tag = ""
        if parent_token:
            ptm = re.search(r"^([a-zA-Z0-9_-]+)", parent_token)
            parent_tag = ptm.group(1).lower() if ptm else ""

        id_match = re.search(r"#([a-zA-Z0-9_-]+)", cleaned_part)
        el_id = id_match.group(1).lower() if id_match else ""

        attrs = []
        attr_pattern = re.compile(
            r"\[\s*([a-zA-Z0-9_-]+)\s*([*^$|~]?=)?\s*['\"]?([^'\"\]]*?)['\"]?\s*(?:i\s*)?\]",
            re.IGNORECASE
        )
        for m in attr_pattern.finditer(cleaned_part):
            raw_attr_name = m.group(1).lower()
            attr_norm_name = raw_attr_name.replace("-", "").replace("_", "")
            op = m.group(2) or "="
            val = m.group(3) or ""
            attrs.append({
                "name": raw_attr_name,
                "norm_name": attr_norm_name,
                "op": op,
                "val": val,
                "norm_val": normalize_attr_value(val)
            })

        text_match = re.search(r":has-text\(['\"]?([^'\"]*?)['\"]?\)", cleaned_part, re.IGNORECASE)
        text_val = text_match.group(1).strip().lower() if text_match else ""

        has_match = re.search(r":has\((.*?)\)", cleaned_part, re.IGNORECASE)
        has_content = has_match.group(1).strip() if has_match else ""

        components.append({
            "raw": cleaned_part,
            "target_tag": target_tag,
            "parent_tag": parent_tag,
            "id": el_id,
            "attrs": attrs,
            "text": text_val,
            "has_content": has_content,
        })

    return components


def match_element_selector(comp: dict[str, Any], el: dict[str, Any]) -> tuple[bool, str]:
    """Robust, conservative attribution of a selector component to an observed element."""
    el_tag = (el.get("tag") or "").lower()
    el_id = (el.get("id") or "").lstrip("#").lower()
    el_name = (el.get("name") or "").lower()
    el_aria = (el.get("aria_label") or "").strip().lower()
    el_role = (el.get("role") or "").strip().lower()
    el_text = (el.get("text") or "").strip().lower()
    el_href = normalize_attr_value(el.get("href") or "")
    el_rlink = normalize_attr_value(el.get("router_link") or el.get("routerlink") or "")
    el_testid = (el.get("data_testid") or el.get("data-testid") or "").strip().lower()
    el_sel = (el.get("selector") or "").strip().lower()
    el_attrs = {k.lower().replace("-", "").replace("_", ""): normalize_attr_value(str(v)) for k, v in (el.get("attributes") or {}).items()}

    raw = comp["raw"].strip().lower()

    # 1. Exact selector equality
    if el_sel and (raw == el_sel or raw.strip("'\"") == el_sel.strip("'\"")):
        return True, "exact_selector_match"

    # 2. Tag compatibility
    candidate_tags = set()
    if comp["target_tag"]:
        candidate_tags.add(comp["target_tag"])
    if comp["parent_tag"]:
        candidate_tags.add(comp["parent_tag"])

    interactive_tags = {"button", "input", "textarea", "a", "select"}
    specified_interactive = candidate_tags.intersection(interactive_tags)
    if specified_interactive and el_tag in interactive_tags and el_tag not in specified_interactive:
        return False, f"tag_mismatch: selector targets {specified_interactive} but element is {el_tag}"

    # 3. ID match
    if comp["id"] and el_id:
        if comp["id"] == el_id:
            return True, f"id_match: #{el_id}"

    # 4. Attribute matches (routerlink, data-testid, href, aria-label, name, role)
    if comp["attrs"]:
        matched_attrs = 0
        for attr in comp["attrs"]:
            a_name = attr["norm_name"]
            val = attr["norm_val"]
            op = attr["op"]

            target_val = None
            if a_name in ("routerlink", "router_link"):
                target_val = el_rlink
            elif a_name in ("datatestid", "data_testid", "testid", "cy", "test"):
                target_val = el_testid
            elif a_name in ("arialabel", "aria_label", "label"):
                target_val = el_aria
            elif a_name == "href":
                target_val = el_href
            elif a_name == "id":
                target_val = el_id
            elif a_name == "name":
                target_val = el_name
            elif a_name == "role":
                target_val = el_role
            elif a_name in el_attrs:
                target_val = el_attrs[a_name]

            if target_val:
                if op == "=" and (target_val == val or (val in target_val and len(val) > 3)):
                    matched_attrs += 1
                elif op == "*=" and val in target_val:
                    matched_attrs += 1
                elif op == "^=" and target_val.startswith(val):
                    matched_attrs += 1
                elif op == "$=" and target_val.endswith(val):
                    matched_attrs += 1

        if matched_attrs > 0 and matched_attrs == len(comp["attrs"]):
            return True, f"attributes_match: {len(comp['attrs'])} attributes satisfied"

    # 5. Aria-label substring match
    if el_aria and len(el_aria) > 3:
        if el_aria in raw:
            return True, f"aria_substring_match: '{el_aria}' in selector"

    # 6. Text match (:has-text or exact text)
    if comp["text"] and el_text:
        if comp["text"] in el_text:
            return True, f"text_match: '{comp['text']}'"

    # 7. Bare tag match (e.g. 'textarea' matching tag 'textarea' when no other attributes specified)
    if comp["target_tag"] and not comp["attrs"] and not comp["id"] and not comp["text"]:
        if comp["target_tag"] == el_tag:
            return True, f"tag_match: {el_tag}"

    # 8. :has() selector matching
    if comp["has_content"] and el_tag in ("button", "a"):
        has_sub = extract_selector_components(comp["has_content"])
        for h_comp in has_sub:
            for h_attr in h_comp["attrs"]:
                if h_attr["norm_name"] in el_attrs and h_attr["norm_val"] == el_attrs[h_attr["norm_name"]]:
                    return True, f"has_attribute_match: {h_attr['name']}={h_attr['val']}"
                if h_attr["norm_val"] and (h_attr["norm_val"] in el_sel or h_attr["norm_val"] in el_text):
                    return True, f"has_content_in_element: {h_attr['norm_val']}"

    return False, "no_matching_criteria"


# ---------------------------------------------------------------------------
# Transition Verification Helpers
# ---------------------------------------------------------------------------

def _evaluate_transition_evidence(
    tc: TestCase,
    action: FunctionalAction,
    source: str,
    target: str,
    action_idx: int,
) -> tuple[str, str]:
    """Determine transition outcome strictly from execution evidence.

    Missing or contradictory evidence never produces a verified status.
    """
    tc_status = getattr(tc, "status", "")
    failure_reason = getattr(tc, "failure_reason", "") or getattr(tc, "actual", "")
    step_results = getattr(tc, "step_results", []) or []

    # 1. Blocked workflows cannot verify transitions
    if tc_status == "blocked":
        return "blocked", f"Workflow {tc.id} blocked: {failure_reason or 'Prerequisites missing'}"

    # 2. Infrastructure error
    if tc_status == "error":
        return "failed", f"Execution error in {tc.id}: {failure_reason or 'Error occurred'}"

    # 3. Check granular step-level results if available
    if step_results:
        # Match step by index or action type
        matched_sr = None
        if action_idx < len(step_results) and step_results[action_idx].action == action.action:
            matched_sr = step_results[action_idx]
        else:
            for sr in step_results:
                if sr.action == action.action:
                    matched_sr = sr
                    break

        if matched_sr:
            if matched_sr.status in {"failed", "error"}:
                return "failed", f"Transition step failed in {tc.id} (step {matched_sr.step_number}): {matched_sr.actual_state}"
            elif matched_sr.status == "passed":
                return "verified", f"Verified by {tc.id} step {matched_sr.step_number}: {matched_sr.actual_state or 'Success'}"

    # 4. Fallback for tests without granular step results
    if tc_status == "passed":
        return "verified", f"Traversed and verified by passing test {tc.id}"
    elif tc_status == "failed":
        return "failed", f"Attempted by {tc.id} but test failed: {failure_reason}"

    return "untested", "Discovered transition has not been verified"


# ---------------------------------------------------------------------------
# Application Interaction Graph
# ---------------------------------------------------------------------------

def build_interaction_graph(
    pages: list[PageSnapshot],
    test_cases: list[TestCase],
    flow_graph: list[list[str]] | None = None,
    base_url: str = "",
) -> tuple[dict[str, InteractionNode], dict[str, InteractionEdge]]:
    """Construct nodes and edges representing observed application behavior."""
    nodes: dict[str, InteractionNode] = {}
    edges: dict[str, InteractionEdge] = {}

    target_origin = base_url or (pages[0].url if pages else "")

    # 1. Discover nodes from crawl snapshots
    for p in pages:
        norm_url = canonical_state_url(p.url, target_origin)
        if not norm_url or not same_origin(norm_url, target_origin):
            continue

        if norm_url not in nodes:
            nodes[norm_url] = InteractionNode(
                id=norm_url,
                url=norm_url,
                title=p.title or norm_url,
                discovered=True,
                visited=True,
                interactive_elements=[],
                evidence_sources=["snapshot"],
            )
        else:
            nodes[norm_url].visited = True
            if p.title and not nodes[norm_url].title:
                nodes[norm_url].title = p.title
            if "snapshot" not in nodes[norm_url].evidence_sources:
                nodes[norm_url].evidence_sources.append("snapshot")

        # Collect interactive elements for node
        seen_els = {extract_stable_element_id(el, norm_url) for el in nodes[norm_url].interactive_elements}
        for el in getattr(p, "interactive_elements", []) or []:
            el_key = extract_stable_element_id(el, norm_url)
            if el_key not in seen_els:
                seen_els.add(el_key)
                nodes[norm_url].interactive_elements.append(dict(el))

        # Discover outgoing edges and neighbor nodes from page links
        for link in (getattr(p, "links", []) or []) + (getattr(p, "nav_links", []) or []):
            target_norm = canonical_state_url(link, norm_url)
            if not target_norm or not same_origin(target_norm, target_origin):
                continue
            if target_norm not in nodes:
                nodes[target_norm] = InteractionNode(
                    id=target_norm,
                    url=target_norm,
                    title="",
                    discovered=True,
                    visited=False,
                    interactive_elements=[],
                    evidence_sources=[f"link_from:{norm_url}"],
                )
            elif f"link_from:{norm_url}" not in nodes[target_norm].evidence_sources:
                nodes[target_norm].evidence_sources.append(f"link_from:{norm_url}")

            # Register observed edge with default status 'untested'
            edge_id = f"{norm_url}->{target_norm}:navigate:link"
            if edge_id not in edges:
                edges[edge_id] = InteractionEdge(
                    id=edge_id,
                    source=norm_url,
                    target=target_norm,
                    trigger_action="navigate",
                    trigger_element=f"a[href='{link}']",
                    trigger_label=link,
                    status="untested",
                    evidence=f"Discovered link on {norm_url}",
                )

    # 2. Add edges recorded in browser flow_graph
    for pair in (flow_graph or []):
        if len(pair) == 2 and pair[0] and pair[1]:
            src_norm = canonical_state_url(pair[0], target_origin)
            tgt_norm = canonical_state_url(pair[1], target_origin)
            if src_norm and tgt_norm and same_origin(src_norm, target_origin) and same_origin(tgt_norm, target_origin):
                if src_norm not in nodes:
                    nodes[src_norm] = InteractionNode(id=src_norm, url=src_norm, discovered=True, visited=True)
                if tgt_norm not in nodes:
                    nodes[tgt_norm] = InteractionNode(id=tgt_norm, url=tgt_norm, discovered=True, visited=True)
                edge_id = f"{src_norm}->{tgt_norm}:navigate:flow"
                if edge_id not in edges:
                    edges[edge_id] = InteractionEdge(
                        id=edge_id,
                        source=src_norm,
                        target=tgt_norm,
                        trigger_action="navigate",
                        trigger_element="browser_flow",
                        trigger_label="Crawl Navigation",
                        status="verified",
                        evidence="Recorded and traversed during browser exploration",
                    )

    # 3. Incorporate test cases, their executions, and transitions
    for tc in test_cases:
        # Reconcile newly discovered pages from test case executions
        for snap in getattr(tc, "discovered_pages", []) or []:
            s_norm = canonical_state_url(snap.url, target_origin)
            if s_norm and same_origin(s_norm, target_origin):
                if s_norm not in nodes:
                    nodes[s_norm] = InteractionNode(
                        id=s_norm,
                        url=s_norm,
                        title=snap.title or s_norm,
                        discovered=True,
                        visited=True,
                        interactive_elements=[],
                        evidence_sources=[f"execution_discovery:{tc.id}"],
                    )
                else:
                    nodes[s_norm].visited = True

                seen_els = {extract_stable_element_id(el, s_norm) for el in nodes[s_norm].interactive_elements}
                for el in getattr(snap, "interactive_elements", []) or []:
                    el_key = extract_stable_element_id(el, s_norm)
                    if el_key not in seen_els:
                        seen_els.add(el_key)
                        nodes[s_norm].interactive_elements.append(dict(el))

        tc_url = canonical_state_url(getattr(tc, "page_url", "") or target_origin, target_origin)
        if tc_url and tc_url not in nodes and same_origin(tc_url, target_origin):
            nodes[tc_url] = InteractionNode(
                id=tc_url,
                url=tc_url,
                title=getattr(tc, "title", ""),
                discovered=True,
                visited=getattr(tc, "status", "") in {"passed", "failed"},
                interactive_elements=[],
                evidence_sources=[f"test_case:{tc.id}"],
            )

        current_state = tc_url or target_origin
        actions = getattr(tc, "actions", []) or []

        for action_idx, action in enumerate(actions):
            act_name = getattr(action, "action", "")
            sel = getattr(action, "selector", "") or getattr(action, "value", "")

            # Navigation transition
            if act_name == "navigate" and sel:
                target_state = canonical_state_url(sel, current_state)
                if target_state and same_origin(target_state, target_origin):
                    if target_state not in nodes:
                        nodes[target_state] = InteractionNode(
                            id=target_state,
                            url=target_state,
                            title="",
                            discovered=True,
                            visited=tc.status in {"passed", "failed"},
                            interactive_elements=[],
                            evidence_sources=[f"test_case:{tc.id}"],
                        )

                    edge_id = f"{current_state}->{target_state}:navigate:{sel}"
                    edge_status, edge_evidence = _evaluate_transition_evidence(
                        tc, action, current_state, target_state, action_idx
                    )

                    # Update with precedence: verified > failed > blocked > untested
                    if edge_id not in edges:
                        edges[edge_id] = InteractionEdge(
                            id=edge_id,
                            source=current_state,
                            target=target_state,
                            trigger_action="navigate",
                            trigger_element=sel,
                            trigger_label=getattr(action, "description", "") or sel,
                            status=edge_status,
                            evidence=edge_evidence,
                        )
                    else:
                        existing_status = edges[edge_id].status
                        if STATUS_PRECEDENCE.get(edge_status, 1) >= STATUS_PRECEDENCE.get(existing_status, 1):
                            edges[edge_id].status = edge_status
                            edges[edge_id].evidence = edge_evidence

                    current_state = target_state

            # Click transition targeting an observed link or element with href
            elif act_name == "click" and sel:
                if "href" in sel or current_state in nodes:
                    node_els = nodes.get(current_state, InteractionNode(id="", url="")).interactive_elements
                    matched_el = next(
                        (el for el in node_els if el.get("selector") == sel or el.get("id") == sel.lstrip("#")),
                        None
                    )
                    if matched_el and matched_el.get("href"):
                        target_state = canonical_state_url(matched_el["href"], current_state)
                        if target_state and same_origin(target_state, target_origin):
                            edge_id = f"{current_state}->{target_state}:click:{sel}"
                            edge_status, edge_evidence = _evaluate_transition_evidence(
                                tc, action, current_state, target_state, action_idx
                            )

                            if edge_id not in edges:
                                edges[edge_id] = InteractionEdge(
                                    id=edge_id,
                                    source=current_state,
                                    target=target_state,
                                    trigger_action="click",
                                    trigger_element=sel,
                                    trigger_label=matched_el.get("text") or sel,
                                    status=edge_status,
                                    evidence=edge_evidence,
                                )
                            else:
                                existing_status = edges[edge_id].status
                                if STATUS_PRECEDENCE.get(edge_status, 1) >= STATUS_PRECEDENCE.get(existing_status, 1):
                                    edges[edge_id].status = edge_status
                                    edges[edge_id].evidence = edge_evidence

    # Normalize any legacy status values ('observed' -> 'untested')
    for edge in edges.values():
        if edge.status == "observed":
            edge.status = "untested"

    return nodes, edges


# ---------------------------------------------------------------------------
# Coverage Tracking and Metrics
# ---------------------------------------------------------------------------

def calculate_coverage_metrics(
    nodes: dict[str, InteractionNode],
    edges: dict[str, InteractionEdge],
    test_cases: list[TestCase],
) -> dict[str, Any]:
    """Compute precise coverage metrics with explicit denominators.

    Invariants enforced:
    1. 0 <= visited_pages <= discovered_pages
    2. 0 <= exercised_elements <= observed_elements
    3. total_discovered_transitions == verified + failed + blocked + untested
    4. attempted_transitions == verified + failed
    5. assertions_executed == passed + failed; 0 executed yields 0.0% pass rate
    """
    discovered_pages_list = sorted(nodes.keys())
    visited_pages_list = sorted([url for url, node in nodes.items() if node.visited])

    total_discovered_pages = len(discovered_pages_list)
    total_visited_pages = len(visited_pages_list)
    page_cov_pct = (
        round((total_visited_pages / total_discovered_pages) * 100, 1)
        if total_discovered_pages > 0
        else 0.0
    )

    # Interactive elements coverage
    all_observed_elements: dict[str, dict[str, Any]] = {}
    for node_url, node in nodes.items():
        for el in node.interactive_elements:
            key = extract_stable_element_id(el, node_url)
            all_observed_elements[key] = {**el, "page_url": node_url}

    total_observed_elements = len(all_observed_elements)

    # Match exercised elements against executed test actions strictly supported by execution evidence
    exercised_element_keys: set[str] = set()
    exercised_element_details: list[dict[str, str]] = []
    unmatched_action_diagnostics: list[dict[str, str]] = []
    executed_tests = [tc for tc in test_cases if getattr(tc, "status", "") in {"passed", "failed"}]

    for tc in executed_tests:
        step_results = getattr(tc, "step_results", []) or []
        actions = getattr(tc, "actions", []) or []

        # If granular step results exist, only process steps that actually executed
        # (status in passed or failed). Planned actions beyond execution depth are excluded.
        if step_results:
            actions_to_process = []
            for s_idx, act in enumerate(actions):
                if s_idx < len(step_results):
                    sr = step_results[s_idx]
                    if getattr(sr, "status", "") in {"passed", "failed"}:
                        actions_to_process.append(act)
        else:
            actions_to_process = list(actions)

        for action in actions_to_process:
            act_type = getattr(action, "action", "")
            sel = (getattr(action, "selector", "") or "").strip()
            val = (getattr(action, "value", "") or "").strip()
            if not sel and not val:
                continue

            target_sel = sel or val
            comps = extract_selector_components(target_sel)
            if not comps:
                continue

            matched_any = False
            for el_key, el in all_observed_elements.items():
                if el_key in exercised_element_keys:
                    continue

                for comp in comps:
                    matched, reason = match_element_selector(comp, el)
                    if matched:
                        exercised_element_keys.add(el_key)
                        exercised_element_details.append({
                            "element_id": el_key,
                            "test_id": tc.id,
                            "action": act_type,
                            "selector": target_sel,
                            "matched_by": reason,
                        })
                        matched_any = True
                        break
                if matched_any:
                    break

            if not matched_any and sel:
                unmatched_action_diagnostics.append({
                    "test_id": tc.id,
                    "action": act_type,
                    "selector": sel,
                    "reason": "No observed element satisfied selector criteria",
                })

    total_exercised_elements = len(exercised_element_keys)
    raw_element_cov = (
        (total_exercised_elements / total_observed_elements) * 100
        if total_observed_elements > 0
        else 0.0
    )
    element_cov_pct = round(max(0.0, min(100.0, raw_element_cov)), 1)

    # Mutually exclusive transition accounting
    total_discovered_transitions = len(edges)
    verified_transitions = sum(1 for e in edges.values() if e.status == "verified")
    failed_transitions = sum(1 for e in edges.values() if e.status == "failed")
    blocked_transitions = sum(1 for e in edges.values() if e.status == "blocked")
    untested_transitions = sum(1 for e in edges.values() if e.status in {"untested", "observed"})

    # Lifecycle aggregate: attempted = verified + failed
    attempted_transitions = verified_transitions + failed_transitions

    transition_cov_pct = (
        round((verified_transitions / total_discovered_transitions) * 100, 1)
        if total_discovered_transitions > 0
        else 0.0
    )

    # Assertion metrics
    total_assertions_executed = 0
    total_assertions_passed = 0
    total_assertions_failed = 0
    total_assertions_skipped = 0
    total_assertions_blocked = 0
    total_infrastructure_errors = sum(1 for tc in test_cases if getattr(tc, "status", "") == "error")

    for tc in test_cases:
        tc_status = getattr(tc, "status", "")
        results = getattr(tc, "assertion_results", []) or []

        if tc_status == "blocked":
            total_assertions_blocked += max(len(results), 1)
            continue
        elif tc_status == "skipped":
            total_assertions_skipped += max(len(results), 1)
            continue

        for ar in results:
            total_assertions_executed += 1
            if getattr(ar, "passed", False):
                total_assertions_passed += 1
            else:
                total_assertions_failed += 1

    # Fallback to test case level only if tests executed but individual assertion objects were not populated
    if total_assertions_executed == 0 and executed_tests:
        tests_with_assertions = [tc for tc in executed_tests if getattr(tc, "assertion_results", [])]
        if not tests_with_assertions:
            total_assertions_executed = len(executed_tests)
            total_assertions_passed = sum(1 for tc in executed_tests if tc.status == "passed")
            total_assertions_failed = sum(1 for tc in executed_tests if tc.status == "failed")

    if total_assertions_executed > 0:
        assertion_pass_rate_pct = round((total_assertions_passed / total_assertions_executed) * 100, 1)
        assertion_explanation = f"{assertion_pass_rate_pct}% ({total_assertions_passed} of {total_assertions_executed} assertions passed)"
    else:
        assertion_pass_rate_pct = 0.0
        assertion_explanation = "0.0% (0 of 0 assertions executed)"

    return {
        "discovered_pages": total_discovered_pages,
        "visited_pages": total_visited_pages,
        "discovered_pages_list": discovered_pages_list,
        "visited_pages_list": visited_pages_list,
        "page_coverage_pct": page_cov_pct,
        "page_coverage_explanation": f"{page_cov_pct}% ({total_visited_pages} of {total_discovered_pages} discovered application routes visited)",
        "observed_interactive_elements": total_observed_elements,
        "exercised_interactive_elements": total_exercised_elements,
        "exercised_element_details": exercised_element_details,
        "element_coverage_pct": element_cov_pct,
        "element_coverage_explanation": f"{element_cov_pct}% ({total_exercised_elements} of {total_observed_elements} observed interactive elements exercised)",
        "discovered_transitions": total_discovered_transitions,
        "attempted_transitions": attempted_transitions,
        "verified_transitions": verified_transitions,
        "failed_transitions": failed_transitions,
        "blocked_transitions": blocked_transitions,
        "untested_transitions": untested_transitions,
        "transition_coverage_pct": transition_cov_pct,
        "transition_coverage_explanation": f"{transition_cov_pct}% ({verified_transitions} of {total_discovered_transitions} discovered state transitions verified; {attempted_transitions} attempted, {untested_transitions} untested, {failed_transitions} failed, {blocked_transitions} blocked)",
        "assertions_executed": total_assertions_executed,
        "assertions_passed": total_assertions_passed,
        "assertions_failed": total_assertions_failed,
        "assertions_skipped": total_assertions_skipped,
        "assertions_blocked": total_assertions_blocked,
        "infrastructure_errors": total_infrastructure_errors,
        "assertion_pass_rate_pct": assertion_pass_rate_pct,
        "assertion_pass_rate_explanation": assertion_explanation,
        "disclaimer": "DOM-element and transition coverage reflect observable interface states exercised during testing, but do not guarantee complete business-logic or branch coverage.",
    }


# ---------------------------------------------------------------------------
# Incremental Coverage Gain Tracking (Phase 5.1)
# ---------------------------------------------------------------------------

def calculate_incremental_coverage(
    test_cases: list[TestCase],
    nodes: dict[str, InteractionNode],
    edges: dict[str, InteractionEdge],
) -> list[dict[str, Any]]:
    """Track the coverage state before and after each test case execution.

    Reports newly verified transitions, newly exercised elements, duplicate
    recommendations, and credit summaries strictly supported by execution evidence.
    """
    all_observed_elements = {
        extract_stable_element_id(el, node_url): el
        for node_url, node in nodes.items()
        for el in node.interactive_elements
    }

    cumulative_visited_pages: set[str] = set()
    cumulative_exercised_elements: set[str] = set()
    cumulative_verified_transitions: set[str] = set()
    cumulative_assertion_keys: set[tuple] = set()
    seen_signatures: set[tuple] = set()

    incremental_records: list[dict[str, Any]] = []

    for tc in test_cases:
        sig = action_signature(tc)
        is_dup = sig in seen_signatures
        seen_signatures.add(sig)

        tc_status = getattr(tc, "status", "")
        new_pages: list[str] = []
        new_elements: list[str] = []
        new_transitions: list[str] = []
        new_assertions = 0

        if not is_dup and tc_status in {"passed", "failed"}:
            tc_url = canonical_state_url(getattr(tc, "page_url", "") or "")
            if tc_url and tc_url not in cumulative_visited_pages:
                new_pages.append(tc_url)

            # Check transitions verified by this test
            for e_id, edge in edges.items():
                if edge.status == "verified" and f"by {tc.id}" in edge.evidence:
                    if e_id not in cumulative_verified_transitions:
                        new_transitions.append(e_id)

            # Check elements exercised by this test strictly supported by execution evidence
            tc_step_results = getattr(tc, "step_results", []) or []
            tc_actions = getattr(tc, "actions", []) or []
            if tc_step_results:
                tc_executed_actions = [
                    tc_actions[idx] for idx in range(min(len(tc_actions), len(tc_step_results)))
                    if getattr(tc_step_results[idx], "status", "") in {"passed", "failed"}
                ]
            else:
                tc_executed_actions = list(tc_actions)

            for action in tc_executed_actions:
                sel = (getattr(action, "selector", "") or "").strip()
                val = (getattr(action, "value", "") or "").strip()
                target_sel = sel or val
                if not target_sel:
                    continue
                comps = extract_selector_components(target_sel)
                if not comps:
                    continue
                for el_key, el in all_observed_elements.items():
                    if el_key in cumulative_exercised_elements or el_key in new_elements:
                        continue
                    for comp in comps:
                        matched, _ = match_element_selector(comp, el)
                        if matched:
                            new_elements.append(el_key)
                            break

            # Check new assertions
            for ar in getattr(tc, "assertion_results", []) or []:
                ar_key = (getattr(tc, "page_url", ""), getattr(ar, "name", ""), getattr(ar, "assertion_type", ""), getattr(ar, "expected", ""))
                if ar_key not in cumulative_assertion_keys:
                    cumulative_assertion_keys.add(ar_key)
                    new_assertions += 1

        has_inc = bool(new_pages or new_elements or new_transitions or new_assertions)

        # Update cumulative sets
        cumulative_visited_pages.update(new_pages)
        cumulative_exercised_elements.update(new_elements)
        cumulative_verified_transitions.update(new_transitions)

        # Build credit summary
        if not has_inc:
            if is_dup:
                credit_summary = "Duplicate workflow; contributed 0 incremental coverage."
            elif tc_status == "blocked":
                credit_summary = f"Blocked: {getattr(tc, 'failure_reason', '') or 'Prerequisites required'}; 0 coverage gain."
            else:
                credit_summary = "Zero incremental coverage (targeted already covered entities)."
        else:
            parts = []
            if new_pages:
                parts.append(f"{len(new_pages)} new route(s)")
            if new_transitions:
                parts.append(f"{len(new_transitions)} new transition(s)")
            if new_elements:
                parts.append(f"{len(new_elements)} new control(s)")
            if new_assertions:
                parts.append(f"{new_assertions} assertion(s)")
            credit_summary = f"Contributed {', '.join(parts)}."

        incremental_records.append({
            "test_id": tc.id,
            "title": tc.title,
            "provenance": getattr(tc, "provenance", "predefined") or "predefined",
            "status": tc_status,
            "is_duplicate": is_dup,
            "newly_visited_pages": new_pages,
            "newly_exercised_elements": new_elements,
            "newly_verified_transitions": new_transitions,
            "additional_assertions": new_assertions,
            "additional_assertions_evaluated": new_assertions,
            "has_incremental_coverage": has_inc,
            "credit_awarded": has_inc,
            "credit_summary": credit_summary,
        })

    return incremental_records


# ---------------------------------------------------------------------------
# Coverage-Gap Analysis
# ---------------------------------------------------------------------------

def analyze_coverage_gaps(
    nodes: dict[str, InteractionNode],
    edges: dict[str, InteractionEdge],
    test_cases: list[TestCase],
    pages: list[PageSnapshot],
) -> list[CoverageGap]:
    """Identify untested pages, elements, and transitions, ranking them by risk."""
    gaps: list[CoverageGap] = []
    gap_idx = 1

    tested_urls = {
        canonical_state_url(getattr(tc, "page_url", "") or "")
        for tc in test_cases
        if getattr(tc, "status", "") in {"passed", "failed"}
    }

    page_errors: dict[str, int] = {}
    for p in pages:
        p_url = canonical_state_url(p.url)
        err_count = len(getattr(p, "console_errors", []) or []) + len(getattr(p, "failed_requests", []) or [])
        page_errors[p_url] = page_errors.get(p_url, 0) + err_count

    # 1. Untested Pages/Routes
    for url, node in nodes.items():
        if url not in tested_urls:
            reasons: list[str] = []
            score = 0.0

            url_lower = url.lower()
            if any(k in url_lower for k in ("login", "auth", "register", "signup")):
                score += 35.0
                reasons.append("Critical authentication/identity journey is untested")
            elif any(k in url_lower for k in ("basket", "cart", "checkout", "payment")):
                score += 30.0
                reasons.append("High-value shopping basket/checkout user journey is untested")
            elif any(k in url_lower for k in ("contact", "feedback", "complaint", "support")):
                score += 25.0
                reasons.append("Customer feedback/contact submission flow is untested")
            elif any(k in url_lower for k in ("search", "product", "catalog", "item")):
                score += 20.0
                reasons.append("Product catalog and search discovery route is untested")
            elif any(k in url_lower for k in ("profile", "account", "wallet", "address")):
                score += 15.0
                reasons.append("User account profile management route is untested")
            else:
                score += 10.0
                reasons.append("Discovered navigation route has no dedicated functional test case")

            if node.interactive_elements:
                inputs_count = sum(1 for el in node.interactive_elements if el.get("tag") in {"input", "textarea", "select"})
                if inputs_count > 0:
                    score += 15.0
                    reasons.append(f"Route contains {inputs_count} interactive form inputs requiring validation")

            outgoing = [e for e in edges.values() if e.source == url and e.status in {"untested", "observed"}]
            if outgoing:
                bonus = min(len(outgoing) * 5.0, 20.0)
                score += bonus
                reasons.append(f"{len(outgoing)} discovered outgoing transition(s) remain unexercised")

            if page_errors.get(url, 0) > 0:
                score += 15.0
                reasons.append(f"Observed {page_errors[url]} console/network errors on this route")

            priority = "high" if score >= 45.0 else ("medium" if score >= 25.0 else "low")
            reasons.append("Untested interaction gap identified for test prioritization; interaction is not assumed defective.")

            gaps.append(CoverageGap(
                id=f"GAP-PAGE-{gap_idx:03d}",
                category="page_route",
                target=url,
                priority=priority,
                score=round(score, 1),
                reasons=reasons,
                source_observation=f"Discovered state: {url} (sources: {', '.join(node.evidence_sources)})",
            ))
            gap_idx += 1

    # 2. Blocked Workflows
    for tc in test_cases:
        if getattr(tc, "status", "") == "blocked":
            score = 40.0
            reasons = [
                f"Workflow execution was blocked: {getattr(tc, 'failure_reason', '') or getattr(tc, 'actual', '')}",
                "Prerequisites or authorization required to exercise this workflow",
            ]
            if "checkout" in tc.id.lower() or "cart" in tc.id.lower():
                score += 20.0
                reasons.append("Blocks complete checkout journey verification")
            elif "auth" in tc.id.lower():
                score += 15.0
                reasons.append("Blocks user identity verification")

            priority = "high" if score >= 45.0 else "medium"
            gaps.append(CoverageGap(
                id=f"GAP-BLOCKED-{gap_idx:03d}",
                category="blocked_workflow",
                target=tc.id,
                priority=priority,
                score=round(score, 1),
                reasons=reasons,
                source_observation=f"Blocked test case {tc.id} with {len(tc.actions)} structured actions",
            ))
            gap_idx += 1

    # 3. Untested Critical Transitions
    for edge_id, edge in edges.items():
        if edge.status in {"untested", "observed"}:
            if edge.trigger_label and not edge.trigger_label.startswith("http"):
                score = 25.0
                reasons = [
                    f"Transition from {edge.source} to {edge.target} was discovered but never attempted",
                    f"Trigger element: {edge.trigger_element or edge.trigger_label}",
                ]
                priority = "medium"
                gaps.append(CoverageGap(
                    id=f"GAP-TRANS-{gap_idx:03d}",
                    category="transition",
                    target=edge_id,
                    priority=priority,
                    score=round(score, 1),
                    reasons=reasons,
                    source_observation=f"Transition: {edge.source} -> {edge.target} via {edge.trigger_element}",
                ))
                gap_idx += 1

    gaps.sort(key=lambda g: g.score, reverse=True)
    return gaps


# ---------------------------------------------------------------------------
# Risk-Based Test Generation
# ---------------------------------------------------------------------------

def generate_risk_based_tests(
    gaps: list[CoverageGap],
    request: RunRequest,
    pages: list[PageSnapshot],
    existing_tests: list[TestCase],
    reasoner: Any | None = None,
) -> list[TestCase]:
    """Generate novel test proposals targeted at closing high-priority coverage gaps."""
    top_gaps = [g for g in gaps if g.priority in {"high", "medium"}][:4]
    if not top_gaps:
        return []

    recommended: list[TestCase] = []
    existing_sigs = {action_signature(tc) for tc in existing_tests}
    existing_ids = {tc.id for tc in existing_tests}

    # 1. Attempt AI-driven test proposal if provider is active
    if reasoner and getattr(reasoner, "available", False) and hasattr(reasoner, "_ask_json"):
        gap_context = [
            {
                "gap_id": g.id,
                "category": g.category,
                "target": g.target,
                "priority": g.priority,
                "reasons": g.reasons,
                "source_observation": g.source_observation,
            }
            for g in top_gaps
        ]
        instructions = (
            "You are an autonomous QA automation architect. Propose up to 2 novel multi-step test workflows "
            "designed specifically to address the highest-priority coverage gaps below.\n"
            "Return JSON only: an array of objects matching:\n"
            "- id: string starting with 'FUNC-AI-COV-'\n"
            "- title: descriptive title of the test workflow\n"
            "- category: one of 'flow', 'ui', 'navigation'\n"
            "- priority: 'high' or 'medium'\n"
            "- rationale: why this test addresses the specific coverage gap\n"
            "- source_observation: exact reference to the coverage gap ID and target\n"
            "- steps: array of step description strings\n"
            "- expected: expected observable result\n"
            "- actions: array of action objects (action, selector, by, value, expected, description)\n"
            "Supported actions: navigate, click, fill, select, wait_for, assert_visible, assert_text, assert_not_visible, assert_url.\n"
            "SAFETY CONSTRAINTS:\n"
            "1. Ground all actions in the target application origin.\n"
            "2. Never perform real payments, order completions, or unsafe mutations.\n"
            "3. Bounded to at most 10 actions."
        )
        try:
            ai_data = reasoner._ask_json(instructions, {"target_url": request.url, "coverage_gaps": gap_context})
            if isinstance(ai_data, list):
                for item in ai_data:
                    if not isinstance(item, dict) or not item.get("id"):
                        continue
                    actions = [
                        FunctionalAction(
                            action=str(a.get("action", "")),
                            selector=str(a.get("selector", "")),
                            by=str(a.get("by", "css")),
                            value=str(a.get("value", "")),
                            expected=str(a.get("expected", "")),
                            description=str(a.get("description", "")),
                        )
                        for a in item.get("actions", [])
                        if isinstance(a, dict)
                    ]
                    tc = TestCase(
                        id=str(item.get("id")),
                        title=str(item.get("title")),
                        category=str(item.get("category", "flow")),
                        priority=str(item.get("priority", "medium")),
                        description=str(item.get("rationale", "")),
                        steps=[str(s) for s in item.get("steps", [])],
                        actions=actions,
                        expected=str(item.get("expected", "")),
                        provenance="ai_generated",
                        rationale=str(item.get("rationale", "")),
                        source_observation=str(item.get("source_observation", "")),
                    )
                    if validate_functional_test_case(tc, request.url):
                        sig = action_signature(tc)
                        if sig not in existing_sigs and tc.id not in existing_ids:
                            existing_sigs.add(sig)
                            existing_ids.add(tc.id)
                            recommended.append(tc)
        except Exception:
            pass

    # 2. Heuristic fallback generation for gaps that need coverage
    if not recommended:
        for idx, gap in enumerate(top_gaps, 1):
            if "GAP-PAGE" in gap.id and ("contact" in gap.target.lower() or "feedback" in gap.target.lower()):
                fb_actions = [
                    FunctionalAction(action="navigate", selector=gap.target, description=f"Navigate to {gap.target}"),
                    FunctionalAction(action="wait_for", selector="textarea, mat-card, form", description="Wait for feedback form"),
                    FunctionalAction(action="assert_visible", selector="body", expected="body", description="Verify feedback container visible"),
                ]
                tc = TestCase(
                    id=f"HEUR-COV-FEEDBACK-{idx:03d}",
                    title="Feedback and Contact Navigation Coverage",
                    category="navigation",
                    priority=gap.priority,
                    description=f"Exercises untested contact/feedback route identified in {gap.id}.",
                    steps=["Navigate to feedback route", "Verify customer feedback form container renders"],
                    actions=fb_actions,
                    expected="Feedback container loads without application shell crash",
                    provenance="heuristic",
                    rationale=f"Addresses coverage gap {gap.id}: {gap.reasons[0]}",
                    source_observation=gap.source_observation,
                )
                if validate_functional_test_case(tc, request.url):
                    sig = action_signature(tc)
                    if sig not in existing_sigs and tc.id not in existing_ids:
                        existing_sigs.add(sig)
                        existing_ids.add(tc.id)
                        recommended.append(tc)

            elif "GAP-PAGE" in gap.id and ("search" in gap.target.lower() or "catalog" in gap.target.lower()):
                search_actions = [
                    FunctionalAction(action="navigate", selector=gap.target, description=f"Navigate to {gap.target}"),
                    FunctionalAction(action="wait_for", selector="mat-card, input, .mat-search", description="Wait for product catalog/search input"),
                    FunctionalAction(action="assert_visible", selector="body", expected="body", description="Verify catalog shell"),
                ]
                tc = TestCase(
                    id=f"HEUR-COV-SEARCH-{idx:03d}",
                    title="Catalog and Search State Coverage",
                    category="flow",
                    priority=gap.priority,
                    description=f"Exercises untested catalog/search state identified in {gap.id}.",
                    steps=["Navigate to product catalog state", "Verify products container is visible"],
                    actions=search_actions,
                    expected="Product catalog state loads without navigation failure",
                    provenance="heuristic",
                    rationale=f"Addresses coverage gap {gap.id}: {gap.reasons[0]}",
                    source_observation=gap.source_observation,
                )
                if validate_functional_test_case(tc, request.url):
                    sig = action_signature(tc)
                    if sig not in existing_sigs and tc.id not in existing_ids:
                        existing_sigs.add(sig)
                        existing_ids.add(tc.id)
                        recommended.append(tc)

            elif "GAP-PAGE" in gap.id and ("login" in gap.target.lower() or "auth" in gap.target.lower() or "register" in gap.target.lower()):
                auth_actions = [
                    FunctionalAction(action="navigate", selector=gap.target, description=f"Navigate to {gap.target}"),
                    FunctionalAction(action="wait_for", selector="input[type='email'], input[name='email'], #email", description="Wait for auth fields"),
                    FunctionalAction(action="assert_visible", selector="input[type='email'], input[name='email'], #email", expected="input", description="Verify email input visible"),
                ]
                tc = TestCase(
                    id=f"HEUR-COV-AUTH-{idx:03d}",
                    title="Authentication Interface Coverage",
                    category="ui",
                    priority=gap.priority,
                    description=f"Exercises untested authentication route identified in {gap.id}.",
                    steps=["Navigate to authentication interface", "Verify login credential input fields render"],
                    actions=auth_actions,
                    expected="Authentication inputs render safely without script errors",
                    provenance="heuristic",
                    rationale=f"Addresses coverage gap {gap.id}: {gap.reasons[0]}",
                    source_observation=gap.source_observation,
                )
                if validate_functional_test_case(tc, request.url):
                    sig = action_signature(tc)
                    if sig not in existing_sigs and tc.id not in existing_ids:
                        existing_sigs.add(sig)
                        existing_ids.add(tc.id)
                        recommended.append(tc)

    return recommended


# ---------------------------------------------------------------------------
# Master Entrypoint
# ---------------------------------------------------------------------------

def analyze_coverage(
    result: RunResult,
    request: RunRequest,
    reasoner: Any | None = None,
) -> dict[str, Any]:
    """Execute complete Application Coverage Intelligence and Integrity analysis."""
    pages = result.pages or []
    test_cases = result.test_cases or []
    flow_graph = getattr(result, "flow_graph", []) or []

    # 1. Build interaction graph with evidence-based transition verification
    nodes, edges = build_interaction_graph(pages, test_cases, flow_graph, request.url)

    # 2. Compute coverage metrics enforcing strict mathematical invariants
    metrics = calculate_coverage_metrics(nodes, edges, test_cases)

    # 3. Analyze coverage gaps with explainable journey weighting
    gaps = analyze_coverage_gaps(nodes, edges, test_cases, pages)

    # 4. Generate risk-based test recommendations targeting top gaps
    recommended_tests = generate_risk_based_tests(gaps, request, pages, test_cases, reasoner)

    # 5. Calculate incremental coverage gains across executed test suite
    incremental_gains = calculate_incremental_coverage(test_cases, nodes, edges)

    # Serialized structures for API, database, reports, and UI
    report = CoverageReport(
        discovered_pages=metrics["discovered_pages_list"],
        visited_pages=metrics["visited_pages_list"],
        page_coverage_pct=metrics["page_coverage_pct"],
        observed_interactive_elements=metrics["observed_interactive_elements"],
        exercised_interactive_elements=metrics["exercised_interactive_elements"],
        element_coverage_pct=metrics["element_coverage_pct"],
        discovered_transitions=metrics["discovered_transitions"],
        attempted_transitions=metrics["attempted_transitions"],
        verified_transitions=metrics["verified_transitions"],
        failed_transitions=metrics["failed_transitions"],
        blocked_transitions=metrics["blocked_transitions"],
        untested_transitions=metrics["untested_transitions"],
        transition_coverage_pct=metrics["transition_coverage_pct"],
        assertions_executed=metrics["assertions_executed"],
        assertions_passed=metrics["assertions_passed"],
        assertions_failed=metrics["assertions_failed"],
        assertions_skipped=metrics["assertions_skipped"],
        assertions_blocked=metrics["assertions_blocked"],
        infrastructure_errors=metrics["infrastructure_errors"],
        assertion_pass_rate_pct=metrics["assertion_pass_rate_pct"],
        interaction_nodes=[
            {
                "id": n.id,
                "url": n.url,
                "title": n.title,
                "discovered": n.discovered,
                "visited": n.visited,
                "interactive_elements_count": len(n.interactive_elements),
                "evidence_sources": n.evidence_sources,
            }
            for n in nodes.values()
        ],
        interaction_edges=[
            {
                "id": e.id,
                "source": e.source,
                "target": e.target,
                "trigger_action": e.trigger_action,
                "trigger_element": e.trigger_element,
                "trigger_label": e.trigger_label,
                "status": e.status,
                "evidence": e.evidence,
            }
            for e in edges.values()
        ],
        gaps=[
            {
                "id": g.id,
                "category": g.category,
                "target": g.target,
                "priority": g.priority,
                "score": g.score,
                "reasons": g.reasons,
                "source_observation": g.source_observation,
            }
            for g in gaps
        ],
        recommended_tests=[
            tc.to_dict() if hasattr(tc, "to_dict")
            else asdict(tc) if is_dataclass(tc)
            else dict(tc) if isinstance(tc, dict)
            else {"id": str(getattr(tc, "id", ""))}
            for tc in (recommended_tests or [])
        ],
        incremental_gains=incremental_gains,
        summary=metrics,
    )

    return {
        "page_coverage_pct": report.page_coverage_pct,
        "element_coverage_pct": report.element_coverage_pct,
        "transition_coverage_pct": report.transition_coverage_pct,
        "assertion_pass_rate_pct": report.assertion_pass_rate_pct,
        "metrics": metrics,
        "nodes": report.interaction_nodes,
        "edges": report.interaction_edges,
        "gaps": report.gaps,
        "recommended_tests": report.recommended_tests,
        "incremental_gains": incremental_gains,
    }
