"""Unit and integration test suite for Phase 7.3.2: Universal Website Capability Discovery Engine.

Validates:
1. CapabilityType enum and DiscoveredCapability dataclass serialization.
2. ApplicationCapabilityProfile initial states, unknown tracking, and update semantics.
3. Accurate capability discovery and classification across 6 distinct website archetypes:
   - Static informational website
   - Portfolio agency website
   - Documentation website
   - Form-driven municipal portal
   - E-commerce gear store
   - Interactive Single-Page Application (SPA)
4. Strict false-positive suppression (no hallucinated cart/auth on static sites).
5. Incremental profile evolution as new pages are discovered.
6. Serialization / deserialization roundtrip integrity.
7. Backward compatibility with existing models (WorkflowDefinition, WorkflowStep, RunRequest).
"""
from __future__ import annotations

from pathlib import Path
import pytest

from qa_agent.core.models import (
    ALL_CAPABILITY_TYPES,
    ApplicationCapabilityProfile,
    CapabilityType,
    Credentials,
    DiscoveredCapability,
    PageSnapshot,
    RunRequest,
    TestCase,
    WorkflowDefinition,
    WorkflowStep,
)
from qa_agent.logic.capability_discovery import (
    CapabilityDiscoveryEngine,
    snapshot_from_html,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "html"


# ===========================================================================
# 1. Model & Data Structure Tests
# ===========================================================================

def test_capability_type_enum():
    """Verify all 13 core capability types are represented."""
    assert len(CapabilityType) == 13
    assert CapabilityType.NAVIGATION_MENU.value == "navigation_menu"
    assert CapabilityType.INTERNAL_LINKS.value == "internal_links"
    assert CapabilityType.EXTERNAL_LINKS.value == "external_links"
    assert CapabilityType.CONTENT_SECTIONS.value == "content_sections"
    assert CapabilityType.MEDIA_GALLERY.value == "media_gallery"
    assert CapabilityType.INPUT_FORMS.value == "input_forms"
    assert CapabilityType.SEARCH_ENGINE.value == "search_engine"
    assert CapabilityType.AUTHENTICATION.value == "authentication"
    assert CapabilityType.DASHBOARD_PANELS.value == "dashboard_panels"
    assert CapabilityType.DATA_TABLES.value == "data_tables"
    assert CapabilityType.INTERACTIVE_WIDGETS.value == "interactive_widgets"
    assert CapabilityType.SHOPPING_CART.value == "shopping_cart"
    assert CapabilityType.CHECKOUT_FLOW.value == "checkout_flow"
    assert len(ALL_CAPABILITY_TYPES) == 13


def test_discovered_capability_serialization():
    """Verify DiscoveredCapability serializes and deserializes accurately."""
    cap = DiscoveredCapability(
        capability_type=CapabilityType.SEARCH_ENGINE.value,
        confidence=0.88,
        evidence_sources=["<input type='search'> detected", "Search form on /docs"],
        discovered_at_url="http://localhost:3000/docs",
        attributes={"search_selector": "#search-box"},
        requires_auth=False,
    )
    d = cap.to_dict()
    assert d["capability_type"] == "search_engine"
    assert d["confidence"] == 0.88
    assert len(d["evidence_sources"]) == 2
    assert d["attributes"]["search_selector"] == "#search-box"

    rebuilt = DiscoveredCapability.from_dict(d)
    assert rebuilt.capability_type == cap.capability_type
    assert rebuilt.confidence == cap.confidence
    assert rebuilt.evidence_sources == cap.evidence_sources
    assert rebuilt.attributes == cap.attributes
    assert rebuilt.requires_auth is False


def test_application_capability_profile_defaults():
    """Verify ApplicationCapabilityProfile starts with unknown capabilities."""
    profile = ApplicationCapabilityProfile(base_url="http://example.com")
    assert profile.primary_category == "generic_web"
    assert profile.is_spa is False
    assert len(profile.capabilities) == 0
    assert len(profile.unknown_capabilities) == 13
    assert profile.is_unknown(CapabilityType.AUTHENTICATION) is True
    assert profile.is_unknown(CapabilityType.SHOPPING_CART) is True
    assert profile.has_capability(CapabilityType.NAVIGATION_MENU) is False


# ===========================================================================
# 2. Archetype Fixture Discovery Tests
# ===========================================================================

def test_static_informational_fixture():
    """Verify static informational website receives zero auth/cart capabilities."""
    html = (FIXTURES_DIR / "static_informational.html").read_text(encoding="utf-8")
    snap = snapshot_from_html(html, url="http://localhost/institute")
    engine = CapabilityDiscoveryEngine(base_url="http://localhost")
    profile = engine.discover_capabilities(snap)

    # Classification
    assert profile.primary_category == "informational"
    assert profile.category_confidences["informational"] >= 0.80
    assert profile.is_spa is False
    assert profile.read_only_suitable is True

    # Validated Capabilities
    assert profile.has_capability(CapabilityType.NAVIGATION_MENU) is True
    assert profile.has_capability(CapabilityType.INTERNAL_LINKS) is True
    assert profile.has_capability(CapabilityType.EXTERNAL_LINKS) is True
    assert profile.has_capability(CapabilityType.CONTENT_SECTIONS) is True

    # Strict False-Positive Absence
    assert profile.has_capability(CapabilityType.AUTHENTICATION) is False
    assert profile.has_capability(CapabilityType.SHOPPING_CART) is False
    assert profile.has_capability(CapabilityType.CHECKOUT_FLOW) is False
    assert profile.has_capability(CapabilityType.INPUT_FORMS) is False
    assert profile.is_unknown(CapabilityType.AUTHENTICATION) is True


def test_portfolio_agency_fixture():
    """Verify portfolio site detects media gallery, light inquiry form, and zero cart."""
    html = (FIXTURES_DIR / "portfolio_agency.html").read_text(encoding="utf-8")
    snap = snapshot_from_html(html, url="http://localhost/aura")
    engine = CapabilityDiscoveryEngine(base_url="http://localhost")
    profile = engine.discover_capabilities(snap)

    assert profile.primary_category == "portfolio"
    assert profile.category_confidences["portfolio"] >= 0.85
    assert profile.is_spa is False

    # Capabilities
    assert profile.has_capability(CapabilityType.MEDIA_GALLERY) is True
    gallery_cap = profile.get_capability(CapabilityType.MEDIA_GALLERY)
    assert gallery_cap is not None
    assert gallery_cap.attributes["gallery_items"] >= 4

    assert profile.has_capability(CapabilityType.INPUT_FORMS) is True
    assert profile.has_capability(CapabilityType.NAVIGATION_MENU) is True

    # No shopping cart or authentication
    assert profile.has_capability(CapabilityType.SHOPPING_CART) is False
    assert profile.has_capability(CapabilityType.CHECKOUT_FLOW) is False
    assert profile.has_capability(CapabilityType.AUTHENTICATION) is False


def test_documentation_site_fixture():
    """Verify documentation site discovers search engine, data tables, and content hierarchy."""
    html = (FIXTURES_DIR / "documentation_site.html").read_text(encoding="utf-8")
    snap = snapshot_from_html(html, url="http://localhost/docs")
    engine = CapabilityDiscoveryEngine(base_url="http://localhost")
    profile = engine.discover_capabilities(snap)

    assert profile.primary_category == "documentation"
    assert profile.category_confidences["documentation"] >= 0.90
    assert profile.read_only_suitable is True

    # Capabilities
    assert profile.has_capability(CapabilityType.SEARCH_ENGINE) is True
    assert profile.has_capability(CapabilityType.DATA_TABLES) is True
    assert profile.has_capability(CapabilityType.CONTENT_SECTIONS) is True
    assert profile.has_capability(CapabilityType.NAVIGATION_MENU) is True

    # No shopping cart or authentication
    assert profile.has_capability(CapabilityType.SHOPPING_CART) is False
    assert profile.has_capability(CapabilityType.AUTHENTICATION) is False


def test_form_driven_portal_fixture():
    """Verify form-driven portal discovers multi-input form with file upload and tables."""
    html = (FIXTURES_DIR / "form_driven_portal.html").read_text(encoding="utf-8")
    snap = snapshot_from_html(html, url="http://localhost/portal")
    engine = CapabilityDiscoveryEngine(base_url="http://localhost")
    profile = engine.discover_capabilities(snap)

    assert profile.primary_category == "form_driven"
    assert profile.category_confidences["form_driven"] >= 0.90
    assert profile.read_only_suitable is False

    # Capabilities
    assert profile.has_capability(CapabilityType.INPUT_FORMS) is True
    form_cap = profile.get_capability(CapabilityType.INPUT_FORMS)
    assert form_cap is not None
    assert form_cap.attributes["has_file_upload"] is True
    assert form_cap.attributes["input_count"] >= 5

    assert profile.has_capability(CapabilityType.DATA_TABLES) is True
    assert profile.has_capability(CapabilityType.NAVIGATION_MENU) is True

    # No shopping cart
    assert profile.has_capability(CapabilityType.SHOPPING_CART) is False
    assert profile.has_capability(CapabilityType.CHECKOUT_FLOW) is False


def test_ecommerce_store_fixture():
    """Verify e-commerce store discovers cart, checkout, auth, and search engine."""
    html = (FIXTURES_DIR / "ecommerce_store.html").read_text(encoding="utf-8")
    snap = snapshot_from_html(html, url="http://localhost/store")
    engine = CapabilityDiscoveryEngine(base_url="http://localhost")
    profile = engine.discover_capabilities(snap)

    assert profile.primary_category == "e_commerce"
    assert profile.category_confidences["e_commerce"] >= 0.85
    assert profile.read_only_suitable is False

    # Capabilities
    assert profile.has_capability(CapabilityType.SHOPPING_CART) is True
    assert profile.has_capability(CapabilityType.CHECKOUT_FLOW) is True
    assert profile.has_capability(CapabilityType.AUTHENTICATION) is True
    assert profile.has_capability(CapabilityType.SEARCH_ENGINE) is True
    assert profile.has_capability(CapabilityType.NAVIGATION_MENU) is True


def test_interactive_spa_fixture():
    """Verify SPA architecture detection, tab widgets, metric panels, and active session."""
    html = (FIXTURES_DIR / "interactive_spa.html").read_text(encoding="utf-8")
    snap = snapshot_from_html(html, url="http://localhost/nexus")
    engine = CapabilityDiscoveryEngine(base_url="http://localhost")
    profile = engine.discover_capabilities(snap)

    # SPA Architecture Detection
    assert profile.is_spa is True
    assert profile.spa_confidence >= 0.85
    assert any("Hash-based client routing" in ind for ind in profile.spa_indicators)
    assert any("SPA root element" in ind for ind in profile.spa_indicators)

    # Classification
    assert profile.primary_category == "web_application"
    assert profile.category_confidences["web_application"] >= 0.85

    # Capabilities
    assert profile.has_capability(CapabilityType.INTERACTIVE_WIDGETS) is True
    assert profile.has_capability(CapabilityType.DASHBOARD_PANELS) is True
    assert profile.has_capability(CapabilityType.DATA_TABLES) is True
    assert profile.has_capability(CapabilityType.AUTHENTICATION) is True
    assert profile.has_capability(CapabilityType.NAVIGATION_MENU) is True

    # No shopping cart
    assert profile.has_capability(CapabilityType.SHOPPING_CART) is False


# ===========================================================================
# 3. False-Positive Suppression & Edge Cases
# ===========================================================================

def test_false_positive_suppression_prose_keywords():
    """Verify that prose text mentioning 'cart', 'buy', or 'login' without DOM evidence does NOT trigger capabilities."""
    html = """
    <!DOCTYPE html>
    <html>
    <head><title>Historical Article on Ancient Commerce</title></head>
    <body>
        <main>
            <h1>Ancient Trade Routes</h1>
            <p>Oxen pulled the wooden cart across the Silk Road. Traders did not login to verify payments.</p>
            <p>They would buy grains with bronze coins at the central checkout market station.</p>
            <button type="button">Read Next Section</button>
        </main>
    </body>
    </html>
    """
    snap = snapshot_from_html(html, url="http://localhost/history")
    engine = CapabilityDiscoveryEngine(base_url="http://localhost")
    profile = engine.discover_capabilities(snap)

    # Strict False-Positive suppression: neither cart nor auth should exist
    assert profile.has_capability(CapabilityType.SHOPPING_CART) is False
    assert profile.has_capability(CapabilityType.CHECKOUT_FLOW) is False
    assert profile.has_capability(CapabilityType.AUTHENTICATION) is False
    assert profile.primary_category == "informational"
    assert profile.category_confidences["e_commerce"] == 0.0


# ===========================================================================
# 4. Incremental Profile Updates Across Multiple Pages
# ===========================================================================

def test_incremental_profile_updates():
    """Verify that visiting multiple pages progressively enriches the capability profile."""
    engine = CapabilityDiscoveryEngine(base_url="http://localhost")

    # Page 1: Landing page with navigation and headings only
    p1_html = """
    <html><head><title>Company Home</title></head>
    <body><nav><a href="/">Home</a><a href="/products">Products</a><a href="/search">Search</a></nav>
    <main><h1>Welcome to Acme Corp</h1><p>Leader in Widgets.</p></main></body></html>
    """
    snap1 = snapshot_from_html(p1_html, url="http://localhost/")
    profile = engine.discover_capabilities(snap1)

    assert profile.has_capability(CapabilityType.NAVIGATION_MENU) is True
    assert profile.has_capability(CapabilityType.SEARCH_ENGINE) is False
    assert profile.is_unknown(CapabilityType.SEARCH_ENGINE) is True
    assert len(profile.discovered_routes) == 1

    # Page 2: Search page discovered
    p2_html = """
    <html><head><title>Search Catalog</title></head>
    <body><main><h1>Product Search</h1><input type="search" name="q" placeholder="Search catalog..."></main></body></html>
    """
    snap2 = snapshot_from_html(p2_html, url="http://localhost/search")
    profile = engine.update_profile(profile, snap2)

    assert profile.has_capability(CapabilityType.SEARCH_ENGINE) is True
    assert profile.is_unknown(CapabilityType.SEARCH_ENGINE) is False
    assert "http://localhost/search" in profile.discovered_routes
    assert len(profile.discovered_routes) == 2

    # Page 3: Media gallery page discovered
    p3_html = """
    <html><head><title>Visual Showcase</title></head>
    <body><main><h2>Project Gallery</h2>
    <div class="gallery">
        <figure><img src="/img1.jpg" alt="Widget Alpha"></figure>
        <figure><img src="/img2.jpg" alt="Widget Beta"></figure>
        <figure><img src="/img3.jpg" alt="Widget Gamma"></figure>
    </div>
    </main></body></html>
    """
    snap3 = snapshot_from_html(p3_html, url="http://localhost/gallery")
    profile = engine.update_profile(profile, snap3)

    assert profile.has_capability(CapabilityType.MEDIA_GALLERY) is True
    assert len(profile.discovered_routes) == 3


# ===========================================================================
# 5. Profile Serialization Roundtrip
# ===========================================================================

def test_profile_serialization_roundtrip():
    """Verify that complex profiles serialize and recover without information loss."""
    profile = ApplicationCapabilityProfile(
        primary_category="e_commerce",
        category_confidences={"e_commerce": 0.92, "web_application": 0.35},
        is_spa=True,
        spa_confidence=0.88,
        spa_indicators=["Hash-based client routing", "Angular app-root"],
        base_url="http://localhost:3000",
        discovered_routes=["http://localhost:3000/", "http://localhost:3000/#/basket"],
        total_interactive_elements=45,
        read_only_suitable=False,
    )
    profile.update_capability(DiscoveredCapability(
        capability_type=CapabilityType.SHOPPING_CART.value,
        confidence=0.95,
        evidence_sources=["Found cart badge with count", "Discovered /basket route"],
        discovered_at_url="http://localhost:3000/",
        attributes={"cart_routes": ["/#/basket"]},
    ))

    data = profile.to_dict()
    recovered = ApplicationCapabilityProfile.from_dict(data)

    assert recovered.primary_category == "e_commerce"
    assert recovered.is_spa is True
    assert recovered.spa_confidence == 0.88
    assert recovered.spa_indicators == ["Hash-based client routing", "Angular app-root"]
    assert recovered.discovered_routes == ["http://localhost:3000/", "http://localhost:3000/#/basket"]
    assert recovered.has_capability(CapabilityType.SHOPPING_CART) is True
    cart_cap = recovered.get_capability(CapabilityType.SHOPPING_CART)
    assert cart_cap is not None
    assert cart_cap.confidence == 0.95
    assert len(cart_cap.evidence_sources) == 2


# ===========================================================================
# 6. Backward Compatibility with Existing Models
# ===========================================================================

def test_backward_compatibility_existing_models():
    """Verify existing WorkflowDefinition, WorkflowStep, and RunRequest remain untouched."""
    # 1. WorkflowStep legacy construction
    step = WorkflowStep(action="click", selector="#btn-submit", value="test", expected_text="Success", url="/done")
    assert step.action == "click"
    assert step.selector == "#btn-submit"

    # 2. WorkflowDefinition legacy construction
    wf = WorkflowDefinition(name="checkout_flow", steps=[step], destructive=False)
    assert wf.name == "checkout_flow"
    assert len(wf.steps) == 1
    assert wf.destructive is False

    # 3. RunRequest with workflow_definitions
    req = RunRequest(
        url="http://localhost:3000",
        workflow_definitions=[wf],
    )
    assert req.url == "http://localhost:3000"
    assert len(req.workflow_definitions) == 1
    assert req.workflow_definitions[0].name == "checkout_flow"

    # 4. TestCase model construction
    tc = TestCase(id="TC-001", title="Test Availability")
    assert tc.id == "TC-001"
    assert tc.status == "pending"

