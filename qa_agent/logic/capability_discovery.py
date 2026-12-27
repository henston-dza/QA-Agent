"""Universal Website Capability Discovery Engine.

Discovers application capabilities directly from live evidence (DOM, routes,
interactive elements, network traces) across diverse website archetypes:
- Informational & static websites
- Portfolio & agency websites
- Documentation websites
- Form-driven portals
- Single-page applications (SPAs)
- E-commerce stores
- Enterprise interactive web applications

Strictly suppresses false positives: capabilities are never assumed without
supporting evidence, and confidence thresholds govern discovery without granting
unrestricted execution permissions.
"""
from __future__ import annotations

from html.parser import HTMLParser
import re
from typing import Any
from urllib.parse import urljoin, urlparse

from qa_agent.core.models import (
    ALL_CAPABILITY_TYPES,
    ApplicationCapabilityProfile,
    CapabilityType,
    DiscoveredCapability,
    PageSnapshot,
)
from qa_agent.logic.safety import same_origin


# ---------------------------------------------------------------------------
# HTML Parser to construct PageSnapshot from raw HTML (for fixtures & offline)
# ---------------------------------------------------------------------------

class _HTMLSnapshotExtractor(HTMLParser):
    """Robust HTMLParser that populates PageSnapshot from HTML content."""

    def __init__(self, base_url: str = "http://localhost/") -> None:
        super().__init__()
        self.base_url = base_url
        self.title = ""
        self.links: list[str] = []
        self.nav_links: list[str] = []
        self.headings: list[str] = []
        self.images: list[dict[str, str]] = []
        self.inputs: list[dict[str, str]] = []
        self.file_inputs: list[dict[str, str]] = []
        self.forms_detail: list[dict[str, Any]] = []
        self.buttons_count: int = 0
        self.has_main: bool = False
        self.context_flags: list[str] = []
        self.interactive_elements: list[dict[str, Any]] = []

        # Internal state tracking
        self._in_title = False
        self._in_heading = False
        self._curr_heading_text: list[str] = []
        self._nav_depth = 0
        self._curr_form: dict[str, Any] | None = None
        self._curr_label_for: str = ""
        self._curr_label_text: list[str] = []
        self._labels_by_for: dict[str, str] = {}
        self._dom_tags: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_dict = {k.lower(): (v or "") for k, v in attrs}
        classes = attr_dict.get("class", "").lower().split()
        tag_id = attr_dict.get("id", "").lower()
        role = attr_dict.get("role", "").lower()

        self._dom_tags.append(tag)

        # Main landmark
        if tag == "main" or role == "main":
            self.has_main = True

        # Navigation containers
        if tag == "nav" or role == "navigation" or any("nav" in c or "navbar" in c or "sidebar" in c for c in classes):
            self._nav_depth += 1

        # Title
        if tag == "title":
            self._in_title = True

        # Headings
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._in_heading = True
            self._curr_heading_text = []

        # Labels
        if tag == "label":
            self._curr_label_for = attr_dict.get("for", "")
            self._curr_label_text = []

        # Links
        if tag == "a":
            href = attr_dict.get("href", "").strip()
            if href and not href.startswith("javascript:") and not href.startswith("#"):
                resolved = urljoin(self.base_url, href)
                self.links.append(resolved)
                if self._nav_depth > 0:
                    self.nav_links.append(resolved)
            elif href.startswith("#") and len(href) > 1:
                # Internal hash route or anchor
                resolved = urljoin(self.base_url, href)
                self.links.append(resolved)
                if self._nav_depth > 0:
                    self.nav_links.append(resolved)

        # Buttons & Interactive Actions
        if tag == "button" or role == "button" or (tag == "input" and attr_dict.get("type", "").lower() in ("button", "submit")):
            self.buttons_count += 1
            btn_info = {
                "type": "button",
                "id": tag_id,
                "classes": classes,
                "role": role,
                "aria_haspopup": attr_dict.get("aria-haspopup", ""),
            }
            self.interactive_elements.append(btn_info)
            if self._curr_form is not None and attr_dict.get("type", "").lower() in ("submit", ""):
                self._curr_form["has_submit"] = True

        # Forms
        if tag == "form":
            self._curr_form = {
                "action": attr_dict.get("action", ""),
                "method": attr_dict.get("method", "get").lower(),
                "has_csrf_token": False,
                "input_count": 0,
                "has_submit": False,
                "id": attr_dict.get("id", ""),
            }

        # Inputs
        if tag in ("input", "textarea", "select"):
            inp_type = attr_dict.get("type", tag).lower()
            name = attr_dict.get("name", "")
            inp_id = attr_dict.get("id", "")
            required = "true" if "required" in attr_dict or attr_dict.get("required") == "true" else "false"
            placeholder = attr_dict.get("placeholder", "")

            inp_info = {
                "name": name,
                "id": inp_id,
                "type": inp_type,
                "required": required,
                "placeholder": placeholder,
                "label": "",
            }
            self.inputs.append(inp_info)

            if inp_type == "file":
                self.file_inputs.append(inp_info)

            if self._curr_form is not None:
                if inp_type != "hidden":
                    self._curr_form["input_count"] += 1
                if inp_type == "hidden" and any(t in name.lower() or t in inp_id.lower() for t in ("csrf", "token", "nonce")):
                    self._curr_form["has_csrf_token"] = True

        # Images
        if tag == "img":
            src = attr_dict.get("src", "")
            alt = attr_dict.get("alt", "")
            self.images.append({"src": src, "alt": alt})

        # Metric cards & dashboard panels
        if any("metric" in c for c in classes) or "metric" in tag_id or any("card" in c for c in classes):
            self.interactive_elements.append({"type": "metric_card", "id": tag_id, "classes": classes})

        # Interactive Widgets: Tabs, Modals, Accordions, Grids, SPA markers
        if role == "tab" or "tab" in classes:
            self.interactive_elements.append({"type": "tab", "id": tag_id, "role": role})
        if tag == "dialog" or role == "dialog" or "modal" in classes:
            self.interactive_elements.append({"type": "dialog", "id": tag_id, "open": "open" in attr_dict})
            self.context_flags.append("dialog_present")
        if tag == "table" or role == "grid" or "data-table" in classes:
            self.interactive_elements.append({"type": "table", "id": tag_id, "role": role})
        if "gallery" in classes or tag == "figure":
            self.interactive_elements.append({"type": "gallery_item", "id": tag_id})

        # E-commerce hints in DOM attributes
        if any("cart" in c or "basket" in c for c in classes) or "cart" in tag_id or "basket" in tag_id:
            self.interactive_elements.append({"type": "cart_indicator", "id": tag_id, "classes": classes})
        if any("checkout" in c for c in classes) or "checkout" in tag_id:
            self.interactive_elements.append({"type": "checkout_indicator", "id": tag_id, "classes": classes})

        # SPA indicators in DOM
        if tag_id in ("root", "app", "app-root") or "data-reactroot" in attr_dict or "ng-version" in attr_dict or tag == "app-root":
            self.context_flags.append("spa_root_detected")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._in_heading = False
            heading_str = " ".join(self._curr_heading_text).strip()
            if heading_str:
                self.headings.append(heading_str)
        if tag == "label":
            label_text = " ".join(self._curr_label_text).strip()
            if self._curr_label_for and label_text:
                self._labels_by_for[self._curr_label_for] = label_text
            self._curr_label_for = ""
        if tag in ("nav", "header") or self._nav_depth > 0:
            if tag == "nav":
                self._nav_depth = max(0, self._nav_depth - 1)
        if tag == "form" and self._curr_form is not None:
            self.forms_detail.append(self._curr_form)
            self._curr_form = None

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        if self._in_heading:
            self._curr_heading_text.append(data.strip())
        if self._curr_label_for:
            self._curr_label_text.append(data.strip())

    def finish(self) -> None:
        # Match labels to inputs
        for inp in self.inputs:
            inp_id = inp.get("id")
            if inp_id and inp_id in self._labels_by_for:
                inp["label"] = self._labels_by_for[inp_id]


def snapshot_from_html(html_content: str, url: str = "http://localhost/") -> PageSnapshot:
    """Parse raw HTML content into a structured PageSnapshot for offline analysis."""
    parser = _HTMLSnapshotExtractor(base_url=url)
    parser.feed(html_content)
    parser.finish()

    return PageSnapshot(
        url=url,
        title=parser.title.strip(),
        status=200,
        links=parser.links,
        forms=len(parser.forms_detail),
        buttons=parser.buttons_count,
        inputs=parser.inputs,
        images=parser.images,
        headings=parser.headings,
        has_main_landmark=parser.has_main,
        nav_links=parser.nav_links,
        file_inputs=parser.file_inputs,
        forms_detail=parser.forms_detail,
        interactive_elements=parser.interactive_elements,
        context_flags=parser.context_flags,
    )


# ---------------------------------------------------------------------------
# Capability Discovery Engine
# ---------------------------------------------------------------------------

def is_search_input(inp: dict[str, str]) -> bool:
    """Determine whether an input element represents a genuine search control.

    Uses exact normalized tokens, semantic types, and word boundaries to prevent
    overly broad substring matching against ordinary business fields
    (e.g., request_id, quantity, question_text, customer_name, email_address).
    """
    inp_type = (inp.get("type") or "").strip().lower()
    if inp_type == "search":
        return True

    name = (inp.get("name") or "").strip().lower()
    inp_id = (inp.get("id") or "").strip().lower()
    placeholder = (inp.get("placeholder") or "").strip().lower()
    label = (inp.get("label") or "").strip().lower()

    # 1. Exact normalized name tokens commonly used for search queries
    if name in {"q", "query", "search", "krypton-search", "searchquery", "search_query"}:
        return True

    # 2. Delimited name tokens (split by underscore, hyphen, space, dot)
    name_tokens = set(re.split(r"[_\-\s.]+", name))
    if "search" in name_tokens or (name_tokens == {"q"} or name_tokens == {"query"}):
        return True

    # 3. Delimited ID tokens
    id_tokens = set(re.split(r"[_\-\s.]+", inp_id))
    if "search" in id_tokens:
        return True

    # 4. Whole-word placeholder check (e.g. 'Search documentation', 'Search products')
    if re.search(r"\bsearch\b", placeholder) or re.search(r"\bfind\b", placeholder):
        if not any(k in placeholder for k in ("customer", "order", "invoice", "record", "request", "quantity", "question")):
            return True
        elif inp_type in ("text", ""):
            return True

    # 5. Label containing explicit search instruction
    if re.search(r"\bsearch\b", label):
        return True

    return False


class CapabilityDiscoveryEngine:
    """Discovers, validates, and profiles application capabilities from live evidence."""

    def __init__(self, base_url: str = "") -> None:
        self.base_url = base_url

    def discover_capabilities(
        self,
        snapshot: PageSnapshot,
        existing_profile: ApplicationCapabilityProfile | None = None,
    ) -> ApplicationCapabilityProfile:
        """Analyze a page snapshot and construct or refine an ApplicationCapabilityProfile."""
        profile = existing_profile or ApplicationCapabilityProfile(base_url=snapshot.url or self.base_url)

        if snapshot.url and snapshot.url not in profile.discovered_routes:
            profile.discovered_routes.append(snapshot.url)

        # 1. Discover individual capabilities with evidence and confidence
        self._discover_navigation(snapshot, profile)
        self._discover_links(snapshot, profile)
        self._discover_content_sections(snapshot, profile)
        self._discover_media_gallery(snapshot, profile)
        self._discover_input_forms(snapshot, profile)
        self._discover_search_engine(snapshot, profile)
        self._discover_authentication(snapshot, profile)
        self._discover_data_tables(snapshot, profile)
        self._discover_interactive_widgets(snapshot, profile)
        self._discover_ecommerce(snapshot, profile)
        self._discover_dashboard_panels(snapshot, profile)

        # 2. Count interactive elements
        profile.total_interactive_elements = (
            len(snapshot.inputs)
            + snapshot.buttons
            + len(snapshot.links)
            + len(snapshot.interactive_elements)
        )

        # 3. Detect SPA architecture (as an orthogonal technical attribute)
        is_spa, spa_conf, spa_indicators = self.detect_spa_architecture(snapshot, profile)
        profile.is_spa = is_spa
        profile.spa_confidence = spa_conf
        profile.spa_indicators = spa_indicators

        # 4. Classify website category based on evidence distribution
        primary_cat, confidences = self.classify_application(profile)
        profile.primary_category = primary_cat
        profile.category_confidences = confidences

        # 5. Determine read-only workflow suitability
        has_forms = profile.has_capability(CapabilityType.INPUT_FORMS, min_confidence=0.7)
        has_cart = profile.has_capability(CapabilityType.SHOPPING_CART, min_confidence=0.6)
        profile.read_only_suitable = (not has_cart) and (not has_forms or len(snapshot.inputs) <= 1)

        return profile

    def update_profile(
        self,
        profile: ApplicationCapabilityProfile,
        snapshot: PageSnapshot,
    ) -> ApplicationCapabilityProfile:
        """Incrementally update an existing capability profile with evidence from a new page."""
        return self.discover_capabilities(snapshot, existing_profile=profile)

    # -----------------------------------------------------------------------
    # Evidence Extractors for Specific Capabilities
    # -----------------------------------------------------------------------

    def _discover_navigation(self, snapshot: PageSnapshot, profile: ApplicationCapabilityProfile) -> None:
        evidence: list[str] = []
        conf = 0.0

        if snapshot.nav_links:
            evidence.append(f"Found {len(snapshot.nav_links)} links inside navigation landmark")
            conf = 0.95
        elif any("/" in l for l in snapshot.links):
            # General links present
            evidence.append(f"Found {len(snapshot.links)} anchor links across page")
            conf = min(0.80, 0.40 + (len(snapshot.links) * 0.05))

        if conf >= 0.50:
            profile.update_capability(DiscoveredCapability(
                capability_type=CapabilityType.NAVIGATION_MENU.value,
                confidence=conf,
                evidence_sources=evidence,
                discovered_at_url=snapshot.url,
                attributes={"nav_link_count": len(snapshot.nav_links)},
            ))

    def _discover_links(self, snapshot: PageSnapshot, profile: ApplicationCapabilityProfile) -> None:
        base = profile.base_url or snapshot.url
        internal_links: list[str] = []
        external_links: list[str] = []

        for link in snapshot.links:
            if not link:
                continue
            if base and same_origin(base, link):
                internal_links.append(link)
            elif link.startswith("http://") or link.startswith("https://"):
                external_links.append(link)
            elif link.startswith("/") or link.startswith("#"):
                internal_links.append(link)

        if internal_links:
            conf = min(1.0, 0.50 + len(internal_links) * 0.08)
            profile.update_capability(DiscoveredCapability(
                capability_type=CapabilityType.INTERNAL_LINKS.value,
                confidence=round(conf, 3),
                evidence_sources=[f"Identified {len(internal_links)} internal same-origin links"],
                discovered_at_url=snapshot.url,
                attributes={"internal_link_count": len(internal_links), "samples": internal_links[:5]},
            ))

        if external_links:
            conf = min(1.0, 0.60 + len(external_links) * 0.05)
            profile.update_capability(DiscoveredCapability(
                capability_type=CapabilityType.EXTERNAL_LINKS.value,
                confidence=round(conf, 3),
                evidence_sources=[f"Identified {len(external_links)} external links with cross-origin boundaries"],
                discovered_at_url=snapshot.url,
                attributes={"external_link_count": len(external_links), "samples": external_links[:3]},
            ))

    def _discover_content_sections(self, snapshot: PageSnapshot, profile: ApplicationCapabilityProfile) -> None:
        evidence: list[str] = []
        conf = 0.0

        if snapshot.has_main_landmark:
            evidence.append("Semantic <main> landmark present")
            conf += 0.40
        if snapshot.headings:
            evidence.append(f"Heading hierarchy with {len(snapshot.headings)} headings: {snapshot.headings[:3]}")
            conf += min(0.55, 0.25 + max(0, len(snapshot.headings) - 1) * 0.10)

        if conf >= 0.40:
            profile.update_capability(DiscoveredCapability(
                capability_type=CapabilityType.CONTENT_SECTIONS.value,
                confidence=min(1.0, round(conf, 3)),
                evidence_sources=evidence,
                discovered_at_url=snapshot.url,
                attributes={"heading_count": len(snapshot.headings), "headings_sample": snapshot.headings[:5]},
            ))

    def _discover_media_gallery(self, snapshot: PageSnapshot, profile: ApplicationCapabilityProfile) -> None:
        gallery_widgets = [el for el in snapshot.interactive_elements if el.get("type") == "gallery_item"]
        img_count = len(snapshot.images)

        if gallery_widgets or img_count >= 3:
            conf = 0.90 if gallery_widgets else min(0.85, 0.40 + img_count * 0.10)
            evidence = []
            if gallery_widgets:
                evidence.append(f"Detected {len(gallery_widgets)} explicit gallery/figure items in DOM")
            if img_count:
                evidence.append(f"Detected {img_count} image elements with structured alt descriptions")

            profile.update_capability(DiscoveredCapability(
                capability_type=CapabilityType.MEDIA_GALLERY.value,
                confidence=round(conf, 3),
                evidence_sources=evidence,
                discovered_at_url=snapshot.url,
                attributes={"image_count": img_count, "gallery_items": len(gallery_widgets)},
            ))

    def _discover_input_forms(self, snapshot: PageSnapshot, profile: ApplicationCapabilityProfile) -> None:
        # Separate search inputs and login inputs from general business / inquiry forms
        non_search_inputs = [
            inp for inp in snapshot.inputs
            if inp.get("type") not in ("hidden",)
            and not is_search_input(inp)
        ]

        # Pure search forms must NOT trigger general INPUT_FORMS capability!
        if len(non_search_inputs) >= 1:
            is_pure_login = len(non_search_inputs) == 1 and non_search_inputs[0].get("type") == "password"
            if not is_pure_login:
                conf = 0.95 if (snapshot.forms > 0 and len(non_search_inputs) >= 2) else 0.75
                if snapshot.forms > 0 or len(non_search_inputs) >= 2:
                    evidence = [f"Found {snapshot.forms} form container(s) with {len(non_search_inputs)} business input control(s)"]
                    if snapshot.file_inputs:
                        evidence.append(f"Found {len(snapshot.file_inputs)} file upload field(s)")

                    profile.update_capability(DiscoveredCapability(
                        capability_type=CapabilityType.INPUT_FORMS.value,
                        confidence=conf,
                        evidence_sources=evidence,
                        discovered_at_url=snapshot.url,
                        attributes={
                            "form_count": snapshot.forms,
                            "input_count": len(non_search_inputs),
                            "has_file_upload": len(snapshot.file_inputs) > 0,
                            "fields": [inp.get("name") or inp.get("id") for inp in non_search_inputs[:6]],
                        },
                    ))

    def _discover_search_engine(self, snapshot: PageSnapshot, profile: ApplicationCapabilityProfile) -> None:
        search_inputs = [
            inp for inp in snapshot.inputs
            if is_search_input(inp)
        ]

        if search_inputs:
            search_form = next(
                (f for f in snapshot.forms_detail if any(k in str(f.get("action", "")).lower() for k in ("search", "query")) or f.get("method") == "get"),
                None,
            )
            search_method = search_form.get("method", "get") if search_form else "get"
            search_action = search_form.get("action", "") if search_form else ""
            evidence = [f"Identified search input element: {search_inputs[0].get('name') or search_inputs[0].get('id')} ({search_inputs[0].get('placeholder')})"]
            profile.update_capability(DiscoveredCapability(
                capability_type=CapabilityType.SEARCH_ENGINE.value,
                confidence=0.90,
                evidence_sources=evidence,
                discovered_at_url=snapshot.url,
                attributes={
                    "search_selector": search_inputs[0].get("id") or search_inputs[0].get("name"),
                    "method": search_method,
                    "action": search_action,
                },
            ))

    def _discover_authentication(self, snapshot: PageSnapshot, profile: ApplicationCapabilityProfile) -> None:
        # Strict evidence required: password inputs, login links, or session logout controls
        has_password = any(inp.get("type") == "password" for inp in snapshot.inputs)
        auth_links = [
            link for link in snapshot.links
            if any(term in link.lower() for term in ("/login", "/signin", "/auth", "/sign-in", "#/login"))
        ]
        logout_controls = [
            btn for btn in snapshot.interactive_elements
            if "logout" in str(btn.get("id", "")).lower() or "sign out" in str(btn).lower()
        ]

        evidence: list[str] = []
        conf = 0.0

        if has_password:
            evidence.append("Direct password input field detected in DOM")
            conf = 0.95
        elif auth_links:
            evidence.append(f"Explicit authentication navigation link discovered: {auth_links[0]}")
            conf = 0.85
        elif logout_controls or snapshot.auth_status == "authenticated":
            evidence.append("Active session indicator / logout action detected")
            conf = 0.90

        if conf >= 0.60:
            profile.update_capability(DiscoveredCapability(
                capability_type=CapabilityType.AUTHENTICATION.value,
                confidence=conf,
                evidence_sources=evidence,
                discovered_at_url=snapshot.url,
                attributes={"has_password_field": has_password, "auth_url_sample": auth_links[0] if auth_links else ""},
            ))

    def _discover_data_tables(self, snapshot: PageSnapshot, profile: ApplicationCapabilityProfile) -> None:
        tables = [el for el in snapshot.interactive_elements if el.get("type") == "table"]
        if tables:
            profile.update_capability(DiscoveredCapability(
                capability_type=CapabilityType.DATA_TABLES.value,
                confidence=0.92,
                evidence_sources=[f"Found {len(tables)} structured data table or grid element(s)"],
                discovered_at_url=snapshot.url,
                attributes={"table_count": len(tables)},
            ))

    def _discover_interactive_widgets(self, snapshot: PageSnapshot, profile: ApplicationCapabilityProfile) -> None:
        widgets = [el for el in snapshot.interactive_elements if el.get("type") in ("tab", "dialog", "accordion")]
        if widgets or "dialog_present" in snapshot.context_flags:
            evidence = [f"Discovered {len(widgets)} rich ARIA interactive control(s) (tabs/dialogs)"]
            profile.update_capability(DiscoveredCapability(
                capability_type=CapabilityType.INTERACTIVE_WIDGETS.value,
                confidence=0.88,
                evidence_sources=evidence,
                discovered_at_url=snapshot.url,
                attributes={"widget_types": list({w.get("type") for w in widgets})},
            ))

    def _discover_ecommerce(self, snapshot: PageSnapshot, profile: ApplicationCapabilityProfile) -> None:
        # Strict validation: requires cart elements or checkout paths
        cart_elements = [el for el in snapshot.interactive_elements if el.get("type") == "cart_indicator"]
        checkout_elements = [el for el in snapshot.interactive_elements if el.get("type") == "checkout_indicator"]

        cart_links = [
            link for link in snapshot.links
            if any(k in link.lower() for k in ("/cart", "/basket", "#/basket", "#/cart"))
        ]
        checkout_links = [
            link for link in snapshot.links
            if any(k in link.lower() for k in ("/checkout", "#/checkout"))
        ]

        # 1. Shopping Cart Discovery
        cart_evidence: list[str] = []
        cart_conf = 0.0

        if cart_elements and cart_links:
            cart_evidence.append(f"Discovered both cart DOM element and cart route ({cart_links[0]})")
            cart_conf = 0.95
        elif cart_elements:
            cart_evidence.append("Discovered shopping cart icon/badge element in DOM")
            cart_conf = 0.85
        elif cart_links:
            cart_evidence.append(f"Discovered shopping cart route: {cart_links[0]}")
            cart_conf = 0.80

        if cart_conf >= 0.60:
            profile.update_capability(DiscoveredCapability(
                capability_type=CapabilityType.SHOPPING_CART.value,
                confidence=cart_conf,
                evidence_sources=cart_evidence,
                discovered_at_url=snapshot.url,
                attributes={"cart_routes": cart_links},
            ))

        # 2. Checkout Flow Discovery (requires supporting cart evidence or checkout route)
        checkout_evidence: list[str] = []
        checkout_conf = 0.0

        if checkout_links and (cart_conf >= 0.60 or checkout_elements):
            checkout_evidence.append(f"Discovered checkout route ({checkout_links[0]}) paired with shopping cart")
            checkout_conf = 0.90
        elif checkout_elements and cart_conf >= 0.60:
            checkout_evidence.append("Discovered checkout trigger button associated with active cart")
            checkout_conf = 0.85

        if checkout_conf >= 0.60:
            profile.update_capability(DiscoveredCapability(
                capability_type=CapabilityType.CHECKOUT_FLOW.value,
                confidence=checkout_conf,
                evidence_sources=checkout_evidence,
                discovered_at_url=snapshot.url,
                attributes={"checkout_routes": checkout_links},
            ))

    def _discover_dashboard_panels(self, snapshot: PageSnapshot, profile: ApplicationCapabilityProfile) -> None:
        has_metrics = any("metric" in str(el).lower() or "card" in str(el).lower() for el in snapshot.interactive_elements)
        is_dashboard_route = any("dashboard" in r.lower() or "telemetry" in r.lower() for r in (snapshot.links + [snapshot.url]))

        if has_metrics and is_dashboard_route:
            profile.update_capability(DiscoveredCapability(
                capability_type=CapabilityType.DASHBOARD_PANELS.value,
                confidence=0.85,
                evidence_sources=["Identified metric panels and monitoring telemetry view"],
                discovered_at_url=snapshot.url,
            ))

    # -----------------------------------------------------------------------
    # SPA Technical Architecture Detection
    # -----------------------------------------------------------------------

    def detect_spa_architecture(
        self,
        snapshot: PageSnapshot,
        profile: ApplicationCapabilityProfile | None = None,
    ) -> tuple[bool, float, list[str]]:
        """Identify if target site operates as a Single-Page Application (SPA)."""
        indicators: list[str] = []
        score = 0.0

        # Check hash routing across links or current URL
        hash_routes = [l for l in (snapshot.links + [snapshot.url]) if "#/" in l]
        if hash_routes:
            indicators.append(f"Hash-based client routing detected: {hash_routes[0]}")
            score += 0.50

        # Check DOM mount points & framework attributes
        if "spa_root_detected" in snapshot.context_flags:
            indicators.append("SPA root element (e.g., #root, #app, <app-root>, data-reactroot) detected")
            score += 0.40

        # Check framework scripts in API/resource traces
        spa_bundle_patterns = (r"vendor\.", r"main\.", r"chunk\.", r"bundle\.", r"react", r"angular", r"vue", r"next")
        for api_url in (snapshot.api_urls + snapshot.failed_requests):
            if any(re.search(pat, api_url, re.IGNORECASE) for pat in spa_bundle_patterns):
                indicators.append(f"Single-page bundle script referenced: {api_url}")
                score += 0.20
                break

        # Check if previous profile also had SPA evidence
        if profile and profile.is_spa:
            score = max(score, profile.spa_confidence)
            indicators = list(dict.fromkeys(profile.spa_indicators + indicators))

        confidence = min(1.0, round(score, 3))
        is_spa = confidence >= 0.50
        return is_spa, confidence, indicators

    # -----------------------------------------------------------------------
    # Multi-Label Application Categorization
    # -----------------------------------------------------------------------

    def classify_application(self, profile: ApplicationCapabilityProfile) -> tuple[str, dict[str, float]]:
        """Classify website into multi-label category confidences."""
        has_nav = profile.has_capability(CapabilityType.NAVIGATION_MENU, 0.6)
        has_content = profile.has_capability(CapabilityType.CONTENT_SECTIONS, 0.6)
        has_media = profile.has_capability(CapabilityType.MEDIA_GALLERY, 0.6)
        has_forms = profile.has_capability(CapabilityType.INPUT_FORMS, 0.6)
        has_search = profile.has_capability(CapabilityType.SEARCH_ENGINE, 0.6)
        has_auth = profile.has_capability(CapabilityType.AUTHENTICATION, 0.6)
        has_cart = profile.has_capability(CapabilityType.SHOPPING_CART, 0.6)
        has_checkout = profile.has_capability(CapabilityType.CHECKOUT_FLOW, 0.6)
        has_tables = profile.has_capability(CapabilityType.DATA_TABLES, 0.6)
        has_dashboards = profile.has_capability(CapabilityType.DASHBOARD_PANELS, 0.6)

        scores: dict[str, float] = {
            "informational": 0.0,
            "portfolio": 0.0,
            "documentation": 0.0,
            "form_driven": 0.0,
            "e_commerce": 0.0,
            "web_application": 0.0,
        }

        # 1. E-Commerce: Strongly driven by shopping cart and checkout
        if has_cart or has_checkout:
            cart_conf = (profile.get_capability(CapabilityType.SHOPPING_CART).confidence if has_cart else 0.0)
            checkout_conf = (profile.get_capability(CapabilityType.CHECKOUT_FLOW).confidence if has_checkout else 0.0)
            scores["e_commerce"] = round(min(1.0, (cart_conf * 0.6) + (checkout_conf * 0.4)), 3)
        else:
            scores["e_commerce"] = 0.0  # Zero probability if neither cart nor checkout exists!

        # 2. Documentation: Driven by search, content sections, tables, absence of cart
        if has_content and not has_cart:
            doc_score = 0.35
            if has_search:
                doc_score += 0.35
            if has_tables:
                doc_score += 0.15
            if has_nav:
                doc_score += 0.15
            scores["documentation"] = round(min(1.0, doc_score), 3)

        # 3. Portfolio: Driven by media gallery, absence of cart, light inquiry form
        if has_media and not has_cart:
            port_score = 0.45
            media_cap = profile.get_capability(CapabilityType.MEDIA_GALLERY)
            if media_cap and media_cap.attributes.get("gallery_items", 0) > 0:
                port_score += 0.35
            if has_forms:
                port_score += 0.10  # Contact form typical on portfolios
            scores["portfolio"] = round(min(1.0, port_score), 3)

        # 4. Form-Driven: Dominated by input forms with multiple fields, absence of cart
        if has_forms and not has_cart:
            forms_cap = profile.get_capability(CapabilityType.INPUT_FORMS)
            input_cnt = forms_cap.attributes.get("input_count", 0) if forms_cap else 0
            if input_cnt >= 4:
                scores["form_driven"] = round(min(1.0, 0.60 + (input_cnt * 0.05)), 3)
            else:
                scores["form_driven"] = 0.45

        # 5. Web Application: Driven by auth, dashboards, tables, widgets
        if has_auth or has_dashboards or has_tables:
            app_score = 0.0
            if has_auth:
                app_score += 0.40
            if has_dashboards:
                app_score += 0.35
            if has_tables:
                app_score += 0.20
            scores["web_application"] = round(min(1.0, app_score), 3)

        # 6. Informational: Content, absence of transactions, auth, and complex forms
        if has_content and not has_cart:
            info_score = 0.35
            if has_nav:
                info_score += 0.25
            if not has_forms:
                info_score += 0.25
            if not has_auth:
                info_score += 0.15
            scores["informational"] = round(min(1.0, info_score), 3)

        # Determine primary category (highest score, must be >= 0.45, otherwise 'generic_web')
        # Tie-breaker prioritizes specialized archetypes over generic informational
        category_precedence = {
            "e_commerce": 6,
            "web_application": 5,
            "documentation": 4,
            "form_driven": 3,
            "portfolio": 2,
            "informational": 1,
            "generic_web": 0,
        }
        sorted_cats = sorted(
            scores.items(),
            key=lambda item: (item[1], category_precedence.get(item[0], 0)),
            reverse=True,
        )
        primary_category = sorted_cats[0][0] if sorted_cats[0][1] >= 0.45 else "generic_web"

        return primary_category, scores
