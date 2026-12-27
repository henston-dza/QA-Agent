"""Recovery in a real browser: the site changes between its analysis and the test, as real sites do.

Each case plants one kind of change and checks three things: the right strategy is used, the original
objective is met afterwards, and nothing is done that the scenario did not ask for.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from controlled_sites import Handler, Manifest, Request, Response, RunningSite, Site, as_json, page
from playwright.sync_api import sync_playwright

from qa_agent.browsering.sessions import BrowserSessions
from qa_agent.core.models import RunRequest
from qa_agent.logic.run_control import RunControl
from qa_agent.logic.site_test_pipeline import SiteTestPipeline

TOGGLE = """
<button id="{id}" aria-expanded="false" aria-controls="panel">{label}</button><div id="panel" hidden><p>Two trucks are unloading at bay four.</p></div>
"""
TOGGLE_SCRIPT = "document.querySelector('[aria-controls=panel]').onclick=e=>{{const p=document.getElementById('panel');p.hidden=!p.hidden;e.target.setAttribute('aria-expanded',!p.hidden)}};"


@contextmanager
def changing_site(tmp_path: Path, handler: Handler, change: Callable[[dict[str, Any]], None] | None = None, **request: Any):
    """Explore the site, change it, then derive and run the scenarios."""
    with sync_playwright() as playwright, RunningSite(Site("changing", handler, Manifest("changes after analysis"))) as site:
        run = RunRequest(url=site.url, db_url=f"sqlite:///{(tmp_path / 'runs.sqlite').as_posix()}", **request)
        browser = playwright.chromium.launch()
        sessions = BrowserSessions(site.url, run.allow_mutations, browser=browser)
        try:
            pipeline = SiteTestPipeline(run, sessions, RunControl("r"), run_id=run.run_id, execution_id="exec_recovery", evidence_dir=tmp_path)
            pipeline.explore()
            pipeline.generate()
            site.state["changed"] = True
            if change:
                change(site.state)
            yield site, pipeline
        finally:
            sessions.close()
            browser.close()


def scenario(pipeline: SiteTestPipeline, category: str, text: str = ""):
    return next(s for s in pipeline.scenarios if s.category == category and text in s.name)


def strategies(tested) -> list[tuple[str, str]]:
    return [(a["strategy"], a["outcome"]) for a in tested.recovery_attempts if a["strategy"]]


def test_renamed_control_is_found_again(tmp_path: Path) -> None:
    def site(req: Request, state: dict[str, Any]) -> Response:
        label, control = ("Show all bay details", "b-9f2") if state.get("changed") else ("Show bay details", "b-1c7")
        return page("Depot", "<h1>Depot</h1>" + TOGGLE.format(id=control, label=label), [("/", "Start")], TOGGLE_SCRIPT.format())

    with changing_site(tmp_path, site) as (_, pipeline):
        tested = scenario(pipeline, "disclosure")
        pipeline.runner.run([tested])
        assert (tested.outcome, tested.recovered) == ("passed", True), tested.outcome_reason
        assert strategies(tested) == [("selector_substitution", "recovered")]


@pytest.mark.parametrize("replacement", ["Delete all bay records", "Unload truck", "Contact us"])
def test_a_different_control_is_never_used_instead(tmp_path: Path, replacement: str) -> None:
    def site(req: Request, state: dict[str, Any]) -> Response:
        if req.path == "/hit":
            return Response("hit")
        if not state.get("changed"):
            return page("Depot", "<h1>Depot</h1>" + TOGGLE.format(id="b", label="Show bay details"), [("/", "Start")], TOGGLE_SCRIPT.format())
        return page("Depot", f"<h1>Depot</h1><button id='b' onclick=\"fetch('/hit')\">{replacement}</button>", [("/", "Start")])

    with changing_site(tmp_path, site) as (running, pipeline):
        tested = scenario(pipeline, "disclosure")
        pipeline.runner.run([tested])
        assert tested.outcome in ("failed", "inconclusive")
        assert not tested.recovered
        assert ("GET", "/hit") not in running.requests


def test_overlay_is_closed_without_agreeing_to_it(tmp_path: Path) -> None:
    overlay = """<div role="dialog" aria-modal="true" aria-label="Newsletter" style="position:fixed;inset:0;background:#0009"><div style="background:#fff;padding:2rem;margin:4rem">
      <p>Hear from us every week.</p><button onclick="fetch('/subscribed')">Subscribe</button><button onclick="this.closest('[role=dialog]').remove()">No thanks</button></div></div>"""

    def site(req: Request, state: dict[str, Any]) -> Response:
        if req.path == "/subscribed":
            return Response("ok")
        return page("Depot", "<h1>Depot</h1>" + TOGGLE.format(id="b", label="Show bay details") + (overlay if state.get("changed") else ""), [("/", "Start")], TOGGLE_SCRIPT.format())

    with changing_site(tmp_path, site) as (running, pipeline):
        tested = scenario(pipeline, "disclosure")
        pipeline.runner.run([tested])
        assert (tested.outcome, tested.recovered) == ("passed", True), tested.outcome_reason
        assert strategies(tested) == [("ephemeral_obstruction_mitigation", "recovered")]
        assert ("GET", "/subscribed") not in running.requests


def test_overlay_without_a_neutral_way_out_is_left_alone(tmp_path: Path) -> None:
    overlay = """<div style="position:fixed;inset:0;background:#fff" id="wall"><p>We value your privacy.</p><button onclick="fetch('/agreed');document.getElementById('wall').remove()">Accept all</button></div>"""

    def site(req: Request, state: dict[str, Any]) -> Response:
        if req.path == "/agreed":
            return Response("ok")
        return page("Depot", "<h1>Depot</h1>" + TOGGLE.format(id="b", label="Show bay details") + (overlay if state.get("changed") else ""), [("/", "Start")], TOGGLE_SCRIPT.format())

    with changing_site(tmp_path, site) as (running, pipeline):
        tested = scenario(pipeline, "disclosure")
        pipeline.runner.run([tested])
        assert tested.outcome != "passed"
        assert ("GET", "/agreed") not in running.requests


def test_slow_answer_is_waited_for_without_repeating_the_action(tmp_path: Path) -> None:
    def site(req: Request, state: dict[str, Any]) -> Response:
        if req.path == "/bays":
            state["asked"] = state.get("asked", 0) + 1
            time.sleep(9 if state.get("changed") else 0)
            return as_json({})
        script = "const b=document.querySelector('[aria-controls=panel]');b.onclick=async()=>{await fetch('/bays');document.getElementById('panel').hidden=false;b.setAttribute('aria-expanded','true')};"
        return page("Depot", "<h1>Depot</h1>" + TOGGLE.format(id="b", label="Show bay details"), [("/", "Start")], script)

    with changing_site(tmp_path, site, lambda state: state.update(asked=0)) as (running, pipeline):
        tested = scenario(pipeline, "disclosure")
        pipeline.runner.run([tested])
        assert (tested.outcome, tested.recovered) == ("passed", True), tested.outcome_reason
        assert strategies(tested) == [("dynamic_settling", "recovered")]
        assert running.state["asked"] == 1


def test_missing_link_is_replaced_by_the_known_address_only_when_it_is_not_under_test(tmp_path: Path) -> None:
    def site(req: Request, state: dict[str, Any]) -> Response:
        nav = [("/", "Start")] if state.get("changed") else [("/", "Start"), ("/bays", "Loading bays")]
        return page("Bays" if req.path == "/bays" else "Depot", f"<h1>{'Loading bays' if req.path == '/bays' else 'Depot'}</h1><p>Open from six to ten.</p>", nav)

    with changing_site(tmp_path, site) as (_, pipeline):
        history, link = scenario(pipeline, "history"), scenario(pipeline, "navigation", 'Link "Loading bays"')
        pipeline.runner.run([history, link])
        assert (history.outcome, history.recovered) == ("passed", True), history.outcome_reason
        assert strategies(history) == [("alternative_navigation_path", "recovered")]
        assert link.outcome != "passed"
        assert not link.recovered


def test_second_way_is_used_and_the_broken_one_is_reported(tmp_path: Path) -> None:
    def site(req: Request, state: dict[str, Any]) -> Response:
        close = "" if state.get("changed") else "d.close()"
        body = f"""<h1>Depot</h1><button id="o">Show floor plan</button>
          <dialog id="d" aria-label="Floor plan"><p>Bay one is next to the gate.</p><button id="c" aria-label="Close">×</button></dialog>"""
        return page("Depot", body, [("/", "Start")], f"const d=document.getElementById('d');document.getElementById('o').onclick=()=>d.showModal();document.getElementById('c').onclick=()=>{{{close}}};")

    with changing_site(tmp_path, site) as (_, pipeline):
        tested = scenario(pipeline, "dialogs")
        pipeline.runner.run([tested])
        assert (tested.outcome, tested.recovered) == ("passed", True), tested.outcome_reason
        assert strategies(tested) == [("alternative_step_fallback", "recovered")]
        assert any("Close" in d.title for d in pipeline.classifier.defects())


def test_submission_with_an_unclear_outcome_is_never_repeated(tmp_path: Path) -> None:
    def site(req: Request, state: dict[str, Any]) -> Response:
        # The answer to a submission is the same empty form without a word about what happened.
        form = '<h1>Book a bay</h1><form method="post" action="/" aria-label="Booking"><label>Company <input name="company" required></label><label>Trucks <input type="number" name="trucks" min="1" max="4" required></label><button>Create booking</button></form>'
        return page("Bookings", form, [("/", "Start")])

    with changing_site(tmp_path, site, allow_mutations=True) as (running, pipeline):
        submissions = [s for s in pipeline.scenarios if s.risk.requires_mutation_authorization and s.polarity == "positive"]
        assert submissions, [s.name for s in pipeline.scenarios]
        pipeline.runner.run(submissions)
        assert len([r for r in running.requests if r[0] == "POST"]) == len(submissions)
        assert all(s.outcome != "passed" for s in submissions)
