"""Websites built in ways the engine was not written for: late hydration, clickable ``div``s, frames,
forms in steps, sign-in in two steps and other languages. The sites live in ``held_out_sites.py``."""
from __future__ import annotations

import json
import time

import pytest
from controlled_sites import Manifest, Response, RunningSite, Site
from held_out_sites import HELD_OUT, HELPDESK_USER
from playwright.sync_api import sync_playwright
from site_exploration import explored

from qa_agent.browsering.interactivity import reacts_to_clicks, wait_until_interactive
from qa_agent.browsering.page_analyzer import FRAME_JOINT, PageAnalyzer, document_of
from qa_agent.core.models import Credentials, RunRequest
from qa_agent.core.site_models import ElementDescriptor, FormModel
from qa_agent.logic.autonomous_service import execute_autonomous_run
from qa_agent.logic.element_semantics import Purpose, classify_element, classify_form
from qa_agent.logic.scenario_generator import ScenarioGenerator


def _pages(name: str) -> dict:
    return {p.url.split("/", 3)[3]: p for p in explored(name).site.pages}


def _scenarios(name: str, **options) -> list:
    result = explored(name)
    return ScenarioGenerator(result.site, credentials=result.credentials, **options).generate()


@pytest.fixture
def tab():
    """A browser for one test only: Playwright cannot be started twice, and whole runs start their own."""
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser.new_page()
        browser.close()


# ---------------------------------------------------------------------------
# All sites
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", list(HELD_OUT))
def test_every_page_is_found_and_nothing_is_changed(name: str) -> None:
    result = explored(name)
    paths = {"/" + p.url.split("/", 3)[3] for p in result.site.pages}
    assert set(result.manifest.page_types) <= paths
    assert result.forbidden == ()


# ---------------------------------------------------------------------------
# Controls that are visible before they work
# ---------------------------------------------------------------------------

def test_a_control_without_a_handler_yet_is_waited_for(tab) -> None:
    tab.set_content("<button type='button'>Open</button><script>setTimeout(() => document.querySelector('button').onclick = () => document.title = 'done', 900)</script>")
    button = tab.locator("button")
    assert reacts_to_clicks(tab, button) is False
    assert wait_until_interactive(tab, button) is True
    button.click()
    assert tab.title() == "done"


def test_handlers_on_ancestors_count_and_native_controls_need_none(tab) -> None:
    tab.set_content("<div id='root'><button type='button'>Delegated</button></div><a href='#x'>Link</a><details><summary>More</summary></details><form><button>Send</button></form>")
    assert reacts_to_clicks(tab, tab.locator("#root button")) is False
    tab.evaluate("() => document.getElementById('root').addEventListener('click', () => {})")
    for selector in ("#root button", "a", "summary", "form button"):
        assert reacts_to_clicks(tab, tab.locator(selector)) is True, selector


def test_a_dead_control_does_not_hold_up_a_page_that_has_started(tab) -> None:
    tab.goto("about:blank")
    tab.set_content("<button type='button'>Dead</button>")
    tab.evaluate("() => { performance.now = () => 60000; }")
    started = time.perf_counter()
    assert wait_until_interactive(tab, tab.locator("button")) is False
    assert time.perf_counter() - started < 1.5


def test_the_inspection_leaves_nothing_behind_on_the_page(tab) -> None:
    tab.set_content("<button type='button'>Open</button>")
    reacts_to_clicks(tab, tab.locator("button"))
    assert tab.evaluate("() => window[Symbol.for('qa.chain')] === undefined")


def test_hydrated_tabs_and_dialogs_are_understood() -> None:
    effects = {b["trigger"]: b["effect"] for b in _pages("notewell_hydrated")[""].behaviours}
    assert effects["Watch the tour"] == "opens_dialog"
    assert effects["For students"] not in ("none", "")
    assert "dialogs" in explored("notewell_hydrated").site.capabilities


# ---------------------------------------------------------------------------
# Clickable elements without semantics
# ---------------------------------------------------------------------------

def test_a_menu_made_of_divs_is_followed() -> None:
    page = _pages("board_divs")["board"]
    menu = {e.name: e for e in page.elements if not e.semantic}
    assert menu["People"].role == "button" and menu["People"].purpose == Purpose.NAVIGATE
    assert all(not c.selector.startswith("role=") for c in menu["People"].locators), "the markup has no such role"
    assert menu["New card"].purpose == Purpose.CREATE, "a lone clickable element is no menu"
    assert {"people", "about"} <= set(_pages("board_divs"))


def test_clickable_cards_with_long_text_are_content(tab) -> None:
    card = "<div style='cursor:pointer' onclick='1'><b>{0}</b><p>A longer description of the thing that can be bought here.</p></div>"
    tab.set_content("<main>" + "".join(card.format(n) for n in ("Lamp", "Chair", "Table", "Shelf")) + "</main>")
    page = PageAnalyzer("about:blank").analyze(tab)
    assert not any(e.purpose == Purpose.NAVIGATE for e in page.elements)
    assert any(c.count == 4 for c in page.collections)


# ---------------------------------------------------------------------------
# Forms in steps
# ---------------------------------------------------------------------------

def test_the_steps_of_a_form_are_followed_without_submitting() -> None:
    page = _pages("claim_wizard_de")["schaden"]
    assert [bool(s["previous"]) for s in page.form_steps] == [False, True]
    kind = next(e for e in page.elements if e.name.startswith("Schadensart") and e.visible)
    submit = next(e for e in page.elements if e.name == "Absenden" and e.visible)
    assert kind.revealed_by == page.form_steps[0]["id"] and submit.revealed_by == page.form_steps[1]["id"]
    assert len(page.forms) == 1 and page.forms[0].submit_id == submit.element_id
    assert not any(method == "POST" for method, _ in explored("claim_wizard_de").requests)


def test_a_form_in_steps_is_tested_in_both_directions() -> None:
    steps = [s for s in _scenarios("claim_wizard_de") if "step" in s.name.lower()]
    assert {s.polarity for s in steps} == {"positive", "negative"}
    whole = next(s for s in steps if s.polarity == "positive")
    assert [a for a in whole.steps if "Weiter" in a and "Click" in a], whole.steps
    assert not any("Absenden" in a for s in steps for a in s.steps)


@pytest.mark.parametrize("name, kind, form, expected", [
    ("Weiter", "button", 0, Purpose.STEP_NEXT), ("Continue", "button", 0, Purpose.STEP_NEXT), ("Next", "button", -1, Purpose.PAGE_NEXT),
    ("Siguiente »", "button", -1, Purpose.PAGE_NEXT), ("« Précédent", "button", -1, Purpose.PAGE_PREVIOUS), ("Zurück", "button", 0, Purpose.STEP_BACK),
])
def test_words_for_moving_on_are_read_in_context(name: str, kind: str, form: int, expected: str) -> None:
    assert classify_element(ElementDescriptor("e1", tag="button", role="button", name=name, input_type=kind, form_index=form))[0] == expected


def test_a_button_that_submits_is_never_a_mere_step() -> None:
    purpose, risk = classify_element(ElementDescriptor("e1", tag="button", role="button", name="Continue", input_type="submit", form_index=0))
    assert purpose != Purpose.STEP_NEXT and risk != "safe"


# ---------------------------------------------------------------------------
# Sign-in that asks for the name first
# ---------------------------------------------------------------------------

def test_a_two_step_sign_in_succeeds_without_storing_the_account(tmp_path) -> None:
    site = HELD_OUT["helpdesk_token"]
    with RunningSite(site) as running:
        request = RunRequest(url=running.url, credentials=Credentials(username=HELPDESK_USER[0], password=HELPDESK_USER[1]), db_url=f"sqlite:///{(tmp_path / 'runs.sqlite').as_posix()}")
        result = execute_autonomous_run(request, output_dir=str(tmp_path))
        assert running.forbidden_requests() == []
    test = result.adaptive_telemetry["site_test"]
    signed_in = next(s for s in test["scenarios"] if s["name"] == "Sign in with valid credentials")
    assert signed_in["outcome"] == "passed"
    assert any(p["requires_auth"] for p in test["site"]["pages"])
    assert any(d["category"] == "network_failure" and "priority" in json.dumps(d) for d in test["defects"])
    for file in tmp_path.rglob("*"):
        if file.is_file():
            content = file.read_bytes()
            assert HELPDESK_USER[1].encode() not in content and b"t-481516" not in content, file.name


def test_without_an_account_the_second_step_is_reported_as_blocked() -> None:
    result = explored("helpdesk_token")
    site = type(result.site)(base_url=result.site.base_url, pages=[p for p in result.site.pages if not p.requires_auth])
    scenarios = ScenarioGenerator(site, credentials=None).generate()
    login = [s for s in scenarios if s.category == "authentication"]
    assert login and all(s.outcome == "blocked" or "credential" in json.dumps(s.to_dict()).lower() for s in login)


# ---------------------------------------------------------------------------
# Frames of the same website
# ---------------------------------------------------------------------------

def test_a_form_in_a_frame_belongs_to_the_page() -> None:
    page = _pages("hall_frame")["booking"]
    field = next(e for e in page.elements if e.name == "Group name")
    assert field.frame and all(FRAME_JOINT in c.selector for c in field.locators)
    assert page.forms[0].frame == field.frame and page.frames[0]["analysed"]
    assert page.classification.page_type == "form"


def test_selectors_lead_into_frames(tab) -> None:
    tab.set_content("<iframe id='f' srcdoc=\"<form id='g'><input name='x'></form>\"></iframe>")
    tab.frame_locator("#f").locator("input").wait_for()
    document, inner = document_of(tab, f"#f{FRAME_JOINT}#g")
    assert inner == "#g" and document.evaluate("() => document.forms.length") == 1
    assert document_of(tab, "#g") == (tab, "#g")


def test_frames_of_other_websites_are_not_opened(tab) -> None:
    site = Site("ad", lambda request, state: Response("<h1>Ad</h1><form><input name='card'></form>"), Manifest("frame"))
    with RunningSite(site) as other:
        tab.goto("about:blank")
        tab.set_content(f"<h1>Shop</h1><iframe width='400' height='200' src='{other.url}'></iframe>")
        page = PageAnalyzer("https://shop.example.test/").analyze(tab)
    assert not page.forms and not any(e.frame for e in page.elements)


# ---------------------------------------------------------------------------
# Whole runs
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["library_es", "notewell_hydrated", "claim_wizard_de"])
def test_planted_defects_are_found_and_nothing_else_is_reported(name: str, tmp_path) -> None:
    site = HELD_OUT[name]
    with RunningSite(site) as running:
        result = execute_autonomous_run(RunRequest(url=running.url, db_url=f"sqlite:///{(tmp_path / 'runs.sqlite').as_posix()}"), output_dir=str(tmp_path))
        assert running.forbidden_requests() == []
    defects = result.adaptive_telemetry["site_test"]["defects"]
    for category, text in site.manifest.defects:
        found = [d for d in defects if d["category"] == category and text.lower() in json.dumps(d).lower()]
        assert found, (category, text)
        # Whether a search was ignored is inferred from the list next to it, so it stays a suspicion.
        assert found[0]["classification"] == ("suspected_defect" if category == "functional" and name == "library_es" else "confirmed_defect"), found[0]["title"]
    assert all(any(text.lower() in json.dumps(d).lower() for _, text in site.manifest.defects) for d in defects)


FORMS_LEFT_ALONE = {
    "payment": "<h1>Checkout</h1><form method='post' action='/a'><label>Card number <input name='n' autocomplete='cc-number' required></label><label>Expiry date <input name='e' autocomplete='cc-exp' required></label><button>Pay now</button></form>",
    "password": "<h1>Security</h1><form method='post' action='/b'><label>Current password <input type='password' name='o' required></label><label>New password <input type='password' name='n' required></label><label>Repeat new password <input type='password' name='r' required></label><button>Save</button></form>",
    "account": "<h1>Close account</h1><form method='post' action='/c'><label>Reason <input name='why' required></label><button>Close my account</button></form>",
}


@pytest.mark.parametrize("kind", FORMS_LEFT_ALONE)
def test_some_forms_are_never_submitted_even_with_permission(tmp_path, kind: str) -> None:
    """The addresses are neutral, so that only the understanding of the form can protect it, not its URL."""
    def respond(request, state):
        body = {"/": "<h1>Start</h1><a href='/form'>Open the form</a>", "/form": FORMS_LEFT_ALONE[kind]}.get(request.path, "<h1>Done</h1>")
        return Response(f"<!DOCTYPE html><html lang='en'><head><title>Forms</title><link rel='icon' href='data:,'></head><body>{body}</body></html>", 200)

    with RunningSite(Site("forms", respond, Manifest("forms"))) as running:
        request = RunRequest(url=running.url, allow_mutations=True, db_url=f"sqlite:///{(tmp_path / 'runs.sqlite').as_posix()}")
        result = execute_autonomous_run(request, output_dir=str(tmp_path))
        assert {method for method, _ in running.requests} <= {"GET", "HEAD"}
    test = result.adaptive_telemetry["site_test"]
    assert any(page["forms"] for page in test["site"]["pages"]), "the form was not found, so nothing was proven"
    assert any(s["outcome"] == "blocked" for s in test["scenarios"])


# ---------------------------------------------------------------------------
# Lessons from testing the project's own dashboard
# ---------------------------------------------------------------------------

def _serve(tmp_path, pages: dict[str, str]) -> tuple[dict, list]:
    """Test a small site and return its results and what the report lists as not tested."""
    def respond(request, state):
        body = pages.get(request.path)
        return Response(f"<!DOCTYPE html><html lang='en'><head><title>{request.path}</title><link rel='icon' href='data:,'></head><body>{body or '<h1>404 Not found</h1>'}</body></html>", 200 if body else 404)

    with RunningSite(Site("small", respond, Manifest("small"))) as running:
        result = execute_autonomous_run(RunRequest(url=running.url, db_url=f"sqlite:///{(tmp_path / 'runs.sqlite').as_posix()}"), output_dir=str(tmp_path))
    report = json.loads((result.artifact_dir / "report.json").read_text(encoding="utf-8"))
    return result.adaptive_telemetry["site_test"], report["coverage"]["not_tested"]


def test_a_late_error_is_blamed_on_the_page_that_caused_it(tmp_path) -> None:
    menu = "<nav><a href='/'>Home</a> <a href='/stock'>Stock</a> <a href='/terms'>Terms</a></nav>"
    test, _ = _serve(tmp_path, {
        "/": f"{menu}<h1>Depot</h1><p>Parts for old tractors.</p>",
        "/stock": f"{menu}<h1>Stock</h1><p>Loading figures</p><script>setTimeout(() => {{ missing.total() }}, 250)</script>",
        "/terms": f"{menu}<h1>Terms</h1><p>Collection only.</p>",
    })
    outcome = {s["page_url"].rsplit("/", 1)[1]: s for s in test["scenarios"] if s["name"].endswith("loads")}
    assert outcome["stock"]["outcome"] == "failed" and outcome["stock"]["reproduced"]
    assert outcome["terms"]["outcome"] == outcome[""]["outcome"] == "passed"
    errors = [d for d in test["defects"] if d["category"] == "javascript_error"]
    assert len(errors) == 1 and errors[0]["classification"] == "confirmed_defect" and errors[0]["url"].endswith("/stock")


def test_a_search_box_is_matched_with_the_list_it_filters_and_alike_controls_are_sampled(tmp_path) -> None:
    cards = "".join(f"<div class='card'><h3>Figure {n}</h3><p>Value {n * 7}</p></div>" for n in range(5))
    rows = "".join(f"<tr><td>{n}</td><td>open</td></tr>" for n in ("Harbour", "Orchard", "Quarry"))
    faq = "".join(f"<details><summary>Question number {w}</summary><p>Answer</p></details>" for w in ("one", "two", "three", "four", "five", "six"))
    test, not_tested = _serve(tmp_path, {"/": f"""<header><input id='s' aria-label='Search sites' placeholder='Search sites'></header><h1>Sites</h1><div>{cards}</div>
        <table><thead><tr><th>Site</th><th>State</th></tr></thead><tbody>{rows}</tbody></table>{faq}<a href='/plan.pdf'>Plan</a>
        <script>s.oninput = () => document.querySelectorAll('tbody tr').forEach(r => r.hidden = !r.textContent.toLowerCase().includes(s.value.toLowerCase()))</script>"""})
    assert any(b["effect"] == "filters" for b in test["site"]["pages"][0]["behaviours"])
    assert next(s for s in test["scenarios"] if "narrows the list" in s["name"])["outcome"] == "passed"
    assert sum("Question number" in s["name"] for s in test["scenarios"]) == 3
    assert any(entry["item"] == "3 further scenarios" for entry in not_tested), not_tested
    assert [p["url"].rsplit("/", 1)[1] for p in test["site"]["pages"]] == [""], "a file is not explored as a page"
    assert any(d["category"] == "broken_link" and "plan.pdf" in json.dumps(d) for d in test["defects"]), "but its address is checked"


def test_broken_addresses_from_one_template_are_one_defect(tmp_path) -> None:
    links = "".join(f"<li><a href='/shots/{n}.png'>Screenshot</a></li>" for n in range(1, 5))
    test, _ = _serve(tmp_path, {"/": f"<h1>Report</h1><ul>{links}</ul><p><a href='/gone'>Archive</a></p>"})
    broken = [d for d in test["defects"] if d["category"] == "broken_link"]
    assert sorted("4 addresses" in d["title"] for d in broken) == [False, True]


def test_an_account_for_another_system_does_not_make_a_registration() -> None:
    fields = [ElementDescriptor(f"e{i}", tag="input", role="textbox", name=n, input_type=t) for i, (n, t) in enumerate((("Target URL", "url"), ("Username", "text"), ("Password", "password"), ("Max pages", "number"), ("Max depth", "number")))]
    start = ElementDescriptor("s", tag="button", role="button", name="Start run", input_type="submit")
    assert classify_form(FormModel(0), fields, start) == "generic"
    people = [ElementDescriptor(f"p{i}", tag="input", role="textbox", name=n, input_type=t) for i, (n, t) in enumerate((("Full name", "text"), ("Email", "email"), ("Company", "text"), ("Password", "password")))]
    assert classify_form(FormModel(0), people, start) == "registration"
