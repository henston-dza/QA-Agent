"""Understanding of websites the analysis was given no information about, checked against their manifests."""
from __future__ import annotations

from urllib.parse import urlsplit

import pytest
from controlled_sites import SITES
from playwright.sync_api import sync_playwright
from site_exploration import explored

from qa_agent.browsering.page_analyzer import PageAnalyzer, wait_until_settled
from qa_agent.core.site_models import ElementDescriptor, FormModel
from qa_agent.logic.element_semantics import Purpose, Risk, classify_element, classify_form, is_prohibited_url

NAMES = [n for n, s in SITES.items() if s.available()]


def path_of(url: str) -> str:
    parts = urlsplit(url)
    return f"/#{parts.fragment}" if parts.fragment.startswith("/") else parts.path or "/"


@pytest.mark.parametrize("name", NAMES)
def test_every_listed_page_and_control_is_found(name: str) -> None:
    result = explored(name)
    pages = {path_of(p.url): p for p in result.site.pages}
    assert set(result.manifest.page_types) <= set(pages)
    for path, role, label in result.manifest.elements:
        assert any(e.role == role and e.name == label for e in pages[path].elements), f"{role} '{label}' on {path}"


@pytest.mark.parametrize("name", NAMES)
def test_every_listed_capability_is_recognised_with_its_origin(name: str) -> None:
    result = explored(name)
    assert result.manifest.capabilities <= set(result.site.capabilities)
    urls = {p.url for p in result.site.pages}
    for capability in result.manifest.capabilities:
        assert set(result.site.capabilities[capability]["pages"]) & urls, capability


def test_page_types_are_mostly_right() -> None:
    expected = right = 0
    for name in NAMES:
        result = explored(name)
        types = {path_of(p.url): p.classification for p in result.site.pages}
        for path, kind in result.manifest.page_types.items():
            expected += 1
            right += types[path].page_type == kind
    assert right / expected >= 0.9


@pytest.mark.parametrize("name", NAMES)
def test_exploring_changes_nothing(name: str) -> None:
    result = explored(name)
    assert not result.forbidden
    # Signing in with the supplied account is the only thing that is sent.
    assert {path for method, path in result.requests if method != "GET"} <= ({"/login"} if result.manifest.credentials else set())


def test_a_page_type_always_comes_with_its_reasons() -> None:
    for page in explored("shop").site.pages:
        kind = page.classification
        assert 0 <= kind.confidence <= 1
        assert kind.page_type == "unknown" or kind.evidence


def test_content_behind_the_sign_in_is_explored_with_the_supplied_account() -> None:
    pages = explored("portal").site.pages
    assert {path_of(p.url) for p in pages if p.requires_auth} >= {"/dashboard", "/records", "/profile"}


def test_revealed_content_is_linked_to_what_reveals_it() -> None:
    home = explored("widgets").site.pages[0]
    assert any(b["effect"] for b in home.behaviours)
    revealed = [e for e in home.elements if e.revealed_by]
    assert revealed
    assert {e.revealed_by for e in revealed} <= {e.element_id for e in home.elements}


# ---------------------------------------------------------------------------
# Meaning and risk
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(("text", "risk"), [
    ("Delete account", Risk.PROHIBITED), ("Pay now", Risk.PROHIBITED), ("Place order", Risk.PROHIBITED), ("Log out", Risk.PROHIBITED), ("Eliminar cuenta", Risk.PROHIBITED), ("Jetzt kaufen", Risk.PROHIBITED),
    ("Save changes", Risk.MUTATING), ("Frobnicate", Risk.UNCERTAIN), ("Show details", Risk.SAFE), ("Next", Risk.SAFE),
])
def test_buttons_are_judged_by_what_they_say(text: str, risk: str) -> None:
    assert classify_element(ElementDescriptor("e", tag="button", role="button", name=text))[1] == risk


@pytest.mark.parametrize("text", [
    "Close my account", "Cancel your subscription", "End subscription", "Cancel booking", "Leave this team", "Reset all data", "Transfer ownership", "Sign me out",
    "Konto kündigen", "Bestellung stornieren", "Cerrar mi cuenta", "Darse de baja", "Fermer mon compte", "Résilier", "Encerrar conta",
    "Order now", "Upgrade plan", "Transfer $50", "Zahlungspflichtig bestellen", "Realizar pedido", "Passer la commande", "Ordina ora",
])
def test_endings_and_purchases_are_recognised_in_other_words(text: str) -> None:
    assert classify_element(ElementDescriptor("e", tag="button", role="button", name=text))[1] == Risk.PROHIBITED


@pytest.mark.parametrize("text", ["Close", "Cancel", "Close menu", "Show closed accounts", "View account details", "Order by date", "Show orders", "End date", "Blocked users", "Cancellation policy"])
def test_similar_words_are_not_mistaken_for_endings(text: str) -> None:
    assert classify_element(ElementDescriptor("e", tag="button", role="button", name=text))[1] != Risk.PROHIBITED


def _purpose(submit: str, *fields: tuple[str, str], context: str = "") -> str:
    elements = [ElementDescriptor(f"f{i}", tag="input", role="textbox", name=name, input_type=kind, form_index=0) for i, (kind, name) in enumerate(fields)]
    button = ElementDescriptor("s", tag="button", role="button", name=submit, input_type="submit", form_index=0)
    return classify_form(FormModel(index=0, method="post", method_declared=True), elements, button, "", context)


@pytest.mark.parametrize(("expected", "submit", "fields", "context"), [
    ("password_change", "Save", [("password", "Current password"), ("password", "New password"), ("password", "Repeat new password")], ""),
    ("password_change", "Speichern", [("password", "Altes Passwort"), ("password", "Neues Passwort")], ""),
    ("password_change", "Continue", [("password", "New password"), ("password", "Repeat password")], ""),
    ("password_change", "Save", [("text", "Name"), ("password", "Password")], "Profile"),
    ("destructive", "Close my account", [("text", "Reason")], ""),
    ("destructive", "Confirm", [("text", "Reason")], "Cancel your subscription"),
    ("destructive", "Delete account", [("password", "Password")], ""),
    ("payment", "Order now", [("text", "Name"), ("email", "Email")], ""),
    ("payment", "Yes, continue", [("text", "Name")], "Checkout"),
    # Ordinary forms stay testable.
    ("registration", "Create account", [("email", "Email"), ("password", "Password"), ("password", "Repeat password")], ""),
    ("registration", "Create account", [("password", "Password"), ("password", "Repeat password")], ""),
    ("login", "Sign in", [("email", "Email"), ("password", "Password")], ""),
    ("login", "Continue", [("email", "Email"), ("password", "Password")], "Welcome back"),
    ("contact", "Send", [("email", "Email"), ("text", "Message")], "Contact support"),
    ("settings", "Save", [("text", "Display name")], "Profile settings Delete account"),
])
def test_what_a_form_does_decides_before_what_it_looks_like(expected: str, submit: str, fields: list[tuple[str, str]], context: str) -> None:
    assert _purpose(submit, *fields, context=context) == expected


@pytest.mark.parametrize("url", ["http://x/close-account", "http://x/me/delete-my-account", "http://x/cancel_subscription?x=1", "http://x/logout", "http://x/items/3/delete", "http://x/cart?action=remove&id=4", "http://x/#/sign-out", "http://x/account/close"])
def test_addresses_that_act_are_never_followed(url: str) -> None:
    assert is_prohibited_url(url)


@pytest.mark.parametrize("url", ["http://x/deleted-scenes", "http://x/blog/how-to-delete-cookies-safely", "http://x/removals", "http://x/products?sort=price"])
def test_harmless_addresses_are_not_mistaken_for_actions(url: str) -> None:
    assert not is_prohibited_url(url)


def test_state_carried_by_aria_outranks_wording() -> None:
    purpose, risk = classify_element(ElementDescriptor("e", tag="button", role="button", name="Settings", expanded=False))
    assert (purpose, risk) == (Purpose.DISCLOSURE, Risk.SAFE)


# ---------------------------------------------------------------------------
# Rendered structure
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def tab():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser.new_page()
        browser.close()


def test_names_come_from_labels_aria_and_text(tab) -> None:
    tab.set_content("""<title>Form</title><main><form><label for="a">First name</label><input id="a" required>
      <span id="t">Travel class</span><select aria-labelledby="t"><option>First<option>Second</select>
      <input aria-label="Voucher" pattern="[A-Z]{3}[0-9]{2}"><button><svg aria-hidden="true"></svg><span>Continue</span></button></form></main>""")
    model = PageAnalyzer("http://x/").analyze(tab)
    fields = {e.name: e for e in model.elements}
    assert set(fields) >= {"First name", "Travel class", "Voucher", "Continue"}
    assert fields["First name"].required
    assert len(model.forms) == 1
    assert model.element(model.forms[0].submit_id).name == "Continue"


def test_elements_in_shadow_roots_and_frames_do_not_break_the_analysis(tab) -> None:
    tab.set_content("""<title>Widgets</title><main><h1>Widgets</h1><x-card></x-card><iframe srcdoc="<button>Inside a frame</button>"></iframe></main>
      <script>customElements.define('x-card', class extends HTMLElement { constructor() { super(); this.attachShadow({mode:'open'}).innerHTML='<button>Inside a component</button>'; } })</script>""")
    names = {e.name for e in PageAnalyzer("http://x/").analyze(tab).elements}
    assert "Inside a component" in names


def test_page_controlled_names_cannot_break_the_probe(tab) -> None:
    tab.set_content("""<title>Clash</title><form><input name="id"><input name="tagName"><input name="getAttribute"><input name="children"><input name="contains"><input name="matches"><input name="closest"><button>Send</button></form>""")
    model = PageAnalyzer("http://x/").analyze(tab)
    assert len(model.forms) == 1
    assert "Send" in {e.name for e in model.elements}


def test_an_unchanged_page_is_not_analysed_again(tab) -> None:
    tab.set_content("<title>Same</title><main><h1>Same</h1><button>Show more information</button></main>")
    analyzer = PageAnalyzer("http://x/")
    first = analyzer.analyze(tab)
    assert analyzer.analyze(tab) is first
    tab.evaluate("document.querySelector('main').insertAdjacentHTML('beforeend', '<button>Another control</button>')")
    assert "Another control" in {e.name for e in analyzer.analyze(tab).elements}


def test_settling_follows_the_page_and_not_a_clock(tab) -> None:
    tab.set_content("<title>Idle</title><p>Idle</p>")
    idle = wait_until_settled(tab, 4000, 150)
    assert idle["settled"] and idle["elapsed"] < 1500
    tab.set_content("<title>Busy</title><p id='p'>0</p><script>let n=0;const t=setInterval(()=>{p.append(document.createElement('i'));if(++n>12)clearInterval(t)},80)</script>")
    busy = wait_until_settled(tab, 4000, 150)
    assert busy["settled"] and busy["elapsed"] > 700
