"""Every screen of HINSHO in a real browser, with runs that really took place."""
from __future__ import annotations

import base64
import re
from pathlib import Path

import pytest
from controlled_sites import run_site
from dashboard_server import DASHBOARD, Api, quick_functional_tests, run_dashboard
from playwright.sync_api import Page, expect, sync_playwright
from stored_runs import CONFIRMED, defect, failed_step, finding, result, scenario, site_test

from qa_agent.core.database import save_run, save_workflow_orchestration
from qa_agent.core.models import StrategyExecutionAttempt, WorkflowOrchestrationRecord
from qa_agent.exports.reporting import write_reports

pytestmark = pytest.mark.skipif(not DASHBOARD.exists(), reason="the dashboard has not been built")

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
SCREENS = {
    "/": "Overview", "/new": "New Test", "/runs": "Test Runs", "/schedule": "Schedules", "/discovery": "Website Discovery", "/scenarios": "Test Scenarios", "/adaptive": "Adaptive Execution",
    "/bugs": "Bugs", "/reports": "Reports", "/settings": "Settings", "/nowhere": "Page not found",
}
TABS = {
    "autonomous": ("overview", "site", "scenarios", "defects", "orchestration", "visual", "accessibility", "chat"),
    "exploratory": ("overview", "findings", "tests", "coverage", "visual", "flow", "accessibility", "chat"),
}
SIZES = {
    "desktop": (1440, 900, "dark"), "narrow window": (1101, 800, "dark"), "laptop": (1024, 768, "light"),
    "tablet": (768, 1024, "dark"), "phone": (375, 812, "light"), "smallest phone": (320, 640, "dark"),
}
# Newer browsers return a promise from every function that scrolls. The browser of the tests may be older than those of the users.
SCROLLING = """for (const owner of [Element.prototype, window]) for (const name of ['scroll', 'scrollTo', 'scrollBy', 'scrollIntoView']) {
  const own = owner[name]
  if (own) owner[name] = function (...values) { own.apply(this, values); return Promise.resolve() }
}"""
# Everything that takes visible time to change, and where.
MOVEMENTS = """window.moved = []
for (const kind of ['animationstart', 'transitionrun']) document.addEventListener(kind, () => {
  for (const change of document.getAnimations()) {
    if (change.effect.getComputedTiming().duration > 1) window.moved.push(`${change.animationName ?? change.transitionProperty} of ${change.effect.target.className}${change.effect.pseudoElement ?? ''}`)
  }
}, true)"""
FAULTS = r"""() => {
  const faults = [], width = document.documentElement.clientWidth
  const shown = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== 'hidden' }
  if (document.documentElement.scrollWidth > width + 1) faults.push(`the page is ${document.documentElement.scrollWidth - width}px wider than the screen`)
  if (document.querySelectorAll('h1').length !== 1) faults.push(`${document.querySelectorAll('h1').length} main headings`)
  for (const picture of document.images) if (picture.complete && !picture.naturalWidth) faults.push(`broken picture ${picture.src}`)
  for (const control of document.querySelectorAll('button, a[href], input, select, textarea, [role=tab]')) {
    if (shown(control) && !(control.getAttribute('aria-label') || control.getAttribute('aria-labelledby') || control.innerText?.trim() || control.labels?.length || control.querySelector('img[alt]:not([alt=""])'))) faults.push(`no name: ${control.outerHTML.slice(0, 120)}`)
  }
  for (const e of document.querySelectorAll('main *, header *')) {
    if (!shown(e) || getComputedStyle(e).position === 'absolute' || e.parentElement.closest('svg')) continue
    const box = e.getBoundingClientRect()
    for (let frame = e.parentElement; frame !== document.body; frame = frame.parentElement) {
      const style = getComputedStyle(frame), edge = frame.getBoundingClientRect()
      if (/auto|scroll|hidden|clip/.test(style.overflow)) break
      if (parseFloat(style.borderRightWidth) && Math.max(box.right - edge.right, edge.left - box.left, box.bottom - edge.bottom) > 1) {
        faults.push(`"${(e.innerText || e.className).slice(0, 40)}" leaves its frame .${frame.className}`)
        break
      }
    }
  }
  const ids = [...document.querySelectorAll('[id]')].map(e => e.id)
  if (new Set(ids).size !== ids.length) faults.push(`used twice: ${ids.filter((id, i) => ids.indexOf(id) !== i)}`)
  if (/\b(undefined|NaN|null|\[object Object\])\b/.test(document.querySelector('main').innerText)) faults.push(`raw value in the text: ${document.querySelector('main').innerText.match(/.{0,40}\b(undefined|NaN|null|\[object Object\])\b.{0,20}/)[0]}`)
  return faults
}"""


@pytest.fixture(scope="module")
def chromium():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture
def open_tab(chromium):
    """Opens a browser tab of the given size. ``tab.problems`` collects whatever went wrong in it."""
    contexts = []

    def opened(size: str = "desktop", **options) -> Page:
        width, height, theme = SIZES[size]
        context = chromium.new_context(viewport={"width": width, "height": height}, has_touch=width < 700, is_mobile=width < 700, **options)
        contexts.append(context)
        context.route("https://fonts.googleapis.com/**", lambda route: route.fulfill(content_type="text/css", body=""))
        context.add_init_script(f"localStorage.theme ??= '{theme}'")
        context.add_init_script(SCROLLING)
        tab = context.new_page()
        tab.problems = []
        tab.on("pageerror", lambda error: tab.problems.append(f"error: {error}"))
        tab.on("console", lambda entry: tab.problems.append(f"console: {entry.text}") if entry.type in ("error", "warning") else None)
        tab.on("response", lambda answer: tab.problems.append(f"{answer.status} {answer.url}") if answer.status >= 400 else None)
        return tab

    yield opened
    for context in contexts:
        context.close()


@pytest.fixture(scope="module")
def dashboard(tmp_path_factory):
    """A server with one finished run of each kind."""
    with quick_functional_tests(), run_dashboard(tmp_path_factory.mktemp("dashboard")) as api, run_site("brochure_broken") as website:
        for mode in TABS:
            assert api.call("POST", "/api/runs/start", {"url": website.url, "run_id": mode, "application_name": "River Trust", "workflow_mode": mode, "max_pages": 3 if mode == "autonomous" else 1})[0] == 202
        for mode in TABS:
            assert api.wait(mode, 150)["status"] == "completed"
        yield api


def _store(api: Api, run_id: str, name: str = "River Trust", words: str = "Menu does not open", page: str = "http://a.test/") -> Path:
    """Save a made-up run with its files, the way the engine does."""
    folder = api.folder / "artifacts" / run_id
    (folder / "evidence").mkdir(parents=True)
    (folder / "evidence" / "menu.png").write_bytes(PNG)
    record = site_test("http://a.test/", [defect(1, words, "high", CONFIRMED, page, str(folder / "evidence" / "menu.png"))], [scenario(1, words, "failed", page, words)])
    run = result(run_id, "http://a.test", str(api.folder / "artifacts"), mode="autonomous", name=name, findings=[finding(1, words, "high")], site=record, metrics={"confirmed_defects": 1, "run_duration_s": 12}, pages=1)
    save_run(run)
    write_reports(run)
    return folder


def _settled(tab: Page) -> None:
    tab.wait_for_load_state("networkidle")
    expect(tab.locator("[aria-busy=true]")).to_have_count(0)


@pytest.mark.parametrize("size", list(SIZES))
def test_every_screen_is_whole_at_every_size(dashboard: Api, open_tab, size: str) -> None:
    tab = open_tab(size)
    faults = {}
    for path, heading in [*SCREENS.items(), *((f"/runs/{mode}?tab={name}", "River Trust") for mode, names in TABS.items() for name in names)]:
        tab.goto(dashboard.base + path)
        expect(tab.get_by_role("heading", level=1)).to_have_text(heading)
        _settled(tab)
        expect(tab).to_have_title(re.compile("HINSHO"))
        if found := [*tab.evaluate(FAULTS), *tab.problems]:
            faults[path] = found
        tab.problems.clear()
    assert faults == {}


def test_every_page_can_be_reached_from_the_navigation(dashboard: Api, open_tab) -> None:
    tab = open_tab()
    tab.goto(dashboard.base)
    navigation = tab.get_by_role("navigation", name="Main")
    names = [name for path, name in SCREENS.items() if path != "/nowhere"]
    for name in names:
        navigation.get_by_role("link", name=name, exact=True).click()
        expect(tab.get_by_role("heading", level=1)).to_have_text(name)
        expect(navigation.locator("[aria-current=page]")).to_have_text(name)
    assert navigation.get_by_role("link").count() == len(names) and tab.problems == []


def test_pages_and_runs_are_found_with_the_keyboard(dashboard: Api, open_tab) -> None:
    tab = open_tab()
    tab.goto(dashboard.base)
    _settled(tab)
    results = tab.get_by_role("listbox", name="Results").get_by_role("option")
    for patient in (True, False):  # Enter must open the match even when it is pressed before the server has answered
        for words, heading in (("adaptive", "Adaptive Execution"), ("river", "River Trust"), ("bugs", "Bugs")):
            tab.keyboard.press("Control+k")
            expect(tab.get_by_role("combobox", name="Search pages and test runs")).to_be_focused()
            tab.keyboard.type(words)
            if patient:
                expect(results.first).to_contain_text(re.compile(words, re.I))
            tab.keyboard.press("Enter")
            expect(tab.get_by_role("heading", level=1)).to_have_text(heading)
    tab.keyboard.press("Control+k")
    tab.keyboard.type("no such thing")
    expect(tab.get_by_text("Nothing matches “no such thing”.")).to_be_visible()
    tab.keyboard.press("Escape")
    expect(tab.get_by_role("heading", level=1)).to_have_text("Bugs")
    assert tab.problems == []


def test_the_results_of_a_run_are_browsed_with_the_keyboard(dashboard: Api, open_tab) -> None:
    tab = open_tab()
    tab.goto(dashboard.base + "/runs/autonomous?tab=overview")
    _settled(tab)
    names = [name.removeprefix("tab-") for name in tab.get_by_role("tab").evaluate_all("tabs => tabs.map(tab => tab.id)")]
    selected = tab.locator("[role=tab][aria-selected=true]")
    selected.focus()
    for key, position in (("ArrowRight", 1), ("ArrowRight", 2), ("ArrowLeft", 1), ("End", -1), ("ArrowRight", 0), ("End", -1), ("Home", 0)):
        tab.keyboard.press(key)
        expect(selected).to_have_id(f"tab-{names[position]}")
        expect(selected).to_be_focused()
        expect(tab.get_by_role("tabpanel")).to_have_id(f"panel-{names[position]}")
    # A key can arrive before the click just before it has been drawn.
    tab.evaluate("name => { const tab = document.getElementById(name); tab.click(); tab.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true })) }", f"tab-{names[2]}")
    expect(selected).to_have_id(f"tab-{names[3]}")
    assert tab.problems == []


def test_the_chosen_appearance_is_kept(dashboard: Api, open_tab) -> None:
    tab = open_tab()
    tab.goto(dashboard.base + "/settings")
    assert tab.evaluate("document.documentElement.dataset.theme") == "dark"
    dark = tab.evaluate("getComputedStyle(document.body).backgroundColor")
    tab.locator("label", has_text="Light").click()
    tab.reload()
    _settled(tab)
    assert tab.evaluate("document.documentElement.dataset.theme") == "light"
    assert tab.evaluate("getComputedStyle(document.body).backgroundColor") != dark
    expect(tab.get_by_role("radio", name="Light")).to_be_checked()


def test_nothing_moves_for_people_who_asked_for_less_motion(dashboard: Api, open_tab) -> None:
    def moved(wish: str) -> list[str]:
        tab = open_tab(reduced_motion=wish)
        tab.add_init_script(MOVEMENTS)
        tab.goto(dashboard.base + "/runs/autonomous")
        _settled(tab)
        tab.get_by_role("tab").nth(2).click()
        tab.keyboard.press("Control+k")
        expect(tab.get_by_role("dialog")).to_be_visible()
        return tab.evaluate("window.moved")

    assert any("::backdrop" in change for change in moved("no-preference")), "without the wish there is something to see"
    assert moved("reduce") == []


def test_a_choice_is_visible_in_high_contrast_mode(dashboard: Api, open_tab) -> None:
    """The system then replaces all colours, so a choice must not be shown by a background of the design alone."""
    tab = open_tab(forced_colors="active")
    link = "nav[aria-label=Main] a"
    places = {
        "/": [(f"{link}[aria-current]", f"{link}:not([aria-current])"), ("label:has(input:checked)", "label:has(input:not(:checked))")],
        "/new": [("label:has([name=workflow_mode]:checked)", "label:has([name=workflow_mode]:not(:checked))")],
        "/runs/autonomous?tab=scenarios": [("[role=tab][aria-selected=true]", "[role=tab][aria-selected=false]"), ("button[aria-pressed=true]", "button[aria-pressed=false]")],
    }
    look = """e => {
      let behind = e
      while (getComputedStyle(behind).backgroundColor.startsWith('rgba') && behind.parentElement) behind = behind.parentElement  // see-through
      return [getComputedStyle(behind).backgroundColor, getComputedStyle(e).borderBottomColor, getComputedStyle(e).outlineStyle].join()
    }"""
    alike = []
    for path, pairs in places.items():
        tab.goto(dashboard.base + path)
        _settled(tab)
        alike += [(path, chosen) for chosen, other in pairs if tab.locator(chosen).first.evaluate(look) == tab.locator(other).first.evaluate(look)]
    assert alike == [] and tab.problems == []


def test_figures_come_from_the_stored_runs(dashboard: Api, open_tab) -> None:
    totals = dashboard.call("GET", "/api/insights?days=30")[1]["totals"]
    assert totals["runs"] == 2
    stored = dashboard.call("GET", "/api/runs/autonomous")[1]["adaptive_telemetry"]["site_test"]
    tab = open_tab()
    tab.goto(dashboard.base + "/bugs")
    _settled(tab)
    confirmed = [entry["title"] for entry in stored["defects"] if entry["classification"] == CONFIRMED]
    assert confirmed
    for title in confirmed:
        expect(tab.locator("main").get_by_text(title).first).to_be_visible()
    tab.goto(dashboard.base + "/scenarios?run=autonomous")
    expect(tab.locator("details.entry")).to_have_count(len(stored["scenarios"]))


def _attempts(*outcomes: str) -> list[dict]:
    return [StrategyExecutionAttempt(number, "selector_substitution", execution_outcome=outcome).to_dict() for number, outcome in enumerate(outcomes, 1)]


OLDER_RUNS = {  # what earlier versions stored about the recovery of a workflow, and what it has to be called
    "No recovery needed": {"status": "success"},
    "Recovery successful": {"status": "success", "strategy_history": _attempts("rejected", "failed", "passed")},
    "Recovery unsuccessful": {"status": "safe_failure", "strategy_history": _attempts("adopted", "failed")},
    "Not attempted": {"status": "safe_failure"},
    "Limit reached": {"status": "exhausted", "quarantine_reason": "The limit of three attempts is used up."},
    "Quarantined": {"status": "quarantined", "quarantine_reason": "The answer to the order never arrived."},
    "No result": {"status": "in_progress"},
}


def test_recovery_of_older_runs_is_called_what_it_was(tmp_path, open_tab) -> None:
    with run_dashboard(tmp_path) as api:
        for number, record in enumerate(OLDER_RUNS.values()):
            save_run(result(f"run_{number}", "http://a.test", str(tmp_path / "artifacts"), mode="autonomous", name="Older run"))
            save_workflow_orchestration(WorkflowOrchestrationRecord(f"orch_{number}", f"exec_{number}", f"run_{number}", "checkout", **record))
        tab = open_tab()
        for number, (word, record) in enumerate(OLDER_RUNS.items()):
            for path in (f"/adaptive?run=run_{number}", f"/runs/run_{number}?tab=orchestration"):
                tab.goto(api.base + path)
                expect(tab.get_by_role("heading", name="Recovery in this run")).to_be_visible()
                expect(tab.locator("main .panel-actions .badge")).to_have_text(word)
                rows = tab.get_by_role("table", name="Attempts to recover").locator("tbody tr")
                expect(rows).to_have_count(len(record.get("strategy_history", [])))
                if reason := record.get("quarantine_reason"):
                    expect(tab.get_by_text(reason)).to_be_visible()
        tab.goto(api.base + "/adaptive?run=run_1")
        expect(rows.locator(".badge")).to_have_text(["Rejected", "Unsuccessful", "Successful"])
        assert tab.problems == []
        tab.route("**/revisions", lambda route: route.fulfill(status=503, content_type="application/json", body='{"detail": "The revisions cannot be read."}'))
        tab.reload()
        expect(tab.get_by_text("The revisions cannot be read.")).to_be_visible()  # never "nothing was changed"


def test_a_failed_request_is_reported_and_can_be_repeated(dashboard: Api, open_tab) -> None:
    tab = open_tab()
    tab.route("**/api/insights**", lambda route: route.fulfill(status=503, content_type="application/json", body='{"detail": "The run history cannot be read."}'))
    tab.goto(dashboard.base)
    expect(tab.get_by_text("The run history cannot be read.")).to_be_visible()
    tab.unroute("**/api/insights**")
    tab.get_by_role("button", name="Try again").click()
    expect(tab.get_by_text("The run history cannot be read.")).to_have_count(0)
    expect(tab.get_by_role("heading", name="Recent runs")).to_be_visible()


def test_no_screen_hides_that_the_server_fails(dashboard: Api, open_tab) -> None:
    tab = open_tab()
    tab.route(re.compile("/api/(?!health|active-runs)"), lambda route: route.fulfill(status=503, content_type="application/json", body='{"detail": "The database is locked."}'))
    for path, heading in SCREENS.items():
        if path in ("/new", "/nowhere"):  # these do not depend on stored data
            continue
        tab.goto(dashboard.base + path)
        expect(tab.get_by_role("heading", level=1)).to_have_text(heading)
        expect(tab.locator("main").get_by_text("The database is locked.").first).to_be_visible()
        shown = tab.locator("main").inner_text().replace("0 tests only the first page", "")  # a hint of the settings, not a result
        assert not re.search(r"\b0\b|nothing|no .* yet", shown, re.I), path  # unknown is not the same as none
    tab.keyboard.press("Control+k")
    tab.keyboard.type("river")
    expect(tab.get_by_text("The test runs could not be searched. The database is locked.")).to_be_visible()


# ----------------------------------------------------------------------
# Actions, each on a server of its own
# ----------------------------------------------------------------------

@pytest.fixture
def server(tmp_path):
    with run_dashboard(tmp_path) as api:
        yield api


def test_an_empty_installation_explains_itself(server: Api, open_tab) -> None:
    tab = open_tab()
    for path, heading in SCREENS.items():
        tab.goto(server.base + path)
        expect(tab.get_by_role("heading", level=1)).to_have_text(heading)
        _settled(tab)
        assert tab.evaluate(FAULTS) == [], path
    assert tab.problems == []


def test_a_stopped_run_does_not_claim_that_there_was_no_earlier_one(server: Api, open_tab) -> None:
    for run_id, status in (("first", "completed"), ("stopped", "cancelled")):
        save_run(result(run_id, "http://a.test", str(server.folder / "artifacts"), status=status, pages=1))
    tab = open_tab()
    tab.goto(server.base + "/runs/first")
    expect(tab.get_by_text("There is no earlier run of this website")).to_be_visible()
    tab.goto(server.base + "/runs/stopped")
    expect(tab.get_by_text("This run did not get through. It is not compared")).to_be_visible()
    assert not tab.problems


def test_a_failed_step_that_was_not_repeated_did_need_a_recovery(server: Api, open_tab) -> None:
    """Many steps are not repeated for safety. No page may then say that everything worked at the first attempt, or that a recovery did not help."""
    tab = open_tab()
    for run_id, outcomes, value, note, step, all_runs in (
        ("smooth", [], "0", "none needed", None, "No recovery was carried out"),
        ("refused", ["not_attempted", "rejected"], "0", "none carried out", "No recovery was carried out.", "No recovery was carried out"),
        ("repeated", ["recovered", "did_not_help"], "1 / 2", "successful", "Dynamic settling did not help.", "1 of 2 attempts reached the objective"),
    ):
        entry = scenario(1, "Menu opens", "failed" if outcomes else "passed", "http://a.test/")
        entry.recovery_attempts = [failed_step(outcome) for outcome in outcomes]
        entry.step_results = [{"step_id": "S1", "name": "Open the menu", "action": "click", "status": "failed" if outcomes else "passed"}]
        record = site_test("http://a.test/", [], [entry])
        figures = {"recoveries_attempted": record["recovery"]["attempted"], "recoveries_succeeded": record["recovery"]["recovered"]}
        save_run(result(run_id, "http://a.test", str(server.folder / "artifacts"), mode="autonomous", site=record, metrics=figures, pages=1))
        for path in (f"/runs/{run_id}", f"/reports?run={run_id}"):
            tab.goto(server.base + path)
            figure = tab.locator(".stat", has=tab.get_by_text("Recoveries", exact=True))
            expect(figure.locator(".stat-value")).to_have_text(value)
            expect(figure.locator(".stat-note")).to_have_text(note)
        tab.goto(f"{server.base}/runs/{run_id}?tab=scenarios&item=SCN-1")
        workflow = tab.get_by_role("list", name="Workflow with 1 step")
        expect(workflow).to_contain_text("Open the menu")
        expect(workflow.locator(".flow-recovery")).to_have_text([f"First attempt failed: The menu did not open. {step}"] if step else [])
        tab.goto(server.base)
        expect(tab.get_by_role("region", name="Recovery and accessibility")).to_contain_text(all_runs)
    assert tab.problems == []


def test_one_run_is_deleted_only_after_confirmation(server: Api, open_tab) -> None:
    folder, other = _store(server, "run_one"), _store(server, "run_two")
    tab = open_tab()
    tab.goto(server.base + "/runs/run_one")
    tab.get_by_role("button", name="Delete run").click()
    dialog = tab.get_by_role("dialog", name="Delete this run?")
    expect(dialog).to_contain_text("run_one")
    expect(dialog.get_by_role("button", name="Cancel")).to_be_focused()  # Enter alone deletes nothing
    tab.keyboard.press("Enter")
    expect(dialog).to_have_count(0)
    expect(tab.get_by_role("button", name="Delete run")).to_be_focused()
    assert server.call("GET", "/api/runs/run_one")[0] == 200 and folder.is_dir()
    tab.get_by_role("button", name="Delete run").click()
    dialog.get_by_role("button", name="Delete run").click()
    expect(tab.get_by_text("The run was deleted.")).to_be_visible()
    expect(tab.get_by_role("heading", level=1)).to_have_text("Test Runs")
    assert server.call("GET", "/api/runs/run_one")[0] == 404 and not folder.exists()
    assert server.call("GET", "/api/runs/run_two")[0] == 200 and other.is_dir()
    assert tab.problems == []


def test_all_runs_are_deleted_only_after_confirmation(server: Api, open_tab) -> None:
    folders = [_store(server, "run_one"), _store(server, "run_two")]
    baseline = server.folder / "artifacts" / "baselines"
    baseline.mkdir()
    tab = open_tab()
    tab.goto(server.base + "/settings")
    tab.get_by_role("button", name="Delete all runs").click()
    dialog = tab.get_by_role("dialog", name="Delete all test runs?")
    expect(dialog).to_contain_text("2")
    dialog.get_by_role("button", name="Cancel").click()
    assert len(server.call("GET", "/api/runs")[1]) == 2
    tab.get_by_role("button", name="Delete all runs").click()
    dialog.get_by_role("button", name="Delete everything").click()
    expect(tab.get_by_text("All test runs were deleted.")).to_be_visible()
    assert server.call("GET", "/api/runs")[1] == [] and not any(folder.exists() for folder in folders) and baseline.is_dir()
    expect(tab.get_by_role("button", name="Delete all runs")).to_be_disabled()
    assert tab.problems == []


def test_a_schedule_is_created_and_removed(server: Api, open_tab) -> None:
    tab = open_tab()
    tab.goto(server.base + "/schedule")
    tab.get_by_role("button", name="New schedule").first.click()
    dialog = tab.get_by_role("dialog", name="New schedule")
    dialog.get_by_label(re.compile("^Name")).fill("Nightly check")
    dialog.get_by_label("Application URL").fill("http://127.0.0.1:9/")
    dialog.get_by_role("button", name="Create schedule").click()
    expect(tab.get_by_text("The schedule was created.")).to_be_visible()
    stored = server.call("GET", "/api/schedules")[1]
    assert [entry["name"] for entry in stored] == ["Nightly check"] and stored[0]["request"]["url"] == "http://127.0.0.1:9/" and not stored[0]["request"].get("allow_mutations")
    tab.get_by_role("button", name="Remove Nightly check").click()
    tab.get_by_role("dialog").get_by_role("button", name="Remove schedule").click()
    expect(tab.get_by_text("The schedule was removed.")).to_be_visible()
    assert server.call("GET", "/api/schedules")[1] == [] and tab.problems == []


def test_a_protected_server_asks_for_its_key(tmp_path, open_tab) -> None:
    with run_dashboard(tmp_path, QA_API_KEY="only-for-this-test") as api:
        tab = open_tab()
        tab.goto(api.base + "/runs")
        expect(tab.get_by_role("heading", level=1)).to_have_text("Access key required")
        tab.get_by_label("Access key").fill("wrong")
        tab.get_by_role("button", name="Continue").click()
        expect(tab.get_by_text("This key is not accepted.")).to_be_visible()
        tab.get_by_label("Access key").fill("only-for-this-test")
        tab.get_by_role("button", name="Continue").click()
        expect(tab.get_by_role("heading", level=1)).to_have_text("Test Runs")
        tab.reload()
        expect(tab.get_by_role("heading", level=1)).to_have_text("Test Runs")
        assert "only-for-this-test" not in tab.evaluate("JSON.stringify(localStorage) + document.cookie + location.href")  # kept for this tab only


def test_text_of_a_tested_website_is_never_carried_out(server: Api, open_tab) -> None:
    hostile = "<img src=x onerror=\"window.taken=1\"><script>window.taken=1</script>"
    _store(server, "run_one", hostile, hostile, "javascript:window.taken=1")
    tab = open_tab()
    for path in ("/", "/runs", "/bugs", "/scenarios?run=run_one", "/discovery?run=run_one", "/reports?run=run_one", *(f"/runs/run_one?tab={name}" for name in TABS["autonomous"])):
        tab.goto(server.base + path)
        _settled(tab)
        for entry in tab.locator("details.entry").all():
            entry.locator("summary").first.click()
        assert tab.evaluate("window.taken") is None, path
        assert tab.locator("a[href^='javascript' i], img[src='x']").count() == 0, path
    assert tab.problems == []
