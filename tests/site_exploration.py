"""Explore a controlled site once per test process and keep everything that was learned."""
from __future__ import annotations

import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from controlled_sites import SITES, Manifest, RunningSite
from held_out_sites import HELD_OUT
from playwright.sync_api import sync_playwright

from qa_agent.browsering.sessions import BrowserSessions
from qa_agent.core.models import Credentials, RunRequest
from qa_agent.core.site_models import SiteModel
from qa_agent.logic.run_control import RunControl
from qa_agent.logic.site_test_pipeline import SiteTestPipeline


@dataclass(frozen=True)
class Exploration:
    site: SiteModel
    manifest: Manifest
    requests: tuple[tuple[str, str], ...]
    forbidden: tuple[tuple[str, str], ...]
    defects: tuple
    credentials: Credentials


@lru_cache(maxsize=None)
def explored(name: str) -> Exploration:
    target = SITES.get(name) or HELD_OUT[name]
    manifest = target.manifest
    account = Credentials(username=manifest.credentials[0], password=manifest.credentials[1]) if manifest.credentials else Credentials()
    folder = Path(tempfile.mkdtemp(prefix="site_"))
    with sync_playwright() as playwright, RunningSite(target) as running:
        browser = playwright.chromium.launch()
        request = RunRequest(url=running.url, credentials=account, db_url=f"sqlite:///{(folder / 'runs.sqlite').as_posix()}")
        sessions = BrowserSessions(running.url, browser=browser)
        try:
            pipeline = SiteTestPipeline(request, sessions, RunControl(name), run_id=name, execution_id=f"exec_{name}")
            pipeline.explore()
            pipeline.sign_in()
        finally:
            sessions.close()
            browser.close()
        return Exploration(pipeline.site, manifest, tuple(running.requests), tuple(running.forbidden_requests()), tuple(pipeline.classifier.defects()), account)
